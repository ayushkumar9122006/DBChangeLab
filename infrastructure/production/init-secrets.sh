#!/usr/bin/env bash
# Generates the secrets the production stack reads from files. Existing files are kept, so
# it is safe to run again. Put your real certificate in tls_cert.pem and tls_key.pem.
#
#   ./init-secrets.sh [directory] [hostname]
set -euo pipefail
dir="${1:-$(cd "$(dirname "$0")" && pwd)/secrets}"
host="${2:-localhost}"
mkdir -p "$dir"
# The directory keeps other host users out; the files must be readable by the container
# users (bind mounts keep host permissions).
chmod 700 "$dir"
random() { openssl rand -hex 24; }
write() { [[ -s "$dir/$1" ]] || { printf '%s' "$2" >"$dir/$1"; chmod 644 "$dir/$1"; echo "wrote $1"; }; }
write db_superuser_password "$(random)"
write db_owner_password "$(random)"
write redis_password "$(random)"
write metrics_token "$(random)"
write secrets_kek "$(openssl rand -base64 32)"
write secrets_kek_id local-1
write passport_signing_key "$(openssl rand -base64 32)"
# Empty until a key is rotated.
[[ -e "$dir/secrets_previous_keks" ]] || install -m 644 /dev/null "$dir/secrets_previous_keks"
[[ -e "$dir/smtp_password" ]] || install -m 644 /dev/null "$dir/smtp_password"
[[ -e "$dir/oidc_client_secret" ]] || install -m 644 /dev/null "$dir/oidc_client_secret"
write database_url "postgresql+asyncpg://dbchangelab_owner:$(cat "$dir/db_owner_password")@postgres:5432/dbchangelab"
write redis_url "redis://:$(cat "$dir/redis_password")@redis:6379/0"
if [[ ! -s "$dir/tls_cert.pem" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=$host" \
    -addext "subjectAltName=DNS:$host,IP:127.0.0.1" \
    -keyout "$dir/tls_key.pem" -out "$dir/tls_cert.pem" 2>/dev/null
  chmod 644 "$dir/tls_key.pem" "$dir/tls_cert.pem"
  echo "wrote a SELF-SIGNED certificate for $host, valid 30 days: replace it before real use"
fi
echo "Back up $dir/secrets_kek and secrets_kek_id somewhere safe and separate from database backups."
