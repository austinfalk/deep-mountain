"""Isolated launchd entry. Install one pinned copy per role."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


ROLE = "@ROLE@"
ROOT = Path(__file__).parent


def require(ok):
    if not ok:
        raise RuntimeError("protected startup refused")


def read(path):
    st = path.lstat()
    require(path.parent == ROOT and stat.S_ISREG(st.st_mode) and st.st_uid == 0
            and not st.st_mode & 0o022 and st.st_nlink == 1 and 0 < st.st_size <= 2_000_000)
    return path.read_bytes()


def main():
    require(__debug__ and sys.platform == "darwin" and sys.flags.isolated and sys.flags.no_site
            and sys.dont_write_bytecode and os.getppid() == 1 and ROOT.is_absolute()
            and ROOT.resolve(strict=True) == ROOT == Path.cwd()
            and sys.argv == [str(ROOT / (ROLE + ".py")), "run"])
    os.umask(0o077)
    name = "deep-mountain" if ROLE == "holder" else "deep-mountain-control"
    require(ROOT.parent == Path("/private/var/db", name, "releases"))
    for path in (ROOT, *ROOT.parents):
        st = path.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022)
    raw = read(ROOT / "pinned.json")
    spec = json.loads(raw)
    require(spec["tag"] == ROOT.name and re.fullmatch("app-[a-f0-9]{16}", ROOT.name))
    user, group, service = spec["login_uid"], spec["login_gid"], spec["service_uid"]
    require(all(type(n) is int and 0 < n < 2**31 for n in (user, group, service))
            and service not in (user, group))
    uid, gid = {"supervisor": (0, 0), "issuer": (user, group), "holder": (service, service)}[ROLE]
    require((os.getuid(), os.geteuid(), os.getgid(), os.getegid()) == (uid, uid, gid, gid))
    allowed = set(spec["files"]) | {"pinned.json"}
    require({ROLE + ".py", "controller_site.py", "identity.dylib"} <= allowed)
    if ROLE == "holder":
        allowed.update(("private", "events", "DeepMountain.app"))
    require({p.name for p in ROOT.iterdir()} == allowed)
    paths = [ROOT, *ROOT.parents, ROOT / "pinned.json"]
    if ROLE == "supervisor":
        state = ROOT.parent.parent / "state"
        pin = state / "enabled"
        st = state.lstat()
        require((st.st_uid, st.st_gid, st.st_mode) == (0, 0, stat.S_IFDIR | 0o700))
        st = pin.lstat()
        require(st.st_mode == stat.S_IFREG | 0o600 and st.st_uid == 0 and st.st_nlink == 1
                and st.st_size == 65 and pin.read_bytes() == (hashlib.sha256(raw).hexdigest() + "\n").encode())
        paths.extend((state, pin))
    for name, digest in spec["files"].items():
        require(re.fullmatch("[a-zA-Z0-9_.-]+", name)
                and hashlib.sha256(read(ROOT / name)).hexdigest() == digest)
        paths.append(ROOT / name)
    check = subprocess.run(["/bin/ls", "-ldne", *paths], stdin=subprocess.DEVNULL,
                           capture_output=True, env={"LC_ALL": "C"}, timeout=3)
    require(check.returncode == 0 and not check.stderr and len(check.stdout.splitlines()) == len(paths))
    sys.path.insert(0, str(ROOT))
    import controller_site
    from controller_health import Warming
    from controller_worker import WorkerExited
    try:
        controller_site.run(ROLE, spec)
    except (WorkerExited, Warming):
        return 75


if __name__ == "__main__":
    try:
        status = main()
    except (TimeoutError, BlockingIOError, subprocess.TimeoutExpired):
        # Only a known transient result may invite a bounded setup retry.
        raise SystemExit(75) from None
    except BaseException:
        # Never expose credentials, frames, paths or response bodies through diagnostics.
        raise SystemExit(43) from None
    raise SystemExit(status)
