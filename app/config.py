"""Process configuration, read once from the environment at import.

The upstream credential is deliberately absent: app/executor.py is the only
module allowed to read it, so the boundary stays greppable.
"""

import os


class ConfigError(RuntimeError):
    pass


def _required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ConfigError(f"environment variable {name} is required and is not set")
    return value


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"environment variable {name} must be an integer, got {raw!r}") from None


ADMIN_KEY: str = _required("PAYGATE_ADMIN_KEY")
# Demo mode lets the console open without typing a key; see SECURITY.md. Off unless set to "1".
DEMO_MODE: bool = os.environ.get("PAYGATE_DEMO") == "1"
DB_PATH: str = os.environ.get("PAYGATE_DB_PATH") or "data/paygate.db"
UPSTREAM_BASE_URL: str = os.environ.get("UPSTREAM_BASE_URL") or "http://127.0.0.1:8000/mock"
APPROVAL_TTL_SECONDS: int = _int("APPROVAL_TTL_SECONDS", 900)
# Under 60 seconds is for tests only; the range check still allows it so tests can expire fast.
if not 1 <= APPROVAL_TTL_SECONDS <= 86400:
    raise ConfigError(
        f"environment variable APPROVAL_TTL_SECONDS must be between 1 and 86400, "
        f"got {APPROVAL_TTL_SECONDS}"
    )
RECEIPT_KEYS_JSON: str | None = os.environ.get("PAYGATE_RECEIPT_KEYS") or None
RECEIPT_KEY_ID: str = os.environ.get("PAYGATE_RECEIPT_KEY_ID") or "k1"
