"""Select a signed release or request a fresh attempt under administrative exclusion."""
from contextlib import contextmanager, ExitStack
import ctypes
import fcntl
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import secrets
import stat
import subprocess
import sys
import time
from typing import NamedTuple

import app_background
import app_protected
import app_reservation
import asset_copy
import controller_attempt
import controller_install as install
import controller_launch
import controller_link
import controller_login as launch
import controller_peer
from controller_protocol import require
from controller_session import LoginKey
import controller_site as site
import controller_stage as stage
import controller_transport
import controller_volume
import service


STATE = site.CONTROL / "state"
APP = "DeepMountain.app"


def _current():
    root = Path(plistlib.loads(site.read(install.DAEMON))["WorkingDirectory"])
    require(root.parent == site.CONTROL / "releases" and re.fullmatch("app-[0-9a-f]{16}", root.name))
    raw = site.read(root / "pinned.json")
    config = json.loads(raw)
    require(config["tag"] == root.name)
    return config, install.digest(raw)


def installed_seal(config):
    current, seal = _current()
    require(config == current and os.getuid() == os.geteuid() == config["login_uid"]
            and os.getgid() == os.getegid() == config["login_gid"]
            and Path(pwd.getpwuid(os.getuid()).pw_dir) == Path.home())
    LoginKey(config["key_metadata"])._checked(LoginKey.path())
    return seal


def same_selection(receipt, plan):
    old = receipt["plan"]
    require({**old, "build": plan["build"]} == plan and list(old["models"]) == list(plan["models"]))


def request_start():
    """Bind administrator approval to one stopped attempt on this boot."""
    config, seal = _current()
    require(installed_seal(config) == seal)
    if "controller_attempt.py" not in config["files"]:
        raise ValueError("Upgrade the installed controller before starting again on this boot.")
    boot = site.boot()
    request = dict(start=boot, seal=seal, attempt=controller_attempt.current(boot).name)
    print("Approve a fresh start of the installed service in this terminal.", flush=True)
    install.authorize(install.encode(install.sources(service.ROOT)[0], request))


def request_rollback():
    # The first exchange can already have happened without a completed status record.
    config, target = _current()
    require(installed_seal(config) == target and re.fullmatch("[0-9a-f]{64}", config.get("previous", "")))
    boot = site.boot()
    request = dict(upgrade="rollback", previous=config["previous"], target=target,
                   boot=boot, attempt=controller_attempt.current(boot).name)
    install.authorize(install.encode(install.sources(service.ROOT)[0], request))
    print("Previous release selected. The service remains offline.")


def _directory(path, group, mode, owner=0):
    st = path.lstat()
    require(path.resolve(strict=True) == path and
            (st.st_uid, st.st_gid, st.st_mode) == (owner, group, stat.S_IFDIR | mode))
    asset_copy._no_acl([path])


def _read(path, group=0, mode=0o444):
    info = site.checked_file(path, 0)
    require((info.st_gid, info.st_mode) == (group, stat.S_IFREG | mode))
    return path.read_bytes()


def _release(path, group, seal, *, initialized, hash_app):
    """Read only the pinned inventory as data. Never import a prior release into the administrator."""
    _directory(path, group, 0o750 if group else 0o755)

    def read(name):
        return _read(path / name, group, 0o440 if group else 0o444)

    raw = read("pinned.json")
    require(install.digest(raw) == seal)
    config = json.loads(raw)
    body = {k: v for k, v in config.items() if k != "release"}
    require(install.digest(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()) == config["release"])
    names = set(config["files"]) | {"pinned.json"}
    extra = {APP, "private", "events"} if group else set()
    require({p.name for p in path.iterdir()} == names | extra)
    asset_copy._no_acl([path / name for name in names])
    for name, digest in config["files"].items():
        require(re.fullmatch("[A-Za-z0-9_.-]+", name) and install.digest(read(name)) == digest)
    if group:
        require(group == config["service_uid"])
        _directory(path / "private", group, 0o700, group)
        event = (path / "events").lstat()
        require((event.st_uid, event.st_gid, event.st_mode, event.st_nlink)
                == (group, group, stat.S_IFREG | 0o600, 1))
        asset_copy._no_acl([path / "events"])
        app = path / APP
        metadata = site.AppMetadata(app, group, seal, supervisor=True, upgraded="previous" in config)
        if initialized is not None:
            require((metadata.pinned is not None) == initialized)
        files, links = app_protected.installed_inventory(config["receipt"])
        app_protected._physical(app, files, links, group, root_macl_sha256=metadata.before[-1])
        if hash_app:
            require(all(asset_copy.digest(app, name) == digest for name, digest in files.items()))
    return config


