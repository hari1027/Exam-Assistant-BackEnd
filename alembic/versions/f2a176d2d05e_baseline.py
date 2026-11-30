"""baseline

Revision ID: f2a176d2d05e
Revises:
Create Date: 2026-11-09 12:11:00.826185

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "f2a176d2d05e"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
