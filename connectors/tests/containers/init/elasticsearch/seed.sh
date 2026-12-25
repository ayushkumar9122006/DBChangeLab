#!/usr/bin/env bash
# Health check that seeds the fixture once the node answers (disposable test containers only).
set -u
ca=/usr/share/elasticsearch/config/certs/ca.crt
es() { curl -sf --cacert "$ca" -H 'content-type: application/json' "$@"; }
ro() { es -u dbcl_ro:ro-test-password "$@"; }                      # gitleaks:allow
admin() { es -u "$admin_user" "$@" >/dev/null; }     # gitleaks:allow
url=https://localhost:9200
admin_user=elastic:admin-test-password  # gitleaks:allow
ro "$url/customers/_count" 2>/dev/null | grep -q '"count":25' && exit 0
admin -X PUT "$url/_security/role/dbcl_ro" -d '{"cluster":["monitor","read_pipeline"],
  "indices":[{"names":["customers","inventory*"],"privileges":["read","view_index_metadata"]}]}' || exit 1
admin -X PUT "$url/_security/user/dbcl_ro" -d '{"password":"ro-test-password","roles":["dbcl_ro"]}' || exit 1
admin -X PUT "$url/customers" -d '{"settings":{"number_of_replicas":0},"mappings":{"properties":{"email":{"type":"keyword"}}}}'
for n in $(seq 25); do
  printf '{"index":{"_id":"%s"}}\n{"email":"user%s@example.test"}\n' "$n" "$n"
done | curl -sf --cacert "$ca" -u "$admin_user" -H 'content-type: application/x-ndjson' \
  -X POST "$url/customers/_bulk?refresh=true" --data-binary @- >/dev/null
exit 1
