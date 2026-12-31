"""Read the installed controller's evidence as the serving login. Never import installed code."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import time
from typing import NamedTuple

import app_protected
import asset_copy
import controller_attempt
import controller_link
import controller_login as launch
import controller_peer
from controller_protocol import require
import controller_session
import controller_site as site
import service


DAEMON = Path("/Library/LaunchDaemons", service.LABEL + "-controller.plist")


def _present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


class _Changing(ValueError):
    """A live supervisor may be replacing the previous jobs or worker."""


@contextmanager
def _verify(what, error=ValueError):
    try:
        yield
    except (OSError, RuntimeError, ValueError, LookupError, TypeError, subprocess.SubprocessError,
            plistlib.InvalidFileException):
        raise error(f"Cannot verify {what}. See serve/controller.md for recovery.") from None


def installed():
    # Even an incomplete enrollment rules out falling back to another server.
    with _verify("automatic startup state"):
        daemon = _present(DAEMON)
        partial = not daemon and any(_present(path) for path in (site.HOME, site.BASE, site.CONTROL))
    if partial:
        raise ValueError("Automatic installation is incomplete. See serve/controller.md before retrying.")
    return daemon


class _State(NamedTuple):
    stage: str
    config: dict
    issuer: str
    exchange: Path
    login: controller_link.Login = None
    worker: int = None
    detail: str = ""


def _process(pid, uid, gid, parent, image):
    row = site.text("/bin/ps", "-ww", "-p", str(pid), "-o", "uid=,gid=,ppid=,comm=")
    require(row.split(None, 3) == [str(uid), str(gid), str(parent), str(image)])


def _state():
    with _verify("the installation and serving login"):
        raw = site.read(DAEMON)
        root = Path(plistlib.loads(raw)["WorkingDirectory"])
        require(root.parent == site.CONTROL / "releases" and re.fullmatch("app-[0-9a-f]{16}", root.name))
        pinned = root / "pinned.json"
        data = site.read(pinned)
        seal = hashlib.sha256(data).hexdigest()
        config = json.loads(data)
        uid, gid, service_uid = config["login_uid"], config["login_gid"], config["service_uid"]
        require(config["tag"] == root.name and os.getuid() == os.geteuid() == uid > 0
                and os.getgid() == os.getegid() == gid > 0)
        require(site.read(site.CONTROL / "mode") == ("1 hold " + config["enrollment"] + "\n").encode())
        domains = ("system", f"user/{service_uid}", f"gui/{uid}")
        definitions = tuple(part for role, domain in zip(site.ROLES, domains)
                            for part in (domain, site.read(root / (role + ".plist"))))
        plan = site.startup.Installation(site.account(service_uid), uid, gid, root.name,
                                         config["enrollment"], config["release"], False, definitions)
        jobs = launch.definitions(plan)
        owner, issuer = jobs["supervisor"], jobs["issuer"]
        require(owner.path == DAEMON and owner.data == raw)
        owner.verify()
        issuer.verify()
        asset_copy._no_acl([pinned, site.CONTROL / "mode"])
    with _verify("this boot's supervisor and launch records"):
        boot = site.boot()
        exchange = controller_attempt.current(boot)
        legacy = exchange == site.CONTROL / "run" / boot
        waiting = _State("waiting", config, issuer.name, exchange)

        def record(name):
            path = exchange / name
            value = json.loads(site.read(path))
            asset_copy._no_acl([path])
            return value

        # A successful retirement outlives all three processes. Check the root
        # records for this boot before requiring any of the jobs to still be live.
        ready = _present(exchange / "ready")
        draining = _present(exchange / "draining")
        retired = _present(exchange / "retired")
        if _present(exchange / "recovered"):
            previous, recovered = record("recovered")
            require(legacy and not (ready or draining or retired or _present(exchange / "reserved"))
                    and recovered == seal and re.fullmatch("[a-f0-9]{32}", previous) and previous != boot)
            return waiting._replace(stage="pending restart")
        if not _present(exchange / "reserved"):
            require(legacy and not (ready or draining or retired))
            job = launch._print(owner.name)
            require(launch._field(job, "path") == str(owner.path))
            runs = launch._field(job, "runs")
            if (runs == "0" and not _present(exchange)) or (runs == "1" and re.search(r"^\s*pid = ", job, re.M)):
                return waiting
            require(re.fullmatch("[1-9][0-9]*", runs) and launch._field(job, "last exit code") == "43"
                    and not _present(exchange))
            return waiting._replace(stage="stopped")
        for path in (exchange.parent, exchange):
            st = path.lstat()
            require(st.st_uid == 0 and stat.S_ISDIR(st.st_mode) and not st.st_mode & 0o022)
        asset_copy._no_acl([exchange.parent, exchange])
        reserved, digest = record("reserved")
        require(type(reserved) is int and 1 < reserved < 2**31 and re.fullmatch("[a-f0-9]{64}", digest))
        pending = digest != seal
        if pending:
            proof = (site.CONTROL / ("upgrade-" + boot + "-" + seal) if legacy
                     else exchange / ("upgrade-" + seal))
            require(json.loads(site.read(proof)) == [digest, seal])
            asset_copy._no_acl([proof])
        if _present(exchange / "blocked"):
            reason, = record("blocked")
            require(reason in controller_attempt.STAGES)
            return waiting._replace(stage="blocked", detail=reason)
        def supervisor_pid():
            job = launch._print(owner.name)
            require(launch._field(job, "path") == str(owner.path))
            return int(launch._field(job, "pid")) if re.search(r"^\s*pid = ", job, re.M) else None

        if _present(exchange / "requested"):
            require(record("requested") == [boot, seal])
            return waiting._replace(stage="starting" if supervisor_pid() else "requested")
        if _present(exchange / "failed"):
            reason, = record("failed")
            require(not (legacy or draining or retired) and reason in controller_attempt.STAGES)
            return waiting._replace(stage="pending restart" if pending else "failed", detail=reason)
        if _present(exchange / "retry"):
            require(not (legacy or draining or retired or pending))
            reason, number, delay = controller_attempt.retry_record(record("retry"))
            if supervisor_pid() != reserved:
                return waiting._replace(stage="failed", detail="retry backoff")
            return waiting._replace(stage="retrying", detail=f"{reason}, retry {number} after {delay}s")
        stopped = None
        if not retired:
            job = launch._print(owner.name)
            runs = launch._field(job, "runs")
            require(launch._field(job, "path") == str(owner.path) and re.fullmatch("[1-9][0-9]*", runs)
                    and (not legacy or runs == "1"))
            if not re.search(r"^\s*pid = ", job, re.M):
                # Only this fully attested legacy failure can be offered an upgrade.
                # The administrator must independently prove that all three jobs stopped.
                require(legacy and not (ready or draining) and launch._field(job, "last exit code") == "43"
                        and _present(exchange / "attested") and not site.engines())
                require(not any(_present(exchange / (name + ".writing"))
                                for name in ("ready", "draining", "retired", "failed", "blocked")))
                stopped = launch._print(issuer.name)
                require(launch._field(stopped, "path") == str(issuer.path) and launch._field(stopped, "runs") == "1"
                        and not re.search(r"^\s*pid = ", stopped, re.M)
                        and launch._field(stopped, "last exit code") == "43")
            else:
                require(not pending and int(launch._field(job, "pid")) == reserved)
        if not _present(exchange / "attested"):
            require(not (ready or draining or retired))
            return waiting
        facts = record("attested")
        pids = facts["pids"]
        require(facts["seal"] == digest and facts["boot"] == boot and set(pids) == set(site.ROLES)
                and pids["supervisor"] == reserved and all(type(n) is int and 1 < n < 2**31 for n in pids.values())
                and len(set(pids.values())) == len(site.ROLES))
    if not draining and not retired and stopped is None:
        with _verify("the issuer and background holder", ValueError if legacy else _Changing):
            job = launch._print(issuer.name)
            require(launch._field(job, "runs") == "1" and launch._field(job, "path") == str(issuer.path)
                    and launch._asid(job) == facts["asid"] and int(launch._field(job, "pid")) == pids["issuer"])
            _process(pids["issuer"], uid, gid, 1, config["image"])
            _process(pids["holder"], service_uid, service_uid, 1, config["image"])
    with _verify("the signed-in session and readiness records"):
        if not ready and stopped is None:
            require(not draining and not retired)
            return waiting._replace(stage="verifying")
        *peers, listener = record("identities")
        login = controller_link.Login(boot, plan.enrollment, plan.release, facts["asid"],
                                      *(controller_peer.Peer(*p) for p in peers), listener, False)
        plan.verify(login, definitions, boot=boot, audit_session=facts["asid"])
        require(pids == dict(supervisor=login.owner.pid, holder=login.holder.pid, issuer=login.issuer.pid))
        if stopped is not None:
            require(launch._asid(stopped) == login.audit_session)
            return waiting._replace(stage="pending restart" if pending else "legacy failure")
        pid, generation = record("ready")
        require(type(pid) is int and 1 < pid < 2**31 and pid not in pids.values()
                and type(generation) is int and generation == login.listener)
        state = waiting._replace(stage="ready", login=login, worker=pid)
        if draining or retired:
            require(record("draining") == pid)
            if retired:
                require(record("retired") == pid)
                if pending:
                    return state._replace(stage="pending restart")
            if _present(exchange / "restart"):
                require(not legacy and record("restart") == pid)
                if not retired or supervisor_pid() == reserved:
                    return state._replace(stage="restarting")
            return state._replace(stage="retired" if retired else "draining")
    with _verify("the running model server", ValueError if legacy else _Changing):
        require(site.engines() == {pid})
        app = site.BASE / "releases" / root.name / "DeepMountain.app"
        _process(pid, service_uid, service_uid, login.holder.pid, app / app_protected.MAIN)
        require(owner.pid() == reserved and controller_attempt.current(boot) == exchange
                and not any(_present(exchange / name) for name in
                            ("restart", "draining", "retry", "failed", "blocked", "requested")))
        return state


def _diagnose(state):
    if state.stage == "stopped":
        raise ValueError("Automatic startup stopped before recording this boot. "
                         "Run ./deep-mountain recover for an administrator check.")
    if state.stage == "legacy failure":
        raise ValueError("The previous controller failed before readiness. "
                         "Run ./deep-mountain upgrade to verify the stopped jobs and start this version.")
    if state.stage == "blocked":
        raise ValueError(f"Controller blocked during {state.detail}. Preserve the installation and see serve/controller.md.")
    if state.stage == "failed":
        raise ValueError(f"Controller failed during {state.detail}. Run ./deep-mountain start for a verified retry.")


def status():
    if not installed():
        print("Automatic startup is not installed.")
        return
    state = _state()
    _diagnose(state)
    if state.stage == "requested":
        print("Start requested but the supervisor is idle. Run ./deep-mountain start to resume.")
        return
    if state.stage == "pending restart" and "controller_attempt.py" in state.config.get("files", {}):
        print("Release selected. Run ./deep-mountain start to activate it on this boot.")
        return
    detail = f" ({state.detail})" if state.detail else ""
    print(f"Automatic startup is {state.stage}{detail}.")


def _poll():
    # Waiters can race a worker exit before the supervisor records the outcome.
    # Authentication, signals and release changes always require an immediate proof.
    end = time.monotonic() + 10
    while True:
        try:
            return _state()
        except _Changing:
            if time.monotonic() >= end:
                raise
            time.sleep(.5)


def wait_ready(*, after=None):
    end = time.monotonic() + 1800
    idle_since = None
    previous = None
    while True:
        state = _poll()
        _diagnose(state)
        if state.stage == "requested":
            if idle_since is None:
                idle_since = time.monotonic()
            if time.monotonic() - idle_since >= 20:
                raise ValueError("The supervisor did not start. Run ./deep-mountain start to resume.")
        else:
            idle_since = None
        if state.stage == "ready" and state.exchange != after:
            print(f"Ready on loopback port {service.PORT}.")
            return
        if state.stage in ("ready", "restarting") or (state.stage == "draining" and state.exchange == after):
            message = "Waiting for the previous worker to retire…"
        elif state.stage in ("waiting", "starting", "requested"):
            message = "Waiting for the desktop and service sessions…"
        elif state.stage == "verifying":
            message = "Verifying the installed app and starting the worker…"
        elif state.stage == "retrying":
            message = f"Retrying startup ({state.detail})…"
        else:
            raise ValueError("Automatic startup stopped before it was ready. Check ./deep-mountain status.")
        if message != previous:
            print(message, flush=True)
            previous = message
        if time.monotonic() >= end:
            raise ValueError("Startup is still pending. Check with ./deep-mountain status.")
        time.sleep(2)


def _signal(state, name):
    with _verify("the active issuer before signaling"):
        require(_state() == state)
        launch._call("/bin/launchctl", "kill", name, state.issuer)


def start(*, restart=False):
    import controller_upgrade

    state = _state()
    if state.stage == "ready":
        if not restart:
            print(f"Already ready on loopback port {service.PORT}.")
            return
        if (state.exchange == site.CONTROL / "run" / site.boot()
                or "controller_attempt.py" not in state.config["files"]):
            raise ValueError("Stop and upgrade the previous controller before using restart.")
        _signal(state, "SIGUSR2")
    elif state.stage in ("retired", "failed", "pending restart", "requested"):
        controller_upgrade.request_start()
    else:
        _diagnose(state)
        return wait_ready()
    wait_ready(after=state.exchange)


def drain():
    state = _state()
    if state.stage == "ready":
        _signal(state, "SIGUSR1")
    elif state.stage not in ("draining", "retired"):
        _diagnose(state)
        raise ValueError("The automatic server is not ready to drain.")
    end = time.monotonic() + 1500
    while state.stage != "retired":
        if time.monotonic() >= end:
            raise ValueError("Timed out waiting for confirmed retirement.")
        time.sleep(1)
        current = _poll()
        _diagnose(current)
        if current.stage not in ("ready", "draining", "retired") or current != state._replace(stage=current.stage):
            raise ValueError("Automatic server changed during drain.")
        state = current
    print("Automatic server retired.")


def session():
    if not installed():
        raise ValueError("Start the local server first.")
    state = _state()
    if state.stage != "ready":
        raise ValueError("The automatic server is not ready.")

    def live():
        if _state() != state:
            raise ValueError("Automatic server session changed.")

    live()
    with _verify("the installed model and login credential"):
        model = state.config["receipt"]["plan"]["default"]
        if not service.ID.fullmatch(model):
            raise ValueError("Invalid installed model.")
        token = controller_session.LoginKey(state.config["key_metadata"]).read()
    live()
    return service.PORT, token, model, live
