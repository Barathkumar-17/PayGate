"""Seed the demo policy and agent from 09-demo.md.

    python -m demo.seed              create them, print the generated agent key once
    python -m demo.seed --if-empty   do nothing when the database already has a policy

With DEMO_AGENT_KEY set (a deployed demo), that key is used and never printed: the operator
already holds it, and a key must not reach a log.
"""

import os
import sqlite3
import sys

from app import config, store
from app.main import issue_agent

DEMO_POLICY = {
    "name": "demo-policy",
    "currency": "USD",
    "max_amount_cents": 50000,
    "window_cap_cents": 100000,
    "window_seconds": 86400,
    "require_approval_above_cents": 20000,
    "max_risk_tier": "medium",
    "endpoint_allowlist": ["POST /v1/transfers"],
    "payee_allowlist": ["acct_vendor_a", "acct_vendor_b"],
}
DEMO_AGENT_NAME = "claude-code"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if_empty = "--if-empty" in args
    supplied_key = os.environ.get("DEMO_AGENT_KEY") or None
    store.init_db(config.DB_PATH)
    conn = store.connect(config.DB_PATH)
    now = store.fmt_time(store.utcnow())
    try:
        with store.transaction(conn):
            if if_empty and store.has_policies(conn):
                print("database already seeded; nothing to do")
                return 0
            policy_id = store.insert_policy(conn, DEMO_POLICY, now)
            _, api_key = issue_agent(conn, DEMO_AGENT_NAME, policy_id, now, supplied_key)
    except sqlite3.IntegrityError:
        print(
            "demo policy or agent already exists; remove the database to reseed",
            file=sys.stderr,
        )
        return 1
    except ValueError as exc:
        print(f"DEMO_AGENT_KEY rejected: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(f"POLICY_ID={policy_id}")
    if supplied_key is None:
        print(f"AGENT_KEY={api_key}")
    else:
        print("AGENT_KEY is the DEMO_AGENT_KEY you supplied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
