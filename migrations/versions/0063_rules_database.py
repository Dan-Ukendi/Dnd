"""Rules database: spells, classes and their tables, subclasses, features, feats, options

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-28

PHB 2024 rules data (and the DM's homebrew) imported by `import-rules` from source/rules/: what
the Spells menu and the Level Up walk read. Rules text never enters git: these tables start empty.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _text(name: str, length: int | None = None) -> sa.Column:
    kind = sa.String(length) if length else sa.Text()
    return sa.Column(name, kind, server_default="", nullable=False)


def _json(name: str, default: str) -> sa.Column:
    return sa.Column(name, JSONB(), server_default=default, nullable=False)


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
    op.create_table(
        "rules_spells",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        _text("school", 40),
        _text("casting_time", 300),
        _text("range", 200),
        _text("components"),
        _text("duration", 200),
        sa.Column("concentration", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("ritual", sa.Boolean(), server_default="false", nullable=False),
        _json("classes", "[]"),
        _text("area"),
        _text("save_or_attack"),
        _text("description"),
        _text("higher_levels"),
        _text("summary"),
        _text("higher_levels_summary"),
        _text("source", 80),
        _json("data", "{}"),
        *_stamps(),
        sa.UniqueConstraint("key", name="uq_rules_spells_key"),
        sa.CheckConstraint("level BETWEEN 0 AND 9", name="ck_rules_spells_level"),
    )
    op.create_index("ix_rules_spells_level", "rules_spells", ["level"])
    op.create_index("ix_rules_spells_classes", "rules_spells", ["classes"], postgresql_using="gin")

    op.create_table(
        "rules_classes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(60), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("hit_die", sa.Integer(), nullable=False),
        sa.Column("hp_level_1", sa.Integer(), server_default="0", nullable=False),
        sa.Column("hp_per_level", sa.Integer(), server_default="0", nullable=False),
        _text("primary_ability", 80),
        _json("saving_throws", "[]"),
        _json("skill_choice", "{}"),
        sa.Column("subclass_level", sa.Integer(), server_default="3", nullable=False),
        _text("spellcasting_ability", 20),
        sa.Column("caster", sa.String(10), server_default="none", nullable=False),
        _json("counters", "[]"),
        _json("preparation", "{}"),
        _text("description"),
        _text("source", 80),
        _json("data", "{}"),
        *_stamps(),
        sa.UniqueConstraint("key", name="uq_rules_classes_key"),
        sa.CheckConstraint(
            "caster IN ('full', 'half', 'pact', 'none')", name="ck_rules_classes_caster"
        ),
    )

    op.create_table(
        "rules_class_levels",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "class_id",
            sa.Integer(),
            sa.ForeignKey("rules_classes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("proficiency_bonus", sa.Integer(), nullable=False),
        _json("features", "[]"),
        sa.Column("cantrips", sa.Integer()),
        sa.Column("prepared_spells", sa.Integer()),
        _json("spell_slots", "[]"),
        sa.Column("pact_slots", sa.Integer()),
        sa.Column("pact_slot_level", sa.Integer()),
        _json("counters", "{}"),
        _json("data", "{}"),
        sa.UniqueConstraint("class_id", "level", name="uq_rules_class_levels_level"),
        sa.CheckConstraint("level BETWEEN 1 AND 20", name="ck_rules_class_levels_level"),
    )
    op.create_index("ix_rules_class_levels_class_id", "rules_class_levels", ["class_id"])

    op.create_table(
        "rules_subclasses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(160), nullable=False),
        sa.Column(
            "class_id",
            sa.Integer(),
            sa.ForeignKey("rules_classes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        _text("display_name", 120),
        _json("feature_levels", "[]"),
        _json("always_prepared", "[]"),
        _json("spellcasting", "{}"),
        _text("description"),
        _text("source", 80),
        _json("data", "{}"),
        *_stamps(),
        sa.UniqueConstraint("key", name="uq_rules_subclasses_key"),
    )
    op.create_index("ix_rules_subclasses_class_id", "rules_subclasses", ["class_id"])

    op.create_table(
        "rules_features",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(260), nullable=False),
        sa.Column(
            "class_id",
            sa.Integer(),
            sa.ForeignKey("rules_classes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "subclass_id",
            sa.Integer(),
            sa.ForeignKey("rules_subclasses.id", ondelete="CASCADE"),
        ),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        _text("display_name", 160),
        _text("action_cost", 80),
        _text("resource", 120),
        _text("recharge", 120),
        _text("description"),
        _text("summary"),
        _json("choices", "[]"),
        _json("grants", "{}"),
        _text("source", 80),
        _json("data", "{}"),
        sa.UniqueConstraint("key", name="uq_rules_features_key"),
        sa.CheckConstraint("level BETWEEN 1 AND 20", name="ck_rules_features_level"),
    )
    op.create_index("ix_rules_features_class_id", "rules_features", ["class_id"])
    op.create_index("ix_rules_features_subclass_id", "rules_features", ["subclass_id"])

    op.create_table(
        "rules_feats",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("category", sa.String(20), nullable=False),
        _text("prerequisite", 200),
        _json("prerequisites", "{}"),
        sa.Column("repeatable", sa.Boolean(), server_default="false", nullable=False),
        _text("repeatable_note", 200),
        _json("ability_increase", "{}"),
        _json("benefits", "[]"),
        _json("choices", "[]"),
        _json("resources", "[]"),
        _text("description"),
        _text("summary"),
        _text("source", 80),
        _json("data", "{}"),
        *_stamps(),
        sa.UniqueConstraint("key", name="uq_rules_feats_key"),
        sa.CheckConstraint(
            "category IN ('origin', 'general', 'fighting_style', 'epic_boon')",
            name="ck_rules_feats_category",
        ),
    )

    op.create_table(
        "rules_options",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("group", sa.String(60), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        _text("class_name", 60),
        _text("parent_feature", 120),
        sa.Column("min_level", sa.Integer()),
        _json("prerequisites", "{}"),
        sa.Column("repeatable", sa.Boolean(), server_default="false", nullable=False),
        _text("description"),
        _text("summary"),
        _json("choices", "[]"),
        _json("grants", "{}"),
        _text("source", 80),
        _json("data", "{}"),
        sa.UniqueConstraint("key", name="uq_rules_options_key"),
        sa.UniqueConstraint("group", "name", name="uq_rules_options_name"),
    )
    op.create_index("ix_rules_options_group", "rules_options", ["group"])


def downgrade() -> None:
    """Every imported rules row is deleted (re-run `import-rules` after upgrading again)."""
    op.drop_table("rules_options")
    op.drop_table("rules_feats")
    op.drop_table("rules_features")
    op.drop_table("rules_subclasses")
    op.drop_table("rules_class_levels")
    op.drop_table("rules_classes")
    op.drop_table("rules_spells")
