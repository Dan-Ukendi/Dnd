"""Character spells: preparation state and the spells a character has

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-28

App-owned like the play state: the player's Spells page (cantrips, Spellbook, prepared and Always
Prepared spells) and the open permission to change prepared spells. Seeded from the dossier the
first time a page reads them; dossier imports never touch these tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "character_spell_states",
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey("characters.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("allowance_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("allowance_any", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("allowance_source", sa.String(20), server_default="", nullable=False),
        sa.Column("baseline", JSONB(), server_default="[]", nullable=False),
        _stamp("seeded_at"),
        _stamp("updated_at"),
        sa.CheckConstraint("allowance_count >= 0", name="ck_character_spell_states_count"),
        sa.CheckConstraint(
            "allowance_source IN ('', 'long_rest', 'short_rest', 'level_up', 'dm')",
            name="ck_character_spell_states_source",
        ),
    )
    op.create_table(
        "character_spells",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey("characters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("spell_key", sa.String(120), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("level", sa.Integer(), server_default="0", nullable=False),
        sa.Column("prepared", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("always_prepared", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("in_spellbook", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("source", sa.String(80), server_default="", nullable=False),
        sa.Column("origin", sa.String(20), server_default="dossier", nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint("character_id", "spell_key", name="uq_character_spells_spell"),
        sa.CheckConstraint("level BETWEEN 0 AND 9", name="ck_character_spells_level"),
        sa.CheckConstraint(
            "origin IN ('dossier', 'catalogue', 'player', 'dm', 'level_up')",
            name="ck_character_spells_origin",
        ),
    )
    op.create_index("ix_character_spells_character_id", "character_spells", ["character_id"])


def downgrade() -> None:
    op.drop_index("ix_character_spells_character_id", table_name="character_spells")
    op.drop_table("character_spells")
    op.drop_table("character_spell_states")
