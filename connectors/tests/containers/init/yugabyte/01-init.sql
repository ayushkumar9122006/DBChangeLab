-- Conformance fixture (synthetic credentials, disposable test containers only).
-- May run again until it succeeds, so every statement is repeatable.
DROP SCHEMA IF EXISTS app CASCADE;
DROP ROLE IF EXISTS dbcl_ro;
CREATE ROLE dbcl_ro LOGIN PASSWORD 'ro-test-password';  -- gitleaks:allow
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA app;
GRANT USAGE ON SCHEMA app TO dbcl_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT ON TABLES TO dbcl_ro;
CREATE TABLE app.customers (id int PRIMARY KEY, email text NOT NULL UNIQUE, created_at timestamptz NOT NULL DEFAULT now());
INSERT INTO app.customers (id, email) SELECT g, 'user' || g || '@example.test' FROM generate_series(1, 25) g;
