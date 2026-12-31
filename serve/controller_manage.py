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


@contextmanager
def _verify(what):
    try:
        yield
    except (OSError, RuntimeError, ValueError, LookupError, TypeError, subprocess.SubprocessError,
            plistlib.InvalidFileException):
        raise ValueError(f"Cannot verify {what}. See serve/controller.md for recovery.") from None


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
    login: controller_link.Login = None
    worker: int = None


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
        exchange = site.CONTROL / "run" / boot
        waiting = _State("waiting", config, issuer.name)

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
            require(not (ready or draining or retired or _present(exchange / "reserved"))
                    and recovered == seal and re.fullmatch("[a-f0-9]{32}", previous) and previous != boot)
            return waiting._replace(stage="pending restart")
        if not retired:
            job = launch._print(owner.name)
            require(launch._field(job, "path") == str(owner.path))
            runs = launch._field(job, "runs")
            if runs == "0" and not _present(exchange):
                return waiting
            if runs != "1" or not re.search(r"^\s*pid = ", job, re.M):
                require(re.fullmatch("[1-9][0-9]*", runs) and launch._field(job, "last exit code") == "43"
                        and not _present(exchange))
                return waiting._replace(stage="stopped")
            supervisor = int(launch._field(job, "pid"))
            require(supervisor > 1)
        if not _present(exchange / "reserved"):
            require(not (ready or draining or retired))
            return waiting
        for path in (exchange.parent, exchange):
            st = path.lstat()
            require(st.st_uid == 0 and stat.S_ISDIR(st.st_mode) and not st.st_mode & 0o022)
        asset_copy._no_acl([exchange.parent, exchange])
        reserved, digest = record("reserved")
        pending = digest != seal
        if pending:
            # A switch after retirement cannot grant a session or another launch.
            require(retired and draining and ready and re.fullmatch("[a-f0-9]{64}", digest))
            proof = site.CONTROL / ("upgrade-" + boot + "-" + seal)
            require(json.loads(site.read(proof)) == [digest, seal])
            asset_copy._no_acl([proof])
        require(retired or reserved == supervisor)
        if not _present(exchange / "attested"):
            require(not (ready or draining or retired))
            return waiting
        facts = record("attested")
        pids = facts["pids"]
        require(facts["seal"] == digest and facts["boot"] == boot and set(pids) == set(site.ROLES)
                and pids["supervisor"] == reserved)
    if not draining and not retired:
        with _verify("the issuer and background holder"):
            job = launch._print(issuer.name)
            require(launch._field(job, "runs") == "1" and launch._field(job, "path") == str(issuer.path)
                    and launch._asid(job) == facts["asid"] and int(launch._field(job, "pid")) == pids["issuer"])
            _process(pids["issuer"], uid, gid, 1, config["image"])
            _process(pids["holder"], service_uid, service_uid, 1, config["image"])
    with _verify("the signed-in session and readiness records"):
        if not ready:
            require(not draining and not retired)
            return waiting._replace(stage="verifying")
        *peers, listener = record("identities")
        login = controller_link.Login(boot, plan.enrollment, plan.release, facts["asid"],
                                      *(controller_peer.Peer(*p) for p in peers), listener, False)
        plan.verify(login, definitions, boot=boot, audit_session=facts["asid"])
        require(pids == dict(supervisor=login.owner.pid, holder=login.holder.pid, issuer=login.issuer.pid))
        pid, generation = record("ready")
        require(type(pid) is int and 1 < pid < 2**31 and pid not in pids.values()
                and type(generation) is int and generation == login.listener)
        state = _State("ready", config, issuer.name, login, pid)
        if draining or retired:
            require(record("draining") == pid)
            if retired:
                require(record("retired") == pid)
                if pending:
                    return state._replace(stage="pending restart")
            return state._replace(stage="retired" if retired else "draining")
    with _verify("the running model server"):
        require(site.engines() == {pid})
        app = site.BASE / "releases" / root.name / "DeepMountain.app"
        _process(pid, service_uid, service_uid, login.holder.pid, app / app_protected.MAIN)
        require(not _present(exchange / "draining") and owner.pid() == reserved)
        return state


def status():
    if not installed():
        print("Automatic startup is not installed.")
        return
    stage = _state().stage
    if stage == "stopped":
        raise ValueError("Automatic startup stopped before recording this boot. "
                         "Run ./deep-mountain recover for an administrator check.")
    print("Automatic startup is " + stage + ".")


def wait_ready():
    end = time.monotonic() + 1800
    previous = None
    while True:
        state = _state()
        if state.stage == "ready":
            print(f"Ready on loopback port {service.PORT}.")
            return
        if state.stage not in ("waiting", "verifying"):
            raise ValueError("Automatic startup stopped before it was ready.")
        if state.stage != previous:
            print("Waiting for the desktop and service sessions…" if state.stage == "waiting"
                  else "Verifying the installed app and starting the worker…", flush=True)
            previous = state.stage
        if time.monotonic() >= end:
            raise ValueError("Startup is still pending. Check with ./deep-mountain status.")
        time.sleep(2)


def drain():
    state = _state()
    if state.stage == "ready":
        with _verify("the drain request"):
            launch._call("/bin/launchctl", "kill", "SIGUSR1", state.issuer)
    elif state.stage not in ("draining", "retired"):
        raise ValueError("The automatic server is not ready to drain.")
    end = time.monotonic() + 1500
    while state.stage != "retired":
        if time.monotonic() >= end:
            raise ValueError("Timed out waiting for confirmed retirement.")
        time.sleep(1)
        current = _state()
        if current != state._replace(stage=current.stage):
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

    with _verify("the installed model and login credential"):
        model = state.config["receipt"]["plan"]["default"]
        if not service.ID.fullmatch(model):
            raise ValueError("Invalid installed model.")
        token = controller_session.LoginKey(state.config["key_metadata"]).read()
    live()
    return service.PORT, token, model, live
