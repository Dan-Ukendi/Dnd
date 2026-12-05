"""Place maps: given to the players or kept by the DM

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-05

Adds `place_maps.visibility` (`mj` default | `joueurs`, check `ck_place_maps_visibility`) and
`place_maps.given_at` (nullable: when the DM gave the map). The downgrade drops both.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "place_maps",
        sa.Column("visibility", sa.String(10), nullable=False, server_default="mj"),
    )
    op.add_column("place_maps", sa.Column("given_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_place_maps_visibility", "place_maps", "visibility IN ('mj', 'joueurs')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_place_maps_visibility", "place_maps", type_="check")
    op.drop_column("place_maps", "given_at")
    op.drop_column("place_maps", "visibility")
