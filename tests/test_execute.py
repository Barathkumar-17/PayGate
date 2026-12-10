import importlib
import json
import re
import sys

import pytest

from conftest import UPSTREAM_KEY, action_body, mock_stats

TRANSFER = {"amount_cents": 100, "currency": "USD", "payee": "acct_vendor_a", "reference": "r"}


def _allow_payee(db, payee):
    db.execute(
        "UPDATE policies SET payee_allowlist = ?",
        (json.dumps(["acct_vendor_a", "acct_vendor_b", payee]),),
    )


def _capture_transport(monkeypatch):
    executor = sys.modules["app.executor"]
    real = executor.transport
    seen = []

    def spy(method, url, headers, body, timeout):
        seen.append({"method": method, "url": url, "headers": dict(headers), "body": json.loads(body)})
        return real(method, url, headers, body, timeout)

    monkeypatch.setattr(executor, "transport", spy)
    return seen


def _replace_transport(monkeypatch, error_name):
    executor = sys.modules["app.executor"]

    def fail(*_args):
        raise getattr(executor, error_name)()

    monkeypatch.setattr(executor, "transport", fail)


def test_allowed_action_executes(client, admin, demo_agent):
    response = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    assert response.status_code == 201
    body = response.json()
    assert body["state"] == "executed"
    assert body["execution"]["upstream_status"] == 201
    assert re.fullmatch(r"tr_[0-9a-f]{12}", body["execution"]["upstream_ref"])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", body["execution"]["executed_at"])
    assert mock_stats(client, admin)["calls"] == 1


def test_execution_passes_idempotency_key_header(client, demo_agent, monkeypatch):
    seen = _capture_transport(monkeypatch)
    body = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"]).json()
    assert len(seen) == 1
    assert seen[0]["headers"]["Idempotency-Key"] == body["id"]
    assert seen[0]["method"] == "POST"
    assert seen[0]["url"] == "http://testserver/mock/v1/transfers"
    assert seen[0]["body"] == {
        "amount_cents": 12000,
        "currency": "USD",
        "payee": "acct_vendor_a",
        "reference": body["id"],
    }


def test_execution_uses_upstream_key_from_env(client, demo_agent, monkeypatch):
    seen = _capture_transport(monkeypatch)
    client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    assert seen[0]["headers"]["X-Upstream-Key"] == UPSTREAM_KEY
    assert demo_agent["api_key"] not in json.dumps(seen[0]["headers"])


def test_mock_requires_upstream_key(client, admin):
    for headers in ({}, {"X-Upstream-Key": "wrong"}):
        response = client.post("/mock/v1/transfers", json=TRANSFER, headers=headers)
        assert response.status_code == 401
        assert response.json() == {"error": {"code": "upstream_auth_required"}}
    assert mock_stats(client, admin)["calls"] == 0


def test_agent_key_cannot_call_mock(client, demo_agent):
    response = client.post("/mock/v1/transfers", json=TRANSFER, headers=demo_agent["headers"])
    assert response.status_code == 401
    assert client.get("/mock/v1/_stats", headers=demo_agent["headers"]).status_code == 401


def test_mock_replays_same_idempotency_key(client, admin):
    headers = {"X-Upstream-Key": UPSTREAM_KEY, "Idempotency-Key": "act_000000000001"}
    first = client.post("/mock/v1/transfers", json=TRANSFER, headers=headers).json()
    second = client.post("/mock/v1/transfers", json=TRANSFER, headers=headers).json()
    assert first["transfer_id"] == second["transfer_id"]
    assert mock_stats(client, admin)["calls"] == 1


def test_upstream_error_marks_failed(client, admin, demo_agent, db):
    _allow_payee(db, "acct_fail")
    response = client.post(
        "/v1/actions", json=action_body(payee="acct_fail"), headers=demo_agent["headers"]
    )
    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "upstream_error"
    row = db.execute("SELECT * FROM actions WHERE id = ?", (error["details"]["action_id"],)).fetchone()
    assert row["state"] == "failed"
    assert row["failure_reason"] == "upstream_error"
    assert row["upstream_status"] == 500
    assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
    assert mock_stats(client, admin)["calls"] == 1


def test_upstream_timeout_marks_failed(client, demo_agent, db, monkeypatch):
    _replace_transport(monkeypatch, "UpstreamTimeout")
    response = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    assert response.status_code == 502
    action_id = response.json()["error"]["details"]["action_id"]
    row = db.execute("SELECT state, failure_reason FROM actions WHERE id = ?", (action_id,)).fetchone()
    assert tuple(row) == ("failed", "upstream_timeout")


def test_upstream_unreachable_marks_failed(client, demo_agent, db, monkeypatch):
    _replace_transport(monkeypatch, "UpstreamUnreachable")
    response = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    action_id = response.json()["error"]["details"]["action_id"]
    row = db.execute("SELECT state, failure_reason FROM actions WHERE id = ?", (action_id,)).fetchone()
    assert tuple(row) == ("failed", "upstream_unreachable")


def test_failed_action_has_no_receipt(client, demo_agent, db):
    _allow_payee(db, "acct_fail")
    response = client.post(
        "/v1/actions", json=action_body(payee="acct_fail"), headers=demo_agent["headers"]
    )
    action_id = response.json()["error"]["details"]["action_id"]
    receipts = db.execute("SELECT count(*) FROM receipts WHERE action_id = ?", (action_id,))
    assert receipts.fetchone()[0] == 0
    executed_at = db.execute("SELECT executed_at FROM actions WHERE id = ?", (action_id,))
    assert executed_at.fetchone()[0] is None


def test_missing_upstream_key_fails_at_import(monkeypatch, env):
    from app import config

    monkeypatch.delenv("UPSTREAM_API_KEY")
    sys.modules.pop("app.executor", None)
    with pytest.raises(config.ConfigError, match="UPSTREAM_API_KEY"):
        importlib.import_module("app.executor")
