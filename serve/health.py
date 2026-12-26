"""One poll of the login service. Installed as a standalone script with no checkout or key dependency."""
import http.client, json, os, re, stat, subprocess, sys, tempfile, time
from pathlib import Path

HOST = "127.0.0.1"


def sole_listener(table, pid, port):
    """Darwin netstat exposes the owning PID across accounts. Require one unambiguous row."""
    lines = table.splitlines()
    header = ("Proto Recv-Q Send-Q Local Address Foreign Address (state) rxbytes txbytes rhiwat shiwat "
              "process:pid state options gencnt flags flags1 usecnt rtncnt fltrs")
    if len(lines) < 3 or lines[1].split() != header.split():
        return False
    found = False
    for line in lines[2:]:
        row = line.split()
        if len(row) < 19 or row[0] not in ("tcp4", "tcp6", "tcp46"):
            return False
        # Darwin lists unbound TCP sockets with two wildcards. Exclude only
        # a complete, idle CLOSED row from a different named process. A
        # wildcard address with a port is still a possible competing bind.
        if row[3:6] == ["*.*", "*.*", "CLOSED"]:
            owner = re.fullmatch(r"[^:]+:([1-9][0-9]*)", row[10])
            if (len(row) != 19 or not owner or owner[1] == pid
                    or row[1:3] != ["0", "0"] or row[6:8] != ["0", "0"]
                    or not all(re.fullmatch("[0-9]+", v) for v in row[8:10])
                    or not all(re.fullmatch("[0-9a-fA-F]+", v) for v in row[11:])):
                return False
            continue
        if row[5] != "LISTEN":
            if row[4] == "*.*" or row[5].startswith("LISTEN"):
                return False
            continue
        # A process name can contain spaces. The eight columns after process:pid are fixed.
        owner = re.fullmatch(r"(.*):([1-9][0-9]*)", row[-9])
        local = re.fullmatch(r".+\.([1-9][0-9]{0,4})", row[3])
        if not owner or not local or int(local[1]) > 65535 or row[4] != "*.*":
            return False
        # Darwin can show just :pid after a worker exits on a shared listener.
        # This row can exclude an unrelated socket, never prove ownership.
        name, listener_pid = owner.groups()
        if not name and len(row) != 19:
            return False
        if listener_pid != pid and int(local[1]) != port:
            continue
        if not name or found or listener_pid != pid or row[0] != "tcp4" or row[3] != f"{HOST}.{port}":
            return False
        found = True
    return found


def read(*cmd):
    result = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=3,
                            env={**os.environ, "LC_ALL": "C"})
    if result.stderr:
        raise ValueError("incomplete process or socket information")
    return result.stdout


def running(job, command, port):
    """Bind a running GUI job to this login, the rendered command and its only listener."""
    try:
        job_info = read("/bin/launchctl", "print", job)
    except subprocess.CalledProcessError:
        return None  # An intentionally unloaded job is normal.
    pids = re.findall(r"^\s*pid = ([1-9][0-9]*)$", job_info, re.MULTILINE)
    if len(pids) != 1 or not re.search(r"^\s*state = running$", job_info, re.MULTILINE):
        return None
    pid = pids[0]
    # In the C locale lstart is five fields. Include it in the identity in case launchd replaces the job.
    process = read("/bin/ps", "-ww", "-o", "uid=", "-o", "lstart=", "-o", "command=", "-p", pid)
    fields = process.strip().split(None, 6)
    if len(fields) != 7 or fields[0] != str(os.getuid()) or (command is not None and fields[-1] != command):
        return None
    if sole_listener(read("/usr/sbin/netstat", "-anv", "-p", "tcp"), pid, port):
        return " ".join([pid, *fields[1:6]]), fields[-1]
    return None


def poll(port):
    conn = http.client.HTTPConnection(HOST, port, timeout=10)
    try:
        conn.request("GET", "/health")
        reply = conn.getresponse()
        body = reply.read(513)
        length = reply.getheader("Content-Length")
        if len(body) > 512 or (length is not None and length != str(len(body))):
            return None
        # Retain duplicate keys so ambiguous objects cannot match.
        pairs = json.loads(body.decode("utf-8"), object_pairs_hook=list)
        if (reply.status, pairs) == (503, [("status", "gpu context lost")]):
            return "lost"
        if (reply.status, pairs) == (200, [("status", "ok")]):
            return "ok"
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        conn.close()


def decide(marker, job, identity, status, interval):
    """One restart request per incident, including across invocations and failed kickstarts."""
    try:
        info = marker.lstat()
    except FileNotFoundError:
        if status == "lost":
            # Commit the hold before asking launchd to restart. Never retry a failed request in a loop.
            marker.touch(mode=0o600, exist_ok=False)
            print(f"{job} reports a lost GPU context: requesting one restart", flush=True)
            read("/bin/launchctl", "kickstart", "-k", job)
        return

    if not stat.S_ISREG(info.st_mode) or info.st_size > 128 or info.st_uid != os.getuid():
        raise ValueError("invalid recovery marker")
    previous = marker.read_text()
    sample = ""
    if status == "ok":
        now = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        since, _, owner = previous.partition(" ")
        if owner == identity and since.isdecimal() and int(since) <= now:
            if now - int(since) >= interval * 1_000_000_000:
                marker.unlink()
            return
        sample = f"{now} {identity}"
    if previous != sample:
        with tempfile.NamedTemporaryFile(mode="w", dir=marker.parent, delete=False) as tmp:
            tmp.write(sample)
        os.replace(tmp.name, marker)


def require_login(marker, generation):
    guard = marker.with_name("ownership.py")
    result = subprocess.run(["/usr/bin/python3", "-I", str(guard), generation], check=True,
                            capture_output=True, timeout=12)
    if result.stdout != (generation + "\n").encode() or result.stderr:
        raise ValueError("cannot confirm login ownership")


def check(job, port, command, lock, marker, interval, generation):
    if os.path.lexists(lock):
        return
    identity = running(job, command, port)
    if not identity:
        return
    status = poll(port)
    if status != "lost" and not os.path.lexists(marker):
        return
    # The HTTP wait must not block a window. Reserve the same directory as install.sh and window.sh
    # for the final decision, then discard the observation if launchd changed the job during the poll.
    require_login(marker, generation)
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        return
    try:
        if running(job, command, port) == identity:
            require_login(marker, generation)
            decide(marker, job, identity[0], status, interval)
    finally:
        lock.rmdir()


def main(args):
    domain = f"gui/{os.getuid()}/"
    if args == ["--ready"]:
        # window.sh already holds the lock. It only asks about the current GUI job, never requests a restart.
        job, port = domain + "com.llmserver.mlx-serve", 8000
        identity = running(job, None, port)
        return 0 if identity and poll(port) == "ok" and running(job, None, port) == identity else 1
    script, label, port, lock, interval, generation, command = args
    check(domain + label, int(port), command, Path(lock), Path(script).with_name("health-recovery"), int(interval), generation)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Health check skipped or restart unconfirmed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)
