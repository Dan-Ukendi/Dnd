"""Shops know where they stand and what they sell: `shops.place_id` and `shops.shop_type`

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-10

The DM's Shops tab is organised by location (city, then level or district, then type of shop).
`place_id` points at the place the shop stands in (SET NULL when the place is deleted) and
`shop_type` files it under one of `SHOP_TYPES` ('' = not filed). Both come from the shop TOML
(`place`, `type`); existing shops keep NULL / '' until their file is re-imported.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("shops", sa.Column("place_id", sa.Integer(), nullable=True))
    op.add_column(
        "shops",
        sa.Column("shop_type", sa.String(length=20), nullable=False, server_default=""),
    )
    op.create_foreign_key(
        "fk_shops_place_id_places", "shops", "places", ["place_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_shops_place_id", "shops", ["place_id"])
    op.create_check_constraint(
        "ck_shops_shop_type",
        "shops",
        "shop_type IN ('', 'general', 'gear', 'arms', 'alchemist', 'magic', 'scrolls', "
        "'tools', 'mounts', 'food', 'services', 'black-market')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_shops_shop_type", "shops", type_="check")
    op.drop_index("ix_shops_place_id", table_name="shops")
    op.drop_constraint("fk_shops_place_id_places", "shops", type_="foreignkey")
    op.drop_column("shops", "shop_type")
    op.drop_column("shops", "place_id")
