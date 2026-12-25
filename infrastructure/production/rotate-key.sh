#!/usr/bin/env bash
# Replace the key-encryption key: keep the old one readable, switch to a new one, re-wrap
# every organization's data key with it. Restarts the application.
#
#   ./rotate-key.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dir="${SECRETS_DIR:-$here/secrets}"
compose() { docker compose -f "$here/compose.yml" "$@"; }

previous="$(cat "$dir/secrets_previous_keks")"
printf '%s' "${previous:+$previous,}$(cat "$dir/secrets_kek_id"):$(cat "$dir/secrets_kek")" \
  >"$dir/secrets_previous_keks"
openssl rand -base64 32 | tr -d '\n' >"$dir/secrets_kek"
printf 'k%s' "$(date -u +%Y%m%d%H%M%S)" >"$dir/secrets_kek_id"

compose up -d --no-deps --force-recreate --wait api worker scheduler
compose run --rm -T scheduler python -m app.admin rewrap-keys
echo "Back up the new secrets_kek and secrets_kek_id now."
echo "Old database backups still need the old key, kept in secrets_previous_keks."
