import copy
import importlib
import sys

from fastapi.testclient import TestClient

from conftest import RECEIPT_KEY_HEX, _fresh_app, action_body


def _approved_receipt(client, admin, agent, client_action_id="verify-0001"):
    held = client.post(
        "/v1/actions",
        json=action_body(client_action_id=client_action_id, amount_cents=30000),
        headers=agent["headers"],
    ).json()
    approved = client.post(
        f"/v1/approvals/{held['approval']['id']}/approve",
        json={"decided_by": "barath"},
        headers=admin,
    ).json()
    assert approved["state"] == "executed"
    response = client.get(approved["receipt"]["url"], headers=agent["headers"])
    assert response.status_code == 200
    return approved, response


def _verify(client, headers, envelope):
    response = client.post("/v1/receipts/verify", json={"receipt": envelope}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_get_receipt_returns_stored_envelope_unchanged(client, admin, demo_agent, db):
    approved, response = _approved_receipt(client, admin, demo_agent)
    row = db.execute("SELECT * FROM receipts").fetchone()
    envelope = response.json()["receipt"]
    assert envelope["key_id"] == row["key_id"]
    assert envelope["signature"] == row["signature"]
    assert row["payload_json"].encode("utf-8") in response.content


def test_receipt_verifies_and_tampered_receipt_fails(client, admin, demo_agent):
    approved, response = _approved_receipt(client, admin, demo_agent)
    envelope = response.json()["receipt"]

    valid = _verify(client, demo_agent["headers"], envelope)
    assert valid["valid"] is True
    assert valid["reason"] == "ok"
    assert valid["action_id"] == approved["id"]
    assert valid["receipt_id"] == approved["receipt"]["id"]

    tampered = copy.deepcopy(envelope)
    tampered["payload"]["amount_cents"] = 30001
    result = _verify(client, demo_agent["headers"], tampered)
    assert result["valid"] is False
    assert result["reason"] == "signature_mismatch"
    assert result["field"] == "payload.amount_cents"

    zeroed = copy.deepcopy(envelope)
    zeroed["signature"] = "0" * 64
    result = _verify(client, demo_agent["headers"], zeroed)
    assert result["valid"] is False
    assert result["reason"] == "signature_mismatch"


def test_receipt_verifies(client, admin, demo_agent):
    _, response = _approved_receipt(client, admin, demo_agent)
    assert _verify(client, admin, response.json()["receipt"])["valid"] is True


def test_tampered_receipt_fails(client, admin, demo_agent):
    _, response = _approved_receipt(client, admin, demo_agent)
    envelope = response.json()["receipt"]
    envelope["payload"]["payee"] = "acct_vendor_z"
    result = _verify(client, admin, envelope)
    assert (result["valid"], result["reason"], result["field"]) == (
        False,
        "signature_mismatch",
        "payload.payee",
    )


def test_unknown_key_id(client, admin, demo_agent):
    _, response = _approved_receipt(client, admin, demo_agent)
    envelope = response.json()["receipt"]
    envelope["key_id"] = "k404"
    assert _verify(client, admin, envelope) == {"valid": False, "reason": "unknown_key_id"}


def test_missing_field(client, admin, demo_agent):
    _, response = _approved_receipt(client, admin, demo_agent)
    envelope = response.json()["receipt"]
    del envelope["payload"]["payee"]
    assert _verify(client, admin, envelope) == {
        "valid": False,
        "reason": "field_missing",
        "field": "payee",
    }


def test_malformed_envelope(client, admin):
    for envelope in ({"key_id": "k1", "signature": "x"}, {"payload": [], "key_id": "k1", "signature": "x"}):
        assert _verify(client, admin, envelope) == {"valid": False, "reason": "malformed"}


def test_verify_body_without_receipt_object_is_400(client, admin):
    for body in ({"envelope": {}}, {"receipt": "x"}, []):
        response = client.post("/v1/receipts/verify", json=body, headers=admin)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_request"


def test_verify_does_not_need_the_receipt_in_db(client, admin, demo_agent, db):
    _, response = _approved_receipt(client, admin, demo_agent)
    envelope = response.json()["receipt"]
    db.execute("PRAGMA foreign_keys = OFF")
    db.execute("DELETE FROM receipts")
    result = _verify(client, admin, envelope)
    assert result["valid"] is True


def test_other_agent_cannot_read_receipt(client, admin, demo_agent, demo_policy):
    approved, _ = _approved_receipt(client, admin, demo_agent)
    other = client.post(
        "/v1/admin/agents", json={"name": "other", "policy_id": demo_policy["id"]}, headers=admin
    ).json()
    response = client.get(
        approved["receipt"]["url"], headers={"Authorization": f"Bearer {other['api_key']}"}
    )
    assert response.status_code == 404
    assert client.get(approved["receipt"]["url"], headers=admin).status_code == 200


def test_key_rotation_still_verifies_old_receipt(client, admin, demo_agent, monkeypatch):
    _, response = _approved_receipt(client, admin, demo_agent)
    old_envelope = response.json()["receipt"]

    monkeypatch.setenv(
        "PAYGATE_RECEIPT_KEYS", '{"k1":"' + RECEIPT_KEY_HEX + '","k2":"' + "4a" * 32 + '"}'
    )
    monkeypatch.setenv("PAYGATE_RECEIPT_KEY_ID", "k2")
    with TestClient(_fresh_app()) as restarted:
        assert importlib.import_module("app.receipts").ACTIVE_KEY_ID == "k2"
        result = restarted.post("/v1/receipts/verify", json={"receipt": old_envelope}, headers=admin)
        assert result.json()["valid"] is True
    assert "app.receipts" in sys.modules
