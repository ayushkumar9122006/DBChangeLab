#!/usr/bin/env bash
# End-to-end smoke test of a running DBChangeLab stack (used by CI and locally).
#
#   scripts/smoke-test.sh [base-url]      default: http://127.0.0.1:8080
#
# With SMOKE_GITHUB_REPO=owner/name (and optionally SMOKE_GITHUB_REF), it also adds
# that public repository and scans it through the real GitHub API.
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
PROJECT_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d '{"name":"Smoke Project"}' "$BASE/api/v1/organizations/$ORG_ID/projects" | json '["id"]')"

echo "adapter catalogue"
available="$(curl -fsS -b "$JAR" "$BASE/api/v1/adapters" \
  | python3 -c 'import json,sys; print(",".join(sorted(a["id"] for a in json.load(sys.stdin)["items"] if a["status"]=="available")))')"
[ "$available" = "aerospike,arangodb,cassandra,clickhouse,cockroachdb,couchdb,druid,duckdb,elasticsearch,firebird,h2,influxdb,janusgraph,mariadb,memgraph,mongodb,mysql,neo4j,opensearch,pinot,postgresql,presto,prometheus,questdb,redis,scylladb,solr,sqlite,tidb,timescaledb,trino,valkey,victoriametrics,yugabytedb" ] || fail "unexpected adapters: $available"

echo "save and test a real connection (the stack's own PostgreSQL server as a target)"
PG_USER="${POSTGRES_USER:-dbchangelab}"
PG_PASSWORD="${POSTGRES_PASSWORD:-dbchangelab}"
CONN_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d "{\"name\":\"smoke-pg\",\"adapter_id\":\"postgresql\",\"environment\":\"development\",\"config\":{\"host\":\"postgres\",\"database\":\"postgres\",\"username\":\"$PG_USER\",\"sslmode\":\"disable\"},\"secrets\":{\"password\":\"$PG_PASSWORD\"}}" \
  "$BASE/api/v1/organizations/$ORG_ID/projects/$PROJECT_ID/connections" | json '["id"]')"
result="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -X POST \
  "$BASE/api/v1/organizations/$ORG_ID/projects/$PROJECT_ID/connections/$CONN_ID/test")"
[ "$(printf '%s' "$result" | json '["ok"]')" = "True" ] || fail "connection test failed: $result"
# (Skipped when the password equals the user name, which legitimately appears as the account.)
if [ "$PG_PASSWORD" != "$PG_USER" ]; then
  case "$result" in *"$PG_PASSWORD"*) fail "connection test result contains the password" ;; esac
fi

echo "audit trail"
actions="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/audit-events" \
  | json '["items"][0]["action"]')"
[ "$actions" = "connection.test" ] || fail "unexpected latest audit action: $actions"

echo "capture a schema snapshot through the worker"
PROJECT_URL="$BASE/api/v1/organizations/$ORG_ID/projects/$PROJECT_ID"
JOB_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -X POST \
  "$PROJECT_URL/connections/$CONN_ID/snapshots" | json '["id"]')"
status="queued"
for _ in $(seq 1 90); do
  job="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/jobs/$JOB_ID")"
  status="$(printf '%s' "$job" | json '["status"]')"
  case "$status" in queued|running) sleep 1 ;; *) break ;; esac
done
[ "$status" = "succeeded" ] || fail "snapshot job ended as $status: $job"
SNAPSHOT_ID="$(printf '%s' "$job" | json '["result"]["snapshot_id"]')"
snapshot="$(curl -fsS -b "$JAR" "$PROJECT_URL/snapshots/$SNAPSHOT_ID")"
[ "$(printf '%s' "$snapshot" | json '["engine"]')" = "postgresql" ] || fail "snapshot: $snapshot"
[ "$(printf '%s' "$snapshot" | json '["fingerprint"].__len__()')" = "64" ] || fail "fingerprint"
roots="$(curl -fsS -b "$JAR" "$PROJECT_URL/snapshots/$SNAPSHOT_ID/objects" \
  | json '["items"].__len__()')"
[ "$roots" -gt 0 ] || fail "snapshot has no top-level objects"
if [ "$PG_PASSWORD" != "$PG_USER" ]; then
  case "$job$snapshot" in *"$PG_PASSWORD"*) fail "snapshot or job contains the password" ;; esac
fi

echo "data contract: run a real read-only check through the background worker"
PROJECT_API="$BASE/api/v1/organizations/$ORG_ID/projects/$PROJECT_ID"
curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d '{"name":"database names are unique","table":"pg_catalog.pg_database","rule":{"type":"unique","columns":["datname"]}}' \
  "$PROJECT_API/contracts" >/dev/null
JOB_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d "{\"connection_id\":\"$CONN_ID\"}" "$PROJECT_API/contract-runs" | json '["id"]')"
for _ in $(seq 1 60); do
  job="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/jobs/$JOB_ID")"
  status="$(printf '%s' "$job" | json '["status"]')"
  case "$status" in succeeded|failed|cancelled) break ;; esac
  sleep 1
