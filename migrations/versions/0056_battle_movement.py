"""Movement on the battle board: rounds and pause on `battles`, one turn's movement on the tokens

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-13

`battles.round_number` (0 = free movement, 1 and more = rounds) and `battles.moves_paused` (players
cannot move). On `battle_tokens`: `trail` (the legs moved this round: where the token stood, its
facing, the cost in feet, who moved it), `dashes` (0 to 2), `move_mode` ('' = the plain Speed, else
a special speed) and `speed_override` (the DM's Set Speed, in feet). Existing battles start in free
movement with nothing spent.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "battles", sa.Column("round_number", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "battles", sa.Column("moves_paused", sa.Boolean(), nullable=False, server_default="false")
    )
    op.create_check_constraint("ck_battles_round_number", "battles", "round_number >= 0")
    op.add_column(
        "battle_tokens",
        sa.Column(
            "trail",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
    )
    op.add_column(
        "battle_tokens", sa.Column("dashes", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "battle_tokens",
        sa.Column("move_mode", sa.String(length=10), nullable=False, server_default=""),
    )
    op.add_column("battle_tokens", sa.Column("speed_override", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_battle_tokens_dashes", "battle_tokens", "dashes >= 0 AND dashes <= 2"
    )
    op.create_check_constraint(
        "ck_battle_tokens_move_mode",
        "battle_tokens",
        "move_mode IN ('', 'Burrow', 'Climb', 'Fly', 'Swim')",
    )
    op.create_check_constraint(
        "ck_battle_tokens_speed_override",
        "battle_tokens",
        "speed_override IS NULL OR (speed_override >= 0 AND speed_override <= 600)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_battle_tokens_speed_override", "battle_tokens", type_="check")
    op.drop_constraint("ck_battle_tokens_move_mode", "battle_tokens", type_="check")
    op.drop_constraint("ck_battle_tokens_dashes", "battle_tokens", type_="check")
    op.drop_column("battle_tokens", "speed_override")
    op.drop_column("battle_tokens", "move_mode")
    op.drop_column("battle_tokens", "dashes")
    op.drop_column("battle_tokens", "trail")
    op.drop_constraint("ck_battles_round_number", "battles", type_="check")
    op.drop_column("battles", "moves_paused")
    op.drop_column("battles", "round_number")
