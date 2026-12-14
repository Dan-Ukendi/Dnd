"""Battle tokens face their nearest enemy

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-14

`battle_tokens.turned`: the side the DM chose for a token (left or right), kept until that token
moves; empty = the app turns it toward its nearest enemy, which every existing token starts with.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0061"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "battle_tokens", sa.Column("turned", sa.String(5), server_default="", nullable=False)
    )
    op.create_check_constraint(
        "ck_battle_tokens_turned", "battle_tokens", "turned IN ('', 'left', 'right')"
    )


def downgrade() -> None:
    """Each token keeps the last side it showed (`facing`); the DM's choices are deleted."""
    op.drop_constraint("ck_battle_tokens_turned", "battle_tokens", type_="check")
    op.drop_column("battle_tokens", "turned")
