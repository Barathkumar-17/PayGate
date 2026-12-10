import hashlib
import hmac
import json

from conftest import RECEIPT_KEY_HEX, action_body

PAYLOAD_FIELDS = {
    "receipt_version",
    "receipt_id",
    "action_id",
    "client_action_id",
    "agent_id",
    "agent_name",
    "policy_id",
    "endpoint",
    "payee",
    "amount_cents",
    "currency",
    "risk_tier",
    "policy_reason_code",
    "approved_by",
    "approved_at",
    "upstream_status",
    "upstream_ref",
    "executed_at",
    "issued_at",
    "prev_receipt_hash",
}


def _execute(client, agent, client_action_id, **overrides):
    body = action_body(client_action_id=client_action_id, **overrides)
    response = client.post("/v1/actions", json=body, headers=agent["headers"])
    assert response.json()["state"] in ("executed", "awaiting_approval"), response.text
    return response.json()


def _receipt_row(db, action_id):
    return db.execute("SELECT * FROM receipts WHERE action_id = ?", (action_id,)).fetchone()


def test_execution_writes_receipt(client, demo_agent, db):
    body = _execute(client, demo_agent, "receipt-0001")
    rows = db.execute("SELECT * FROM receipts WHERE action_id = ?", (body["id"],)).fetchall()
    assert len(rows) == 1
    assert body["receipt"] == {"id": rows[0]["id"], "url": f"/v1/receipts/{rows[0]['id']}"}
    assert rows[0]["agent_id"] == demo_agent["id"]
    assert rows[0]["key_id"] == "k1"


def test_receipt_payload_has_all_fields(client, demo_agent, db):
    body = _execute(client, demo_agent, "receipt-0002")
    payload = json.loads(_receipt_row(db, body["id"])["payload_json"])
    assert set(payload) == PAYLOAD_FIELDS
    assert payload["receipt_version"] == "1"
    assert payload["amount_cents"] == 12000 and isinstance(payload["amount_cents"], int)
    assert payload["policy_reason_code"] == "ok"
    assert payload["approved_by"] is None and payload["approved_at"] is None
    assert payload["agent_name"] == "claude-code"
    assert payload["client_action_id"] == "receipt-0002"
    assert payload["upstream_ref"] == body["execution"]["upstream_ref"]
    assert payload["executed_at"] == payload["issued_at"] == body["execution"]["executed_at"]


def test_receipt_signature_verifies_with_active_key(client, demo_agent, db):
    body = _execute(client, demo_agent, "receipt-0003")
    row = _receipt_row(db, body["id"])
    expected = hmac.new(
        bytes.fromhex(RECEIPT_KEY_HEX), row["payload_json"].encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert row["signature"] == expected


def test_receipt_bytes_are_stable(client, demo_agent, db):
    body = _execute(client, demo_agent, "receipt-0004")
    payload_json = _receipt_row(db, body["id"])["payload_json"]
    reserialised = json.dumps(
        json.loads(payload_json), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    assert reserialised == payload_json


def test_prev_receipt_hash_chains(client, demo_agent, db):
    first = _execute(client, demo_agent, "receipt-chain-1")
    second = _execute(client, demo_agent, "receipt-chain-2")
    first_row = _receipt_row(db, first["id"])
    second_row = _receipt_row(db, second["id"])
    assert first_row["prev_receipt_hash"] is None
    assert json.loads(first_row["payload_json"])["prev_receipt_hash"] is None
    expected = hashlib.sha256(first_row["payload_json"].encode("utf-8")).hexdigest()
    assert second_row["prev_receipt_hash"] == expected
    assert json.loads(second_row["payload_json"])["prev_receipt_hash"] == expected


def test_approved_receipt_names_the_approver(client, admin, demo_agent, db):
    held = _execute(client, demo_agent, "receipt-approve-1", amount_cents=30000)
    approved = client.post(
        f"/v1/approvals/{held['approval']['id']}/approve",
        json={"decided_by": "barath"},
        headers=admin,
    ).json()
    assert approved["receipt"]["id"].startswith("rcp_")
    payload = json.loads(_receipt_row(db, held["id"])["payload_json"])
    approval = db.execute("SELECT decided_at FROM approvals").fetchone()
    assert payload["approved_by"] == "barath"
    assert payload["approved_at"] == approval["decided_at"]
    assert payload["policy_reason_code"] == "requires_approval"


def test_two_receipts_never_share_an_action(client, demo_agent, db):
    for index in range(3):
        _execute(client, demo_agent, f"receipt-unique-{index}")
    counts = db.execute("SELECT action_id, count(*) FROM receipts GROUP BY action_id").fetchall()
    assert len(counts) == 3
    assert all(row[1] == 1 for row in counts)


def test_no_receipt_without_execution(client, admin, demo_agent, db):
    client.post("/v1/actions", json=action_body(amount_cents=75000), headers=demo_agent["headers"])
    _execute(client, demo_agent, "receipt-held-1", amount_cents=30000)
    assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0


def _import_receipts():
    import importlib
    import sys

    for name in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
        del sys.modules[name]
    return importlib.import_module("app.receipts")


def test_unknown_active_key_id_fails_startup(env, monkeypatch):
    import pytest

    monkeypatch.setenv("PAYGATE_RECEIPT_KEY_ID", "k9")
    with pytest.raises(Exception, match="k9"):
        _import_receipts()


def test_dev_mode_generates_and_reuses_key_file(env, monkeypatch, tmp_path):
    monkeypatch.delenv("PAYGATE_RECEIPT_KEYS")
    monkeypatch.chdir(tmp_path)
    _import_receipts()
    key_file = tmp_path / "data" / "dev_receipt.key"
    first = json.loads(key_file.read_text())
    assert list(first) == ["k1"] and len(first["k1"]) == 64
    _import_receipts()
    assert json.loads(key_file.read_text()) == first
