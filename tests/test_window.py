from datetime import datetime, timedelta, timezone

from conftest import action_body


def _post(client, agent, client_action_id, **overrides):
    body = action_body(client_action_id=client_action_id, **overrides)
    return client.post("/v1/actions", json=body, headers=agent["headers"])


def test_window_cap_denies_when_reserved_total_exceeds_cap(client, demo_agent):
    first = _post(client, demo_agent, "window-0001", amount_cents=40000)
    second = _post(client, demo_agent, "window-0002", amount_cents=40000)
    third = _post(client, demo_agent, "window-0003", amount_cents=30000)
    assert first.json()["state"] == "awaiting_approval"
    assert second.json()["state"] == "awaiting_approval"
    assert third.json()["state"] == "denied"
    assert third.json()["decision"]["reason_code"] == "window_cap_exceeded"
    assert third.json()["decision"]["message"] == (
        "amount_cents 30000 plus reserved 80000 exceeds policy window_cap_cents 100000 over 86400s"
    )


def test_failed_action_still_reserves(client, demo_agent, db):
    db.execute(
        "UPDATE policies SET window_cap_cents = 20000, payee_allowlist = ?",
        ('["acct_vendor_a", "acct_fail"]',),
    )
    failed = _post(client, demo_agent, "window-fail-1", payee="acct_fail", amount_cents=12000)
    assert failed.status_code == 502
    next_one = _post(client, demo_agent, "window-fail-2", amount_cents=12000)
    assert next_one.json()["decision"]["reason_code"] == "window_cap_exceeded"


def test_denied_action_does_not_reserve(client, demo_agent, db):
    db.execute("UPDATE policies SET window_cap_cents = 20000")
    denied = _post(client, demo_agent, "window-deny-1", payee="acct_vendor_c", amount_cents=15000)
    assert denied.json()["decision"]["reason_code"] == "payee_not_allowed"
    allowed = _post(client, demo_agent, "window-deny-2", amount_cents=15000)
    assert allowed.json()["state"] == "executed"


def test_window_lands_exactly_on_cap_is_allowed(client, demo_agent):
    _post(client, demo_agent, "window-cap-1", amount_cents=40000)
    _post(client, demo_agent, "window-cap-2", amount_cents=40000)
    exact = _post(client, demo_agent, "window-cap-3", amount_cents=20000)
    assert exact.json()["decision"]["allowed"] is True
    assert exact.json()["state"] == "awaiting_approval"


def test_window_excludes_actions_older_than_window_seconds(client, demo_agent, db):
    db.execute("UPDATE policies SET window_seconds = 60, window_cap_cents = 20000")
    old = _post(client, demo_agent, "window-old-1", amount_cents=15000)
    assert old.json()["state"] == "executed"
    backdated = (datetime.now(timezone.utc) - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("UPDATE actions SET created_at = ? WHERE id = ?", (backdated, old.json()["id"]))
    fresh = _post(client, demo_agent, "window-old-2", amount_cents=15000)
    assert fresh.json()["state"] == "executed"
