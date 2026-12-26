"""Direct, authenticated supervisor conversations. One per job per start.

The site independently pins the boot, login session, release, job identities,
listener generation and enrollment. The wire carries no paths, job names,
model selections, credentials or generic commands. Never forward a channel.
"""
from dataclasses import dataclass
import socket
import struct
import threading
import time

import app_lease
import controller_launch
import controller_peer
import controller_protocol as protocol
import service
from controller_protocol import Grant, Identity, require


@dataclass(frozen=True)
class Login:
    """One verified Aqua session and the three live job instances."""
    boot: str
    enrollment: str
    release: str
    audit_session: int
    owner: controller_peer.Peer
    issuer: controller_peer.Peer
    holder: controller_peer.Peer
    listener: int
    rehearsal: bool

    def __post_init__(self):
        peers = (self.owner, self.issuer, self.holder)
        require(all(type(p) is controller_peer.Peer and type(p.pidversion) is int
                    and 0 < p.pidversion < 2**31 and type(p.pid) is int and 1 < p.pid < 2**31
                    for p in peers))
        require(len({p.pid for p in peers}) == 3 and type(self.audit_session) is int
                and 0 < self.audit_session < 2**32 - 1)
        require(all(type(n) is int and n == 0 for n in (self.owner.uid, self.owner.gid)))
        self.grant("0" * 32)  # Apply the same exact identity and deployment checks before contact.

    def grant(self, nonce):
        return Grant(self.boot, self.enrollment, self.release, nonce, Identity(*self.issuer[:3]),
                     Identity(*self.holder[:3]), self.listener, controller_launch._port(self.rehearsal))

    def ticket(self, grant):
        require(type(grant) is Grant and self.grant(grant.nonce) == grant)
        return (bytes.fromhex(grant.nonce) + grant.hello()
                + struct.pack("!IIIII", self.audit_session, self.owner.pid, self.owner.pidversion,
                              self.issuer.pidversion, self.holder.pidversion))


# Command, request time, worker PID, client port, descriptor, device, inode.
# Echo the whole frame only after an independent, timely observation.
REQUEST = struct.Struct("!cQIIIQQ")


def stamp_ns():
    # Python 3.9 on macOS gives time.monotonic_ns() a process-relative
    # epoch. The POSIX clock is comparable across the three jobs.
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def deadline():
    return time.monotonic() + app_lease.REPLY_WINDOW


class Link:
    def __init__(self, stream, peer, spawn_lock, *, audit_session=None):
        self.stream = stream
        self.peer = peer
        self.audit_session = audit_session
        self.spawn_lock = spawn_lock
        self._lock = threading.Lock()
        self.verify()

    def verify(self):
        p = self.peer
        require(controller_peer.verify(self.stream, pid=p.pid, uid=p.uid, gid=p.gid,
                                       audit_session=self.audit_session) == p)

    def read(self, size, end):
        self.verify()
        value = protocol._read(self.stream, size, end, self.spawn_lock)
        self.verify()
        return value

    def send(self, data, end):
        self.verify()
        protocol._idle(self.stream)
        protocol._send(self.stream, data, end)

    def receive_grant(self, login, end):
        template = login.ticket(login.grant("0" * 32))
        data = self.read(len(template), end)
        grant = login.grant(data[:16].hex())
        require(data == login.ticket(grant))
        return grant

    def finish(self, pid, timeout):
        # The other role can still be draining. No more renewals or HTTP
        # probes are legal after this terminal request.
        end = time.monotonic() + timeout
        frame = REQUEST.pack(b"D", stamp_ns(), pid, 0, 0, 0, 0)
        self.send(frame, end)
        require(self.read(len(frame), end) == frame)
        self.stream.shutdown(socket.SHUT_WR)

    def request(self, code, pid, *, port=0, fd=0, identity=(0, 0)):
        # The issuer's readiness and renewal threads share this link.
        end = deadline()
        require(self._lock.acquire(timeout=protocol._remaining(end)))
        try:
            frame = REQUEST.pack(code, stamp_ns(), pid, port, fd, *identity)
            self.send(frame, end)
            require(self.read(len(frame), end) == frame)
        finally:
            self._lock.release()

    def review(self, grant, pid, connected):
        port = 0
        if connected is not None:
            require(type(connected) is socket.socket and connected.getpeername() == (service.HOST, grant.port))
            host, port = connected.getsockname()
            require(host == service.HOST and 1024 < port <= 65535)
        self.request(b"V", 0 if pid is None else pid, port=port)

    def reader(self, grant, pid, fd, identity):
        self.request(b"F", pid, fd=fd, identity=identity)
