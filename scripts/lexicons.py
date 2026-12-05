#!/usr/bin/env python3
"""Keep lexicons/ a versioned, checkable package. Standard library only.

    python scripts/lexicons.py build-manifest   # rewrite lexicons/manifest.json
    python scripts/lexicons.py check            # exit 1 if anything is wrong

lexicons/ is the one source of truth for the com.cultureblocs.* schemas (and
the community lexicons vendored beside them). Other repos do not copy it by
hand: they pin a tag or commit in a `lexicons.lock` file and run
scripts/sync_lexicons.py, which downloads that ref and verifies every file
against manifest.json before writing it. So manifest.json must always match
the files next to it; `check` (run in CI) makes sure it does.

`check` verifies that:
  - VERSION is semver (X.Y.Z) and CHANGELOG.md has a heading for it;
  - every .json file parses, is a lexicon document (`"lexicon": 1`, a `defs`
    object) and its `id` matches its path, e.g. com/cultureblocs/place/profile.json
    must say "com.cultureblocs.place.profile";
  - manifest.json lists exactly the files present, with the right sha256,
    and carries the VERSION.

The package metadata at the top of lexicons/ (manifest.json, VERSION,
CHANGELOG.md, README.md) is not listed in the manifest; everything else is.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

LEX_DIR = Path(__file__).resolve().parents[1] / "lexicons"
MANIFEST = "manifest.json"
META = {MANIFEST, "VERSION", "CHANGELOG.md", "README.md"}
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
NAME = "com.cultureblocs lexicons"
SOURCE = "geocontrol/cultureblocs-string"


def package_files(root: Path) -> list[str]:
    """Every file the manifest should list, as sorted POSIX paths under root."""
    out = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if not p.is_file() or any(part.startswith(".") for part in rel.parts):
            continue
        if len(rel.parts) == 1 and rel.name in META:
            continue
        out.append(rel.as_posix())
    return sorted(out)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_version(root: Path) -> str:
    return (root / "VERSION").read_text(encoding="utf-8").strip()


def build_manifest(root: Path) -> dict:
    return {
        "name": NAME,
        "version": read_version(root),
        "source": SOURCE,
        "hashAlgorithm": "sha256",
        "files": {f: sha256(root / f) for f in package_files(root)},
    }


def dump(manifest: dict) -> str:
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def expected_id(rel: str) -> str:
    return rel[: -len(".json")].replace("/", ".")


def check(root: Path) -> list[str]:
    """Return a list of problems; empty means the package is consistent."""
    problems: list[str] = []

    version = None
    if not (root / "VERSION").is_file():
        problems.append("VERSION is missing")
    else:
        version = read_version(root)
        if not SEMVER.match(version):
            problems.append(f"VERSION {version!r} is not semver X.Y.Z")
    changelog = root / "CHANGELOG.md"
    if not changelog.is_file():
        problems.append("CHANGELOG.md is missing")
    elif version and not re.search(rf"^##\s+\[?{re.escape(version)}\]?(\s|$)",
                                   changelog.read_text(encoding="utf-8"), re.M):
        problems.append(f"CHANGELOG.md has no '## {version}' heading for the current VERSION")

    files = package_files(root)
    for rel in files:
        if not rel.endswith(".json"):
            continue
        try:
            doc = json.loads((root / rel).read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            problems.append(f"{rel}: not valid JSON ({e})")
            continue
        if not isinstance(doc, dict) or doc.get("lexicon") != 1 or not isinstance(doc.get("defs"), dict):
            problems.append(f"{rel}: not a lexicon document (needs \"lexicon\": 1 and a defs object)")
            continue
        if doc.get("id") != expected_id(rel):
            problems.append(f"{rel}: id is {doc.get('id')!r}, path says {expected_id(rel)!r}")

    mpath = root / MANIFEST
    if not mpath.is_file():
        problems.append(f"{MANIFEST} is missing: run `python scripts/lexicons.py build-manifest`")
        return problems
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return problems + [f"{MANIFEST}: not valid JSON ({e})"]
    listed = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
    if version and manifest.get("version") != version:
        problems.append(f"{MANIFEST} version {manifest.get('version')!r} != VERSION {version!r}")
    for rel in sorted(set(files) - set(listed)):
        problems.append(f"{rel}: not listed in {MANIFEST}")
    for rel in sorted(set(listed) - set(files)):
        problems.append(f"{rel}: listed in {MANIFEST} but missing")
    for rel in sorted(set(files) & set(listed)):
        if listed[rel] != sha256(root / rel):
            problems.append(f"{rel}: sha256 does not match {MANIFEST}")
    if not problems and mpath.read_text(encoding="utf-8") != dump(build_manifest(root)):
        problems.append(f"{MANIFEST} is not in canonical form: run `python scripts/lexicons.py build-manifest`")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["build-manifest", "check"])
    ap.add_argument("--dir", type=Path, default=LEX_DIR, help="lexicons directory (default: %(default)s)")
    args = ap.parse_args(argv)
    root = args.dir
    if args.command == "build-manifest":
        manifest = build_manifest(root)
        (root / MANIFEST).write_text(dump(manifest), encoding="utf-8")
        print(f"wrote {root / MANIFEST}: {len(manifest['files'])} files, version {manifest['version']}")
        return 0
    problems = check(root)
    for p in problems:
        print(f"lexicons: {p}", file=sys.stderr)
    if problems:
        return 1
    print(f"lexicons {read_version(root)}: {len(package_files(root))} files OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
