"""App-only Lore: stories and artefacts imported from source/lore without a World Anvil article

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-05

`lore_stories` gains `key` (unique, NULL = made in the app or from a WA article), `source_file`
and `related` (JSONB list of `{kind, key}` links to places, NPCs and organisations); their
parts are ordinary `lore_entries` with a stored text. `artefacts.wa_article_id` becomes nullable
(NULL = app-only artefact) and the table gains `key`, `name`, `source_file`, `related` and
`sections` (JSONB `[{title, text, placement, gm_only}]`: an app-only artefact has no article
to read its sections from). `lore_entries` is left unchanged on purpose (older migration tests
insert into it through the ORM). The downgrade deletes the app-only artefacts and the imported
stories, then restores the previous schema.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json(table: str, name: str) -> None:
    op.add_column(
        table,
        sa.Column(
            name, postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"
        ),
    )


def _common(table: str) -> None:
    op.add_column(table, sa.Column("key", sa.String(120), nullable=True))
    op.create_unique_constraint(f"uq_{table}_key", table, ["key"])
    op.add_column(
        table, sa.Column("source_file", sa.String(200), nullable=False, server_default="")
    )
    _json(table, "related")


def upgrade() -> None:
    _common("lore_stories")
    _common("artefacts")
    op.add_column("artefacts", sa.Column("name", sa.String(300), nullable=False, server_default=""))
    _json("artefacts", "sections")
    op.alter_column("artefacts", "wa_article_id", existing_type=sa.String(36), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM lore_stories WHERE key IS NOT NULL")
    op.execute("DELETE FROM artefacts WHERE wa_article_id IS NULL")
    op.alter_column("artefacts", "wa_article_id", existing_type=sa.String(36), nullable=False)
    op.drop_column("artefacts", "sections")
    op.drop_column("artefacts", "name")
    for table in ("artefacts", "lore_stories"):
        op.drop_column(table, "related")
        op.drop_column(table, "source_file")
        op.drop_constraint(f"uq_{table}_key", table, type_="unique")
        op.drop_column(table, "key")
