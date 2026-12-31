"""Install once from a trusted checkout. Only the digest-bound copy enters the admin process."""
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import stat
import subprocess
import sys
import time

import app_background
import app_protected
import app_trial
import app_worker
import asset_copy
import controller_launch
import controller_login
from controller_protocol import require
from controller_session import LoginKey
import controller_site as site
from controller_stage import copy_bundle, mkdir, put
import controller_volume
import ownership
import service


CLT = Path(app_background.INTERPRETER).parents[2]
DAEMON = Path("/Library/LaunchDaemons", service.LABEL + "-controller.plist")
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}
# sudo authenticates on the terminal. Its only standard input is a bounded
# package of reviewed source and non-secret settings. Never import the checkout,
# a user-built binary or an archive with arbitrary paths as the administrator.
BOOTSTRAP = r"""
import hashlib, json, os, re, sys, tempfile
from pathlib import Path

def verified():
    if not (__debug__ and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
            and sys.platform == 'darwin' and os.getcwd() == '/'
            and os.getuid() == os.geteuid() == os.getgid() == os.getegid() == 0):
        raise ValueError
    login = int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID'])
    os.environ.clear()
    os.environ.update(PATH='/usr/bin:/bin:/usr/sbin:/sbin', LC_ALL='C', HOME='/private/var/root')
    os.umask(0o077)
    raw = sys.stdin.buffer.read(2_000_001)
    if len(raw) > 2_000_000 or hashlib.sha256(raw).hexdigest() != sys.argv[1]:
        raise ValueError
    sources, request = json.loads(raw)
    with tempfile.TemporaryDirectory(dir='/private/var/db') as folder:
        for name, text in sources.items():
            if not re.fullmatch(r'[a-z_]+\.(py|c)', name):
                raise ValueError
            with (Path(folder) / name).open('xb') as out:
                out.write(text.encode())
        sys.path.append(folder)
        import controller_install
        if "recover" in request:
            import controller_upgrade
            controller_upgrade.recover(login, request)
        elif "start" in request:
            import controller_upgrade
            controller_upgrade.start(login, request)
        elif "upgrade" in request:
            import controller_upgrade
            controller_upgrade.apply(Path(folder), login, request)
        else:
            controller_install.enroll(Path(folder), login, request)

try:
    verified()
except BaseException as exc:
    # Only report a source location in the reviewed package. Never print exception
    # messages, arguments, file paths, stack frames or subprocess output.
    where = ""
    frame = exc.__traceback__
    while frame:
        name = Path(frame.tb_frame.f_code.co_filename).name
        if name in ("controller_upgrade.py", "controller_install.py", "controller_stage.py", "controller_attempt.py"):
            where = f" at {name} line {frame.tb_lineno}"
        frame = frame.tb_next
    sys.exit(f'Automatic setup stopped{where}. Check the last step and see serve/controller.md.')
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tools():
    """Check the launcher, framework and actual executable separately."""
    launcher = Path(app_background.INTERPRETER).resolve(strict=True)
    framework = launcher.parents[1]
    image = framework / "Resources/Python.app/Contents/MacOS/Python"
    for path in (launcher, framework / "Python3", image, CLT / "usr/bin/clang"):
        require(path.is_relative_to(CLT) and path.resolve(strict=True) == path)
        for component in (path, *path.parents):
            st = component.lstat()
            require(st.st_uid == 0 and not st.st_mode & 0o022)
        controller_login._call("/usr/bin/codesign", "--verify", "--strict", "-R=anchor apple", str(path))
    return str(image)


def vacant(login_uid):
    require(ownership.current() == "legacy" and not site.engines())
    for label in (service.LABEL, service.HEALTH_LABEL, service.LABEL + "-issuer"):
        require(controller_login._print(f"gui/{login_uid}/{label}", 113) is None)
    for path in (site.BASE, site.HOME, site.CONTROL, DAEMON):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise ValueError("this Mac already has installation state")
    with socket.socket() as listener:
        listener.bind((service.HOST, service.PORT))


def preflight(root):
    app_worker.unprivileged()
    if sys.platform != "darwin" or not sys.stdin.isatty():
        raise ValueError("install from an interactive Mac terminal as the serving login")
    if os.path.lexists(root / "session.sock"):
        raise ValueError("finish the foreground session first")
    if Path(pwd.getpwuid(os.getuid()).pw_dir) != Path.home():
        raise ValueError("use the serving login's real home directory")
    try:
        vacant(os.getuid())
        tools()
        available_id()
    except (OSError, RuntimeError, ValueError, ownership.Hold, subprocess.SubprocessError):
        raise ValueError("install needs a fresh Mac, an unused service port and Apple's Command Line Tools") from None


def key_metadata():
    """Create a login-only key once. A cancelled preflight can reuse the same private file."""
    path = LoginKey.path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    for parent in (path.parent.parent, path.parent):
        require(parent.resolve(strict=True) == parent)
        asset_copy._check_mode(parent, stat.S_IFDIR | 0o700)
    asset_copy._no_acl([path.parent.parent, path.parent])
    if not os.path.lexists(path):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as out:
            out.write(secrets.token_hex(32).encode() + b"\n")
            out.flush()
            os.fsync(out.fileno())
    st = path.lstat()
    meta = [controller_volume.volume_uuid(path, st), st.st_ino, st.st_mtime_ns, st.st_size, 0o600]
    require(st.st_size == 65 and re.fullmatch("[0-9a-f]{64}", LoginKey(meta).read()))
    return meta


def sources(root):
    """Capture exactly the pinned input bytes, including the two observer sources."""
    manifest = (root / "docs/controller.json").read_bytes()
    controller = json.loads(manifest)
    app = (root / "docs/app-candidate.json").read_bytes()
    require(digest(app) == controller["app_candidate_sha256"])
    pins = {**json.loads(app)["sources_sha256"], **controller["sources_sha256"]}
    selected = {}
    for relative, expected in pins.items():
        if not re.fullmatch(r"serve/((controller|app)_[a-z_]+|service|asset_copy|ownership|layout)\.(py|c)", relative):
            continue
        path = root / relative
        if path.name in ("app_setup.py", "controller_transition.py", "controller_manage.py"):
            continue
        require(path.resolve(strict=True) == path)
        data = path.read_bytes()
        require(digest(data) == expected)
        selected[path.name] = data.decode()
    return selected, manifest, json.loads(app)


def upgrade_id(previous, manifest):
    require(re.fullmatch("[a-f0-9]{64}", previous))
    return digest(previous.encode() + b"\0" + manifest)


def package(folder, plan, tailscale, *, previous=None, inspection=None):
    selected, manifest, candidate = sources(service.ROOT)
    build = json.loads((folder / "build.json").read_bytes())
    if previous is None:
        receipt, signer = (json.loads((folder / (name + ".json")).read_bytes()) for name in ("receipt", "signer"))
    else:
        # Only the receipt inspected against the signed app can reach protected staging.
        receipt, signer, inspected_binding = inspection
    require(receipt["plan"] == plan and list(receipt["plan"]["models"]) == list(plan["models"]))
    app = (json.dumps([candidate, build, receipt], sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    binding = digest(b"deep-mountain/controller-binding/v1\0" + manifest + digest(app).encode())
    require((folder / "controller.sha256").read_bytes() == (binding + "\n").encode())
    request = dict(receipt=receipt, signer=signer, controller=binding)
    if previous is None:
        request.update(tailscale=tailscale, key_metadata=key_metadata())
    else:
        prepared = upgrade_id(previous, manifest)
        require(folder.name == "upgrade-" + prepared and binding == inspected_binding)
        import controller_attempt
        boot = site.boot()
        request.update(upgrade="activate", previous=previous, prepared=prepared,
                       boot=boot, attempt=controller_attempt.current(boot).name)
    return encode(selected, request)


def encode(selected, request):
    data = json.dumps([selected, request], separators=(",", ":"), allow_nan=False).encode()
    require(len(data) <= 2_000_000)
    return data


def authorize(data):
    require(sys.stdin.isatty())
    subprocess.run(["/usr/bin/sudo", "-k", "-H", "--", app_background.INTERPRETER, "-IBS", "-c",
                    BOOTSTRAP, digest(data)], input=data, cwd="/", env=ENV, check=True)


def install(root, plan, *, tailscale):
    import controller_manage

    with app_trial.window() as owns:
        preflight(root)
        data = package(root / "current", plan, tailscale)
        owns()
        print("Approve the restricted service account, protected app and automatic startup in this terminal.",
              flush=True)
        authorize(data)
    controller_manage.wait_ready()


def available_id():
    """A dedicated, unused local UID/GID pair. Never adopt an existing record."""
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup(site.SERVICE)
        except KeyError:
            continue
        raise ValueError("service name in use")
    used = set()
    for kind, field in (("Users", "UniqueID"), ("Users", "PrimaryGroupID"), ("Groups", "PrimaryGroupID")):
        records = site.text("/usr/bin/dscl", ".", "-list", "/" + kind, field)
        require(records)
        for row in records.splitlines():
            parts = row.split()
            require(parts and parts[0].casefold() != site.SERVICE.casefold())
            if len(parts) > 1 and parts[-1].isdigit():
                used.add(int(parts[-1]))
    for uid in range(499, 399, -1):
        if uid not in used:
            try:
                pwd.getpwuid(uid)
            except KeyError:
                try:
                    grp.getgrgid(uid)
                except KeyError:
                    return uid
    raise ValueError("no unused local service identity")


def create_account(uid):
    """Publish the UID last, with password login disabled and no interactive shell."""
    require(available_id() == uid)
    user, group = "/Users/" + site.SERVICE, "/Groups/" + site.SERVICE
    for path, fields in (
            (group, {"Password": "*", "PrimaryGroupID": str(uid)}),
            (user, {"Password": "*", "UserShell": "/usr/bin/false", site.HIDDEN_ATTRIBUTE: "1",
                    "RealName": "Deep Mountain Service", "NFSHomeDirectory": str(site.HOME),
                    "PrimaryGroupID": str(uid), "UniqueID": str(uid)})):
        command = ("/usr/bin/dscl", ".", "-create", path)
        controller_login._call(*command)
        for field, value in fields.items():
            controller_login._call(*command, field, value)
    end = time.monotonic() + 15
    while True:
        try:
            account = site.account(uid)
            groups = site.groups(uid)
            break
        except KeyError:
            require(time.monotonic() < end)
            time.sleep(.5)
    for gid in groups:
        name = grp.getgrgid(gid).gr_name
        require(name in (site.SERVICE, "everyone", "localaccounts", "_lpoperator")
                or re.fullmatch(r"com\.apple\.sharepoint\.group\.[0-9]+", name))
    return account, groups


def observer(folder):
    """Build from the protected sources with a fixed toolchain, flags and private scratch directory."""
    path = folder / "identity.dylib"
    subprocess.run([CLT / "usr/bin/clang", "-isysroot", CLT / "SDKs/MacOSX.sdk", "-Wall", "-Wextra",
                    "-Werror", "-O2", "-dynamiclib", "app_identity.c", "controller_observe.c", "-o", path],
                   cwd=folder, env=dict(ENV, HOME=str(folder), TMPDIR=str(folder)),
                   timeout=90, stdin=subprocess.DEVNULL, capture_output=True, check=True)
    return path.read_bytes()


def release(folder, account, config, library):
    """The jobs import only the protected module set. No settings or code come from a login at boot."""
    payload = {path.name: path.read_bytes() for path in folder.glob("*.py")
               if path.name not in ("controller_install.py", "controller_stage.py", "controller_entry.py",
                                    "controller_upgrade.py")}
    payload["identity.dylib"] = library
    jobs = controller_launch.supervised(account, config["login_uid"], config["tag"], rehearsal=False)
    controller_launch.verify_supervised(jobs, account, config["login_uid"], config["tag"], rehearsal=False)
    template = (folder / "controller_entry.py").read_bytes()
    require(template.count(b"@ROLE@") == 1)
    for role, plist in zip(site.ROLES, jobs[1::2]):
        payload[role + ".py"] = template.replace(b"@ROLE@", role.encode())
        payload[role + ".plist"] = plist
    config = dict(config, files={name: digest(data) for name, data in payload.items()})
    config["release"] = digest(json.dumps(config, sort_keys=True, separators=(",", ":")).encode())
    payload["pinned.json"] = json.dumps(config, separators=(",", ":"), allow_nan=False).encode()
    return payload


def enroll(folder, login, request):
    """One new protected installation. Publish the system plist last."""
    require(sys.platform == "darwin" and not any((os.getuid(), os.geteuid(), os.getgid(), os.getegid()))
            and folder.parent == site.BASE.parent and folder.resolve(strict=True) == folder)
    uid, gid = login
    user = pwd.getpwuid(uid)
    require(uid > 0 and gid > 0 and user.pw_gid == gid)
    require(set(request) == {"receipt", "signer", "controller", "tailscale", "key_metadata"}
            and type(request["tailscale"]) is bool and re.fullmatch("[a-f0-9]{64}", request["controller"]))
    signer, team = request["signer"]
    require(re.fullmatch("[A-F0-9]{40}", signer) and re.fullmatch("[A-Z0-9]{10}", team))
    LoginKey(request["key_metadata"])  # Only metadata crosses the privilege boundary.
    app_protected.inventory(request["receipt"])
    vacant(uid)
    identity = None
    if request.pop("tailscale"):
        import controller_transport
        print("Checking the dedicated HTTPS configuration…", flush=True)
        identity = controller_transport.discover()
    image = tools()
    library = observer(folder)
    service_uid = available_id()
    tag = "app-" + secrets.token_hex(8)
    config = dict(request, login_uid=uid, login_gid=gid, image=image, identity=identity, service_uid=service_uid,
                  tag=tag, enrollment=secrets.token_hex(16))
    base, control = folder / "service", folder / "control"
    holder, common = (path / "releases" / tag for path in (base, control))
    for path, group, mode in ((base, service_uid, 0o750), (control, 0, 0o755)):
        mkdir(path, 0, group, mode)
        mkdir(path / "releases", 0, group, mode)
        mkdir(path / "releases" / tag, 0, group, mode)
    print("Copying and verifying the protected signed app…", flush=True)
    app = "DeepMountain.app"
    copy_bundle(Path(user.pw_dir) / ".deep-mountain-app/current" / app, holder / app,
                request["receipt"], uid, gid, service_uid)
    mkdir(control / "state", 0, 0, 0o700)
    mkdir(control / "run", 0, 0, 0o711)
    mkdir(holder / "private", service_uid, service_uid, 0o700)
    put(holder / "events", b"", service_uid, service_uid, 0o600)
    put(base / "gate", b"", 0, service_uid, 0o640)
    put(control / "mode", ("1 hold " + config["enrollment"] + "\n").encode(), 0, 0, 0o444)
    print("Creating the restricted account and installing verified jobs…", flush=True)
    vacant(uid)
    # The first persistent change excludes concurrent installers. Keep this
    # root-owned until the account, group and protected slots are verified.
    mkdir(site.HOME, 0, 0, 0o700)
    account, config["groups"] = create_account(service_uid)
    payload = release(folder, account, config, library)
    for name, data in payload.items():
        put(holder / name, data, 0, service_uid, 0o440)
        put(common / name, data, 0, 0, 0o444)
    put(control / "state/enabled", (digest(payload["pinned.json"]) + "\n").encode(), 0, 0, 0o600)
    asset_copy._publish(base, site.BASE)
    asset_copy._publish(control, site.CONTROL)
    site.sync_directory(site.CONTROL.parent)
    site.gate(service_uid, free=True)
    os.chown(site.HOME, service_uid, service_uid, follow_symlinks=False)
    put(DAEMON, payload["supervisor.plist"], 0, 0, 0o644)
    site.sync_directory(DAEMON.parent)
    print("Starting the protected supervisor…", flush=True)
    controller_login._call("/bin/launchctl", "bootstrap", "system", str(DAEMON))
