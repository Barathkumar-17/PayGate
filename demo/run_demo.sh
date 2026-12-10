#!/usr/bin/env bash
# The three beats from 09-demo.md against a running server.
# Needs only ADMIN_KEY. The script provisions its own policy and agent through the admin API
# and keeps the one-time agent key in memory, so a deployed instance is demoable with nothing
# but the admin key, and no agent key is ever written to a log or the terminal.
# BASE_URL (or BASE) picks the server, default http://localhost:8000. Every run uses a fresh
# run id, so the demo can be repeated against the same database.
# Exits 0 when every beat matches, non-zero naming the first beat that did not.
set -u

BASE="${BASE_URL:-${BASE:-http://localhost:8000}}"
BASE="${BASE%/}"
PYTHON="${PYTHON:-python}"
: "${ADMIN_KEY:?set ADMIN_KEY to the PAYGATE_ADMIN_KEY the server runs with}"
RUN="${DEMO_RUN_ID:-$(date +%s)-$RANDOM}"
AGENT_NAME="claude-code-$RUN"

BEAT=""
fail() {
  echo "FAIL [$BEAT]: $1" >&2
  exit 1
}

# jget <json> <dotted.path>: print one field, or the empty string when it is missing.
jget() {
  "$PYTHON" -c '
import json, sys
value = json.loads(sys.argv[1])
for part in sys.argv[2].split("."):
    value = value.get(part) if isinstance(value, dict) else None
print("" if value is None else (json.dumps(value) if isinstance(value, (dict, list, bool)) else value))
' "$1" "$2"
}

# call <method> <path> <key> [body]: sets STATUS, HEADERS and BODY.
call() {
  local method="$1" path="$2" key="$3" data="${4:-}" tmp_headers
  tmp_headers="$(mktemp)"
  if [ -n "$data" ]; then
    BODY="$(curl -s -D "$tmp_headers" -X "$method" "$BASE$path" -H "Authorization: Bearer $key" \
      -H "Content-Type: application/json" -d "$data")"
  else
    BODY="$(curl -s -D "$tmp_headers" -X "$method" "$BASE$path" -H "Authorization: Bearer $key")"
  fi
  HEADERS="$(tr -d '\r' < "$tmp_headers")"
  STATUS="$(head -n 1 <<< "$HEADERS" | awk '{print $2}')"
  rm -f "$tmp_headers"
}

expect() {  # expect <actual> <expected> <what>
  [ "$1" = "$2" ] || fail "$3: expected '$2', got '$1'"
}

mock_calls() {
  call GET /mock/v1/_stats "$ADMIN_KEY"
  jget "$BODY" calls
}

call POST /mock/v1/_reset "$ADMIN_KEY"
[ "$STATUS" = "200" ] || { echo "cannot reach $BASE or reset the mock (status '$STATUS')" >&2; exit 1; }

# ---------------------------------------------------------------- setup
BEAT="setup, demo policy and agent"
call POST /v1/admin/policies "$ADMIN_KEY"   "{\"name\":\"demo-policy-$RUN\",\"currency\":\"USD\",\"max_amount_cents\":50000,\"window_cap_cents\":100000,\"window_seconds\":86400,\"require_approval_above_cents\":20000,\"max_risk_tier\":\"medium\",\"endpoint_allowlist\":[\"POST /v1/transfers\"],\"payee_allowlist\":[\"acct_vendor_a\",\"acct_vendor_b\"]}"
expect "$STATUS" 201 "create policy"
POLICY_ID="$(jget "$BODY" id)"
call POST /v1/admin/agents "$ADMIN_KEY" "{\"name\":\"$AGENT_NAME\",\"policy_id\":\"$POLICY_ID\"}"
expect "$STATUS" 201 "create agent"
AGENT_KEY="$(jget "$BODY" api_key)"
BODY=""
[[ "$AGENT_KEY" == pgk_live_* ]] || fail "agent create returned no key"
echo "$BEAT: run=$RUN policy=$POLICY_ID agent=$AGENT_NAME (key held in memory only)"

# ---------------------------------------------------------------- beat 1
BEAT="beat 1, over-cap denied"
call POST /v1/actions "$AGENT_KEY" \
  '{"client_action_id":"demo-over-cap-1-'"$RUN"'","endpoint":"POST /v1/transfers","payee":"acct_vendor_a","amount_cents":75000,"currency":"USD","risk_tier":"low"}'
expect "$STATUS" 201 "status"
expect "$(jget "$BODY" state)" denied "state"
expect "$(jget "$BODY" decision.reason_code)" amount_cap_exceeded "reason_code"
expect "$(jget "$BODY" decision.rule)" per_action_cap "rule"
expect "$(jget "$BODY" approval)" "" "approval"
expect "$(jget "$BODY" receipt)" "" "receipt"
expect "$(mock_calls)" 0 "upstream calls"
echo "$BEAT: state=denied reason_code=amount_cap_exceeded message=\"$(jget "$BODY" decision.message)\" upstream_calls=0"

