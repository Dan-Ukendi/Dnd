"""Relations that point to app NPCs, and the NPC tag for people linked to a played character

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "character_relations",
        sa.Column("npc_id", sa.Integer(), sa.ForeignKey("npcs.id", ondelete="SET NULL")),
    )
    op.create_index("ix_character_relations_npc_id", "character_relations", ["npc_id"])
    op.drop_constraint("ck_npcs_category", "npcs", type_="check")
    op.create_check_constraint(
        "ck_npcs_category", "npcs", "category IN ('lore', 'character', 'encounter', 'lien')"
    )


def downgrade() -> None:
    op.execute("UPDATE npcs SET category = 'encounter' WHERE category = 'lien'")
    op.drop_constraint("ck_npcs_category", "npcs", type_="check")
    op.create_check_constraint(
        "ck_npcs_category", "npcs", "category IN ('lore', 'character', 'encounter')"
    )
    op.drop_index("ix_character_relations_npc_id", "character_relations")
    op.drop_column("character_relations", "npc_id")
