#!/usr/bin/env bash
# Dump the internal database. Run from cron; copy the files off the host.
#
#   ./backup.sh [directory]          KEEP=14 keeps the newest 14 dumps
#
# The dump holds encrypted connection secrets. It is useless without the key-encryption
# key (secrets_kek), which is deliberately not included: back that up separately.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="${1:-$here/backups}"
mkdir -p "$out"
chmod 700 "$out"
file="$out/dbchangelab-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose -f "$here/compose.yml" exec -T postgres \
  pg_dump -U postgres -Fc dbchangelab >"$file.part"
# A dump that pg_restore cannot list is not a backup.
docker compose -f "$here/compose.yml" exec -T postgres pg_restore --list <"$file.part" >/dev/null
mv "$file.part" "$file"
ls -1t "$out"/dbchangelab-*.dump | tail -n +"$((${KEEP:-14} + 1))" | xargs -r rm --
echo "$file"
