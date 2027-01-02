-- Source for experiments and rehearsals. The account can change only databases named dbcl_exp_...
CREATE DATABASE experiments;
CREATE TABLE experiments.customers (id INT PRIMARY KEY, name VARCHAR(50) NOT NULL);
INSERT INTO experiments.customers
  WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 500)
  SELECT n, CONCAT('customer ', n) FROM seq;
CREATE TABLE experiments.orders (
  id INT AUTO_INCREMENT PRIMARY KEY, customer_id INT NOT NULL, total DECIMAL(10,2) NOT NULL,
  tax DECIMAL(10,2) AS (total * 0.2) STORED, place POINT, extra JSON, raw BLOB,
  created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY orders_customer (customer_id)) ENGINE=InnoDB;
/*!80000 SET SESSION cte_max_recursion_depth = 100000 */;
/*M!100000 SET SESSION max_recursive_iterations = 100000 */;
INSERT INTO experiments.orders (customer_id, total, place, extra, raw)
  WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 60000)
  SELECT n % 500 + 1, n / 7, POINT(n, n), JSON_OBJECT('n', n), UNHEX('00ff') FROM seq;
CREATE TABLE experiments.notes (id INT PRIMARY KEY, customer_id INT,
  CONSTRAINT notes_customer FOREIGN KEY (customer_id) REFERENCES experiments.customers (id));
CREATE VIEW experiments.a_big AS SELECT 1 AS id;
CREATE VIEW experiments.b_orders AS SELECT id, total FROM experiments.orders WHERE total > 100;
ALTER VIEW experiments.a_big AS SELECT id FROM experiments.b_orders WHERE total > 1000;
CREATE USER 'dbcl_exp'@'%' IDENTIFIED BY 'exp-test-password';  -- gitleaks:allow
GRANT SELECT, SHOW VIEW ON experiments.* TO 'dbcl_exp'@'%';
GRANT ALL PRIVILEGES ON `dbcl\_exp\_%`.* TO 'dbcl_exp'@'%';
