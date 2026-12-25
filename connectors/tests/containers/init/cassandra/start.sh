#!/usr/bin/env bash
# Logins, permissions, TLS next to plain text, and the two features that are off by default.
set -euo pipefail
conf=/etc/cassandra/cassandra.yaml
sed -i \
  -e 's/^authenticator:.*/authenticator: PasswordAuthenticator/' \
  -e 's/^authorizer:.*/authorizer: CassandraAuthorizer/' \
  -e 's/^materialized_views_enabled:.*/materialized_views_enabled: true/' \
  -e 's/^user_defined_functions_enabled:.*/user_defined_functions_enabled: true/' \
  -e '/^client_encryption_options:/,/^[a-z]/{/^ /d;/^client/d}' "$conf"
cat >> "$conf" <<'YAML'
client_encryption_options:
  enabled: true
  optional: true
  keystore: /certs/keystore.p12
  keystore_password: test-keystore
YAML
exec docker-entrypoint.sh cassandra -f
