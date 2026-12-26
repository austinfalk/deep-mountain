"""Borrow the protected gate and the launchd socket for one restricted trial.

The caller must verify the launchd domain, exact job, sole Sockets entry, account
and groups, release, local volume, maintenance hold and old worker absence.
Require a fresh one-use decision before each start. Pass verify_gate() in
pass_fds, keep this context through child exit, and never unlock the shared
file description. Neither a free gate nor launchd demand authorizes a start.
"""
from contextlib import ExitStack, contextmanager
import ctypes
import errno
import fcntl
import os
from pathlib import Path
import socket
import stat
import sys

from app_worker import HOST, Refused, unprivileged

GATE = Path("/private/var/db/deep-mountain/gate")
SOCKET_NAME = b"Trial"
PORT = 19876
_EXCLUSIVE = fcntl.LOCK_EX | fcntl.LOCK_NB


def _system():
    if sys.platform != "darwin":
        raise Refused("restricted activation requires macOS")
    unprivileged()
    if os.getgid() == 0 or os.getppid() != 1:
        raise Refused("expected an unprivileged child of launchd")
    return ctypes.CDLL(None, use_errno=True)


def _no_acl(lib, fd):
    lib.acl_get_fd_np.argtypes = (ctypes.c_int, ctypes.c_int)
    lib.acl_get_fd_np.restype = ctypes.c_void_p
    lib.acl_free.argtypes = (ctypes.c_void_p,)
    ctypes.set_errno(0)
    acl = lib.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
    if acl:
        lib.acl_free(acl)
    if acl or ctypes.get_errno() != errno.ENOENT:
        raise Refused("unexpected or unreadable gate ACL")


@contextmanager
def _walk(lib):
    """Pin each physical component. Independently reopen the path at each check."""
    group = os.getgid()
    chain = []
    parent = None
    with ExitStack() as handles:
        for name in GATE.parts:
            leaf = name == GATE.name
            gid = group if leaf or name == GATE.parent.name else 0
            mode = stat.S_IFREG | 0o640 if leaf else stat.S_IFDIR | (0o750 if gid else 0o755)
            before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if (before.st_uid, before.st_gid, before.st_mode) != (0, gid, mode):
                raise Refused("unsafe gate or parent")
            flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
            fd = os.open(name, flags | (os.O_NONBLOCK if leaf else os.O_DIRECTORY), dir_fd=parent)
            handles.callback(os.close, fd)
            item = os.fstat(fd)
            if (fd < 3 or not os.path.samestat(before, item) or
                    (item.st_uid, item.st_gid, item.st_mode) != (0, gid, mode)):
                raise Refused("gate or parent changed")
            _no_acl(lib, fd)
            if leaf and (item.st_nlink != 1 or item.st_dev != chain[-1][0]):
                raise Refused("unsafe gate file")
            chain.append((item.st_dev, item.st_ino))
            parent = fd
        yield fd, chain


@contextmanager
def open_gate(path):
    """Borrow a read-only descriptor. Contention raises BlockingIOError."""
    if Path(path) != GATE:
        raise Refused("unexpected gate path")
    lib = _system()
    with _walk(lib) as (fd, original):
        fcntl.flock(fd, _EXCLUSIVE)
        live = True

        def verify_gate():
            if not live:
                raise Refused("gate closed")
            with _walk(lib) as (probe, current):
                if current != original or not os.path.samestat(os.fstat(fd), os.fstat(probe)):
                    raise Refused("gate identity changed")
                # A second open must contend. Reasserting on the original
                # description alone could silently reacquire a lost lock.
                try:
                    fcntl.flock(probe, _EXCLUSIVE)
                except BlockingIOError:
                    fcntl.flock(fd, _EXCLUSIVE)
                    return fd
                raise Refused("gate lock lost")

        try:
            verify_gate()
            yield verify_gate
        finally:
            live = False


def _descriptors(lib):
    ptr = ctypes.POINTER(ctypes.c_int)()
    count = ctypes.c_size_t()
    lib.launch_activate_socket.argtypes = (ctypes.c_char_p, ctypes.POINTER(type(ptr)), ctypes.POINTER(ctypes.c_size_t))
    lib.launch_activate_socket.restype = ctypes.c_int
    lib.free.argtypes = (ctypes.c_void_p,)
    lib.free.restype = None
    rc = lib.launch_activate_socket(SOCKET_NAME, ctypes.byref(ptr), ctypes.byref(count))
    try:
        return rc, tuple(ptr[i] for i in range(count.value)) if ptr else ()
    finally:
        if ptr:
            lib.free(ptr)


@contextmanager
def activate(inspector):
    """Consume the sole Trial descriptor once. Inspector checks the Darwin TCP listen state."""
    rc, fds = _descriptors(_system())
    with ExitStack() as pending:
        for fd in set(fds):
            if fd >= 0:
                pending.callback(os.close, fd)
        if rc:
            raise OSError(rc, "launchd socket activation failed")
        if len(fds) != 1 or fds[0] < 3:
            raise Refused("expected exactly one trial socket")
        listener = socket.socket(fileno=fds[0])
        pending.pop_all()  # socket now owns the descriptor
    with listener:
        listener.set_inheritable(False)
        if (listener.family != socket.AF_INET or listener.type != socket.SOCK_STREAM
                or listener.getsockname() != (HOST, PORT)
                or listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT)):
            raise Refused("unexpected trial listener")
        listener.setblocking(False)
        if not inspector.generation(listener):
            raise Refused("unconfirmed trial listener")
        yield listener
