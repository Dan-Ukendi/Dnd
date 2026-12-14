"""Players see what their character sees

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-14

`battles.sight`: `line` = a player's map shows what is in the line of sight of their character,
`all` = the whole map. Every existing battle starts with `line`.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "battles", sa.Column("sight", sa.String(10), server_default="line", nullable=False)
    )
    op.create_check_constraint("ck_battles_sight", "battles", "sight IN ('line', 'all')")


def downgrade() -> None:
    """The DM's choice of each battle is deleted."""
    op.drop_constraint("ck_battles_sight", "battles", type_="check")
    op.drop_column("battles", "sight")
