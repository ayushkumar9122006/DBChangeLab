"""External database connections, encrypted secrets and organization data keys.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "dbchangelab_app"
TABLES = ("org_data_keys", "database_connections", "connection_secrets")


def upgrade() -> None:
    op.create_table(
        "org_data_keys",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("kek_id", sa.String(length=64), nullable=False),
        sa.Column("wrapped_key", sa.LargeBinary(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            ondelete="CASCADE",
            name=op.f("fk_org_data_keys_org_id_organizations"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_org_data_keys")),
    )
    op.create_index(op.f("ix_org_data_keys_org_id"), "org_data_keys", ["org_id"])

    op.create_table(
        "database_connections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("adapter_id", sa.String(length=64), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "secret_fields",
            postgresql.ARRAY(sa.String(length=64)),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_ok", sa.Boolean(), nullable=True),
        sa.Column("last_test_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "environment IN ('development', 'test', 'staging', 'production')",
            name=op.f("ck_database_connections_environment_class"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            ondelete="SET NULL",
            name=op.f("fk_database_connections_created_by_users"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            ondelete="CASCADE",
            name=op.f("fk_database_connections_org_id_organizations"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="CASCADE",
            name=op.f("fk_database_connections_project_id_projects"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_database_connections")),
        sa.UniqueConstraint(
            "project_id", "name", name=op.f("uq_database_connections_project_id_name")
        ),
    )
    op.create_index(op.f("ix_database_connections_org_id"), "database_connections", ["org_id"])
    op.create_index(
        op.f("ix_database_connections_project_id"), "database_connections", ["project_id"]
    )

    op.create_table(
        "connection_secrets",
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("data_key_id", sa.UUID(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["database_connections.id"],
            ondelete="CASCADE",
            name=op.f("fk_connection_secrets_connection_id_database_connections"),
        ),
        sa.ForeignKeyConstraint(
            ["data_key_id"],
            ["org_data_keys.id"],
            name=op.f("fk_connection_secrets_data_key_id_org_data_keys"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            ondelete="CASCADE",
            name=op.f("fk_connection_secrets_org_id_organizations"),
        ),
        sa.PrimaryKeyConstraint("connection_id", name=op.f("pk_connection_secrets")),
    )
    op.create_index(op.f("ix_connection_secrets_org_id"), "connection_secrets", ["org_id"])

    # Grants: data keys are never updated or deleted by the application (only created and
    # read); rotation adds new keys.
    op.execute(f"GRANT SELECT, INSERT ON org_data_keys TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON database_connections TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON connection_secrets TO {APP_ROLE}")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY {table}_access ON {table}
            USING (org_id = app_current_org_id())
            WITH CHECK (org_id = app_current_org_id());
        """)
    # A connection's project must belong to the same organization.
    op.execute("""
        CREATE FUNCTION database_connections_same_org() RETURNS trigger
        LANGUAGE plpgsql AS
        $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id
                           AND p.org_id = NEW.org_id) THEN
                RAISE EXCEPTION 'project does not belong to the organization';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER database_connections_same_org
        BEFORE INSERT OR UPDATE OF org_id, project_id ON database_connections
        FOR EACH ROW EXECUTE FUNCTION database_connections_same_org();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS database_connections_same_org ON database_connections")
    op.execute("DROP FUNCTION IF EXISTS database_connections_same_org()")
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_access ON {table}")
        op.execute(f"REVOKE ALL ON {table} FROM {APP_ROLE}")
    op.drop_index(op.f("ix_connection_secrets_org_id"), table_name="connection_secrets")
    op.drop_table("connection_secrets")
    op.drop_index(op.f("ix_database_connections_project_id"), table_name="database_connections")
    op.drop_index(op.f("ix_database_connections_org_id"), table_name="database_connections")
    op.drop_table("database_connections")
    op.drop_index(op.f("ix_org_data_keys_org_id"), table_name="org_data_keys")
    op.drop_table("org_data_keys")
