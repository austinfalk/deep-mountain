#!/usr/bin/env python3
"""Verify a signed local candidate or rehearse it on a private, disposable loopback listener."""
import argparse
from contextlib import closing, contextmanager
from functools import partial
import http.client
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile
import threading
import time

import app_build
import app_bundle
import app_lease
import app_plan
import app_worker
import asset_copy
import service


def require(value, message):
    if not value:
        raise app_worker.Refused(message)


def require_idle():
    """A lock alone does not establish that the previous service has exited."""
    status = subprocess.run(["/usr/bin/pgrep", "-x", app_bundle.ENGINE], capture_output=True, timeout=5)
    require(status.returncode == 1 and not status.stdout and not status.stderr, "stop other engines first")
    require(service.login_generation() == "legacy", "an independent controller owns the service")


@contextmanager
def window():
    """Take the same exclusive directory as benchmarks. Never stop a running server."""
    lock = service.paths(Path.home())["lock"]
    lock.mkdir(mode=0o700)
    original = lock.lstat()

    def owns():
        require(os.path.samestat(original, lock.lstat()), "trial lock changed")

    try:
        require_idle()
        yield owns
    finally:
        owns()
        lock.rmdir()


def initialize(app):
    """Only run after checking the bundle. macOS establishes its own per-user container."""
    app_worker.unprivileged()
    engine = app / "Contents/MacOS" / app_bundle.ENGINE
    out = subprocess.run([engine, "--version"], cwd=app, env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
                         stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=900)
    require(out.stdout.split()[:2] == [b"mlx-serve", app_build.VERSION.encode("ascii")],
            "unexpected signed engine version")
    container = Path.home() / "Library/Containers" / app_bundle.APP_ID
    data = container / "Data"
    require(data.resolve(strict=True) == data and data.is_dir() and data.stat().st_uid == os.getuid()
            and container.stat().st_uid == os.getuid(), "unexpected app container")
    metadata = container / ".com.apple.containermanagerd.metadata.plist"
    require(stat.S_ISREG(metadata.lstat().st_mode) and metadata.stat().st_uid == os.getuid()
            and plistlib.loads(metadata.read_bytes()).get("MCMMetadataIdentifier") == app_bundle.APP_ID,
            "unexpected container identity")
    return data


@contextmanager
def model_settings(home, expected):
    """Offer per-model settings only in the app container. Preserve unrelated state."""
    folder = home / ".mlx-serve"
    folder.mkdir(mode=0o700, exist_ok=True)
    require(folder.resolve(strict=True) == folder and folder.stat().st_uid == os.getuid()
            and not folder.stat().st_mode & 0o022, "unsafe app settings directory")
    path = folder / "model-settings.json"
    raw = json.dumps(expected, sort_keys=True).encode()
    # A power loss must not leave a partial file at the engine's settings path.
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".settings-", delete=False) as out:
        pending = Path(out.name)
        try:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            asset_copy._publish(pending, path)
        except BaseException:
            pending.unlink(missing_ok=True)
            raise
        original = os.fstat(out.fileno())

    def check():
        current = path.lstat()
        require(os.path.samestat(original, current) and current.st_mode == stat.S_IFREG | 0o600
                and current.st_nlink == 1 and current.st_size == len(raw)
                and original.st_ctime_ns == current.st_ctime_ns,
                "app settings changed")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as src:
            require(os.path.samestat(original, os.fstat(src.fileno())) and src.read(len(raw) + 1) == raw,
                    "app settings changed")

    try:
        check()
        yield check
    finally:
        check()
        path.unlink()


def request(port, check, path, status, token=None, body=None, *, api_key_header=False):
    """No redirects or reconnects. Check worker identity on this connection before authentication."""
    client = http.client.HTTPConnection(service.HOST, port, timeout=120)
    try:
        client.connect()
        client.auto_open = False
        check()
        headers = {"Content-Type": "application/json"}
        if api_key_header:
            headers["X-Api-Key"] = token
        elif token:
            headers["Authorization"] = "Bearer " + token
        client.request("POST" if body else "GET", path, json.dumps(body) if body else None, headers)
        response = client.getresponse()
        require(response.status == status, "unexpected HTTP status")
        raw = response.read(1048577)
        require(len(raw) <= 1048576, "oversized response")
        check()
        if status == 200:
            return json.loads(raw)
    finally:
        client.close()


