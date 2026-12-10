"""P0 baseline; domain schema is introduced with the P1 project and job model."""

from collections.abc import Sequence

revision: str = "0001_p0_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Establish the initial migration revision without premature domain tables."""


def downgrade() -> None:
    """The baseline contains no application tables to remove."""
