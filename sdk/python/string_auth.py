"""Where a script finds the String's API token.

The String always requires one (string/app/guard.py). In order:
STRING_TOKEN (or the old SPINE_TOKEN), then the file named by
STRING_TOKEN_FILE, then data/string.token in this repo — the file the
String writes on first start when no token is configured. None if there is
none, so a script still says "401" rather than crashing.
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_TOKEN_FILE = Path(__file__).resolve().parents[2] / "data" / "string.token"


def default_token() -> str | None:
    env = os.environ.get("STRING_TOKEN") or os.environ.get("SPINE_TOKEN")
    if env:
        return env
    path = Path(os.environ.get("STRING_TOKEN_FILE") or REPO_TOKEN_FILE)
    try:
        return path.read_text().strip() or None
    except OSError:
        return None
