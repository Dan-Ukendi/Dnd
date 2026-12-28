"""Read the rules database (`rules_*` tables, filled by `import-rules`).

Names are the printed English names (the join keys); a subclass is also found by its display
name (« Oathbreaker » = the Oath of Vengeance). Pages show `label` (display name or name) and
never the `summary` columns (condensed extraction notes, partly French); rules texts reach pages
through `app/services/characters/rules_reference.py` (official text, else `english_summary`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import text
from app.models import (
    RulesClass,
    RulesClassLevel,
    RulesFeat,
    RulesFeature,
    RulesOption,
    RulesSpell,
    RulesSubclass,
)
from app.services.rules.rules_import import option_key, subclass_key


# ------------------------------------------------------------------------------------------ spells
def get_spell(db: Session, name: str) -> RulesSpell | None:
    """The spell of that printed name (case, apostrophes and a trailing « (…) » ignored)."""
    return db.scalar(select(RulesSpell).where(RulesSpell.key == spell_lookup_key(name)))


def spell_lookup_key(name: str) -> str:
    return text.slug(name.split("(")[0])


def spells_by_name(db: Session, names: Iterable[str]) -> dict[str, RulesSpell]:
    """{lookup key: spell} of the names found (one query)."""
    keys = {spell_lookup_key(name) for name in names if name}
    if not keys:
        return {}
    return {row.key: row for row in db.scalars(select(RulesSpell).where(RulesSpell.key.in_(keys)))}


def spells_for_class(
    db: Session,
    class_name: str,
    max_level: int = 9,
    *,
    min_level: int = 0,
    schools: Iterable[str] = (),
    ritual: bool | None = None,
) -> list[RulesSpell]:
    """Spells of a class spell list from `min_level` to `max_level`, by level then name."""
    query = select(RulesSpell).where(
        RulesSpell.classes.contains([class_name]),
        RulesSpell.level >= min_level,
        RulesSpell.level <= max_level,
    )
    wanted = list(schools)
    if wanted:
        query = query.where(RulesSpell.school.in_(wanted))
    if ritual is not None:
        query = query.where(RulesSpell.ritual.is_(ritual))
    return list(db.scalars(query.order_by(RulesSpell.level, RulesSpell.name)))


# ------------------------------------------------------------------------------------- classes
def get_class(db: Session, name: str) -> RulesClass | None:
    return db.scalar(select(RulesClass).where(RulesClass.key == text.slug(name)))


def classes(db: Session) -> list[RulesClass]:
    return list(db.scalars(select(RulesClass).order_by(RulesClass.name)))


def class_level(db: Session, class_name: str, level: int) -> RulesClassLevel | None:
    """The row of the class table at that level (Proficiency Bonus, slots, counters...)."""
    return db.scalar(
        select(RulesClassLevel)
        .join(RulesClass)
        .where(RulesClass.key == text.slug(class_name), RulesClassLevel.level == level)
    )


def max_spell_level(row: RulesClassLevel | None) -> int:
    """Highest spell level the row has slots of (Pact Magic slot level of a Warlock); 0 = none."""
    if row is None:
        return 0
    levels = [index + 1 for index, count in enumerate(row.spell_slots or []) if count]
    best = max(levels, default=0)
    return max(best, row.pact_slot_level or 0)


def preparation_rules(db: Session, class_name: str) -> dict[str, Any]:
    """The structured preparation rules of a class (`{}` for a class without spells)."""
    klass = get_class(db, class_name)
    return dict(klass.preparation) if klass else {}


# ---------------------------------------------------------------------------------- subclasses
def get_subclass(db: Session, class_name: str, name: str) -> RulesSubclass | None:
    """By printed name or display name: (« Paladin », « Oathbreaker ») is the Oath of Vengeance."""
    by_key = db.scalar(
        select(RulesSubclass).where(RulesSubclass.key == subclass_key(class_name, name))
    )
    if by_key is not None:
        return by_key
    wanted = text.slug(name)
    for sub in subclasses_of(db, class_name):
        if text.slug(sub.display_name) == wanted:
            return sub
    return None


def subclasses_of(db: Session, class_name: str) -> list[RulesSubclass]:
    return list(
        db.scalars(
            select(RulesSubclass)
            .join(RulesClass)
            .where(RulesClass.key == text.slug(class_name))
            .order_by(RulesSubclass.name)
        )
    )


# ------------------------------------------------------------------------------------ features
def _features(
    db: Session, class_name: str, subclass: str | None, *, level: int, exact: bool
) -> list[RulesFeature]:
    klass = get_class(db, class_name)
    if klass is None:
        return []
    sub = get_subclass(db, class_name, subclass) if subclass else None
    owner = RulesFeature.subclass_id.is_(None)
    if sub is not None:
        owner = or_(owner, RulesFeature.subclass_id == sub.id)
    level_clause = RulesFeature.level == level if exact else RulesFeature.level <= level
    rows = db.scalars(
        select(RulesFeature).where(RulesFeature.class_id == klass.id, owner, level_clause)
    )
    # class features first at a level, then the subclass ones, each in table order
    return sorted(rows, key=lambda f: (f.level, f.subclass_id is not None, f.position, f.name))


def features_at(
    db: Session, class_name: str, level: int, subclass: str | None = None
) -> list[RulesFeature]:
    """Class (and subclass, when given) features gained at exactly that level, with `choices`."""
    return _features(db, class_name, subclass, level=level, exact=True)


def features_up_to(
    db: Session, class_name: str, level: int, subclass: str | None = None
) -> list[RulesFeature]:
    """Every class (and subclass) feature gained from level 1 to `level`."""
    return _features(db, class_name, subclass, level=level, exact=False)


def always_prepared(
    db: Session, class_name: str, level: int, subclass: str | None = None
) -> list[str]:
    """Spell names always prepared at that class level: the subclass spell table rows reached
    plus every `grants.always_prepared` of the features gained so far (no duplicate, in order)."""
    names: list[str] = []
    sub = get_subclass(db, class_name, subclass) if subclass else None
    if sub is not None:
        for row in sub.always_prepared or []:
            if int(row.get("level", 99)) <= level:
                names.extend(row.get("spells", []))
    for feature in features_up_to(db, class_name, level, subclass):
        names.extend((feature.grants or {}).get("always_prepared", []))
    return list(dict.fromkeys(names))


# ------------------------------------------------------------------------------------- options
def options(db: Session, group: str, *, level: int | None = None) -> list[RulesOption]:
    """The options of a group (`eldritch_invocation`, `metamagic`, `maneuver`...); with `level`,
    only those whose minimum level is reached."""
    query = select(RulesOption).where(RulesOption.group == group)
    if level is not None:
        query = query.where(or_(RulesOption.min_level.is_(None), RulesOption.min_level <= level))
    return list(db.scalars(query.order_by(RulesOption.name)))


def get_option(db: Session, group: str, name: str) -> RulesOption | None:
    return db.scalar(select(RulesOption).where(RulesOption.key == option_key(group, name)))


# --------------------------------------------------------------------------------------- feats
def get_feat(db: Session, name: str) -> RulesFeat | None:
    return db.scalar(select(RulesFeat).where(RulesFeat.key == text.slug(name)))


def feats_by_name(db: Session, names: Iterable[str]) -> list[RulesFeat]:
    keys = {text.slug(name) for name in names if name}
    if not keys:
        return []
    return list(db.scalars(select(RulesFeat).where(RulesFeat.key.in_(keys))))


def feats(db: Session, category: str | None = None) -> list[RulesFeat]:
    query = select(RulesFeat)
    if category:
        query = query.where(RulesFeat.category == category)
    return list(db.scalars(query.order_by(RulesFeat.name)))


@dataclass(frozen=True)
class CharacterFacts:
    """What a feat or option prerequisite is checked against.

    `level` = character level; `abilities` = scores by full name (« Strength »); `features` =
    prerequisite tags the character has (`spellcasting`, `pact_magic`, `fighting_style`);
    `armor_training` = `light` / `medium` / `heavy` / `shields`; `options` = names of the options
    already taken (« Pact of the Blade »); `feats` = names of the feats already taken."""

    level: int
    abilities: dict[str, int] = field(default_factory=dict)
    features: frozenset[str] = frozenset()
    armor_training: frozenset[str] = frozenset()
    options: frozenset[str] = frozenset()
    feats: frozenset[str] = frozenset()


def prerequisites_met(prerequisites: dict[str, Any], facts: CharacterFacts) -> bool:
    """True when every structured prerequisite holds. A prose-only prerequisite (a key such as
    `cantrip_summary`) is not checked here: the page asks the player."""
    if facts.level < int(prerequisites.get("min_level") or 0):
        return False
    abilities = prerequisites.get("abilities") or []
    if abilities:
        score = int(prerequisites.get("min_score") or 0)
        hits = [facts.abilities.get(name, 0) >= score for name in abilities]
        if not (any(hits) if prerequisites.get("satisfaction", "any") == "any" else all(hits)):
            return False
    tags = prerequisites.get("features") or []
    if tags:
        hits = [tag in facts.features for tag in tags]
        if not (
            any(hits) if prerequisites.get("features_satisfaction", "any") == "any" else all(hits)
        ):
            return False
    armor = prerequisites.get("armor_training")
    if armor and armor not in facts.armor_training:
        return False
    option = prerequisites.get("option")
    return not (option and option not in facts.options)


def available_feats(
    db: Session, facts: CharacterFacts, category: str | None = None
) -> list[RulesFeat]:
    """Feats whose prerequisites the character meets, minus those taken that are not repeatable."""
    return [
        feat
        for feat in feats(db, category)
        if prerequisites_met(feat.prerequisites or {}, facts)
        and (feat.repeatable or feat.name not in facts.feats)
    ]


def available_options(db: Session, group: str, facts: CharacterFacts) -> list[RulesOption]:
    """Options of a group the character may take (prerequisites met, not taken unless
    repeatable); `facts.level` = level in the class giving them (Warlock level for Invocations)."""
    return [
        option
        for option in options(db, group)
        if prerequisites_met(
            {"min_level": option.min_level or 0, **(option.prerequisites or {})}, facts
        )
        and (option.repeatable or option.name not in facts.options)
    ]