done
[ "$status" = "succeeded" ] || fail "contract run: $job"
[ "$(printf '%s' "$job" | json '["result"]["verdict"]')" = "pass" ] || fail "contract verdict: $job"

echo "workload: capture real statistics through the worker and explain a query"
JOB_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d "{\"connection_id\":\"$CONN_ID\"}" "$PROJECT_API/workload-captures" | json '["id"]')"
for _ in $(seq 1 60); do
  job="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/jobs/$JOB_ID")"
  status="$(printf '%s' "$job" | json '["status"]')"
  case "$status" in succeeded|failed|cancelled) break ;; esac
  sleep 1
done
[ "$status" = "succeeded" ] || fail "workload capture: $job"
plan="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d '{"sql":"SELECT datname FROM pg_catalog.pg_database"}' "$PROJECT_API/connections/$CONN_ID/explain")"
[ "$(printf '%s' "$plan" | json '["analyzed"]')" = "False" ] || fail "explain: $plan"

# The stack's own account is a superuser, so experiments and rehearsals must be refused.
echo "experiments and rehearsals: a superuser account is refused"
for request in 'experiments|"queries":["SELECT 1"]' 'rehearsals|"failure":"interruption"'; do
  JOB_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
    -d "{\"connection_id\":\"$CONN_ID\",\"change\":\"CREATE TABLE smoke_t (a int)\",${request#*|},\"authorized\":true}" \
    "$PROJECT_API/${request%%|*}" | json '["id"]')"
  for _ in $(seq 1 60); do
    job="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/jobs/$JOB_ID")"
    status="$(printf '%s' "$job" | json '["status"]')"
    case "$status" in succeeded|failed|cancelled) break ;; esac
    sleep 1
  done
  [ "$(printf '%s' "$job" | json '["error"]["category"]')" = "experiment_refused" ] || fail "${request%%|*}: $job"
done

echo "source analysis: GitHub status"
github="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/github")"
[ "$(printf '%s' "$github" | json '["public_repositories"]')" = "True" ] || fail "github: $github"

if [ -n "${SMOKE_GITHUB_REPO:-}" ]; then
  echo "source analysis: scan $SMOKE_GITHUB_REPO through the real GitHub API"
  REPO_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
    -d "{\"repository\":\"$SMOKE_GITHUB_REPO\"}" "$PROJECT_URL/repositories" | json '["id"]')"
  REF_JSON="null"
  [ -n "${SMOKE_GITHUB_REF:-}" ] && REF_JSON="\"$SMOKE_GITHUB_REF\""
  JOB_ID="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
    -d "{\"ref\":$REF_JSON}" "$PROJECT_URL/repositories/$REPO_ID/scans" | json '["id"]')"
  status="queued"
  for _ in $(seq 1 180); do
    job="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/jobs/$JOB_ID")"
    status="$(printf '%s' "$job" | json '["status"]')"
    case "$status" in queued|running) sleep 1 ;; *) break ;; esac
  done
  [ "$status" = "succeeded" ] || fail "scan job ended as $status: $job"
  SCAN_ID="$(printf '%s' "$job" | json '["result"]["scan_id"]')"
  facts="$(curl -fsS -b "$JAR" "$PROJECT_URL/scans/$SCAN_ID" | json '["stats"]["facts"]')"
  [ "$facts" -gt 0 ] || fail "scan found no database usage"
  # Query text is not stored unless the repository opts in.
  cursor=""
  while :; do
    page="$(curl -fsS -b "$JAR" "$PROJECT_URL/scans/$SCAN_ID/facts?limit=100${cursor:+&cursor=$cursor}")"
    texts="$(printf '%s' "$page" | python3 -c "import json,sys; print(sum(1 for f in json.load(sys.stdin)['items'] if f['query']))")"
    [ "$texts" = "0" ] || fail "query text stored without opt-in"
    cursor="$(printf '%s' "$page" | python3 -c "import json,sys; print(json.load(sys.stdin).get('next_cursor') or '')")"
    [ -n "$cursor" ] || break
  done
  echo "  scanned: $facts findings"
fi

echo "dependency graph: built automatically by the worker from the snapshot (and scan)"
graph=""
for _ in $(seq 1 120); do
  graph="$(curl -sS -b "$JAR" "$PROJECT_URL/graphs/latest")"
  case "$graph" in *'"stale":false'*) break ;; *) graph=""; sleep 1 ;; esac
done
[ -n "$graph" ] || fail "no up-to-date dependency graph was built"
GRAPH_ID="$(printf '%s' "$graph" | json '["id"]')"
nodes="$(printf '%s' "$graph" | json '["node_count"]')"
[ "$nodes" -gt 0 ] || fail "graph has no nodes: $graph"
DB_NODE_ID="$(curl -fsS -b "$JAR" "$PROJECT_URL/graphs/$GRAPH_ID/nodes?layer=database&limit=1" \
  | json '["items"][0]["id"]')"
blast="$(curl -fsS -b "$JAR" "$PROJECT_URL/graphs/$GRAPH_ID/nodes/$DB_NODE_ID/blast-radius")"
[ "$(printf '%s' "$blast" | json '["start"]["id"]')" = "$DB_NODE_ID" ] || fail "blast radius: $blast"
echo "  graph: $nodes nodes"

