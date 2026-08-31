"""Auth for the control page: one shared token, exchanged for a session cookie.

The whole app is private (it can stop a show). New-FPP-Voting's /admin sends
the token as an X-Admin-Token header on every request; that is fine for curl
but tedious on a phone, where you would paste it into every fresh browser
session. So here: POST /api/login with the token once, get a signed cookie
good for ~90 days. The header still works, for scripting.

`admin_token` empty (the laptop default) means every check passes — there is
nothing else listening. On the Pi it MUST be set before the tunnel is up.

The cookie is a fixed signed sentinel, not a per-user identity: there are no
users, only "holds the token / does not". A viewer cannot forge it without the
secret, and the raw token never goes in the cookie.
"""
from __future__ import annotations

import contextlib
import hmac
import os
import secrets
from hashlib import sha256
from pathlib import Path

COOKIE = "fppctl_session"
COOKIE_MAX_AGE = 60 * 60 * 24 * 90
_SENTINEL = b"fppctl-admin-v1"


def load_or_create_secret(path: Path) -> bytes:
    """The cookie-signing key. Persisted so a restart does not log everyone
    out; lives in plugindata on the Pi so a reinstall does not either."""
    path = Path(path)
    try:
        raw = path.read_bytes().strip()
        if raw:
            return raw
    except OSError:
        pass
    key = secrets.token_hex(32).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return key


def session_value(secret: bytes) -> str:
    """The exact cookie value a logged-in browser carries."""
    return hmac.new(secret, _SENTINEL, sha256).hexdigest()


def token_matches(sent: str, expected: str) -> bool:
    """Constant-time compare for the login POST."""
    return bool(sent) and hmac.compare_digest(sent.strip(), expected)


def is_authed(*, admin_token: str, secret: bytes,
              header: str | None, cookie: str | None) -> bool:
    if not admin_token:
        return True
    if header and hmac.compare_digest(header.strip(), admin_token):
        return True
    if cookie and hmac.compare_digest(cookie.strip(), session_value(secret)):
        return True
    return False
