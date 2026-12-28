"""Heroic Inspiration and Concentration in play

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-28

`character_play_states`: `heroic_inspiration` (the one token a character can hold),
`inspiration_spent_at` (set when the player spends it, so that Undo can give it back once),
`concentration` (the spell the character concentrates on, '' = none), `concentration_tile` (the
Actions tile it was cast from, '' = none) and `concentration_dc` (a Constitution Saving Throw the
player still has to answer after taking damage, NULL = none).

`monster_instances`: `concentration` (free text or one of its spells, '' = none) and
`concentration_dc` (a pending Constitution Saving Throw, NULL = none). Players never get them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0066"
down_revision: str | None = "0065"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    table = "character_play_states"
    op.add_column(
        table,
        sa.Column("heroic_inspiration", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column(table, sa.Column("inspiration_spent_at", sa.DateTime(timezone=True)))
    op.add_column(
        table, sa.Column("concentration", sa.String(120), server_default="", nullable=False)
    )
    op.add_column(
        table, sa.Column("concentration_tile", sa.String(40), server_default="", nullable=False)
    )
    op.add_column(table, sa.Column("concentration_dc", sa.Integer()))
    op.create_check_constraint(
        "ck_character_play_states_concentration_dc",
        table,
        "concentration_dc IS NULL OR concentration_dc BETWEEN 10 AND 30",
    )
    op.add_column(
        "monster_instances",
        sa.Column("concentration", sa.String(120), server_default="", nullable=False),
    )
    op.add_column("monster_instances", sa.Column("concentration_dc", sa.Integer()))
    op.create_check_constraint(
        "ck_monster_instances_concentration_dc",
        "monster_instances",
        "concentration_dc IS NULL OR concentration_dc BETWEEN 10 AND 30",
    )


def downgrade() -> None:
    """Who holds Heroic Inspiration and who concentrates on what are deleted."""
    op.drop_constraint("ck_monster_instances_concentration_dc", "monster_instances", type_="check")
    op.drop_column("monster_instances", "concentration_dc")
    op.drop_column("monster_instances", "concentration")
    table = "character_play_states"
    op.drop_constraint("ck_character_play_states_concentration_dc", table, type_="check")
    for column in (
        "concentration_dc",
        "concentration_tile",
        "concentration",
        "inspiration_spent_at",
        "heroic_inspiration",
    ):
        op.drop_column(table, column)
