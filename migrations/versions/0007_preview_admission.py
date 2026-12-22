"""Fence lifecycle changes and persist runtime capacity reservations."""

import sqlalchemy as sa
from alembic import op

revision = "0007_preview_admission"
down_revision = "0006_p5_build_deadline"


def upgrade() -> None:
    op.add_column("preview_requests", sa.Column(
        "control_version", sa.Integer(), nullable=False, server_default="0",
    ))
    op.add_column("preview_requests", sa.Column("admitted_at", sa.DateTime(timezone=True)))
    op.add_column("preview_requests", sa.Column("reason_code", sa.String(64)))
    op.execute("UPDATE preview_requests SET admitted_at = submitted_at "
               "WHERE submitted_at IS NOT NULL")


def downgrade() -> None:
    op.drop_column("preview_requests", "reason_code")
    op.drop_column("preview_requests", "admitted_at")
    op.drop_column("preview_requests", "control_version")
