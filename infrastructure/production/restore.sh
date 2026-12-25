#!/usr/bin/env bash
# Replace the internal database with a dump. DESTROYS the current contents.
#
#   ./restore.sh backups/dbchangelab-....dump --yes
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
file="${1:?usage: restore.sh <dump> --yes}"
[[ -r "$file" ]] || { echo "cannot read $file" >&2; exit 1; }
[[ "${2:-}" == "--yes" ]] || { echo "this replaces the database; add --yes" >&2; exit 1; }
compose() { docker compose -f "$here/compose.yml" "$@"; }
psql() { compose exec -T postgres psql -v ON_ERROR_STOP=1 -q -U postgres "$@"; }

compose up -d --wait postgres
compose stop web api worker scheduler
psql -d postgres -c 'DROP DATABASE IF EXISTS dbchangelab WITH (FORCE)'
psql -d postgres -c 'CREATE DATABASE dbchangelab OWNER dbchangelab_owner'
psql -d postgres -c 'REVOKE CONNECT ON DATABASE dbchangelab FROM PUBLIC'
# Roles live outside the database, so a new server does not have the application role yet.
psql -d postgres <<'SQL'
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dbchangelab_app') THEN
    CREATE ROLE dbchangelab_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
  END IF;
END $$;
GRANT dbchangelab_app TO dbchangelab_owner;
SQL
compose exec -T postgres pg_restore -U postgres -d dbchangelab --exit-on-error <"$file"
compose up -d --wait
echo "restored $file"
