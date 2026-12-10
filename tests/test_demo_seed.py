import hashlib
import importlib
import json
import re
import sys

from conftest import UPSTREAM_KEY, mock_stats


def _seed_module():
    # demo.seed binds app.config at import; re-import it so it sees this test's database.
    sys.modules.pop("demo.seed", None)
    return importlib.import_module("demo.seed")


def test_seed_creates_demo_policy_and_agent(client, db, capsys):
    seed = _seed_module()
    assert seed.main() == 0
    out = capsys.readouterr().out
    match = re.search(r"^AGENT_KEY=(pgk_live_[0-9a-f]{32})$", out, re.MULTILINE)
    assert match, out
    key = match.group(1)

    policy = db.execute("SELECT * FROM policies WHERE name = 'demo-policy'").fetchone()
    assert policy["max_amount_cents"] == 50000
    assert policy["window_cap_cents"] == 100000
    assert policy["window_seconds"] == 86400
    assert policy["require_approval_above_cents"] == 20000
    assert policy["max_risk_tier"] == "medium"
    assert json.loads(policy["endpoint_allowlist"]) == ["POST /v1/transfers"]
    assert json.loads(policy["payee_allowlist"]) == ["acct_vendor_a", "acct_vendor_b"]

    agent = db.execute("SELECT * FROM agents WHERE name = 'claude-code'").fetchone()
    assert agent["policy_id"] == policy["id"]
    assert agent["api_key_hash"] == hashlib.sha256(key.encode("utf-8")).hexdigest()
    assert out.count(key) == 1


def test_seed_twice_fails_without_a_second_key(client, capsys):
    seed = _seed_module()
    assert seed.main() == 0
    capsys.readouterr()
    assert seed.main() != 0
    assert "pgk_live_" not in capsys.readouterr().out


def test_mock_reset_clears_calls(client, admin):
    transfer = {"amount_cents": 100, "currency": "USD", "payee": "acct_vendor_a", "reference": "r"}
    headers = {"X-Upstream-Key": UPSTREAM_KEY, "Idempotency-Key": "act_000000000001"}
    client.post("/mock/v1/transfers", json=transfer, headers=headers)
    assert mock_stats(client, admin) == {"calls": 1, "transfers": 1}

    reset = client.post("/mock/v1/_reset", headers=admin)
    assert reset.status_code == 200
    assert reset.json() == {"calls": 0, "transfers": 0}
    assert mock_stats(client, admin) == {"calls": 0, "transfers": 0}
    again = client.post("/mock/v1/transfers", json=transfer, headers=headers)
    assert again.status_code == 201
    assert mock_stats(client, admin)["calls"] == 1


def test_mock_reset_requires_admin_key(client):
    assert client.post("/mock/v1/_reset", headers={"X-Upstream-Key": UPSTREAM_KEY}).status_code == 401


DEMO_KEY = "pgk_live_" + "ab" * 16


def test_seed_with_supplied_key_stores_only_its_hash_and_never_prints_it(client, db, capsys, monkeypatch):
    monkeypatch.setenv("DEMO_AGENT_KEY", DEMO_KEY)
    assert _seed_module().main([]) == 0
    out = capsys.readouterr()
    assert DEMO_KEY not in out.out + out.err
    agent = db.execute("SELECT * FROM agents WHERE name = 'claude-code'").fetchone()
    assert agent["api_key_hash"] == hashlib.sha256(DEMO_KEY.encode("utf-8")).hexdigest()
    response = client.get("/v1/actions", headers={"Authorization": f"Bearer {DEMO_KEY}"})
    assert response.status_code == 200


def test_seed_if_empty_is_a_no_op_on_a_seeded_database(client, db, capsys, monkeypatch):
    monkeypatch.setenv("DEMO_AGENT_KEY", DEMO_KEY)
    seed = _seed_module()
    assert seed.main(["--if-empty"]) == 0
    assert seed.main(["--if-empty"]) == 0
    assert db.execute("SELECT count(*) FROM agents").fetchone()[0] == 1


def test_seed_rejects_a_malformed_supplied_key(client, monkeypatch):
    monkeypatch.setenv("DEMO_AGENT_KEY", "not-a-key")
    assert _seed_module().main([]) != 0
