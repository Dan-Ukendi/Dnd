"""Shops: catalogues the DM opens for the players during a session

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "shops",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("keeper", sa.String(200), nullable=False, server_default=""),
        sa.Column("is_open", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("opened_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("key", name="uq_shops_key"),
    )
    op.create_table(
        "shop_sections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "shop_id", sa.Integer(), sa.ForeignKey("shops.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_shop_sections_shop_id", "shop_sections", ["shop_id"])
    op.create_table(
        "shop_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "section_id",
            sa.Integer(),
            sa.ForeignKey("shop_sections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("price", sa.String(100), nullable=False),
        sa.Column("category", sa.String(200), nullable=False, server_default=""),
        sa.Column("rarity", sa.String(20), nullable=False, server_default=""),
        sa.Column("attunement", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("stock", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.CheckConstraint(
            "rarity IN ('', 'Common', 'Uncommon', 'Rare', 'Very Rare', 'Legendary')",
            name="ck_shop_items_rarity",
        ),
    )
    op.create_index("ix_shop_items_section_id", "shop_items", ["section_id"])


def downgrade() -> None:
    op.drop_index("ix_shop_items_section_id", table_name="shop_items")
    op.drop_table("shop_items")
    op.drop_index("ix_shop_sections_shop_id", table_name="shop_sections")
    op.drop_table("shop_sections")
    op.drop_table("shops")
