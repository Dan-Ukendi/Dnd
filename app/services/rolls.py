"""Every d20 roll a player can be asked for, built from the character sheet of a dossier.

The sheet (`combat["sheet"]` of a character profile) comes from a dossier TOML `[sheet]` block
or from a D&D Beyond PDF (guests). Ability and skill labels may be French or English; they are
normalised here.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from app.services import dice

# key, French name, French abbreviation, English abbreviation, English name
ABILITIES: tuple[tuple[str, str, str, str, str], ...] = (
    ("str", "Force", "FOR", "STR", "Strength"),
    ("dex", "Dextérité", "DEX", "DEX", "Dexterity"),
    ("con", "Constitution", "CON", "CON", "Constitution"),
    ("int", "Intelligence", "INT", "INT", "Intelligence"),
    ("wis", "Sagesse", "SAG", "WIS", "Wisdom"),
    ("cha", "Charisme", "CHA", "CHA", "Charisma"),
)
# French name, English name, ability key
SKILLS: tuple[tuple[str, str, str], ...] = (
    ("Acrobaties", "Acrobatics", "dex"),
    ("Arcanes", "Arcana", "int"),
    ("Athlétisme", "Athletics", "str"),
    ("Discrétion", "Stealth", "dex"),
    ("Dressage", "Animal Handling", "wis"),
    ("Escamotage", "Sleight of Hand", "dex"),
    ("Histoire", "History", "int"),
    ("Intimidation", "Intimidation", "cha"),
    ("Intuition", "Insight", "wis"),
    ("Investigation", "Investigation", "int"),
    ("Médecine", "Medicine", "wis"),
    ("Nature", "Nature", "int"),
    ("Perception", "Perception", "wis"),
    ("Persuasion", "Persuasion", "cha"),
    ("Religion", "Religion", "int"),
    ("Représentation", "Performance", "cha"),
    ("Survie", "Survival", "wis"),
    ("Tromperie", "Deception", "cha"),
)
PROFICIENCY_LABELS = {
    "none": "Sans maîtrise",
    "proficient": "Maîtrise",
    "expertise": "Expertise",
    "other": "Bonus particulier",
}
PARENTHESES_RE = re.compile(r"\s*\(.*?\)\s*")


def _key(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "", text.casefold())


ABILITY_LOOKUP: dict[str, str] = {}
for _ability in ABILITIES:
    for _name in _ability:
        ABILITY_LOOKUP[_key(_name)] = _ability[0]
SKILL_LOOKUP: dict[str, tuple[str, str, str]] = {}
for _skill in SKILLS:
    SKILL_LOOKUP[_key(_skill[0])] = _skill
    SKILL_LOOKUP[_key(_skill[1])] = _skill


@dataclass(frozen=True)
class Roll:
    """One rollable line: `modifier` is a signed text such as "+3", ready for a d20 roll button."""

    label: str
    modifier: str
    kind: str
    level: str = "none"
    english: str | None = None

    @property
    def level_label(self) -> str:
        return PROFICIENCY_LABELS[self.level]


@dataclass(frozen=True)
class Passive:
    label: str
    value: int


@dataclass(frozen=True)
class AbilityRolls:
    key: str
    name: str
    abbreviation: str
    score: str | None
    modifier: str
    check: Roll
    save: Roll
    skills: list[Roll] = field(default_factory=list)
    extras: list[Roll] = field(default_factory=list)
    passives: list[Passive] = field(default_factory=list)

    @property
    def of_name(self) -> str:
        return of(self.name)


@dataclass(frozen=True)
class RollSheet:
    proficiency_bonus: str | None
    abilities: list[AbilityRolls]

    def ability(self, key: str) -> AbilityRolls | None:
        return next((item for item in self.abilities if item.key == key), None)


def of(name: str) -> str:
    """French « de » with elision: « de Force », « d'Intelligence »."""
    return f"d'{name}" if _key(name[:1]) in "aeiouy" else f"de {name}"


def _modifier(value: object) -> int | None:
    return dice.parse_modifier(str(value)) if value not in (None, "") else None


