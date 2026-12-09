"""Security layer: application role, grants, row-level security, append-only audit.

The application connects and then assumes the non-owner role ``dbchangelab_app``
(``SET ROLE``). Tenant tables carry RLS policies keyed on two transaction-local
settings set by the backend:

* ``app.current_user_id`` — the authenticated user
* ``app.current_org_id``  — the organization being accessed

RLS is defence in depth: the service layer already scopes every query by
organization; these policies make a missing filter fail closed.

Every future migration that adds a tenant table must add grants and policies
for it explicitly (no default privileges are used, so nothing is exposed by
accident).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "dbchangelab_app"


def upgrade() -> None:
    op.execute(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
            END IF;
        END $$;
    """)
    # Allow the migration/connection user to SET ROLE to the application role.
    op.execute(f"""
        DO $$
        BEGIN
            IF NOT pg_has_role(current_user, '{APP_ROLE}', 'MEMBER') THEN
                EXECUTE format('GRANT {APP_ROLE} TO %I', current_user);
            END IF;
        END $$;
    """)
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON users, user_sessions, organizations, "
        f"memberships, projects TO {APP_ROLE}"
    )
    op.execute(f"GRANT SELECT, INSERT ON audit_events TO {APP_ROLE}")

    op.execute("""
        CREATE FUNCTION app_current_user_id() RETURNS uuid
        LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.current_user_id', true), '')::uuid $$;
    """)
    op.execute("""
        CREATE FUNCTION app_current_org_id() RETURNS uuid
        LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid $$;
    """)

    for table in ("organizations", "memberships", "projects", "audit_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    # memberships: a user sees their own memberships (to list their organizations)
    # and all memberships of the organization currently being accessed.
    op.execute("""
        CREATE POLICY memberships_access ON memberships
        USING (org_id = app_current_org_id() OR user_id = app_current_user_id())
        WITH CHECK (org_id = app_current_org_id());
    """)
    op.execute("""
        CREATE POLICY organizations_access ON organizations
        USING (
            id = app_current_org_id()
            OR id IN (SELECT m.org_id FROM memberships m WHERE m.user_id = app_current_user_id())
        )
        WITH CHECK (id = app_current_org_id());
    """)
    op.execute("""
        CREATE POLICY projects_access ON projects
        USING (org_id = app_current_org_id())
        WITH CHECK (org_id = app_current_org_id());
    """)
    # Platform-level events (login, register) have no organization: insertable, but not
    # readable through the application role.
    op.execute("""
        CREATE POLICY audit_events_access ON audit_events
        USING (org_id = app_current_org_id())
        WITH CHECK (org_id IS NULL OR org_id = app_current_org_id());
    """)

    op.execute("""
        CREATE FUNCTION audit_events_immutable() RETURNS trigger
        LANGUAGE plpgsql AS
        $$ BEGIN RAISE EXCEPTION 'audit_events is append-only'; END $$;
    """)
    op.execute("""
        CREATE TRIGGER audit_events_no_update_delete
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION audit_events_immutable();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_events_no_update_delete ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS audit_events_immutable()")
    op.execute("DROP POLICY IF EXISTS audit_events_access ON audit_events")
    op.execute("DROP POLICY IF EXISTS projects_access ON projects")
    op.execute("DROP POLICY IF EXISTS organizations_access ON organizations")
    op.execute("DROP POLICY IF EXISTS memberships_access ON memberships")
    for table in ("organizations", "memberships", "projects", "audit_events"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP FUNCTION IF EXISTS app_current_org_id()")
    op.execute("DROP FUNCTION IF EXISTS app_current_user_id()")
    op.execute(
        f"REVOKE ALL ON users, user_sessions, organizations, memberships, projects, "
        f"audit_events FROM {APP_ROLE}"
    )
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {APP_ROLE}")
    # The role itself is cluster-wide and may be used by other databases; it is kept.
