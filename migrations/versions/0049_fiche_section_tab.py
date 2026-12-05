"""Fiche section tab

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-05

`fiche_sections.tab` (String 12, '' = the page's default tab, 'about' or 'intrigue'):
the tab of a place / NPC / role / organisation page that shows the section, checked by
`ck_fiche_sections_tab`. Independent of `visibility`.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "fiche_sections", sa.Column("tab", sa.String(12), nullable=False, server_default="")
    )
    op.create_check_constraint(
        "ck_fiche_sections_tab", "fiche_sections", "tab IN ('', 'about', 'intrigue')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_fiche_sections_tab", "fiche_sections", type_="check")
    op.drop_column("fiche_sections", "tab")
