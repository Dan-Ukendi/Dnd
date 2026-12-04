"""Session Recap on the TV Display: which recap is played and on which screen

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-04

Adds the live state of a Session Recap played on the TV Display next to the other Display
state of `scene_settings`: `display_recap_id` (SET NULL: deleting the recap falls back to the
idle screen) and `display_recap_index` (0-based screen; the last one is the end screen).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("scene_settings", sa.Column("display_recap_id", sa.Integer()))
    op.create_foreign_key(
        "fk_scene_settings_display_recap_id",
        "scene_settings",
        "session_recaps",
        ["display_recap_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "scene_settings",
        sa.Column("display_recap_index", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_scene_settings_recap_index", "scene_settings", "display_recap_index >= 0"
    )


def downgrade() -> None:
    op.drop_constraint("ck_scene_settings_recap_index", "scene_settings", type_="check")
    op.drop_column("scene_settings", "display_recap_index")
    op.drop_constraint("fk_scene_settings_display_recap_id", "scene_settings", type_="foreignkey")
    op.drop_column("scene_settings", "display_recap_id")
