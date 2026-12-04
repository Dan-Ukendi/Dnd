"""Place Display text: a read-aloud text per place, and a place played on the TV Display

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-04

Adds `places.display_text` (short, secret-free text the DM reads aloud or puts on the TV; fed
by the structure TOML key `display`) and `scene_settings.display_place_id` (the place whose
Display text the TV shows; SET NULL: deleting the place falls back to the idle screen).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("places", sa.Column("display_text", sa.Text(), nullable=False, server_default=""))
    op.add_column("scene_settings", sa.Column("display_place_id", sa.Integer()))
    op.create_foreign_key(
        "fk_scene_settings_display_place_id",
        "scene_settings",
        "places",
        ["display_place_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_scene_settings_display_place_id", "scene_settings", type_="foreignkey")
    op.drop_column("scene_settings", "display_place_id")
    op.drop_column("places", "display_text")
