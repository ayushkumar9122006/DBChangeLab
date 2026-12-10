# ADR 0014: Envelope encryption for external database credentials

- **Status:** Accepted (Phase 2, 2026-12-10)

## Decision

- A key-encryption key (KEK) comes from a `KeyProvider`. Phase 2 ships `LocalKeyProvider`
  (`DBCL_SECRETS_KEK`, base64 of 32 random bytes); cloud KMS providers can implement the same
  protocol later.
- Each organization gets its own 256-bit data key, stored only wrapped by the KEK
  (`org_data_keys`; the application role can insert and select, never update or delete).
- Secrets are AES-256-GCM encrypted with the organization key. The associated data binds each
  ciphertext to `org_id`, `connection_id` and the data-key id, so a ciphertext copied to another
  row or tenant fails authentication.
- Non-secret configuration (`database_connections.config`) and secrets
  (`connection_secrets.ciphertext`) live in separate RLS-protected tables. Secrets are write-only
  in the API: responses list only the *names* of stored secret fields.
- KEK rotation: set a new `DBCL_SECRETS_KEK`/`DBCL_SECRETS_KEK_ID` and keep the old key in
  `DBCL_SECRETS_PREVIOUS_KEKS` so existing data keys still unwrap. Re-wrapping existing data keys
  is not automated yet.
- Without a KEK the platform runs, but storing secrets returns 503.
- The development compose file ships a well-known KEK; startup refuses it in production.

## Rejected alternatives

pgcrypto inside PostgreSQL (key would travel to the database in SQL); a single global data key
(no tenant separation of keys).
