"""Clone reviewed model data into a local app and check its signed resource seal."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import sys

import asset_copy
import layout
import service


def _clonefile(source, target):
    # CLONE_NOFOLLOW_ANY rejects linked parents. CLONE_NOFOLLOW clones a
    # substituted leaf link itself, which the regular-file check rejects.
    clone = ctypes.CDLL(None, use_errno=True).clonefile
    clone.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
    if clone(os.fsencode(source), os.fsencode(target), 0x0008 | 0x0001):
        err = ctypes.get_errno()
        raise OSError(err, "APFS clone failed: " + os.strerror(err), target)


def _check_xattrs(path):
    # clonefile also copies metadata outside the reviewed byte stream.
    # macOS can add provenance on creation. Never strip quarantine or other attributes.
    if sys.platform == "darwin":
        allowed = b"com.apple.provenance\0"
        names = ctypes.create_string_buffer(len(allowed))
        listing = ctypes.CDLL(None).listxattr
        listing.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int)
        listing.restype = ctypes.c_ssize_t
        # XATTR_NOFOLLOW_ANY | XATTR_NOFOLLOW | XATTR_SHOWCOMPRESSION.
        # An oversized list also fails closed.
        size = listing(os.fsencode(path), names, len(names), 0x0040 | 0x0001 | 0x0020)
        if size == 0 or (size == len(allowed) and names.raw == allowed):
            return
    elif not os.listxattr(path, follow_symlinks=False):
        return
    raise ValueError(f"unexpected or unreadable extended attributes: {path}")


def _tree(root, files, links):
    dirs = asset_copy._layout(files, links)
    expected = set(dirs) | {Path(n) for n in (*files, *links)}
    for folder in dirs:
        asset_copy._check_mode(root / folder, stat.S_IFDIR | 0o500)
        children = {p.name for p in expected if p != folder and p.parent == folder}
        if {p.name for p in (root / folder).iterdir()} != children:
            raise ValueError(f"unexpected or missing entries in {folder}")
    for name in files:
        path = root / name
        asset_copy._check_mode(path, stat.S_IFREG | 0o400)
        if path.lstat().st_nlink != 1:
            raise ValueError(f"unexpected hard link: {name}")
    for name, target in links.items():
        path = root / name
        if not path.is_symlink() or os.readlink(path) != target or path.lstat().st_nlink != 1:
            raise ValueError(f"wrong asset link: {name}")
    asset_copy._no_acl([root / p for p in expected])
    for path in expected:
        _check_xattrs(root / path)


def selected_ids(catalog, models):
    """One selection rule for assembly, inspection and startup."""
    default = catalog.get("app_default")
    if not isinstance(default, str) or default not in catalog["models"]:
        raise ValueError("the signed app needs an explicit app_default")
    selected = list(models or catalog["models"])
    if (len(selected) != len(set(selected)) or default not in selected or
            not set(selected) <= catalog["models"].keys()):
        raise ValueError("select the default and each optional model at most once")
    if any("app_sha256" not in catalog["models"][i] for i in selected):
        raise ValueError("the signed app requires a content digest for each selected pack")
    return [default, *sorted(set(selected) - {default})]


def pack_digests(files, links):
    """Commit to the exact files and links reachable from each served ID, independent of its install path."""
    asset_copy._layout(files, links)
    digests, used = {}, set()
    for alias in sorted(k for k in links if k.startswith("served/")):
        folder = os.path.normpath(Path(alias).parent / links[alias])
        folders = {folder}
        selected = {alias: links[alias]}
        drafter = folder + "/drafter"
        if drafter in links:
            selected[drafter] = links[drafter]
            folders.add(os.path.normpath(Path(folder) / links[drafter]))
        hashes = {name: val for name, val in files.items() if str(Path(name).parent) in folders}
        if any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v) for v in hashes.values()):
            raise ValueError("expected SHA-256 for each file")
        used.update(hashes)
        used.update(selected)
        data = json.dumps({"sha256": hashes, "links": selected}, sort_keys=True, separators=(",", ":"))
        digests[Path(alias).name] = hashlib.sha256(data.encode()).hexdigest()
    if not digests or used != files.keys() | links.keys():
        raise ValueError("unreferenced model files or links")
    return digests


def selection(home, reviewed, models):
    """Require an exact installed inventory. Narrow a full review only by explicit ID."""
    if not isinstance(reviewed, dict):
        raise ValueError("expected a reviewed asset manifest")
    subset = models and reviewed.get("models") == list(models)
    inventory = layout.inventory(home, models if subset else ())
    sums = layout.reviewed_hashes(inventory, reviewed)
    catalog = json.loads(service.SERVE_JSON.read_bytes())["models"]
    if not models:
        if set(inventory["models"]) != set(catalog):
            raise ValueError("full packaging requires every catalog model")
    elif not subset:
        inventory = layout.inventory(home, models)
        for field in ("sizes", "links", "recipe_sha256"):
            if not inventory[field].items() <= reviewed[field].items():
                raise ValueError("trial assets differ from the reviewed inventory")
    files = {k: sums[k] for k in inventory["sizes"] if k.startswith(("models/", "drafters/"))}
    expected = {name: catalog[name].get("app_sha256") for name in inventory["models"]}
    if pack_digests(files, inventory["links"]) != expected:
        raise ValueError("signed pack digest differs from the catalog")
    return inventory, files, inventory["links"]


def stage(home, reviewed, models, dest):
    inventory, files, links = selection(home, reviewed, models)
    dirs = asset_copy._layout(files, links)
    for folder in dirs:
        (dest / folder).mkdir(mode=0o700)
    for name, expected in files.items():
        source, target = home / ".mlx-serve" / name, dest / name
        before = source.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError(f"expected a regular file with one link: {name}")
        _check_xattrs(source)
        _clonefile(source, target)
        after, clone = source.lstat(), target.lstat()
        if (not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns
                or not stat.S_ISREG(clone.st_mode) or os.path.samestat(before, clone)
                or clone.st_nlink != 1 or clone.st_size != inventory["sizes"][name]):
            raise ValueError(f"invalid asset clone: {name}")
        target.chmod(0o400)
        if asset_copy.digest(dest, name) != expected:
            raise ValueError(f"asset digest mismatch: {name}")
    for name, target in links.items():
        (dest / name).symlink_to(target)
    for folder in reversed(dirs):
        (dest / folder).chmod(0o500)
    _tree(dest, files, links)
    return files, links


def verify(app, files, links):
    """After strict codesign verification, bind the seal to the reviewed files and links."""
    _tree(app / "Contents/Resources/Assets", files, links)
    verify_seal(app, files, links)


def verify_seal(app, files, links):
    """Compare CodeResources after checking the physical tree and strict signature separately."""
    contents = app / "Contents"
    resources = plistlib.loads((contents / "_CodeSignature/CodeResources").read_bytes())
    sealed = resources.get("files2") if isinstance(resources, dict) else None
    prefix = "Resources/Assets/"
    expected = {prefix + name for name in (*files, *links)}
    if not isinstance(sealed, dict) or {k for k in sealed if k.startswith(prefix)} != expected:
        raise ValueError("unexpected or missing sealed assets")
    for name, digest in files.items():
        record = sealed[prefix + name]
        if not isinstance(record, dict) or record.get("hash2") != bytes.fromhex(digest):
            raise ValueError(f"wrong sealed digest: {name}")
    for name, target in links.items():
        if sealed[prefix + name] != {"symlink": target}:
            raise ValueError(f"wrong sealed link: {name}")
