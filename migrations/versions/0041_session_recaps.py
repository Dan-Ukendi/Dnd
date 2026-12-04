"""Session Recaps: a played session told again, moment by moment

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-04

App-owned tables (the World Anvil sync and the other imports never touch them):
`session_recaps` (one per session number: title, player summary, DM notes, visibility, the WA
report it belongs to, `edited_at` = edited in the app), `recap_participants` (the played
characters present: their players may open a revealed recap), `recap_moments` (one screen of
the replay: title, place, player text, DM note, optional WebP image), `recap_moment_people`
(a played character, an app NPC, a WA person or a free name) and `recap_lines` (loot, open
threads, people met; `gm_only`, `resolved`). Filled by `import-sessions` and the DM pages.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _text(name: str) -> sa.Column:
    return sa.Column(name, sa.Text(), nullable=False, server_default="")


def upgrade() -> None:
    op.create_table(
        "session_recaps",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False, server_default=""),
        _text("summary"),
        _text("places"),
        _text("gm_notes"),
        sa.Column("visibility", sa.String(length=10), nullable=False, server_default="mj"),
        sa.Column(
            "wa_article_id",
            sa.String(length=36),
            sa.ForeignKey("wa_articles.wa_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_file", sa.String(length=255), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("number", name="uq_session_recaps_number"),
        sa.CheckConstraint("number >= 1", name="ck_session_recaps_number"),
        sa.CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_session_recaps_visibility"),
    )
    op.create_table(
        "recap_participants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "recap_id",
            sa.Integer(),
            sa.ForeignKey("session_recaps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey("characters.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("label", sa.String(length=100), nullable=False, server_default=""),
    )
    op.create_index("ix_recap_participants_recap_id", "recap_participants", ["recap_id"])
    op.create_table(
        "recap_moments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "recap_id",
            sa.Integer(),
            sa.ForeignKey("session_recaps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("title", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("place_name", sa.String(length=200), nullable=False, server_default=""),
        sa.Column(
            "place_id",
            sa.Integer(),
            sa.ForeignKey("places.id", ondelete="SET NULL"),
            nullable=True,
        ),
        _text("text"),
        _text("gm_note"),
        sa.Column("image", sa.LargeBinary(), nullable=True),
        sa.Column("thumbnail", sa.LargeBinary(), nullable=True),
        sa.Column("image_width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("image_height", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("image_etag", sa.String(length=64), nullable=False, server_default=""),
        sa.Column(
            "scene_image_id",
            sa.Integer(),
            sa.ForeignKey("scene_images.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_recap_moments_recap_id", "recap_moments", ["recap_id"])
    op.create_table(
        "recap_moment_people",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "moment_id",
            sa.Integer(),
            sa.ForeignKey("recap_moments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("label", sa.String(length=100), nullable=False, server_default=""),
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey("characters.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "npc_id", sa.Integer(), sa.ForeignKey("npcs.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column(
            "wa_article_id",
            sa.String(length=36),
            sa.ForeignKey("wa_articles.wa_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint(
            "(character_id IS NOT NULL)::int + (npc_id IS NOT NULL)::int"
            " + (wa_article_id IS NOT NULL)::int <= 1",
            name="ck_recap_moment_people_target",
        ),
    )
    op.create_index("ix_recap_moment_people_moment_id", "recap_moment_people", ["moment_id"])
    op.create_table(
        "recap_lines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "recap_id",
            sa.Integer(),
            sa.ForeignKey("session_recaps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        _text("text"),
        sa.Column("gm_only", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("resolved_note", sa.String(length=100), nullable=False, server_default=""),
        sa.CheckConstraint("kind IN ('loot', 'thread', 'encounter')", name="ck_recap_lines_kind"),
    )
    op.create_index("ix_recap_lines_recap_id", "recap_lines", ["recap_id"])


def downgrade() -> None:
    op.drop_table("recap_lines")
    op.drop_table("recap_moment_people")
    op.drop_table("recap_moments")
    op.drop_table("recap_participants")
    op.drop_table("session_recaps")
