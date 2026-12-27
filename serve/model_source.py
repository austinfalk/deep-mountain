"""Anonymous HTTPS reads of pinned Hugging Face files into private model staging."""
from contextlib import closing
import fcntl
import http.client
import os
import re
import stat
import time
from urllib.parse import urljoin, urlsplit

import asset_copy

NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"


class _NoRange(ValueError):
    """A full response cannot satisfy a byte-range request."""


def _pin(repo, revision):
    if not re.fullmatch(f"{NAME}/{NAME}", repo) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("expected a pinned Hugging Face repository")


def _body(response, path, start, length):
    if start is not None and response.status == 200:
        raise _NoRange(f"server ignored the byte range for {path}")
    if response.status in (408, 429, 500, 502, 503, 504):
        raise OSError("transient model source error")
    if response.status != (200 if start is None else 206):
        raise ValueError(f"unexpected HTTP {response.status} for {path}")
    if start is not None:
        end = start + length - 1
        match = re.fullmatch(f"bytes {start}-{end}/([0-9]+)", response.getheader("Content-Range", ""))
        if not match or int(match[1]) <= end:
            raise ValueError(f"wrong byte range for {path}")
    declared = response.getheader("Content-Length")
    if declared is not None and (not re.fullmatch("[0-9]+", declared) or int(declared) > length):
        raise ValueError(f"invalid content length for {path}")
    remaining = length
    while chunk := response.read(min(1024 * 1024, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise ValueError(f"oversized model file or range: {path}")
        yield chunk
    if (start is not None and remaining) or (declared is not None and int(declared) != length - remaining):
        raise ValueError(f"short response for {path}")


def _chunks(repo, revision, path, start, length):
    _pin(repo, revision)
    if (not all(re.fullmatch(NAME, part) for part in path.split("/")) or length < 0 or
            start is not None and (start < 0 or length == 0)):
        raise ValueError("invalid model path or byte range")
    url = f"https://huggingface.co/{repo}/resolve/{revision}/{path}"
    headers = {}
    if start is not None:
        headers["Range"] = f"bytes={start}-{start + length - 1}"
    try:
        for _ in range(6):
            target = urlsplit(url)
            if target.scheme != "https" or not re.fullmatch(r"(?:[a-z0-9-]+\.)*(?:huggingface|hf)\.co", target.netloc):
                raise ValueError("unexpected Hugging Face redirect")
            with closing(http.client.HTTPSConnection(target.netloc, timeout=120)) as connection:
                connection.request("GET", target.path + ("?" + target.query if target.query else ""), headers=headers)
                with connection.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308):
                        url = urljoin(url, response.getheader("Location"))
                        continue
                    yield from _body(response, path, start, length)
                    return
    except (OSError, http.client.HTTPException) as exc:
        # Redirects can contain signed URLs. Never include those in diagnostics.
        raise OSError(f"download failed for {path} ({type(exc).__name__})") from None
    raise ValueError("too many Hugging Face redirects")


def _retry(operation):
    for attempt in range(3):
        try:
            return operation()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def fetch(repo, revision, path, start, length):
    """Read a bounded small file (start=None) or exactly length bytes from start."""
    return _retry(lambda: b"".join(_chunks(repo, revision, path, start, length)))


def _files(manifest):
    files = {}
    for line in manifest.decode().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        row = re.fullmatch(r"([0-9a-f]{64})\s+([0-9]+)\s+(" + NAME + ")", line)
        if not row or row[3] in files:
            raise ValueError("invalid model download manifest")
        files[row[3]] = (int(row[2]), row[1])
    if not files:
        raise ValueError("empty model download manifest")
    return files


def download(spec, manifest, dest):
    """Resume in a dedicated directory under the caller's private, physical parent."""
    repo, _, revision = spec["ref"].partition("@")
    _pin(repo, revision)
    files = _files(manifest)
    if dest.name in ("", ".", "..") or dest.parent.resolve(strict=True) != dest.absolute().parent:
        raise ValueError("expected a physical staging parent")
    dest.mkdir(mode=0o700, exist_ok=True)
    asset_copy._check_mode(dest, stat.S_IFDIR | 0o700)
    asset_copy._no_acl([dest])
    if set(os.listdir(dest)) - files.keys() - {f".{name}.part" for name in files}:
        raise ValueError("unexpected file in model staging directory")

    for name, (size, digest) in files.items():
        if size >= 100 * 1024**2:
            print(f"Preparing {name} ({size / 1024**3:.1f} GiB)…", flush=True)
        final = dest / name
        part = dest / f".{name}.part"
        if os.path.lexists(final):
            if os.path.lexists(part) or final.lstat().st_size != size or asset_copy.digest(dest, name) != digest:
                raise ValueError(f"conflicting staged model file: {name}")
            continue
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(part, flags, 0o600), "ab") as output:
            fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(output.fileno())
            if (info.st_mode != stat.S_IFREG | 0o600 or info.st_uid != os.geteuid() or info.st_nlink != 1
                    or not os.path.samestat(info, part.lstat())):
                raise ValueError(f"unsafe partial download: {name}")

            def transfer():
                offset = output.tell()
                if offset < size:
                    try:
                        for data in _chunks(repo, revision, name, offset or None, size - offset):
                            output.write(data)
                    except _NoRange:
                        # Only whole-file downloads can safely restart at byte zero.
                        output.seek(0)
                        output.truncate()
                        for data in _chunks(repo, revision, name, None, size):
                            output.write(data)
                    output.flush()

            _retry(transfer)
            if part.lstat().st_size != size:
                raise ValueError(f"wrong download size: {name}")
            if asset_copy.digest(dest, part.name) != digest:
                part.unlink()
                raise ValueError(f"wrong download SHA-256: {name}")
            asset_copy._publish(part, final)
    if set(os.listdir(dest)) != files.keys():
        raise ValueError("unexpected model staging contents")
