"""Unprivileged checks for the two starts of an opt-in, isolated MLX trial."""
import hashlib
import json
import os
import plistlib
import re
import stat
import subprocess

import asset_copy
from cache_inventory import MARKERS, METAL, canonical, snapshot

SCHEMA = "deep-mountain/cache-trial/v1"
PHASES = ("warmup", "populated", "reuse", "complete")
LOGS = ("warmup.log", "reuse.log")


def jobs(root, directory, job, profile):
    """Only the warm-up job can create completion files. Each job has its own enable file."""
    if not isinstance(directory, str) or canonical(directory) != directory:
        raise ValueError("expected a canonical service cache directory")
    if "--warmup-full" not in job["ProgramArguments"][7:]:
        raise ValueError("cache trial requires full warm-up")
    metal = directory + "/" + METAL
    profile += (f'(allow file-write* (subpath "{metal}"))\n'
                f'(deny file-write-unlink (literal "{metal}"))\n')
    name = "[0-9a-f]" * 16 + "[.]full"
    create = ('(allow file-write-create (require-all (vnode-type REGULAR-FILE) '
              f'(regex #"^{directory}/{MARKERS}/{name}$")))\n')
    warm = job["ProgramArguments"].copy()
    warm[2] = str(root / "warmup-enabled")
    warm[6] = str(root / "warmup.sb")
    return {
        "warmup.plist": plistlib.dumps(dict(job, ProgramArguments=warm, StandardErrorPath=str(root / LOGS[0]))),
        "warmup.sb": (profile + create).encode(),
        "job.plist": plistlib.dumps(dict(job, StandardErrorPath=str(root / LOGS[1]))),
        "trial.sb": profile.encode(),
    }


def read_log(path, uid, gid):
    # Pre-created by the operator in the protected trial root. Never emit the log.
    before = path.lstat()
    if (before.st_uid != uid or before.st_gid != gid or before.st_nlink != 1
            or before.st_mode != stat.S_IFREG | 0o600 or before.st_size > 16_000_000):
        raise ValueError("unexpected engine log")
    asset_copy._no_acl([path])
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        data = stream.read(16_000_001)
        after = os.fstat(fd)
    if (not os.path.samestat(before, after) or after.st_ctime_ns != before.st_ctime_ns
            or len(data) != before.st_size):
        raise ValueError("engine log changed during verification")
    return [before.st_dev, before.st_ino], data


def batches(data, models, expected):
    # The pinned engine may call remember() even after a warm request fails.
    # A time budget can legitimately end a batch before its last planned rung.
    starts = data.count(b"First load of this build with this model")
    results = re.findall(rb"Warm requests complete \((\d+) of (\d+), (\d+) ms\)", data)
    errors = (b"warm request ", b"warmup failed", b"[spec-warmup] failed", b"timing the drafter's rounds failed")
    lower = data.lower()
    warmups = re.findall(rb"Warmup complete \(\d+ ms\)", data)
    if (starts != expected or len(results) != expected or data.count(b"Warm requests complete") != expected
            or any(error in lower for error in errors)
            or len(warmups) < models or data.count(b"Warmup complete") != len(warmups)
            or any(not 0 < int(done) <= int(total) for done, total, _ in results)):
        raise ValueError("missing, failed or unexpected engine warm-up")


def os_build():
    return subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.osversion"]).decode().strip()


def check(record, root, phase, previous, passed):
    """Bind each transition to the reviewed release and the same disposable directories."""
    models = record["plan"]["models"]
    after = phase in ("populated", "complete")
    if sorted(passed) != (sorted(models) if after else []):
        raise ValueError("attest each successful model probe after each start")
    uid, gid = record["spec"]["uid"], record["gid"]
    inventory = snapshot(record["cache_dir"], uid, gid, phase, len(models))
    (first_id, first), (second_id, second) = [read_log(root / name, uid, gid) for name in LOGS]
    if phase == "warmup":
        if previous is not None or first:
            raise ValueError("expected a fresh warm-up")
    else:
        batches(first, len(models), len(models))
    if phase == "complete":
        batches(second, len(models), 0)
    elif second:
        raise ValueError("expected an empty restart log")

    build = os_build()
    if not build:
        raise ValueError("unknown OS build")

    def checkpoint(next_phase):
        # Metal changes during use. Check its contents only across the stopped handoff.
        fields = [next_phase, record, build, inventory["roots"], first_id, second_id]
        if next_phase in ("reuse", "complete"):
            fields.extend([hashlib.sha256(first).hexdigest(), inventory["markers"]])
        if next_phase == "reuse":
            fields.append(inventory["metal"])
        return hashlib.sha256(json.dumps(fields, sort_keys=True, allow_nan=False).encode()).hexdigest()

    if phase != "warmup" and previous != checkpoint(phase):
        raise ValueError("cache handoff differs from preceding verification")
    if phase != "complete":
        return checkpoint(PHASES[PHASES.index(phase) + 1])
