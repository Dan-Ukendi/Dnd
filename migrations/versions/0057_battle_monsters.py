"""Monsters on the battle board: the encounter of a battle, numbered tokens, NPC stat blocks

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-13

`battles.encounter_id` (the encounter a battle owns, created with its first monster).
`battle_tokens.number` (copy number inside an enemy type, filled here for the existing enemies) and
six token sizes. `monster_instances`: one instance per token at most (`battle_token_id` unique: of
several links the oldest stays), and an instance plays either a Monster Manual monster or an app
stat block (`stat_block_id`, NPCs and roles).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIZES = "size IN ('tiny', 'small', 'medium', 'large', 'huge', 'gargantuan')"
OLD_SIZES = "size IN ('small', 'medium', 'large')"


def upgrade() -> None:
    op.add_column("battles", sa.Column("encounter_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_battles_encounter_id_encounters",
        "battles",
        "encounters",
        ["encounter_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint("uq_battles_encounter_id", "battles", ["encounter_id"])

    op.add_column("battle_tokens", sa.Column("number", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE battle_tokens AS token SET number = ranked.number
        FROM (
            SELECT id, row_number() OVER (
                PARTITION BY battle_id, lower(color) ORDER BY position, id
            ) AS number
            FROM battle_tokens WHERE character_id IS NULL
        ) AS ranked
        WHERE ranked.id = token.id
        """
    )
    op.drop_constraint("ck_battle_tokens_size", "battle_tokens", type_="check")
    op.create_check_constraint("ck_battle_tokens_size", "battle_tokens", SIZES)

    op.execute(
        """
        UPDATE monster_instances AS extra SET battle_token_id = NULL
        WHERE EXISTS (
            SELECT 1 FROM monster_instances AS kept
            WHERE kept.battle_token_id = extra.battle_token_id AND kept.id < extra.id
        )
        """
    )
    op.drop_index("ix_monster_instances_battle_token_id", table_name="monster_instances")
    op.create_unique_constraint(
        "uq_monster_instances_battle_token_id", "monster_instances", ["battle_token_id"]
    )

    op.alter_column("monster_instances", "monster_id", nullable=True)
    op.add_column("monster_instances", sa.Column("stat_block_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_monster_instances_stat_block_id_stat_blocks",
        "monster_instances",
        "stat_blocks",
        ["stat_block_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_monster_instances_stat_block_id", "monster_instances", ["stat_block_id"])
    op.create_check_constraint(
        "ck_monster_instances_source",
        "monster_instances",
        "num_nonnulls(monster_id, stat_block_id) = 1",
    )


def downgrade() -> None:
    """Instances of app stat blocks are deleted (their tokens stay, plain)."""
    op.execute("DELETE FROM monster_instances WHERE monster_id IS NULL")
    op.drop_constraint("ck_monster_instances_source", "monster_instances", type_="check")
    op.drop_index("ix_monster_instances_stat_block_id", table_name="monster_instances")
    op.drop_constraint(
        "fk_monster_instances_stat_block_id_stat_blocks", "monster_instances", type_="foreignkey"
    )
    op.drop_column("monster_instances", "stat_block_id")
    op.alter_column("monster_instances", "monster_id", nullable=False)
    op.drop_constraint("uq_monster_instances_battle_token_id", "monster_instances", type_="unique")
    op.create_index(
        "ix_monster_instances_battle_token_id", "monster_instances", ["battle_token_id"]
    )

    op.execute("UPDATE battle_tokens SET size = 'small' WHERE size = 'tiny'")
    op.execute("UPDATE battle_tokens SET size = 'large' WHERE size IN ('huge', 'gargantuan')")
    op.drop_constraint("ck_battle_tokens_size", "battle_tokens", type_="check")
    op.create_check_constraint("ck_battle_tokens_size", "battle_tokens", OLD_SIZES)
    op.drop_column("battle_tokens", "number")

    op.drop_constraint("uq_battles_encounter_id", "battles", type_="unique")
    op.drop_constraint("fk_battles_encounter_id_encounters", "battles", type_="foreignkey")
    op.drop_column("battles", "encounter_id")
