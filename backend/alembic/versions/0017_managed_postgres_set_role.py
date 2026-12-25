"""Let a non-superuser owner assume the application role on PostgreSQL 16+.

PostgreSQL 16 gives the creator of a role membership *without* the SET option, so on a
managed server (no superuser) ``SET ROLE dbchangelab_app`` was refused and the
application could not start. 0002 saw the membership and granted nothing.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-25
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE may_set boolean;
        BEGIN
            IF current_setting('server_version_num')::int < 160000 THEN
                RETURN;  -- membership always allowed SET ROLE
            END IF;
            EXECUTE 'SELECT pg_has_role(current_user, ''dbchangelab_app'', ''SET'')'
                INTO may_set;
            IF NOT may_set THEN
                EXECUTE format('GRANT dbchangelab_app TO %I WITH SET TRUE', current_user);
            END IF;
        END $$;
    """)
    # Key rotation re-wraps data keys in place (python -m app.admin rewrap-keys).
    op.execute("GRANT UPDATE (kek_id, wrapped_key) ON org_data_keys TO dbchangelab_app")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (kek_id, wrapped_key) ON org_data_keys FROM dbchangelab_app")
    # The SET grant stays: revoking it would only break the running application.
