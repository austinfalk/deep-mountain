"""Coordinate a protected Background holder and its login issuer.

Site code authenticates the two jobs independently and supplies a fresh
Grant on each side. No operation here installs a job, enables a route,
modifies an account, rotates a key or initiates an automatic retry.
"""
from contextlib import contextmanager, suppress
from dataclasses import replace
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import threading
import time

import app_reservation
import asset_copy
import controller_health
import controller_protocol as protocol
from controller_protocol import Attempt, Grant, require
import controller_volume
import controller_worker
import service


class Decisions:
    """One per process. An ambiguous exit fences this session, even if the socket still exists.

    The external administrative decision must survive a holder crash. A
    process-local replay check alone cannot enforce that requirement.
    """
    def __init__(self):
        self._used = set()
        self._first = None
        self._lock = threading.Lock()
        self._active = False
        self._closed = False

    @contextmanager
    def consume(self, grant):
        with self._lock:
            if self._active:
                # A decision offered before retirement cannot be queued
                # and reused after the previous worker has exited.
                if type(grant) is Grant:
                    self._used.add(grant.nonce)
                raise protocol.Refused("controller busy")
            self._active = True
        try:
            with self._lock:
                require(type(grant) is Grant and not self._closed and grant.nonce not in self._used)
                self._used.add(grant.nonce)
                if self._first is None:
                    self._first = grant
                require(grant == replace(self._first, nonce=grant.nonce, catalog_only=grant.catalog_only))
            yield
        except BaseException:
            self._closed = True
            raise
        finally:
            with self._lock:
                self._active = False


class Rehearsal:
    """Stable across explicitly approved replacements. Never consult the login key."""
    def __init__(self):
        self._value = secrets.token_hex(32)

    def __call__(self, grant):
        require(grant.port == app_reservation.PORT and grant.port != service.PORT)
        return self._value


class LoginKey:
    """Match the administrator-reviewed login metadata before and after each read.

    The expected tuple is volume UUID, inode, modification time in ns, size and
    permissions. An altered or missing key stops the handoff. Do not regenerate.
    """
    @staticmethod
    def path():
        return Path.home() / ".deep-mountain-app" / "access" / "api-key"

    def __init__(self, expected):
        require(type(expected) in (tuple, list) and len(expected) == 5 and controller_volume.valid_uuid(expected[0])
                and all(type(v) is int for v in expected[1:])
                and 0 < expected[3] < 4096 and expected[4] == 0o600)
        self._expected = tuple(expected)

    def _checked(self, path):
        require(path.resolve(strict=True) == path)
        parents = (path.parent, path.parent.parent)
        for folder in parents:
            st = folder.lstat()
            require(st.st_uid == os.getuid() and st.st_mode == stat.S_IFDIR | 0o700)
        asset_copy._no_acl([*parents, path])
        info = path.lstat()
        stamp = self._stamp(info)
        require(controller_volume.volume_uuid(path, info) == self._expected[0])
        return stamp

    def _stamp(self, info):
        require(info.st_mode == stat.S_IFREG | 0o600 and info.st_uid == os.getuid() and info.st_nlink == 1)
        require(self._expected[1:] == (info.st_ino, info.st_mtime_ns, info.st_size, 0o600))
        return info.st_dev, info.st_ctime_ns

    def __call__(self, grant):
        require(grant.port == service.PORT and not grant.catalog_only and protocol._self() == grant.issuer)
        return self.read()

    def read(self):
        """Only the serving login can read the pinned file, including for its local clients."""
        path = self.path()
        stamp = self._checked(path)
        # Bind the bytes to the reviewed inode, even if a parent directory
        # changes between path checks. Match service.private_key's grammar.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            require(self._stamp(os.fstat(fd)) == stamp)
            raw = os.read(fd, 4096)
            require(self._stamp(os.fstat(fd)) == stamp and len(raw) == self._expected[3])
        finally:
            os.close(fd)
        require(self._checked(path) == stamp)
        value = raw.strip(b" \t\r\n")
        require(re.fullmatch(rb"[A-Za-z0-9._~+/-]+=*", value))
        return value.decode("ascii")


