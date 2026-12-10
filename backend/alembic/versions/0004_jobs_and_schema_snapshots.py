"""Background jobs, schema snapshots and schema objects.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "dbchangelab_app"
TABLES = ("background_jobs", "schema_snapshots", "schema_objects")


def upgrade() -> None:
    op.create_table(
        "background_jobs",
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.UUID(), nullable=False),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("progress", sa.Double(), nullable=False),
        sa.Column("progress_message", sa.String(length=200), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("error", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name=op.f("ck_background_jobs_status_value"),
        ),
        sa.CheckConstraint(
            "progress >= 0 AND progress <= 1", name=op.f("ck_background_jobs_progress_range")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_background_jobs_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_background_jobs_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_background_jobs_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_background_jobs")),
    )
    op.create_index(op.f("ix_background_jobs_org_id"), "background_jobs", ["org_id"], unique=False)
    op.create_index(
        op.f("ix_background_jobs_project_id"), "background_jobs", ["project_id"], unique=False
    )
    op.create_index(
        "uq_background_jobs_active_resource",
        "background_jobs",
        ["kind", "resource_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_table(
        "schema_snapshots",
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("adapter_id", sa.String(length=64), nullable=False),
        sa.Column("engine", sa.String(length=64), nullable=False),
        sa.Column("server_version", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("fingerprint_algorithm", sa.String(length=64), nullable=False),
        sa.Column("format_version", sa.Integer(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.Column("object_count", sa.Integer(), nullable=False),
        sa.Column("kinds", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("server", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("scope", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("canonicalization", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("limitations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("adapter_version", sa.String(length=32), nullable=False),
        sa.Column("sdk_version", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Double(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["database_connections.id"],
            name=op.f("fk_schema_snapshots_connection_id_database_connections"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_schema_snapshots_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["background_jobs.id"],
            name=op.f("fk_schema_snapshots_job_id_background_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_schema_snapshots_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_schema_snapshots_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schema_snapshots")),
        sa.UniqueConstraint(
            "connection_id", "version", name=op.f("uq_schema_snapshots_connection_id_version")
        ),
    )
    op.create_index(
        op.f("ix_schema_snapshots_connection_id"),
        "schema_snapshots",
        ["connection_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_schema_snapshots_fingerprint"), "schema_snapshots", ["fingerprint"], unique=False
    )
    op.create_index(
        op.f("ix_schema_snapshots_org_id"), "schema_snapshots", ["org_id"], unique=False
    )
    op.create_index(
        op.f("ix_schema_snapshots_project_id"), "schema_snapshots", ["project_id"], unique=False
    )
    op.create_table(
        "schema_objects",
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("path", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("parent_key", sa.Text(), nullable=True),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("statistics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_schema_objects_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["schema_snapshots.id"],
            name=op.f("fk_schema_objects_snapshot_id_schema_snapshots"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("snapshot_id", "key", name=op.f("pk_schema_objects")),
    )
    op.create_index(
        "ix_schema_objects_kind", "schema_objects", ["snapshot_id", "kind"], unique=False
    )
    op.create_index(
        "ix_schema_objects_parent", "schema_objects", ["snapshot_id", "parent_key"], unique=False
    )

    # Snapshots are immutable history: the application can add and delete, never update.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON background_jobs TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON schema_snapshots TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON schema_objects TO {APP_ROLE}")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY {table}_access ON {table}
            USING (org_id = app_current_org_id())
            WITH CHECK (org_id = app_current_org_id());
        """)
    # Referenced rows must belong to the same organization.
    op.execute("""
        CREATE FUNCTION schema_snapshots_same_org() RETURNS trigger
        LANGUAGE plpgsql AS
        $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM database_connections c WHERE c.id = NEW.connection_id
                           AND c.org_id = NEW.org_id AND c.project_id = NEW.project_id) THEN
                RAISE EXCEPTION 'connection does not belong to the organization and project';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER schema_snapshots_same_org BEFORE INSERT ON schema_snapshots
        FOR EACH ROW EXECUTE FUNCTION schema_snapshots_same_org();
    """)
    op.execute("""
        CREATE FUNCTION schema_objects_same_org() RETURNS trigger
        LANGUAGE plpgsql AS
        $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM schema_snapshots s WHERE s.id = NEW.snapshot_id
                           AND s.org_id = NEW.org_id) THEN
                RAISE EXCEPTION 'snapshot does not belong to the organization';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER schema_objects_same_org BEFORE INSERT ON schema_objects
        FOR EACH ROW EXECUTE FUNCTION schema_objects_same_org();
    """)
    op.execute("""
        CREATE FUNCTION background_jobs_same_org() RETURNS trigger
        LANGUAGE plpgsql AS
        $$ BEGIN
            IF NEW.project_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM projects p WHERE p.id = NEW.project_id AND p.org_id = NEW.org_id
            ) THEN
                RAISE EXCEPTION 'project does not belong to the organization';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER background_jobs_same_org
        BEFORE INSERT OR UPDATE OF org_id, project_id ON background_jobs
        FOR EACH ROW EXECUTE FUNCTION background_jobs_same_org();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS background_jobs_same_org ON background_jobs")
    op.execute("DROP FUNCTION IF EXISTS background_jobs_same_org()")
    op.execute("DROP TRIGGER IF EXISTS schema_objects_same_org ON schema_objects")
    op.execute("DROP FUNCTION IF EXISTS schema_objects_same_org()")
    op.execute("DROP TRIGGER IF EXISTS schema_snapshots_same_org ON schema_snapshots")
    op.execute("DROP FUNCTION IF EXISTS schema_snapshots_same_org()")
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_access ON {table}")
        op.execute(f"REVOKE ALL ON {table} FROM {APP_ROLE}")
    op.drop_index("ix_schema_objects_parent", table_name="schema_objects")
    op.drop_index("ix_schema_objects_kind", table_name="schema_objects")
    op.drop_table("schema_objects")
    op.drop_index(op.f("ix_schema_snapshots_project_id"), table_name="schema_snapshots")
    op.drop_index(op.f("ix_schema_snapshots_org_id"), table_name="schema_snapshots")
    op.drop_index(op.f("ix_schema_snapshots_fingerprint"), table_name="schema_snapshots")
    op.drop_index(op.f("ix_schema_snapshots_connection_id"), table_name="schema_snapshots")
    op.drop_table("schema_snapshots")
    op.drop_index(
        "uq_background_jobs_active_resource",
        table_name="background_jobs",
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.drop_index(op.f("ix_background_jobs_project_id"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_org_id"), table_name="background_jobs")
    op.drop_table("background_jobs")