class _Outcome(NamedTuple):
    directory: Path
    seal: str
    kind: str
    ready: bool


def _outcome(plan, boot):
    """Legacy failure is admissible only after attestation and before the first worker."""
    directory = controller_attempt.current(boot)
    root = site.CONTROL / "run" / boot
    for path in (root.parent, root):
        _directory(path, 0, 0o711)
    legacy = directory == root

    def record(name):
        asset_copy._no_acl([directory / name])
        return json.loads(_read(directory / name))

    def present(name):
        return os.path.lexists(directory / name)

    pid, seal = record("reserved")
    require(type(pid) is int and 1 < pid < 2**31 and re.fullmatch("[a-f0-9]{64}", seal))
    require(not present("blocked"))
    for name in ("ready", "draining", "retired", "failed", "blocked"):
        require(not present(name + ".writing"))
    ready = present("ready")
    if present("failed"):
        stage_name, = record("failed")
        require(not legacy and stage_name in controller_attempt.STAGES)
        kind = "failed"
    elif present("retry"):
        require(not legacy)
        controller_attempt.retry_record(record("retry"))
        kind = "failed"
    elif legacy and not ready:
        kind = "legacy failure"
    else:
        require(ready)
        kind = "retired"
    if kind != "retired":
        require(not present("draining") and not present("retired"))
    result = _Outcome(directory, seal, kind, ready)
    audit = launch.session(plan)
    require(audit is not None)
    early = kind == "failed" and not ready and not present("identities")
    if early and not present("attested"):
        return result
    facts = record("attested")
    pids = facts["pids"]
    require(facts["seal"] == seal and facts["boot"] == boot and facts["asid"] == audit
            and set(pids) == set(site.ROLES) and pids["supervisor"] == pid
            and all(type(n) is int and 1 < n < 2**31 for n in pids.values()) and len(set(pids.values())) == 3)
    if early:
        return result
    *peers, generation = record("identities")
    login = controller_link.Login(boot, plan.enrollment, plan.release, audit,
                                  *(controller_peer.Peer(*p) for p in peers), generation, False)
    plan.verify(login, plan.definitions, boot=boot, audit_session=audit)
    require(pids == dict(supervisor=login.owner.pid, issuer=login.issuer.pid, holder=login.holder.pid))
    if ready:
        worker, listener = record("ready")
        require(type(worker) is int and 1 < worker < 2**31 and worker not in pids.values()
                and type(listener) is int and listener == generation)
        if kind == "retired":
            require(record("draining") == record("retired") == worker)
    return result


