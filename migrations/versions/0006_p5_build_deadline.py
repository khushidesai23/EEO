"""Persist the build deadline so a stopped worker cannot leave a run active forever."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_p5_build_deadline"
down_revision: str | None = "0005_p4_product"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("build_runs", sa.Column("deadline_at", sa.DateTime(timezone=True)))
    op.execute(sa.text("""
        UPDATE build_runs SET deadline_at = started_at + INTERVAL '20 minutes'
        WHERE state = 'running'
    """))


def downgrade() -> None:
    op.drop_column("build_runs", "deadline_at")
