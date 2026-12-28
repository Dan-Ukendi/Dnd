"""Reference definitions of D&D 5e (2024) spells for the Actions tab, read from the rules database.

`lookup_many(db, actions)` answers, for the dossier actions that are spells (category « Cantrip »
or « Level N Spell »), the `RulesEntry` of the spell of that printed name in `rules_spells`
(filled by `import-rules`); `components/rules_entry.html` renders it. Only English columns
reach the entry: `description` / `higher_levels` (empty for the PHB extraction, whose condensed
summaries are partly French and never shown) and the spell facts.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app import text as text_tools
from app.models import RulesSpell
from app.services.rules import catalog

KINDS = ("spell", "feature", "weapon", "item", "condition")
SPELL_CATEGORY_WORDS = ("cantrip", "spell")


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
            ("Level", "Cantrip" if self.level == 0 else str(self.level or "")),
            ("School", self.school),
            ("Casting Time", self.casting_time),
            ("Range", self.range),
            ("Components", self.components),
            ("Duration", self.duration),
            ("Properties", ", ".join(self.properties)),
        ]
        return [(label, value) for label, value in rows if value]


def entry_key(name: str) -> str:
    """Loose match: « Charm Person », « charm-person » and « Charm Person (rituel) » are equal."""
    return text_tools.slug(name.split("(", 1)[0])


def is_spell_category(category: str | None) -> bool:
    """A dossier action category that names a spell (« Cantrip », « Level 1 Spell, Ritual »)."""
    words = text_tools.words(category or "").split()
    return any(word in words for word in SPELL_CATEGORY_WORDS)


def entry_of(spell: RulesSpell) -> RulesEntry:
    properties = [
        label
        for label, on in (("Concentration", spell.concentration), ("Ritual", spell.ritual))
        if on
    ]
    return RulesEntry(
        name=spell.name,
        kind="spell",
        level=spell.level,
        school=spell.school,
        casting_time=spell.casting_time,
        range=spell.range,
        components=spell.components,
        duration=spell.duration,
        description=spell.description,
        higher_levels=spell.higher_levels,
        properties=properties,
        source=spell.source,
    )


def lookup(db: Session, name: str) -> RulesEntry | None:
    """The entry of the spell of that printed name, None when the rules database lacks it."""
    spell = catalog.get_spell(db, name)
    return entry_of(spell) if spell else None


def lookup_many(
    db: Session | None, actions: Iterable[tuple[str, str | None]]
) -> dict[str, RulesEntry]:
    """{entry_key(name): entry} for the (name, category) pairs that are spells, in one query."""
    if db is None:
        return {}
    names = [name for name, category in actions if name and is_spell_category(category)]
    return {key: entry_of(spell) for key, spell in catalog.spells_by_name(db, names).items()}
