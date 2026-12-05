"""The String — a validated record bucket for cultureblocs Tier 0 data.
(Beads on a thread; in the lineage of the quipu. Formerly "the Spine".)

Interfaces:
  POST  /records          batch ingest, idempotent on dedupeKey
  GET   /records          query by ?day=YYYY-MM-DD&type=&sourceApp=&state=
  GET   /records/{id}     single record
  PATCH /records/{id}     shallow-merge body fields (annotation edits);
                          honours If-Match: <hlc> as a precondition
  POST  /records/{id}/state  proposal -> kept ("release"), and friends
  GET   /changes?since=N  append-only change feed with cursor (sync consumers)
  GET   /days             days with record counts (timeline nav)
  GET   /lexicons         the loaded schema set
  GET   /destinations     where a published strand can also be posted
  POST  /publish/{id}     publish a strand; optionally syndicate it too
  POST  /import/pds       bring born-public beads home from an identity's repo
  GET   /health

Auth: every endpoint but /health and GET /media/{name} requires
      Authorization: Bearer <token>. The token is STRING_TOKEN if set,
      otherwise one generated on first start and kept, mode 0600, in
      `string.token` next to the database (see guard.py). There is no open
      mode: the String holds private records and app passwords.
      Browsers are answered only from STRING_ALLOWED_ORIGINS, and only
      requests addressed to localhost or STRING_ALLOWED_HOSTS are served.

Every write records who made it: an optional X-Device-Id header names the
device, and the actor is derived from how the request authenticated. Neither
is a security control — the token is still the only gate — but a change feed
that cannot say which device wrote a row cannot be replayed by a second one
without it echoing its own writes back at itself.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import guard, pds_import, publisher, refs, syndicate
from .db import STATES, Store
from .lexicon import LexiconRegistry

DB_PATH = os.environ.get("STRING_DB") or os.environ.get("SPINE_DB", "/data/string.db")
LEXICON_DIR = Path(os.environ.get("STRING_LEXICONS") or os.environ.get("SPINE_LEXICONS", "/lexicons"))
TOKEN = guard.resolve_token(DB_PATH)

app = FastAPI(title="cultureblocs string", version="0.2.0")
app.add_middleware(
    CORSMiddleware, allow_origins=guard.allowed_origins(),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "If-Match", "X-Device-Id"],
)
# Added last, so it runs first: a request for a foreign Host is refused
# before anything else looks at it (DNS rebinding).
app.add_middleware(guard.HostGuard, allowed=guard.allowed_hosts())

store = Store(DB_PATH)   # node id for HLC stamps comes from STRING_DEVICE_ID
registry = LexiconRegistry()
registry.load_dir(LEXICON_DIR)


def auth(request: Request) -> None:
    if not guard.token_ok(request.headers.get("authorization"), TOKEN):
        raise HTTPException(status_code=401, detail="invalid or missing token")


class Origin(BaseModel):
    """Who made this write, for the change feed. Not an authorisation claim."""
    device: str | None = None
    actor: str | None = None


def origin(request: Request) -> Origin:
    device = (request.headers.get("x-device-id") or "").strip()[:64] or None
    return Origin(device=device, actor="token")


class RecordIn(BaseModel):
    dedupeKey: str = Field(..., min_length=1, max_length=200)
    type: str
    sourceApp: str = Field(..., max_length=100)
    createdAt: str
    body: dict
    state: str = "kept"


class BatchIn(BaseModel):
    records: list[RecordIn] = Field(..., max_length=500)


@app.get("/health")
def health():
    return {"ok": True, "lexicons": registry.record_types()}


@app.get("/lexicons", dependencies=[Depends(auth)])
def lexicons():
    return registry.docs


@app.post("/records", dependencies=[Depends(auth)])
def ingest(batch: BatchIn, org: Origin = Depends(origin)):
    results = []
    for rec in batch.records:
        if rec.type not in registry.docs:
            results.append({"dedupeKey": rec.dedupeKey, "status": "invalid",
                            "problems": [f"unknown record type: {rec.type}"]})
            continue
        if rec.state not in STATES:
            results.append({"dedupeKey": rec.dedupeKey, "status": "invalid",
                            "problems": [f"unknown state: {rec.state}"]})
            continue
        body = refs.mirror_annotation_work(rec.type, rec.body)
        problems = (registry.validate_record(rec.type, body)
                    + refs.anchor_problems(rec.type, body))
        if problems:
            results.append({"dedupeKey": rec.dedupeKey, "status": "invalid",
                            "problems": problems})
            continue
        rid, status = store.upsert(
            rec.dedupeKey, rec.type, rec.sourceApp, rec.createdAt, body,
            state=rec.state, device=org.device, actor=org.actor)
        results.append({"dedupeKey": rec.dedupeKey, "status": status, "id": rid})
    return {"results": results}


@app.get("/records", dependencies=[Depends(auth)])
def query(day: str | None = None, type: str | None = None,
          sourceApp: str | None = None, state: str | None = None,
          limit: int = 500):
    return {"records": store.query(day=day, rtype=type, source_app=sourceApp,
                                   state=state, limit=min(limit, 2000))}


@app.get("/records/{rid}", dependencies=[Depends(auth)])
def get_one(rid: str):
    rec = store.get(rid)
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    return rec


class PatchIn(BaseModel):
    fields: dict


@app.patch("/records/{rid}", dependencies=[Depends(auth)])
def patch(rid: str, body: PatchIn, request: Request,
          org: Origin = Depends(origin)):
    """Edit an envelope. Send `If-Match: <hlc>` — the hlc of the version you
    were editing — and the write is refused with 412 if the record has moved
    on since. Without the header the old last-writer-wins applies, so
    existing clients are unaffected. A field sent as `null` is removed from
    the body; the result is validated as a whole."""
    current = store.get(rid)
    if current is None:
        raise HTTPException(status_code=404, detail="not found")
    requested = {k: v for k, v in {**current["body"], **body.fields}.items() if v is not None}
    merged = refs.mirror_annotation_work(current["type"], requested)
    problems = (registry.validate_record(current["type"], merged)
                + refs.anchor_problems(current["type"], merged))
    if problems:
        raise HTTPException(status_code=422, detail=problems)
    fields = body.fields if merged is requested else {**body.fields, "refs": merged["refs"]}
    expect = (request.headers.get("if-match") or "").strip('"') or None
    result = store.patch(rid, fields, expect_hlc=expect,
                         device=org.device, actor=org.actor)
    if result is store.STALE:
        raise HTTPException(status_code=412, detail={
            "error": "record has changed since you loaded it",
            "yourHlc": expect, "currentHlc": current["hlc"],
            "current": current})
    if result is None:
        raise HTTPException(status_code=404, detail="not found")
    return result


class StateIn(BaseModel):
    state: str


@app.post("/records/{rid}/state", dependencies=[Depends(auth)])
def set_state(rid: str, body: StateIn, org: Origin = Depends(origin)):
    """Move a record between proposal / kept / draft / published / edited.

    `proposal -> kept` is a person standing behind a machine's suggestion.
    Until it happens, a later run of that connector may revise the record;
    afterwards it is yours and nothing but you may rewrite it. Discarding a
    proposal is still DELETE /records/{id} — the timeline's "release"."""
    try:
        rec = store.set_state(rid, body.state, device=org.device, actor=org.actor)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    return rec


