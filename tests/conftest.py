import importlib
import sqlite3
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


def _in_process_transport(upstream: TestClient):
    def send(method: str, url: str, headers: dict, body: bytes, timeout: float):
        assert url.startswith("http://testserver/"), url
        response = upstream.request(method, url, headers=headers, content=body)
        return response.status_code, response.content

    return send


@pytest.fixture
def client(env: dict[str, str]) -> Iterator[TestClient]:
    app = _fresh_app()
    # The executor reaches the mock through a second in-process client: no socket, no network.
    from fastapi import FastAPI

    from app import executor, mock_upstream

    upstream_app = FastAPI()
    upstream_app.include_router(mock_upstream.router, prefix="/mock")
    executor.transport = _in_process_transport(TestClient(upstream_app))
    with TestClient(app) as test_client:
        yield test_client


DEMO_POLICY = {
    "name": "demo-policy",
    "currency": "USD",
    "max_amount_cents": 50000,
    "window_cap_cents": 100000,
    "window_seconds": 86400,
    "require_approval_above_cents": 20000,
    "max_risk_tier": "medium",
    "endpoint_allowlist": ["POST /v1/transfers"],
    "payee_allowlist": ["acct_vendor_a", "acct_vendor_b"],
}


@pytest.fixture
def admin() -> dict[str, str]:
    return {"Authorization": f"Bearer {ADMIN_KEY}"}


@pytest.fixture
def db(env: dict[str, str]) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(env["PAYGATE_DB_PATH"], isolation_level=None)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture
def demo_policy(client: TestClient, admin: dict[str, str]) -> dict:
    response = client.post("/v1/admin/policies", json=DEMO_POLICY, headers=admin)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def demo_agent(client: TestClient, admin: dict[str, str], demo_policy: dict) -> dict:
    response = client.post(
        "/v1/admin/agents", json={"name": "claude-code", "policy_id": demo_policy["id"]}, headers=admin
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return {
        "id": body["id"],
        "api_key": body["api_key"],
        "headers": {"Authorization": f"Bearer {body['api_key']}"},
    }


def action_body(**overrides: object) -> dict:
    body: dict = {
        "client_action_id": "test-action-0001",
        "endpoint": "POST /v1/transfers",
        "payee": "acct_vendor_a",
        "amount_cents": 12000,
        "currency": "USD",
        "risk_tier": "low",
    }
    body.update(overrides)
    return body


def mock_stats(client: TestClient, admin: dict[str, str]) -> dict:
    response = client.get("/mock/v1/_stats", headers=admin)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def ttl_one(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Request before `client` so the app is imported with a one second approval window."""
    monkeypatch.setenv("APPROVAL_TTL_SECONDS", "1")