def _score_modifier(score: object) -> int | None:
    text = str(score or "").strip()
    return (int(text) - 10) // 2 if text.isdigit() else None


def _level(bonus: int, base: int, proficient: bool, proficiency: int | None, label: str) -> str:
    if "expertise" in _key(label):
        return "expertise"
    if proficiency is not None:
        if bonus == base + 2 * proficiency:
            return "expertise"
        if bonus == base + proficiency:
            return "proficient"
    if proficient:
        return "proficient"
    return "none" if bonus == base else "other"


def build_rolls(
    sheet: dict[str, Any] | None, stats: dict[str, Any] | None = None
) -> RollSheet | None:
    """Return the rolls of a sheet, or None when the sheet has no ability scores."""
    if not isinstance(sheet, dict):
        return None
    stats = stats if isinstance(stats, dict) else {}
    proficiency = _modifier(sheet.get("proficiency_bonus"))
    raw_abilities: dict[str, dict[str, Any]] = {}
    for entry in sheet.get("abilities") or []:
        if isinstance(entry, dict) and (key := ABILITY_LOOKUP.get(_key(entry.get("label")))):
            raw_abilities[key] = entry
    if not raw_abilities:
        return None
    skills_by_ability: dict[str, list[Roll]] = {key: [] for key, *_ in ABILITIES}
    perception = insight = investigation = None
    for entry in sheet.get("skills") or []:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "")
        known = SKILL_LOOKUP.get(_key(PARENTHESES_RE.sub(" ", label)))
        bonus = _modifier(entry.get("bonus"))
        if known is None or bonus is None:
            continue
        french, english, ability = known
        base = _modifier((raw_abilities.get(ability) or {}).get("modifier"))
        if base is None:
            base = _score_modifier((raw_abilities.get(ability) or {}).get("score")) or 0
        level = _level(bonus, base, bool(entry.get("proficient")), proficiency, label)
        skills_by_ability[ability].append(
            Roll(french, dice.format_modifier(bonus), "check", level, english)
        )
        if english == "Perception":
            perception = bonus
        elif english == "Insight":
            insight = bonus
        elif english == "Investigation":
            investigation = bonus
    abilities = []
    for key, name, abbreviation, _english_abbr, english in ABILITIES:
        entry = raw_abilities.get(key)
        if entry is None:
            continue
        modifier = _modifier(entry.get("modifier"))
        if modifier is None:
            modifier = _score_modifier(entry.get("score"))
        if modifier is None:
            continue
        save_bonus = _modifier(entry.get("save"))
        save_bonus = modifier if save_bonus is None else save_bonus
        save_level = _level(
            save_bonus, modifier, bool(entry.get("save_proficient")), proficiency, ""
        )
        if save_level == "expertise":
            save_level = "other"
        extras: list[Roll] = []
        passives: list[Passive] = []
        if key == "dex":
            initiative = _modifier(stats.get("initiative"))
            if initiative is not None:
                level = "none" if initiative == modifier else "other"
                extras.append(
                    Roll("Initiative", dice.format_modifier(initiative), "initiative", level)
                )
        if key == "wis":
            if perception is not None:
                passives.append(Passive("Perception passive", 10 + perception))
            if insight is not None:
                passives.append(Passive("Intuition passive", 10 + insight))
        if key == "int" and investigation is not None:
            passives.append(Passive("Investigation passive", 10 + investigation))
        formatted = dice.format_modifier(modifier)
        abilities.append(
            AbilityRolls(
                key=key,
                name=name,
                abbreviation=abbreviation,
                score=str(entry.get("score") or "") or None,
                modifier=formatted,
                check=Roll(f"Test {of(name)}", formatted, "check", "none", f"{english} check"),
                save=Roll(
                    f"Sauvegarde {of(name)}",
                    dice.format_modifier(save_bonus),
                    "save",
                    save_level,
                    f"{english} saving throw",
                ),
                skills=sorted(skills_by_ability[key], key=lambda roll: _key(roll.label)),
                extras=extras,
                passives=passives,
            )
        )
    return RollSheet(sheet.get("proficiency_bonus") or None, abilities)