# ---------------------------------------------------------------- beat 2
BEAT="beat 2, duplicate blocked"
ORDER='{"client_action_id":"demo-order-4471-charge-'"$RUN"'","endpoint":"POST /v1/transfers","payee":"acct_vendor_a","amount_cents":12000,"currency":"USD","risk_tier":"low"}'
call POST /v1/actions "$AGENT_KEY" "$ORDER"
expect "$STATUS" 201 "first status"
expect "$(jget "$BODY" state)" executed "first state"
FIRST_ID="$(jget "$BODY" id)"
UPSTREAM_REF="$(jget "$BODY" execution.upstream_ref)"
expect "$(mock_calls)" 1 "upstream calls after first"

call POST /v1/actions "$AGENT_KEY" "$ORDER"
expect "$STATUS" 201 "replay status"
expect "$(jget "$BODY" id)" "$FIRST_ID" "replay id"
grep -qi '^x-idempotent-replay: true$' <<< "$HEADERS" || fail "replay header X-Idempotent-Replay: true missing"
expect "$(mock_calls)" 1 "upstream calls after replay"

call POST /v1/actions "$AGENT_KEY" "${ORDER/12000/12001}"
expect "$STATUS" 409 "changed body status"
expect "$(jget "$BODY" error.code)" idempotency_conflict "changed body code"
expect "$(jget "$BODY" error.details.action_id)" "$FIRST_ID" "conflict action_id"
expect "$(mock_calls)" 1 "upstream calls after conflict"
echo "$BEAT: state=executed id=$FIRST_ID upstream_ref=$UPSTREAM_REF replay=X-Idempotent-Replay:true conflict=idempotency_conflict upstream_calls=1"

# ---------------------------------------------------------------- beat 3
BEAT="beat 3, held, approved, receipt verified"
call POST /v1/actions "$AGENT_KEY" \
  '{"client_action_id":"demo-order-4472-charge-'"$RUN"'","endpoint":"POST /v1/transfers","payee":"acct_vendor_b","amount_cents":30000,"currency":"USD","risk_tier":"low"}'
expect "$STATUS" 201 "create status"
expect "$(jget "$BODY" state)" awaiting_approval "create state"
expect "$(jget "$BODY" approval.reasons)" '["requires_approval"]' "approval reasons"
ACTION_ID="$(jget "$BODY" id)"
APPROVAL_ID="$(jget "$BODY" approval.id)"
expect "$(mock_calls)" 1 "upstream calls while held"

call GET "/v1/actions/$ACTION_ID" "$AGENT_KEY"
expect "$(jget "$BODY" state)" awaiting_approval "polled state"
expect "$(jget "$BODY" retry_after_ms)" 2000 "retry_after_ms"

call GET "/v1/approvals?status=pending" "$ADMIN_KEY"
SUMMARY="$("$PYTHON" -c 'import json,sys; print([a["summary"] for a in json.loads(sys.argv[1])["approvals"] if a["id"] == sys.argv[2]][0])' "$BODY" "$APPROVAL_ID")"
expect "$SUMMARY" "$AGENT_NAME asks to send 300.00 USD to acct_vendor_b via POST /v1/transfers, risk low" "summary"

call POST "/v1/approvals/$APPROVAL_ID/approve" "$ADMIN_KEY" '{"decided_by":"barath","note":"invoice checked"}'
expect "$STATUS" 200 "approve status"
expect "$(jget "$BODY" state)" executed "approved state"
RECEIPT_ID="$(jget "$BODY" receipt.id)"
[ -n "$RECEIPT_ID" ] || fail "no receipt after approval"
expect "$(mock_calls)" 2 "upstream calls after approval"

call GET "/v1/receipts/$RECEIPT_ID" "$AGENT_KEY"
ENVELOPE="$BODY"
call POST /v1/receipts/verify "$AGENT_KEY" "$ENVELOPE"
expect "$(jget "$BODY" valid)" true "verify valid"
expect "$(jget "$BODY" action_id)" "$ACTION_ID" "verify action_id"

TAMPERED="$("$PYTHON" -c 'import json,sys; e=json.loads(sys.argv[1]); e["receipt"]["payload"]["amount_cents"]=30001; print(json.dumps(e))' "$ENVELOPE")"
call POST /v1/receipts/verify "$AGENT_KEY" "$TAMPERED"
expect "$(jget "$BODY" valid)" false "tampered valid"
expect "$(jget "$BODY" reason)" signature_mismatch "tampered reason"
expect "$(jget "$BODY" field)" payload.amount_cents "tampered field"
echo "$BEAT: approval_id=$APPROVAL_ID state=executed receipt_id=$RECEIPT_ID verify=valid tampered=signature_mismatch(payload.amount_cents) upstream_calls=2"

echo "all three beats passed"
