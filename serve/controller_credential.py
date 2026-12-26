"""One-use credential handoff on an already authenticated local stream.

The holder creates the service-owned empty reader and relinquishes its
independent writer. The issuer fills only after corroborating the waiting
child and the file identity. No login file crosses the boundary. Without
MSG_CMSG_CLOEXEC the issuer must exclude process creation during receipt.
The caller authenticates peers and sequences messages without pipelining.
"""
from array import array
from contextlib import contextmanager, ExitStack
import fcntl
import os
from pathlib import Path
import re
import secrets
import select
import socket
import stat
import sys
import threading

import asset_copy


class Refused(ValueError):
    """Discard this attempt and its channel."""


def _check(fd, owner, *, write=False, size=0):
    if type(fd) is not int or fd < 3 or type(owner) is not int or os.get_inheritable(fd):
        raise Refused("invalid descriptor")
    st = os.fstat(fd)
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    # Linux F_GETFL preserves O_NOFOLLOW and the kernel large-file bit
    # (even where libc defines O_LARGEFILE as zero on a 64-bit build).
    if sys.platform == "linux":
        flags &= ~(os.O_NOFOLLOW | 0x8000)
    elif sys.platform == "darwin" and write and size:
        # Darwin reports FWASWRITTEN after a successful write. Never allow
        # this bit on the incoming empty descriptor or on the reader.
        flags &= ~0x10000
    if (st.st_mode != stat.S_IFREG | 0o600 or st.st_uid != owner or st.st_nlink or st.st_size != size
            or flags != (os.O_WRONLY if write else os.O_RDONLY)
            or os.lseek(fd, 0, os.SEEK_CUR) != (size if write else 0)):
        raise Refused("invalid credential file")
    return st


class _File:
    def __init__(self, original):
        self._original = original
        self._lock = threading.Lock()

    @property
    def identity(self):
        return self._original.st_dev, self._original.st_ino

    def _verify(self, fd, *, write=False, size=0):
        info = _check(fd, self._original.st_uid, write=write, size=size)
        if (not os.path.samestat(self._original, info)
                or (size == 0 and self._original.st_ctime_ns != info.st_ctime_ns)):
            raise Refused("credential file changed")


class _Ticket(_File):
    def __init__(self, reader, writer):
        super().__init__(_check(reader, os.getuid()))
        self.reader = reader
        self._writer = writer
        self._verify(writer.fileno(), write=True)

    def empty(self):
        self._verify(self.reader)

    def send_writer(self, channel):
        """Close the holder's writer on every outcome, including failed transfer."""
        with self._lock:
            if self._writer.closed:
                raise Refused("credential attempt ended")
            with self._writer as writer:
                _stream(channel)
                self.empty()
                fd = writer.fileno()
                self._verify(fd, write=True)
                rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [fd]))]
                if channel.sendmsg([b"F"], rights) != 1:
                    raise Refused("incomplete descriptor transfer")


class _Writer(_File):
    def __init__(self, writer, original):
        super().__init__(original)
        self._writer = writer

    def fill(self, token):
        """Consume the attempt even on invalid input. Call only after authorization."""
        with self._lock:
            if self._writer.closed:
                raise Refused("credential attempt ended")
            with self._writer as writer:
                if (type(token) is not str or not 0 < len(token) < 4096
                        or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token)):
                    raise Refused("invalid bearer value")
                raw = token.encode("ascii")
                fd = writer.fileno()
                self._verify(fd, write=True)
                try:
                    if os.write(fd, raw) != len(raw):
                        raise Refused("incomplete credential")
                    self._verify(fd, write=True, size=len(raw))
                except BaseException:
                    os.ftruncate(fd, 0)
                    raise


@contextmanager
def pending(directory):
    """Create independent open descriptions and unlink while still empty."""
    directory = Path(directory)
    if directory.resolve(strict=True) != directory or os.getuid() != os.geteuid():
        raise Refused("expected physical holder directory and service identity")
    with ExitStack() as files:
        parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(parent)
            if (st.st_mode != stat.S_IFDIR | 0o700 or st.st_uid != os.getuid()
                    or not os.path.samestat(directory.lstat(), st)):
                raise Refused("unsafe holder directory")
            asset_copy._no_acl([directory])
            name = secrets.token_hex(16)
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            try:
                writer = files.enter_context(os.fdopen(fd, "wb", buffering=0))
                reader = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                files.callback(os.close, reader)
            finally:
                os.unlink(name, dir_fd=parent)
        finally:
            os.close(parent)
        os.set_blocking(reader, True)
        yield _Ticket(reader, writer)


def _stream(channel):
    if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
        raise Refused("expected a local stream")


@contextmanager
def receive_writer(channel, owner_uid):
    """Borrow only the empty service-owned write end, never a reader."""
    _stream(channel)
    width = array("i").itemsize
    # Darwin can install descriptors even beyond a truncated ancillary buffer.
    # Allow space for every possible descriptor, then reject extras and close all.
    # Linux caps a single SCM_RIGHTS transfer at 253 descriptors.
    limit = os.sysconf("SC_OPEN_MAX") if sys.platform == "darwin" else 253
    if limit < 1:
        raise Refused("unknown descriptor limit")
    cloexec = getattr(socket, "MSG_CMSG_CLOEXEC", 0)
    with ExitStack() as files:
        data, messages, flags, _ = channel.recvmsg(2, limit * socket.CMSG_SPACE(width), cloexec)
        fds = []
        for level, kind, payload in messages:
            if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                for fd in array("i", payload[:len(payload) // width * width]):
                    files.callback(os.close, fd)
                    fds.append(fd)
        if (data != b"F" or flags & ~int(cloexec) or len(messages) != 1 or len(fds) != 1
                or len(messages[0][2]) != width):
            raise Refused("invalid credential transfer")
        fd, = fds
        os.set_inheritable(fd, False)
        original = _check(fd, owner_uid, write=True)
        if select.select([channel], [], [], 0)[0]:
            raise Refused("unexpected data or closure during credential transfer")
        with os.fdopen(fd, "wb", buffering=0) as writer:
            files.pop_all()  # The FileIO object now owns the sole received descriptor.
            yield _Writer(writer, original)
