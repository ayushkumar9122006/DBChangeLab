"""Scheduled snapshots, and whether a snapshot differs from the one before it.

Revision ID: 0021
Revises: 0020
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

# The scheduler looks for due schedules across organizations; it says so for one transaction.
_VISIBLE = "org_id = app_current_org_id() OR current_setting('app.scheduler', true) = 'on'"


def upgrade() -> None:
    op.add_column("schema_snapshots", sa.Column("changed_from_previous", sa.Boolean()))
    op.create_table(
        "snapshot_schedules",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("interval_hours", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("connection_id", name=op.f("pk_snapshot_schedules")),
        sa.CheckConstraint(
            "interval_hours BETWEEN 1 AND 720", name=op.f("ck_snapshot_schedules_interval_range")
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["database_connections.id"],
            name=op.f("fk_snapshot_schedules_connection_id_database_connections"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_snapshot_schedules_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_snapshot_schedules_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_snapshot_schedules_created_by_users"),
            ondelete="SET NULL",
        ),
    )
    op.create_index(op.f("ix_snapshot_schedules_org_id"), "snapshot_schedules", ["org_id"])
    op.create_index(
        op.f("ix_snapshot_schedules_next_run_at"), "snapshot_schedules", ["next_run_at"]
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON snapshot_schedules TO dbchangelab_app")
    op.execute("ALTER TABLE snapshot_schedules ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE snapshot_schedules FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY snapshot_schedules_access ON snapshot_schedules USING ({_VISIBLE}) "
        f"WITH CHECK ({_VISIBLE})"
    )
    op.execute(
        """
        CREATE FUNCTION snapshot_schedules_same_org() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM database_connections c
                WHERE c.id = NEW.connection_id AND c.org_id = NEW.org_id
                  AND c.project_id = NEW.project_id
            ) THEN
                RAISE EXCEPTION 'the connection belongs to another project';
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER snapshot_schedules_same_org BEFORE INSERT ON snapshot_schedules "
        "FOR EACH ROW EXECUTE FUNCTION snapshot_schedules_same_org()"
    )


def downgrade() -> None:
    op.drop_table("snapshot_schedules")
    op.execute("DROP FUNCTION IF EXISTS snapshot_schedules_same_org()")
    op.drop_column("schema_snapshots", "changed_from_previous")
