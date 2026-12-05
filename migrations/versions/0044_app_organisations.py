"""App organisations: organisations that need no World Anvil article

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-05

Adds the table `organisations` (key, name, kind, tagline, description, parent, seat place,
optional legacy `wa_article_id`, gm_notes, visibility) and makes it the target owner of the
structure data: `positions.app_organisation_id` (CASCADE), `npcs.app_organisation_id` and
`npc_roles.app_organisation_id` (SET NULL), `places.app_owner_id` (SET NULL), and
`fiche_sections.organisation_id` (CASCADE, a fourth section owner). The World Anvil columns
(`organisation_id`, `owner_id`) stay as the legacy path; a row never carries both.

The downgrade deletes the positions and sections that belong to an app organisation (they
cannot exist without it) and drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "organisations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False, server_default=""),
        sa.Column("tagline", sa.String(200), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "parent_id", sa.Integer(), sa.ForeignKey("organisations.id", ondelete="SET NULL")
        ),
        sa.Column("place_id", sa.Integer()),
        sa.Column(
            "wa_article_id",
            sa.String(36),
            sa.ForeignKey("wa_articles.wa_id", ondelete="SET NULL"),
        ),
        sa.Column("gm_notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("visibility", sa.String(10), nullable=False, server_default="mj"),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("key", name="uq_organisations_key"),
        sa.UniqueConstraint("wa_article_id", name="uq_organisations_wa_article_id"),
        sa.CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_organisations_parent"),
        sa.CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_organisations_visibility"),
    )
    op.create_foreign_key(
        "fk_organisations_place_id",
        "organisations",
        "places",
        ["place_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_organisations_parent_id", "organisations", ["parent_id"])
    op.create_index("ix_organisations_place_id", "organisations", ["place_id"])

    op.add_column(
        "positions",
        sa.Column(
            "app_organisation_id",
            sa.Integer(),
            sa.ForeignKey("organisations.id", ondelete="CASCADE"),
        ),
    )
    op.create_index("ix_positions_app_organisation_id", "positions", ["app_organisation_id"])
    op.drop_constraint("ck_positions_attachment", "positions", type_="check")
    op.create_check_constraint(
        "ck_positions_attachment",
        "positions",
        "num_nonnulls(organisation_id, app_organisation_id, place_id) = 1",
    )

    for table in ("npcs", "npc_roles"):
        op.add_column(
            table,
            sa.Column(
                "app_organisation_id",
                sa.Integer(),
                sa.ForeignKey("organisations.id", ondelete="SET NULL"),
            ),
        )
        op.create_index(f"ix_{table}_app_organisation_id", table, ["app_organisation_id"])
        op.create_check_constraint(
            f"ck_{table}_organisation",
            table,
            "num_nonnulls(organisation_id, app_organisation_id) <= 1",
        )

    op.add_column(
        "places",
        sa.Column(
            "app_owner_id", sa.Integer(), sa.ForeignKey("organisations.id", ondelete="SET NULL")
        ),
    )
    op.create_index("ix_places_app_owner_id", "places", ["app_owner_id"])
    op.create_check_constraint(
        "ck_places_owner", "places", "num_nonnulls(owner_id, app_owner_id) <= 1"
    )

    op.add_column(
        "fiche_sections",
        sa.Column(
            "organisation_id", sa.Integer(), sa.ForeignKey("organisations.id", ondelete="CASCADE")
        ),
    )
    op.create_index("ix_fiche_sections_organisation_id", "fiche_sections", ["organisation_id"])
    op.drop_constraint("ck_fiche_sections_owner", "fiche_sections", type_="check")
    op.create_check_constraint(
        "ck_fiche_sections_owner",
        "fiche_sections",
        "num_nonnulls(place_id, npc_id, npc_role_id, organisation_id) = 1",
    )


def downgrade() -> None:
    op.execute("DELETE FROM fiche_sections WHERE organisation_id IS NOT NULL")
    op.drop_constraint("ck_fiche_sections_owner", "fiche_sections", type_="check")
    op.drop_index("ix_fiche_sections_organisation_id", table_name="fiche_sections")
    op.drop_column("fiche_sections", "organisation_id")
    op.create_check_constraint(
        "ck_fiche_sections_owner",
        "fiche_sections",
        "num_nonnulls(place_id, npc_id, npc_role_id) = 1",
    )

    op.drop_constraint("ck_places_owner", "places", type_="check")
    op.drop_index("ix_places_app_owner_id", table_name="places")
    op.drop_column("places", "app_owner_id")

    for table in ("npc_roles", "npcs"):
        op.drop_constraint(f"ck_{table}_organisation", table, type_="check")
        op.drop_index(f"ix_{table}_app_organisation_id", table_name=table)
        op.drop_column(table, "app_organisation_id")

    op.execute("DELETE FROM positions WHERE app_organisation_id IS NOT NULL")
    op.drop_constraint("ck_positions_attachment", "positions", type_="check")
    op.drop_index("ix_positions_app_organisation_id", table_name="positions")
    op.drop_column("positions", "app_organisation_id")
    op.create_check_constraint(
        "ck_positions_attachment", "positions", "num_nonnulls(organisation_id, place_id) = 1"
    )

    op.drop_index("ix_organisations_place_id", table_name="organisations")
    op.drop_index("ix_organisations_parent_id", table_name="organisations")
    op.drop_constraint("fk_organisations_place_id", "organisations", type_="foreignkey")
    op.drop_table("organisations")
