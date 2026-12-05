#!/usr/bin/env python3
"""Opt-in: erase what past deletes left behind.

Until the lock-down change, DELETE /records/{id} copied the record's whole
body into the append-only `changes` log, and its media files stayed in
data/media for ever. A String now writes a tombstone instead (db.py
`tombstone`) and removes media no other record uses — but rows written
before that still hold deleted content. This script does not run by itself,
because it rewrites history; you choose what it touches:

  (always)        each old `delete` row's body becomes a tombstone:
                  {"deleted": true, "type", "bodyHash", "erased": true}
  --history       also blank every other row (create, update, state,
                  publish, unpublish) of a record that no longer exists,
                  to {"erased": true}. Sync clients (Loom) read only the
                  record id from these rows, so nothing they do changes.
  --sweep-media   remove files in the media directory that no record
                  refers to

It prints what it would do and changes nothing unless you add --apply.
Stop the String first (a media upload not yet attached to a record would
look unreferenced, and VACUUM needs the database to itself):

    docker compose stop string
    python scripts/erase_deleted.py --history --sweep-media           # look
    python scripts/erase_deleted.py --history --sweep-media --apply   # do it
    docker compose up -d string

No backup is written, on purpose: a copy taken first keeps exactly what
this erases. If you take one, delete it once you are satisfied. Old backups
of data/ hold deleted content too.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "string"))
from app.db import body_hash, media_names  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ERASED = json.dumps({"erased": True}, separators=(",", ":"))


def old_tombstone(payload: str) -> str:
    try:
        rtype = json.loads(payload).get("$type")
    except (ValueError, AttributeError):
        rtype = None
    return json.dumps({"deleted": True, "type": rtype, "bodyHash": body_hash(payload),
                       "erased": True}, separators=(",", ":"))


def plan(con: sqlite3.Connection, history: bool) -> list[tuple[int, str]]:
    """(seq, new body) for every change row to rewrite."""
    out = []
    for seq, body in con.execute("SELECT seq, body FROM changes WHERE op='delete'"):
        data = _json(body)
        if not (isinstance(data, dict) and data.get("deleted") is True):
            out.append((seq, old_tombstone(body)))
    if history:
        for (seq,) in con.execute(
                "SELECT seq FROM changes WHERE op != 'delete' AND body != ?"
                " AND record_id NOT IN (SELECT id FROM records)", (ERASED,)):
            out.append((seq, ERASED))
    return sorted(out)


def unreferenced_media(con: sqlite3.Connection, media_dir: Path) -> list[Path]:
    if not media_dir.is_dir():
        return []
    used: set[str] = set()
    for (body,) in con.execute("SELECT body FROM records"):
        used |= media_names(body)
    return sorted(p for p in media_dir.iterdir() if p.is_file() and p.name not in used)


def _json(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=os.environ.get("STRING_DB") or str(ROOT / "data" / "string.db"))
    p.add_argument("--media", default=os.environ.get("STRING_MEDIA") or str(ROOT / "data" / "media"))
    p.add_argument("--history", action="store_true",
                   help="also blank earlier rows of records that no longer exist")
    p.add_argument("--sweep-media", action="store_true",
                   help="remove media files no record refers to")
    p.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    args = p.parse_args()

    db = Path(args.db)
    if not db.exists():
        sys.exit(f"no database at {db}")
    con = sqlite3.connect(db)
    rows = plan(con, args.history)
    files = unreferenced_media(con, Path(args.media)) if args.sweep_media else []
    verb = "erasing" if args.apply else "would erase"
    print(f"{verb} the body of {len(rows)} change row(s)")
    if args.sweep_media:
        print(f"{'removing' if args.apply else 'would remove'} {len(files)} unreferenced media file(s)")
    if not args.apply:
        print("dry run: nothing changed (add --apply)")
        return
    con.execute("PRAGMA secure_delete=ON")
    with con:
        con.executemany("UPDATE changes SET body=? WHERE seq=?", [(b, s) for s, b in rows])
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("VACUUM")          # so the old text is not left in free pages
    con.close()
    for f in files:
        f.unlink(missing_ok=True)
    print("done")


if __name__ == "__main__":
    main()
