"""People groups: DM-only groups of NPCs and World Anvil persons

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-05

Adds `person_groups` (key, name, kind arc|place|organisation|backstory|city|history,
description, position, optional derivation source: place, app organisation, WA organisation
article, character, session number; `derive`, `relation_categories` JSONB, visibility,
source_file) and `person_group_members` (group CASCADE, position, exactly one of `npc_id` /
`wa_article_id`, note, excluded). The downgrade drops both tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "person_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("place_id", sa.Integer(), sa.ForeignKey("places.id", ondelete="SET NULL")),
        sa.Column(
            "organisation_id",
            sa.Integer(),
            sa.ForeignKey("organisations.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "wa_organisation_id",
            sa.String(36),
            sa.ForeignKey("wa_articles.wa_id", ondelete="SET NULL"),
        ),
        sa.Column(
            "character_id", sa.Integer(), sa.ForeignKey("characters.id", ondelete="SET NULL")
        ),
        sa.Column("session_number", sa.Integer()),
        sa.Column("derive", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "relation_categories",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("visibility", sa.String(10), nullable=False, server_default="mj"),
        sa.Column("source_file", sa.String(200), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("key", name="uq_person_groups_key"),
        sa.CheckConstraint(
            "kind IN ('arc', 'place', 'organisation', 'backstory', 'city', 'history')",
            name="ck_person_groups_kind",
        ),
        sa.CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_person_groups_visibility"),
    )
    for column in ("place_id", "organisation_id", "wa_organisation_id", "character_id"):
        op.create_index(f"ix_person_groups_{column}", "person_groups", [column])

    op.create_table(
        "person_group_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "group_id",
            sa.Integer(),
            sa.ForeignKey("person_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("npc_id", sa.Integer(), sa.ForeignKey("npcs.id", ondelete="CASCADE")),
        sa.Column(
            "wa_article_id",
            sa.String(36),
            sa.ForeignKey("wa_articles.wa_id", ondelete="CASCADE"),
        ),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
        sa.Column("excluded", sa.Boolean(), nullable=False, server_default="false"),
        sa.CheckConstraint(
            "num_nonnulls(npc_id, wa_article_id) = 1", name="ck_person_group_members_target"
        ),
        sa.UniqueConstraint("group_id", "npc_id", name="uq_person_group_members_npc"),
        sa.UniqueConstraint("group_id", "wa_article_id", name="uq_person_group_members_article"),
    )
    for column in ("group_id", "npc_id", "wa_article_id"):
        op.create_index(f"ix_person_group_members_{column}", "person_group_members", [column])


def downgrade() -> None:
    op.drop_table("person_group_members")
    op.drop_table("person_groups")
