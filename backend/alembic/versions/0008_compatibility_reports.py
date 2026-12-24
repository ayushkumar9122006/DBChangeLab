"""Cross-version compatibility reports.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-24 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "dbchangelab_app"
REPORTS = "compatibility_reports"
LINKS = "compatibility_report_scans"


def _cascade(column: str, target: str, table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=op.f(f"fk_{table}_{column}_{target}"), ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        REPORTS,
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("source_kind", sa.String(length=16), nullable=False),
        sa.Column("migration_path", sa.Text(), nullable=True),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("engine", sa.String(length=64), nullable=False),
        sa.Column("analysis_version", sa.String(length=32), nullable=False),
        sa.Column("recommended", sa.String(length=32), nullable=True),
        sa.Column("issue_count", sa.Integer(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        _cascade("org_id", "organizations", REPORTS),
        _cascade("project_id", "projects", REPORTS),
        _cascade("connection_id", "database_connections", REPORTS),
        _cascade("snapshot_id", "schema_snapshots", REPORTS),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f(f"fk_{REPORTS}_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{REPORTS}")),
    )
    for column in ("org_id", "project_id", "connection_id", "snapshot_id"):
        op.create_index(op.f(f"ix_{REPORTS}_{column}"), REPORTS, [column])
    op.create_table(
        LINKS,
        sa.Column("report_id", sa.UUID(), nullable=False),
        sa.Column("scan_id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        _cascade("report_id", REPORTS, LINKS),
        _cascade("scan_id", "source_scans", LINKS),
        _cascade("org_id", "organizations", LINKS),
        sa.PrimaryKeyConstraint("report_id", "scan_id", name=op.f(f"pk_{LINKS}")),
    )
    op.create_index(op.f(f"ix_{LINKS}_scan_id"), LINKS, ["scan_id"])

    # Immutable records: added and deleted, never updated.
    for table in (REPORTS, LINKS):
        op.execute(f"GRANT SELECT, INSERT, DELETE ON {table} TO {APP_ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY {table}_access ON {table}
            USING (org_id = app_current_org_id())
            WITH CHECK (org_id = app_current_org_id());
        """)
    # Every input must belong to the project of the report.
    op.execute(f"""
        CREATE FUNCTION {REPORTS}_same_org() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM database_connections c
                JOIN projects p ON p.id = c.project_id AND p.org_id = c.org_id
                JOIN schema_snapshots s ON s.connection_id = c.id
                WHERE c.id = NEW.connection_id AND s.id = NEW.snapshot_id
                  AND p.id = NEW.project_id AND p.org_id = NEW.org_id
            ) THEN
                RAISE EXCEPTION 'input does not belong to the project of the report';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute(f"""
        CREATE TRIGGER {REPORTS}_same_org BEFORE INSERT ON {REPORTS}
        FOR EACH ROW EXECUTE FUNCTION {REPORTS}_same_org();
    """)
    op.execute(f"""
        CREATE FUNCTION {LINKS}_same_org() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM {REPORTS} r JOIN source_scans s
                  ON s.project_id = r.project_id AND s.org_id = r.org_id
                WHERE r.id = NEW.report_id AND s.id = NEW.scan_id AND r.org_id = NEW.org_id
            ) THEN
                RAISE EXCEPTION 'scan does not belong to the project of the report';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute(f"""
        CREATE TRIGGER {LINKS}_same_org BEFORE INSERT ON {LINKS}
        FOR EACH ROW EXECUTE FUNCTION {LINKS}_same_org();
    """)
    op.execute(f"""
        CREATE FUNCTION {LINKS}_drop_report() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN
            DELETE FROM {REPORTS} WHERE id = OLD.report_id;
            RETURN OLD;
        END $$;
    """)
    op.execute(f"""
        CREATE TRIGGER {LINKS}_drop_report AFTER DELETE ON {LINKS}
        FOR EACH ROW EXECUTE FUNCTION {LINKS}_drop_report();
    """)


def downgrade() -> None:
    op.drop_table(LINKS)
    op.drop_table(REPORTS)
    for name in (f"{LINKS}_drop_report", f"{LINKS}_same_org", f"{REPORTS}_same_org"):
        op.execute(f"DROP FUNCTION IF EXISTS {name}()")