def _inactive(plan, result, *, resume=None):
    legacy = result.directory.parent == site.CONTROL / "run"
    # A previously approved start may have removed the exited companions
    # before publishing the new attempt. Never infer this from missing jobs.
    pending = result.directory / "requested"
    handoff = resume is not None and os.path.lexists(pending)
    if handoff:
        boot = result.directory.name if legacy else result.directory.parent.name
        asset_copy._no_acl([pending])
        require(json.loads(_read(pending)) == [boot, resume])
        if result.seal != resume:
            _proof(boot, result, resume)
        else:
            require(not legacy)
    for role, job in launch.definitions(plan).items():
        job.verify()
        data = launch._print(job.name, 113)
        if data is None:
            require(role != "supervisor" and (handoff or result.kind == "failed"))
            continue
        require(launch._field(data, "path") == str(job.path) and not re.search(r"^\s*pid = ", data, re.M))
        runs = launch._field(data, "runs")
        if role == "supervisor" and (not legacy or handoff):
            # A crash after durable retirement or retry may have a terminating signal
            # instead of an exit code. The verified outcome and idle listener are required.
            require(re.fullmatch("[1-9][0-9]*", runs))
            continue
        code = launch._field(data, "last exit code")
        if result.kind == "failed":
            require(runs == "1" and code in ("0", "43", "75"))
        else:
            require(runs == "1" and code == ("43" if result.kind == "legacy failure" else "0"))


def _listener():
    require(site.processes("/usr/sbin/lsof", "-b", "-w", "-nP", "-t", "-iTCP:" + str(service.PORT),
                           "-sTCP:LISTEN") == {1})
    rows = site.text("/usr/sbin/netstat", "-anv", "-p", "tcp").splitlines()
    require(len(rows) > 2 and "process:pid" in rows[1])
    suffix = "." + str(service.PORT)
    listeners = []
    for line in rows[2:]:
        row = line.split()
        require(len(row) >= 19 and row[0] in ("tcp4", "tcp6", "tcp46"))
        if row[5] not in ("TIME_WAIT", "CLOSED") and (row[3].endswith(suffix) or row[4].endswith(suffix)):
            listeners.append(row[:6])
    require(listeners == [["tcp4", "0", "0", service.HOST + suffix, "*.*", "LISTEN"]])
    # Recv-Q does not include connections waiting for accept().
    queues = site.text("/usr/sbin/netstat", "-Lan", "-p", "tcp").splitlines()
    pending, = (row.split() for row in queues if row.split()[-1:] == [service.HOST + suffix])
    require(len(pending) == 2 and re.fullmatch(r"0/0/[1-9][0-9]*", pending[0]))


def _offline(config, plan, boot, gate, *, resume=None):
    require(site.boot() == boot and not os.path.lexists(STATE / "active") and not site.engines())
    uid = config["service_uid"]
    require(os.path.samestat(os.fstat(gate), app_reservation.GATE.lstat()))
    require(site.account(uid) == plan.account)
    site.groups(uid, config["groups"])
    require(_read(site.CONTROL / "mode") == ("1 hold " + config["enrollment"] + "\n").encode())
    home = Path(pwd.getpwuid(plan.login_uid).pw_dir)
    for name in (".mlx-serve/window.lock", ".deep-mountain-app/session.sock"):
        require(not os.path.lexists(home / name))
    # The serving login checked the key. Revalidate its metadata without opening the credential.
    key = home / ".deep-mountain-app/access/api-key"
    for path in (key.parent.parent, key.parent):
        _directory(path, plan.login_gid, 0o700, plan.login_uid)
    st = site.checked_file(key, plan.login_uid)
    asset_copy._no_acl([key])
    require(st.st_mode == stat.S_IFREG | 0o600 and st.st_dev == site.CONTROL.stat().st_dev
            and [controller_volume.volume_uuid(site.CONTROL, site.CONTROL.stat()), st.st_ino,
                 st.st_mtime_ns, st.st_size, 0o600] == config["key_metadata"])
    result = _outcome(plan, boot)
    _inactive(plan, result, resume=resume)
    for name in (f"gui/{plan.login_uid}/{service.LABEL}", f"gui/{plan.login_uid}/{service.HEALTH_LABEL}",
                 "system/" + service.LABEL, f"user/{uid}/{service.LABEL}-trial",
                 f"user/{uid}/{service.LABEL}-controller", f"user/{uid}/{service.LABEL}-controller-rehearsal"):
        require(launch._print(name, 113) is None)
    if config["identity"] is not None:
        require(controller_transport.discover() == config["identity"])
    _listener()
    return result