def wait_for_startup(port, check):
    """Only the first smoke probe may wait for warm-up. Never retry an authenticated request."""
    deadline = time.monotonic() + 90
    while True:
        remaining = deadline - time.monotonic()
        require(remaining > 0, "worker readiness timed out")
        client = http.client.HTTPConnection(service.HOST, port, timeout=min(5, remaining))
        try:
            client.connect()
            client.auto_open = False
            check()
            require(time.monotonic() < deadline, "worker readiness timed out")
            client.request("GET", "/health")
            with closing(client.getresponse()) as reply:
                body = reply.read(513)
                length = reply.getheader("Content-Length")
                require(len(body) <= 512 and (length is None or length == str(len(body))), "invalid health response")
                check()
                result = reply.status, json.loads(body.decode("utf-8"), object_pairs_hook=list)
        finally:
            client.close()
        remaining = deadline - time.monotonic()
        require(remaining > 0, "worker readiness timed out")
        if result == (200, [("status", "ok")]):
            return
        require(result == (503, [("status", "warming")]), "worker unavailable")
        time.sleep(min(0.5, remaining))


def catalog(port, check, token, plan, catalog_only):
    rows = request(port, check, "/v1/models", 200, token)["data"]
    require(sorted(row["id"] for row in rows) == sorted(plan["models"]), "unexpected catalog")
    if catalog_only:
        require(all(row.get("loaded") is False for row in rows), "expected an explicitly unloaded catalog")
        return
    require(rows[0]["id"] == plan["default"] and rows[0].get("loaded") is True
            and all(row["context_length"] == plan["ctx"] for row in rows), "wrong active model or context")
    require(request(port, check, "/health", 200) == {"status": "ok"}, "worker unavailable")


def probe(port, check, token, plan, catalog_only, *, generate=True):
    for invalid in (None, "wrong"):
        request(port, check, "/v1/models", 401, invalid)
    catalog(port, check, token, plan, catalog_only)
    if catalog_only:
        return
    request(port, check, "/metrics", 401)
    for invalid in ("", "wrong"):
        request(port, check, "/v1/models", 401, invalid, api_key_header=True)
    rows = request(port, check, "/v1/models", 200, token, api_key_header=True)["data"]
    require(sorted(row["id"] for row in rows) == sorted(plan["models"]), "alternate header catalog differs")
    body = {"model": plan["default"], "messages": [{"role": "user", "content": "What is 3+3? Digits only."}],
            "temperature": 0, "max_tokens": 16, "reasoning_effort": "none"}
    for invalid in (None, "wrong"):
        request(port, check, "/v1/chat/completions", 401, invalid, body)
    if not generate:
        return
    response = request(port, check, "/v1/chat/completions", 200, token, body)
    answer, = response["choices"]
    require(response["model"] == plan["default"] and answer["finish_reason"] == "stop"
            and answer["message"]["content"].strip() == "6", "default-model smoke failed")


