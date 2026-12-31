"""Keep an unfinished start visible across process loss.

The system supervisor supplies a separately verified, private local state
directory under protected parents. This is independent of the holder's GPU
gate, the enrollment directory and the operator's maintenance locks.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import secrets
import stat

import asset_copy
from controller_protocol import require


_ACTIVE = "active"
_LOCK = fcntl.LOCK_EX | fcntl.LOCK_NB


def _private(st, mode):
    require(st.st_uid == os.geteuid() == os.getuid() and st.st_mode == mode)


def _directory(path, parent):
    info = os.fstat(parent)
    _private(info, stat.S_IFDIR | 0o700)
    require(path.resolve(strict=True) == path and os.path.samestat(path.lstat(), info))


def _file(fd):
    st = os.fstat(fd)
    _private(st, stat.S_IFREG | 0o600)
    require(st.st_nlink == 1)
    return st.st_dev, st.st_ino, st.st_ctime_ns, st.st_size


@contextmanager
def _open(directory, *, new=None):
    path = Path(directory)
    require(path.is_absolute() and path.resolve(strict=True) == path)
    parent = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _directory(path, parent)
        asset_copy._no_acl([path])
        name = _ACTIVE if new is None else "claim-" + secrets.token_hex(8)
        flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDONLY if new is None else os.O_CREAT | os.O_EXCL | os.O_RDWR)
        fd = os.open(name, flags, 0o600, dir_fd=parent)
        try:
            require(_file(fd)[0] == os.fstat(parent).st_dev)
            fcntl.flock(fd, _LOCK)
            if new is not None:
                try:
                    require(os.write(fd, new) == len(new))
                    os.fsync(fd)
                    _directory(path, parent)
                    asset_copy._publish(path / name, path / _ACTIVE)
                except BaseException:
                    os.unlink(name, dir_fd=parent)
                    raise
                os.fsync(parent)
            yield path, parent, fd
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def payload(boot, attempt=None):
    require(type(boot) is str and re.fullmatch("[a-f0-9]{32}", boot))
    if attempt is None:
        return f"1 {boot}\n".encode("ascii")
    require(type(attempt) is str and re.fullmatch("[a-f0-9]{8}", attempt))
    return f"2 {boot} {attempt}\n".encode("ascii")


def _seal(path, parent, fd, data):
    asset_copy._no_acl([path / _ACTIVE])
    original = _file(fd)

    def check():
        _directory(path, parent)
        require(_file(fd) == original and os.pread(fd, len(data) + 1, 0) == data)
        current = os.stat(_ACTIVE, dir_fd=parent, follow_symlinks=False)
        require(os.path.samestat(current, os.fstat(fd)))

    check()
    return check


def _clear(check, parent, retired):
    # Administrative exclusion and the kernel lock cover the final
    # identity check and unlink. A callback result must be explicit.
    check()
    require(retired() is None)
    check()
    os.unlink(_ACTIVE, dir_fd=parent)
    os.fsync(parent)


@contextmanager
def claim(directory, boot, retired, *, attempt=None):
    """Acquire before any loan or grant. Clear only after verified retirement.

    Publish only a complete record. Preserve it after any interrupted loan.
    Unlink commits retirement. A later directory-sync error needs a fresh
    observation under exclusion, never an automatic retry.
    The body gets a bounded local check for use at every approval.
    """
    require(callable(retired))
    data = payload(boot, attempt)
    with _open(directory, new=data) as (path, parent, fd):
        check = _seal(path, parent, fd, data)
        yield check
        _clear(check, parent, retired)


def reconcile(directory, previous_boot, expected, retired, *, attempt=None):
    """Clear one reviewed stale marker under independent administrative exclusion.

    Supply the prior boot and (device, inode, ctime_ns, size) from the
    observed incident. The site first rules out every competing start,
    proves route withdrawal, worker absence and gate release, then repeats
    those checks in retired. A successful return never grants a launch.
    """
    data = payload(previous_boot, attempt)
    require(type(expected) is tuple and len(expected) == 4 and all(type(n) is int for n in expected))
    with _open(directory) as (path, parent, fd):
        require(_file(fd) == expected)
        _clear(_seal(path, parent, fd, data), parent, retired)