def _swap(live, saved):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(live), os.fsencode(saved), 2):  # Darwin RENAME_SWAP
        raise OSError(ctypes.get_errno(), "cannot exchange protected release")
    for path in (live, saved):
        site.sync_directory(path.parent)


def _position(pairs, previous, target):
    """Only a prefix can be exchanged. Verify both sides even after an interrupted rename."""
    def seal(path, kind):
        if kind == "enabled":
            raw = _read(path, mode=0o600)
            require(len(raw) == 65 and raw.endswith(b"\n"))
            return raw[:-1].decode("ascii")
        return install.digest(site.read(path / "pinned.json"))

    moved = []
    for live, saved in pairs:
        actual = seal(live, saved.name), seal(saved, saved.name)
        require(previous != target and actual in ((previous, target), (target, previous)))
        moved.append(actual[0] == target)
    require(moved == sorted(moved, reverse=True))
    return sum(moved)


def _switch(pairs, previous, target, *, rollback):
    # The supervisor checks enabled before importing anything. Exchange it
    # last on activation and first on rollback, fencing both mixed layouts.
    count = _position(pairs, previous, target)
    require(count > 0 if rollback else count == 0)
    for index in (range(count - 1, -1, -1) if rollback else range(3)):
        _swap(*pairs[index])
        require(_position(pairs, previous, target) == (index if rollback else index + 1))


def _proof(boot, outcome, chosen, folder=None):
    if outcome.directory.name == boot:
        path = site.CONTROL / ("upgrade-" + boot + "-" + chosen)
    else:
        path = outcome.directory / ("upgrade-" + chosen)
    value = json.dumps([outcome.seal, chosen], separators=(",", ":")).encode()
    if folder is not None and not os.path.lexists(path):
        stage.put(folder / "proof", value, 0, 0, 0o444)
        asset_copy._publish(folder / "proof", path)
        site.sync_directory(path.parent)
    require(_read(path) == value)
    asset_copy._no_acl([path])


def _stage(folder, home, config, payload):
    uid = config["service_uid"]
    root = folder / "next"
    stage.mkdir(root, 0, 0, 0o700)
    for name, group in (("control", 0), ("holder", uid)):
        stage.mkdir(root / name, 0, group, 0o750 if group else 0o755)
        for filename, body in payload.items():
            stage.put(root / name / filename, body, 0, group, 0o440 if group else 0o444)
    holder = root / "holder"
    stage.mkdir(holder / "private", uid, uid, 0o700)
    stage.put(holder / "events", b"", uid, uid, 0o600)
    source = home / ".deep-mountain-app" / ("upgrade-" + config["prepared"]) / APP
    stage.copy_bundle(source, holder / APP, config["receipt"], config["login_uid"], config["login_gid"], uid,
                      prepared=config["prepared"])
    target = install.digest(payload["pinned.json"])
    stage.put(root / "enabled", (target + "\n").encode(), 0, 0, 0o600)
    for path in (root / "control", holder, root):
        site.sync_directory(path)
    return root


def _matching(old, new, previous):
    require(new["previous"] == previous)
    same_selection(old["receipt"], new["receipt"]["plan"])
    for name in ("sha256", "links"):
        require(old["receipt"][name] == new["receipt"][name])
    changed = {"files", "receipt", "release", "controller", "previous", "prepared"}
    require({k: v for k, v in old.items() if k not in changed} ==
            {k: v for k, v in new.items() if k not in changed})


def _check_pair(pairs, uid, previous, target, outcome, *, staged):
    count = _position(pairs, previous, target)
    for index, group in enumerate((0, uid)):
        live, saved = pairs[index]
        before, after = (saved, live) if index < count else (live, saved)
        old = _release(before, group, previous, initialized=True, hash_app=True)
        # The protected copy just hashed every cloned file on activation.
        # A first start can fail on either side of the sandbox identity check.
        # AppMetadata still requires both matching pins or neither.
        initialized = False if staged else (True if outcome.ready and outcome.seal == target else None)
        new = _release(after, group, target, initialized=initialized, hash_app=not staged)
        if not group:
            _matching(old, new, previous)
    return old, new


