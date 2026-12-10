import importlib
import sys
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

ADMIN_KEY = "test-admin-key"
UPSTREAM_KEY = "test-upstream-key"
RECEIPT_KEY_HEX = "3f" * 32


def _fresh_app():
    # Configuration is read at import, so every test re-imports the app under its own env.
    for name in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
        del sys.modules[name]
    return importlib.import_module("app.main").app


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> dict[str, str]:
    values = {
        "PAYGATE_ADMIN_KEY": ADMIN_KEY,
        "UPSTREAM_API_KEY": UPSTREAM_KEY,
        "UPSTREAM_BASE_URL": "http://testserver/mock",
        "PAYGATE_DB_PATH": str(tmp_path / "paygate.db"),
        "PAYGATE_RECEIPT_KEYS": '{"k1":"' + RECEIPT_KEY_HEX + '"}',
        "PAYGATE_RECEIPT_KEY_ID": "k1",
        "APPROVAL_TTL_SECONDS": "900",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


@pytest.fixture
def client(env: dict[str, str]) -> Iterator[TestClient]:
    with TestClient(_fresh_app()) as test_client:
        yield test_client
