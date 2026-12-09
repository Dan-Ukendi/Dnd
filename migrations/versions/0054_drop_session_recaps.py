"""Drop the Session Recaps: the five recap tables and their TV Display state

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-09

Episodes replaced the Session Recaps (both databases were exported first with `export-recaps`).
Drops `scene_settings.display_recap_id` (FK `fk_scene_settings_display_recap_id`) and
`display_recap_index` (check `ck_scene_settings_recap_index`), the people-group source column
`person_groups.session_number` (it derived people from a recap), then `recap_lines`,
`recap_moment_people`, `recap_moments`, `recap_participants` and `session_recaps`. The downgrade
recreates them empty, with the names of migrations 0041, 0042 and 0048.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _text(name: str) -> sa.Column:
    return sa.Column(name, sa.Text(), nullable=False, server_default="")


def upgrade() -> None:
    op.drop_constraint("ck_scene_settings_recap_index", "scene_settings", type_="check")
    op.drop_column("scene_settings", "display_recap_index")
    op.drop_constraint("fk_scene_settings_display_recap_id", "scene_settings", type_="foreignkey")
    op.drop_column("scene_settings", "display_recap_id")
    op.drop_column("person_groups", "session_number")
    op.drop_table("recap_lines")
    op.drop_table("recap_moment_people")
    op.drop_table("recap_moments")
    op.drop_table("recap_participants")
    op.drop_table("session_recaps")


def downgrade() -> None:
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

    op.add_column("person_groups", sa.Column("session_number", sa.Integer()))
    op.add_column("scene_settings", sa.Column("display_recap_id", sa.Integer()))
    op.create_foreign_key(
        "fk_scene_settings_display_recap_id",
        "scene_settings",
        "session_recaps",
        ["display_recap_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "scene_settings",
        sa.Column("display_recap_index", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_scene_settings_recap_index", "scene_settings", "display_recap_index >= 0"
    )
