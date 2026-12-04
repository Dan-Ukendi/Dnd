"""Scene images: place visuals, occupants, NPC and character looks, settings, generated images

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "scene_images",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("place_id", sa.Integer(), sa.ForeignKey("places.id", ondelete="SET NULL")),
        sa.Column("place_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("model", sa.String(100), nullable=False, server_default=""),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("image", sa.LargeBinary()),
        sa.Column("thumbnail", sa.LargeBinary()),
        sa.Column("width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("characters", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("occupants", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("on_display", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'failed')", name="ck_scene_images_status"
        ),
    )
    op.create_index("ix_scene_images_place_id", "scene_images", ["place_id"])

    op.create_table(
        "place_visuals",
        sa.Column(
            "place_id",
            sa.Integer(),
            sa.ForeignKey("places.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("style", sa.String(400), nullable=False, server_default=""),
        sa.Column("exterior", sa.Text(), nullable=False, server_default=""),
        sa.Column("interior", sa.Text(), nullable=False, server_default=""),
        sa.Column("atmosphere", sa.Text(), nullable=False, server_default=""),
        sa.Column("reference_image_id", sa.Integer()),
    )
    op.create_foreign_key(
        "fk_place_visuals_reference_image_id",
        "place_visuals",
        "scene_images",
        ["reference_image_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "place_occupants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "place_id", sa.Integer(), sa.ForeignKey("places.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("npc_id", sa.Integer(), sa.ForeignKey("npcs.id", ondelete="SET NULL")),
        sa.Column("label", sa.String(200), nullable=False, server_default=""),
        sa.Column("appearance", sa.Text(), nullable=False, server_default=""),
        sa.Column("spot", sa.String(300), nullable=False, server_default=""),
        sa.Column("activity", sa.String(300), nullable=False, server_default=""),
        sa.Column("present", sa.Boolean(), nullable=False, server_default="true"),
    )
    op.create_index("ix_place_occupants_place_id", "place_occupants", ["place_id"])

    op.create_table(
        "npc_visuals",
        sa.Column(
            "npc_id", sa.Integer(), sa.ForeignKey("npcs.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("appearance", sa.Text(), nullable=False, server_default=""),
    )

    op.create_table(
        "character_visuals",
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey("characters.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("appearance", sa.Text(), nullable=False, server_default=""),
    )

    op.create_table(
        "scene_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("art_direction", sa.Text(), nullable=False, server_default=""),
        sa.Column("idle_image_id", sa.Integer()),
        sa.CheckConstraint("id = 1", name="ck_scene_settings_single"),
    )
    op.create_foreign_key(
        "fk_scene_settings_idle_image_id",
        "scene_settings",
        "scene_images",
        ["idle_image_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_table("scene_settings")
    op.drop_table("character_visuals")
    op.drop_table("npc_visuals")
    op.drop_index("ix_place_occupants_place_id", table_name="place_occupants")
    op.drop_table("place_occupants")
    op.drop_table("place_visuals")
    op.drop_index("ix_scene_images_place_id", table_name="scene_images")
    op.drop_table("scene_images")
