"""Scene images polish: display state, per-scene options, showings, open-air places

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-04

Adds the state of the Display next to `idle_image_id` (curtain, entrance, mood filter, spotlight
point, journey reel), the per-generation options of a scene (controls, show when ready, title
card, « next beat » parent, idle rotation star), the list of showings read by the journey reel,
and `place_visuals.open_air` (fed by the scene TOML key `open_air`).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _flag(name: str, default: str = "false") -> sa.Column:
    return sa.Column(name, sa.Boolean(), nullable=False, server_default=default)


def upgrade() -> None:
    op.add_column("scene_images", _flag("show_when_ready"))
    op.add_column(
        "scene_images",
        sa.Column("options", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "scene_images",
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey("scene_images.id", ondelete="SET NULL")),
    )
    op.add_column("scene_images", _flag("idle_star"))
    op.add_column("scene_images", _flag("show_title", "true"))
    op.add_column(
        "scene_images", sa.Column("caption", sa.String(200), nullable=False, server_default="")
    )

    op.create_table(
        "scene_showings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "scene_image_id",
            sa.Integer(),
            sa.ForeignKey("scene_images.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "shown_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_scene_showings_scene_image_id", "scene_showings", ["scene_image_id"])

    op.add_column("place_visuals", _flag("open_air"))

    op.add_column("scene_settings", _flag("display_curtain"))
    op.add_column(
        "scene_settings",
        sa.Column("display_entrance", sa.String(10), nullable=False, server_default="fade"),
    )
    op.add_column(
        "scene_settings",
        sa.Column("display_filter", sa.String(12), nullable=False, server_default=""),
    )
    op.add_column("scene_settings", sa.Column("display_focus_x", sa.Integer()))
    op.add_column("scene_settings", sa.Column("display_focus_y", sa.Integer()))
    op.add_column("scene_settings", _flag("display_reel"))
    op.create_check_constraint(
        "ck_scene_settings_entrance",
        "scene_settings",
        "display_entrance IN ('fade', 'black', 'unblur', 'cut')",
    )
    op.create_check_constraint(
        "ck_scene_settings_filter",
        "scene_settings",
        "display_filter IN ('', 'lights_out', 'firelight', 'alarm', 'dream')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_scene_settings_filter", "scene_settings", type_="check")
    op.drop_constraint("ck_scene_settings_entrance", "scene_settings", type_="check")
    for column in (
        "display_reel",
        "display_focus_y",
        "display_focus_x",
        "display_filter",
        "display_entrance",
        "display_curtain",
    ):
        op.drop_column("scene_settings", column)
    op.drop_column("place_visuals", "open_air")
    op.drop_index("ix_scene_showings_scene_image_id", table_name="scene_showings")
    op.drop_table("scene_showings")
    for column in ("caption", "show_title", "idle_star", "parent_id", "options", "show_when_ready"):
        op.drop_column("scene_images", column)
