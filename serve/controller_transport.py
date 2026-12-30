"""One local, version-pinned, foreground Serve watcher owned by the supervisor."""
from contextlib import ExitStack, contextmanager, suppress
import hashlib
from http.client import HTTPResponse, IncompleteRead
import io
import json
import os
import re
import socket
import stat
import sys
import threading

from controller_link import deadline
import controller_login
import controller_peer
from controller_protocol import Refused, _remaining, require
import controller_route
from controller_supervisor import Disconnected


_PATH = "/private/var/run/tailscaled.socket"
_BUS = "watch-ipn-bus?mask=2"
_SERVE = "serve-config"
_STATUS = "status?peers=false"
_PROFILE = "profiles/current"
_LIMIT = 1 << 20
_EMPTY = (b"{}", b"null")
_EMPTY_TAGS = {hashlib.sha256(data).hexdigest() for data in _EMPTY}


class Starting(Refused):
    """A read-only check is waiting for startup or watcher cleanup."""


class _Reader(io.RawIOBase):
    """Bound each recv, including partial HTTP headers, by one absolute deadline."""
    def __init__(self, sock, end):
        self.sock, self.end = sock, end
        self.left = _LIMIT + 32768  # Include HTTP headers and chunk framing.

    def makefile(self, mode):
        require(mode == "rb")
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, data):
        if self.end is None:
            # The established watcher is bounded per notification until shutdown.
            self.sock.settimeout(None)
            return self.sock.recv_into(data)
        require(self.left > 0)
        self.sock.settimeout(_remaining(self.end))
        size = self.sock.recv_into(memoryview(data)[:self.left])
        self.left -= size
        return size


def _object(data):
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=controller_route._unique)
    require(type(obj) is dict)
    return obj


def _notification(response):
    line = response.readline(_LIMIT + 1)
    if not line:
        raise EOFError
    require(len(line) <= _LIMIT and line.endswith(b"\n"))
    obj = _object(line)
    require(obj.get("State") in (None, 6) and obj.get("ErrMessage") is None
            and not obj.get("Suspended") and not obj.get("BrowseToURL")
            and obj.get("LoginFinished") is None)
    return obj


