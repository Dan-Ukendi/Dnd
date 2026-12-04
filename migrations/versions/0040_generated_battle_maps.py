"""Generated battle maps: place, prompt, job status and grid overlay on battle_maps

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-04

`battle_maps` stays the single table a battle uses. A map generated for the adventure with the
image model carries `generated`, its `place_id` (NULL = a place typed by the DM), the `prompt`
sent, the DM's `note`, the `options` ticked, and the job `status` / `error` (a pending or
failed row holds an empty image). `grid_overlay` asks the boards to draw the grid from `cols`
and `rows`: true for generated maps (their picture has no printed grid), false for the library.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("battle_maps", sa.Column("place_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_battle_maps_place_id_places",
        "battle_maps",
        "places",
        ["place_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_battle_maps_place_id", "battle_maps", ["place_id"])
    op.add_column(
        "battle_maps",
        sa.Column("generated", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "battle_maps",
        sa.Column("grid_overlay", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "battle_maps",
        sa.Column("status", sa.String(length=10), nullable=False, server_default="done"),
    )
    op.add_column("battle_maps", sa.Column("error", sa.Text(), nullable=False, server_default=""))
    op.add_column("battle_maps", sa.Column("prompt", sa.Text(), nullable=False, server_default=""))
    op.add_column("battle_maps", sa.Column("note", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "battle_maps",
        sa.Column("options", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.create_check_constraint(
        "ck_battle_maps_status", "battle_maps", "status IN ('pending', 'done', 'failed')"
    )


def downgrade() -> None:
    # Maps without a picture cannot live in the older schema; battles never use them.
    op.execute("DELETE FROM battle_maps WHERE status <> 'done'")
    op.drop_constraint("ck_battle_maps_status", "battle_maps", type_="check")
    op.drop_column("battle_maps", "options")
    op.drop_column("battle_maps", "note")
    op.drop_column("battle_maps", "prompt")
    op.drop_column("battle_maps", "error")
    op.drop_column("battle_maps", "status")
    op.drop_column("battle_maps", "grid_overlay")
    op.drop_column("battle_maps", "generated")
    op.drop_index("ix_battle_maps_place_id", table_name="battle_maps")
    op.drop_constraint("fk_battle_maps_place_id_places", "battle_maps", type_="foreignkey")
    op.drop_column("battle_maps", "place_id")
