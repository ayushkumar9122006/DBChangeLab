-- Conformance fixture (synthetic credentials, disposable test containers only).
CREATE ROLE dbcl_ro LOGIN PASSWORD 'ro-test-password';  -- gitleaks:allow
CREATE SCHEMA app;
CREATE TABLE app.customers (id int PRIMARY KEY, email text NOT NULL UNIQUE, created_at timestamptz NOT NULL DEFAULT now());
INSERT INTO app.customers (id, email) SELECT g, 'user' || g || '@example.test' FROM generate_series(1, 25) g;
GRANT USAGE ON SCHEMA app TO dbcl_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA app TO dbcl_ro;