class _Watch:
    def __init__(self, identity, pid, rehearsal):
        self.identity, self.pid, self.rehearsal = identity, pid, rehearsal
        self.peer = self.version = None
        self.closed = self.posted = self.previously_posted = False
        self.eof = threading.Event()
        self.lost = threading.Event()
        self.successor = None
        self.stack = ExitStack()

    @contextmanager
    def _request(self, path, end, *, body=None, tag=None):
        require(path in (_BUS, _SERVE, _STATUS, _PROFILE))
        if body is None:
            request = f"GET /localapi/v0/{path} HTTP/1.1\r\n"
        else:
            require(path == _SERVE and body == self.body and tag in _EMPTY_TAGS)
            request = (f"POST /localapi/v0/{path} HTTP/1.1\r\nIf-Match: {tag}\r\n"
                       f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n")
        request += "Host: local-tailscaled.sock\r\nConnection: close\r\n\r\n"
        info = os.lstat(_PATH)
        require(stat.S_ISSOCK(info.st_mode) and info.st_uid == 0)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(_remaining(end))
            sock.connect(_PATH)
            peer = controller_peer.verify(sock, pid=self.pid, uid=0, gid=0)
            require(os.path.samestat(info, os.lstat(_PATH)) and self.peer in (None, peer))
            self.peer = peer
            if body is not None:
                self._live()
            sock.settimeout(_remaining(end))
            sock.sendall(request.encode("ascii") + (body or b""))
            reader = _Reader(sock, end)
            with HTTPResponse(reader) as response:
                response.begin()
                version, = response.headers.get_all("Tailscale-Version", [])
                require(response.status == 200 and re.fullmatch(r"1\.106\.7(?:-t[0-9a-f]+(?:-g[0-9a-f]+)?)?", version)
                        and self.version in (None, version))
                transfer = response.getheader("Transfer-Encoding")
                length = response.getheader("Content-Length")
                require(transfer is None or (transfer.lower() == "chunked" and length is None))
                require(length is None or (length.isdecimal() and int(length) <= _LIMIT))
                self.version = version
                _remaining(end)
                yield response, reader

    def _exited(self):
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return True
        return False

    def _read(self, path, end):
        try:
            with self._request(path, end) as (response, _):
                data = response.read(_LIMIT + 1)
                require(len(data) <= _LIMIT and response.getheader("Content-Length") in (None, str(len(data))))
                _remaining(end)
                return data, tuple(response.headers.get_all("ETag", []))
        except (FileNotFoundError, ConnectionError, IncompleteRead, controller_peer.Refused) as error:
            # The process may exist before the socket is bound or listening.
            # Retry only the first status read, before accepting any peer.
            if (path == _STATUS and self.peer is None
                    and isinstance(error, (FileNotFoundError, ConnectionRefusedError))):
                raise Starting from None
            if hasattr(self, "session") and not self.lost.is_set() and self._exited():
                raise Disconnected from None
            raise

    def _profile(self, end, node):
        profile = _object(self._read(_PROFILE, end)[0])
        require(type(profile["ID"]) is str and profile["ID"] and profile["NodeID"] == node
                and type(profile["ControlURL"]) is str)
        return profile["ID"], profile["ControlURL"]

    def _identity(self, end, *, initial=False, previous=None):
        status = _object(self._read(_STATUS, end)[0])
        require(not status.get("Peer") and status["Version"] == self.version)
        starting = status["BackendState"] in ("NoState", "Starting")
        if initial and starting:
            raise Starting
        require(status["BackendState"] == "Running" or
                (starting and previous is not None and self.pid != previous.pid))
        peer = status["Self"]
        if starting and peer is None:
            peer = {}
        require(type(peer) is dict and peer.get("Expired", False) is False)
        if starting:
            # A successor may have loaded the profile before the network map.
            require(peer.get("ID", "") in ("", previous.node)
                    and peer.get("DNSName", "") in ("", previous.host + ".")
                    and status.get("CertDomains") in (None, [], [previous.host])
                    and type(peer.get("Online", False)) is bool
                    and type(peer.get("InNetworkMap", False)) is bool)
            return self._profile(end, previous.node), False
        require(type(peer.get("Online")) is bool and type(peer.get("InNetworkMap")) is bool)
        # Without a map v1.106.7 emits empty Self identifiers. Only an
        # already verified profile may sustain local service in that state.
        if not peer["InNetworkMap"] and peer.get("ID") == peer.get("DNSName") == "":
            require(status.get("CertDomains") in (None, []))
            if initial:
                raise Starting
            require(previous is not None)
            return self._profile(end, previous.node), False
        require(type(peer["ID"]) is str and peer["ID"]
                and peer["DNSName"].endswith(".") and status["CertDomains"] == [peer["DNSName"][:-1]])
        facts = [peer["ID"], peer["DNSName"], status["CertDomains"]]
        binding = hashlib.sha256(json.dumps(facts, separators=(",", ":")).encode()).hexdigest()
        # Only the read-only installation probe starts without a node binding.
        require(self.identity in (None, binding))
        self.identity = binding
        if initial and peer["InNetworkMap"] is False:
            raise Starting
        self.node, self.host = peer["ID"], peer["DNSName"][:-1]
        return self._profile(end, self.node), peer["Online"] and peer["InNetworkMap"]

    def start(self, end):
        self.profile, _ = self._identity(end, initial=True)
        self.response, self.reader = self.stack.enter_context(self._request(_BUS, end))
        first = _notification(self.response)
        require(first["Version"] == self.version and first["State"] == 6)
        self.session = first["SessionID"]
        self.body = controller_route.foreground(self.host, self.session, rehearsal=self.rehearsal)
        self.reader.end = None
        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.thread.start()
        self.verify(self.host, self.session, end)

    def _drain(self):
        try:
            while not self.closed:
                notice = _notification(self.response)
                require("SessionID" not in notice and notice.get("Version", self.version) == self.version)
        except Exception as error:
            if not self.closed:
                if isinstance(error, EOFError):
                    self.eof.set()
                elif not isinstance(error, (ConnectionError, IncompleteRead)):
                    self.lost.set()
                with suppress(OSError):
                    self.reader.sock.shutdown(socket.SHUT_RDWR)

    def _live(self):
        require(not self.closed and not self.lost.is_set())
        if self.eof.is_set() or (not self.thread.is_alive() and self._exited()):
            raise Disconnected
        require(self.thread.is_alive())
        try:
            peer = controller_peer.verify(self.reader.sock, pid=self.pid, uid=0, gid=0)
        except controller_peer.Refused:
            if self.eof.is_set() or self._exited():
                raise Disconnected from None
            raise
        require(peer == self.peer)

    def verify(self, host, session, end):
        require(host == self.host and session == (None if self.closed else self.session))
        require(not self.lost.is_set())
        if self.eof.is_set() and not self.closed:
            raise Disconnected
        profile, online = self._identity(end, previous=self)
        require(profile == self.profile and not self.lost.is_set())
        if not self.closed:
            self._live()
        _remaining(end)
        return online

    def standby(self, pid, end):
        """Prove absence or an empty configuration. Never POST while detached."""
        require(self.closed and not self.lost.is_set())
        old = self.successor or self
        if pid != old.pid:
            require(old._exited())
        if pid is None:
            # A crash can leave a root-owned Unix socket with no listener.
            try:
                info = os.lstat(_PATH)
                require(stat.S_ISSOCK(info.st_mode) and info.st_uid == 0)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                    sock.settimeout(_remaining(end))
                    sock.connect(_PATH)
            except (FileNotFoundError, ConnectionRefusedError):
                return b"{}", False
            raise Refused("unexpected local daemon")
        if self.successor is None or pid != old.pid:
            probe = _Watch(self.identity, pid, self.rehearsal)
            probe.version = self.version
            if pid == old.pid:
                require(self.eof.is_set())
                probe.peer = self.peer
            self.successor = probe
        probe = self.successor

        def ready():
            profile, online = probe._identity(end, previous=self)
            require(profile == self.profile)
            return online

        before = ready()
        _, data, tags = probe.get(end)
        require(tags == (hashlib.sha256(data).hexdigest(),))
        if data != b"{}" and self.posted and pid == self.pid:
            # Closing the stream can precede removal of its foreground entry.
            controller_route.expect(data, self.host, "foreground", self.session, rehearsal=self.rehearsal)
            raise Starting
        require(data == b"{}" or (data == b"null" and not self.posted and not self.previously_posted))
        probe.previously_posted = self.posted or self.previously_posted
        return data, ready() and before

    def reopen(self, end):
        """Keep the enrolled identity and profile across fresh sessions."""
        require(self.closed and (self.posted or self.successor is not None) and not self.lost.is_set())
        prior = self.successor or self
        new = _Watch(self.identity, prior.pid, self.rehearsal)
        new.peer, new.version = prior.peer, self.version
        new.previously_posted = self.posted or self.previously_posted
        try:
            new.start(end)
            require(new.profile == self.profile and new.session != self.session)
            return new
        except BaseException:
            new.close()
            raise

    def get(self, end):
        data, tags = self._read(_SERVE, end)
        if self.previously_posted and not self.posted:
            require(data == b"{}")
        return 200, data, tags

    def post(self, body, if_match, end):
        require(not self.posted and type(body) is bytes and type(if_match) is str)
        self.posted = True
        with self._request(_SERVE, end, body=body, tag=if_match) as (response, _):
            return response.status

    def close(self):
        if self.closed:
            return
        self.closed = True
        if hasattr(self, "reader"):
            with suppress(OSError):
                self.reader.sock.shutdown(socket.SHUT_RDWR)
            self.reader.sock.close()
        if hasattr(self, "thread") and self.thread.ident is not None:
            self.thread.join(1)
            require(not self.thread.is_alive())
        self.stack.close()


def discover():
    """Install-time only. Pin an online node after a read-only, empty Serve check."""
    require(sys.platform == "darwin" and os.getuid() == os.geteuid() == 0)
    try:
        end = deadline()
        pid = int(controller_login._call("/usr/bin/pgrep", "-x", "tailscaled"))
        require(1 < pid < 2**31)
        probe = _Watch(None, pid, False)
        profile, online = probe._identity(end)
        require(online)
        _, data, tags = probe.get(end)
        require(data in _EMPTY and tags == (hashlib.sha256(data).hexdigest(),))
        controller_route.expect(data, probe.host, "off")
        require(probe._identity(end) == (profile, True))
        _remaining(end)
        return probe.identity
    except Exception:
        raise Refused("cannot verify an unused local Serve configuration") from None


def open_watch(identity, daemon_pid, *, rehearsal=False):
    """Verify the independently recorded node, DNS name and certificate domains."""
    require(sys.platform == "darwin" and os.getuid() == os.geteuid() == 0
            and type(daemon_pid) is int and 1 < daemon_pid < 2**31 and type(rehearsal) is bool
            and type(identity) is str and re.fullmatch("[0-9a-f]{64}", identity))
    watch = _Watch(identity, daemon_pid, rehearsal)
    try:
        watch.start(deadline())
        return watch
    except Starting:
        watch.close()
        raise
    except BaseException:
        watch.close()
        raise Refused("cannot establish local Serve authority") from None
