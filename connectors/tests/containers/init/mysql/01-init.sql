-- Conformance fixture (synthetic credentials, disposable test containers only).
CREATE TABLE conformance.customers (id INT PRIMARY KEY, email VARCHAR(255) NOT NULL UNIQUE, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);
INSERT INTO conformance.customers (id, email)
  WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 25)
  SELECT n, CONCAT('user', n, '@example.test') FROM seq;
CREATE USER 'dbcl_ro'@'%' IDENTIFIED BY 'ro-test-password';  -- gitleaks:allow
GRANT SELECT ON conformance.* TO 'dbcl_ro'@'%';
GRANT SELECT ON performance_schema.events_statements_summary_by_digest TO 'dbcl_ro'@'%';
GRANT SELECT ON performance_schema.table_io_waits_summary_by_index_usage TO 'dbcl_ro'@'%';