def _container(slot, uid):
    # Only the restricted identity may check its existing App Sandbox container.
    check = """import os, sys
assert os.getuid() == os.getgid() == int(sys.argv[2]) > 0
sys.path.append(sys.argv[1])
import controller_site as site
site.container_id(os.getuid())
assert not os.path.lexists(site.CONTAINER / 'Data/.mlx-serve/model-settings.json')
"""
    subprocess.run([app_background.INTERPRETER, "-IBS", "-c", check, slot, str(uid)], cwd="/",
                   user=uid, group=uid, extra_groups=[], env=dict(install.ENV, HOME=str(site.HOME)),
                   timeout=20, stdin=subprocess.DEVNULL, capture_output=True, check=True)


@contextmanager
def _exclusive(login, *, resume=False):
    require(sys.platform == "darwin" and not any((os.getuid(), os.geteuid(), os.getgid(), os.getegid())))
    print("Checking the installed jobs and waiting for the supervisor to exit…", flush=True)
    _directory(site.CONTROL, 0, 0o755)
    _directory(STATE, 0, 0o700)
    _directory(site.CONTROL / "releases", 0, 0o755)
    with ExitStack() as stack:
        end = time.monotonic() + 5
        while True:
            try:
                stack.enter_context(controller_attempt.administrative_lock())
                break
            except BlockingIOError:
                require(time.monotonic() < end)
                time.sleep(.1)
        boot = site.boot()
        current, seal = _current()
        uid, tag = current["service_uid"], current["tag"]
        user = pwd.getpwuid(login[0])
        require(login == (current["login_uid"], current["login_gid"]) and user.pw_gid == login[1] > 0)
        _directory(site.BASE, uid, 0o750)
        _directory(site.BASE / "releases", uid, 0o750)
        account = site.account(uid)
        jobs = controller_launch.supervised(account, login[0], tag, rehearsal=False)
        plan = site.startup.Installation(account, *login, tag, current["enrollment"], current["release"], False, jobs)
        require(current["image"] == install.tools())
        asset_copy._no_acl([app_reservation.GATE, STATE / "enabled", site.CONTROL / "mode"])
        owner = launch.definitions(plan)["supervisor"]
        owner.verify()
        while True:
            data = launch._print(owner.name)
            require(launch._field(data, "path") == str(owner.path))
            if not re.search(r"^\s*pid = ", data, re.M):
                break
            require(time.monotonic() < end)
            time.sleep(.1)
        fd = os.open(app_reservation.GATE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as lock:
            gate = lock.fileno()
            info = os.fstat(gate)
            require((info.st_uid, info.st_gid, info.st_mode, info.st_nlink) == (0, uid, stat.S_IFREG | 0o640, 1))
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(_current() == (current, seal))
            print("Checking the stopped attempt, login, worker lock and reserved listener…", flush=True)
            outcome = _offline(current, plan, boot, gate, resume=seal if resume else None)
            yield current, seal, plan, boot, gate, outcome


def _kickstart(plan):
    owner = launch.definitions(plan)["supervisor"]
    owner.verify()
    print("Starting the selected controller on the reserved listener…", flush=True)
    try:
        launch._call("/bin/launchctl", "kickstart", owner.name)
    except Exception:
        print("Start requested. Check status and retry ./deep-mountain start if still stopped.", flush=True)
        raise


def start(login, request):
    with _exclusive(login, resume=True) as (current, seal, plan, boot, gate, outcome):
        require(request == dict(start=boot, seal=seal, attempt=outcome.directory.name)
                and "controller_attempt.py" in current["files"])
        require(_read(STATE / "enabled", mode=0o600) == (seal + "\n").encode())
        if outcome.seal != seal:
            _proof(boot, outcome, seal)
        else:
            require(outcome.kind != "legacy failure")
        for root, group in ((site.CONTROL, 0), (site.BASE, current["service_uid"])):
            slot = root / "releases" / plan.tag
            initialized = True if outcome.seal == seal and outcome.ready else None
            require(_release(slot, group, seal, initialized=initialized, hash_app=False) == current)
        require(_offline(current, plan, boot, gate, resume=seal) == outcome)
        controller_attempt.request(boot, seal)
    _kickstart(plan)


def apply(folder, login, request):
    require(sys.platform == "darwin" and not any((os.getuid(), os.geteuid(), os.getgid(), os.getegid()))
            and folder.parent == site.BASE.parent and folder.resolve(strict=True) == folder)
    require(request["upgrade"] in ("activate", "rollback"))
    rollback = request["upgrade"] == "rollback"
    fields = {"target"} if rollback else {"receipt", "signer", "controller", "prepared"}
    require(set(request) == {"upgrade", "previous", "boot", "attempt", *fields}
            and re.fullmatch("[a-f0-9]{64}", request["previous"]))
    previous = request["previous"]
    with _exclusive(login) as (current, seal, plan, boot, gate, outcome):
        require(request["boot"] == boot and request["attempt"] == outcome.directory.name)
        uid, tag = current["service_uid"], current["tag"]
        common, holder = (root / "releases" / tag for root in (site.CONTROL, site.BASE))
        print("Checking protected releases and rollback material…", flush=True)
        pending = outcome.directory / "requested"
        require(rollback or not os.path.lexists(pending))
        staged = False
        if rollback:
            target = request["target"]
            require(target == seal and outcome.seal in (previous, target))
            saved = STATE / ("upgrade-" + target)
            _directory(saved, 0, 0o700)
        else:
            require(previous == seal == outcome.seal and _read(STATE / "enabled", mode=0o600) == (seal + "\n").encode())
            require(all(re.fullmatch("[a-f0-9]{64}", request[k]) for k in ("controller", "prepared"))
                    and request["signer"] == current["signer"])
            base = {k: v for k, v in current.items() if k not in ("files", "release")}
            base.update(receipt=request["receipt"], controller=request["controller"], previous=previous,
                        prepared=request["prepared"])
            app_protected.inventory(base["receipt"])
            _matching(current, base, previous)
            payload = install.release(folder, plan.account, base, install.observer(folder))
            new = json.loads(payload["pinned.json"])
            target = install.digest(payload["pinned.json"])
            saved = STATE / ("upgrade-" + target)
            if os.path.lexists(saved):
                # An interrupted selection may have published its bank before the first swap.
                _directory(saved, 0, 0o700)
            else:
                saved = _stage(folder, Path(pwd.getpwuid(login[0]).pw_dir), new, payload)
                staged = True
        pairs = ((common, saved / "control"), (holder, saved / "holder"), (STATE / "enabled", saved / "enabled"))
        old, new = _check_pair(pairs, uid, previous, target, outcome, staged=staged)
        _container(holder, uid)
        if staged:
            bank = STATE / ("upgrade-" + target)
            asset_copy._publish(saved, bank)
            site.sync_directory(STATE)
            pairs = tuple((live, bank / path.name) for live, path in pairs)
        require(_offline(current, plan, boot, gate) == outcome)
        chosen = previous if rollback else target
        if chosen != outcome.seal:
            _proof(boot, outcome, chosen, folder)
        if os.path.lexists(pending):
            require(rollback and json.loads(_read(pending)) == [boot, target])
            asset_copy._no_acl([pending])
            asset_copy._publish(pending, outcome.directory / ("cancelled-" + secrets.token_hex(8)))
            site.sync_directory(outcome.directory)
        print("Selecting the verified release…", flush=True)
        _switch(pairs, previous, target, rollback=rollback)
        require(_current() == ((old if rollback else new), chosen))
        print("Previous release restored." if rollback else "Upgrade selected.", flush=True)
        try:
            require(_offline(current, plan, boot, gate) == outcome)
        except Exception:
            print("Selection completed but the offline check failed. Stop before restarting.", flush=True)
            raise
        if rollback:
            return
        require("controller_attempt.py" in new["files"])
        controller_attempt.request(boot, chosen)
    _kickstart(plan)


def request_recovery():
    """Only the serving login can request review of a stopped installation."""
    import controller_manage

    if not controller_manage.installed() or controller_manage._state().stage != "stopped":
        raise ValueError("Recovery requires a stopped supervisor with no reservation for this boot.")
    current, seal = _current()
    require(installed_seal(current) == seal)
    request = dict(recover=site.boot(), seal=seal)
    print("Approve checks for an interrupted previous boot. Recovery leaves the service stopped.", flush=True)
    install.authorize(install.encode(install.sources(service.ROOT)[0], request))
    print("Recovery verified. Restart the Mac and sign in.")


def _parked(jobs, boot):
    """Socket demand may wake the supervisor, but must never give it another start."""
    owner = jobs["supervisor"]
    data = launch._print(owner.name)
    require(launch._field(data, "path") == str(owner.path) and launch._field(data, "last exit code") == "43")
    runs = int(launch._field(data, "runs"))
    expected = {1}
    if re.search(r"^\s*pid = ", data, re.M):
        require(runs > 1)
        expected = {owner.pid()}
    require(runs >= 1)
    for role in ("issuer", "holder"):
        require(launch._print(jobs[role].name, 113) is None)
    # The next boot discards queued requests. Never accept them, unload the
    # socket owner, or require a client to connect to test the reservation.
    owners = site.processes("/usr/sbin/lsof", "-b", "-w", "-nP", "-t", "-iTCP:" + str(service.PORT),
                            "-sTCP:LISTEN")
    require(expected <= owners <= expected | {1})
    try:
        (site.CONTROL / "run" / boot).lstat()
    except FileNotFoundError:
        return
    raise RuntimeError("boot already reserved")


def recover(login, request):
    """Review one older ready boot under exclusion. Do not grant a start on this boot."""
    import controller_recovery

    require(sys.platform == "darwin" and not any((os.getuid(), os.geteuid(), os.getgid(), os.getegid())))
    _directory(site.CONTROL, 0, 0o755)
    _directory(STATE, 0, 0o700)
    _directory(site.CONTROL / "run", 0, 0o711)
    config, seal = _current()
    boot = site.boot()
    require(request == dict(recover=boot, seal=seal) and login == (config["login_uid"], config["login_gid"]))
    uid = config["service_uid"]
    account = site.account(uid)
    definitions = controller_launch.supervised(account, login[0], config["tag"], rehearsal=False)
    plan = site.startup.Installation(account, *login, config["tag"], config["enrollment"],
                                     config["release"], False, definitions)
    jobs = launch.definitions(plan)
    previous = controller_recovery.incident(boot, seal, plan)
    require(previous is not None)

    def check():
        require(_current() == (config, seal))
        require(site.read(site.CONTROL / "mode") == ("1 hold " + plan.enrollment + "\n").encode())
        for job in jobs.values():
            job.verify()
        require(launch.session(plan) is not None)
        _parked(jobs, boot)
        if config["identity"] is not None:
            require(controller_transport.discover() == config["identity"])

    folder = site.CONTROL / "run" / boot

    def reserve():
        # Consume this boot before unlink, even if recording success later fails.
        folder.mkdir(mode=0o700)
        folder.chmod(0o711)
        site.sync_directory(folder.parent)

    controller_recovery.recover(previous, boot, seal, plan, check, reserve=reserve)
    require(controller_recovery.incident(boot, seal, plan) is None)
    site.put(folder / "recovered", [previous.boot, seal])
    site.sync_directory(folder.parent)
