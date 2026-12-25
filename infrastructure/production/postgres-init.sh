#!/bin/sh
# Runs once, on an empty data directory: the application's database is owned by a role
# that is not a superuser, as on a managed database service.
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -v password="$(cat /run/secrets/db_owner_password)" <<'SQL'
CREATE ROLE dbchangelab_owner LOGIN NOSUPERUSER CREATEROLE PASSWORD :'password';
CREATE DATABASE dbchangelab OWNER dbchangelab_owner;
REVOKE CONNECT ON DATABASE dbchangelab FROM PUBLIC;
SQL
