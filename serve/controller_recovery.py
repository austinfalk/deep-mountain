"""Retire one interrupted, previously ready worker after a verified change of boot."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import NamedTuple

import app_background
import app_plan
import app_reservation
import asset_copy
import controller_guard
import controller_link
import controller_peer
from controller_protocol import Refused, require
import controller_site as site


class Incident(NamedTuple):
    boot: str
    stamp: tuple
    worker: int
    generation: int


def incident(boot, seal, plan):
    """Bind the marker to the protected records of this release, never to a time or PID alone."""
    state = site.CONTROL / "state"
    marker = state / "active"
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return None
    owner = os.geteuid()
    require(info.st_mode == stat.S_IFREG | 0o600 and info.st_size == 35)
    match = re.fullmatch(rb"1 ([0-9a-f]{32})\n", site.read(marker, owner))
    require(match is not None)
    previous = match[1].decode("ascii")
    require(previous != boot)
    folder = site.CONTROL / "run" / previous
    for path in (folder.parent, folder):
        st = path.lstat()
        require(st.st_uid == owner and st.st_mode == stat.S_IFDIR | 0o711)
    paths = [folder / name for name in ("reserved", "attested", "identities", "ready")]
    require(all(path.lstat().st_mode == stat.S_IFREG | 0o444 for path in paths))
    asset_copy._no_acl([state, marker, folder.parent, folder, *paths])
    reserved, facts, peers, ready = (json.loads(site.read(path, owner)) for path in paths)
    *jobs, generation = peers
    require(len(jobs) == 3 and all(type(row) is list and len(row) == 4 for row in jobs))
    login = controller_link.Login(previous, plan.enrollment, plan.release, facts.get("asid"),
                                  *(controller_peer.Peer(*row) for row in jobs), generation, False)
    plan.verify(login, plan.definitions, boot=previous, audit_session=facts["asid"])
    worker, listener = ready
    pids = dict(supervisor=login.owner.pid, issuer=login.issuer.pid, holder=login.holder.pid)
    require(reserved == [login.owner.pid, seal] and facts["boot"] == previous and facts["seal"] == seal
            and facts["pids"] == pids
            and type(worker) is int and 1 < worker < 2**31
            and worker not in pids.values() and type(listener) is int and listener == generation)
    for name in ("draining", "retired"):
        try:
            (folder / name).lstat()
        except FileNotFoundError:
            continue
        raise Refused("prior worker already draining or retired")
    stamp = info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size
    return Incident(previous, stamp, worker, generation)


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


def recover(expected, boot, seal, plan, check, *, reserve=None):
    """Hold the independent GPU gate across the guard's own lock and last identity check."""
    require(type(expected) is Incident)
    state = site.CONTROL / "state"
    gate = app_reservation.GATE
    with os.fdopen(os.open(gate, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lock:
        fd = lock.fileno()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def retired():
            require(site.boot() == boot and incident(boot, seal, plan) == expected)
            require(site.read(state / "enabled", os.geteuid()) == (seal + "\n").encode())
            require(check() is None and not site.engines())
            info = os.fstat(fd)
            require((info.st_uid, info.st_gid, info.st_mode, info.st_nlink)
                    == (os.geteuid(), plan.account.pw_uid, stat.S_IFREG | 0o640, 1))
            require(os.path.samestat(info, gate.lstat()))
            asset_copy._no_acl([gate, state / "enabled"])

        def finalize():
            retired()
            clear_settings(plan, seal)
            retired()
            if reserve is not None:
                require(reserve() is None)

        retired()
        controller_guard.reconcile(state, expected.boot, expected.stamp, finalize)
