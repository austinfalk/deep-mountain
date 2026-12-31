"""Bind the three launchd jobs to one protected release and one desktop login."""
from contextlib import ExitStack, contextmanager
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import select
import signal
import socket
import stat
import subprocess
import threading
import time
from uuid import UUID

import app_bundle
import app_plan
import app_protected
import app_reservation
import app_trial
import app_worker
import asset_copy
import controller_attempt
import controller_guard
import controller_foreground
import controller_link
import controller_login
import controller_observe
import controller_peer
from controller_protocol import Refused, _read, _remaining, require
import controller_recovery
import controller_settings
import controller_startup as startup
import controller_supervisor
import controller_volume
import ownership
import service


ROOT = Path(__file__).parent
LIB = ROOT / "identity.dylib"
BASE = app_reservation.GATE.parent
CONTROL = BASE.with_name(ownership.DIRECTORY)
SERVICE = "_deepmountain"
HIDDEN_ATTRIBUTE = "dsAttrTypeNative:IsHidden"
HOME = BASE.with_name("deep-mountain-service")
CONTAINER = HOME / "Library/Containers" / app_bundle.APP_ID
ROLES = ("supervisor", "holder", "issuer")


def checked_file(path, owner):
    st = path.lstat()
    require(st.st_uid == owner and stat.S_ISREG(st.st_mode) and not st.st_mode & 0o022
            and st.st_nlink == 1 and st.st_size <= 2_000_000 and path.resolve(strict=True) == path)
    return st


def read(path, owner=0):
    checked_file(path, owner)
    return path.read_bytes()


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def put(path, value):
    """Publish one complete record in the writer's private directory."""
    tmp = path.with_suffix(".writing")
    with tmp.open("x") as f:
        json.dump(value, f, separators=(",", ":"))
        f.flush()
        os.fchmod(f.fileno(), 0o444 if not os.getuid() else 0o600)
        os.fsync(f.fileno())
    require(not os.path.lexists(path))
    tmp.rename(path)
    sync_directory(path.parent)


def wait(path, end):
    while not path.exists():
        require(time.monotonic() < end)
        time.sleep(.05)
    return json.loads(read(path))


def container_id(uid):
    marker = CONTAINER / ".com.apple.containermanagerd.metadata.plist"
    data = CONTAINER / "Data"
    directories = []
    for path in (HOME, CONTAINER.parent.parent, CONTAINER.parent, CONTAINER, data):
        st = path.lstat()
        require(path.resolve(strict=True) == path and st.st_uid == uid and stat.S_ISDIR(st.st_mode)
                and not st.st_mode & 0o022)
        if path in (CONTAINER, data):
            directories.append((st.st_dev, st.st_ino))
    st = checked_file(marker, uid)
    with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        require(os.path.samestat(st, os.fstat(src.fileno())))
        raw = src.read(st.st_size + 1)
        require(len(raw) == st.st_size and os.path.samestat(st, marker.lstat())
                and os.fstat(src.fileno()).st_ctime_ns == st.st_ctime_ns)
    metadata = plistlib.loads(raw)
    require(type(metadata) is dict and metadata.get("MCMMetadataIdentifier") == app_bundle.APP_ID)
    value = metadata.get("MCMMetadataUUID")
    require(type(value) is str)
    identifier = UUID(value)
    require(identifier.int and str(identifier) == value.lower())
    require({p.name for p in CONTAINER.iterdir()} == {marker.name, "Data"})
    return (tuple(directories), identifier), (st.st_dev, st.st_ino)


def existing_container(uid):
    return container_id(uid) if os.path.lexists(CONTAINER) else None


def text(*args):
    return controller_login._call(*args).decode().strip()


