"""Rules texts (English summaries) and the searchable rules passages

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-28

`english_summary` on `rules_spells`, `rules_subclasses`, `rules_features`, `rules_feats`,
`rules_options` (+ `english_higher_levels` on `rules_spells`): an original English summary for the
entries the SRD 5.2.1 does not print (shown under « Summary »). The old `summary` columns keep the
condensed extraction notes, partly French, and stay never rendered.

`rules_chunks`: one row per passage of a rules book (`import-rule-chunks`), with a weighted English
`tsvector` (name A, path / subtitle / group B, text C), a GIN index, an index on the lowered
name and a nullable JSONB `embedding` kept for later (no extension, no provider).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SUMMARY_TABLES = (
    "rules_spells",
    "rules_subclasses",
    "rules_features",
    "rules_feats",
    "rules_options",
)

SEARCH_SQL = (
    "setweight(to_tsvector('english'::regconfig, coalesce(name, '')), 'A') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(path_text, '') || ' ' || "
    "coalesce(subtitle, '') || ' ' || coalesce(\"group\", '')), 'B') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(text, '')), 'C')"
)


def upgrade() -> None:
    for table in SUMMARY_TABLES:
        op.add_column(
            table, sa.Column("english_summary", sa.Text(), server_default="", nullable=False)
        )
    op.add_column(
        "rules_spells",
        sa.Column("english_higher_levels", sa.Text(), server_default="", nullable=False),
    )
    op.create_table(
        "rules_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chunk_id", sa.String(200), nullable=False),
        sa.Column("book", sa.String(60), nullable=False),
        sa.Column("source", sa.String(120), server_default="", nullable=False),
        sa.Column("edition", sa.String(80), server_default="", nullable=False),
        sa.Column("chapter", sa.String(200), server_default="", nullable=False),
        sa.Column("path", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("path_text", sa.Text(), server_default="", nullable=False),
        sa.Column("name", sa.String(200), server_default="", nullable=False),
        sa.Column("kind", sa.String(40), server_default="", nullable=False),
        sa.Column("group", sa.String(60), server_default="", nullable=False),
        sa.Column("subtitle", sa.String(300), server_default="", nullable=False),
        sa.Column("page_start", sa.Integer()),
        sa.Column("page_end", sa.Integer()),
        sa.Column("part", sa.Integer(), server_default="1", nullable=False),
        sa.Column("parts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("player_safe", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("text", sa.Text(), server_default="", nullable=False),
        sa.Column("ref", sa.String(200)),
        sa.Column("embedding", postgresql.JSONB()),
        sa.Column("search", postgresql.TSVECTOR(), sa.Computed(SEARCH_SQL, persisted=True)),
        sa.UniqueConstraint("chunk_id", name="uq_rules_chunks_chunk_id"),
    )
    op.create_index("ix_rules_chunks_book", "rules_chunks", ["book"])
    op.create_index("ix_rules_chunks_kind", "rules_chunks", ["kind"])
    op.create_index("ix_rules_chunks_search", "rules_chunks", ["search"], postgresql_using="gin")
    op.create_index("ix_rules_chunks_name_lower", "rules_chunks", [sa.text("lower(name)")])


def downgrade() -> None:
    op.drop_index("ix_rules_chunks_name_lower", table_name="rules_chunks")
    op.drop_index("ix_rules_chunks_search", table_name="rules_chunks")
    op.drop_index("ix_rules_chunks_kind", table_name="rules_chunks")
    op.drop_index("ix_rules_chunks_book", table_name="rules_chunks")
    op.drop_table("rules_chunks")
    op.drop_column("rules_spells", "english_higher_levels")
    for table in SUMMARY_TABLES:
        op.drop_column(table, "english_summary")
