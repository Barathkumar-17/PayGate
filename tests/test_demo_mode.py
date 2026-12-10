import hashlib
import hmac
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ADMIN_KEY, DEMO_POLICY, _fresh_app, action_body

SHELL_PATHS = ["/ui", "/ui/policies", "/ui/agents", "/ui/actions/x", "/ui/receipts/x"]
TOKEN = hmac.new(ADMIN_KEY.encode(), b"paygate-demo-session-v1", hashlib.sha256).hexdigest()
COOKIE = {"Cookie": f"paygate_demo={TOKEN}"}


def _client(env: dict[str, str]) -> Iterator[TestClient]:
    # https base so the Secure cookie would be sent too; tests pass it explicitly regardless.
    from fastapi import FastAPI

    from tests.conftest import _in_process_transport

    app = _fresh_app()
    from app import executor, mock_upstream

    upstream_app = FastAPI()
    upstream_app.include_router(mock_upstream.router, prefix="/mock")
    executor.transport = _in_process_transport(TestClient(upstream_app))
    with TestClient(app, base_url="https://testserver") as test_client:
        yield test_client


@pytest.fixture
def demo_client(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("PAYGATE_DEMO", "1")
    yield from _client(env)


@pytest.fixture
def off_client(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.delenv("PAYGATE_DEMO", raising=False)
    yield from _client(env)


def test_demo_off_sets_no_cookie_and_ignores_cookie(off_client):
    for path in SHELL_PATHS:
        assert "paygate_demo" not in off_client.get(path).headers.get("set-cookie", "")
    assert off_client.get("/v1/admin/agents", headers=COOKIE).status_code == 401


def test_demo_on_sets_cookie_on_every_shell_page(demo_client):
    for path in SHELL_PATHS:
        response = demo_client.get(path)
        cookie = response.headers["set-cookie"]
        assert cookie.startswith(f"paygate_demo={TOKEN}")
        for attr in ("HttpOnly", "Secure", "Path=/", "Max-Age=43200"):
            assert attr in cookie
        assert "samesite=lax" in cookie.lower()


def test_cookie_alone_is_admin(demo_client):
    response = demo_client.get("/v1/admin/agents", headers=COOKIE)
    assert response.status_code == 200


def test_cookie_can_decide_approval(demo_client):
    admin = {"Authorization": f"Bearer {ADMIN_KEY}"}
    policy = demo_client.post("/v1/admin/policies", json=DEMO_POLICY, headers=admin).json()
    agent = demo_client.post(
        "/v1/admin/agents", json={"name": "a", "policy_id": policy["id"]}, headers=admin
    ).json()
    held = demo_client.post(
        "/v1/actions",
        json=action_body(amount_cents=30000),
        headers={"Authorization": f"Bearer {agent['api_key']}"},
    )
    approval_id = held.json()["approval"]["id"]
    response = demo_client.post(
        f"/v1/approvals/{approval_id}/approve", json={"decided_by": "alice"}, headers=COOKIE
    )
    assert response.status_code == 200, response.text


def test_wrong_cookie_is_401(demo_client):
    response = demo_client.get("/v1/admin/agents", headers={"Cookie": "paygate_demo=" + "0" * 64})
    assert response.status_code == 401


def test_wrong_bearer_with_right_cookie_is_401(demo_client):
    headers = {**COOKIE, "Authorization": "Bearer nope"}
    assert demo_client.get("/v1/admin/agents", headers=headers).status_code == 401


def test_raw_admin_key_never_leaks(demo_client):
    for path in [*SHELL_PATHS, "/v1/admin/agents"]:
        response = demo_client.get(path, headers=COOKIE)
        assert ADMIN_KEY not in response.text
        assert ADMIN_KEY not in str(response.headers)


def test_agent_key_path_unaffected(demo_client):
    admin = {"Authorization": f"Bearer {ADMIN_KEY}"}
    policy = demo_client.post("/v1/admin/policies", json=DEMO_POLICY, headers=admin).json()
    agent = demo_client.post(
        "/v1/admin/agents", json={"name": "a", "policy_id": policy["id"]}, headers=admin
    ).json()
    agent_headers = {"Authorization": f"Bearer {agent['api_key']}"}
    ok = demo_client.post("/v1/actions", json=action_body(), headers=agent_headers)
    assert ok.status_code in (200, 201), ok.text
    # An agent key stays an agent: admin routes remain forbidden even with the cookie present.
    assert demo_client.get("/v1/admin/agents", headers={**COOKIE, **agent_headers}).status_code == 403


def test_demo_cookie_reads_mock_stats_only_in_demo_mode(demo_client):
    from app.main import DEMO_COOKIE, demo_token

    headers = {"Cookie": f"{DEMO_COOKIE}={demo_token()}"}
    assert demo_client.get("/mock/v1/_stats", headers=headers).status_code == 200
    bad = {"Cookie": f"{DEMO_COOKIE}=forged"}
    assert demo_client.get("/mock/v1/_stats", headers=bad).status_code == 401
