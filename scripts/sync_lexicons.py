#!/usr/bin/env python3
"""Sync vendored com.cultureblocs lexicons from a pinned ref. Standard library only.

    python scripts/sync_lexicons.py           # download the pinned ref, write dest
    python scripts/sync_lexicons.py --check   # exit 1 if dest differs (for CI)
    python scripts/sync_lexicons.py --gh      # fetch with the `gh` CLI (private repos)

The canonical copy of this script lives in geocontrol/cultureblocs-string at
scripts/sync_lexicons.py; consumer repos copy it once and then never copy
lexicons by hand again. It reads `lexicons.lock` (JSON) from the repo root:

    {
      "repo": "geocontrol/cultureblocs-string",
      "ref": "lexicons-v1.0.0",          # a tag or a full commit sha
      "path": "lexicons",                # the package directory in that repo
      "dest": "lexicons",                # where to write it in this repo
      "version": "1.0.0",                # optional: refuse any other version
      "index": "index.json"              # optional: also write a JSON list of
    }                                    # the .json files (browsers cannot list dirs)

It downloads the ref as a tarball over HTTPS from codeload.github.com, reads
`<path>/manifest.json`, checks every listed file against its sha256, and only
then writes them into `dest` together with the manifest. `dest` is owned by
this script: files in it that the manifest does not list are removed.
Nothing is written if any check fails.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Callable

MANIFEST = "manifest.json"
MAX_TARBALL = 50 * 1024 * 1024
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REF_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]*$")

Fetch = Callable[[str, str], bytes]


class SyncError(Exception):
    pass


def fetch_https(repo: str, ref: str) -> bytes:
    url = f"https://codeload.github.com/{repo}/tar.gz/{ref}"
    req = urllib.request.Request(url, headers={"User-Agent": "sync-lexicons"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read(MAX_TARBALL + 1)
    if len(data) > MAX_TARBALL:
        raise SyncError(f"{url}: tarball larger than {MAX_TARBALL} bytes")
    return data


def fetch_gh(repo: str, ref: str) -> bytes:
    out = subprocess.run(["gh", "api", f"repos/{repo}/tarball/{ref}"],
                         check=True, capture_output=True)
    return out.stdout


def safe_rel(rel: str) -> str:
    p = PurePosixPath(rel)
    if not rel or "\\" in rel or p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise SyncError(f"unsafe path in package: {rel!r}")
    return p.as_posix()


def load_lock(lock_path: Path) -> dict:
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SyncError(f"{lock_path} not found")
    except json.JSONDecodeError as e:
        raise SyncError(f"{lock_path}: not valid JSON ({e})")
    for key in ("repo", "ref", "path", "dest"):
        if not isinstance(lock.get(key), str) or not lock[key]:
            raise SyncError(f"{lock_path}: missing {key!r}")
    if not REPO_RE.match(lock["repo"]):
        raise SyncError(f"{lock_path}: bad repo {lock['repo']!r}")
    if not REF_RE.match(lock["ref"]) or ".." in lock["ref"]:
        raise SyncError(f"{lock_path}: bad ref {lock['ref']!r}")
    safe_rel(lock["path"])
    safe_rel(lock["dest"])
    if lock.get("index") is not None:
        safe_rel(lock["index"])
    return lock


def extract(tarball: bytes, path: str) -> dict[str, bytes]:
    """Regular files under `<top>/<path>/` in a GitHub tarball, keyed by path below it."""
    prefix = PurePosixPath(path).parts
    out: dict[str, bytes] = {}
    try:
        tar = tarfile.open(fileobj=io.BytesIO(tarball), mode="r:*")
    except tarfile.TarError as e:
        raise SyncError(f"not a tarball: {e}")
    with tar:
        for m in tar:
            if not m.isfile():
                continue
            parts = PurePosixPath(m.name).parts
            if len(parts) < len(prefix) + 2 or parts[1:1 + len(prefix)] != prefix:
                continue
            rel = safe_rel("/".join(parts[1 + len(prefix):]))
            f = tar.extractfile(m)
            out[rel] = f.read() if f else b""
    return out


def verify(files: dict[str, bytes], want_version: str | None = None) -> dict[str, bytes]:
    """The manifest plus every file it lists, after checking each sha256."""
    if MANIFEST not in files:
        raise SyncError(f"no {MANIFEST} in the package: is the ref older than the versioned package?")
    try:
        manifest = json.loads(files[MANIFEST])
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SyncError(f"{MANIFEST}: not valid JSON ({e})")
    if manifest.get("hashAlgorithm", "sha256") != "sha256":
        raise SyncError(f"{MANIFEST}: unsupported hashAlgorithm {manifest.get('hashAlgorithm')!r}")
    if want_version and manifest.get("version") != want_version:
        raise SyncError(f"lock wants version {want_version}, ref has {manifest.get('version')!r}")
    listed = manifest.get("files")
    if not isinstance(listed, dict) or not listed:
        raise SyncError(f"{MANIFEST}: no files listed")
    out = {MANIFEST: files[MANIFEST]}
    for rel, digest in listed.items():
        rel = safe_rel(rel)
        if rel == MANIFEST:
            raise SyncError(f"{MANIFEST} lists itself")
        if rel not in files:
            raise SyncError(f"{rel}: listed in {MANIFEST} but not in the package")
        if hashlib.sha256(files[rel]).hexdigest() != digest:
            raise SyncError(f"{rel}: sha256 does not match {MANIFEST}")
        out[rel] = files[rel]
    return out


def with_index(files: dict[str, bytes], index: str | None) -> dict[str, bytes]:
    if not index:
        return files
    names = sorted(f for f in files if f.endswith(".json") and f != MANIFEST)
    return {**files, index: (json.dumps(names, indent=2) + "\n").encode()}


def plan(dest: Path, wanted: dict[str, bytes]) -> tuple[list[str], list[str]]:
    """(paths to write, paths to delete) to make dest hold exactly `wanted`."""
    writes = [rel for rel, data in sorted(wanted.items())
              if not (dest / rel).is_file() or (dest / rel).read_bytes() != data]
    existing = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")
                      if p.is_file() or p.is_symlink()) if dest.is_dir() else []
    deletes = [rel for rel in existing if rel not in wanted]
    return writes, deletes


def apply(dest: Path, wanted: dict[str, bytes], writes: list[str], deletes: list[str]) -> None:
    for rel in deletes:
        (dest / rel).unlink()
    for rel in writes:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(wanted[rel])
    if dest.is_dir():
        for d in sorted((p for p in dest.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
            if not any(d.iterdir()):
                d.rmdir()


def run(lock_path: Path, check_only: bool = False, fetch: Fetch = fetch_https,
        out=sys.stdout) -> int:
    lock = load_lock(lock_path)
    root = lock_path.resolve().parent
    dest = (root / lock["dest"]).resolve()
    if root not in dest.parents:
        raise SyncError(f"dest {lock['dest']!r} is outside the repo")
    files = extract(fetch(lock["repo"], lock["ref"]), lock["path"])
    wanted = with_index(verify(files, lock.get("version")), lock.get("index"))
    version = json.loads(wanted[MANIFEST]).get("version")
    writes, deletes = plan(dest, wanted)
    where = f"{lock['repo']}@{lock['ref']} (version {version})"
    if check_only:
        if writes or deletes:
            for rel in writes:
                print(f"differs: {lock['dest']}/{rel}", file=out)
            for rel in deletes:
                print(f"not in package: {lock['dest']}/{rel}", file=out)
            print(f"{lock['dest']} is out of sync with {where}: run scripts/sync_lexicons.py", file=out)
            return 1
        print(f"{lock['dest']} matches {where}", file=out)
        return 0
    apply(dest, wanted, writes, deletes)
    print(f"{lock['dest']}: {len(writes)} written, {len(deletes)} removed, from {where}", file=out)
    return 0


def main(argv: list[str] | None = None, fetch: Fetch | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--lock", type=Path, default=Path(__file__).resolve().parents[1] / "lexicons.lock")
    ap.add_argument("--check", action="store_true", help="exit 1 if dest differs; write nothing")
    ap.add_argument("--gh", action="store_true", help="fetch with `gh api` instead of codeload HTTPS")
    args = ap.parse_args(argv)
    try:
        return run(args.lock, args.check, fetch or (fetch_gh if args.gh else fetch_https))
    except (SyncError, OSError, subprocess.CalledProcessError) as e:
        print(f"sync_lexicons: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
