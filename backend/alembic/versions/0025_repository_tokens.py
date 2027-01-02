"""An access token for a private repository, encrypted.

Revision ID: 0025
Revises: 0024
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("source_repositories", sa.Column("token_key_id", sa.Uuid()))
    op.add_column("source_repositories", sa.Column("token_ciphertext", sa.LargeBinary()))
    op.create_foreign_key(
        op.f("fk_source_repositories_token_key_id_org_data_keys"),
        "source_repositories",
        "org_data_keys",
        ["token_key_id"],
        ["id"],
    )


def downgrade() -> None:
    for name in ("token_ciphertext", "token_key_id"):
        op.drop_column("source_repositories", name)
