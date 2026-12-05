"""Episodes: the DM-POV session journal and up to five illustrated scenes

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-05

App-owned tables that replace the Session Recaps (release 1: the recap tables stay until the
DM has checked the episodes). `episodes` (one per episode number: title, in-world days, the
DM « Journal de session », DM notes, visibility), `episode_scenes` (at most five per episode:
title, the exact journal quote, the POV character, the place and THE picture, a Scene Image)
and `episode_scene_people` (a played character, an app NPC, a WA person, a monster or a plain
name). Filled by `import-episodes`; the pictures are managed on the DM episode page.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _text(name: str) -> sa.Column:
    return sa.Column(name, sa.Text(), nullable=False, server_default="")


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _fk(name: str, target: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), sa.ForeignKey(target, ondelete="SET NULL"), nullable=True)


def upgrade() -> None:
    op.create_table(
        "episodes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("days", sa.String(length=100), nullable=False, server_default=""),
        _text("journal"),
        _text("gm_notes"),
        sa.Column("visibility", sa.String(length=10), nullable=False, server_default="mj"),
        sa.Column("source_file", sa.String(length=255), nullable=False, server_default=""),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint("number", name="uq_episodes_number"),
        sa.CheckConstraint("number >= 1", name="ck_episodes_number"),
        sa.CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_episodes_visibility"),
    )
    op.create_table(
        "episode_scenes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "episode_id",
            sa.Integer(),
            sa.ForeignKey("episodes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("title", sa.String(length=200), nullable=False, server_default=""),
        _text("quote"),
        _fk("pov_character_id", "characters.id"),
        _fk("place_id", "places.id"),
        sa.Column("scene_image_id", sa.Integer(), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.ForeignKeyConstraint(
            ["scene_image_id"],
            ["scene_images.id"],
            ondelete="SET NULL",
            name="fk_episode_scenes_scene_image_id",
        ),
        sa.UniqueConstraint("episode_id", "position", name="uq_episode_scenes_episode_id_position"),
        sa.CheckConstraint("position BETWEEN 1 AND 5", name="ck_episode_scenes_position"),
    )
    op.create_index("ix_episode_scenes_episode_id", "episode_scenes", ["episode_id"])
    op.create_table(
        "episode_scene_people",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "scene_id",
            sa.Integer(),
            sa.ForeignKey("episode_scenes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("label", sa.String(length=100), nullable=False, server_default=""),
        _fk("character_id", "characters.id"),
        _fk("npc_id", "npcs.id"),
        sa.Column(
            "wa_article_id",
            sa.String(length=36),
            sa.ForeignKey("wa_articles.wa_id", ondelete="SET NULL"),
            nullable=True,
        ),
        _fk("monster_id", "monsters.id"),
        sa.CheckConstraint(
            "num_nonnulls(character_id, npc_id, wa_article_id, monster_id) <= 1",
            name="ck_episode_scene_people_target",
        ),
    )
    op.create_index("ix_episode_scene_people_scene_id", "episode_scene_people", ["scene_id"])


def downgrade() -> None:
    op.drop_table("episode_scene_people")
    op.drop_table("episode_scenes")
    op.drop_table("episodes")
