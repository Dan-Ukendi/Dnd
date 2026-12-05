"""Organisation menu category

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-05

`organisations.category` (String 20, '' = none): the group an app organisation is listed under
in the Organisation menu (government, noble, religious, military, trade, scholarly, secret,
criminal), checked by `ck_organisations_category`.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organisations",
        sa.Column("category", sa.String(20), nullable=False, server_default=""),
    )
    op.create_check_constraint(
        "ck_organisations_category",
        "organisations",
        "category IN ('', 'government', 'noble', 'religious', 'military', 'trade', "
        "'scholarly', 'secret', 'criminal')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_organisations_category", "organisations", type_="check")
    op.drop_column("organisations", "category")
