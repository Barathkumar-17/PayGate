"""Pure policy decision, implementing 04-policy.md.

No database, no clock, no HTTP: everything the decision depends on is passed in,
so the same inputs always produce the same Decision.
"""

from dataclasses import dataclass
from datetime import datetime

RISK_RANK = {"low": 0, "medium": 1, "high": 2}


@dataclass(frozen=True)
class Policy:
    id: str
    currency: str
    max_amount_cents: int
    window_cap_cents: int
    window_seconds: int
    require_approval_above_cents: int
    max_risk_tier: str
    endpoint_allowlist: tuple[str, ...]
    payee_allowlist: tuple[str, ...]
    enabled: bool


@dataclass(frozen=True)
class ActionRequest:
    endpoint: str
    payee: str
    amount_cents: int
    currency: str
    risk_tier: str


@dataclass(frozen=True)
class Decision:
    outcome: str  # "allow", "deny" or "allow_with_approval"
    reason_code: str
    rule: str
    message: str
    reasons: tuple[str, ...] = ()


def payee_allowed(payee: str, allowlist: tuple[str, ...]) -> bool:
    for entry in allowlist:
        if entry.startswith("prefix:"):
            prefix = entry[len("prefix:"):]
            if payee.startswith(prefix) and len(payee) > len(prefix):
                return True
        elif entry == payee:
            return True
    return False


def _deny(reason_code: str, rule: str, message: str) -> Decision:
    return Decision("deny", reason_code, rule, message)


def evaluate(
    policy: Policy | None, request: ActionRequest, reserved_cents: int, now: datetime
) -> Decision:
    # `now` is part of the contract so time-dependent rules never reach for a clock;
    # the window total that depends on it is computed by the caller.
    del now

    if policy is None or not policy.enabled:
        return _deny("no_policy", "policy_present", "agent has no active policy")
    if request.currency != policy.currency:
        return _deny(
            "currency_not_supported",
            "currency_supported",
            f"currency {request.currency} is not supported by policy {policy.id}",
        )
    if request.endpoint not in policy.endpoint_allowlist:
        return _deny(
            "endpoint_not_allowed",
            "endpoint_allowlist",
            f"endpoint {request.endpoint} is not in the policy endpoint allowlist",
        )
    if not payee_allowed(request.payee, policy.payee_allowlist):
        return _deny(
            "payee_not_allowed",
            "payee_allowlist",
            f"payee {request.payee} is not in the policy payee allowlist",
        )
    if request.amount_cents > policy.max_amount_cents:
        return _deny(
            "amount_cap_exceeded",
            "per_action_cap",
            f"amount_cents {request.amount_cents} exceeds policy max_amount_cents "
            f"{policy.max_amount_cents}",
        )
    if RISK_RANK[request.risk_tier] > RISK_RANK[policy.max_risk_tier]:
        return _deny(
            "risk_tier_blocked",
            "risk_tier_ceiling",
            f"risk tier {request.risk_tier} exceeds policy max_risk_tier {policy.max_risk_tier}",
        )
    if reserved_cents + request.amount_cents > policy.window_cap_cents:
        return _deny(
            "window_cap_exceeded",
            "rolling_window_cap",
            f"amount_cents {request.amount_cents} plus reserved {reserved_cents} exceeds policy "
            f"window_cap_cents {policy.window_cap_cents} over {policy.window_seconds}s",
        )

    approval_rules: list[tuple[str, str]] = []
    if request.amount_cents >= policy.require_approval_above_cents:
        approval_rules.append(("requires_approval", "require_approval_threshold"))
    if request.risk_tier == "high":
        approval_rules.append(("high_risk_tier", "high_risk_tier"))
    if approval_rules:
        reason_code, rule = approval_rules[0]
        return Decision(
            "allow_with_approval",
            reason_code,
            rule,
            "",
            tuple(code for code, _ in approval_rules),
        )

    return Decision("allow", "ok", "allow", "")
