#!/usr/bin/env python3
"""Prepare a local macOS App Sandbox candidate. Never run or install the engine."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile

import app_assets
import asset_copy
import layout
import service

APP_ID = "local.deepmountain.engine"
ENGINE = "mlx-serve"
LIBS = tuple(Path(name).name for name in layout.BUILD_FILES if name.endswith(".dylib"))
RIGHTS = {"com.apple.security.app-sandbox": True}
RPATH = "@executable_path/../Frameworks"
SEAL_TIMEOUT = 3600


def tool(name, *args, timeout=120):
    result = subprocess.run(["/usr/bin/" + name, *args], capture_output=True, check=True,
                            env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                            timeout=timeout)
    return result.stdout


def check_paths(binary, main):
    """Only thin arm64 images, system libraries and references inside Frameworks."""
    if tool("lipo", "-archs", binary).split() != [b"arm64"]:
        raise ValueError("expected one arm64 slice")
    commands = tool("otool", "-l", binary).decode()
    paths = re.findall(r"^\s*path (.+) \(offset \d+\)$", commands, re.M)
    expected = ([RPATH],) if main else ([], ["@loader_path"])
    if len(paths) != commands.count("cmd LC_RPATH") or paths not in expected:
        raise ValueError("unexpected runpath")
    allowed = {"@rpath/" + n for n in LIBS}
    if not main:
        allowed.update("@loader_path/" + n for n in LIBS)
    for line in tool("otool", "-L", binary).decode().splitlines()[1:]:
        dep = line.strip().split(" (compatibility version ")[0]
        if dep in allowed:
            continue
        if not dep.startswith(("/usr/lib/", "/System/Library/")) or ".." in Path(dep).parts:
            raise ValueError("unexpected library reference")


def sign(path, identity, team, rights=None):
    options = ["--force", "--options", "runtime", "--timestamp=none", "--sign", identity]
    if rights:
        options += ["--identifier", APP_ID, "--entitlements", rights]
    # Sealing the model files and checking the complete app can each take minutes.
    timeout = SEAL_TIMEOUT if rights else 120
    tool("codesign", *options, path, timeout=timeout)
    verify_signature(path, identity, team, app=bool(rights))


def verify_signature(path, identity, team, *, app):
    """Verify the signed product separately from the signing operation."""
    if team is not None and (not re.fullmatch("[A-F0-9]{40}", identity or "")
                             or not re.fullmatch("[A-Z0-9]{10}", team)):
        raise ValueError("invalid certificate fingerprint or Team ID")
    timeout = SEAL_TIMEOUT if app else 120
    verify = ["--verify", "--strict"]
    if app:
        verify.append("--deep")
    if team:
        verify.append(f'-R=anchor apple generic and certificate leaf[subject.OU] = "{team}" '
                      f'and certificate leaf = H"{identity}"')
    tool("codesign", *verify, path, timeout=timeout)
    # codesign writes display metadata to stderr and raw entitlements to stdout.
    result = subprocess.run(["/usr/bin/codesign", "-dvv", "--entitlements", "-", "--xml", path],
                            check=True, capture_output=True, timeout=30)
    lines = result.stderr.decode().splitlines()
    expected = team or "not set"
    if ("TeamIdentifier=" + expected not in lines or
            not any(line.startswith("CodeDirectory ") and "runtime)" in line for line in lines) or
            (app and "Identifier=" + APP_ID not in lines)):
        raise ValueError("unexpected Team ID, runtime or bundle identifier")
    if app:
        entitlements = plistlib.loads(result.stdout)
        if entitlements != RIGHTS or entitlements["com.apple.security.app-sandbox"] is not True:
            raise ValueError("unexpected app entitlements")
    elif result.stdout:
        raise ValueError("unexpected library entitlements")


def assemble(build, sums, scratch, identity, team, *, assets, home, models):
    if (not isinstance(sums, dict) or set(sums) != set(layout.BUILD_FILES) or
            any(not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v) for v in sums.values())):
        raise ValueError("expected reviewed SHA-256 digests for the complete build")
    app = scratch / "DeepMountain.app"
    contents = app / "Contents"
    frameworks = contents / "Frameworks"
    resources = contents / "Resources"
    exe = contents / "MacOS" / ENGINE
    for folder in (exe.parent, frameworks, resources):
        folder.mkdir(parents=True)
    for name in layout.BUILD_FILES:
        folder = frameworks if name.endswith(".dylib") else resources
        target = exe if name == ENGINE else folder / Path(name).name
        with target.open("xb") as output:
            if asset_copy._stream(build, name, output) != sums[name]:
                raise ValueError(f"source digest mismatch for {name}")
        if target == exe:
            target.chmod(0o700)
    # MLX looks next to its library. Keep the non-code resource in the bundle seal.
    (frameworks / "mlx.metallib").symlink_to("../Resources/mlx.metallib")
    info = dict(CFBundleIdentifier=APP_ID, CFBundleExecutable=ENGINE, CFBundleVersion="1",
                CFBundleName="DeepMountain", CFBundlePackageType="APPL", LSBackgroundOnly=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    rights = scratch / "sandbox.plist"
    rights.write_bytes(plistlib.dumps(RIGHTS))
    changes = ["-rpath", "@executable_path/lib", RPATH]
    for name in LIBS:
        changes += ["-change", "@executable_path/lib/" + name, "@rpath/" + name]
    tool("install_name_tool", *changes, exe)
    check_paths(exe, True)
    for name in LIBS:
        check_paths(frameworks / name, False)
    if assets is not None:
        files, links = app_assets.stage(home, assets, models, resources / "Assets")
    for name in LIBS:
        sign(frameworks / name, identity, team)
    sign(app, identity, team, rights)
    if assets is not None:
        app_assets.verify(app, files, links)
    return app


def prepare(build, sums, output=None, identity=None, team=None, *, assets=None, home=None, models=()):
    if os.geteuid() == 0 or build.resolve(strict=True) != build:
        raise ValueError("use a physical build directory without sudo")
    if assets is None and (models or home is not None):
        raise ValueError("model selection and source home require a reviewed asset manifest")
    if assets is not None:
        app_assets.selected_ids(json.loads(service.SERVE_JSON.read_bytes()), models)
    home = home or Path.home()
    if output is None:
        if identity is not None or team is not None:
            raise ValueError("rehearsal takes no identity or team")
    else:
        if not re.fullmatch("[A-F0-9]{40}", identity or "") or not re.fullmatch("[A-Z0-9]{10}", team or ""):
            raise ValueError("supply a certificate fingerprint and Team ID")
        if output.suffix != ".app" or os.path.lexists(output):
            raise ValueError("choose a new .app path")
        layout.scratch_destination(Path.home() / ".mlx-serve", output)
        if home != Path.home():
            layout.scratch_destination(home / ".mlx-serve", output)
        if any(build.samefile(parent) for parent in output.parents):
            raise ValueError("keep the output outside the source build")
        asset_copy._check_mode(output.parent, stat.S_IFDIR | 0o700)
        asset_copy._no_acl([output.parent])
        valid = tool("security", "find-identity", "-v", "-p", "codesigning")
        if identity not in re.findall(r'^\s*\d+\) ([A-F0-9]{40}) ', valid.decode(), re.M):
            raise ValueError("signing identity unavailable")
    with tempfile.TemporaryDirectory(dir=output.parent if output else None) as root:
        try:
            app = assemble(build, sums, Path(root).resolve(strict=True), identity or "-", team,
                           assets=assets, home=home, models=models)
            if output:
                asset_copy._publish(app, output)
        finally:
            # Older tempfile cannot remove dangling links in read-only directories.
            # A published app is already outside this private scratch directory.
            if assets is not None:
                for folder, _, _ in os.walk(root):
                    os.chmod(folder, 0o700)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path, help="physical directory containing mlx-serve and lib")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inventory", action="store_true", help="print build digests for independent review")
    mode.add_argument("--check", action="store_true", help="static rehearsal, discard the ad hoc app")
    mode.add_argument("--output", type=Path, help="new signed .app under a private scratch directory")
    parser.add_argument("--manifest", type=Path, help="reviewed build inventory")
    parser.add_argument("--assets", type=Path, help="reviewed layout.py --hash inventory for model data")
    parser.add_argument("--model", action="append", help="trial model ID, repeatable (default full catalog)")
    parser.add_argument("--identity", help="40 uppercase hex digits from the signing certificate fingerprint")
    parser.add_argument("--team", help="expected Apple Team ID")
    args = parser.parse_args()
    if sys.platform != "darwin" or os.geteuid() == 0:
        parser.error("run as an unprivileged macOS user")
    os.umask(0o077)
    build = args.build.absolute()
    if build.resolve(strict=True) != build:
        parser.error("use a physical build directory")
    if args.inventory:
        if args.manifest or args.identity is not None or args.team is not None or args.assets or args.model:
            parser.error("inventory takes only a build path")
        print(json.dumps({n: asset_copy.digest(build, n) for n in layout.BUILD_FILES}, indent=2))
        return
    if not args.manifest:
        parser.error("supply --manifest from an independent review")
    assets = json.loads(args.assets.read_bytes()) if args.assets else None
    if args.assets and not isinstance(assets, dict):
        parser.error("expected a reviewed asset manifest")
    prepare(build, json.loads(args.manifest.read_bytes()), args.output and args.output.absolute(),
            args.identity, args.team, assets=assets, models=args.model or ())
    print("Signed local candidate staged." if args.output else "Static rehearsal passed. Ad hoc app discarded.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"{Path(exc.cmd[0]).name} failed (exit {exc.returncode})")
    except subprocess.TimeoutExpired as exc:
        sys.exit(f"{Path(exc.cmd[0]).name} timed out after {exc.timeout} seconds")
    except (OSError, ValueError, KeyError, TypeError, service.Problems) as exc:
        sys.exit(str(exc))
