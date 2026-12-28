"""Here and Now: the party's present and its footprints

Revision ID: 0069
Revises: 0068
Create Date: 2026-12-28

`campaign_present` (single row, id = 1): where the party is (`place_id`), the campaign moment
(`day`, `part` of the day) and the « Episode in Play ». `party_footprints`: one row per place the
party stood in, with the moment it arrived. DM only (`/mj/ici`).

Data: row 1 is seeded with the place of the newest scene image that has one (that place was the
implicit « current place » of the scene pages until now), so nothing visible changes.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0069"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DAY_PARTS = ("dawn", "morning", "midday", "afternoon", "dusk", "evening", "night")
FOOTPRINT_SOURCES = ("move", "display", "scene", "battle", "journey")


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.create_table(
        "campaign_present",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("place_id", sa.Integer(), nullable=True),
        sa.Column("place_set_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("day", sa.Integer(), server_default="1", nullable=False),
        sa.Column("part", sa.String(length=10), server_default="morning", nullable=False),
        sa.Column("clock_set_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("episode", sa.Integer(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["place_id"],
            ["places.id"],
            name="fk_campaign_present_place_id",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint("id = 1", name="ck_campaign_present_single"),
        sa.CheckConstraint("day >= 1", name="ck_campaign_present_day"),
        sa.CheckConstraint(f"part IN ({_in(DAY_PARTS)})", name="ck_campaign_present_part"),
        sa.CheckConstraint("episode IS NULL OR episode >= 1", name="ck_campaign_present_episode"),
    )
    op.create_table(
        "party_footprints",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("place_id", sa.Integer(), nullable=True),
        sa.Column("place_name", sa.String(length=200), server_default="", nullable=False),
        sa.Column("day", sa.Integer(), nullable=False),
        sa.Column("part", sa.String(length=10), nullable=False),
        sa.Column("episode", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=10), server_default="move", nullable=False),
        sa.Column(
            "arrived_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["place_id"],
            ["places.id"],
            name="fk_party_footprints_place_id",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(f"part IN ({_in(DAY_PARTS)})", name="ck_party_footprints_part"),
        sa.CheckConstraint(
            f"source IN ({_in(FOOTPRINT_SOURCES)})", name="ck_party_footprints_source"
        ),
    )
    op.create_index("ix_party_footprints_place_id", "party_footprints", ["place_id"])
    op.create_index("ix_party_footprints_arrived_at", "party_footprints", ["arrived_at"])

    # The present starts where the newest scene image with a place was made (none: no place).
    op.execute(
        """
        INSERT INTO campaign_present (id, place_id, place_set_at, day, part)
        SELECT 1, latest.place_id,
               CASE WHEN latest.place_id IS NULL THEN NULL ELSE now() END,
               1, 'morning'
        FROM (
            SELECT (
                SELECT place_id FROM scene_images
                WHERE place_id IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
            ) AS place_id
        ) AS latest
        """
    )


def downgrade() -> None:
    op.drop_index("ix_party_footprints_arrived_at", table_name="party_footprints")
    op.drop_index("ix_party_footprints_place_id", table_name="party_footprints")
    op.drop_table("party_footprints")
    op.drop_table("campaign_present")
