"""Person tag « Not Yet Met »: people the party has not met and not important enough for Lore

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-05

Adds the stored value `inconnu` to the two person tag checks: `ck_npcs_category` (app NPCs)
and `ck_article_categories_category` (World Anvil persons). The downgrade files every row of
that tag back under `lore` first, then restores the previous checks.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _checks(npc_values: str, article_values: str) -> None:
    op.drop_constraint("ck_npcs_category", "npcs", type_="check")
    op.create_check_constraint("ck_npcs_category", "npcs", f"category IN ({npc_values})")
    op.drop_constraint("ck_article_categories_category", "article_categories", type_="check")
    op.create_check_constraint(
        "ck_article_categories_category", "article_categories", f"category IN ({article_values})"
    )


def upgrade() -> None:
    _checks(
        "'lore', 'character', 'encounter', 'lien', 'inconnu'",
        "'lore', 'character', 'encounter', 'inconnu'",
    )


def downgrade() -> None:
    op.execute("UPDATE npcs SET category = 'lore' WHERE category = 'inconnu'")
    op.execute("UPDATE article_categories SET category = 'lore' WHERE category = 'inconnu'")
    _checks("'lore', 'character', 'encounter', 'lien'", "'lore', 'character', 'encounter'")
