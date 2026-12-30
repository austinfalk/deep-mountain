"""Create fresh entries below protected parents. The caller owns rollback and publication."""
from contextlib import ExitStack
import ctypes
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

import app_protected
import app_reservation

_LIB = ctypes.CDLL(None, use_errno=True)
_ROOT = 0
# Darwin sys/fcntl.h. O_SYMLINK opens the link itself for metadata checks.
_NOFOLLOW_ANY = 0x20000000
_SYMLINK = 0x00200000


def _check(ok):
    if not ok:
        raise ValueError("unexpected protected copy or source metadata")


def _stamp(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_uid, st.st_gid,
            st.st_ctime_ns, st.st_nlink, st.st_flags)


def _open(stack, name, parent=None, kind=stat.S_IFDIR):
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _check(stat.S_IFMT(before.st_mode) == kind)
    flags = os.O_DIRECTORY if kind == stat.S_IFDIR else os.O_NONBLOCK
    if kind == stat.S_IFLNK:
        flags |= _SYMLINK
    fd = os.open(name, os.O_RDONLY | _NOFOLLOW_ANY | flags, dir_fd=parent)
    stack.callback(os.close, fd)
    _check(fd >= 3 and _stamp(before) == _stamp(os.fstat(fd)))
    return fd


def _secure(fd, uid, gid, mode):
    st = os.fstat(fd)
    _check(fd >= 3 and (st.st_uid, st.st_gid, st.st_mode) == (uid, gid, mode))
    _check(stat.S_ISDIR(mode) or (st.st_nlink == 1 and not st.st_flags))
    app_reservation._no_acl(_LIB, fd)
    return st


def _attrs(fd):
    # Include compressed data. As in app_assets, permit only system provenance.
    allowed = b"com.apple.provenance\0"
    names = ctypes.create_string_buffer(len(allowed))
    listing = _LIB.flistxattr
    listing.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
    listing.restype = ctypes.c_ssize_t
    size = listing(fd, names, len(names), 0x0020)  # XATTR_SHOWCOMPRESSION
    _check(size == 0 or (size == len(allowed) and names.raw == allowed))


def _set(fd, uid, gid, mode):
    os.fchown(fd, uid, gid)
    os.fchmod(fd, stat.S_IMODE(mode))
    _secure(fd, uid, gid, mode)
    _attrs(fd)


def _parent(stack, path):
    _check(sys.platform == "darwin" and path.is_absolute() and ".." not in path.parts and path.name)
    return _open(stack, path.parent)


def mkdir(path, uid, gid, bits):
    with ExitStack() as stack:
        parent = _parent(stack, path)
        os.mkdir(path.name, 0o700, dir_fd=parent)
        _set(_open(stack, path.name, parent), uid, gid, stat.S_IFDIR | bits)


