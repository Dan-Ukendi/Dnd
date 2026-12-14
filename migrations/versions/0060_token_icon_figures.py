"""Figures on the battle board

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-14

`token_icons.shape`: a round portrait (`disc`, every picture made before) or a cut-out standing on
its square (`figure`). `notice`: what is wrong with the cut-out. `appearance` and `pose`: the DM's
own wording for the request, empty = the app's.

No grid is drawn over a map any more unless the DM asks: `battle_maps.grid_overlay` goes off.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "token_icons", sa.Column("shape", sa.String(10), server_default="disc", nullable=False)
    )
    op.create_check_constraint("ck_token_icons_shape", "token_icons", "shape IN ('disc', 'figure')")
    for name in ("notice", "appearance", "pose"):
        op.add_column("token_icons", sa.Column(name, sa.Text(), server_default="", nullable=False))
    op.execute("UPDATE battle_maps SET grid_overlay = false")


def downgrade() -> None:
    """The figures stay as pictures, drawn in a disc again; the DM's wording is deleted.
    Generated maps get their grid back."""
    op.execute("UPDATE battle_maps SET grid_overlay = true WHERE generated")
    for name in ("pose", "appearance", "notice"):
        op.drop_column("token_icons", name)
    op.drop_constraint("ck_token_icons_shape", "token_icons", type_="check")
    op.drop_column("token_icons", "shape")
