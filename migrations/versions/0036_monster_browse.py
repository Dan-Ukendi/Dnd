"""Monster browse columns: sizes, movement, legendary and spellcaster flags, folded search text

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-04
"""

import re
import unicodedata
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIZES = ("Tiny", "Small", "Medium", "Large", "Huge", "Gargantuan")
SPEED_MODES = ("Burrow", "Climb", "Fly", "Swim")
SECTIONS = ("traits", "actions", "bonus_actions", "reactions", "legendary_actions")
DASHES = str.maketrans({"–": "-", "—": "-", "−": "-", "‑": "-"})
GIN_COLUMNS = ("creature_types", "habitats", "sizes", "speed_modes")


def _words(text: object, known: tuple[str, ...]) -> list[str]:
    words = {word.capitalize() for word in re.findall(r"[A-Za-z]+", str(text or ""))}
    return [name for name in known if name in words]


def _fold(text: object) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "").translate(DASHES))
    kept = "".join(char for char in plain if not unicodedata.combining(char))
    return " ".join(kept.lower().split())


def _is_spellcaster(data: dict) -> bool:
    return any(
        isinstance(item, dict)
        and str(item.get("name", "")).strip().lower().startswith("spellcasting")
        for section in SECTIONS
        for item in data.get(section) or []
    )


def _is_legendary(data: dict) -> bool:
    return bool(data.get("legendary_actions")) or bool(
        str(data.get("legendary_intro") or "").strip()
    )


def upgrade() -> None:
    op.add_column(
        "monsters",
        sa.Column("sizes", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'")),
    )
    op.add_column(
        "monsters",
        sa.Column(
            "speed_modes", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'")
        ),
    )
    op.add_column(
        "monsters",
        sa.Column("is_legendary", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "monsters",
        sa.Column("is_spellcaster", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "monsters", sa.Column("search_text", sa.Text(), nullable=False, server_default="")
    )

    monsters = sa.table(
        "monsters",
        sa.column("id", sa.Integer),
        sa.column("name", sa.String),
        sa.column("entry", sa.String),
        sa.column("size", sa.String),
        sa.column("creature_type", sa.String),
        sa.column("data", postgresql.JSONB),
        sa.column("sizes", postgresql.JSONB),
        sa.column("speed_modes", postgresql.JSONB),
        sa.column("is_legendary", sa.Boolean),
        sa.column("is_spellcaster", sa.Boolean),
        sa.column("search_text", sa.Text),
    )
    connection = op.get_bind()
    rows = connection.execute(
        sa.select(
            monsters.c.id,
            monsters.c.name,
            monsters.c.entry,
            monsters.c.size,
            monsters.c.creature_type,
            monsters.c.data,
        )
    ).all()
    for row in rows:
        data = row.data if isinstance(row.data, dict) else {}
        connection.execute(
            monsters.update()
            .where(monsters.c.id == row.id)
            .values(
                sizes=_words(row.size, SIZES),
                speed_modes=_words(data.get("speed"), SPEED_MODES),
                is_legendary=_is_legendary(data),
                is_spellcaster=_is_spellcaster(data),
                search_text="\n".join(
                    _fold(part) for part in (row.name, row.entry, row.creature_type)
                ),
            )
        )

    for column in GIN_COLUMNS:
        op.create_index(f"ix_monsters_{column}", "monsters", [column], postgresql_using="gin")


def downgrade() -> None:
    for column in reversed(GIN_COLUMNS):
        op.drop_index(f"ix_monsters_{column}", table_name="monsters")
    for column in ("search_text", "is_spellcaster", "is_legendary", "speed_modes", "sizes"):
        op.drop_column("monsters", column)
