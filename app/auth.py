"""API key hashing, 3-scope authorization, and admin session token helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Iterable

VALID_SCOPES = frozenset({"jobs:read", "jobs:write", "profiles:write"})


def generate_api_key() -> tuple[str, str, str]:
    """Return (raw_key, prefix, sha256_hex_hash). Raw key is shown only once."""
    token = secrets.token_urlsafe(32)
    raw = f"sfl_{token}"
    prefix = raw[:12]
    return raw, prefix, hash_api_key(raw)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def verify_api_key(raw_key: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(raw_key), stored_hash)


def has_scope(granted_scopes: Iterable[str], required_scope: str) -> bool:
    return required_scope in set(granted_scopes)


def create_session_token(secret: str, ttl_seconds: int = 86400 * 7) -> str:
    expires = int(time.time()) + ttl_seconds
    payload = f"admin:{expires}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(payload).decode("ascii") + "." + base64.urlsafe_b64encode(sig).decode("ascii")


def verify_session_token(token: str | None, secret: str) -> bool:
    if not token or "." not in token:
        return False
    b64_payload, b64_sig = token.split(".", 1)
    try:
        payload = base64.urlsafe_b64decode(b64_payload.encode("ascii"))
        sig = base64.urlsafe_b64decode(b64_sig.encode("ascii"))
    except Exception:
        return False
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        role, expires_str = payload.decode("utf-8").split(":", 1)
        return role == "admin" and int(expires_str) > int(time.time())
    except Exception:
        return False