@app.get("/changes", dependencies=[Depends(auth)])
def changes(since: int = 0, limit: int = 500):
    """`latest` is the feed's newest position: a client whose cursor is past
    it is holding a cursor from a String that has since been rebuilt, and
    must start again rather than wait forever for changes that never come."""
    items = store.changes_since(since, min(limit, 2000))
    cursor = items[-1]["seq"] if items else since
    return {"changes": items, "cursor": cursor, "latest": store.latest_seq()}


class IdentityIn(BaseModel):
    handle: str
    appPassword: str
    pds: str = "https://bsky.social"


@app.get("/identities", dependencies=[Depends(auth)])
def list_identities():
    """Names, handles, PDS — never the app passwords."""
    return {"identities": store.identities()}


@app.put("/identities/{name}", dependencies=[Depends(auth)])
def put_identity(name: str, body: IdentityIn):
    store.identity_put(name, body.handle, body.appPassword, body.pds)
    return {"identities": store.identities()}


@app.delete("/identities/{name}", dependencies=[Depends(auth)])
def delete_identity(name: str):
    if not store.identity_delete(name):
        raise HTTPException(status_code=404, detail="not found")
    return {"identities": store.identities()}


class PublishIn(BaseModel):
    identity: str
    # Syndication (spec: publish destinations). Ignored by /unpublish.
    destinations: list[str] = Field(default_factory=list, max_length=20)
    postText: str | None = Field(default=None, max_length=5000)


@app.get("/destinations", dependencies=[Depends(auth)])
def destinations():
    """Where a published strand can also go, and each one's limits."""
    return {"destinations": syndicate.available()}


