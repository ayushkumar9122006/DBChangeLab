// Conformance fixture (synthetic credentials, disposable test containers only).
const app = db.getSiblingDB("conformance");
app.customers.insertMany(
  Array.from({ length: 25 }, (_, i) => ({ _id: i + 1, email: `user${i + 1}@example.test` }))
);
app.customers.createIndex({ email: 1 }, { unique: true });
app.createUser({ user: "dbcl_ro", pwd: "ro-test-password", roles: [{ role: "read", db: "conformance" }] }); // gitleaks:allow
