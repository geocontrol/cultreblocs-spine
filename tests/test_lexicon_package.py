"""The lexicon package (scripts/lexicons.py) and the consumer sync script
(scripts/sync_lexicons.py). Offline: the sync's fetch is replaced by a
tarball built in memory from this repo's own lexicons/."""
import io
import json
import shutil
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import lexicons  # noqa: E402
import sync_lexicons  # noqa: E402


def make_tarball(src: Path, extra: dict | None = None, top="cultureblocs-string-abc123") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                tar.add(p, arcname=f"{top}/lexicons/{p.relative_to(src).as_posix()}")
        tar.add(ROOT / "scripts" / "lexicons.py", arcname=f"{top}/scripts/lexicons.py")
        for name, data in (extra or {}).items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def pkg(tmp_path):
    d = tmp_path / "pkg"
    shutil.copytree(ROOT / "lexicons", d)
    return d


def test_repo_package_is_consistent():
    assert lexicons.check(ROOT / "lexicons") == []


def test_manifest_lists_every_lexicon_but_not_package_metadata():
    files = json.loads((ROOT / "lexicons" / "manifest.json").read_text())["files"]
    assert "com/cultureblocs/place/profile.json" in files
    assert "com/cultureblocs/venue/profile.json" in files  # deprecated, still shipped
    assert not {"manifest.json", "VERSION", "CHANGELOG.md", "README.md"} & set(files)


def test_check_catches_id_path_mismatch(pkg):
    f = pkg / "com/cultureblocs/offer.json"
    doc = json.loads(f.read_text())
    doc["id"] = "com.cultureblocs.offers"
    f.write_text(json.dumps(doc))
    lexicons.main(["build-manifest", "--dir", str(pkg)])
    assert any("path says 'com.cultureblocs.offer'" in p for p in lexicons.check(pkg))


def test_check_catches_hash_drift_and_unlisted_files(pkg):
    (pkg / "com/cultureblocs/bead.json").write_text((pkg / "com/cultureblocs/bead.json").read_text() + " ")
    (pkg / "com/cultureblocs/extra.json").write_text('{"lexicon": 1, "id": "com.cultureblocs.extra", "defs": {}}')
    problems = lexicons.check(pkg)
    assert any("bead.json: sha256" in p for p in problems)
    assert any("extra.json: not listed" in p for p in problems)


def test_check_catches_bad_json_version_and_changelog(pkg):
    (pkg / "com/cultureblocs/strand.json").write_text("{nope")
    (pkg / "VERSION").write_text("1.1.0\n")
    problems = lexicons.check(pkg)
    assert any("strand.json: not valid JSON" in p for p in problems)
    assert any("no '## 1.1.0' heading" in p for p in problems)
    assert any("version '1.0.0' != VERSION '1.1.0'" in p for p in problems)


def write_lock(repo_dir: Path, **over) -> Path:
    lock = {"repo": "geocontrol/cultureblocs-string", "ref": "abc123", "path": "lexicons",
            "dest": "vendor/lexicons", **over}
    p = repo_dir / "lexicons.lock"
    p.write_text(json.dumps(lock))
    return p


def test_sync_writes_verified_package_then_check_passes(tmp_path):
    tarball = make_tarball(ROOT / "lexicons")
    calls = []
    fetch = lambda repo, ref: calls.append((repo, ref)) or tarball  # noqa: E731
    lock = write_lock(tmp_path, version="1.0.0", index="index.json")
    stale = tmp_path / "vendor/lexicons/com/cultureblocs/gone.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}")

    assert sync_lexicons.run(lock, check_only=True, fetch=fetch, out=io.StringIO()) == 1
    assert sync_lexicons.run(lock, fetch=fetch, out=io.StringIO()) == 0
    assert calls[0] == ("geocontrol/cultureblocs-string", "abc123")
    dest = tmp_path / "vendor/lexicons"
    assert not stale.exists()
    for rel in json.loads((ROOT / "lexicons/manifest.json").read_text())["files"]:
        assert (dest / rel).read_bytes() == (ROOT / "lexicons" / rel).read_bytes()
    index = json.loads((dest / "index.json").read_text())
    assert "com/cultureblocs/offer.json" in index and "community/README.md" not in index
    assert not (dest / "VERSION").exists()  # metadata stays upstream; manifest carries the version
    assert sync_lexicons.run(lock, check_only=True, fetch=fetch, out=io.StringIO()) == 0

    (dest / "com/cultureblocs/bead.json").write_text("{}")
    assert sync_lexicons.run(lock, check_only=True, fetch=fetch, out=io.StringIO()) == 1


def test_sync_refuses_tampered_file_and_writes_nothing(tmp_path, pkg):
    (pkg / "com/cultureblocs/bead.json").write_text('{"tampered": true}')
    lock = write_lock(tmp_path)
    with pytest.raises(sync_lexicons.SyncError, match="bead.json: sha256"):
        sync_lexicons.run(lock, fetch=lambda r, f: make_tarball(pkg), out=io.StringIO())
    assert not (tmp_path / "vendor").exists()


def test_sync_refuses_wrong_version_and_old_refs(tmp_path, pkg):
    lock = write_lock(tmp_path, version="2.0.0")
    with pytest.raises(sync_lexicons.SyncError, match="wants version 2.0.0"):
        sync_lexicons.run(lock, fetch=lambda r, f: make_tarball(pkg), out=io.StringIO())
    (pkg / "manifest.json").unlink()
    lock = write_lock(tmp_path)
    with pytest.raises(sync_lexicons.SyncError, match="no manifest.json"):
        sync_lexicons.run(lock, fetch=lambda r, f: make_tarball(pkg), out=io.StringIO())


def test_sync_ignores_traversal_entries_and_rejects_unsafe_lock(tmp_path):
    evil = {"top/lexicons/../../../evil.json": b"{}"}
    lock = write_lock(tmp_path)
    with pytest.raises(sync_lexicons.SyncError, match="unsafe path"):
        sync_lexicons.run(lock, fetch=lambda r, f: make_tarball(ROOT / "lexicons", evil), out=io.StringIO())
    for bad in ({"dest": "../outside"}, {"ref": "main;rm"}, {"repo": "not a repo"}):
        with pytest.raises(sync_lexicons.SyncError):
            sync_lexicons.run(write_lock(tmp_path, **bad), fetch=lambda r, f: b"", out=io.StringIO())


def test_main_reports_errors_with_exit_2(tmp_path, capsys):
    assert sync_lexicons.main(["--lock", str(tmp_path / "missing.lock")], fetch=lambda r, f: b"") == 2
    assert "not found" in capsys.readouterr().err