echo "change impact: analyse proposed SQL against the snapshot (nothing is executed)"
analysis="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d "{\"connection_id\":\"$CONN_ID\",\"sql\":\"ALTER TABLE smoke_missing DROP COLUMN x\"}" \
  "$PROJECT_URL/change-analyses")"
[ "$(printf '%s' "$analysis" | json '["findings"][0]["code"]')" = "conflict" ] || fail "analysis: $analysis"
echo "deployment risk: a verdict without the required evidence is never a pass"
assessment="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
  -d "{\"analysis_id\":\"$(printf '%s' "$analysis" | json '["id"]')\",\"required_evidence\":[\"compatibility\"]}" \
  "$PROJECT_URL/risk-assessments")"
[ "$(printf '%s' "$assessment" | json '["verdict"]')" != "pass" ] || fail "assessment: $assessment"
echo "verification: a change that was never deployed is reported as missing"
post() {
  curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' -d "$2" "$1"
}
verification="$(post "$PROJECT_URL/verifications" \
  "{\"assessment_id\":\"$(printf '%s' "$assessment" | json '["id"]')\",\"approved\":true,\"override_block\":true}" | json '["id"]')"
sleep 1
deployed="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
sleep 1
JOB_ID="$(post "$PROJECT_URL/connections/$CONN_ID/snapshots" '{}' | json '["id"]')"
for _ in $(seq 1 60); do
  status="$(curl -fsS -b "$JAR" "$BASE/api/v1/organizations/$ORG_ID/jobs/$JOB_ID" | json '["status"]')"
  case "$status" in succeeded|failed|cancelled) break ;; esac
  sleep 1
done
verified="$(post "$PROJECT_URL/verifications/$verification/runs" "{\"deployed_at\":\"$deployed\"}")"
[ "$(printf '%s' "$verified" | json '["outcome"]')" = "fail" ] || fail "verification: $verified"
echo "change passport: the sealed document matches its hash in the export"
passport="$(post "$PROJECT_URL/passports" \
  "{\"analysis_id\":\"$(printf '%s' "$assessment" | json '["analysis_id"]')\"}" | json '["id"]')"
curl -fsS -b "$JAR" "$PROJECT_URL/passports/$passport/export/json" | python3 -c '
import hashlib, json, sys
body = json.load(sys.stdin)
data = json.dumps(body["document"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
assert hashlib.sha256(data.encode()).hexdigest() == body["sha256"], "passport hash"
' || fail "passport export"
echo "assistant: an explanation cites evidence without any model"
explanation="$(post "$PROJECT_URL/assistant/explain" \
  "{\"analysis_id\":\"$(printf '%s' "$assessment" | json '["analysis_id"]')\",\"topic\":\"risk\"}")"
[ "$(printf '%s' "$explanation" | json '["provenance"]["source"]')" = "rules" ] || fail "assistant: $explanation"
[ -n "$(printf '%s' "$explanation" | json '["statements"][0]["evidence"][0]')" ] || fail "assistant: $explanation"
for format in md html; do
  curl -fsS -b "$JAR" "$PROJECT_URL/passports/$passport/export/$format" >/dev/null || fail "passport $format"
done
if [ -n "${SMOKE_GITHUB_REPO:-}" ]; then
  echo "change impact: analyse a migration found by the real scan (this repository's demo)"
  migrations="$(curl -fsS -b "$JAR" "$PROJECT_URL/migrations")"
  request="$(printf '%s' "$migrations" | CONN_ID="$CONN_ID" python3 -c '
import json, os, sys
repo = json.load(sys.stdin)[0]
path = next(m["path"] for c in repo["chains"] if c["tool"] == "alembic" for m in c["migrations"] if m["head"])
print(json.dumps({"connection_id": os.environ["CONN_ID"], "repository_id": repo["repository_id"], "path": path}))')"
  analysis="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
    -d "$request" "$PROJECT_URL/change-analyses")"
  [ "$(printf '%s' "$analysis" | json '["operations"].__len__()')" -gt 0 ] || fail "no operations: $analysis"
  echo "  risk: $(printf '%s' "$analysis" | json '["risk_level"]')"

  echo "compatibility: compare the scanned application with a dropped column (nothing is executed)"
  report="$(curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -H 'content-type: application/json' \
    -d "{\"connection_id\":\"$CONN_ID\",\"sql\":\"ALTER TABLE smoke_missing DROP COLUMN x\"}" \
    "$PROJECT_URL/compatibility-reports")"
  [ "$(printf '%s' "$report" | json '["matrix"].__len__()')" = "2" ] || fail "report: $report"
  [ -z "$(printf '%s' "$report" | json '["recommended"] or ""')" ] || fail "unproven change recommended: $report"
fi

echo "logout invalidates the session"
curl -fsS -b "$JAR" -H "X-CSRF-Token: $CSRF" -X POST "$BASE/api/v1/auth/logout" >/dev/null
code="$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" "$BASE/api/v1/auth/me")"
[ "$code" = "401" ] || fail "expected 401 after logout, got $code"

echo "OK"
