"""Drift alerts and retention on snapshot schedules; signed change passports.

Revision ID: 0022
Revises: 0021
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "snapshot_schedules",
        sa.Column("alert_email", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("snapshot_schedules", sa.Column("webhook_key_id", sa.Uuid()))
    op.add_column("snapshot_schedules", sa.Column("webhook_ciphertext", sa.LargeBinary()))
    op.add_column("snapshot_schedules", sa.Column("webhook_host", sa.String(255)))
    op.add_column("snapshot_schedules", sa.Column("keep_versions", sa.Integer()))
    op.add_column("snapshot_schedules", sa.Column("last_alert_at", sa.DateTime(timezone=True)))
    op.add_column("snapshot_schedules", sa.Column("last_alert_error", sa.String(200)))
    op.create_foreign_key(
        op.f("fk_snapshot_schedules_webhook_key_id_org_data_keys"),
        "snapshot_schedules",
        "org_data_keys",
        ["webhook_key_id"],
        ["id"],
    )
    op.create_check_constraint(
        op.f("ck_snapshot_schedules_keep_range"),
        "snapshot_schedules",
        "keep_versions BETWEEN 2 AND 1000",
    )
    op.add_column("change_passports", sa.Column("signature", sa.String(128)))
    op.add_column("change_passports", sa.Column("signing_key_id", sa.String(16)))


def downgrade() -> None:
    op.drop_column("change_passports", "signing_key_id")
    op.drop_column("change_passports", "signature")
    op.drop_constraint(op.f("ck_snapshot_schedules_keep_range"), "snapshot_schedules")
    for name in (
        "last_alert_error",
        "last_alert_at",
        "keep_versions",
        "webhook_host",
        "webhook_ciphertext",
        "webhook_key_id",
        "alert_email",
    ):
        op.drop_column("snapshot_schedules", name)
