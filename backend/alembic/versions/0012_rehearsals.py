"""Failure rehearsals, stored with experiments.

Revision ID: 0012
Revises: 0011
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Grants, row-level security and the same-project trigger already cover the table.
    op.add_column(
        "experiments",
        sa.Column("kind", sa.String(16), nullable=False, server_default="experiment"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM experiments WHERE kind <> 'experiment'")
    op.drop_column("experiments", "kind")
