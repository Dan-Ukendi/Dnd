"""Here and Now: threads and clocks (State of Play)

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-28

`world_threads`: the DM's background plots (a faction's plan, a deadline, a festival, a plot
thread), each with a status line « as of Episode N », imported from `source/threads/*.toml`
(`import-threads`). `world_thread_steps`: the steps of a thread, dated (they come due when the
campaign clock reaches them; « came due » is computed, never stored) or counted; the DM's answer
(`state` waiting | happened | skipped, `settled_at`, the chronology event it was filed as) is the
only app-owned part. DM only for good: no visibility column.

No data: the tables start empty.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0072"
down_revision: str | None = "0071"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DAY_PARTS = ("dawn", "morning", "midday", "afternoon", "dusk", "evening", "night")
THREAD_KINDS = ("faction", "deadline", "festival", "thread")
THREAD_STEP_STATES = ("waiting", "happened", "skipped")


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.create_table(
        "world_threads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=12), nullable=False),
        sa.Column("status", sa.Text(), server_default="", nullable=False),
        sa.Column("as_of_episode", sa.Integer(), nullable=True),
        sa.Column("organisation_id", sa.Integer(), nullable=True),
        sa.Column("place_id", sa.Integer(), nullable=True),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("source_file", sa.String(length=255), server_default="", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["organisation_id"],
            ["organisations.id"],
            name="fk_world_threads_organisation_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["place_id"], ["places.id"], name="fk_world_threads_place_id", ondelete="SET NULL"
        ),
        sa.UniqueConstraint("key", name="uq_world_threads_key"),
        sa.CheckConstraint(f"kind IN ({_in(THREAD_KINDS)})", name="ck_world_threads_kind"),
        sa.CheckConstraint(
            "as_of_episode IS NULL OR as_of_episode >= 1", name="ck_world_threads_as_of_episode"
        ),
    )
    op.create_index("ix_world_threads_organisation_id", "world_threads", ["organisation_id"])
    op.create_index("ix_world_threads_place_id", "world_threads", ["place_id"])
    op.create_table(
        "world_thread_steps",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("thread_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("due_day", sa.Integer(), nullable=True),
        sa.Column("due_part", sa.String(length=10), nullable=True),
        sa.Column("state", sa.String(length=10), server_default="waiting", nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["thread_id"],
            ["world_threads.id"],
            name="fk_world_thread_steps_thread_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["timeline_events.id"],
            name="fk_world_thread_steps_event_id",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "thread_id", "position", name="uq_world_thread_steps_thread_id_position"
        ),
        sa.CheckConstraint(
            "(due_day IS NULL) = (due_part IS NULL) AND (due_day IS NULL OR due_day >= 1)",
            name="ck_world_thread_steps_due",
        ),
        sa.CheckConstraint(
            f"due_part IS NULL OR due_part IN ({_in(DAY_PARTS)})",
            name="ck_world_thread_steps_due_part",
        ),
        sa.CheckConstraint(
            f"state IN ({_in(THREAD_STEP_STATES)})", name="ck_world_thread_steps_state"
        ),
    )
    op.create_index("ix_world_thread_steps_thread_id", "world_thread_steps", ["thread_id"])


def downgrade() -> None:
    op.drop_index("ix_world_thread_steps_thread_id", table_name="world_thread_steps")
    op.drop_table("world_thread_steps")
    op.drop_index("ix_world_threads_place_id", table_name="world_threads")
    op.drop_index("ix_world_threads_organisation_id", table_name="world_threads")
    op.drop_table("world_threads")
