"""Render the two reviewed jobs and borrow the holder's sole launchd listener.

The operator checks live accounts, group membership, protected files, ACLs,
enrollment and the GUI login independently. A plist comparison authorizes
nothing. Socket demand alone can start the holder even with KeepAlive off.

During rehearsal, run the issuer interactively at login from the separate
deep-mountain-rehearsal/trials tree. Its plist is for comparison only.
"""
from contextlib import ExitStack, contextmanager
from ipaddress import IPv4Address
import os
from pathlib import Path
import plistlib
import socket

import app_reservation as reservation
import service


def _port(rehearsal):
    if (type(rehearsal) is not bool or service.HOST != reservation.HOST
            or type(service.HOST) is not str or not IPv4Address(service.HOST).is_loopback
            or any(type(n) is not int or not 1024 < n <= 65535 for n in (service.PORT, reservation.PORT))
            or service.PORT == reservation.PORT):
        raise ValueError("expected distinct loopback targets and an explicit launch mode")
    return reservation.PORT if rehearsal else service.PORT


def render(user, login_uid, tag, *, rehearsal):
    """Called by the operator, with an independently verified non-login account."""
    import app_background
    import ownership

    port = _port(rehearsal)
    # Keep the reviewed account, slot, interpreter and socket schema from the signed trial.
    domain, original = app_background.render(user, tag, login_uid=login_uid)
    holder = plistlib.loads(original)
    control = Path("/", *ownership.CONTROL, ownership.DIRECTORY)
    # Creating the control directory alone would enroll the legacy login service.
    separate = control.with_name("deep-mountain-rehearsal")
    if user.pw_dir.casefold() in (str(control).casefold(), str(separate).casefold()):
        raise ValueError("expected a home separate from both control roots")
    suffix = "-rehearsal" if rehearsal else ""
    relative = Path("trials" if rehearsal else "releases") / tag
    slot = reservation.GATE.parent / relative
    issuer_slot = (separate if rehearsal else control) / relative

    def args(path):
        return [app_background.INTERPRETER, "-IBSu", str(path), "run"]

    holder.update(Label=service.LABEL + "-controller" + suffix, WorkingDirectory=str(slot),
                  ProgramArguments=args(slot / "holder.py"), StandardOutPath=str(slot / "events"),
                  # The child must drain on control EOF and keep its gate until actual exit.
                  AbandonProcessGroup=True)
    holder["EnvironmentVariables"]["TMPDIR"] = str(slot / "private")
    holder["Sockets"][reservation.SOCKET_NAME.decode("ascii")]["SockServiceName"] = port
    issuer = {
        "Label": service.LABEL + "-issuer" + suffix,
        "LimitLoadToSessionType": "Aqua",
        "ProgramArguments": args(issuer_slot / "issuer.py"),
        "WorkingDirectory": str(issuer_slot),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
        "StandardErrorPath": "/dev/null",
        "StandardOutPath": "/dev/null",
        "Umask": 0o077,
        "RunAtLoad": True,
        "KeepAlive": False,
    }
    return domain, plistlib.dumps(holder), f"gui/{login_uid}", plistlib.dumps(issuer)


def verify(actual, user, login_uid, tag, *, rehearsal):
    """Require exact domains and XML bytes. Never normalize untrusted plist input."""
    expected = render(user, login_uid, tag, rehearsal=rehearsal)
    if (type(actual) is not tuple or len(actual) != len(expected)
            or any(type(a) is not type(b) or a != b for a, b in zip(actual, expected))):
        raise ValueError("controller jobs differ from the approved pair")


@contextmanager
def activate(inspector, *, rehearsal):
    """Only a launchd child may activate. Keep the same listener through worker exit."""
    port = _port(rehearsal)
    if rehearsal:
        with reservation.activate(inspector) as listener:
            yield listener
        return

    # The original activator deliberately refuses the service port. Use
    # its descriptor acquisition and inspector without changing trial policy.
    rc, fds = reservation._descriptors(reservation._system())
    with ExitStack() as pending:
        for fd in set(fds):
            if fd >= 0:
                pending.callback(os.close, fd)
        if rc:
            raise OSError(rc, "controller socket activation failed")
        if len(fds) != 1 or fds[0] < 3:
            raise reservation.Refused("expected one service socket")
        listener = socket.socket(fileno=fds[0])
        pending.pop_all()
    with listener:
        listener.set_inheritable(False)
        if (listener.family != socket.AF_INET or listener.type != socket.SOCK_STREAM
                or listener.getsockname() != (service.HOST, port)
                or listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT)):
            raise reservation.Refused("unexpected service listener")
        listener.setblocking(False)
        if not inspector.generation(listener):
            raise reservation.Refused("unconfirmed service listener")
        yield listener
