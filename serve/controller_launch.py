"""Render two separate launchd layouts with exactly one loopback listener each.

The operator checks live accounts, group membership, protected files, ACLs,
enrollment and the GUI login independently. A plist comparison authorizes
nothing. Socket demand can activate the socket owner with KeepAlive off.
In the supervised layout only the system job has a Sockets entry.

The older two-job trial ran an interactive issuer. The supervised
layout requires all three jobs, including the protected Aqua issuer.
"""
from contextlib import ExitStack, contextmanager
import ctypes
from ipaddress import IPv4Address
import os
from pathlib import Path
import plistlib
import socket
import sys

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
    _match(actual, expected)


def _match(actual, expected):
    if (type(actual) is not tuple or len(actual) != len(expected)
            or any(type(a) is not type(b) or a != b for a, b in zip(actual, expected))):
        raise ValueError("controller jobs differ from the approved layout")


def supervised(user, login_uid, tag, *, rehearsal):
    """Move the only Sockets entry to a system job, outside both user domains.

    The protected supervisor waits for the specific login. It may never
    authorize on demand. Only the holder starts the signed app. Never load
    the older two-job layout alongside these definitions.
    """
    domain, holder_xml, gui, issuer_xml = render(user, login_uid, tag, rehearsal=rehearsal)
    issuer = plistlib.loads(issuer_xml)
    holder = plistlib.loads(holder_xml)
    owner = {key: value for key, value in issuer.items() if key != "LimitLoadToSessionType"}
    owner["Label"] = holder["Label"]
    owner["Sockets"] = holder.pop("Sockets")
    owner["ProgramArguments"] = [*issuer["ProgramArguments"][:2],
                                 str(Path(owner["WorkingDirectory"]) / "supervisor.py"), "run"]
    owner["ThrottleInterval"] = holder["ThrottleInterval"]
    holder["Label"] = service.LABEL + "-holder" + ("-rehearsal" if rehearsal else "")
    return "system", plistlib.dumps(owner), domain, plistlib.dumps(holder), gui, issuer_xml


def verify_supervised(actual, user, login_uid, tag, *, rehearsal):
    _match(actual, supervised(user, login_uid, tag, rehearsal=rehearsal))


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
    with _listener(reservation._system(), inspector, port) as listener:
        yield listener


@contextmanager
def activate_system(inspector, *, rehearsal):
    """Only the independently installed system supervisor may call this.

    The site checks its registered job and native listener inspector
    separately. Never run the unprivileged holder or its app as root.
    """
    port = _port(rehearsal)
    if (sys.platform != "darwin" or os.getppid() != 1 or os.getpid() <= 1
            or any((os.getuid(), os.geteuid(), os.getgid(), os.getegid()))):
        raise reservation.Refused("expected the system supervisor")
    with _listener(ctypes.CDLL(None, use_errno=True), inspector, port) as listener:
        yield listener


@contextmanager
def _listener(lib, inspector, port):
    rc, fds = reservation._descriptors(lib)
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
        generation = inspector.generation(listener)
        if type(generation) is not int or not 0 < generation < 2**64:
            raise reservation.Refused("unconfirmed service listener")
        yield listener
