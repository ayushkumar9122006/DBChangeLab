-- Conformance fixture (synthetic credentials, disposable test containers only).
CREATE TABLE conformance.customers (id UInt32, email String) ENGINE = MergeTree ORDER BY id;
INSERT INTO conformance.customers SELECT number + 1, concat('user', toString(number + 1), '@example.test') FROM numbers(25);
CREATE USER dbcl_ro IDENTIFIED BY 'ro-test-password';  -- gitleaks:allow
GRANT SELECT ON conformance.* TO dbcl_ro;
GRANT SELECT ON system.data_skipping_indices TO dbcl_ro;
CREATE USER dbcl_profile IDENTIFIED BY 'ro-test-password' SETTINGS readonly = 1;  -- gitleaks:allow
GRANT SELECT ON conformance.* TO dbcl_profile;
