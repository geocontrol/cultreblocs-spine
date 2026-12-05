"""The local API is locked down: token always required, CORS from an
allow-list, foreign Host headers refused, and deletes that really delete."""
import hashlib
import json
import os
import stat
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import ROOT, TEST_TOKEN, fresh_main

BEAD = "com.cultureblocs.bead"
AUTH = {"Authorization": f"Bearer {TEST_TOKEN}"}


def bead_record(key, note="a private note", media=None):
    body = {"$type": BEAD, "createdAt": "2026-08-15T21:04:00Z", "kind": "listen", "note": note}
    if media:
        body["media"] = media
    return {"dedupeKey": key, "type": BEAD, "sourceApp": "pocket",
            "createdAt": "2026-08-15T21:04:00Z", "body": body}


# -- token -----------------------------------------------------------------

def test_no_token_means_no_records(client):
    bare = TestClient(client.app)
    assert bare.get("/records").status_code == 401
    assert bare.get("/changes").status_code == 401
    assert bare.put("/identities/x", json={"handle": "h", "appPassword": "p"}).status_code == 401
    assert bare.post("/publish/x", json={"identity": "x"}).status_code == 401
    assert bare.get("/records", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert bare.get("/health").status_code == 200          # public by design
    assert client.get("/records").status_code == 200


def test_without_string_token_one_is_generated_and_kept_private(tmp_path, monkeypatch, capsys):
    main = fresh_main(tmp_path, monkeypatch, token=None)
    path = tmp_path / "string.token"
    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    token = path.read_text().strip()
    assert len(token) >= 32 and token == main.TOKEN
    err = capsys.readouterr().err
    assert str(path) in err and token not in err          # where, never what

    bare = TestClient(main.app)
    assert bare.get("/records").status_code == 401
    assert bare.get("/records", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    again = fresh_main(tmp_path, monkeypatch, token=None)  # a restart keeps it
    assert again.TOKEN == token


def test_a_token_file_left_readable_is_tightened(tmp_path, monkeypatch):
    path = tmp_path / "string.token"
    path.write_text("kept-token\n")
    path.chmod(0o644)
    main = fresh_main(tmp_path, monkeypatch, token=None)
    assert main.TOKEN == "kept-token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# -- CORS and Host ---------------------------------------------------------

def test_cors_answers_only_allowed_origins(client):
    ok = client.options("/records", headers={
        "Origin": "http://localhost:8108", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:8108"
    bad = client.options("/records", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert bad.headers.get("access-control-allow-origin") is None
    got = client.get("/records", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in got.headers


def test_allowed_origins_can_be_configured(tmp_path, monkeypatch):
    main = fresh_main(tmp_path, monkeypatch, STRING_ALLOWED_ORIGINS=
                      "http://brick:8108, https://www.cultureblocs.com/")
    c = TestClient(main.app, headers=AUTH)
    r = c.get("/health", headers={"Origin": "https://www.cultureblocs.com"})
    assert r.headers.get("access-control-allow-origin") == "https://www.cultureblocs.com"
    r = c.get("/health", headers={"Origin": "http://localhost:8108"})
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize("host", ["localhost:8100", "127.0.0.1:8100", "[::1]:8100",
                                  "localhost", "testserver"])
def test_local_hosts_are_served(client, host):
    assert client.get("/records", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8100", "192.168.1.5:8100",
                                  "localhost.evil.example", ""])
def test_foreign_hosts_are_refused_even_with_the_token(client, host):
    r = client.get("/records", headers={"Host": host})
    assert r.status_code == 421
    assert client.get("/health", headers={"Host": host}).status_code == 421


# -- deletes are real ------------------------------------------------------

def _media(c, data: bytes) -> str:
    r = c.post("/media", content=data, headers={"Content-Type": "image/png"})
    assert r.status_code == 200
    return r.json()["uri"]


def test_a_delete_leaves_a_tombstone_not_the_body(client):
    rid = client.post("/records", json={"records": [bead_record("k1", "my secret")]}
                      ).json()["results"][0]["id"]
    stored = json.dumps(client.get(f"/records/{rid}").json()["body"], separators=(",", ":"))
    assert client.delete(f"/records/{rid}").status_code == 200
    last = client.get("/changes").json()["changes"][-1]
    assert last["op"] == "delete" and last["recordId"] == rid
    assert last["body"] == {"deleted": True, "dedupeKey": "k1", "type": BEAD,
                            "bodyHash": "sha256:" + hashlib.sha256(stored.encode()).hexdigest()}
    assert "my secret" not in json.dumps(last)


def test_a_delete_removes_media_no_other_record_uses(client, tmp_path):
    only = _media(client, b"only-mine")
    shared = _media(client, b"shared")
    media = tmp_path / "media"
    a = client.post("/records", json={"records": [bead_record(
        "a", media=[{"uri": only, "mime": "image/png"}, {"uri": f"http://brick:8100{shared}"}])]}
        ).json()["results"][0]["id"]
    client.post("/records", json={"records": [bead_record("b", media=[{"uri": shared}])]})
    assert client.delete(f"/records/{a}").status_code == 200
    assert not (media / only.rsplit("/", 1)[1]).exists()
    assert (media / shared.rsplit("/", 1)[1]).exists()


def test_a_refused_delete_removes_no_media(client, tmp_path):
    uri = _media(client, b"still-mine")
    rid = client.post("/records", json={"records": [bead_record("a", media=[{"uri": uri}])]}
                      ).json()["results"][0]["id"]
    assert client.delete(f"/records/{rid}", headers={"If-Match": "stale"}).status_code == 412
    assert (tmp_path / "media" / uri.rsplit("/", 1)[1]).exists()


# -- the opt-in cleanup of history -----------------------------------------

def test_erase_deleted_blanks_old_delete_rows_only_when_applied(client, tmp_path):
    import app.main as main
    keep = client.post("/records", json={"records": [bead_record("keep", "stays")]}
                       ).json()["results"][0]["id"]
    gone = client.post("/records", json={"records": [bead_record("gone", "was secret")]}
                       ).json()["results"][0]["id"]
    orphan = tmp_path / "media" / ("0" * 64 + ".png")
    orphan.parent.mkdir(exist_ok=True)
    orphan.write_bytes(b"x")
    # A delete row as the String used to write it: the whole body.
    with main.store._lock, main.store.conn:
        body = main.store.conn.execute("SELECT body FROM records WHERE id=?", (gone,)).fetchone()[0]
        main.store.conn.execute("DELETE FROM records WHERE id=?", (gone,))
        main.store._log(gone, "delete", body, main.store.hlc.now(), None, "local")
    db = tmp_path / "string.db"
    script = [sys.executable, str(ROOT / "scripts" / "erase_deleted.py"), "--db", str(db),
              "--media", str(tmp_path / "media")]

    def feed():
        con = sqlite3.connect(db)
        rows = con.execute("SELECT record_id, op, body FROM changes ORDER BY seq").fetchall()
        con.close()
        return rows

    dry = subprocess.run(script + ["--history", "--sweep-media"], capture_output=True, text=True)
    assert dry.returncode == 0, dry.stderr
    assert any("was secret" in b for _, _, b in feed())          # dry run changes nothing
    assert orphan.exists()

    done = subprocess.run(script + ["--history", "--sweep-media", "--apply"],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    rows = feed()
    assert not any("was secret" in b for _, _, b in rows)
    assert any("stays" in b for rid, _, b in rows if rid == keep)  # live records untouched
    tomb = json.loads([b for rid, op, b in rows if rid == gone and op == "delete"][0])
    assert tomb["deleted"] is True and tomb["type"] == BEAD
    assert tomb["bodyHash"].startswith("sha256:")
    assert not orphan.exists()
