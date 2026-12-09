#!/usr/bin/env bash
# End-to-end smoke test of a running DBChangeLab stack (used by CI and locally).
#
#   scripts/smoke-test.sh [base-url]      default: http://127.0.0.1:8080
#
# Creates a throw-away user, organization and project through the public API,
# checks that CSRF protection and the audit trail work, then exits non-zero on
# any unexpected response.
set -euo pipefail

BASE="${1:-http://127.0.0.1:8080}"
JAR="$(mktemp)"
trap 'rm -f "$JAR"' EXIT
EMAIL="smoke-$(date +%s)-$RANDOM@example.com"

fail() { echo "FAIL: $*" >&2; exit 1; }
json() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

echo "readiness"
curl -fsS "$BASE/readyz" | grep -q '"status":"ok"' || fail "readyz not ok"

echo "SPA served"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/orgs/x")" = "200" ] || fail "SPA route"

echo "register"
curl -fsS -c "$JAR" -b "$JAR" -H 'content-type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"correct-horse-battery-staple\",\"display_name\":\"Smoke\"}" \
  "$BASE/api/v1/auth/register" >/dev/null
CSRF="$(awk '$6=="dbcl_csrf"{print $7}' "$JAR")"
[ -n "$CSRF" ] || fail "no CSRF cookie"

echo "CSRF enforced"
code="$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -H 'content-type: application/json' \
  -d '{"name":"Smoke Org"}' "$BASE/api/v1/organizations")"
[ "$code" = "403" ] || fail "expected 403 without CSRF header, got $code"

echo "create organization and project"
ORG_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d '{"name":"Smoke Org"}' "$BASE/api/v1/organizations" | json '["id"]')"
curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d '{"name":"Smoke Project"}' "$BASE/api/v1/organizations/$ORG_ID/projects" >/dev/null

echo "audit trail"
actions="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/audit-events" \
  | json '["items"][0]["action"]')"
[ "$actions" = "project.create" ] || fail "unexpected latest audit action: $actions"

echo "logout invalidates the session"
curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -X POST "$BASE/api/v1/auth/logout" >/dev/null
code="$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$BASE/api/v1/auth/me")"
[ "$code" = "401" ] || fail "expected 401 after logout, got $code"

echo "OK"
