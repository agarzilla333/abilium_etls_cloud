"""Shopify offline-token storage format and refresh.

Custom apps created on or after 2026-12-01 must use *expiring* offline tokens: a
~1 hour access token plus a ~90 day refresh token that rotates on every refresh.
Older apps keep their permanent tokens. Both live in the client's token secret:

  * permanent token  -> the raw token string (original format)
  * expiring token   -> JSON {"access_token", "refresh_token", "expires_at"}

The monthly run refreshes well inside the 90 day window. If a refresh token does
lapse, re-run /oauth/install?client=<key>.
"""
from __future__ import annotations

import json
import time
from typing import Optional

import requests

# Refresh early so a token can't lapse partway through a report.
EXPIRY_MARGIN_S = 300


class TokenRefreshError(RuntimeError):
    pass


def encode(grant: dict, now: Optional[float] = None) -> str:
    """Turn a Shopify token response into the string stored in the secret."""
    token = grant.get("access_token")
    if not token:
        raise RuntimeError(f"no access_token in token response (fields: {sorted(grant)})")
    if not grant.get("refresh_token"):
        return token
    now = time.time() if now is None else now
    return json.dumps({
        "access_token": token,
        "refresh_token": grant["refresh_token"],
        "expires_at": int(now + int(grant.get("expires_in") or 3600)),
    })


def decode(stored: str) -> dict:
    stored = stored.strip()
    if stored.startswith("{"):
        return json.loads(stored)
    return {"access_token": stored}


def needs_refresh(bundle: dict, now: Optional[float] = None) -> bool:
    if not bundle.get("refresh_token"):
        return False  # permanent token
    now = time.time() if now is None else now
    return now >= bundle["expires_at"] - EXPIRY_MARGIN_S


def refresh(domain: str, client_id: str, client_secret: str, refresh_token: str) -> dict:
    resp = requests.post(
        f"https://{domain}/admin/oauth/access_token",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        timeout=30,
    )
    if not resp.ok:
        raise TokenRefreshError(f"{domain}: token refresh failed (HTTP {resp.status_code}): {resp.text[:300]}")
    return resp.json()
