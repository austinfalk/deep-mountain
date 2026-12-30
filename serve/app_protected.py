"""Read-only validation of a protected copy as the unprivileged trial account.

The operator must supply a trusted receipt and signing identity from outside
the app. This verifier never installs a job or authorizes a worker to start.
"""
import ctypes
import hashlib
import os
from pathlib import Path
import plistlib
import re
import stat
import sys

import app_assets
import app_build
import app_bundle
import app_worker
import asset_copy
import service

MAIN = "Contents/MacOS/" + app_bundle.ENGINE
ASSETS = "Contents/Resources/Assets/"
SHADER = "Contents/Frameworks/mlx.metallib"


def inventory(record):
    """Map the local inspection receipt to the exact bundle paths, including the Metal link."""
    if (record["inputs"] != {"recipe_engine": app_build.BASE_SHA256, "additional_patch": app_build.PATCH}
            or not isinstance(record["plan"], dict)
            or record["plan"].get("build") != str(Path("builds") / app_build.VERSION / app_bundle.ENGINE)):
        raise ValueError("unexpected protected app inputs")
    return installed_inventory(record)


def installed_inventory(record):
    """Read an already sealed inventory as data. Only inventory() admits the current engine."""
    expected = {MAIN, "Contents/Info.plist", "Contents/_CodeSignature/CodeResources",
                *("Contents/Frameworks/" + name for name in app_bundle.LIBS),
                *("Contents/Resources/" + name for name in ("mlx.metallib", "LICENSE", "LICENSE-APACHE-2.0", "NOTICE"))}
    if record["schema"] != "deep-mountain/local-app/v1" or set(record["code"]) != expected:
        raise ValueError("unexpected protected app inputs")
    plan = record["plan"]
    if (not isinstance(plan, dict) or set(plan) != {"default", "models", "args", "ctx", "env", "build"}
            or not isinstance(plan["build"], str)
            or not isinstance(plan["models"], dict) or not isinstance(plan["args"], dict) or plan["env"] != {}
            or any(not isinstance(v, dict) or set(v) != {"settings"} or not isinstance(v["settings"], dict)
                   for v in plan["models"].values())):
        raise ValueError("unexpected protected app plan")
    # Check flags, context and identifiers with the actual renderer. No key is opened.
    service.file_spec(plan, Path("/Assets"), Path("/dev/fd/3"), os.getuid(), 19876, None)
    data, aliases = record["sha256"], record["links"]
    asset_copy._layout(data, aliases)
    if (any(not k.startswith(("models/", "drafters/")) for k in data)
            or set(k for k in aliases if k.startswith("served/")) != {"served/" + n for n in plan["models"]}):
        raise ValueError("unexpected protected model selection")
    files = {**record["code"], **{ASSETS + k: v for k, v in data.items()}}
    links = {SHADER: "../Resources/mlx.metallib", **{ASSETS + k: v for k, v in aliases.items()}}
    if any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v) for v in files.values()):
        raise ValueError("invalid bundle digest")
    return files, links


def root_attributes(path, info):
    """Snapshot only the normal app-root attributes and an optional 72-byte MACL."""
    if sys.platform != "darwin":
        raise ValueError("expected a macOS app root")
    lib = ctypes.CDLL(None)
    integer, size = ctypes.c_int, ctypes.c_size_t
    lib.flistxattr.argtypes = (integer, ctypes.c_void_p, size, integer)
    lib.fgetxattr.argtypes = (integer, ctypes.c_char_p, ctypes.c_void_p, size, ctypes.c_uint32, integer)
    lib.flistxattr.restype = lib.fgetxattr.restype = ctypes.c_ssize_t
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        names = ctypes.create_string_buffer(128)
        n = lib.flistxattr(fd, names, len(names), 0x0020)  # XATTR_SHOWCOMPRESSION
        attrs = sorted(names.raw[:n].split(b"\0"))
        provenance, macl = b"com.apple.provenance", b"com.apple.macl"
        if (n < 0 or attrs not in ([b""], [b"", provenance], [b"", macl, provenance])
                or not os.path.samestat(info, os.fstat(fd))):
            raise ValueError("unexpected app root metadata")

        def digest(name):
            if name not in attrs:
                return None
            data = ctypes.create_string_buffer(72 if name == macl else 128)
            count = lib.fgetxattr(fd, name, data, len(data), 0, 0)
            if count <= 0 or (name == macl and count != 72):
                raise ValueError("invalid app root metadata")
            return hashlib.sha256(data.raw[:count]).hexdigest()

        result = digest(provenance), digest(macl)
        if info.st_ctime_ns != os.fstat(fd).st_ctime_ns or not os.path.samestat(info, path.lstat()):
            raise ValueError("app root changed during inspection")
        return result
    finally:
        os.close(fd)


