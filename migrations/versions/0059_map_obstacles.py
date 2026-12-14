"""Obstacles of the battle maps

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-14

`battle_maps.obstacles`: the squares a creature cannot enter and the thin walls between squares
(`services/obstacles.py`). NULL = nothing recorded: the map is fully open. Imported from
`source/battle-obstacles` or drawn by the DM on the map page.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("battle_maps", sa.Column("obstacles", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    """What the DM drew in the app is deleted."""
    op.drop_column("battle_maps", "obstacles")