def processes(*args):
    result = subprocess.run(args, cwd="/", stdin=subprocess.DEVNULL, capture_output=True, timeout=2,
                            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
    require(result.returncode in (0, 1) and not result.stderr and bool(result.stdout) == (result.returncode == 0))
    return {int(pid) for pid in result.stdout.split()}


def engines():
    return processes("/usr/bin/pgrep", "-x", app_bundle.ENGINE)


def account(uid):
    user = pwd.getpwnam(SERVICE)
    require(type(uid) is int and 0 < uid < 2**31 and user == pwd.getpwuid(uid)
            and (user.pw_uid, user.pw_gid, user.pw_dir, user.pw_shell) == (uid, uid, str(HOME), "/usr/bin/false"))
    return user


def groups(uid, expected=None):
    """Require the private primary group and independently check every membership."""
    for attribute, value in (("Password", "*"), (HIDDEN_ATTRIBUTE, "1")):
        require(text("/usr/bin/dscl", ".", "-read", "/Users/" + SERVICE, attribute)
                == attribute + ": " + value)
    group = grp.getgrnam(SERVICE)
    require(group.gr_gid == uid and group == grp.getgrgid(uid) and not group.gr_mem)
    record = text("/usr/bin/dscl", ".", "-read", "/Groups/" + SERVICE)
    require(not re.search(r"^(GroupMembership|GroupMembers|NestedGroups):", record, re.M))
    for table, attribute in (("/Users", "UniqueID"), ("/Users", "PrimaryGroupID"), ("/Groups", "PrimaryGroupID")):
        records = text("/usr/bin/dscl", ".", "-list", table, attribute).splitlines()
        require([row.split()[0] for row in records if row.split()[-1:] == [str(uid)]] == [SERVICE])
    values = sorted(int(gid) for gid in text("/usr/bin/id", "-G", SERVICE).split())
    require(uid in values and len(set(values)) == len(values) and all(0 < n < 2**31 for n in values))
    if expected is not None:
        require(values == expected and all(type(n) is int for n in expected))
    return values


def gate(uid, *, free):
    path = app_reservation.GATE
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        require((st.st_uid, st.st_gid, st.st_nlink, st.st_mode) == (0, uid, 1, stat.S_IFREG | 0o640))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if free:
                raise
        else:
            require(free)
        return st.st_dev, st.st_ino, st.st_ctime_ns
    finally:
        os.close(fd)


def boot():
    value = text("/usr/sbin/sysctl", "-n", "kern.bootsessionuuid").lower().replace("-", "")
    require(re.fullmatch("[0-9a-f]{32}", value))
    return value


class AppMetadata:
    """Only an authenticated first initialization may add a MACL to the app root."""

    def __init__(self, app, uid, seal, *, supervisor, upgraded=False):
        self.app, self.uid, self.seal = app, uid, seal
        # An upgrade has a new app inode. Preserve both prior pins for rollback.
        suffix = "-" + seal if upgraded else ""
        self.pin = CONTROL / ("app-metadata" + suffix)
        self.guard = CONTROL / "state" / ("initialized" + suffix) if supervisor else None
        asset_copy._no_acl([app, *app.parents])
        self.before = self.snapshot()
        try:
            self.pin.lstat()
        except FileNotFoundError:
            require(self.before[-1] is None)
            if supervisor:
                require(not os.path.lexists(self.guard))
            self.pinned = None
        else:
            self.pinned = self.before
            self.check_files()

    def snapshot(self):
        st = self.app.lstat()
        require(self.app.resolve(strict=True) == self.app
                and (st.st_uid, st.st_gid, st.st_mode) == (0, self.uid, stat.S_IFDIR | 0o550))
        return [self.seal, controller_volume.volume_uuid(self.app, st), st.st_ino,
                *app_protected.root_attributes(self.app, st)]

    def check_files(self):
        asset_copy._no_acl([self.app, self.pin] + ([self.guard] if self.guard else []))
        self.check()

    def check(self):
        require(self.pinned is not None and self.snapshot() == self.pinned)
        for path in (self.pin, self.guard):
            if path is not None:
                st = path.lstat()
                require(st.st_gid == 0 and st.st_mode == stat.S_IFREG | 0o444
                        and read(path) == json.dumps(self.pinned, separators=(",", ":")).encode())

    def initialized(self):
        """Supervisor after R, holder after P. Only the supervisor can seal the first snapshot."""
        if self.pinned is None:
            after = self.snapshot()
            require(after[:-1] == self.before[:-1])
            if self.guard is not None:
                # An interrupted write or deletion of the public pin must never permit relearning.
                put(self.guard, after)
                put(self.pin, after)
            self.pinned = after
        self.check_files()


class Site:
    def __init__(self, role, config, stack):
        self.role, self.config, self.stack = role, config, stack
        self.spawn_lock = threading.Lock()
        self.stop = threading.Event()
        self.channels = {}
        self.worker = None
        self.state = CONTROL / "state"
        self.nonce = boot()
        self.exchange = controller_attempt.current(self.nonce)
        self.pair = self.exchange / "pair"
        self.stage = "login"
        self.route_uncertain = self.lost_worker = False
        self.restart = threading.Event()
        slot = BASE / "releases" / config["tag"]
        self.private, self.app = slot / "private", slot / "DeepMountain.app"
        self.plan = config["receipt"]["plan"]
        self.uid = config["service_uid"]
        self.accounts = {"supervisor": (0, 0), "holder": (self.uid, self.uid),
                         "issuer": (config["login_uid"], config["login_gid"])}
        self.inspector = (app_worker.Inspector(LIB) if role == "holder"
                          else controller_observe.Inspector(LIB) if role == "supervisor" else None)
        self.installation = startup.Installation(account(self.uid), *self.accounts["issuer"], config["tag"],
                                                 config["enrollment"], config["release"], False, self.jobs())
        self.seal = hashlib.sha256(read(ROOT / "pinned.json")).hexdigest()
        if role == "supervisor":
            self.live = controller_login.Jobs(self.installation, self.inspector, config["image"])
        else:
            self._attested(wait(self.exchange / "attested", time.monotonic() + 60))
        if role == "issuer":
            require(Path.home() == Path(pwd.getpwuid(self.installation.login_uid).pw_dir))
            def requested(number, _):
                if not self.stop.is_set():
                    if number == signal.SIGUSR2:
                        self.restart.set()
                    self.stop.set()

            signal.signal(signal.SIGUSR1, requested)
            signal.signal(signal.SIGUSR2, requested)
            self.expected_key_metadata = config["key_metadata"]

    def jobs(self):
        parts = []
        domains = ("system", f"user/{self.uid}", f"gui/{self.config['login_uid']}")
        for role, domain in zip(ROLES, domains):
            parts.extend((domain, read(ROOT / (role + ".plist"))))
        return tuple(parts)

    def _attested(self, facts):
        require(facts["boot"] == self.nonce and facts["seal"] == self.seal
                and facts["pids"][self.role] == os.getpid() and set(facts["pids"]) == set(ROLES))
        self.facts, self.peers = facts, facts["pids"]

    def aqua_session(self):
        return self.facts["asid"]

    def boot(self):
        return self.nonce

    def enabled(self):
        require(read(self.state / "enabled") == (self.seal + "\n").encode())
        require(read(CONTROL / "mode") == ("1 hold " + self.installation.enrollment + "\n").encode())

    def reserve(self):
        for path, mode in ((CONTROL, 0o755), (self.state, 0o700), (self.exchange.parent, 0o711)):
            st = path.lstat()
            require((st.st_uid, st.st_gid, st.st_mode) == (0, 0, stat.S_IFDIR | mode))
        asset_copy._no_acl([CONTROL, self.state, self.state / "enabled", self.exchange.parent,
                            app_reservation.GATE, CONTROL / "mode"])
        self.enabled()

        self.interrupted = controller_recovery.incident(self.nonce, self.seal, self.installation)
        self.exchange = controller_attempt.reserve(self.nonce, self.seal, self.installation.login_uid, self.uid)
        self.pair = self.exchange / "pair"

    def original_absent(self):
        for label in (service.LABEL, service.LABEL + "-health"):
            require(controller_login._print(f"gui/{self.installation.login_uid}/{label}", 113) is None)

    def prelaunch(self):
        self.enabled()
        self.original_absent()
        require(controller_recovery.incident(self.nonce, self.seal, self.installation) == self.interrupted and not engines())
        require(gate(self.uid, free=True) == self.baseline and account(self.uid) == self.installation.account)

    def wait_route(self):
        if self.config["identity"] is None:
            return controller_supervisor.Endpoint.local()
        import controller_transport

        # The pinned daemon may still be starting after login. Never retry a mutation.
        delay = 2
        while True:
            self.prelaunch()
            require(controller_login.session(self.installation) == self.live.asid)
            pids = processes("/usr/bin/pgrep", "-x", "tailscaled")
            if pids:
                daemon, = pids
                try:
                    watch = controller_transport.open_watch(self.config["identity"], daemon, rehearsal=False)
                except controller_transport.Starting:
                    pass
                else:
                    self.publication = self.stack.enter_context(ExitStack())
                    return self._watch(watch)
            time.sleep(delay)
            delay = min(delay * 2, 30)

    def _watch(self, watch):
        self.watch = watch
        return self.publication.enter_context(controller_foreground.endpoint(watch.host, watch, rehearsal=False))

    def detached(self):
        import controller_transport

        self.publication.close()
        previous = self.watch.pid
        initial = True

        def status():
            nonlocal previous, initial
            end = controller_link.deadline()
            while True:
                _remaining(end)
                pids = processes("/usr/bin/pgrep", "-x", "tailscaled")
                daemon, = pids or (None,)
                try:
                    observed = self.watch.standby(daemon, end)
                except controller_transport.Starting:
                    # Wait only for the new socket or our own watcher cleanup.
                    time.sleep(min(.1, _remaining(end)))
                    continue
                if not initial and previous == daemon:
                    _remaining(end)
                    return observed
                self.confirm_quiet(previous, daemon)
                previous, initial = daemon, False

        self.route = controller_supervisor.Endpoint(self.watch.host, None, status, rehearsal=False)
        return self.route

    def reconnect(self, end):
        self.publication.close()
        self.route = self._watch(self.watch.reopen(end))
        return self.route

    def recover_previous(self, listener):
        while not self.route.check(False):
            self.prelaunch()
            require(controller_login.session(self.installation) == self.live.asid)
            time.sleep(2)

        def check():
            self.enabled()
            self.original_absent()
            self.metadata.check_files()
            require(self.inspector.generation(listener) == self.generation)
            require(self.live.jobs["supervisor"].pid() == os.getpid())
            require(json.loads(read(self.exchange / "reserved")) == [os.getpid(), self.seal])
            require(controller_login.session(self.installation) == self.live.asid)
            for role in ("issuer", "holder"):
                require(controller_login._print(self.live.jobs[role].name, 113) is None)
            st = app_reservation.GATE.lstat()
            require((st.st_dev, st.st_ino, st.st_ctime_ns) == self.baseline)
            require(self.route.check(False))

        controller_recovery.recover(self.interrupted, self.nonce, self.seal, self.installation, check)
        self.interrupted = None

    def wait_login(self, listener):
        self.generation = self.inspector.generation(listener)

        def check():
            if not hasattr(self, "baseline"):
                self.stage = "jobs"
                self.baseline = gate(self.uid, free=True)
                require(type(self.config["groups"]) is list)
                groups(self.uid, self.config["groups"])
                for target in ("system/" + service.LABEL, f"user/{self.uid}/{service.LABEL}-trial",
                               f"user/{self.uid}/{service.LABEL}-controller",
                               f"user/{self.uid}/{service.LABEL}-controller-rehearsal"):
                    require(controller_login._print(target, 113) is None)
                self.metadata = AppMetadata(self.app, self.uid, self.seal, supervisor=True,
                                            upgraded="previous" in self.config)
                self.stage = "route"
                self.route = self.wait_route()
                if self.interrupted is not None:
                    self.stage = "recovery"
                    self.recover_previous(listener)
                self.stage = "jobs"
            self.prelaunch()
            self.route.check(False)

        asid, pids = self.live.start(self.reserve, check)
        self._attested(dict(boot=self.nonce, asid=asid, pids=pids, seal=self.seal))
        put(self.exchange / "attested", self.facts)
        self.stage = "verification"

    def current(self):
        require(os.getppid() == 1 and json.loads(read(self.exchange / "attested")) == self.facts)
        if self.role == "supervisor":
            self.enabled()
            self.live.verify()
            self.original_absent()
            require(gate(self.uid, free=False) == self.baseline)
            if self.metadata.pinned is not None:
                self.metadata.check()
        return self.login

    def _socket(self):
        return self.stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))

    def _listen(self, path, uid, gid):
        listener = self._socket()
        listener.bind(str(path))
        if not os.getuid():
            os.chown(path, uid, gid)
        os.chmod(path, 0o660 if gid else 0o600)
        st = path.lstat()
        require((st.st_uid, st.st_gid) == (uid, gid) and stat.S_ISSOCK(st.st_mode))
        listener.listen(1)
        return listener

    def _connect(self, path, end):
        sock = self._socket()
        sock.settimeout(max(.01, end - time.monotonic()))
        sock.connect(str(path))
        return sock

    def _accept(self, listener, end):
        listener.settimeout(max(.01, end - time.monotonic()))
        with listener:
            return self.stack.enter_context(listener.accept()[0])

    def _peer(self, sock, role):
        uid, gid = self.accounts[role]
        return controller_peer.verify(sock, pid=self.peers[role], uid=uid, gid=gid,
                                      audit_session=self.aqua_session() if role == "issuer" else None)

    def rendezvous(self, role, end):
        require(role == self.role)
        x, ch = self.exchange, self.channels
        if role == "supervisor":
            # Darwin supplies the pidversion from the peer audit token.
            me = self._listen(x / "self", 0, 0)
            with self._connect(x / "self", end) as s, self._accept(me, end) as t:
                owner = self._peer(t, role)
                require(owner == self._peer(s, role))
            pending = {"h": self._listen(x / "h", 0, self.uid), "l": self._listen(x / "l", 0, self.uid),
                       "i": self._listen(x / "i", self.installation.login_uid, 0)}
            put(x / "listening", True)
            for key, listener in pending.items():
                ch[key] = self._accept(listener, end)
            holder, issuer = self._peer(ch["h"], "holder"), self._peer(ch["i"], "issuer")
            require(self._peer(ch["l"], "holder") == holder)
            put(x / "identities", [owner, issuer, holder, self.generation])
        else:
            require(wait(x / "listening", end) is True)
            for key in ("hl" if role == "holder" else "i"):
                ch[key] = self._connect(x / key, end)
                self._peer(ch[key], "supervisor")
            if role == "issuer":
                listener = self._listen(self.pair / "direct", self.installation.login_uid, self.uid)
                put(self.pair / "listening", True)
                ch["d"] = self._accept(listener, end)
            else:
                while not (self.pair / "listening").exists():
                    require(time.monotonic() < end)
                    time.sleep(.05)
                ch["d"] = self._connect(self.pair / "direct", end)
        owner, issuer, holder, generation = wait(x / "identities", end)
        peers = [controller_peer.Peer(*value) for value in (owner, issuer, holder)]
        self.login = controller_link.Login(self.boot(), self.installation.enrollment, self.installation.release,
                                           self.aqua_session(), *peers, generation, False)
        if role != "supervisor":
            other = "holder" if role == "issuer" else "issuer"
            require(self._peer(ch["d"], other) == getattr(self.login, other))
        return self.current()

    @contextmanager
    def container(self, login):
        require(self.current() == login and Path.home() == HOME and set(os.getgroups()) <= set(self.config["groups"]))
        st = self.private.lstat()
        require(st.st_uid == self.uid and st.st_mode == stat.S_IFDIR | 0o700)
        asset_copy._no_acl([self.private])
        previous = existing_container(self.uid)
        self.metadata = AppMetadata(self.app, self.uid, self.seal, supervisor=False,
                                    upgraded="previous" in self.config)
        app_protected.verify(self.app, self.config["receipt"], *self.config["signer"],
                             root_macl_sha256=self.metadata.before[-1])
        require(self.current() == login and self.metadata.snapshot() == self.metadata.before)
        require(existing_container(self.uid) == previous)
        # macOS may atomically rewrite the marker during the signed --version probe.
        data = app_trial.initialize(self.app)
        identity = container_id(self.uid)
        require(data == CONTAINER / "Data" and (previous is None or previous[0] == identity[0]))
        expected = app_plan.settings(self.app, self.plan)
        # A shutdown between writing settings and claiming the active marker
        # leaves no incident for the supervisor. The holder owns the gate here.
        if previous is not None and os.path.lexists(data / ".mlx-serve/model-settings.json"):
            require(self.current() == login and not engines())
            controller_settings.clear(HOME, json.dumps(expected, sort_keys=True).encode(), self.uid)
        with app_trial.model_settings(data, expected) as settings:
            def verified():
                self.metadata.check()
                require(container_id(self.uid) == identity and settings() is None)
            # The holder checks the supervisor's seal after P, before borrowing the listener.
            yield data, verified

    @contextmanager
    def holder_channels(self, login):
        require(self.current() == login)
        control = controller_link.Link(self.channels["h"], login.owner, self.spawn_lock)
        control.send(b"R", controller_link.deadline())
        require(control.read(1, time.monotonic() + 30) == b"P")
        self.metadata.initialized()
        yield self.channels["h"], self.channels["d"], self.channels["l"]

    @contextmanager
    def issuer_channels(self, login):
        require(self.current() == login)
        yield self.channels["i"], self.channels["d"]

    def opened(self, pid):
        require(type(pid) is int and pid > 1 and self.current() == self.login)
        self.worker = pid

    @contextmanager
    def owner_channels(self, login):
        # Bundle inspection and first sandbox launch may take minutes.
        loan, holder, issuer = (self.channels[key] for key in "lhi")
        end = time.monotonic() + 1400
        while True:
            require(self.current() == login)
            if time.monotonic() >= end:
                raise TimeoutError("worker verification timed out")
            self.route.check(False)
            ready = select.select([loan, holder, issuer], [], [], 1)[0]
            if ready:
                require(ready == [holder] and self._peer(holder, "holder") == login.holder)
                require(_read(holder, 1, end, self.spawn_lock) == b"R")
                require(self.current() == login and self._peer(holder, "holder") == login.holder)
                self.metadata.initialized()
                break
        yield loan, holder, issuer

    @contextmanager
    def endpoint(self, login):
        require(self.current() == login)
        yield self.route

    def authorize(self, login):
        self.stage = "startup"
        require(login == self.current() and read(self.state / "active") ==
                controller_guard.payload(self.nonce, self.exchange.name))
        control = controller_link.Link(self.channels["h"], login.holder, self.spawn_lock)
        control.send(b"P", controller_link.deadline())

    def idle(self, login):
        require(login == self.current() and self.worker is None and not engines())
        rows = text("/usr/sbin/lsof", "-w", "-nP", "-a", "-p", str(login.holder.pid), "-Fn",
                    str(app_reservation.GATE)).splitlines()
        require("n" + str(app_reservation.GATE) in rows)

    def observer(self, grant, fd):
        self.observed = controller_observe.Observer(
            LIB, grant, holder_executable=self.config["image"],
            worker_executable=str(self.app / app_protected.MAIN), listener_fd=fd)
        return self.observed

    def target(self, grant, pid):
        require(self.worker in (None, pid) and engines() == {pid} and self.route.session is not None)
        return self.route.session

    def _serving(self, grant, pid):
        require(self.current() == self.login and engines() == {pid})
        require(self.observed.review(grant, pid) is None)
        # Socket ownership doesn't need filesystem lookups on unresponsive mounts.
        owners = processes("/usr/sbin/lsof", "-b", "-w", "-nP", "-t", "-iTCP:" + str(grant.port), "-sTCP:LISTEN")
        expected = {os.getpid(), grant.holder.pid, pid}
        require(expected <= owners <= expected | {1})

    def publishable(self, grant, pid, session):
        require(self.target(grant, pid) == session)
        self._serving(grant, pid)

    def local_ready(self, grant, pid):
        require(self.worker is None)
        self._serving(grant, pid)
        put(self.exchange / "ready", [pid, grant.listener])
        self.worker = pid
        self.stage = "serving"
        self.ready_since = time.monotonic()

    def observe_loss(self, pid):
        # Observe before closing the control links. Their closure can itself stop a healthy worker.
        if self.stage in ("startup", "serving") and self.worker in (None, pid):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                self.lost_worker = not engines()

    def restarting(self, pid):
        self.stage = "drain"
        require(type(pid) is int and pid == self.worker)
        put(self.exchange / "restart", pid)
        self.restart.set()

    def draining(self, pid):
        self.stage = "drain"
        require(type(pid) is int and pid == self.worker)
        put(self.exchange / "draining", pid)
        require(self.current() == self.login)

    def retired(self, grant, pid):
        require(self.worker == pid and self.current() == self.login and not engines())
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            self.worker = None
            return
        raise RuntimeError("retirement unconfirmed")

    def ready(self, pid):
        require(type(pid) is int and pid > 1 and self.current() == self.login)
        self.worker = pid

    def drain(self, pid, check):
        # Renew until two complete snapshots show no remaining requests after withdrawal.
        require(self.stop.is_set() and pid == self.worker)
        end, quiet = time.monotonic() + 1200, 0
        while quiet < 2:
            require(time.monotonic() < end)
            check()
            quiet = quiet + 1 if self._quiet() else 0
            if quiet < 2:
                time.sleep(.5)
        check()

    def confirm_quiet(self, *others):
        # A verified direct client may finish on the same worker. An active
        # proxy or an ambiguous connection cannot survive route withdrawal.
        quiet = 0
        for _ in range(4):
            quiet = quiet + 1 if self._quiet(proxy=(self.watch.pid, *others)) else 0
            if quiet == 2:
                return
            time.sleep(.25)
        raise Refused("backend connections still closing")

    def _quiet(self, *, proxy=None):
        suffix = "." + str(service.PORT)
        address = service.HOST + suffix
        with self.spawn_lock:
            rows = text("/usr/sbin/netstat", "-anv", "-p", "tcp").splitlines()
        header = ("Proto Recv-Q Send-Q Local Address Foreign Address (state) rxbytes txbytes rhiwat shiwat "
                  "process:pid state options gencnt flags flags1 usecnt rtncnt fltrs")
        require(len(rows) > 2 and rows[1].split() == header.split())
        listening = closing = False
        clients, accepted = set(), set()
        for line in rows[2:]:
            row = line.split()
            require(len(row) >= 19 and row[0] in ("tcp4", "tcp6", "tcp46"))
            local, peer, state = row[3:6]
            if state in ("TIME_WAIT", "CLOSED"):
                continue
            if proxy is not None and address in (local, peer) and state in (
                    "FIN_WAIT_1", "FIN_WAIT_2", "CLOSE_WAIT", "CLOSING", "LAST_ACK"):
                # A closing peer must not hide another, still active proxy.
                closing = True
                continue
            if local.endswith(suffix):
                require(local == address and row[0] == "tcp4")
                if state == "LISTEN":
                    require(not listening and peer == "*.*")
                    listening = True
                elif proxy is None:
                    return False
                else:
                    require(state == "ESTABLISHED" and peer not in accepted)
                    accepted.add(peer)
            elif proxy is not None and peer == address:
                owner = re.fullmatch(r".+:([1-9][0-9]*)", row[-9])
                require(row[0] == "tcp4" and state == "ESTABLISHED" and owner
                        and int(owner[1]) not in proxy and local not in clients)
                clients.add(local)
        require(listening)
        if closing:
            return False
        require(accepted == clients)
        return True

    def confirm_exit(self, pid):
        # Both user jobs must have exited cleanly and actually released the gate.
        deadline = time.monotonic() + 12
        while True:
            require(not engines() and time.monotonic() < deadline)
            rows = [controller_login._print(self.live.jobs[role].name) for role in ("holder", "issuer")]
            if not any(re.search(r"^\s*pid = ", data, re.M) for data in rows):
                require(all(controller_login._field(data, "last exit code") == "0" for data in rows))
                try:
                    require(gate(self.uid, free=True) == self.baseline)
                    break
                except BlockingIOError:
                    pass
            time.sleep(.2)
        put(self.exchange / "retired", pid)


    def reconcile(self, listener):
        """Finish a failed attempt while this supervisor still owns the listener."""
        import controller_transport

        def check():
            self.enabled()
            self.original_absent()
            require(self.inspector.generation(listener) == self.generation)
            require(self.live.jobs["supervisor"].pid() == os.getpid())
            require(controller_attempt.current(self.nonce) == self.exchange)
            require(json.loads(read(self.exchange / "reserved")) == [os.getpid(), self.seal])
            require(self.live.asid is not None and controller_login.session(self.installation) == self.live.asid)
            for role in ("holder", "issuer"):
                require(controller_login._print(self.live.jobs[role].name, 113) is None)
            owners = processes("/usr/sbin/lsof", "-b", "-w", "-nP", "-t",
                               "-iTCP:" + str(service.PORT), "-sTCP:LISTEN")
            require(os.getpid() in owners and owners <= {1, os.getpid()} and not engines())
            if self.config["identity"] is not None:
                require(controller_transport.discover() == self.config["identity"])
            if hasattr(self, "metadata") and self.metadata.pinned is not None:
                self.metadata.check_files()

        statuses = controller_login.release_companions(self.live.jobs, wait=60)
        check()
        incident = controller_recovery.incident(self.nonce, self.seal, self.installation, same_boot=True)
        if incident:
            require(incident.login == self.login)
            controller_recovery.recover(incident, self.nonce, self.seal, self.installation, check, same_boot=True)
        require(not os.path.lexists(self.state / "active"))
        current_gate = gate(self.uid, free=True)
        if hasattr(self, "baseline"):
            require(current_gate == self.baseline)
        check()
        return statuses


def run(role, config):
    if role == "supervisor":
        return controller_attempt.run(config)
    with ExitStack() as stack:
        site = Site(role, config, stack)
        if role == "holder":
            startup.holder(site)
        else:
            require(role == "issuer")
            startup.issuer(site)
