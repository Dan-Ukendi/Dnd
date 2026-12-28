"""Reference definitions of D&D 5e (2024) rules entries, read from the rules database.

`RulesEntry` is what `components/rules_entry.html` renders for a spell, a class or subclass
feature, a feat, an option or a subclass: the facts, then ONE text, in this order of preference:
1. the official text (`description` / `higher_levels`): the SRD 5.2.1 text (`data.text_source`,
   shown with a discreet « SRD 5.2.1 » mark linking to `/credits`) or the DM's homebrew text;
2. else the original English summary (`english_summary`, label « Summary »);
3. else nothing (facts only).
The `summary` columns (condensed extraction notes, partly French) are NEVER read here.
« Oath of Vengeance » is displayed « Oathbreaker » in every name and text of an entry.

`lookup_many(db, actions, class_names)` answers the dossier actions: a spell category
(« Cantrip », « Level N Spell ») -> the spell of that printed name; another action -> the class
or subclass feature of that name (the character's class first), else a feat (category naming a
feat). Who wins on a sheet when the dossier has its own text: see `components/rules_entry.html`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import text as text_tools
from app.models import RulesFeat, RulesFeature, RulesOption, RulesSpell, RulesSubclass
from app.services.rules import catalog

KINDS = ("spell", "feature", "feat", "option", "subclass", "weapon", "item", "condition")
SPELL_CATEGORY_WORDS = ("cantrip", "spell")
SRD = "SRD 5.2.1"
SRD_CREDIT_ANCHOR = "credit-srd-5-2-1"
DISPLAY_NAMES = (("Oath of Vengeance", "Oathbreaker"),)


def display(value: str) -> str:
    """User-visible rules text: the DM's names replace the printed ones (Oathbreaker)."""
    for printed, shown in DISPLAY_NAMES:
        value = re.sub(re.escape(printed), shown, value or "", flags=re.IGNORECASE)
    return value


