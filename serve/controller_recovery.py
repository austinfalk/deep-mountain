"""Retire a verified interrupted attempt without granting another start."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import NamedTuple, Optional

import app_background
import app_plan
import app_reservation
import asset_copy
import controller_attempt
import controller_guard
import controller_link
import controller_peer
from controller_protocol import require
import controller_site as site


class Incident(NamedTuple):
    boot: str
    stamp: tuple
    worker: Optional[int]
    attempt: Optional[str]
    login: controller_link.Login
    draining: bool

    @property
    def generation(self):
        return self.login.listener


def incident(boot, seal, plan, *, same_boot=False):
    """Only an attempt-bound marker can identify a failed start before readiness."""
    state = site.CONTROL / "state"
    marker = state / "active"
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return None
    owner = os.geteuid()
    require(info.st_mode == stat.S_IFREG | 0o600 and info.st_size in (35, 44))
    data = site.read(marker, owner)
    match = re.fullmatch(rb"[12] ([0-9a-f]{32})(?: ([0-9a-f]{8}))?\n", data)
    require(match is not None)
    previous = match[1].decode("ascii")
    attempt = match[2].decode("ascii") if match[2] else None
    require(data == controller_guard.payload(previous, attempt))
    require(type(same_boot) is bool and same_boot == (previous == boot))
    require(not same_boot or attempt is not None)
    root = site.CONTROL / "run" / previous
    folder = controller_attempt.current(previous)
    require(folder == (root / attempt if attempt else root))
    for path in (folder.parent, folder):
        st = path.lstat()
        require(st.st_uid == owner and st.st_mode == stat.S_IFDIR | 0o711)
    present = {p.name for p in folder.iterdir()}
    require(not present.intersection(("retired", "retired.writing")))
    stopping = present.intersection(("draining", "restart"))
    if same_boot:
        require(not present.intersection(("blocked", "blocked.writing", "draining.writing", "restart.writing")))
    if stopping:
        require(attempt and not same_boot and "ready" in present)
    names = ["reserved", "attested", "identities", *stopping]
    if attempt is None or "ready" in present:
        names.append("ready")
    paths = [folder / name for name in names]
    require(all(path.lstat().st_mode == stat.S_IFREG | 0o444 for path in paths))
    asset_copy._no_acl([state, marker, folder.parent, folder, *paths])
    records = {path.name: json.loads(site.read(path, owner)) for path in paths}
    facts = records["attested"]
    require(type(facts) is dict and set(facts) == {"boot", "seal", "asid", "pids"})
    require(type(records["identities"]) is list and len(records["identities"]) == 4)
    *jobs, generation = records["identities"]
    require(all(type(row) is list and len(row) == 4 for row in jobs))
    login = controller_link.Login(previous, plan.enrollment, plan.release, facts.get("asid"),
                                  *(controller_peer.Peer(*row) for row in jobs), generation, False)
    plan.verify(login, plan.definitions, boot=previous, audit_session=facts["asid"])
    pids = dict(supervisor=login.owner.pid, issuer=login.issuer.pid, holder=login.holder.pid)
    require(records["reserved"] == [login.owner.pid, seal] and type(records["reserved"][0]) is int)
    require(facts["boot"] == previous and facts["seal"] == seal and facts["pids"] == pids
            and all(type(pid) is int for pid in facts["pids"].values()))
    worker = None
    if "ready" in records:
        require(type(records["ready"]) is list and len(records["ready"]) == 2)
        worker, listener = records["ready"]
        require(type(worker) is int and 1 < worker < 2**31 and worker not in pids.values()
                and type(listener) is int and listener == generation)
        require(all(type(records[name]) is int and records[name] == worker for name in stopping))
    stamp = info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size
    return Incident(previous, stamp, worker, attempt, login, bool(stopping))


def clear_settings(plan, seal):
    """The older installed holder cannot clean up for an attended recovery."""
    raw = site.read(site.CONTROL / "releases" / plan.tag / "pinned.json")
    require(hashlib.sha256(raw).hexdigest() == seal)
    config = json.loads(raw)
    uid = plan.account.pw_uid
    require(config["tag"] == plan.tag and config["service_uid"] == uid and config["release"] == plan.release)
    app = site.BASE / "releases" / plan.tag / "DeepMountain.app"
    expected = app_plan.settings(app, config["receipt"]["plan"])
    # Both the administrator staging directory and the supervisor slot contain
    # the digest-checked helper. The restricted account cannot read the former.
    source = site.read(Path(__file__).with_name("controller_settings.py"))
    subprocess.run([app_background.INTERPRETER, "-IBS", "-c", source, site.HOME, str(uid)],
                   input=json.dumps(expected, sort_keys=True).encode(), cwd="/", timeout=20, check=True,
                   user=uid, group=uid, extra_groups=[], capture_output=True,
                   env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(site.HOME), "LC_ALL": "C"})


def recover(expected, boot, seal, plan, check, *, reserve=None, same_boot=False):
    """Hold the independent GPU gate across the guard's own lock and last identity check."""
    require(type(expected) is Incident and (not same_boot or reserve is None))
    state = site.CONTROL / "state"
    gate = app_reservation.GATE
    with os.fdopen(os.open(gate, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lock:
        fd = lock.fileno()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def verify_incident():
            require(site.boot() == boot and incident(boot, seal, plan, same_boot=same_boot) == expected)
            require(site.read(state / "enabled", os.geteuid()) == (seal + "\n").encode())

        def retired():
            require(check() is None and not site.engines())
            info = os.fstat(fd)
            require((info.st_uid, info.st_gid, info.st_mode, info.st_nlink)
                    == (os.geteuid(), plan.account.pw_uid, stat.S_IFREG | 0o640, 1))
            require(os.path.samestat(info, gate.lstat()))
            asset_copy._no_acl([gate, state / "enabled"])
            verify_incident()

        def finalize():
            retired()
            clear_settings(plan, seal)
            retired()
            if reserve is not None:
                require(reserve() is None)
                verify_incident()

        verify_incident()
        retired()
        controller_guard.reconcile(state, expected.boot, expected.stamp, finalize, attempt=expected.attempt)
