"""Post-deployment verifications.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-25 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "dbchangelab_app"
T = "verifications"


def _fk(name: str, target: str, ondelete: str = "CASCADE") -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [name], [f"{target}.id"], name=op.f(f"fk_{T}_{name}_{target}"), ondelete=ondelete
    )


def upgrade() -> None:
    op.create_table(
        T,
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("assessment_id", sa.UUID(), nullable=False),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column("baseline", postgresql.JSONB(), nullable=False),
        sa.Column("runs", postgresql.JSONB(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
            nullable=False,
        ),
        _fk("org_id", "organizations"),
        _fk("project_id", "projects"),
        _fk("connection_id", "database_connections"),
        _fk("assessment_id", "risk_assessments"),
        _fk("created_by", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{T}")),
    )  # fmt: skip
    for column in ("org_id", "project_id", "connection_id", "assessment_id"):
        op.create_index(op.f(f"ix_{T}_{column}"), T, [column])
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {T} TO {APP_ROLE}")
    op.execute(f"ALTER TABLE {T} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {T} FORCE ROW LEVEL SECURITY")
    op.execute(f"""
        CREATE POLICY {T}_access ON {T}
        USING (org_id = app_current_org_id())
        WITH CHECK (org_id = app_current_org_id());
    """)
    op.execute(f"""
        CREATE FUNCTION {T}_same_org() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM database_connections c WHERE c.id = NEW.connection_id
                           AND c.project_id = NEW.project_id AND c.org_id = NEW.org_id)
               OR NOT EXISTS (SELECT 1 FROM risk_assessments a WHERE a.id = NEW.assessment_id
                              AND a.connection_id = NEW.connection_id) THEN
                RAISE EXCEPTION 'parent does not belong to the organization';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute(f"""
        CREATE TRIGGER {T}_same_org BEFORE INSERT ON {T}
        FOR EACH ROW EXECUTE FUNCTION {T}_same_org();
    """)


def downgrade() -> None:
    op.drop_table(T)
    op.execute(f"DROP FUNCTION IF EXISTS {T}_same_org()")
