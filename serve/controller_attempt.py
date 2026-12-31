"""One boot may contain several independent admissions under the same system listener."""
from contextlib import contextmanager, ExitStack
import fcntl
import json
import os
import re
import secrets
import stat
import subprocess
import time

import asset_copy
import controller_launch
import controller_login
from controller_protocol import require
import controller_site as site


_ROOT = (0, 0)
STAGES = ("login", "jobs", "verification", "startup", "serving", "drain", "recovery", "route")


def _directory(path, mode):
    info = path.lstat()
    require((info.st_uid, info.st_gid, info.st_mode) == (*_ROOT, stat.S_IFDIR | mode)
            and path.resolve(strict=True) == path)
    asset_copy._no_acl([path])
    return info


@contextmanager
def administrative_lock():
    """Serialize the supervisor and attended changes, including gaps between worker locks."""
    state = site.CONTROL / "state"
    info = _directory(state, 0o700)
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(info, os.fstat(fd)))
        yield
    finally:
        os.close(fd)


def _record(path):
    data = site.read(path, _ROOT[0])
    info = path.lstat()
    require(info.st_gid == _ROOT[1] and info.st_mode == stat.S_IFREG | 0o444)
    asset_copy._no_acl([path])
    return json.loads(data)


def current(boot):
    """Resolve a single immutable exchange. Older installations used the boot directory itself."""
    require(re.fullmatch("[0-9a-f]{32}", boot))
    root = site.CONTROL / "run" / boot
    pointer = root / "current"
    try:
        pointer.lstat()
    except FileNotFoundError:
        return root
    _directory(root.parent, 0o711)
    _directory(root, 0o711)
    name = _record(pointer)
    require(type(name) is str and re.fullmatch("[0-9a-f]{8}", name))
    _directory(root / name, 0o711)
    return root / name


def request(boot, seal):
    """Record a verified restart or administrative start for this release and boot."""
    require(re.fullmatch("[0-9a-f]{64}", seal))
    previous = current(boot)
    _directory(previous, 0o711)
    require(not os.path.lexists(site.CONTROL / "state/active"))
    path = previous / "requested"
    if not os.path.lexists(path):
        pending = previous / ("request-" + secrets.token_hex(4))
        site.put(pending, [boot, seal])
        pending.replace(path)
        site.sync_directory(previous)
    require(_record(path) == [boot, seal])


def admitted(boot, seal, runs):
    """A launchd wake alone cannot reactivate an existing boot."""
    require(re.fullmatch("[1-9][0-9]*", runs))
    previous = current(boot)
    if not os.path.lexists(previous):
        return runs == "1"
    if not os.path.lexists(previous / "requested"):
        return False
    require(_record(previous / "requested") == [boot, seal])
    return True


def reserve(boot, seal, login_uid, service_uid):
    """Publish a fresh directory last. Rotation consumes the previous request atomically."""
    destination = site.CONTROL / "run" / boot
    root = destination
    if not os.path.lexists(destination):
        root = destination.with_name("boot-" + secrets.token_hex(8))
        root.mkdir(mode=0o700)
        root.chmod(0o711)
    else:
        require(not os.path.lexists(site.CONTROL / "state/active"))
    _directory(root, 0o711)
    # Keep pair/direct within Darwin's sockaddr_un. Never reuse an old exchange.
    name = secrets.token_hex(4)
    folder = root / name
    folder.mkdir(mode=0o700)
    folder.chmod(0o711)
    pair = folder / "pair"
    pair.mkdir(mode=0o700)
    os.chown(pair, login_uid, service_uid)
    pair.chmod(0o710)
    site.put(folder / "reserved", [os.getpid(), seal])
    pending = root / ("next-" + name)
    site.put(pending, name)
    pending.replace(root / "current")
    site.sync_directory(root)
    if root != destination:
        root.rename(destination)
        site.sync_directory(destination.parent)
    require(current(boot) == destination / name)
    return destination / name


# The budget is per running supervisor. A demand wake cannot grant another budget.
BACKOFF = (5, 20, 60)


def retry_record(record):
    stage, number, delay = record
    require(stage in STAGES and type(number) is int and 1 <= number <= len(BACKOFF)
            and type(delay) is int and delay == BACKOFF[number - 1])
    return stage, number, delay


def _retry(owner, listener, error, failures):
    """Decide only after both jobs have exited and the old authorization is gone."""
    stage = owner.stage
    if owner.route_uncertain or stage in ("drain", "recovery", "route"):
        site.put(owner.exchange / "blocked", ["route" if owner.route_uncertain else stage])
        return None
    if stage == "login" and owner.live.asid is None:
        # No companion may be launched before login. A previous guard still needs review.
        outcome = "blocked" if os.path.lexists(owner.state / "active") else "failed"
        site.put(owner.exchange / outcome, [stage])
        return None
    try:
        results = owner.reconcile(listener)
    except Exception:
        site.put(owner.exchange / "blocked", ["recovery"])
        raise
    transient = isinstance(error, (TimeoutError, BlockingIOError, subprocess.TimeoutExpired))
    if not (transient or owner.lost_worker or "75" in results.values()):
        site.put(owner.exchange / "failed", [stage])
        return None
    if stage == "serving" and time.monotonic() - owner.ready_since >= 300:
        failures = 0
    if failures >= len(BACKOFF):
        site.put(owner.exchange / "failed", [stage])
        return None
    delay = BACKOFF[failures]
    site.put(owner.exchange / "retry", [stage, failures + 1, delay])
    time.sleep(delay)
    return failures + 1


def _admit(owner, listener):
    job = owner.live.jobs["supervisor"]
    job.verify()
    require(job.pid() == os.getpid())
    runs = controller_login._field(controller_login._print(job.name), "runs")
    if not admitted(owner.nonce, owner.seal, runs):
        # Avoid repeated wakeups from stale clients. Never read a queued request.
        if not os.path.lexists(owner.state / "active"):
            for _ in range(128):
                try:
                    connection, _ = listener.accept()
                except BlockingIOError:
                    break
                connection.close()
        return False
    if os.path.lexists(owner.exchange):
        owner.enabled()
        require(not os.path.lexists(owner.state / "active") and not site.engines())
        controller_login.release_companions(owner.live.jobs)
    return True


def _supervise(config, listener):
    failures = 0
    first = True
    while True:
        stack = ExitStack()
        owner = site.Site("supervisor", config, stack)
        previous = owner.exchange
        try:
            with stack:
                if first and not _admit(owner, listener):
                    return
                first = False
                owner.confirm_exit(site.startup.supervisor(owner, listener))
        except Exception as error:
            if previous == owner.exchange:
                raise
            failures = _retry(owner, listener, error, failures)
            if failures is None:
                raise
            continue
        if not owner.restart.is_set():
            return
        # Keep a durable request through the gap between a clean drain and its replacement.
        request(owner.nonce, owner.seal)
        controller_login.release_companions(owner.live.jobs)
        failures = 0


def run(config):
    """Activate the system socket once, even across retries and explicit restarts."""
    with administrative_lock():
        inspector = site.controller_observe.Inspector(site.LIB)
        with controller_launch.activate_system(inspector, rehearsal=False) as listener:
            _supervise(config, listener)