def paragraphs(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n\s*\n", value or "") if part.strip()]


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
    summary: str = ""
    summary_higher: str = ""
    text_source: str = ""
    text_page: int | None = None
    prerequisite: str = ""
    extra_facts: list[tuple[str, str]] = field(default_factory=list)

    @property
    def facts(self) -> list[tuple[str, str]]:
        level = ""
        if self.kind == "spell":
            level = "Cantrip" if self.level == 0 else str(self.level or "")
        rows = [
            ("Level", level),
            ("School", self.school),
            ("Casting Time", self.casting_time),
            ("Range", self.range),
            ("Components", self.components),
            ("Duration", self.duration),
            ("Properties", ", ".join(self.properties)),
            ("Prerequisite", self.prerequisite),
            *self.extra_facts,
        ]
        return [(label, value) for label, value in rows if value]

    @property
    def text_kind(self) -> str:
        """« official » (book or homebrew text), « summary » or « » (facts only)."""
        if self.description:
            return "official"
        if self.summary:
            return "summary"
        return ""

    @property
    def has_text(self) -> bool:
        return bool(self.text_kind)

    @property
    def is_srd(self) -> bool:
        return self.text_kind == "official" and self.text_source == SRD

    @property
    def mark(self) -> str:
        """« SRD 5.2.1, p. 140 » for an SRD text, else « »."""
        if not self.is_srd:
            return ""
        return f"{SRD}, p. {self.text_page}" if self.text_page else SRD

    @property
    def credit_url(self) -> str:
        return f"/credits#{SRD_CREDIT_ANCHOR}"

    @property
    def text_paragraphs(self) -> list[str]:
        return paragraphs(self.description if self.description else self.summary)

    @property
    def higher_text(self) -> str:
        return self.higher_levels if self.description else self.summary_higher

    @property
    def higher_label(self) -> str:
        return "Cantrip Upgrade" if self.level == 0 else "Using a Higher-Level Spell Slot"


def entry_key(name: str) -> str:
    """Loose match: « Charm Person », « charm-person » and « Charm Person (rituel) » are equal."""
    return text_tools.slug(name.split("(", 1)[0])


def is_spell_category(category: str | None) -> bool:
    """A dossier action category that names a spell (« Cantrip », « Level 1 Spell, Ritual »)."""
    words = text_tools.words(category or "").split()
    return any(word in words for word in SPELL_CATEGORY_WORDS)


def _texts(row: object, data: dict) -> dict[str, object]:
    return {
        "description": display(getattr(row, "description", "") or ""),
        "summary": display(getattr(row, "english_summary", "") or ""),
        "text_source": str(data.get("text_source") or ""),
        "text_page": data.get("text_page") if isinstance(data.get("text_page"), int) else None,
        "source": getattr(row, "source", "") or "",
    }


def entry_of(spell: RulesSpell) -> RulesEntry:
    data = spell.data or {}
    properties = [
        label
        for label, on in (("Concentration", spell.concentration), ("Ritual", spell.ritual))
        if on
    ]
    return RulesEntry(
        name=display(spell.name),
        kind="spell",
        level=spell.level,
        school=spell.school,
        casting_time=str(data.get("casting_time_printed") or spell.casting_time),
        range=spell.range,
        components=str(data.get("components_printed") or spell.components),
        duration=spell.duration,
        higher_levels=display(spell.higher_levels),
        properties=properties,
        summary_higher=display(spell.english_higher_levels),
        **_texts(spell, data),  # type: ignore[arg-type]
    )


def entry_of_feature(feature: RulesFeature) -> RulesEntry:
    data = feature.data or {}
    extra = [
        ("Level", f"{feature.rules_class.name} {feature.level}" if feature.rules_class else ""),
        ("Uses", feature.resource),
    ]
    return RulesEntry(
        name=display(feature.label),
        kind="feature",
        extra_facts=[(label, value) for label, value in extra if value],
        **_texts(feature, data),  # type: ignore[arg-type]
    )


def entry_of_feat(feat: RulesFeat) -> RulesEntry:
    return RulesEntry(
        name=display(feat.name),
        kind="feat",
        prerequisite=feat.prerequisite,
        **_texts(feat, feat.data or {}),  # type: ignore[arg-type]
    )


def entry_of_option(option: RulesOption) -> RulesEntry:
    needs = (option.prerequisites or {}).get("option")
    return RulesEntry(
        name=display(option.name),
        kind="option",
        prerequisite=str(needs or ""),
        **_texts(option, option.data or {}),  # type: ignore[arg-type]
    )


def entry_of_subclass(subclass: RulesSubclass) -> RulesEntry:
    return RulesEntry(
        name=display(subclass.label),
        kind="subclass",
        **_texts(subclass, subclass.data or {}),  # type: ignore[arg-type]
    )


CLASS_NAMES = (
    "Barbarian",
    "Bard",
    "Cleric",
    "Druid",
    "Fighter",
    "Monk",
    "Paladin",
    "Ranger",
    "Rogue",
    "Sorcerer",
    "Warlock",
    "Wizard",
)


def class_names(class_level: str) -> list[str]:
    """The class names a sheet's « Paladin 3 (Oathbreaker) » line holds."""
    words = text_tools.words(class_level).split()
    return [name for name in CLASS_NAMES if name.casefold() in words]


def lookup(db: Session, name: str) -> RulesEntry | None:
    """The entry of the spell of that printed name, None when the rules database lacks it."""
    spell = catalog.get_spell(db, name)
    return entry_of(spell) if spell else None


def _features_by_key(
    db: Session, names: list[str], class_names: Iterable[str]
) -> dict[str, RulesFeature]:
    if not names:
        return {}
    wanted = {entry_key(name) for name in names}
    rows = db.scalars(
        select(RulesFeature).where(
            or_(RulesFeature.name.in_(names), RulesFeature.display_name.in_(names))
        )
    ).all()
    preferred = {name.casefold() for name in class_names}
    found: dict[str, list[RulesFeature]] = {}
    for row in rows:
        for label in (row.name, row.display_name):
            if label and entry_key(label) in wanted:
                found.setdefault(entry_key(label), []).append(row)
    out: dict[str, RulesFeature] = {}
    for key, candidates in found.items():
        mine = [row for row in candidates if row.rules_class.name.casefold() in preferred]
        pick = mine or candidates
        if len({row.id for row in pick}) == 1 or mine:
            out[key] = pick[0]
    return out


def lookup_many(
    db: Session | None,
    actions: Iterable[tuple[str, str | None]],
    class_names: Iterable[str] = (),
) -> dict[str, RulesEntry]:
    """{entry_key(name): entry} for the dossier actions found in the rules database."""
    if db is None:
        return {}
    pairs = [(name, category) for name, category in actions if name]
    spells = [name for name, category in pairs if is_spell_category(category)]
    others = [name for name, category in pairs if not is_spell_category(category)]
    feat_names = [
        name for name, category in pairs if "feat" in text_tools.words(category or "").split()
    ]
    out = {key: entry_of(spell) for key, spell in catalog.spells_by_name(db, spells).items()}
    for key, feature in _features_by_key(db, others, class_names).items():
        out.setdefault(key, entry_of_feature(feature))
    if feat_names:
        for feat in db.scalars(select(RulesFeat).where(RulesFeat.name.in_(feat_names))):
            out.setdefault(entry_key(feat.name), entry_of_feat(feat))
    return out
