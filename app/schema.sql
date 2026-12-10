CREATE TABLE IF NOT EXISTS agents (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL UNIQUE,
  api_key_prefix  TEXT NOT NULL UNIQUE,
  api_key_hash    TEXT NOT NULL,
  policy_id       TEXT REFERENCES policies(id),
  status          TEXT NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'disabled')),
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS policies (
  id                            TEXT PRIMARY KEY,
  name                          TEXT NOT NULL UNIQUE,
  currency                      TEXT NOT NULL DEFAULT 'USD'
                                CHECK (length(currency) = 3),
  max_amount_cents              INTEGER NOT NULL CHECK (max_amount_cents > 0),
  window_cap_cents              INTEGER NOT NULL CHECK (window_cap_cents > 0),
  window_seconds                INTEGER NOT NULL CHECK (window_seconds BETWEEN 60 AND 2592000),
  require_approval_above_cents  INTEGER NOT NULL
                                CHECK (require_approval_above_cents >= 0),
  max_risk_tier                 TEXT NOT NULL
                                CHECK (max_risk_tier IN ('low', 'medium', 'high')),
  endpoint_allowlist            TEXT NOT NULL,
  payee_allowlist               TEXT NOT NULL,
  enabled                       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
  created_at                    TEXT NOT NULL,
  updated_at                    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS actions (
  id                  TEXT PRIMARY KEY,
  client_action_id    TEXT NOT NULL,
  agent_id            TEXT NOT NULL REFERENCES agents(id),
  policy_id           TEXT REFERENCES policies(id),
  endpoint            TEXT NOT NULL,
  payee               TEXT NOT NULL,
  amount_cents        INTEGER NOT NULL CHECK (amount_cents > 0),
  currency            TEXT NOT NULL CHECK (length(currency) = 3),
  risk_tier           TEXT NOT NULL CHECK (risk_tier IN ('low', 'medium', 'high')),
  metadata_json       TEXT NOT NULL DEFAULT '{}',
  request_hash        TEXT NOT NULL,
  state               TEXT NOT NULL CHECK (state IN
                        ('requested', 'allowed', 'denied', 'awaiting_approval',
                         'approved', 'executed', 'failed', 'expired')),
  reason_code         TEXT NOT NULL,
  response_status     INTEGER NOT NULL,
  response_body_json  TEXT NOT NULL,
  approval_id         TEXT,
  upstream_ref        TEXT,
  upstream_status     INTEGER,
  failure_reason      TEXT,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL,
  decided_at          TEXT,
  expires_at          TEXT,
  executed_at         TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
  id             TEXT PRIMARY KEY,
  action_id      TEXT NOT NULL REFERENCES actions(id),
  status         TEXT NOT NULL CHECK (status IN
                   ('pending', 'approved', 'denied', 'expired')),
  reasons_json   TEXT NOT NULL,
  requested_at   TEXT NOT NULL,
  expires_at     TEXT NOT NULL,
  decided_at     TEXT,
  decided_by     TEXT,
  decision_note  TEXT
);

CREATE TABLE IF NOT EXISTS receipts (
  seq               INTEGER PRIMARY KEY AUTOINCREMENT,
  id                TEXT NOT NULL UNIQUE,
  action_id         TEXT NOT NULL UNIQUE REFERENCES actions(id),
  agent_id          TEXT NOT NULL,
  payload_json      TEXT NOT NULL,
  signature         TEXT NOT NULL,
  key_id            TEXT NOT NULL,
  prev_receipt_hash TEXT,
  issued_at         TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_actions_agent_client ON actions(agent_id, client_action_id);
CREATE INDEX IF NOT EXISTS idx_actions_agent_state_created ON actions(agent_id, state, created_at);
CREATE INDEX IF NOT EXISTS idx_actions_state_expires ON actions(state, expires_at);
CREATE INDEX IF NOT EXISTS idx_approvals_pending_action ON approvals(action_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_approvals_status_expires ON approvals(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_receipts_agent_seq ON receipts(agent_id, seq);
CREATE INDEX IF NOT EXISTS idx_agents_policy ON agents(policy_id);
