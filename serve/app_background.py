"""Render and compare a temporary App Sandbox holder job without accessing launchd.

The administrator supplies a verified non-login account, the interactive
operator's UID and the reviewed slot tag independently of the candidate.
The parent verifies the account's private group, protected path components,
ACLs, helper hashes and interpreter signature before relying on this check.
A matching plist grants no permission to start a worker. Socket demand can
launch the holder even when KeepAlive is false. Require a fresh decision
for each worker and verify the live holder, gate and listener separately.
"""
from ipaddress import IPv4Address
import os
import plistlib
import re
import stat

import app_reservation as reservation
import service

LABEL = service.LABEL + "-trial"
INTERPRETER = "/Library/Developer/CommandLineTools/usr/bin/python3"


def render(user, tag, *, login_uid):
    """Return the background user domain and exact XML bytes for one reviewed trial."""
    uid, gid, home = user.pw_uid, user.pw_gid, user.pw_dir
    if (any(type(n) is not int or not 0 < n < 2**31 for n in (uid, gid, login_uid))
            or uid != gid or uid in (login_uid, os.getuid(), os.geteuid())
            or user.pw_shell != "/usr/bin/false" or type(home) is not str
            or not re.fullmatch(r"/private/var/db/[A-Za-z0-9_-]+", home)
            or home.casefold() == str(reservation.GATE.parent).casefold()):
        raise ValueError("expected a separate service identity and independent home")
    if type(tag) is not str or not re.fullmatch(r"app-[0-9a-f]{16}", tag):
        raise ValueError("expected a reviewed trial tag")
    if (type(reservation.PORT) is not int or not 1024 < reservation.PORT <= 65535
            or reservation.PORT == service.PORT or reservation.HOST != service.HOST
            or type(reservation.HOST) is not str or not IPv4Address(reservation.HOST).is_loopback):
        raise ValueError("expected a separate trial listener")

    slot = reservation.GATE.parent / "trials" / tag
    job = {
        "Label": LABEL,
        "LimitLoadToSessionType": "Background",
        "ProgramArguments": [INTERPRETER, "-IBSu", str(slot / "holder.py"), "run"],
        "WorkingDirectory": str(slot),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": home,
                                 "TMPDIR": str(slot / "private"), "LC_ALL": "C"},
        "StandardErrorPath": "/dev/null",
        "StandardOutPath": str(slot / "events"),
        "Umask": 0o077,
        "ProcessType": "Interactive",
        "ThrottleInterval": 15,
        "RunAtLoad": True,
        "KeepAlive": False,
        "Sockets": {reservation.SOCKET_NAME.decode("ascii"): {
            "SockFamily": "IPv4", "SockNodeName": reservation.HOST,
            "SockServiceName": reservation.PORT, "SockType": "stream"}},
    }
    return f"user/{uid}", plistlib.dumps(job)


def verify(domain, raw, user, tag, *, login_uid, holder_stat):
    """Compare independent inputs. Supply fstat from the parent's pinned slot/holder.py descriptor."""
    target, expected = render(user, tag, login_uid=login_uid)
    # Parsing would collapse duplicate keys. Dict equality would accept integers for booleans.
    if type(domain) is not str or domain != target or type(raw) is not bytes or raw != expected:
        raise ValueError("unexpected background trial domain or job")
    facts = (holder_stat.st_uid, holder_stat.st_gid, holder_stat.st_mode, holder_stat.st_nlink)
    if any(type(n) is not int for n in facts) or facts != (0, user.pw_gid, stat.S_IFREG | 0o440, 1):
        raise ValueError("expected a protected holder with one link")