class _Exchange:
    """The protocol thread only approves renewals. HTTP work runs on the caller's thread."""
    def __init__(self, channel, attempt, confirm_reader, source, timeout, spawn_lock):
        self.channel = channel
        self.spawn_lock = spawn_lock
        self.attempt = attempt
        self.confirm_reader = confirm_reader
        self.source = source
        self.timeout = timeout
        self.worker = None
        self.expires = 0
        self.stop = threading.Event()
        self.failed = threading.Event()
        self.opened = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="credential-issuer")

    def _armed(self, pid):
        require(self.worker is None and not self.stop.is_set())
        self.worker = pid
        self.opened.set()

    def _renewed(self, deadline):
        require(self.expires < deadline)
        self.expires = deadline

    def _run(self):
        try:
            protocol.issue(self.channel, self.attempt, self.confirm_reader, self.source,
                           self._armed, self.stop, spawn_lock=self.spawn_lock,
                           startup=self.timeout, renewed=self._renewed)
            require(self.stop.is_set())
        except BaseException:
            self.failed.set()
        finally:
            self.opened.set()

    def current(self):
        require(self.worker is not None and self.thread.is_alive() and time.monotonic() < self.expires and
                not self.stop.is_set() and not self.failed.is_set())

    def close(self, orderly):
        if orderly:
            self.stop.set()
            self.thread.join(1)
        if self.thread.is_alive():
            # EOF without W fences the holder on a failed readiness check,
            # caller error, or interrupted renewal. No implicit retry.
            with suppress(OSError):
                self.channel.shutdown(socket.SHUT_RDWR)
            self.thread.join(5)
        require(not self.thread.is_alive() and (not orderly or not self.failed.is_set()))


@contextmanager
def login(channel, decisions, grant, plan, confirm_reader, source, review, *, spawn_lock, startup=1500):
    """Deliver one credential and qualify the backend before yielding (PID, check).

    review(grant, pid, connected_socket) must corroborate the independent,
    current job and listener, or raise. The PID is None before the worker
    exists. The socket is supplied for every connected HTTP check. Review
    runs on both threads. Keep it bounded and thread-safe. Withdrawal and
    drain are the caller's responsibility before leaving this context.
    confirm_reader(grant, pid, fd, (device, inode)) must independently
    check that exact empty reader in the waiting worker. Raise on doubt.
    Pass a threading.Lock held by every process creator in the issuer.
    This prevents descriptor inheritance during receipt of the writer.
    """
    with channel, decisions.consume(grant):
        require(not grant.catalog_only and type(startup) in (int, float) and 0 < startup <= 3600)
        require(type(source) is (LoginKey if grant.port == service.PORT else Rehearsal))
        require(callable(confirm_reader))

        def verify(value, pid):
            require(value == grant and review(grant, pid, None) is None)

        exchange = _Exchange(channel, Attempt(grant, verify), confirm_reader, source, startup, spawn_lock)
        exchange.thread.start()

        def current(value=grant, connected=None):
            require(value == grant)
            exchange.current()
            require(review(grant, exchange.worker, connected) is None)
            exchange.current()

        orderly = False
        try:
            require(exchange.opened.wait(startup))
            current()
            controller_health.verify(grant, plan, current, source)
            current()
            yield exchange.worker, current
            current()
            orderly = True
        finally:
            exchange.close(orderly)


def hold(channel, decisions, grant, review, *, inspector, gate, listener, settings, app, plan, home, directory,
         opened, startup=1500, spawn_lock=None):
    """Run one worker in the restricted account until the verified issuer withdraws.

    The caller holds the live gate and listener across calls. A return
    attests to orderly exit only. No new worker starts until the operator
    has observed retirement and supplied a new decision.
    """
    with channel, decisions.consume(grant):
        require(not grant.catalog_only and os.getppid() == 1)
        with controller_worker.worker(channel, Attempt(grant, review), inspector=inspector,
                                      gate=gate, listener=listener, settings=settings,
                                      app=app, plan=plan, home=home, directory=directory,
                                      startup=startup, spawn_lock=spawn_lock) as (child, check, withdrawn):
            require(opened(child.pid) is None)
            while not withdrawn(1):
                check()
        require(child.returncode == 0 and inspector.generation(listener) == grant.listener)
        require(type(gate()) is int and settings() is None)
        return child.pid
