"""Darwin observations for a supervisor separate from both controller jobs.

Build controller_observe.c and app_identity.c into one private library.
The caller verifies its protected location and digest *before* loading it.
Use the kernel's physical executable paths, including the interpreter for
the holder. Check job registrations, signed inputs, boot, gate, issuer and
the owner's reservation separately throughout the attempt. No observation
here discovers an account, grants a start or proves another worker absent.
"""
import ctypes
import os
from pathlib import Path
import socket
import sys
import threading
import time

import app_worker
from controller_protocol import Grant, Identity, Refused, require


class Inspector:
    """Observe a launchd job or local socket before worker admission."""
    def __init__(self, library):
        path = Path(library)
        require(sys.platform == "darwin" and path.resolve(strict=True) == path and path.is_file())
        self.lib = ctypes.CDLL(os.fspath(path))
        integer, uid, wide = ctypes.c_int, ctypes.c_uint32, ctypes.c_uint64
        self.lib.dm_listener.argtypes = [integer] * 3
        self.lib.dm_listener.restype = wide
        self.lib.dm_started.argtypes = [integer, integer, uid, uid, ctypes.c_char_p]
        self.lib.dm_started.restype = wide
        self.lib.dm_empty_reader.argtypes = [integer, integer, uid, uid, wide]
        self.lib.dm_empty_reader.restype = integer
        self.lib.dm_connected.argtypes = [integer] * 3
        self.lib.dm_connected.restype = integer

    def job_start(self, pid, uid, gid, executable, *, launcher=None, registered=None):
        """Pin the birth of a non-root launchd job at its final executable.

        launchd can publish the PID before either interpreter image can
        be observed. During bootstrap only, recheck the registered job
        while waiting. Never authorize a launcher or an unknown image.
        """
        Identity(pid, uid, gid)  # Validate before conversion to native widths.
        job = pid, 1, uid, gid
        image = _executable(executable)
        path = _executable(launcher) if launcher is not None else None
        require(path != image and (registered is None or path and callable(registered)))
        began = 0
        end = time.monotonic() + 2
        while True:
            stamp = self.lib.dm_started(*job, image)
            require(time.monotonic() < end)
            if stamp:
                require(not began or stamp == began)
                return stamp
            require(path is not None)
            current = self.lib.dm_started(*job, path)
            if current:
                require(not began or current == began)
                began = current
            else:
                require(registered is not None)
            if registered is not None:
                require(registered() == pid)
            time.sleep(.02)

    def generation(self, listener):
        require(type(listener) is socket.socket and listener.fileno() >= 3
                and listener.family == socket.AF_INET and listener.type == socket.SOCK_STREAM
                and not listener.get_inheritable() and not os.get_blocking(listener.fileno())
                and not listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT))
        host, port = listener.getsockname()
        require(host == app_worker.HOST and 1024 < port <= 65535)
        value = self.lib.dm_listener(os.getpid(), listener.fileno(), port)
        require(value > 0)
        return value


def _executable(path):
    require(Path(path).is_absolute() and ".." not in Path(path).parts)
    raw = os.fsencode(path)
    require(b"\x00" not in raw)
    return raw


class Observer:
    """One per grant. Reject changes even when a PID or descriptor number is reused.

    The holder keeps its listener in the same FD inherited by the worker.
    Review the holder first, then corroborate the direct child and match
    its reader exactly once, before allowing the issuer to fill the file.
    """
    def __init__(self, library, grant, *, holder_executable, worker_executable, listener_fd):
        require(type(grant) is Grant and not grant.catalog_only
                and type(listener_fd) is int and 2 < listener_fd < 2**31)
        self._grant = grant
        self._fd = listener_fd
        self._holder = _executable(holder_executable)
        self._worker = _executable(worker_executable)
        self._lib = Inspector(library).lib
        self._sandbox = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
        self._sandbox.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self._sandbox.restype = ctypes.c_int
        self._lock = threading.Lock()
        self._started = self._inspect(grant.holder.pid, 1, self._holder)
        self._child = None
        self._confirmed = False

    def _inspect(self, pid, parent, executable):
        job = self._grant.holder
        stamp = self._lib.dm_started(pid, parent, job.uid, job.gid, executable)
        require(stamp and self._lib.dm_listener(pid, self._fd, self._grant.port) == self._grant.listener)
        if parent != 1:
            for operation in (None, b"network-bind", b"network-outbound"):
                require(self._sandbox(pid, operation, 0) == 1)
        require(self._lib.dm_started(pid, parent, job.uid, job.gid, executable) == stamp)
        return stamp

    def _check(self, grant, pid):
        require(type(grant) is Grant and grant == self._grant)
        holder = grant.holder.pid
        require(self._inspect(holder, 1, self._holder) == self._started)
        if pid is None:
            require(self._child is None)
            return
        require(type(pid) is int and 1 < pid < 2**31 and pid not in (holder, grant.issuer.pid))
        require(self._child is None or self._child[0] == pid)
        stamp = self._inspect(pid, holder, self._worker)
        require(self._child is None or self._child == (pid, stamp))
        self._child = pid, stamp

    def review(self, grant, pid, connected=None):
        """Accept a local probe socket or its port from an authenticated issuer."""
        with self._lock:
            self._check(grant, pid)
            if connected is None:
                return
            require(pid is not None and self._confirmed)
            port = connected
            if type(connected) is socket.socket:
                require(connected.family == socket.AF_INET and connected.type == socket.SOCK_STREAM
                        and connected.getpeername() == (app_worker.HOST, grant.port))
                host, port = connected.getsockname()
                require(host == app_worker.HOST)
            require(type(port) is int and 1024 < port <= 65535 and port != grant.port)
            end = time.monotonic() + 1
            while True:
                result = self._lib.dm_connected(pid, grant.port, port)
                require(time.monotonic() < end and result in (0, 1))
                if result:
                    break
                time.sleep(.01)  # connect can return before the server accepts.
            self._check(grant, pid)

    def confirm_reader(self, grant, pid, fd, identity):
        """Confirm the empty, unlinked read end of the issuer's exact writer."""
        with self._lock:
            require(self._child is not None and not self._confirmed and pid is not None)
            require(type(fd) is int and 2 < fd < 2**31 and fd != self._fd
                    and type(identity) is tuple and len(identity) == 2)
            device, inode = identity
            require(type(device) is int and 0 < device < 2**32 and type(inode) is int and 0 < inode < 2**64)
            self._check(grant, pid)
            require(self._lib.dm_empty_reader(pid, fd, grant.holder.uid, device, inode) == 1)
            self._check(grant, pid)
            self._confirmed = True
