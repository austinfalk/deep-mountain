#!/usr/bin/env python3
"""On-host client checks for a reviewed file-launch spec. Never execute commands from the spec."""
import http.client, json, os, re, subprocess, sys
from pathlib import Path

from service import HOST, LABEL, PORT, Problems, check_trial_key, listed, private_key


def read(*cmd):
    result = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=10,
                            env={**os.environ, "LC_ALL": "C"})
    if cmd[0] == "/usr/sbin/netstat" and result.stderr:
        raise Problems("cannot verify the listener from an incomplete TCP report")
    return result.stdout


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
        if row[5] != "LISTEN":
            if row[4] == "*.*" or row[5].startswith("LISTEN"):
                return False
            continue
        # A process name can contain spaces. The eight columns after process:pid are fixed.
        owner = re.fullmatch(r".+:([1-9][0-9]*)", row[-9])
        local = re.fullmatch(r".+\.([1-9][0-9]{0,4})", row[3])
        if not owner or not local or int(local[1]) > 65535 or row[4] != "*.*":
            return False
        if owner[1] != pid and int(local[1]) != port:
            continue
        if found or owner[1] != pid or row[0] != "tcp4" or row[3] != f"{HOST}.{port}":
            return False
        found = True
    return found


def listener(spec):
    """Bind the expected command and its sole listener to the current system job."""
    label = LABEL if spec["port"] == PORT else LABEL + "-trial"
    try:
        job = read("/bin/launchctl", "print", "system/" + label)
        pids = re.findall(r"^\s*pid = ([1-9][0-9]*)$", job, re.MULTILINE)
        if len(pids) != 1:
            raise Problems("expected one running system job")
        pid = pids[0]
        owner = read("/bin/ps", "-o", "uid=", "-p", pid).strip()
        command = read("/bin/ps", "-ww", "-o", "command=", "-p", pid).strip()
        if owner != str(spec["uid"]) or command != " ".join(spec["argv"]):
            raise Problems("the running service differs from the reviewed launch")
        sockets = read("/usr/sbin/netstat", "-anv", "-p", "tcp")
    except (OSError, subprocess.SubprocessError):
        raise Problems("cannot verify the system job and listener from this login. Check them separately") from None
    if not sole_listener(sockets, pid, spec["port"]):
        raise Problems("cannot confirm the job owns exactly the expected loopback listener")
    return pid


def route(port):
    """Allow only the machine's dedicated tailnet-only root proxy. Never take a URL from the launch spec."""
    host = json.loads(read("tailscale", "status", "--json"))["Self"]["DNSName"].removesuffix(".")
    config = json.loads(read("tailscale", "serve", "status", "--json"))
    target = f"{host}:{port}"
    proxy = f"http://{HOST}:{PORT}"
    web = config["Web"]
    if (not re.fullmatch(r"[A-Za-z0-9.-]+", host) or not 1 <= port <= 65535
            or config["TCP"][str(port)] != {"HTTPS": True} or any(config.get("AllowFunnel", {}).values())
            or web[target]["Handlers"] != {"/": {"Proxy": proxy}}
            or any(h.get("Proxy") == proxy for name, w in web.items() if name != target for h in w["Handlers"].values())):
        raise Problems("expected a dedicated tailnet-only HTTPS route to the service")
    return host, port


def check(mode, spec, key_path, https_port):
    port = spec["port"]
    if type(port) is not int or not 1 <= port <= 65535 or type(spec["uid"]) is not int or spec["uid"] <= 0:
        raise Problems("invalid launch identity or port")
    if mode not in ("local", "https") or (port != PORT and mode != "local"):
        raise Problems("only local verification is available for a trial")
    check_trial_key(port, key_path)
    args = spec["argv"]
    if (not isinstance(args, list) or any(args.count(f) != 1 for f in
            ("--api-key-file", "--api-key-strict", "--host", "--port", "--no-plugins"))
            or "--api-key" in args or "--api-key-env" in args
            or args[args.index("--host") + 1] != HOST or args[args.index("--port") + 1] != str(port)
            or Path(args[args.index("--api-key-file") + 1]) == key_path.absolute()):
        raise Problems("expected a reviewed file launch and a separate client key file")
    pid = listener(spec)
    target = route(https_port) if mode == "https" else (HOST, port)
    connect = http.client.HTTPSConnection if mode == "https" else http.client.HTTPConnection

    def request(path, expected, *, authenticated=False, token=None):
        conn = connect(*target, timeout=20)
        try:
            if authenticated:
                # Establish the connection before rechecking the job. Never reconnect to send the key.
                conn.connect()
                conn.auto_open = False
                if listener(spec) != pid or (mode == "https" and route(https_port) != target):
                    raise Problems("job or route changed during verification")
                token = private_key(key_path)
            headers = {"Authorization": "Bearer " + token} if token else {}
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            if response.status != expected:
                raise Problems(f"{path} returned {response.status}, expected {expected}")
            if expected == 200:
                return json.loads(response.read(1024 * 1024))
        finally:
            conn.close()

    request("/v1/models", 401)
    request("/v1/models", 401, token="wrong-key")
    request("/metrics", 401)
    if request("/health", 200) != {"status": "ok"}:
        raise Problems("service is not ready")
    models = request("/v1/models", 200, authenticated=True)["data"]
    if listed(models) != spec["listed"]:
        raise Problems("model list or contexts differ from the reviewed launch")


def main(args):
    if os.geteuid() == 0 or len(args) != 4 or args[0] not in ("local", "https"):
        return 2
    mode, spec, key, port = args
    # The standard TLS context otherwise honors this environment variable.
    os.environ.pop("SSLKEYLOGFILE", None)
    try:
        check(mode, json.loads(Path(spec).read_bytes()), Path(key), int(port) if mode == "https" else None)
    except Problems as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, TypeError,
            KeyError, IndexError, AttributeError, RecursionError):
        # Never echo response contents, request headers or subprocess output.
        print("client check failed. Check the launch spec, route and endpoint", file=sys.stderr)
        return 1
    print(f"{mode} client checks passed. Host checks and inference skipped.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
