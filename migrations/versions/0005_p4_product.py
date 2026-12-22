"""Persist manual preview requests and project-scoped audit records."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_p4_product"
down_revision: str | None = "0004_p3_preview_requests"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("build_runs", "pull_request_number", existing_type=sa.Integer(), nullable=True)
    op.add_column("preview_requests", sa.Column(
        "desired_state", sa.String(16), nullable=False, server_default="ACTIVE",
    ))
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("target", sa.Uuid(), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "actor", "request_key", name="uq_audit_request"),
    )
    op.create_index("ix_audit_events_project_id", "audit_events", ["project_id"])


def downgrade() -> None:
    # Existing PR builds keep their original PR numbers. Manual records have no P3 equivalent.
    op.execute(sa.text("""
        DELETE FROM preview_requests WHERE id IN
            (SELECT id FROM build_runs WHERE pull_request_number IS NULL)
    """))
    op.execute(sa.text("DELETE FROM build_runs WHERE pull_request_number IS NULL"))
    op.drop_table("audit_events")
    op.drop_column("preview_requests", "desired_state")
    op.alter_column("build_runs", "pull_request_number", existing_type=sa.Integer(), nullable=False)
