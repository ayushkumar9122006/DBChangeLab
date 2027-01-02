#!/usr/bin/env bash
# Puts the files that ../production/init-secrets.sh writes into Kubernetes Secrets.
#
#   ../production/init-secrets.sh ./secrets your.host.name   # keep ./secrets out of Git
#   ./create-secrets.sh ./secrets
set -euo pipefail
dir="${1:?give the secrets directory}"
here="$(cd "$(dirname "$0")" && pwd)"
ns=dbchangelab
kubectl apply -f "$here/namespace.yaml"
put() { # kind name, then kubectl's arguments
  local kind=$1 name=$2
  shift 2
  # shellcheck disable=SC2086
  kubectl -n "$ns" create $kind "$name" "$@" --dry-run=client -o yaml | kubectl apply -f -
}
files() { for f in "$@"; do printf -- '--from-file=%s=%s/%s ' "$f" "$dir" "$f"; done; }
put "secret generic" app-secrets $(files database_url redis_url secrets_kek secrets_kek_id \
  secrets_previous_keks metrics_token smtp_password passport_signing_key oidc_client_secret)
put "secret generic" postgres-secrets $(files db_superuser_password db_owner_password)
put "secret generic" redis-secrets $(files redis_password)
put "secret tls" web-tls --cert="$dir/tls_cert.pem" --key="$dir/tls_key.pem"
put configmap postgres-init --from-file=10-owner.sh="$here/../production/postgres-init.sh"
