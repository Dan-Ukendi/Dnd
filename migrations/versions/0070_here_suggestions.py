"""Here and Now: suggested moves and the journey the clock follows

Revision ID: 0070
Revises: 0069
Create Date: 2026-12-28

`campaign_present` gains a pending suggestion (`suggested_place_id`, `suggested_source`,
`suggested_at`): showing a place or a scene on the Display, starting a battle on a map tied to a
place or arriving at a place in Travel proposes a move that the DM confirms (« We Are Here ») or
dismisses (« Not Now »). `campaign_present.journey_id` is the journey whose days the clock follows,
and `journeys.world_day_start` the campaign day on which that journey's day 1 dawned.

No data: every new column starts empty.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0070"
down_revision: str | None = "0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SUGGESTION_SOURCES = ("display", "scene", "battle", "journey")


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.add_column("campaign_present", sa.Column("suggested_place_id", sa.Integer(), nullable=True))
    op.add_column(
        "campaign_present",
        sa.Column("suggested_source", sa.String(length=10), server_default="", nullable=False),
    )
    op.add_column(
        "campaign_present", sa.Column("suggested_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("campaign_present", sa.Column("journey_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_campaign_present_suggested_place_id",
        "campaign_present",
        "places",
        ["suggested_place_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_campaign_present_journey_id",
        "campaign_present",
        "journeys",
        ["journey_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        "ck_campaign_present_suggested_source",
        "campaign_present",
        f"suggested_source IN ('', {_in(SUGGESTION_SOURCES)})",
    )
    op.add_column("journeys", sa.Column("world_day_start", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_journeys_world_day_start",
        "journeys",
        "world_day_start IS NULL OR world_day_start >= 1",
    )


def downgrade() -> None:
    op.drop_constraint("ck_journeys_world_day_start", "journeys", type_="check")
    op.drop_column("journeys", "world_day_start")
    op.drop_constraint("ck_campaign_present_suggested_source", "campaign_present", type_="check")
    op.drop_constraint("fk_campaign_present_journey_id", "campaign_present", type_="foreignkey")
    op.drop_constraint(
        "fk_campaign_present_suggested_place_id", "campaign_present", type_="foreignkey"
    )
    op.drop_column("campaign_present", "journey_id")
    op.drop_column("campaign_present", "suggested_at")
    op.drop_column("campaign_present", "suggested_source")
    op.drop_column("campaign_present", "suggested_place_id")
