"""Token icons and hidden tokens on the battle board

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-13

`token_icons`: the picture of one KIND of token (a played character, a Monster Manual monster or an
app stat block: exactly one of them), made on demand and reused by every token of that kind.
`battle_tokens.hidden`: a token players receive nothing about; the existing tokens stay visible.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _subject(column: str, table: str) -> tuple[sa.Column, sa.ForeignKeyConstraint]:
    return (
        sa.Column(column, sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            [column], [f"{table}.id"], name=f"fk_token_icons_{column}_{table}", ondelete="CASCADE"
        ),
    )


def upgrade() -> None:
    op.add_column(
        "battle_tokens",
        sa.Column("hidden", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.create_table(
        "token_icons",
        sa.Column("id", sa.Integer(), primary_key=True),
        *_subject("character_id", "characters"),
        *_subject("monster_id", "monsters"),
        *_subject("stat_block_id", "stat_blocks"),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("note", sa.String(300), nullable=False, server_default=""),
        sa.Column("model", sa.String(60), nullable=False, server_default=""),
        sa.Column("image", sa.LargeBinary(), nullable=False, server_default=""),
        sa.Column("image_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column(
            "requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("character_id", name="uq_token_icons_character_id"),
        sa.UniqueConstraint("monster_id", name="uq_token_icons_monster_id"),
        sa.UniqueConstraint("stat_block_id", name="uq_token_icons_stat_block_id"),
        sa.CheckConstraint(
            "num_nonnulls(character_id, monster_id, stat_block_id) = 1",
            name="ck_token_icons_subject",
        ),
        sa.CheckConstraint("status IN ('pending', 'done', 'failed')", name="ck_token_icons_status"),
    )


def downgrade() -> None:
    """The icons are deleted; a hidden token becomes visible to the players."""
    op.drop_table("token_icons")
    op.drop_column("battle_tokens", "hidden")
