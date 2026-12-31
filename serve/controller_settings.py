"""Remove only an interrupted worker's exact settings under the caller's worker lock."""
from contextlib import ExitStack
import ctypes
import errno
import os
from pathlib import Path
import stat
import sys


def _require(ok):
    if not ok:
        raise ValueError("cannot verify interrupted model settings")


def _no_acl(fd):
    if sys.platform == "darwin":
        lib = ctypes.CDLL(None, use_errno=True)
        lib.acl_get_fd_np.restype = ctypes.c_void_p
        ctypes.set_errno(0)
        acl = lib.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
        if acl:
            lib.acl_free(ctypes.c_void_p(acl))
        _require(not acl and ctypes.get_errno() == errno.ENOENT)
    else:
        _require(not any(name.startswith("system.posix_acl_") for name in os.listxattr(fd)))


def clear(home, expected, uid):
    """The caller verifies the installation, interrupted boot and exclusive gate."""
    _require(os.getuid() == os.geteuid() == uid > 0 and home.is_absolute() and home.resolve(strict=True) == home)
    _require(type(expected) is bytes and 0 < len(expected) <= 1048576)
    folder = home / "Library/Containers/local.deepmountain.engine/Data/.mlx-serve"
    name = "model-settings.json"
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with ExitStack() as stack:
        parent = None
        for part in (home, *folder.relative_to(home).parts):
            try:
                parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            except FileNotFoundError:
                if part == ".mlx-serve":
                    return
                raise
            stack.callback(os.close, parent)
            info = os.fstat(parent)
            _require(info.st_uid == uid and not info.st_mode & 0o022)
        _no_acl(parent)
        try:
            original = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return
        _require(original.st_uid == uid and original.st_mode == stat.S_IFREG | 0o600
                 and original.st_nlink == 1 and original.st_size == len(expected))
        fd = os.open(name, flags, dir_fd=parent)
        stack.callback(os.close, fd)
        _require(os.path.samestat(original, os.fstat(fd)))
        _no_acl(fd)
        _require(os.pread(fd, len(expected) + 1, 0) == expected)
        _require(folder.resolve(strict=True) == folder and os.path.samestat(info, folder.lstat()))
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        _require(os.path.samestat(original, current) and original.st_ctime_ns == current.st_ctime_ns)
        os.unlink(name, dir_fd=parent)
        os.fsync(parent)


if __name__ == "__main__":
    home, uid = sys.argv[1:]
    _require(os.getgid() == os.getegid() == int(uid))
    clear(Path(home), sys.stdin.buffer.read(1048577), int(uid))
