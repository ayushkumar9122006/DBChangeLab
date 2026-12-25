#!/usr/bin/env bash
# Health check that seeds the fixture once the node answers (disposable test containers only).
set -u
ca=/usr/share/opensearch/config/certs/ca.crt
es() { curl -sf --cacert "$ca" -H 'content-type: application/json' "$@"; }
ro() { es -u dbcl_ro:ro-test-password "$@"; }                      # gitleaks:allow
admin() { es -u "$admin_user" "$@" >/dev/null; }     # gitleaks:allow
url=https://localhost:9200
admin_user=admin:admin  # gitleaks:allow
ro "$url/customers/_count" 2>/dev/null | grep -q '"count":25' && exit 0
admin -X PUT "$url/_plugins/_security/api/roles/dbcl_ro" -d '{
  "cluster_permissions":["cluster_monitor","cluster:admin/ingest/pipeline/get"],
  "index_permissions":[{"index_patterns":["*"],
    "allowed_actions":["read","indices_monitor","indices:admin/mappings/get","indices:admin/get",
      "indices:admin/aliases/get"]}]}' || exit 1
admin -X PUT "$url/_plugins/_security/api/internalusers/dbcl_ro" -d '{"password":"ro-test-password"}' || exit 1
admin -X PUT "$url/_plugins/_security/api/rolesmapping/dbcl_ro" -d '{"users":["dbcl_ro"]}' || exit 1
admin -X PUT "$url/customers" -d '{"settings":{"number_of_replicas":0},"mappings":{"properties":{"email":{"type":"keyword"}}}}'
for n in $(seq 25); do
  printf '{"index":{"_id":"%s"}}\n{"email":"user%s@example.test"}\n' "$n" "$n"
done | curl -sf --cacert "$ca" -u "$admin_user" -H 'content-type: application/x-ndjson' \
  -X POST "$url/customers/_bulk?refresh=true" --data-binary @- >/dev/null
exit 1
