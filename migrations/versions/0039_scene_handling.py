"""Scene images handling: held item of a character, NPCs and monsters added to one scene

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-04

Adds `character_visuals.held_item` (what the character may hold, fed by the scene TOML key
`held_item` and sent only when the DM ticks « Weapon drawn » for that scene),
`character_visuals.held_label` (the words of that tick box, TOML key `held_label`) and
`scene_images.extras` (the NPCs and Monster Manual monsters the DM added to that scene only).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "character_visuals",
        sa.Column("held_item", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "character_visuals",
        sa.Column("held_label", sa.String(length=40), nullable=False, server_default=""),
    )
    op.add_column(
        "scene_images",
        sa.Column("extras", postgresql.JSONB(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    op.drop_column("scene_images", "extras")
    op.drop_column("character_visuals", "held_label")
    op.drop_column("character_visuals", "held_item")
