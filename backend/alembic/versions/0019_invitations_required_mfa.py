"""Email invitations, and organizations that require two-factor authentication.

Revision ID: 0019
Revises: 0018
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

ROLES = "'owner','admin','maintainer','analyst','viewer'"


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("require_mfa", sa.Boolean(), server_default="false", nullable=False),
    )
    op.create_table(
        "org_invitations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("invited_by", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_org_invitations")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_org_invitations_token_hash")),
        sa.CheckConstraint(f"role IN ({ROLES})", name=op.f("ck_org_invitations_valid_role")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_org_invitations_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by"],
            ["users.id"],
            name=op.f("fk_org_invitations_invited_by_users"),
            ondelete="SET NULL",
        ),
    )
    op.create_index(op.f("ix_org_invitations_org_id"), "org_invitations", ["org_id"])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON org_invitations TO dbchangelab_app")
    op.execute("ALTER TABLE org_invitations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE org_invitations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY org_invitations_access ON org_invitations "
        "USING (org_id = app_current_org_id()) WITH CHECK (org_id = app_current_org_id())"
    )


def downgrade() -> None:
    op.drop_table("org_invitations")
    op.drop_column("organizations", "require_mfa")
