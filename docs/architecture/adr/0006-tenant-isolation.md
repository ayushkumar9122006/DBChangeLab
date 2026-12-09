# ADR 0006: Tenant isolation: service-layer scoping plus PostgreSQL row-level security

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

Every query is scoped to an organization in the service layer. As defence in depth, application connections `SET ROLE dbchangelab_app` (non-owner, NOBYPASSRLS) and tenant tables have FORCE'd RLS policies keyed on transaction-local settings `app.current_user_id` / `app.current_org_id`. A missing filter therefore fails closed. Cost: every new tenant table needs explicit grants and policies in its migration.

## Where it lives

`backend/alembic/versions/0002_security_rls_audit.py`, `backend/app/core/db.py`.
