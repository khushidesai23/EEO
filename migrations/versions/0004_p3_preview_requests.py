"""Persist local PR deployment requests and feedback progress."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_p3_preview_requests"
down_revision: str | None = "0003_p2_build_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "preview_requests",
        sa.Column("id", sa.Uuid(), sa.ForeignKey("build_runs.id"), primary_key=True),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        sa.Column("endpoints", sa.JSON()),
        sa.Column("feedback_state", sa.String(16)),
        sa.Column("feedback_attempts", sa.Integer(), nullable=False),
        sa.Column("feedback_after", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_preview_requests_state", "preview_requests", ["state"])


def downgrade() -> None:
    op.drop_table("preview_requests")
