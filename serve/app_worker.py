"""One supervised App Sandbox worker. The caller owns the release, lock and listener."""
from contextlib import contextmanager
import ctypes
import fcntl
import os
from pathlib import Path
import secrets
import socket
import stat
import subprocess
import tempfile

from app_lease import Lease

HOST = "127.0.0.1"


class Refused(RuntimeError):
    """The controller could not establish an admission condition."""


def _require(value, message):
    if not value:
        raise Refused(message)


def unprivileged():
    _require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid(), "unsafe controller identity")


@contextmanager
def reservation():
    """Reserve a private test port for the lifetime of the controller."""
    unprivileged()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((HOST, 0))
        _require(listener.getsockname()[1] > 1024 and listener.getsockname()[1] != 8000, "unsafe test port")
        listener.listen(16)
        listener.setblocking(False)
        yield listener


@contextmanager
def trial_key():
    """Deliver one disposable credential by an unlinked, read-only descriptor."""
    unprivileged()
    token = secrets.token_hex(32)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "key"
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
            out.write(token.encode("ascii") + b"\n")
            before = os.fstat(out.fileno())
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0) as src:
            path.unlink()
            st = os.fstat(src.fileno())
            _require(os.path.samestat(st, before) and st.st_nlink == 0 and st.st_uid == os.getuid()
                     and st.st_mode == stat.S_IFREG | 0o600 and src.read(66) == token.encode("ascii") + b"\n",
                     "bad disposable credential descriptor")
            src.seek(0)
            os.set_blocking(src.fileno(), True)
            yield src.fileno(), token


class Inspector:
    """The unprivileged controller loads its own reviewed native helper once."""

    def __init__(self, library):
        unprivileged()
        self.lib = ctypes.CDLL(os.fspath(library))
        self.lib.dm_listener.argtypes = [ctypes.c_int] * 3
        self.lib.dm_listener.restype = ctypes.c_uint64
        self.lib.dm_worker.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
        self.sandbox = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
        self.sandbox.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]

    def generation(self, listener):
        host, port = listener.getsockname()
        _require(host == HOST and fcntl.fcntl(listener, fcntl.F_GETFL) & os.O_NONBLOCK
                 and not listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT), "unexpected reservation")
        value = self.lib.dm_listener(os.getpid(), listener.fileno(), port)
        _require(value, "no listener generation")
        return value

    def verify(self, child, exe, listener, generation, control_fd):
        _require(child.poll() is None and self.generation(listener) == generation, "worker or reservation changed")
        _require(self.lib.dm_worker(child.pid, control_fd, os.fsencode(exe)) == 1, "wrong worker owner or control")
        _require(self.lib.dm_listener(child.pid, listener.fileno(), listener.getsockname()[1]) == generation,
                 "different worker socket")
        for op in (None, b"network-outbound", b"network-bind"):
            _require(self.sandbox(child.pid, op, 0) == 1, "worker confinement unconfirmed")
        _require(child.poll() is None, "worker exited")


def _check_gate(gate, fds, output):
    output_fd = output if output is None or isinstance(output, int) else output.fileno()
    _require(type(gate) is int and gate > 2 and gate not in fds and gate != output_fd, "invalid gate descriptor")
    try:
        info = os.fstat(gate)
        flags = fcntl.fcntl(gate, fcntl.F_GETFL)
    except (OSError, OverflowError):
        raise Refused("unavailable gate descriptor") from None
    _require(info.st_mode == stat.S_IFREG | 0o640 and info.st_nlink == 1
             and info.st_uid == 0 and info.st_gid == os.getegid()
             and flags & os.O_ACCMODE == os.O_RDONLY
             and not flags & (getattr(os, "O_PATH", 0) | getattr(os, "O_EVTONLY", 0)), "unsafe gate")


@contextmanager
def trial(listener, inspector, command, home, output, authorize, *, gate=None, timeout=1500):
    """Start one verified local generation. Never start a replacement automatically.

    command(port, listener_fd, control_fd, key_fd) must be a reviewed renderer.
    authorize() checks the caller's trial lock and permission to continue. Keep
    that check local and bounded. A live lease is insufficient evidence of HTTP
    readiness. Call check() before sending any credential on a new connection.

    Optional gate is a borrowed read-only descriptor for a single-link regular
    file owned by root and the controller's effective group with mode 0640.
    The caller must already hold an exclusive flock on it, verify the expected
    gate in authorize() and keep it open through retirement. Descriptor checks
    cannot prove lock ownership. Never explicitly unlock the shared open file.
    """
    unprivileged()
    port = listener.getsockname()[1]
    _require(port > 1024 and port != 8000, "refusing service port")
    generation = inspector.generation(listener)
    _require(authorize() is None, "trial refused")
    with trial_key() as (key_fd, token):
        control, peer = socket.socketpair()
        with control, peer:
            control_fd = peer.fileno()
            fds = (listener.fileno(), control_fd, key_fd)
            _require(min(fds) > 2, "overlapping standard descriptors")
            args = command(port, *fds)
            if gate is not None:
                _check_gate(gate, fds, output)
                fds += (gate,)
            child = subprocess.Popen(args, cwd=home, env={"HOME": str(home), "TMPDIR": str(home) + "/",
                                     "PATH": "/usr/bin:/bin"}, pass_fds=fds, stdin=subprocess.DEVNULL,
                                     stdout=output, stderr=subprocess.STDOUT, start_new_session=True)

            def verify():
                _require(authorize() is None, "trial revoked")
                inspector.verify(child, args[0], listener, generation, control_fd)

            def check():
                lease.check()
                verify()

            lease = None
            try:
                peer.close()
                lease = Lease(control, verify)
                lease.start(timeout=timeout)
                check()
                yield child, token, check
                check()
            finally:
                try:
                    if lease is not None:
                        lease.close()
                finally:
                    control.close()
                    peer.close()
                    # A model may still be loading or draining GPU work. The
                    # startup deadline must never release an occupied gate.
                    status = child.wait()
            _require(status == 0, "worker exited unsuccessfully")
            _require(inspector.generation(listener) == generation, "reservation lost on exit")
