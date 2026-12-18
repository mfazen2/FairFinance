"""baseline

Revision ID: 20261209_0001
Revises:
Create Date: 2026-12-09 00:00:00

Phase 0 establishes the migration chain only. Phase 1 adds the first tables.
"""

from collections.abc import Sequence

revision: str = "20261209_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
