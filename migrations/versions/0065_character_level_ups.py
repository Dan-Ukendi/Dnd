"""Character level ups: the levels the DM grants and the player's choices

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-28

App-owned like the play state: one row per level the DM granted (pending, in progress, done),
the player's answers, and once done the patch written into the profile (replayed after a dossier
re-import while the file is below that level), the state before it (undo) and the lines the DM
copies into the dossier file.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0065"
down_revision: str | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "character_level_ups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey("characters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("class_name", sa.String(60), server_default="", nullable=False),
        sa.Column("from_level", sa.Integer(), nullable=False),
        sa.Column("to_level", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("choices", JSONB(), server_default="{}", nullable=False),
        sa.Column("patch", JSONB(), server_default="[]", nullable=False),
        sa.Column("before", JSONB(), server_default="{}", nullable=False),
        sa.Column("spells", JSONB(), server_default="{}", nullable=False),
        sa.Column("changes", JSONB(), server_default="[]", nullable=False),
        sa.Column("completed_by", sa.String(10), server_default="", nullable=False),
        _stamp("granted_at"),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        _stamp("updated_at"),
        sa.UniqueConstraint("character_id", "to_level", name="uq_character_level_ups_level"),
        sa.CheckConstraint(
            "status IN ('pending', 'in_progress', 'done')", name="ck_character_level_ups_status"
        ),
        sa.CheckConstraint("to_level BETWEEN 2 AND 20", name="ck_character_level_ups_level"),
        sa.CheckConstraint("to_level = from_level + 1", name="ck_character_level_ups_step"),
    )
    op.create_index("ix_character_level_ups_character_id", "character_level_ups", ["character_id"])


def downgrade() -> None:
    op.drop_index("ix_character_level_ups_character_id", table_name="character_level_ups")
    op.drop_table("character_level_ups")