def catalog_recovery(listener, inspector, plan, start, authorize):
    """Withdraw at renewal and require a new credential on the same reserved socket."""
    port = listener.getsockname()[1]
    generation = inspector.generation(listener)
    withdraw = threading.Event()
    declined = threading.Event()

    def first():
        require(authorize() is None, "trial authorization lost")
        if withdraw.is_set():
            declined.set()
            raise app_worker.Refused("intentional end of catalog trial")

    retired = None
    try:
        with start(first) as (child, token, check):
            probe(port, check, token, plan, True)
            # Only the renewal thread calls first() after withdrawal. Wait
            # inside the context so cleanup cannot cause the observed exit.
            withdraw.set()
            require(declined.wait(app_lease.LIFETIME + 1), "no renewal after withdrawal")
            require(child.wait(timeout=60) == 0, "ungraceful catalog retirement")
            retired = token
    except app_lease.LeaseError:
        # The normal post-yield check now has an expired lease. An earlier
        # lease failure must never authorize a replacement.
        if retired is None:
            raise
    else:
        raise app_worker.Refused("retired lease still accepted")

    require(inspector.generation(listener) == generation, "reservation changed between workers")
    with start(authorize) as (_, token, check):
        require(token != retired, "repeated disposable credential")
        request(port, check, "/v1/models", 401, retired)
        opened = time.monotonic()
        probe(port, check, token, plan, True)
        time.sleep(max(0, opened + app_lease.LIFETIME + 1 - time.monotonic()))
        catalog(port, check, token, plan, True)


def run(app, plan, catalog_only, *, serve=None):
    with window() as owns, tempfile.TemporaryDirectory() as work:
        lib = Path(work) / "identity.dylib"
        subprocess.run(["/usr/bin/clang", "-Wall", "-Wextra", "-Werror", "-O2", "-dynamiclib",
                        Path(__file__).with_name("app_identity.c"), "-o", lib], check=True, timeout=60,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
        inspector = app_worker.Inspector(lib)
        home = initialize(app)
        with model_settings(home, app_plan.settings(app, plan)) as check_settings, app_worker.reservation() as listener:
            def authorize():
                owns()
                check_settings()

            render = partial(app_plan.render, app, plan, catalog_only=catalog_only)

            def start(permission):
                # Initialization can take minutes. Recheck before both the
                # initial and replacement workers, never during renewal.
                owns()
                require_idle()
                return app_worker.trial(listener, inspector, render, home, subprocess.DEVNULL, permission)

            if catalog_only:
                return catalog_recovery(listener, inspector, plan, start, authorize)
            with start(authorize) as session:
                _, token, check = session
                port = listener.getsockname()[1]
                wait_for_startup(port, check)
                if serve is not None:
                    probe(port, check, token, plan, False, generate=False)
                    return serve(port, token, check)
                opened = time.monotonic()
                probe(port, check, token, plan, False)
                # Verify a second authenticated response beyond the first grant.
                time.sleep(max(0, opened + app_lease.LIFETIME + 1 - time.monotonic()))
                catalog(port, check, token, plan, False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--assets", required=True, type=Path, help="reviewed layout inventory")
    parser.add_argument("--identity", required=True)
    parser.add_argument("--team", required=True)
    parser.add_argument("--model", action="append", help="repeat for the selected subset, including the default")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", action="store_true", help="print private receipt, no engine execution")
    mode.add_argument("--catalog", action="store_true", help="test the signed server without preloading weights")
    mode.add_argument("--smoke", action="store_true", help="load the default and test one chat")
    parser.add_argument("--receipt", type=Path, help="independently reviewed --inspect output")
    args = parser.parse_args()
    if sys.platform != "darwin" or os.geteuid() == 0:
        parser.error("run without sudo on macOS")
    if bool(args.receipt) == args.inspect:
        parser.error("supply --receipt only with --catalog or --smoke")
    os.umask(0o077)
    app = args.app.absolute()
    record = app_plan.receipt(app, args.identity, args.team, json.loads(args.assets.read_bytes()), args.model or ())
    if args.inspect:
        print(json.dumps(record, indent=2))
        return
    canonical = service.recipe_check().canonical
    require(canonical(record) == canonical(json.loads(args.receipt.read_bytes())), "app differs from reviewed receipt")
    run(app, record["plan"], args.catalog)
    print("Signed local trial passed. Worker stopped.")


if __name__ == "__main__":
    try:
        main()
    except (app_worker.Refused, app_lease.LeaseError, service.Problems) as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError,
            http.client.HTTPException) as exc:
        sys.exit(f"trial failed ({type(exc).__name__})")
