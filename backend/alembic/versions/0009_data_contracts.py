"""Data contracts, contract versions and contract runs.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-24 22:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "dbchangelab_app"
# table -> (privileges, condition a new row must meet)
TABLES = {
    "data_contracts": (
        "SELECT, INSERT, UPDATE",
        "SELECT 1 FROM projects p WHERE p.id = NEW.project_id AND p.org_id = NEW.org_id",
    ),
    "data_contract_versions": (
        "SELECT, INSERT",
        "SELECT 1 FROM data_contracts c WHERE c.id = NEW.contract_id AND c.org_id = NEW.org_id",
    ),
    "contract_runs": (
        "SELECT, INSERT, DELETE",
        "SELECT 1 FROM database_connections c WHERE c.id = NEW.connection_id "
        "AND c.project_id = NEW.project_id AND c.org_id = NEW.org_id",
    ),
}


def _uuid(
    name: str, target: str | None, table: str, *, nullable: bool = False, ondelete: str = "CASCADE"
) -> list[sa.schema.SchemaItem]:
    items: list[sa.schema.SchemaItem] = [sa.Column(name, sa.UUID(), nullable=nullable)]
    if target:
        items.append(
            sa.ForeignKeyConstraint(
                [name],
                [f"{target}.id"],
                name=op.f(f"fk_{table}_{name}_{target}"),
                ondelete=ondelete,
            )
        )
    return items


def _created() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    t = "data_contracts"
    op.create_table(
        t,
        sa.Column("id", sa.UUID(), nullable=False),
        *_uuid("org_id", "organizations", t),
        *_uuid("project_id", "projects", t),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("table_name", sa.String(257), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        *_uuid("created_by", "users", t, nullable=True, ondelete="SET NULL"),
        _created(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("project_id", "name", name=op.f(f"uq_{t}_project_id_name")),
    )
    op.create_index(op.f(f"ix_{t}_org_id"), t, ["org_id"])
    t = "data_contract_versions"
    op.create_table(
        t,
        sa.Column("id", sa.UUID(), nullable=False),
        *_uuid("org_id", "organizations", t),
        *_uuid("contract_id", "data_contracts", t),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("rule", postgresql.JSONB(), nullable=False),
        *_uuid("created_by", "users", t, nullable=True, ondelete="SET NULL"),
        _created(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("contract_id", "version", name=op.f(f"uq_{t}_contract_id_version")),
    )
    t = "contract_runs"
    op.create_table(
        t,
        sa.Column("id", sa.UUID(), nullable=False),
        *_uuid("org_id", "organizations", t),
        *_uuid("project_id", "projects", t),
        *_uuid("connection_id", "database_connections", t),
        *_uuid("job_id", "background_jobs", t, nullable=True, ondelete="SET NULL"),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("engine", sa.String(64), nullable=False),
        sa.Column("server_version", sa.String(128), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("counts", postgresql.JSONB(), nullable=False),
        sa.Column("results", postgresql.JSONB(), nullable=False),
        *_uuid("created_by", "users", t, nullable=True, ondelete="SET NULL"),
        _created(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
    )
    for column in ("org_id", "project_id", "connection_id"):
        op.create_index(op.f(f"ix_{t}_{column}"), t, [column])

    for table, (privileges, condition) in TABLES.items():
        op.execute(f"GRANT {privileges} ON {table} TO {APP_ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY {table}_access ON {table}
            USING (org_id = app_current_org_id())
            WITH CHECK (org_id = app_current_org_id());
        """)
        op.execute(f"""
            CREATE FUNCTION {table}_same_org() RETURNS trigger LANGUAGE plpgsql AS
            $$ BEGIN
                IF NOT EXISTS ({condition}) THEN
                    RAISE EXCEPTION 'parent does not belong to the organization';
                END IF;
                RETURN NEW;
            END $$;
        """)
        op.execute(f"""
            CREATE TRIGGER {table}_same_org BEFORE INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION {table}_same_org();
        """)


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
        op.execute(f"DROP FUNCTION IF EXISTS {table}_same_org()")
