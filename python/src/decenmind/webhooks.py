"""Webhooks: is this body really the API's?"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional

from .errors import DecenMindError

#: The header that carries ``t=<unix seconds>,v1=<hex>``.
SIGNATURE_HEADER = "DecenMind-Webhook-Signature"


def verify_webhook(body: bytes, signature: Optional[str], secret: str, *, tolerance: float = 300, now: Optional[float] = None) -> Dict[str, Any]:
    """The event of a webhook, or ``DecenMindError`` (``E_SIGNATURE``) when it is not signed with ``secret`` or is older
    than ``tolerance`` seconds. ``body`` is the request's bytes as they came, before any JSON parsing. A delivery may
    come more than once: keep the ids (the event's ``id``) you have handled."""
    if not secret:
        raise DecenMindError("E_INVALID", "a webhook secret is needed")
    stamp, given = "", []
    for part in (signature or "").split(","):
        k, _, v = part.strip().partition("=")
        if k == "t":
            stamp = v
        elif k == "v1":
            given.append(v)
    if not (stamp.isascii() and stamp.isdigit()) or not given:
        raise DecenMindError("E_SIGNATURE", f"no {SIGNATURE_HEADER} of the form t=...,v1=...")
    want = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest().encode()
    if not any(hmac.compare_digest(want, g.encode()) for g in given):
        raise DecenMindError("E_SIGNATURE", "the signature is not this secret's")
    if abs((time.time() if now is None else now) - int(stamp)) > tolerance:
        raise DecenMindError("E_SIGNATURE", f"signed more than {tolerance:g} s from now")
    try:
        event = json.loads(body)
    except ValueError as e:
        raise DecenMindError("E_PROTOCOL", "the webhook's body is not JSON") from e
    if not isinstance(event, dict):
        raise DecenMindError("E_PROTOCOL", "the webhook's body is not an object")
    return event
