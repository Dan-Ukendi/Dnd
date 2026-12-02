"""Portraits attached to a played character that has no World Anvil article

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "media_assets",
        sa.Column("character_id", sa.Integer(), sa.ForeignKey("characters.id", ondelete="CASCADE")),
    )
    op.create_index("ix_media_assets_character_id", "media_assets", ["character_id"])
    op.create_unique_constraint(
        "uq_media_assets_character_role", "media_assets", ["character_id", "role"]
    )


def downgrade() -> None:
    op.execute("DELETE FROM media_assets WHERE character_id IS NOT NULL")
    op.drop_constraint("uq_media_assets_character_role", "media_assets", type_="unique")
    op.drop_index("ix_media_assets_character_id", "media_assets")
    op.drop_column("media_assets", "character_id")
