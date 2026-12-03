"""Monster Manual stat blocks, DM encounters and their monster instances

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "monsters",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("entry", sa.String(200), nullable=False, server_default=""),
        sa.Column("page", sa.Integer()),
        sa.Column("size", sa.String(40), nullable=False, server_default=""),
        sa.Column("creature_type", sa.String(120), nullable=False, server_default=""),
        sa.Column(
            "creature_types", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'")
        ),
        sa.Column("alignment", sa.String(120), nullable=False, server_default=""),
        sa.Column("armor_class", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hit_points", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hit_dice", sa.String(60), nullable=False, server_default=""),
        sa.Column("cr", sa.String(10), nullable=False),
        sa.Column("cr_value", sa.Float(), nullable=False),
        sa.Column("xp", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("xp_lair", sa.Integer()),
        sa.Column("proficiency_bonus", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("habitats", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("treasure", sa.String(200), nullable=False, server_default=""),
        sa.Column("data", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("source", sa.String(200), nullable=False, server_default=""),
        *_timestamps(),
        sa.CheckConstraint("cr_value >= 0", name="ck_monsters_cr_value"),
        sa.UniqueConstraint("key", name="uq_monsters_key"),
    )
    op.create_index("ix_monsters_cr_value", "monsters", ["cr_value"])

    op.create_table(
        "encounters",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        *_timestamps(),
    )

    op.create_table(
        "monster_instances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "encounter_id",
            sa.Integer(),
            sa.ForeignKey("encounters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "monster_id",
            sa.Integer(),
            sa.ForeignKey("monsters.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_hp", sa.Integer(), nullable=False),
        sa.Column("current_hp", sa.Integer(), nullable=False),
        sa.Column("temp_hp", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("uses", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("in_lair", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("defeated", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("notes", sa.String(300), nullable=False, server_default=""),
        sa.Column(
            "battle_token_id",
            sa.Integer(),
            sa.ForeignKey("battle_tokens.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "max_hp >= 0 AND current_hp >= 0 AND temp_hp >= 0", name="ck_monster_instances_hp"
        ),
        sa.UniqueConstraint("encounter_id", "label", name="uq_monster_instances_label"),
    )
    op.create_index("ix_monster_instances_encounter_id", "monster_instances", ["encounter_id"])
    op.create_index("ix_monster_instances_monster_id", "monster_instances", ["monster_id"])
    op.create_index(
        "ix_monster_instances_battle_token_id", "monster_instances", ["battle_token_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_monster_instances_battle_token_id", table_name="monster_instances")
    op.drop_index("ix_monster_instances_monster_id", table_name="monster_instances")
    op.drop_index("ix_monster_instances_encounter_id", table_name="monster_instances")
    op.drop_table("monster_instances")
    op.drop_table("encounters")
    op.drop_index("ix_monsters_cr_value", table_name="monsters")
    op.drop_table("monsters")
