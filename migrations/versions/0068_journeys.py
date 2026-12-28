"""Travel system: travel tables, journeys, legs and steps

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-28

`travel_tables`: one row per imported travel file (`import-travel`): the book rules data (pace,
terrain, weather, survival, environment, encounters, mounts and vehicles) and the DM's own road
tables (`kind = campaign`), each file whole in `data`. `journeys`, `journey_legs`,
`journey_steps`: a journey the DM plays day by day on `/mj/voyages/{id}` (DM only).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0068"
down_revision: str | None = "0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TERRAINS = (
    "arctic",
    "coastal",
    "desert",
    "forest",
    "grassland",
    "hill",
    "mountain",
    "swamp",
    "underdark",
    "urban",
    "waterborne",
)
STEP_KINDS = (
    "morning",
    "navigation",
    "foraging",
    "encounter",
    "obstacle",
    "discovery",
    "event",
    "nothing",
    "arrival",
    "end_of_march",
    "forced_march",
    "exposure",
    "camp",
    "night",
    "rest",
    "summary",
    "tracking",
    "note",
    "supplies",
    "exhaustion",
)


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _stamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    op.create_table(
        "travel_tables",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("name", sa.String(200), server_default="", nullable=False),
        sa.Column("data", jsonb, server_default="{}", nullable=False),
        sa.Column("source_file", sa.String(255), server_default="", nullable=False),
        *_stamps(),
        sa.CheckConstraint("kind IN ('book', 'campaign')", name="ck_travel_tables_kind"),
        sa.UniqueConstraint("key", name="uq_travel_tables_key"),
    )
    op.create_table(
        "journeys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("status", sa.String(10), server_default="active", nullable=False),
        sa.Column("origin_place_id", sa.Integer(), sa.ForeignKey("places.id", ondelete="SET NULL")),
        sa.Column(
            "destination_place_id", sa.Integer(), sa.ForeignKey("places.id", ondelete="SET NULL")
        ),
        sa.Column("origin_text", sa.String(200), server_default="", nullable=False),
        sa.Column("destination_text", sa.String(200), server_default="", nullable=False),
        sa.Column("day", sa.Integer(), server_default="1", nullable=False),
        sa.Column("miles_done", sa.Float(), server_default="0", nullable=False),
        sa.Column("party", jsonb, server_default="[]", nullable=False),
        sa.Column("supplies", jsonb, server_default="{}", nullable=False),
        sa.Column("settings", jsonb, server_default="{}", nullable=False),
        sa.Column("state", jsonb, server_default="{}", nullable=False),
        *_stamps(),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('active', 'arrived', 'abandoned')", name="ck_journeys_status"
        ),
        sa.CheckConstraint("day >= 1", name="ck_journeys_day"),
    )
    op.create_index("ix_journeys_origin_place_id", "journeys", ["origin_place_id"])
    op.create_index("ix_journeys_destination_place_id", "journeys", ["destination_place_id"])
    op.create_table(
        "journey_legs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "journey_id",
            sa.Integer(),
            sa.ForeignKey("journeys.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(120), server_default="", nullable=False),
        sa.Column("terrain", sa.String(12), nullable=False),
        sa.Column("miles", sa.Float(), nullable=False),
        sa.Column("pace", sa.String(6), server_default="normal", nullable=False),
        sa.Column("road", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("altitude_high", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("hidden_destination", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("downstream", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("water_available", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("vehicle", sa.String(40), server_default="", nullable=False),
        sa.Column("region_place_id", sa.Integer(), sa.ForeignKey("places.id", ondelete="SET NULL")),
        sa.Column("end_place_id", sa.Integer(), sa.ForeignKey("places.id", ondelete="SET NULL")),
        sa.Column("end_text", sa.String(200), server_default="", nullable=False),
        sa.Column("delay_percent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("miles_done", sa.Float(), server_default="0", nullable=False),
        sa.Column("status", sa.String(8), server_default="planned", nullable=False),
        sa.Column("forage", jsonb, server_default="{}", nullable=False),
        sa.Column("navigated", sa.Boolean(), server_default="false", nullable=False),
        sa.UniqueConstraint("journey_id", "position", name="uq_journey_legs_position"),
        sa.CheckConstraint(f"terrain IN ({_in(TERRAINS)})", name="ck_journey_legs_terrain"),
        sa.CheckConstraint("miles > 0", name="ck_journey_legs_miles"),
        sa.CheckConstraint("pace IN ('slow', 'normal', 'fast')", name="ck_journey_legs_pace"),
        sa.CheckConstraint(
            "status IN ('planned', 'current', 'done')", name="ck_journey_legs_status"
        ),
    )
    op.create_index("ix_journey_legs_journey_id", "journey_legs", ["journey_id"])
    op.create_index("ix_journey_legs_region_place_id", "journey_legs", ["region_place_id"])
    op.create_index("ix_journey_legs_end_place_id", "journey_legs", ["end_place_id"])
    op.create_table(
        "journey_steps",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "journey_id",
            sa.Integer(),
            sa.ForeignKey("journeys.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("day", sa.Integer(), nullable=False),
        sa.Column("hour", sa.Float()),
        sa.Column("leg_id", sa.Integer(), sa.ForeignKey("journey_legs.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("text", sa.Text(), server_default="", nullable=False),
        sa.Column("data", jsonb, server_default="{}", nullable=False),
        sa.Column("status", sa.String(8), server_default="done", nullable=False),
        sa.Column("outcome", sa.String(10), server_default="", nullable=False),
        sa.Column("rolled_by", sa.String(8), server_default="", nullable=False),
        sa.Column(
            "encounter_id", sa.Integer(), sa.ForeignKey("encounters.id", ondelete="SET NULL")
        ),
        sa.Column("undo", jsonb),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("journey_id", "position", name="uq_journey_steps_position"),
        sa.CheckConstraint(f"kind IN ({_in(STEP_KINDS)})", name="ck_journey_steps_kind"),
        sa.CheckConstraint("status IN ('open', 'done', 'skipped')", name="ck_journey_steps_status"),
    )
    op.create_index("ix_journey_steps_journey_id", "journey_steps", ["journey_id"])
    op.create_index("ix_journey_steps_leg_id", "journey_steps", ["leg_id"])
    op.create_index("ix_journey_steps_encounter_id", "journey_steps", ["encounter_id"])


def downgrade() -> None:
    op.drop_table("journey_steps")
    op.drop_table("journey_legs")
    op.drop_table("journeys")
    op.drop_table("travel_tables")
