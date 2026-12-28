"""Here and Now: the switch that shows the time and place to the players

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-28

`campaign_present.show_players` (OFF by default): when the DM turns it on, the players' phones and
the idle TV Display show the campaign moment and, only through the player visibility of places,
where the party is; the player maps get « You are here » and « Visited » marks.

No data: the switch starts off, so nothing changes for the players.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0071"
down_revision: str | None = "0070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "campaign_present",
        sa.Column("show_players", sa.Boolean(), server_default="false", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("campaign_present", "show_players")
