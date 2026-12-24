"""Copy reviewed assets into a private, unprivileged rehearsal directory.

The caller controls the source root's parent and the destination's private parent.
Nothing from the source tree runs here. A staged copy is still owned by its creator.
"""
import ctypes, hashlib, json, os, re, stat, subprocess, sys, tempfile
from contextlib import ExitStack
from pathlib import Path

SETTINGS = 'model-settings.json'


def _path(name):
    if not isinstance(name, str) or any(part in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9_.-]+', part)
                                        for part in name.split('/')):
        raise ValueError(f'unsafe asset path: {name!r}')
    return Path(name)


def _stream(root, name, output=None):
    """Pin each directory by descriptor. Reject non-regular files before opening, including FIFOs."""
    parts = _path(name).parts
    with ExitStack() as stack:
        parent = None
        for d in (root, *parts[:-1]):
            parent = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        entry = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise ValueError(f'expected a regular file with one link: {name}')
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        source = stack.enter_context(os.fdopen(fd, 'rb'))

        def unchanged(actual):
            if (not os.path.samestat(entry, actual) or entry.st_ctime_ns != actual.st_ctime_ns
                    or entry.st_size != actual.st_size or actual.st_nlink != 1):
                raise ValueError(f'asset changed during read: {name}')

        unchanged(os.fstat(fd))
        sha = hashlib.sha256()
        while chunk := source.read(1024 * 1024):
            sha.update(chunk)
            if output is not None:
                output.write(chunk)
        unchanged(os.fstat(fd))
        unchanged(os.stat(parts[-1], dir_fd=parent, follow_symlinks=False))
        return sha.hexdigest()


def digest(root, name):
    return _stream(root, name)


def _no_acl(paths):
    # Mode bits alone cannot rule out extra access via inherited ACLs.
    if sys.platform == 'darwin':
        output = subprocess.check_output(['/bin/ls', '-ldne', *(p.absolute() for p in paths)], env={'LC_ALL': 'C'})
        if len(output.splitlines()) != len(paths):
            raise ValueError('unexpected ACL on staging path')
    elif sys.platform == 'linux':
        for p in paths:
            if any(x.startswith('system.posix_acl_') for x in os.listxattr(p, follow_symlinks=False)):
                raise ValueError(f'unexpected ACL: {p}')


def _publish(tmp, dest):
    # A plain rename would silently replace an empty directory created by a competing writer.
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(tmp), os.fsencode(dest)
    if sys.platform == 'darwin':
        rc = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    elif sys.platform == 'linux' and hasattr(libc, 'renameat2'):
        rc = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise ValueError('atomic no-replace rename unavailable')
    if rc:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), dest)


def _check_mode(p, mode):
    st = p.lstat()
    if st.st_uid != os.geteuid() or st.st_mode != mode:
        raise ValueError(f'unexpected owner, type or permissions: {p}')


def _mode(name):
    return 0o500 if re.fullmatch('builds/[^/]+/mlx-serve', name) else 0o400


def _layout(files, links):
    names = set(files) | set(links)
    if not files or SETTINGS in names or set(files) & set(links):
        raise ValueError('empty or conflicting asset list')
    asset_dirs = {_path(name).parent for name in files if Path(name).name == "config.json"}
    dirs = {d for name in names for d in _path(name).parents}
    if any(str(d) in names or str(d) == SETTINGS for d in dirs):
        raise ValueError('asset is also a parent directory')
    for name, target in links.items():
        path = Path(name)
        if path.parts[0] == 'served' and len(path.parts) == 2:
            base = 'models'
        elif path.parts[0] == 'models' and len(path.parts) >= 3 and path.name == 'drafter':
            base = 'drafters'
        else:
            raise ValueError(f'unexpected link: {name}')
        # Match exactly the relative spelling of a real, populated asset directory.
        allowed = {os.path.relpath(d, path.parent) for d in asset_dirs if len(d.parts) >= 2 and d.parts[0] == base}
        if not isinstance(target, str) or target not in allowed:
            raise ValueError(f'invalid target for {name}')
    return sorted(dirs)


def _verify(root, files, links, dirs, settings):
    expected = {Path(p) for p in (*files, *links, SETTINGS)} | set(dirs)
    for d in dirs:
        _check_mode(root / d, stat.S_IFDIR | 0o500)
        children = {p.name for p in expected if p != d and p.parent == d}
        if {p.name for p in (root / d).iterdir()} != children:
            raise ValueError(f'unexpected or missing entries in {d}')
    for name, target in links.items():
        p = root / name
        if not p.is_symlink() or os.readlink(p) != target:
            raise ValueError(f'wrong link: {name}')
    _no_acl([root / p for p in expected])
    for name, sha in {**files, SETTINGS: hashlib.sha256(settings).hexdigest()}.items():
        _check_mode(root / name, stat.S_IFREG | _mode(name))
        if digest(root, name) != sha:
            raise ValueError(f'wrong staged digest: {name}')


def stage(root, dest, files, links, settings):
    """Publish one exact tree or reverify it. Return the number of source files copied."""
    if os.geteuid() == 0 or dest.name in ('', '.', '..'):
        raise ValueError('use an unprivileged account and a named destination')
    _check_mode(dest.parent, stat.S_IFDIR | 0o700)
    _no_acl([dest.parent])
    dirs = _layout(files, links)
    data = (json.dumps(settings, indent=2, sort_keys=True, allow_nan=False) + '\n').encode()
    if os.path.lexists(dest):
        _verify(dest, files, links, dirs, data)
        return 0

    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='.stage-') as scratch:
        tmp = Path(scratch)
        for d in dirs:
            if d.parts:
                (tmp / d).mkdir(mode=0o700)
        for name, sha in files.items():
            with (tmp / name).open('xb') as out:
                if _stream(root, name, out) != sha:
                    raise ValueError(f'wrong source digest: {name}')
            (tmp / name).chmod(_mode(name))
        with (tmp / SETTINGS).open('xb') as out:
            out.write(data)
        (tmp / SETTINGS).chmod(0o400)
        for name, target in links.items():
            (tmp / name).symlink_to(target)
        try:
            for d in reversed(dirs):
                (tmp / d).chmod(0o500)
            _verify(tmp, files, links, dirs, data)
            _publish(tmp, dest)
        except BaseException:
            # Older tempfile versions cannot remove a dangling link in a read-only directory.
            for d, _, _ in os.walk(tmp):
                os.chmod(d, 0o700)
            raise
    return len(files)
