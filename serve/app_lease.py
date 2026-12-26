"""Controller end of the engine's private --reserved-fds control stream."""

import select
import socket
import threading
import time
from contextlib import suppress

# The engine issues a fresh challenge after ten seconds and expires the
# previous grant at fifteen. Only the engine knows the actual issue time.
LIFETIME = 15
REPLY_WINDOW = 5


class LeaseError(RuntimeError):
    """The engine has no confirmed permission to serve."""


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


class Lease:
    """Own one control socket for one engine generation.

    The worker calls verify() before granting each permission. It must finish
    within the reply window and return None on success or raise on refusal.
    Always close in a finally block, including on interrupted startup.
    """

    def __init__(self, control, verify):
        self._control = control
        self._verify = verify
        self._startup = threading.Event()
        self._closed = threading.Event()
        self._expires = 0
        self._worker = threading.Thread(target=self._run, name="engine-lease", daemon=True)

    def start(self, timeout=240):
        """Wait for the engine's open confirmation, including cold model load."""
        if self._closed.is_set() or self._worker.ident is not None:
            raise LeaseError("engine lease cannot be reused")
        try:
            if not 0 < timeout <= threading.TIMEOUT_MAX:
                raise LeaseError("invalid engine startup timeout")
            self._deadline = time.monotonic() + timeout
            self._worker.start()
            if not self._startup.wait(timeout):
                raise LeaseError("engine startup timed out")
            self.check()
        except BaseException:
            self.close()
            raise

    def check(self):
        """Check the last confirmed grant. Only the engine can admit a request."""
        if not self._startup.is_set() or self._closed.is_set() or time.monotonic() >= self._expires:
            raise LeaseError("engine lease unavailable")

    def wait(self, timeout=None):
        """Return True on loss or shutdown, False on timeout."""
        return self._closed.wait(timeout)

    def close(self):
        """Revoke immediately, even if the verifier has stalled."""
        self._closed.set()
        self._startup.set()
        with suppress(OSError):
            self._control.shutdown(socket.SHUT_RDWR)
        if self._worker.ident is not None:
            self._worker.join(timeout=0.5)
        self._control.close()

    def _receive(self, code, deadline):
        self._control.settimeout(_remaining(deadline))
        # Reject pipelined commands. A peer must wait for each response.
        size = 17 if code == b"N" else 1
        data = self._control.recv(size + 1)
        if data[:1] != code:
            raise LeaseError
        issued = time.monotonic()
        deadline = min(deadline, issued + REPLY_WINDOW)
        while len(data) < size:
            self._control.settimeout(_remaining(deadline))
            fragment = self._control.recv(size + 1 - len(data))
            if not fragment:
                raise LeaseError
            data += fragment
        if len(data) != size:
            raise LeaseError
        _remaining(deadline)
        return issued, deadline, data

    def _grant(self, response, deadline):
        if self._verify() is not None or self._closed.is_set():
            raise LeaseError
        # Refuse unexpected data or EOF that arrived during verification.
        if select.select([self._control], [], [], 0)[0]:
            raise LeaseError
        self._control.settimeout(_remaining(deadline))
        self._control.sendall(response)

    def _run(self):
        try:
            _, deadline, _ = self._receive(b"?", self._deadline)
            self._grant(b"S", deadline)
            # The engine may spend minutes loading before it asks to arm.
            issued, deadline, _ = self._receive(b"R", self._deadline)
            self._grant(b"A", deadline)
            self._receive(b"O", deadline)
            self._expires = issued + LIFETIME
            self._startup.set()
            while not self._closed.is_set():
                issued, deadline, challenge = self._receive(b"N", self._expires)
                # A successful send only queues an echo. Require the engine's
                # receipt within both the old grant and the reply window.
                self._expires = deadline
                self._grant(challenge, deadline)
                self._receive(b"K", deadline)
                self._expires = issued + LIFETIME
        except Exception:
            # Verification errors can contain private process arguments.
            # Surface only loss of permission to the owner.
            pass
        finally:
            self._closed.set()
            self._control.close()
            self._startup.set()
