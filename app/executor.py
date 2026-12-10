"""The only module that holds the upstream credential and the only one that calls upstream.

01-architecture.md: the agent never holds, receives or can use this key. Keeping every
read of it in this file makes that boundary a single grep.
"""

import hmac
import json
import os
import socket
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from app import config

UPSTREAM_TIMEOUT_SECONDS = 10.0

_UPSTREAM_API_KEY = os.environ.get("UPSTREAM_API_KEY", "")
if not _UPSTREAM_API_KEY:
    raise config.ConfigError("environment variable UPSTREAM_API_KEY is required and is not set")


class UpstreamTimeout(Exception):
    pass


class UpstreamUnreachable(Exception):
    pass


@dataclass(frozen=True)
class UpstreamResult:
    outcome: str  # "settled", "upstream_error", "upstream_timeout" or "upstream_unreachable"
    status: int | None = None
    ref: str | None = None

    @property
    def settled(self) -> bool:
        return self.outcome == "settled"


# (method, url, headers, body, timeout) -> (status, body bytes). Replaced in tests so the
# mock is reached through the in-process test client instead of the network.
Transport = Callable[[str, str, dict[str, str], bytes, float], tuple[int, bytes]]


def urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes, timeout: float
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (TimeoutError, socket.timeout) as exc:
        raise UpstreamTimeout() from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise UpstreamTimeout() from exc
        raise UpstreamUnreachable() from exc


transport: Transport = urllib_transport


def is_upstream_key(candidate: str) -> bool:
    """Lets the mock upstream check credentials without reading the key itself."""
    return hmac.compare_digest(candidate.encode("utf-8"), _UPSTREAM_API_KEY.encode("utf-8"))


def execute(action: sqlite3.Row) -> UpstreamResult:
    """Make exactly one upstream call for an action row. Never retries."""
    method, _, path = action["endpoint"].partition(" ")
    payload = {
        "amount_cents": action["amount_cents"],
        "currency": action["currency"],
        "payee": action["payee"],
        "reference": action["id"],
    }
    headers = {
        "Content-Type": "application/json",
        "X-Upstream-Key": _UPSTREAM_API_KEY,
        # The upstream's own double-payment guard: a resend of this action is a replay there too.
        "Idempotency-Key": action["id"],
    }
    try:
        status, raw = transport(
            method,
            config.UPSTREAM_BASE_URL.rstrip("/") + path,
            headers,
            json.dumps(payload).encode("utf-8"),
            UPSTREAM_TIMEOUT_SECONDS,
        )
    except UpstreamTimeout:
        return UpstreamResult("upstream_timeout")
    except UpstreamUnreachable:
        return UpstreamResult("upstream_unreachable")

    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if (
        status == 201
        and isinstance(body, dict)
        and body.get("status") == "settled"
        and isinstance(body.get("transfer_id"), str)
    ):
        return UpstreamResult("settled", status, body["transfer_id"])
    return UpstreamResult("upstream_error", status)