@app.post("/publish/{strand_id}", dependencies=[Depends(auth)])
def publish(strand_id: str, body: PublishIn):
    """Publish a strand to the PDS, then post it to any `destinations`.

    Two phases in one request. Everything that could refuse the syndication
    is checked first, so nothing publishes on a request that would then
    fail on its post text. Phase 2 cannot fail phase 1: a destination that
    fails is reported in `syndications` and recorded nowhere.
    """
    ident = store.identity_get(body.identity)
    if ident is None:
        raise HTTPException(status_code=404, detail="unknown identity")
    if body.destinations:
        problems = syndicate.check(body.destinations, body.postText)
        rec = store.get(strand_id)
        if rec is not None and rec["type"] != publisher.STRAND:
            problems.append("only a strand is posted elsewhere; this record publishes on its own")
        if problems:
            raise HTTPException(status_code=422, detail="; ".join(problems))
    try:
        result, held = publisher.publish_strand_full(store, strand_id, ident,
                                                     media_dir=MEDIA_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"publish failed: {exc}")
    if body.destinations and held is not None:
        result["syndications"] = syndicate.run(store, strand_id, body.destinations,
                                               body.postText, held)
    return result


@app.post("/unpublish/{strand_id}", dependencies=[Depends(auth)])
def unpublish(strand_id: str, body: PublishIn):
    ident = store.identity_get(body.identity)
    if ident is None:
        raise HTTPException(status_code=404, detail="unknown identity")
    try:
        return publisher.unpublish_strand(store, strand_id, ident)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"unpublish failed: {exc}")


class PdsImportIn(BaseModel):
    identity: str
    since: str | None = Field(default=None, max_length=40)
    dryRun: bool = False


@app.post("/import/pds", dependencies=[Depends(auth)])
def import_pds(body: PdsImportIn, org: Origin = Depends(origin)):
    """Bring beads and annotations written straight to the network home.

    The round trip (pds_import.py): records the "I went" composer, Pocket or
    any other client wrote to the identity's own repository arrive held,
    kept and marked published, so they can be edited here and republished
    in place. Reads the repo publicly; never logs in.
    """
    ident = store.identity_get(body.identity)
    if ident is None:
        raise HTTPException(status_code=404, detail="unknown identity")
    try:
        return pds_import.run(store, registry, ident, since=body.since,
                              dry_run=body.dryRun, device=org.device, actor=org.actor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"could not read the repository: {exc}")


class PublishedIn(BaseModel):
    uri: str
    hash: str


@app.post("/records/{rid}/published", dependencies=[Depends(auth)])
def set_published(rid: str, body: PublishedIn):
    if not store.set_published(rid, body.uri, body.hash):
        raise HTTPException(status_code=404, detail="not found")
    return store.get(rid)


@app.delete("/records/{rid}/published", dependencies=[Depends(auth)])
def clear_published(rid: str):
    if not store.set_published(rid, None, None):
        raise HTTPException(status_code=404, detail="not found")
    return store.get(rid)


@app.delete("/records/{rid}", dependencies=[Depends(auth)])
def delete(rid: str, request: Request, org: Origin = Depends(origin)):
    """Delete a record. Send `If-Match: <hlc>` — the hlc of the version you
    decided to delete — and it is refused with 412 if the record has moved on
    since, exactly as PATCH. Without the header it deletes unconditionally,
    as it always has. The change feed keeps only that the record was deleted
    (key, type, a hash of what it held), not its content, and the record's
    media files go too unless another record still uses them."""
    expect = (request.headers.get("if-match") or "").strip('"') or None
    result = store.delete(rid, expect_hlc=expect, device=org.device, actor=org.actor,
                          media_dir=MEDIA_DIR)
    if result is store.STALE:
        raise HTTPException(status_code=412, detail={
            "error": "record has changed since you loaded it",
            "yourHlc": expect, "currentHlc": (store.get(rid) or {}).get("hlc"),
            "current": store.get(rid)})
    if not result:
        raise HTTPException(status_code=404, detail="not found")
    return {"deleted": rid}


# -- media: content-addressed blob store ---------------------------------
MEDIA_DIR = Path(os.environ.get("STRING_MEDIA") or os.environ.get("SPINE_MEDIA", "/data/media"))
MEDIA_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
             "image/gif": ".gif", "image/heic": ".heic"}
MEDIA_NAME = re.compile(r"^[0-9a-f]{64}\.[a-z0-9]{2,5}$")


@app.post("/media", dependencies=[Depends(auth)])
async def upload_media(request: Request):
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="empty body")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="max 25MB")
    mime = request.headers.get("content-type", "application/octet-stream").split(";")[0]
    ext = MEDIA_EXT.get(mime, ".bin")
    name = hashlib.sha256(data).hexdigest() + ext
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    path = MEDIA_DIR / name
    if not path.exists():                     # content-addressed: idempotent
        path.write_bytes(data)
    return {"uri": f"/media/{name}", "mime": mime, "bytes": len(data)}


@app.get("/media/{name}")
def get_media(name: str):
    """No token: <img> tags cannot send one. The name is the SHA-256 of the
    file, so it cannot be guessed, only learned from a record."""
    if not MEDIA_NAME.match(name):
        raise HTTPException(status_code=400, detail="bad media name")
    path = MEDIA_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path)


@app.get("/days", dependencies=[Depends(auth)])
def days():
    return {"days": store.days()}
