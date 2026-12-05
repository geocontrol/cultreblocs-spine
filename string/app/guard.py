"""Who may talk to the String: the token, the browser origins, the Host names.

The String holds private records and identity app passwords, and it can
publish. It used to be open unless STRING_TOKEN was set, answer CORS for
any origin and listen on every interface — so any web page the owner had
open, or anyone on the same network, could read it and publish from it.
This module closes the three doors, each failing closed:

  token   STRING_TOKEN (or SPINE_TOKEN) if set. Otherwise the token kept in
          STRING_TOKEN_FILE (default: `string.token` next to the database),
          generated on first start with mode 0600. Its value is never
          printed — only where it is.
  origins STRING_ALLOWED_ORIGINS, comma-separated. Default: the local apps
          this repo and Loom serve (timeline, pocket, easel, rounds, Loom)
          on localhost and 127.0.0.1.
  hosts   STRING_ALLOWED_HOSTS, comma-separated, added to localhost,
          127.0.0.1 and ::1. A request whose Host header names anything
          else is refused: that is what a DNS-rebinding page sends, and the
          token alone does not stop a page that has learned it.

Binding to 127.0.0.1 is done where the port is published
(docker-compose.yml, STRING_BIND), not here.
"""
from __future__ import annotations

import hmac
import os
import secrets
import sys
from pathlib import Path

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

def _say(message: str) -> None:
    """Straight to stderr, so it reaches `docker compose logs` whatever the
    logging configuration. Only ever a path, never the token."""
    print(f"string: {message}", file=sys.stderr, flush=True)

TOKEN_FILE_NAME = "string.token"

# The local surfaces that call the String from a browser: timeline :8101,
# pocket :8103, easel :8105, rounds :8107 (docker-compose.yml) and Loom
# :8108 (cultureblocs-loom's docker-compose.yml).
LOCAL_APP_PORTS = (8101, 8103, 8105, 8107, 8108)
DEFAULT_ORIGINS = tuple(f"http://{host}:{port}"
                        for port in LOCAL_APP_PORTS
                        for host in ("localhost", "127.0.0.1"))
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def allowed_origins() -> list[str]:
    configured = _split(os.environ.get("STRING_ALLOWED_ORIGINS"))
    return [o.rstrip("/") for o in configured] if configured else list(DEFAULT_ORIGINS)


def allowed_hosts() -> set[str]:
    extra = {h.lower() for h in _split(os.environ.get("STRING_ALLOWED_HOSTS"))}
    return set(LOCAL_HOSTS) | extra


def token_path(db_path: str) -> Path:
    configured = os.environ.get("STRING_TOKEN_FILE")
    return Path(configured) if configured else Path(db_path).parent / TOKEN_FILE_NAME


def resolve_token(db_path: str) -> str:
    """The token every non-public route requires. Never None."""
    env = os.environ.get("STRING_TOKEN") or os.environ.get("SPINE_TOKEN")
    if env:
        return env
    path = token_path(db_path)
    if path.exists():
        token = path.read_text().strip()
        if token:
            _tighten(path)
            _say(f"API token: using the one stored in {path}")
            return token
        raise RuntimeError(f"{path} is empty: delete it to have a new token generated")
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    _match_owner(path)
    _say(f"API token: generated and stored in {path} (mode 0600). "
         "Give it to Loom, the timeline and your scripts; see README.")
    return token


def _tighten(path: Path) -> None:
    try:
        if path.stat().st_mode & 0o077:
            path.chmod(0o600)
    except OSError:
        _say(f"could not set {path} to mode 0600; check its permissions")


def _match_owner(path: Path) -> None:
    """In the container the String runs as root, and a root-owned 0600 file
    on the bind-mounted data/ could not be read by the person on the host who
    needs to copy the token. Give it to whoever owns the data directory."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    try:
        st = path.parent.stat()
        os.chown(path, st.st_uid, st.st_gid)
    except OSError:
        pass


def token_ok(header: str | None, token: str) -> bool:
    expected = f"Bearer {token}"
    return hmac.compare_digest((header or "").encode(), expected.encode())


def host_name(host_header: str) -> str:
    """'localhost:8100' -> 'localhost', '[::1]:8100' -> '::1'."""
    h = host_header.strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    if h.count(":") == 1:
        return h.split(":", 1)[0]
    return h


class HostGuard:
    """Refuse any request whose Host header is not an allowed name."""

    def __init__(self, app: ASGIApp, allowed: set[str]):
        self.app = app
        self.allowed = allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = ""
            for key, value in scope.get("headers") or []:
                if key == b"host":
                    host = value.decode("latin-1")
                    break
            if host_name(host) not in self.allowed:
                response = JSONResponse(
                    {"detail": "host not allowed; add it to STRING_ALLOWED_HOSTS"},
                    status_code=421)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
