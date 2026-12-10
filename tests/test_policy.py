import os
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from app.policy import ActionRequest, Policy, evaluate

NOW = datetime(2026, 12, 10, 14, 5, tzinfo=timezone.utc)

DEMO = Policy(
    id="pol_000000000001",
    currency="USD",
    max_amount_cents=50000,
    window_cap_cents=100000,
    window_seconds=86400,
    require_approval_above_cents=20000,
    max_risk_tier="medium",
    endpoint_allowlist=("POST /v1/transfers",),
    payee_allowlist=("acct_vendor_a", "acct_vendor_b"),
    enabled=True,
)
HIGH_CEILING = replace(DEMO, max_risk_tier="high")


def request(**overrides: object) -> ActionRequest:
    fields: dict = {
        "endpoint": "POST /v1/transfers",
        "payee": "acct_vendor_a",
        "amount_cents": 12000,
        "currency": "USD",
        "risk_tier": "low",
    }
    fields.update(overrides)
    return ActionRequest(**fields)


# One row per line of the unit test table in 04-policy.md.
TABLE = [
    (DEMO, 12000, "acct_vendor_a", "low", "POST /v1/transfers", 0, "allow", "ok", "allow"),
    (DEMO, 50000, "acct_vendor_a", "low", "POST /v1/transfers", 0, "allow_with_approval", "requires_approval", "require_approval_threshold"),
    (DEMO, 50001, "acct_vendor_a", "low", "POST /v1/transfers", 0, "deny", "amount_cap_exceeded", "per_action_cap"),
    (DEMO, 12000, "acct_vendor_c", "low", "POST /v1/transfers", 0, "deny", "payee_not_allowed", "payee_allowlist"),
    (DEMO, 12000, "acct_vendor_a", "low", "POST /v1/payouts", 0, "deny", "endpoint_not_allowed", "endpoint_allowlist"),
    (DEMO, 12000, "acct_vendor_a", "low", "POST /v1/transfers", 95000, "deny", "window_cap_exceeded", "rolling_window_cap"),
    (DEMO, 5000, "acct_vendor_a", "low", "POST /v1/transfers", 95000, "allow", "ok", "allow"),
    (DEMO, 20000, "acct_vendor_a", "low", "POST /v1/transfers", 0, "allow_with_approval", "requires_approval", "require_approval_threshold"),
    (DEMO, 30000, "acct_vendor_a", "high", "POST /v1/transfers", 0, "deny", "risk_tier_blocked", "risk_tier_ceiling"),
    (HIGH_CEILING, 30000, "acct_vendor_a", "high", "POST /v1/transfers", 0, "allow_with_approval", "requires_approval", "require_approval_threshold"),
    (DEMO, 75000, "acct_vendor_a", "low", "POST /v1/transfers", 40000, "deny", "amount_cap_exceeded", "per_action_cap"),
    (DEMO, 60000, "acct_vendor_c", "low", "POST /v1/transfers", 0, "deny", "payee_not_allowed", "payee_allowlist"),
]


@pytest.mark.parametrize(
    "policy, amount, payee, risk, endpoint, reserved, outcome, reason_code, rule", TABLE
)
def test_policy_table(policy, amount, payee, risk, endpoint, reserved, outcome, reason_code, rule):
    decision = evaluate(
        policy,
        request(amount_cents=amount, payee=payee, risk_tier=risk, endpoint=endpoint),
        reserved,
        NOW,
    )
    assert (decision.outcome, decision.reason_code, decision.rule) == (outcome, reason_code, rule)


def test_payee_exact_match_is_case_sensitive():
    decision = evaluate(DEMO, request(payee="ACCT_VENDOR_A"), 0, NOW)
    assert decision.reason_code == "payee_not_allowed"


def test_payee_prefix_entry_matches():
    policy = replace(DEMO, payee_allowlist=("prefix:acct_vendor_",))
    assert evaluate(policy, request(payee="acct_vendor_c"), 0, NOW).outcome == "allow"


