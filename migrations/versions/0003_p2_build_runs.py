"""Record project-scoped build attempts and immutable image results."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_p2_build_runs"
down_revision: str | None = "0002_p1_github_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "build_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("pull_request_number", sa.Integer(), nullable=False),
        sa.Column("sha", sa.String(40), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("config_hash", sa.String(64)),
        sa.Column("result", sa.JSON()),
        sa.Column("failure_code", sa.String(64)),
        sa.Column("failure_log", sa.Text()),
    )
    op.create_index("ix_build_runs_project_id", "build_runs", ["project_id"])


def downgrade() -> None:
    op.drop_table("build_runs")