def put(path, data, uid, gid, bits):
    with ExitStack() as stack:
        parent = _parent(stack, path)
        fd = os.open(path.name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        with os.fdopen(fd, "w+b") as stream:
            stream.write(data)
            stream.flush()
            _set(fd, uid, gid, stat.S_IFREG | bits)
            os.fsync(fd)
            _check(os.pread(fd, len(data) + 1, 0) == data)


def _clone(src, dst, name, mode, digest, uid, gid, group):
    with ExitStack() as stack:
        origin = _open(stack, name, src, stat.S_IFREG)
        st = _secure(origin, uid, gid, stat.S_IFREG | mode)
        _check(st.st_dev == os.fstat(dst).st_dev)
        _attrs(origin)
        if _LIB.fclonefileat(origin, dst, os.fsencode(name), 0x0002):  # CLONE_NOOWNERCOPY
            raise OSError(ctypes.get_errno(), "APFS clone failed")
        fd = _open(stack, name, dst, stat.S_IFREG)
        clone = os.fstat(fd)
        _check(clone.st_uid == _ROOT and clone.st_nlink == 1 and not clone.st_flags
               and clone.st_size == st.st_size and not os.path.samestat(st, clone))
        _check(_stamp(st) == _stamp(os.fstat(origin))
               == _stamp(os.stat(name, dir_fd=src, follow_symlinks=False)))
        _set(fd, _ROOT, group, stat.S_IFREG | (0o550 if mode == 0o700 else 0o440))
        sha = hashlib.sha256()
        for chunk in iter(lambda: os.read(fd, 4 * 1024 * 1024), b""):
            sha.update(chunk)
        if sha.hexdigest() != digest:
            raise ValueError("protected app differs from the inspected receipt")
        os.fsync(fd)


def _link(src, dst, name, target, uid, gid, group):
    with ExitStack() as stack:
        origin = _open(stack, name, src, stat.S_IFLNK)
        st = _secure(origin, uid, gid, stat.S_IFLNK | 0o700)
        _attrs(origin)
        _check(os.readlink(name, dir_fd=src) == target
               and _stamp(st) == _stamp(os.stat(name, dir_fd=src, follow_symlinks=False)))
        os.symlink(target, name, dir_fd=dst)
        _set(_open(stack, name, dst, stat.S_IFLNK), _ROOT, group, stat.S_IFLNK | 0o750)


def copy_bundle(source: Path, app: Path, receipt: dict, login_uid: int, login_gid: int, service_gid: int,
                *, prepared=None):
    """Clone only inspected bytes. Recreate directories and approved relative links from scratch."""
    _check(sys.platform == "darwin" and os.geteuid() == _ROOT and login_uid > 0 and service_gid > 0)
    _check(prepared is None or re.fullmatch("[0-9a-f]{64}", prepared))
    slot = "current" if prepared is None else "upgrade-" + prepared
    _check(source.is_absolute() and ".." not in source.parts and app.name == "DeepMountain.app"
           and source.parts[-3:] == (".deep-mountain-app", slot, app.name))
    files, links = app_protected.inventory(receipt)
    nodes = {Path(name) for name in (*files, *links)}
    dirs = {d for node in nodes for d in node.parents}
    assets = Path(app_protected.ASSETS)
    with ExitStack() as stack:
        parent = _parent(stack, app)
        device = os.fstat(parent).st_dev
        top = None
        for name in source.parts[:-3]:
            top = _open(stack, name, top)
            st = os.fstat(top)
            _check(st.st_uid in (0, login_uid) and not st.st_mode & 0o022)
        for name in source.parts[-3:-1]:
            top = _open(stack, name, top)
            _secure(top, login_uid, login_gid, stat.S_IFDIR | 0o700)

        sources, outputs = {}, {}
        for d in sorted(dirs):
            name = d.name if d.parts else app.name
            src = _open(stack, name, sources[d.parent] if d.parts else top)
            bits = 0o500 if assets == d or assets in d.parents else 0o700
            _check(_secure(src, login_uid, login_gid, stat.S_IFDIR | bits).st_dev == device)
            _check(set(os.listdir(src)) == {p.name for p in nodes | dirs if p != d and p.parent == d})
            sources[d] = src
            dst = outputs[d.parent] if d.parts else parent
            os.mkdir(name, 0o700, dir_fd=dst)
            outputs[d] = _open(stack, name, dst)
        for name, digest in sorted(files.items()):
            p = Path(name)
            bits = 0o700 if name == app_protected.MAIN else (0o400 if assets in p.parents else 0o600)
            _clone(sources[p.parent], outputs[p.parent], p.name, bits, digest, login_uid, login_gid, service_gid)
        for name, target in links.items():
            p = Path(name)
            _link(sources[p.parent], outputs[p.parent], p.name, target, login_uid, login_gid, service_gid)
        for fd in reversed(outputs.values()):
            _set(fd, _ROOT, service_gid, stat.S_IFDIR | 0o550)
            os.fsync(fd)
    app_protected._physical(app, files, links, service_gid)
