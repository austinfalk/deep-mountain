"""One service-account worker under an already verified protected controller.

The holder owns the gate and the launchd listener outside this context and
keeps them across attempts. Nothing here installs a job, chooses a credential
or restarts a process. Local trial entry points keep their port restrictions.
"""
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import select
import socket
import subprocess
import threading
import time

import app_bundle
import app_lease
import app_plan
import app_worker
from controller_protocol import Admission, Refused, require
import service


class WorkerExited(Refused):
    """The engine terminated unsuccessfully before its holder began shutdown."""


def command(app, plan, port, listener, control, key, *, catalog_only=False):
    if port != service.PORT:
        return app_plan.render(app, plan, port, listener, control, key, catalog_only=catalog_only)
    fds = (listener, control, key)
    require(type(port) is int and catalog_only is False and app.is_absolute() and ".." not in app.parts
            and app.suffix == ".app" and len(set(fds)) == len(fds) and all(type(n) is int and n > 2 for n in fds))
    spec = service.file_spec(plan, app_plan.assets(app), Path("/dev/fd") / str(key), os.getuid(), port, None)
    args = spec["argv"]
    args[0] = str(app / "Contents/MacOS" / app_bundle.ENGINE)
    return args + ["--serve", "--reserved-fds", f"{listener},{control}"]


def _waiting(control, issuer, deadline):
    # Only peek. Lease.start must see and validate the same initial challenge.
    left = deadline - time.monotonic()
    require(left > 0 and select.select([control, issuer], [], [], left)[0] == [control])
    end = min(deadline, time.monotonic() + app_lease.REPLY_WINDOW)
    require(control.recv(2, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b"?")
    return end


class _Lease(app_lease.Lease):
    """Do not count a queued renewal echo as a completed one at retirement."""

    def __init__(self, control, verify):
        self.pending = threading.Event()
        super().__init__(control, verify)

    def _receive(self, code, deadline):
        frame = super()._receive(code, deadline)
        if code == b"N":
            self.pending.set()
        elif code == b"K":
            self.pending.clear()
        return frame


@contextmanager
def worker(channel, attempt, *, listener, inspector, gate, settings, app, plan, home, directory,
           startup=1500, spawn_lock=None):
    """Admit one signed child. Yield (process, check, withdrawn) only after the engine opens.

    The caller has verified the protected app and immutable inputs. gate()
    checks continuous ownership and returns the borrowed FD. settings() checks
    the app container. The caller must confirm HTTP readiness before publishing.
    """
    app_worker.unprivileged()
    grant = attempt.grant
    deadline = time.monotonic() + startup
    require(0 < startup <= threading.TIMEOUT_MAX)
    with attempt.connect(channel, issuer=False) as verify:
        spawn_lock = threading.Lock() if spawn_lock is None else spawn_lock
        admission = Admission(channel, grant, verify, deadline, spawn_lock=spawn_lock)
        locked = gate()

        def reserved():
            require(gate() == locked and listener.getsockname() == (service.HOST, grant.port))
            require(inspector.generation(listener) == grant.listener and settings() is None)

        reserved()
        with _control_pair() as (control, peer):
            child = lease = None
            stopping = threading.Event()
            callbacks = threading.Lock()
            try:
                with admission.reader(directory) as reader:
                    control_fd = peer.fileno()
                    fds = (listener.fileno(), control_fd, reader)
                    require(min(fds) > 2 and len(set(fds)) == 3)
                    app_worker._check_gate(locked, fds, subprocess.DEVNULL)
                    args = command(app, plan, grant.port, *fds, catalog_only=grant.catalog_only)
                    reserved()
                    verify(None)
                    left = deadline - time.monotonic()
                    require(left > 0 and spawn_lock.acquire(timeout=left))
                    try:
                        require(time.monotonic() < deadline)
                        child = subprocess.Popen(
                            args, cwd=home, pass_fds=(*fds, locked),
                            env={"HOME": str(home), "TMPDIR": str(home) + "/", "PATH": "/usr/bin:/bin"},
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    finally:
                        spawn_lock.release()
                    peer.close()
                # The controller no longer holds any copy of the reader.

                def identity():
                    require(not stopping.is_set())
                    reserved()
                    inspector.verify(child, args[0], listener, grant.listener, control_fd)

                def renew():
                    with callbacks:
                        identity()
                        admission.confirm()
                        identity()

                def check():
                    with callbacks:
                        lease.check()
                        identity()
                        admission.check()
                        lease.check()

                def withdrawn(timeout):
                    if not admission.withdrawn(timeout):
                        return False
                    # The issuer left deliberately. A missing engine receipt
                    # or an expired lease still fences this session.
                    with callbacks:
                        identity()
                        lease.check()
                        require(not lease.pending.is_set())
                        stopping.set()
                    return True

                end = _waiting(control, channel, deadline)
                identity()
                admission.deliver(child.pid, end)
                identity()
                require(time.monotonic() < end)
                lease = _Lease(control, renew)
                lease.start(timeout=deadline - time.monotonic())
                with callbacks:
                    identity()
                    admission.confirm(opened=True)
                check()
                yield child, check, withdrawn
            finally:
                exited = child is not None and child.poll() is not None and not stopping.is_set()
                stopping.set()
                # Release a pending exchange, even if the issuer stopped responding.
                with suppress(OSError):
                    channel.shutdown(socket.SHUT_RDWR)
                try:
                    if lease is not None:
                        lease.close()
                finally:
                    control.close()
                    peer.close()
                    if child is not None:
                        # The worker may still be draining the GPU. Never unlock
                        # the borrowed gate or start a replacement on a timeout.
                        result = child.wait()
                        # A slow verifier may outlive Lease.close's bounded join.
                        # It must finish before the holder can reuse this slot.
                        with callbacks:
                            reserved()
                            if exited and result != 0:
                                raise WorkerExited("worker exited before shutdown")
                            require(result == 0)


@contextmanager
def _control_pair():
    control, peer = socket.socketpair()
    with control, peer:
        yield control, peer