def _installed_root(path, info, macl_sha256):
    """Match an independently reviewed, post-launch directory attribute."""
    if type(macl_sha256) is not str or not re.fullmatch("[0-9a-f]{64}", macl_sha256):
        raise ValueError("invalid installed app metadata pin")
    if root_attributes(path, info)[1] != macl_sha256:
        raise ValueError("installed app metadata changed")


def _physical(app, files, links, group, *, root_macl_sha256=None):
    """Require a closed tree, immutable to the service, below root-controlled ancestors."""
    if app.suffix != ".app" or app.resolve(strict=True) != app or not group:
        raise ValueError("unsafe protected app path or group")
    for path in app.parents:
        info = path.lstat()
        if info.st_uid or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
            raise ValueError("unprotected app parent")
    directories = {parent for name in (*files, *links) for parent in Path(name).parents}
    nodes = directories | {Path(name) for name in (*files, *links)}
    for node in sorted(nodes):
        path = app / node
        info = path.lstat()
        if info.st_uid or info.st_gid != group:
            raise ValueError("unexpected app ownership")
        if node in directories:
            children = {p.name for p in nodes if p != node and p.parent == node}
            if info.st_mode != stat.S_IFDIR | 0o550 or {p.name for p in path.iterdir()} != children:
                raise ValueError("unexpected app directory contents or mode")
        elif info.st_nlink != 1:
            raise ValueError("unexpected hard link")
        elif str(node) in links:
            if not stat.S_ISLNK(info.st_mode) or os.readlink(path) != links[str(node)]:
                raise ValueError("unexpected app link")
        elif info.st_mode != stat.S_IFREG | (0o550 if str(node) == MAIN else 0o440):
            raise ValueError("unexpected protected file or mode")
        if path == app and root_macl_sha256 is not None:
            _installed_root(path, info, root_macl_sha256)
        else:
            app_assets._check_xattrs(path)
    asset_copy._no_acl([*app.parents, *(app / node for node in nodes)])


def verify(app, record, identity, team, *, root_macl_sha256=None):
    """Check the pinned bytes, signing requirements and sealed assets before a restricted trial."""
    app_worker.unprivileged()
    if not re.fullmatch("[A-F0-9]{40}", identity or "") or not re.fullmatch("[A-Z0-9]{10}", team or ""):
        raise ValueError("expected a pinned signing certificate and team")
    files, links = inventory(record)
    _physical(app, files, links, os.getegid(), root_macl_sha256=root_macl_sha256)
    for name, digest in sorted(files.items()):
        if asset_copy.digest(app, name) != digest:
            raise ValueError("protected app differs from the signed receipt")
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if info.get("CFBundleIdentifier") != app_bundle.APP_ID or info.get("CFBundleExecutable") != app_bundle.ENGINE:
        raise ValueError("unexpected protected app identity")
    for name in app_bundle.LIBS:
        library = app / "Contents/Frameworks" / name
        app_bundle.check_paths(library, False)
        app_bundle.verify_signature(library, identity, team, app=False)
    app_bundle.check_paths(app / MAIN, True)
    app_bundle.verify_signature(app, identity, team, app=True)
    app_assets.verify_seal(app, record["sha256"], record["links"])
    _physical(app, files, links, os.getegid(), root_macl_sha256=root_macl_sha256)
