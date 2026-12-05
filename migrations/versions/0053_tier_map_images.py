"""Tier map images: the illustrated picture of each tier of a City Map, DM and player versions

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-05

Table `tier_map_images`: one row per (`map_id`, `tier_key`, `version`), `version` dm | player
(`ck_tier_map_images_version`), `status` of the latest job pending | done | failed
(`ck_tier_map_images_status`), the WebP picture and its thumbnail, size, sha256, the exact
prompt sent, ratio, model, the DM's marker nudges (JSONB) and the request / generation times.
A row is deleted with its map. The downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tier_map_images",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "map_id",
            sa.Integer(),
            sa.ForeignKey("place_maps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tier_key", sa.String(80), nullable=False),
        sa.Column("version", sa.String(10), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("image", sa.LargeBinary(), nullable=True),
        sa.Column("thumbnail", sa.LargeBinary(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("image_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("ratio", sa.String(10), nullable=False, server_default=""),
        sa.Column("model", sa.String(80), nullable=False, server_default=""),
        sa.Column(
            "nudges", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"
        ),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("map_id", "tier_key", "version", name="uq_tier_map_images_map_id"),
        sa.CheckConstraint("version IN ('dm', 'player')", name="ck_tier_map_images_version"),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'failed')", name="ck_tier_map_images_status"
        ),
    )
    op.create_index("ix_tier_map_images_map_id", "tier_map_images", ["map_id"])


def downgrade() -> None:
    op.drop_index("ix_tier_map_images_map_id", table_name="tier_map_images")
    op.drop_table("tier_map_images")