def test_payee_prefix_entry_does_not_match_bare_prefix():
    policy = replace(DEMO, payee_allowlist=("prefix:acct_vendor_",))
    assert evaluate(policy, request(payee="acct_vendor_"), 0, NOW).reason_code == "payee_not_allowed"


def test_empty_payee_allowlist_denies_everything():
    policy = replace(DEMO, payee_allowlist=())
    assert evaluate(policy, request(), 0, NOW).reason_code == "payee_not_allowed"


def test_amount_equal_to_cap_passes_the_cap_rule():
    policy = replace(DEMO, require_approval_above_cents=60000)
    decision = evaluate(policy, request(amount_cents=50000), 0, NOW)
    assert decision.outcome == "allow"


def test_amount_equal_to_threshold_needs_approval():
    decision = evaluate(DEMO, request(amount_cents=20000), 0, NOW)
    assert decision.outcome == "allow_with_approval"
    assert decision.reasons == ("requires_approval",)


def test_threshold_zero_needs_approval_for_every_amount():
    policy = replace(DEMO, require_approval_above_cents=0)
    decision = evaluate(policy, request(amount_cents=1), 0, NOW)
    assert decision.outcome == "allow_with_approval"


def test_deny_beats_approval_request():
    decision = evaluate(DEMO, request(amount_cents=30000), 80000, NOW)
    assert (decision.outcome, decision.reason_code) == ("deny", "window_cap_exceeded")


def test_lowest_numbered_deny_wins():
    decision = evaluate(DEMO, request(amount_cents=60000, payee="acct_vendor_c"), 0, NOW)
    assert decision.reason_code == "payee_not_allowed"


def test_high_risk_needs_approval_when_ceiling_is_high():
    decision = evaluate(HIGH_CEILING, request(amount_cents=100, risk_tier="high"), 0, NOW)
    assert (decision.outcome, decision.reason_code) == ("allow_with_approval", "high_risk_tier")
    both = evaluate(HIGH_CEILING, request(amount_cents=30000, risk_tier="high"), 0, NOW)
    assert both.reasons == ("requires_approval", "high_risk_tier")


def test_high_risk_is_denied_when_ceiling_is_medium():
    decision = evaluate(DEMO, request(risk_tier="high"), 0, NOW)
    assert decision.reason_code == "risk_tier_blocked"
    assert decision.message == "risk tier high exceeds policy max_risk_tier medium"


def test_policy_is_pure_no_io(tmp_path, monkeypatch):
    db_path = tmp_path / "untouched.db"
    db_path.write_bytes(b"")
    monkeypatch.setenv("PAYGATE_DB_PATH", str(db_path))
    before = os.stat(db_path).st_mtime_ns
    first = evaluate(DEMO, request(), 0, NOW)
    second = evaluate(DEMO, request(), 0, NOW)
    assert first == second
    assert os.stat(db_path).st_mtime_ns == before


def test_no_policy_denies():
    assert evaluate(None, request(), 0, NOW).reason_code == "no_policy"
    disabled = evaluate(replace(DEMO, enabled=False), request(), 0, NOW)
    assert (disabled.reason_code, disabled.rule, disabled.message) == (
        "no_policy",
        "policy_present",
        "agent has no active policy",
    )


def test_deny_messages_follow_the_templates():
    cases = [
        (request(currency="EUR"), 0, "currency EUR is not supported by policy pol_000000000001"),
        (request(endpoint="POST /v1/payouts"), 0, "endpoint POST /v1/payouts is not in the policy endpoint allowlist"),
        (request(payee="acct_x"), 0, "payee acct_x is not in the policy payee allowlist"),
        (request(amount_cents=75000), 0, "amount_cents 75000 exceeds policy max_amount_cents 50000"),
        (request(amount_cents=12000), 95000, "amount_cents 12000 plus reserved 95000 exceeds policy window_cap_cents 100000 over 86400s"),
    ]
    for req, reserved, message in cases:
        assert evaluate(DEMO, req, reserved, NOW).message == message
