"""Print the manifest of a Hugging Face repo at a revision: one `SHA256 SIZE PATH` line a file, sorted by path.

A large (LFS) file's SHA-256 and size come from the Hub's tree listing. A small file is fetched at the revision
and hashed here, because the Hub lists only its git blob id. scripts/fetch.sh downloads and checks against it.

    python3 -I scripts/hf-manifest.py REPO REVISION [GLOB...] > config/NAME.sha256

With GLOBs, only paths matching one of them (fnmatch) are listed. `.gitattributes` never is. A Hugging Face token
in ~/.cache/huggingface/token, if present, is sent in the Authorization header and never printed."""
import fnmatch
import hashlib
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN = Path("~/.cache/huggingface/token").expanduser()


def get(url):
    h = {"User-Agent": "hf-manifest"}
    if TOKEN.is_file() and TOKEN.read_text().strip():
        h["Authorization"] = "Bearer " + TOKEN.read_text().split()[0]
    return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=120)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    repo, rev, globs = sys.argv[1], sys.argv[2], sys.argv[3:]
    if len(rev) != 40:
        sys.exit("REVISION must be a full 40-character commit id, so the manifest pins the content")
    tree = json.load(get(f"https://huggingface.co/api/models/{repo}/tree/{rev}?recursive=true"))
    rows = []
    for e in tree:
        p = e["path"]
        if e["type"] != "file" or p == ".gitattributes" or (globs and not any(fnmatch.fnmatch(p, g) for g in globs)):
            continue
        if e.get("lfs"):
            rows.append((e["lfs"]["oid"], e["lfs"]["size"], p))
            continue
        body = get(f"https://huggingface.co/{repo}/resolve/{rev}/{urllib.parse.quote(p)}").read()
        assert len(body) == e["size"], (p, len(body), e["size"])
        rows.append((hashlib.sha256(body).hexdigest(), len(body), p))
    if not rows:
        sys.exit("no files matched")
    print(f"# {repo} at {rev}: SHA-256, size in bytes, path. Written by scripts/hf-manifest.py.")
    for s, n, p in sorted(rows, key=lambda r: r[2]):
        assert " " not in p, p
        print(s, n, p)


if __name__ == "__main__":
    main()
