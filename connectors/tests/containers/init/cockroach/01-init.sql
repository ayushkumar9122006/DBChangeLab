-- Conformance fixture (synthetic credentials, disposable test containers only).
-- May run again until it succeeds, so every statement is repeatable.
CREATE DATABASE IF NOT EXISTS conformance;
CREATE TABLE IF NOT EXISTS conformance.public.customers (id INT PRIMARY KEY, email STRING NOT NULL UNIQUE, created_at TIMESTAMP NOT NULL DEFAULT now());
UPSERT INTO conformance.public.customers (id, email)
  SELECT n, 'user' || n::STRING || '@example.test' FROM generate_series(1, 25) AS n;
CREATE USER IF NOT EXISTS dbcl_ro WITH PASSWORD 'ro-test-password';  -- gitleaks:allow
CREATE USER IF NOT EXISTS dbcl_admin WITH PASSWORD 'admin-test-password';  -- gitleaks:allow
GRANT admin TO dbcl_admin;
GRANT CONNECT ON DATABASE conformance TO dbcl_ro;
GRANT USAGE ON SCHEMA conformance.public TO dbcl_ro;
-- CockroachDB lets every user create in the public schema until this is revoked.
USE conformance;
REVOKE CREATE ON SCHEMA public FROM public;
GRANT SELECT ON conformance.public.* TO dbcl_ro;
