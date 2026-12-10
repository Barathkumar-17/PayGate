import json
import logging

from conftest import RECEIPT_KEY_HEX, UPSTREAM_KEY, action_body

FORBIDDEN = ("pgk_live_", UPSTREAM_KEY, RECEIPT_KEY_HEX)


def _exercise_every_endpoint(client, admin, demo_agent, demo_policy):
    """Drive every route once; returns all response texts except the single agent-create one."""
    agent = demo_agent["headers"]
    texts = []

    def keep(response):
        texts.append(response.text)
        return response

    keep(client.get("/healthz"))
    keep(client.get("/v1/admin/agents", headers=admin))
    keep(client.post("/v1/admin/policies", json={"name": "x"}, headers=admin))
    keep(client.post("/v1/admin/agents", json={"name": "claude-code", "policy_id": demo_policy["id"]}, headers=admin))
    executed = keep(client.post("/v1/actions", json=action_body(), headers=agent)).json()
    keep(client.post("/v1/actions", json=action_body(), headers=agent))
    keep(client.post("/v1/actions", json=action_body(amount_cents=75000, client_action_id="secret-deny-1"), headers=agent))
    held = keep(
        client.post("/v1/actions", json=action_body(amount_cents=30000, client_action_id="secret-held-1"), headers=agent)
    ).json()
    keep(client.get("/v1/approvals", headers=admin))
    approved = keep(
        client.post(f"/v1/approvals/{held['approval']['id']}/approve", json={"decided_by": "b"}, headers=admin)
    ).json()
    keep(client.get(f"/v1/actions/{executed['id']}", headers=agent))
    keep(client.get("/v1/actions", headers=agent))
    receipt = keep(client.get(approved["receipt"]["url"], headers=agent)).json()
    keep(client.post("/v1/receipts/verify", json=receipt, headers=agent))
    keep(client.get("/mock/v1/_stats", headers=admin))
    keep(client.get(f"/mock/v1/transfers/{executed['execution']['upstream_ref']}", headers=admin))
    keep(client.post("/mock/v1/_reset", headers=admin))
    keep(client.get("/v1/admin/agents"))
    keep(client.get("/v1/admin/agents", headers={"Authorization": f"Bearer {UPSTREAM_KEY}"}))
    keep(client.get("/nowhere"))
    return texts


def test_no_key_in_any_response(client, admin, demo_agent, demo_policy):
    texts = _exercise_every_endpoint(client, admin, demo_agent, demo_policy)
    for text in texts:
        for secret in FORBIDDEN:
            assert secret not in text


def test_no_key_in_logs(client, admin, demo_agent, demo_policy, caplog):
    with caplog.at_level(logging.DEBUG):
        _exercise_every_endpoint(client, admin, demo_agent, demo_policy)
    records = [record.getMessage() for record in caplog.records]
    assert any(json.loads(m).get("event") == "action_executed" for m in records if m.startswith("{"))
    for message in records:
        for secret in FORBIDDEN + (demo_agent["api_key"],):
            assert secret not in message
