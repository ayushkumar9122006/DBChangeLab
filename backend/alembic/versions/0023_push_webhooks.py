"""The secret of a repository's push webhook.

Revision ID: 0023
Revises: 0022
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("source_repositories", sa.Column("webhook_key_id", sa.Uuid()))
    op.add_column("source_repositories", sa.Column("webhook_ciphertext", sa.LargeBinary()))
    op.add_column(
        "source_repositories", sa.Column("webhook_received_at", sa.DateTime(timezone=True))
    )
    op.create_foreign_key(
        op.f("fk_source_repositories_webhook_key_id_org_data_keys"),
        "source_repositories",
        "org_data_keys",
        ["webhook_key_id"],
        ["id"],
    )


def downgrade() -> None:
    for name in ("webhook_received_at", "webhook_ciphertext", "webhook_key_id"):
        op.drop_column("source_repositories", name)
