"""Purchases: what characters bought in shops (coins spent, stock sold), app-owned

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "character_purchases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey("characters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("shops.id", ondelete="SET NULL")),
        sa.Column("shop_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("item_name", sa.String(200), nullable=False),
        sa.Column("category", sa.String(200), nullable=False, server_default=""),
        sa.Column("rarity", sa.String(20), nullable=False, server_default=""),
        sa.Column("attunement", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("price", sa.String(100), nullable=False, server_default=""),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("cost_copper", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pool_key", sa.String(200), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("quantity >= 1", name="ck_character_purchases_quantity"),
        sa.CheckConstraint("cost_copper >= 0", name="ck_character_purchases_cost"),
    )
    op.create_index("ix_character_purchases_character_id", "character_purchases", ["character_id"])
    op.create_index("ix_character_purchases_shop_id", "character_purchases", ["shop_id"])


def downgrade() -> None:
    op.drop_index("ix_character_purchases_shop_id", table_name="character_purchases")
    op.drop_index("ix_character_purchases_character_id", table_name="character_purchases")
    op.drop_table("character_purchases")
