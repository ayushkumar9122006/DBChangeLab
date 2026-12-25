#!/usr/bin/env bash
# TLS on its own port, next to plain text.
set -euo pipefail
cat >> /etc/scylla/scylla.yaml <<'YAML'
native_transport_port_ssl: 9142
client_encryption_options:
  enabled: true
  certificate: /certs/server.pem
  keyfile: /certs/server.key
YAML
exec /docker-entrypoint.py "$@"
