import hashlib
import json
import re

from conftest import action_body

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def test_allowed_request_reaches_allowed_state(client, demo_agent):
    response = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    assert response.status_code == 201
    body = response.json()
    assert re.fullmatch(r"act_[0-9a-f]{12}", body["id"])
    assert body["client_action_id"] == "test-action-0001"
    assert body["state"] == "allowed"
    assert body["decision"]["allowed"] is True
    assert body["decision"]["reason_code"] == "ok"
    assert body["decision"]["rule"] == "allow"
    assert TIMESTAMP.match(body["decision"]["evaluated_at"])
    assert body["approval"] is None and body["receipt"] is None and body["execution"] is None


def test_action_request_is_persisted_with_request_hash(client, demo_agent, db):
    sent = action_body(metadata={"invoice": "INV-4471"})
    response = client.post("/v1/actions", json=sent, headers=demo_agent["headers"])
    row = db.execute("SELECT * FROM actions WHERE id = ?", (response.json()["id"],)).fetchone()
    expected = hashlib.sha256(
        json.dumps(sent, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    assert row["request_hash"] == expected
    assert row["agent_id"] == demo_agent["id"]
    assert row["amount_cents"] == 12000
    assert row["metadata_json"] == '{"invoice":"INV-4471"}'
    assert row["reason_code"] == "ok"
    assert TIMESTAMP.match(row["created_at"]) and TIMESTAMP.match(row["decided_at"])


def test_admin_key_cannot_create_actions(client, admin):
    response = client.post("/v1/actions", json=action_body(), headers=admin)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_scope"


def test_agent_without_policy_is_denied_no_policy(client, admin):
    created = client.post("/v1/admin/agents", json={"name": "orphan", "policy_id": None}, headers=admin)
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}
    response = client.post("/v1/actions", json=action_body(), headers=headers)
    assert response.status_code == 201
    assert response.json()["decision"]["reason_code"] == "no_policy"
