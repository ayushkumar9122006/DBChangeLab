-- Conformance fixture: a read-only account and a small dataset.
-- Synthetic credentials for disposable test containers only.
CREATE ROLE dbcl_ro LOGIN PASSWORD 'ro-test-password';  -- gitleaks:allow
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA app;
CREATE TABLE app.customers (id int PRIMARY KEY, email text NOT NULL UNIQUE, created_at timestamptz NOT NULL DEFAULT now());
INSERT INTO app.customers (id, email) SELECT g, 'user' || g || '@example.test' FROM generate_series(1, 25) g;
GRANT CONNECT ON DATABASE conformance TO dbcl_ro;
GRANT USAGE ON SCHEMA app TO dbcl_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA app TO dbcl_ro;
CREATE EXTENSION pg_stat_statements;
GRANT pg_read_all_stats TO dbcl_ro;
-- Experiments clone this database; the account owns it and has no server-wide powers.
CREATE ROLE dbcl_exp LOGIN CREATEDB PASSWORD 'exp-test-password';  -- gitleaks:allow
CREATE DATABASE experiments OWNER dbcl_exp;
\connect experiments
SET ROLE dbcl_exp;
CREATE TABLE orders (id serial PRIMARY KEY, customer_id int, status text);
INSERT INTO orders (customer_id, status) SELECT g % 1000, 'paid' FROM generate_series(1, 100000) g;
CREATE INDEX orders_customer ON orders (customer_id);
