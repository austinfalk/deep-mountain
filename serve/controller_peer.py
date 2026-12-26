"""Authenticate a direct Darwin Unix stream without reading protocol data.

Darwin records credentials at listen/connect. The caller must independently
verify the running jobs, compare the returned identity at each check and
never transfer the connected socket to another process.
"""
import ctypes
from functools import cache
import select
import socket
import sys
from typing import NamedTuple


# Darwin sys/un.h. These options are not exported by all Python builds.
_SOL_LOCAL = 0
_LOCAL_PEERPID = 2
_LOCAL_PEERTOKEN = 6


class Refused(ValueError):
    """The operating system could not establish the expected local peer."""


class Peer(NamedTuple):
    pid: int
    uid: int
    gid: int
    pidversion: int


class _AuditToken(ctypes.Structure):
    # mach/message.h defines the size. Only libbsm interprets the fields.
    _fields_ = [("val", ctypes.c_uint * 8)]


@cache
def _apis():
    # Load the two libraries once, on Darwin and only when needed.
    getpeereid = ctypes.CDLL(None).getpeereid
    getpeereid.argtypes = (ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint))
    getpeereid.restype = ctypes.c_int
    lib = ctypes.CDLL("/usr/lib/libbsm.dylib")
    for name in ("pid", "euid", "egid", "pidversion", "asid"):
        fn = getattr(lib, "audit_token_to_" + name)
        fn.argtypes = (_AuditToken,)
        fn.restype = ctypes.c_uint if name in ("euid", "egid") else ctypes.c_int
    return getpeereid, lib


def _identity(channel, audit_session):
    getpeereid, lib = _apis()
    uid, gid = ctypes.c_uint(), ctypes.c_uint()
    if getpeereid(channel.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
        raise Refused("missing peer credentials")
    pid = channel.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID)
    raw = channel.getsockopt(_SOL_LOCAL, _LOCAL_PEERTOKEN, ctypes.sizeof(_AuditToken))
    if len(raw) != ctypes.sizeof(_AuditToken):
        raise Refused("missing peer audit token")
    token = _AuditToken.from_buffer_copy(raw)
    if audit_session is not None and lib.audit_token_to_asid(token) != audit_session:
        raise Refused("peer belongs to a different login session")
    identity = Peer(lib.audit_token_to_pid(token), lib.audit_token_to_euid(token),
                    lib.audit_token_to_egid(token), lib.audit_token_to_pidversion(token))
    if identity[:3] != (pid, uid.value, gid.value) or identity.pidversion <= 0:
        raise Refused("inconsistent peer identity")
    return identity


def verify(channel, *, pid, uid, gid, audit_session=None):
    """Require a private, connected, bidirectional stream with one named endpoint."""
    if (sys.platform != "darwin" or type(channel) is not socket.socket
            or type(pid) is not int or not 1 < pid < 2**31
            or (audit_session is not None and
                (type(audit_session) is not int or not 0 < audit_session < 2**32 - 1))
            or any(type(n) is not int or not 0 <= n < 2**32 - 1 for n in (uid, gid))):
        raise Refused("expected a Darwin socket and a specific peer")
    try:
        # getpeername fails on listeners. Darwin Unix sockets can reject SO_ACCEPTCONN.
        fd = channel.fileno()
        if (fd < 3 or channel.get_inheritable() or channel.family != socket.AF_UNIX
                or channel.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
                or bool(channel.getsockname()) == bool(channel.getpeername())):
            raise Refused("expected a named local connection")
        observed = _identity(channel, audit_session)
        poll = select.poll()
        poll.register(fd, select.POLLIN | select.POLLOUT)
        # Reject hangup, error or backpressure without peeking at ancillary data.
        events = poll.poll(0)
        if (observed[:3] != (pid, uid, gid) or channel.fileno() != fd or len(events) != 1
                or events[0][1] not in (select.POLLOUT, select.POLLOUT | select.POLLIN)):
            raise Refused("peer unavailable or changed")
        return observed
    except (AttributeError, OSError, OverflowError, ctypes.ArgumentError):
        raise Refused("cannot inspect local peer") from None
