"""Reference definitions of D&D 5e (2024) spells, features and weapons for the Actions tab.

The DM will provide a rules database later. Until then `REFERENCE` stays empty and `lookup`
returns None, so the Actions tab shows only the text written in each dossier action. To plug the
database in, fill `REFERENCE` (or replace `lookup` by a database query) with `RulesEntry` values
keyed by `entry_key(name)`; the template `components/rules_entry.html` renders every field.
"""

import re
import unicodedata
from dataclasses import dataclass, field

KINDS = ("spell", "feature", "weapon", "item", "condition")


@dataclass(frozen=True)
class RulesEntry:
    name: str
    kind: str
    level: int | None = None
    school: str = ""
    casting_time: str = ""
    range: str = ""
    components: str = ""
    duration: str = ""
    description: str = ""
    higher_levels: str = ""
    properties: list[str] = field(default_factory=list)
    source: str = ""

    @property
    def facts(self) -> list[tuple[str, str]]:
        rows = [
            ("Niveau", "Sort mineur" if self.level == 0 else str(self.level or "")),
            ("École", self.school),
            ("Temps d'incantation", self.casting_time),
            ("Portée", self.range),
            ("Composantes", self.components),
            ("Durée", self.duration),
            ("Propriétés", ", ".join(self.properties)),
        ]
        return [(label, value) for label, value in rows if value]


REFERENCE: dict[str, RulesEntry] = {}


def entry_key(name: str) -> str:
    """Loose match: « Charm Person », « charm-person » and « Charm Person (rituel) » are equal."""
    base = name.split("(", 1)[0]
    text = unicodedata.normalize("NFKD", base)
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def lookup(name: str) -> RulesEntry | None:
    return REFERENCE.get(entry_key(name))
