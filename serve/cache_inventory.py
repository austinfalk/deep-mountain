"""Read the stopped engine's two cache leaves under the service identity."""
import ctypes
import errno
import hashlib
import os
import re
import stat
import struct
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

METAL = "com.dalcu.mlx-core.mlx-serve"
MARKERS = "mlx-serve-warm"
_METAL_DIRS = {"com.apple.metal", "com.apple.metalfe", "com.apple.gpuarchiver"}
_ADMIN = 0
_MAX_ENTRIES = 1024
_LIB = ctypes.CDLL(None, use_errno=True)


def canonical(raw):
    if not isinstance(raw, str) or not re.fullmatch(
            r"(?:/private)?/var/folders/[A-Za-z0-9_-]{2}/[A-Za-z0-9_-]{30}/C/?", raw):
        raise ValueError("invalid Darwin cache directory")
    return "/private" + raw.removeprefix("/private").removesuffix("/")


def _local_apfs(fd):
    # Darwin 64-bit struct statfs (sys/mount.h), through f_fstypename.
    buf = ctypes.create_string_buffer(4096)
    if _LIB.fstatfs(fd, buf):
        raise OSError(ctypes.get_errno(), "cannot inspect cache filesystem")
    flags, name = struct.unpack_from("=I4x16s", buf, 64)
    if not flags & 0x1000 or name.rstrip(b"\0") != b"apfs":  # MNT_LOCAL
        raise ValueError("expected local APFS cache")


def _attributes(fd, marker):
    if sys.platform == "darwin":
        _LIB.acl_get_fd_np.restype = ctypes.c_void_p
        ctypes.set_errno(0)
        acl = _LIB.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
        if acl:
            _LIB.acl_free(ctypes.c_void_p(acl))
        if acl or ctypes.get_errno() != errno.ENOENT:
            raise ValueError("unexpected or unreadable cache ACL")
        if marker:
            buf = ctypes.create_string_buffer(128)
            size = _LIB.flistxattr(fd, buf, len(buf), 0)
            if size < 0 or buf.raw[:size] not in (b"", b"com.apple.provenance\0"):
                raise ValueError("unexpected marker attributes")
    else:  # Portable fixtures. The service entry point requires Darwin.
        names = os.listxattr(fd)
        if (marker and names) or any(x.startswith("system.posix_acl_") for x in names):
            raise ValueError("unexpected cache attributes")


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def _entry(parent, name, uid, gid=None, *, mode=None, directory=True, marker=False):
    def current():
        return os.stat(name, dir_fd=parent, follow_symlinks=False)

    s = current()
    if (s.st_uid != uid or (gid is not None and s.st_gid != gid) or s.st_mode & 0o7022
            or (mode is not None and stat.S_IMODE(s.st_mode) != mode)
            or (directory and not stat.S_ISDIR(s.st_mode))
            or (not directory and (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_mode & 0o111))):
        raise ValueError("unsafe cache type, owner, mode or link count")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
    try:
        if _stamp(s) != _stamp(os.fstat(fd)):
            raise ValueError("cache entry replaced before open")
        _attributes(fd, marker)
        yield fd, s
        # Shared system ancestors can have unrelated activity. Recheck their
        # identity and permissions, and all metadata inside our own two trees.
        fields = 5 if gid is None else None
        if any(_stamp(t)[:fields] != _stamp(s)[:fields] for t in (current(), os.fstat(fd))):
            raise ValueError("cache changed during verification")
    finally:
        os.close(fd)


def _names(fd, limit):
    names = []
    with os.scandir(fd) as entries:
        for item in entries:
            if len(names) >= limit:
                raise ValueError("too many cache entries")
            names.append(item.name)
    return sorted(names)


def _metal(fd, uid, gid, device, empty):
    digest = hashlib.sha256()
    total = entries = 0

    def walk(parent, depth):
        nonlocal total, entries
        if depth > 7:
            raise ValueError("Metal cache too deep")
        for name in _names(parent, 0 if empty else _MAX_ENTRIES - entries):
            entries += 1
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            folder = stat.S_ISDIR(info.st_mode)
            if entries > _MAX_ENTRIES or (depth == 0 and (not folder or name not in _METAL_DIRS)):
                raise ValueError("unexpected Metal cache layout")
            with _entry(parent, name, uid, gid, directory=folder) as (child, s):
                if s.st_dev != device or not os.path.samestat(info, s):
                    raise ValueError("unexpected Metal cache identity")
                digest.update(repr((depth, name, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns)).encode())
                if folder:
                    walk(child, depth + 1)
                    continue
                total += s.st_size
                if s.st_size > 2**30 or total > 2**31:
                    raise ValueError("Metal cache too large")
                remaining = s.st_size
                while remaining:
                    chunk = os.read(child, min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ValueError("short Metal cache read")
                    digest.update(chunk)
                    remaining -= len(chunk)
    walk(fd, 0)
    if not empty and not total:
        raise ValueError("missing Metal cache data")
    return digest.hexdigest()


def _inventory(parent, uid, gid, phase, count):
    if (phase not in ("warmup", "populated", "reuse", "complete")
            or type(count) is not int or not 1 <= count <= _MAX_ENTRIES):
        raise ValueError("invalid cache phase or model count")
    sealed = phase in ("reuse", "complete")
    owner = _ADMIN if sealed else uid
    empty = phase == "warmup"
    device = os.fstat(parent).st_dev
    with _entry(parent, METAL, uid, gid, mode=0o700) as (metal, ms), \
            _entry(parent, MARKERS, owner, gid, mode=0o750 if sealed else 0o700, marker=True) as (markers, ws):
        if ms.st_dev != device or ws.st_dev != device:
            raise ValueError("unexpected cache mount")
        roots = [[s.st_dev, s.st_ino, getattr(s, "st_birthtime", None)] for s in (os.fstat(parent), ms, ws)]
        files = {}
        for name in _names(markers, 0 if empty else count):
            if not re.fullmatch(r"[0-9a-f]{16}\.full", name):
                raise ValueError("unexpected warm-up marker")
            with _entry(markers, name, owner, gid, mode=0o640 if sealed else 0o600,
                        directory=False, marker=True) as (_, s):
                if s.st_size or s.st_dev != device:
                    raise ValueError("expected empty warm-up marker on the cache volume")
                files[name] = [s.st_ino, s.st_mtime_ns]
        if not empty and len(files) != count:
            raise ValueError("missing warm-up markers")
        return {"roots": roots, "markers": files, "metal": _metal(metal, uid, gid, device, empty)}


def snapshot(directory, uid, gid, phase, count):
    """Call with the job stopped and the service gate held throughout the handoff."""
    if (sys.platform != "darwin" or not uid or not gid or uid != os.getuid() or uid != os.geteuid()
            or gid != os.getgid() or gid != os.getegid()):
        raise ValueError("expected the unprivileged macOS service identity")
    expected = canonical(directory)
    actual = subprocess.check_output(["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"], text=True,
                                     env={"LC_ALL": "C"}, timeout=10)
    if canonical(actual.removesuffix("\n")) != expected:
        raise ValueError("wrong service cache directory")
    with ExitStack() as stack:
        parent = None
        parts = Path(expected).parts
        for i, name in enumerate(parts):
            owner = uid if i >= len(parts) - 2 else _ADMIN
            parent, _ = stack.enter_context(_entry(parent, name, owner, mode=0o700 if name == "C" else None))
        _local_apfs(parent)
        return _inventory(parent, uid, gid, phase, count)
