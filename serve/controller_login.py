"""Start the two user jobs from the protected system socket owner after login.

The administrator installs only the supervisor in LaunchDaemons. Neither
user definition is a login item. Never create the service account's domain
or infer that the desktop login exists because a port is in demand.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import time

import app_background
import asset_copy
import controller_launch
from controller_protocol import require
from controller_startup import Installation


def _call(*args, missing=None):
    result = subprocess.run(args, cwd="/", env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
    if missing is not None and not result.stdout and args[:2] == ("/bin/launchctl", "print"):
        # A missing domain, a domain without an Aqua session and a
        # missing service are distinct. Permission errors never count.
        parts = args[2].split("/")
        if missing == 125 and len(parts) == 2 and parts[0] in ("user", "gui"):
            kind = "user gui" if parts[0] == "gui" else "user"
            absent = f"Bad request.\nCould not find domain for {kind}: {parts[1]}\n".encode()
            unsupported = b"Could not print domain: 125: Domain does not support specified action\n"
            if (result.returncode, result.stderr) in ((112, absent), (125, unsupported)):
                return None
        if missing == result.returncode == 113:
            prefix = f'Bad request.\nCould not find service "{parts[-1]}" in domain for '.encode()
            if result.stderr.startswith(prefix):
                return None
    require(result.returncode == 0 and not result.stderr)
    return result.stdout


def _print(name, missing=None):
    data = _call("/bin/launchctl", "print", name, missing=missing)
    return data.decode() if data is not None else None


def _field(data, name):
    fields = re.findall(r"^\s*" + name + r" = (.+)$", data, re.M)
    require(len(fields) == 1)
    return fields[0]


def _asid(data):
    value = int(_field(data, "asid"))
    require(0 < value < 2**32 - 1)
    return value


def session(plan):
    """None only while waiting for a completed desktop login or Background domain.

    Check the actual login session, even under the lock screen. Never use
    the console UID as a substitute for the session's audit identifier.
    """
    user = plan.account.pw_uid
    gui = _print(f"gui/{plan.login_uid}", 125)
    if gui is None:
        return None
    require(_field(gui, "uid") == str(plan.login_uid) and _field(gui, "session") == "Aqua")
    rows = plistlib.loads(_call("/usr/sbin/ioreg", "-n", "Root", "-d", "1", "-a"))["IOConsoleUsers"]
    signed_in = [row for row in rows if row.get("kCGSSessionUserIDKey") == plan.login_uid
                 and row.get("kCGSessionLoginDoneKey") is True]
    if not signed_in:
        return None
    audit = _asid(gui)
    require(len(signed_in) == 1 and signed_in[0]["kCGSSessionAuditIDKey"] == audit
            and _print(f"gui/{user}", 125) is None)
    domain = f"user/{user}"
    background = _print(domain, 125)
    if background is None:
        return None
    require(background.startswith(domain + " = {"))
    return audit


@dataclass(frozen=True)
class _Job:
    name: str
    path: Path
    data: bytes

    def verify(self):
        for parent in self.path.parents:
            st = parent.lstat()
            require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022)
        st = self.path.lstat()
        require(st.st_uid == 0 and st.st_nlink == 1 and stat.S_ISREG(st.st_mode)
                and not st.st_mode & 0o022 and st.st_size == len(self.data)
                and self.path.read_bytes() == self.data)
        asset_copy._no_acl([self.path, *self.path.parents])

    def pid(self, *, starting=False, audit_session=None):
        data = _print(self.name)
        require(_field(data, "path") == str(self.path))
        if audit_session is not None:
            require(_asid(data) == audit_session)
        if starting and not re.search(r"^\s*pid = ", data, re.M):
            return None
        value = int(_field(data, "pid"))
        require(1 < value < 2**31)
        return value


def definitions(plan):
    """Derive every command target from the exact verified launchd layout."""
    require(type(plan) is Installation)
    controller_launch.verify_supervised(plan.definitions, plan.account, plan.login_uid, plan.tag,
                                        rehearsal=plan.rehearsal)
    jobs = {}
    for role, domain, raw in zip(("supervisor", "holder", "issuer"), plan.definitions[::2], plan.definitions[1::2]):
        spec = plistlib.loads(raw)
        label = spec["Label"]
        if role == "supervisor":
            path = Path("/Library/LaunchDaemons", label + ".plist")
        else:
            path = Path(spec["WorkingDirectory"], role + ".plist")
        jobs[role] = _Job(domain + "/" + label, path, raw)
    return jobs


class Jobs:
    """One login decision and two fresh, independently verified companion jobs."""

    def __init__(self, plan, inspector, image):
        self.plan = plan
        self.jobs = definitions(plan)
        self.inspector = inspector
        self.image = image
        self.pids = {"supervisor": os.getpid()}
        self.starts = {}
        self.asid = None

    def _same(self):
        require(self.asid is not None and session(self.plan) == self.asid)
        require(self.jobs["supervisor"].pid() == os.getpid())

    def _observe(self, role, pid, *, initial=False):
        if role == "holder":
            uid, gid = self.plan.account.pw_uid, self.plan.account.pw_gid
        else:
            uid, gid = self.plan.login_uid, self.plan.login_gid
        launcher = Path(app_background.INTERPRETER).resolve(strict=True) if initial else None
        stamp = self.inspector.job_start(pid, uid, gid, self.image, launcher=launcher,
                                         registered=self.jobs[role].pid if initial else None)
        if initial:
            args = _call("/bin/ps", "-ww", "-p", str(pid), "-o", "command=").decode().strip()
            require(args.endswith(" -IBSu " + str(self.jobs[role].path.with_suffix(".py")) + " run"))
        if initial or role == "issuer":
            # A pid/ target describes an XPC domain. Check the registered
            # Aqua job here and its kernel audit token on the direct link.
            audit = self.asid if role == "issuer" else None
            require(self.jobs[role].pid(audit_session=audit) == pid)
        return stamp

    def start(self, reserve, check):
        require(sys.platform == "darwin" and os.getpid() > 1 and os.getppid() == 1 and self.asid is None
                and not any((os.getuid(), os.geteuid(), os.getgid(), os.getegid())))
        for job in self.jobs.values():
            job.verify()
        require(self.jobs["supervisor"].pid() == os.getpid())
        require(reserve() is None)
        timeouts = 0
        while self.asid is None:
            try:
                self.asid = session(self.plan)
                timeouts = 0
            except (TimeoutError, subprocess.TimeoutExpired):
                if timeouts >= 3:
                    raise
                timeouts += 1
            if self.asid is None:
                time.sleep(5)
        self._same()
        for role in ("issuer", "holder"):
            require(_print(self.jobs[role].name, 113) is None)
        for role in ("issuer", "holder"):
            job = self.jobs[role]
            job.verify()
            require(check() is None)
            self._same()
            require(_print(job.name, 113) is None)
            _call("/bin/launchctl", "bootstrap", job.name.rsplit("/", 1)[0], str(job.path))
            end = time.monotonic() + 10
            while (pid := job.pid(starting=True)) is None:
                if time.monotonic() >= end:
                    raise TimeoutError("companion did not start")
                time.sleep(.1)
            self.starts[role] = self._observe(role, pid, initial=True)
            self.pids[role] = pid
        self.verify()
        return self.asid, self.pids.copy()

    def verify(self):
        self._same()
        for role in ("issuer", "holder"):
            pid = self.jobs[role].pid()
            require(pid == self.pids[role] and self._observe(role, pid) == self.starts[role])


def release_companions(jobs, *, wait=0):
    """Remove only our exited, one-shot jobs. Never unload the socket owner."""
    end = time.monotonic() + wait

    def exited(role):
        job = jobs[role]
        job.verify()
        data = _print(job.name, 113)
        if data is None:
            return None
        require(_field(data, "path") == str(job.path) and _field(data, "runs") == "1")
        if re.search(r"^\s*pid = ", data, re.M):
            return "running"
        code = _field(data, "last exit code")
        require(code in ("0", "43", "75"))
        return code

    while True:
        status = {role: exited(role) for role in ("issuer", "holder")}
        if "running" not in status.values():
            break
        require(time.monotonic() < end)
        time.sleep(.25)
    for role, code in status.items():
        if code is not None:
            require(exited(role) == code)
            _call("/bin/launchctl", "bootout", jobs[role].name)
            until = time.monotonic() + 5
            while _print(jobs[role].name, 113) is not None:
                require(time.monotonic() < until)
                time.sleep(.1)
    return status
