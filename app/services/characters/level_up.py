"""Level Up: the DM grants the next level, the player makes that level's choices, Confirm applies.

Everything comes from the rules catalogue (`app/services/rules/catalog.py`): the class table row
(Proficiency Bonus, slots, cantrips, prepared spells, counters), the features gained
(`features_at`) and their structured `choices`, the feats and options with their prerequisites,
the preparation rules. Nothing is written per class.

Storage (`character_level_ups`, app-owned): a granted level is `pending`, `in_progress` once an
answer is saved, `done` after Confirm. Confirm builds a PATCH (`level_patch`) from the answers,
writes it into the profile and the actions, and changes the spells (`spells.add_spell`, the
level-up preparation permission). `import_dossier` calls `reapply_after_import`, which replays
the patch of every done level the imported file has not reached yet; a file that caught up is
left alone. The DM can undo the last done level (the profile, actions, spells and permission
go back to what they were).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app import text as text_tools
from app.models import (
    Character,
    CharacterLevelUp,
    CharacterSpell,
    RulesClass,
    RulesClassLevel,
    RulesFeat,
    RulesFeature,
    RulesOption,
    RulesSpell,
    RulesSubclass,
    utcnow,
)
from app.services.characters import level_patch as lp
from app.services.characters import rules_reference
from app.services.characters import spells as spell_rules
from app.services.characters.rolls import ABILITIES, SKILLS
from app.services.rules import catalog

OPEN = ("pending", "in_progress")
STATUS_LABELS = {"pending": "Waiting", "in_progress": "In Progress", "done": "Done"}
ABILITY_KEYS = {name: key for key, _f, _fa, _abbr, name in ABILITIES}
ABILITY_NAMES = {key: name for key, _f, _fa, _abbr, name in ABILITIES}
SKILL_NAMES = sorted(english for _french, english, _ability in SKILLS)
# PHB 2024 Rules Glossary « Damage Types » (PHB extraction l.4813: thirteen values)
DAMAGE_TYPES = (
    "Acid",
    "Bludgeoning",
    "Cold",
    "Fire",
    "Force",
    "Lightning",
    "Necrotic",
    "Piercing",
    "Poison",
    "Psychic",
    "Radiant",
    "Slashing",
    "Thunder",
)
ACTION_COSTS = {
    "action": "Action",
    "magic_action": "Magic Action",
    "bonus_action": "Bonus Action",
    "reaction": "Reaction",
    "part_of_attack_action": "Part of the Attack Action",
    "ritual": "Ritual",
    "rite_1_minute": "1 minute",
}
ACTION_KINDS = {
    "action": "action",
    "magic_action": "action",
    "bonus_action": "bonus",
    "reaction": "reaction",
}
# Pool recharges of the class features (PHB extraction l.2294-2307: « short_rest, long_rest » =
# one use back on a Short Rest, all on a Long Rest; « short_or_long_rest » = all on either).
POOL_RECHARGES = {
    "long_rest": "Long Rest",
    "short_or_long_rest": "Short Rest or Long Rest",
    "short_rest, long_rest": "Long Rest, 1 regained on a Short Rest",
}
RECHARGE_LABELS = {**POOL_RECHARGES, "once_per_turn": "Once per Turn", "per_turn": "Once per Turn"}
FEAT_CATEGORIES = {
    "origin": "Origin Feat",
    "general": "General Feat",
    "fighting_style": "Fighting Style Feat",
    "epic_boon": "Epic Boon Feat",
}
# choice kinds the flow renders as a list of options or as typed names
PICK_KINDS = {
    "subclass",
    "feat",
    "option",
    "skill_proficiency",
    "expertise",
    "saving_throw",
    "ability",
    "spell_list",
    "damage_type",
    "cantrip",
    "known_cantrip",
    "spell",
}
TEXT_KINDS = {"language", "tool", "weapon_mastery", "skill_or_tool"}
TEXT_PROMPTS = {
    "language": "Name the language",
    "tool": "Name the tool",
    "weapon_mastery": "Name the weapon",
    "skill_or_tool": "Name the skill or tool",
}
MAX_TEXT = 80


class LevelUpError(ValueError):
    """`code` is a key of the routes' English message dict."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --------------------------------------------------------------------------------- records
def open_record(character: Character) -> CharacterLevelUp | None:
    return next((r for r in character.level_ups if r.status in OPEN), None)


def done_records(character: Character) -> list[CharacterLevelUp]:
    return sorted((r for r in character.level_ups if r.status == "done"), key=lambda r: r.to_level)


def last_done(character: Character) -> CharacterLevelUp | None:
    records = done_records(character)
    return records[-1] if records else None


def problem(db: Session, character: Character) -> str | None:
    """Why the next level cannot be granted (an error code), or None."""
    caster = spell_rules.caster_of(db, character)
    if caster.multiclass:
        return "multiclass"
    if caster.rules_class is None or caster.level is None or caster.level_row is None:
        return "no_class"
    if caster.level >= 20:
        return "max_level"
    if open_record(character) is not None:
        return "open"
    return None


def grant(db: Session, character: Character) -> CharacterLevelUp:
    code = problem(db, character)
    if code:
        raise LevelUpError(code)
    caster = spell_rules.caster_of(db, character)
    level = int(caster.level or 0)
    existing = next((r for r in character.level_ups if r.to_level == level + 1), None)
    if existing is not None:
        # a done record above the sheet's level: the profile was replaced by hand
        raise LevelUpError("exists")
    record = CharacterLevelUp(
        class_name=caster.rules_class.name if caster.rules_class else caster.class_name,
        from_level=level,
        to_level=level + 1,
        status="pending",
        choices={},
    )
    character.level_ups.append(record)
    db.flush()
    return record


def cancel(db: Session, character: Character) -> CharacterLevelUp:
    record = open_record(character)
    if record is None:
        raise LevelUpError("not_open")
    character.level_ups.remove(record)
    db.flush()
    return record


# ------------------------------------------------------------------------------------- steps
@dataclass
class Choice:
    value: str
    label: str
    note: str = ""
    entry: rules_reference.RulesEntry | None = None


@dataclass
class Step:
    """One screen of the flow. `form`: hp | pick | asi | text | decide | replace."""

    id: str
    form: str
    title: str
    prompt: str
    source: str = ""
    count: int = 0
    options: list[Choice] = field(default_factory=list)
    drops: list[Choice] = field(default_factory=list)
    datalist: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    answer: dict[str, Any] | None = None
    entry: rules_reference.RulesEntry | None = None

    @property
    def done(self) -> bool:
        return self.answer is not None

    @property
    def multiple(self) -> bool:
        return self.count != 1

    def label_of(self, value: str) -> str:
        for item in [*self.options, *self.drops]:
            if item.value == value:
                return item.label
        return value

    @property
    def summary(self) -> str:
        answer = self.answer
        if answer is None:
            return ""
        if self.form == "hp":
            if answer.get("method") == "roll":
                return f"Rolled {answer.get('roll')} on the Hit Point Die"
            return "Fixed value"
        if self.form == "pick":
            return ", ".join(self.label_of(value) for value in answer.get("picks", []))
        if self.form == "asi":
            totals: dict[str, int] = {}
            for value in answer.get("picks", []):
                totals[value] = totals.get(value, 0) + 1
            return ", ".join(f"{ABILITY_NAMES.get(k, k)} +{n}" for k, n in totals.items())
        if self.form == "text":
            return ", ".join(answer.get("texts", []))
        if self.form == "replace":
            if not answer.get("drop"):
                return "No change"
            return f"{self.label_of(answer['take'])} replaces {self.label_of(answer['drop'])}"
        if self.form == "decide":
            return answer.get("text") or "To settle with your DM"
        return ""


@dataclass(frozen=True)
class Gain:
    label: str
    value: str
    entry: rules_reference.RulesEntry | None = None


@dataclass
class Plan:
    record: CharacterLevelUp
    character: Character
    class_name: str
    rules_class: RulesClass
    old_row: RulesClassLevel
    new_row: RulesClassLevel
    subclass: RulesSubclass | None
    features: list[RulesFeature]
    steps: list[Step]
    gains: list[Gain]
    notes: list[str]

    @property
    def level(self) -> int:
        return self.record.to_level

    @property
    def missing(self) -> list[Step]:
        return [step for step in self.steps if not step.done]

    def step(self, step_id: str) -> Step | None:
        return next((step for step in self.steps if step.id == step_id), None)


@dataclass
class _Ctx:
    db: Session
    character: Character
    record: CharacterLevelUp
    caster: spell_rules.Caster
    rules_class: RulesClass
    old_row: RulesClassLevel
    new_row: RulesClassLevel
    combat: dict[str, Any]
    answers: dict[str, Any]
    subclass: RulesSubclass | None = None
    corpus: str = ""
    feats_taken: set[str] = field(default_factory=set)
    options_taken: set[str] = field(default_factory=set)
    steps: list[Step] = field(default_factory=list)

    @property
    def level(self) -> int:
        return self.record.to_level

    @property
    def sheet(self) -> dict[str, Any]:
        return lp.sheet_of(self.combat)

    def answer(self, step_id: str) -> dict[str, Any] | None:
        value = self.answers.get(step_id)
        return value if isinstance(value, dict) else None


def _corpus(combat: dict[str, Any]) -> str:
    sheet = combat.get("sheet") or {}
    parts = [str(s.get("text") or "") for s in sheet.get("sections") or [] if isinstance(s, dict)]
    parts += [str(s.get("title") or "") for s in sheet.get("sections") or [] if isinstance(s, dict)]
    parts += [
        f"{e.get('label')}: {e.get('value')}"
        for e in sheet.get("identity") or []
        if isinstance(e, dict)
    ]
    return "\n".join(parts)


def _mentions(corpus: str, name: str) -> bool:
    """The name stands alone in the sheet texts: not inside a longer title (« Sentinel Shield »
    does not mean the Sentinel feat)."""
    for match in re.finditer(rf"(?<![\w']){re.escape(name)}(?![\w'])", corpus):
        after = corpus[match.end() : match.end() + 3]
        before = corpus[max(match.start() - 30, 0) : match.start()]
        if re.match(r" [A-Z]", after):
            continue
        if re.search(r"[A-Z][\w']+ $", before):
            continue
        return True
    return False


def _taken(db: Session, ctx: _Ctx) -> None:
    feats = catalog.feats(ctx.db)
    ctx.feats_taken = {feat.name for feat in feats if _mentions(ctx.corpus, feat.name)}
    sub_name = ctx.subclass.name if ctx.subclass else None
    groups = {
        str(choice.get("group"))
        for feature in catalog.features_up_to(db, ctx.rules_class.name, 20, sub_name)
        for choice in feature.choices or []
        if choice.get("kind") == "option" and choice.get("group")
    }
    names: set[str] = set()
    for group in groups:
        names |= {o.name for o in catalog.options(db, group) if _mentions(ctx.corpus, o.name)}
    for record in done_records(ctx.character):
        taken = (record.spells or {}).get("taken") or {}
        ctx.feats_taken |= set(taken.get("feats", []))
        names |= set(taken.get("options", []))
        names -= set(taken.get("dropped_options", []))
        ctx.feats_taken -= set(taken.get("dropped_feats", []))
    ctx.options_taken = names


def _scores(combat: dict[str, Any]) -> dict[str, int]:
    found = {}
    for key, name in ABILITY_NAMES.items():
        entry = lp.ability_entry(combat, key)
        score = lp.number(entry.get("score")) if entry else None
        if score is not None:
            found[name] = score
    return found


def _armor(corpus: str) -> frozenset[str]:
    match = re.search(r"Armor:\[/b\]([^\n]*)", corpus) or re.search(r"Armor:([^\n]*)", corpus)
    words = set(re.findall(r"[a-z]+", (match.group(1) if match else "").casefold()))
    found = {word for word in ("light", "medium", "heavy") if word in words}
    if words & {"shield", "shields"}:
        found |= {"shield", "shields"}
    return frozenset(found)


def _facts(ctx: _Ctx) -> catalog.CharacterFacts:
    tags = set()
    if ctx.rules_class.caster in ("full", "half"):
        tags.add("spellcasting")
    if ctx.rules_class.caster == "pact":
        tags.add("pact_magic")
    if ctx.subclass is not None and ctx.subclass.spellcasting:
        tags.add("spellcasting")
    styles = {feat.name for feat in catalog.feats(ctx.db, "fighting_style")}
    if ctx.feats_taken & styles or any(
        f.name == "Fighting Style"
        for f in catalog.features_up_to(ctx.db, ctx.rules_class.name, ctx.level)
    ):
        tags.add("fighting_style")
    return catalog.CharacterFacts(
        level=ctx.level,
        abilities=_scores(ctx.combat),
        features=frozenset(tags),
        armor_training=_armor(ctx.corpus),
        options=frozenset(ctx.options_taken),
        feats=frozenset(ctx.feats_taken),
    )


# ----------------------------------------------------------------- skill and save situation
def _skill_bonus(ctx: _Ctx, english: str) -> tuple[int | None, bool, bool]:
    """(bonus, proficient, expertise) of a skill from the sheet."""
    pb = lp.number(ctx.sheet.get("proficiency_bonus")) or ctx.old_row.proficiency_bonus
    for entry in ctx.sheet.get("skills") or []:
        if not isinstance(entry, dict):
            continue
        known = lp.skill_of(entry.get("label"))
        if known is None or known[1] != english:
            continue
        bonus = lp.number(entry.get("bonus"))
        modifier = lp.ability_modifier(ctx.combat, known[2]) or 0
        expertise = "expertise" in str(entry.get("label")).casefold() or (
            bonus is not None and bonus == modifier + 2 * pb
        )
        proficient = (
            expertise
            or bool(entry.get("proficient"))
            or (bonus is not None and bonus == modifier + pb)
        )
        return bonus, proficient, expertise
    return None, False, False


def _save_proficient(ctx: _Ctx, key: str) -> bool:
    entry = lp.ability_entry(ctx.combat, key)
    return bool(entry and entry.get("save_proficient"))


# ------------------------------------------------------------------------- spells helpers
def _rows(ctx: _Ctx) -> dict[str, CharacterSpell]:
    return {row.spell_key: row for row in ctx.character.spells}


def _spell_choice(spell: RulesSpell) -> Choice:
    level = "Cantrip" if spell.level == 0 else f"Level {spell.level} Spell"
    note = " · ".join(part for part in (level, spell.school) if part)
    return Choice(spell.name, spell.name, note)


def _class_list(ctx: _Ctx) -> str:
    rules = ctx.rules_class.preparation or {}
    if ctx.subclass is not None and (ctx.subclass.spellcasting or {}).get("list"):
        return str(ctx.subclass.spellcasting["list"])
    return str(rules.get("list") or ctx.rules_class.name)


def _sub_row(ctx: _Ctx, level: int) -> dict[str, Any]:
    if ctx.subclass is None:
        return {}
    for row in (ctx.subclass.spellcasting or {}).get("levels") or []:
        if int(row.get("level") or 0) == level:
            return dict(row)
    return {}


def _slots(ctx: _Ctx, row: RulesClassLevel) -> list[int]:
    own = list(row.spell_slots or [])
    if any(own):
        return own
    return list(_sub_row(ctx, row.level).get("spell_slots") or own)


def _max_level(ctx: _Ctx, row: RulesClassLevel) -> int:
    levels = [index + 1 for index, count in enumerate(_slots(ctx, row)) if count]
    return max(max(levels, default=0), row.pact_slot_level or 0)


def _prepared(ctx: _Ctx, row: RulesClassLevel) -> int:
    if row.prepared_spells is not None:
        return row.prepared_spells
    return int(_sub_row(ctx, row.level).get("prepared_spells") or 0)


def _picked(ctx: _Ctx, kinds: set[str]) -> list[str]:
    """Spell names picked in earlier steps of the given internal kinds (this level)."""
    names: list[str] = []
    for step in ctx.steps:
        if step.data.get("spell_kind") in kinds and step.answer:
            names += step.answer.get("picks", [])
            if step.answer.get("take"):
                names.append(step.answer["take"])
    return names


def _spell_options(
    ctx: _Ctx,
    lists: list[str],
    *,
    level: int | None = None,
    max_level: int | None = None,
    schools: list[str] | None = None,
    ritual: bool | None = None,
    exclude: set[str] | None = None,
    cantrips: bool = False,
) -> list[Choice]:
    found: dict[str, Any] = {}
    low = level if level is not None else (0 if cantrips else 1)
    high = level if level is not None else (max_level if max_level is not None else 9)
    for name in lists or [_class_list(ctx)]:
        for spell in catalog.spells_for_class(
            ctx.db, name, high, min_level=low, schools=schools or (), ritual=ritual
        ):
            found.setdefault(spell.key, spell)
    exclude = exclude or set()
    return [
        _spell_choice(spell)
        for spell in sorted(found.values(), key=lambda s: (s.level, s.name))
        if spell.key not in exclude
    ]


def _known_keys(ctx: _Ctx, *, book: bool = False) -> set[str]:
    rows = _rows(ctx)
    if book:
        return {key for key, row in rows.items() if row.in_spellbook}
    return {
        key
        for key, row in rows.items()
        if row.level == 0 or row.prepared or row.always_prepared or row.in_spellbook
    }


# ----------------------------------------------------------------------- step construction
def _add(ctx: _Ctx, step: Step) -> Step:
    step.answer = ctx.answer(step.id)
    ctx.steps.append(step)
    return step


def _count(ctx: _Ctx, choice: dict[str, Any], at_level: int) -> int:
    if choice.get("count") is not None:
        return int(choice["count"])
    column = choice.get("count_column")
    if column:
        # a feature gained at this level: the whole count of the class table column
        return int(lp.number(ctx.new_row.counters.get(column)) or 0)
    if choice.get("count_formula") == "proficiency_bonus":
        return ctx.new_row.proficiency_bonus
    return 1


def _choice_step(
    ctx: _Ctx,
    choice: dict[str, Any],
    step_id: str,
    source: str,
    count: int,
    siblings: str = "",
    recharge: str = "",
) -> None:
    """One step for a catalogue choice (and its nested steps once answered)."""
    kind = str(choice.get("kind") or "")
    title = str(choice.get("label") or source)
    data = {"choice": choice, "kind": kind, "siblings": siblings, "recharge": recharge}
    if count <= 0:
        return
    if kind in TEXT_KINDS:
        step = Step(
            step_id,
            "text",
            title,
            f"{TEXT_PROMPTS[kind]} you gain"
            + (f" ({count} in all)" if count > 1 else "")
            + ". Agree on it with your DM if you are not sure.",
            source,
            count,
            datalist=SKILL_NAMES if kind == "skill_or_tool" else [],
            data=data,
        )
        _add(ctx, step)
        return
    if kind not in PICK_KINDS:
        _add(
            ctx,
            Step(
                step_id,
                "decide",
                title,
                "Decide this with your DM: write down what you agreed on (optional).",
                source,
                0,
                data=data,
            ),
        )
        return
    options = _options(ctx, choice, kind, step_id, siblings)
    if not options:
        _add(
            ctx,
            Step(
                step_id,
                "decide",
                title,
                "Nothing in the rules database fits this choice: decide it with your DM.",
                source,
                0,
                data=data,
            ),
        )
        return
    noun = "option" if count == 1 else "options"
    step = _add(
        ctx,
        Step(
            step_id,
            "pick",
            title,
            f"Choose {count} {noun}." if count > 1 else "Choose one.",
            source,
            count,
            options=options,
            data={**data, "spell_kind": kind if kind in ("cantrip", "spell") else ""},
        ),
    )
    if step.answer:
        _nested(ctx, step, kind, step.answer.get("picks", []))


def _options(
    ctx: _Ctx, choice: dict[str, Any], kind: str, step_id: str, siblings: str
) -> list[Choice]:
    db = ctx.db
    if kind == "subclass":
        return [
            Choice(sub.name, sub.label) for sub in catalog.subclasses_of(db, ctx.rules_class.name)
        ]
    if kind == "feat":
        facts = _facts(ctx)
        categories = choice.get("categories") or []
        feats = [
            feat
            for feat in catalog.available_feats(db, facts)
            if not categories or feat.category in categories
        ]
        default = choice.get("default")
        suggested = choice.get("suggested_category")
        feats.sort(key=lambda f: (f.name != default, f.category != suggested, f.category, f.name))
        found = [Choice(f.name, f.name, FEAT_CATEGORIES.get(f.category, "")) for f in feats]
        for alt in choice.get("alternatives") or []:
            option = catalog.get_option(db, str(alt.get("group")), str(alt.get("name")))
            if option is not None:
                found.append(
                    Choice(f"option:{option.group}:{option.name}", option.name, "Instead of a feat")
                )
        return found
    if kind == "option":
        facts = _facts(ctx)
        group = str(choice.get("group") or "")
        return [
            Choice(o.name, o.name, _option_note(o))
            for o in catalog.available_options(db, group, facts)
            if (not o.class_name or o.class_name == ctx.rules_class.name)
            and (o.prerequisites or {}).get("subclass")
            in (None, getattr(ctx.subclass, "name", None))
        ]
    if kind == "skill_proficiency":
        names = list(choice.get("options") or [])
        if not names and choice.get("options_from_class"):
            klass = catalog.get_class(db, str(choice["options_from_class"]))
            names = list(((klass.skill_choice if klass else {}) or {}).get("options") or [])
        names = names or SKILL_NAMES
        found = []
        for name in names:
            _bonus, proficient, expertise = _skill_bonus(ctx, name)
            if not proficient:
                found.append(Choice(name, name))
            elif choice.get("expertise_if_proficient") and not expertise:
                found.append(Choice(name, name, "Proficient already: you gain Expertise"))
        return found
    if kind == "expertise":
        names = list(choice.get("options") or SKILL_NAMES)
        return [
            Choice(name, name)
            for name in names
            if _skill_bonus(ctx, name)[1] and not _skill_bonus(ctx, name)[2]
        ]
    if kind == "saving_throw":
        names = list(choice.get("options") or ABILITY_KEYS)
        free = [
            n for n in names if n in ABILITY_KEYS and not _save_proficient(ctx, ABILITY_KEYS[n])
        ]
        if not free and choice.get("fallback_options"):
            free = [
                n for n in choice["fallback_options"] if not _save_proficient(ctx, ABILITY_KEYS[n])
            ]
        return [Choice(name, f"{name} Saving Throw") for name in free]
    if kind in ("ability", "spell_list"):
        return [Choice(str(v), str(v)) for v in choice.get("options") or []]
    if kind == "damage_type":
        values = choice.get("options") or DAMAGE_TYPES
        excluded = set(choice.get("excluded") or [])
        return [Choice(v, v) for v in values if v not in excluded]
    lists = list(choice.get("lists") or [])
    if choice.get("lists_from") and siblings:
        sibling = ctx.answer(f"{siblings}{choice['lists_from']}")
        lists = list((sibling or {}).get("picks", [])) or lists
    if kind == "cantrip":
        return _spell_options(ctx, lists, level=0, exclude=_known_keys(ctx))
    if kind == "known_cantrip":
        rows = [row for row in ctx.character.spells if row.level == 0]
        spells = catalog.spells_by_name(db, [row.name for row in rows])
        found = []
        for row in rows:
            spell = spells.get(row.spell_key)
            if lists and spell is not None and not set(lists) & set(spell.classes or []):
                continue
            found.append(Choice(row.name, row.name))
        return found
    if kind == "spell":
        if choice.get("from") == "spellbook":
            level = choice.get("level")
            return [
                Choice(row.name, row.name, f"Level {row.level} Spell")
                for row in sorted(ctx.character.spells, key=lambda r: (r.level, r.name))
                if row.in_spellbook and (level is None or row.level == int(level))
            ]
        level = choice.get("level")
        top = choice.get("max_level")
        if level is None and top is None:
            top = _max_level(ctx, ctx.new_row) or 1
        exclude = _known_keys(ctx, book=bool(choice.get("spellbook")))
        exclude |= {spell_rules.key_of(name) for name in _picked(ctx, {"spell", "spellbook"})}
        return _spell_options(
            ctx,
            lists,
            level=int(level) if level is not None else None,
            max_level=int(top) if top is not None else None,
            schools=list(choice.get("schools") or []),
            ritual=choice.get("ritual"),
            exclude=exclude,
            # « a cantrip or a spell for which you have spell slots » (Magical Discoveries)
            cantrips=bool(choice.get("include_cantrips")),
        )
    return []


def _option_note(option: RulesOption) -> str:
    needs = (option.prerequisites or {}).get("option")
    return f"Requires {needs}" if needs else ""


def _nested(ctx: _Ctx, step: Step, kind: str, picks: list[str]) -> None:
    """The steps a chosen feat or option opens (Ability Score Increase, its own choices)."""
    for value in picks:
        prefix = f"{step.id}>{text_tools.slug(value)}>"
        if kind == "feat" and value.startswith("option:"):
            _, group, name = value.split(":", 2)
            option = catalog.get_option(ctx.db, group, name)
            if option is not None:
                for choice in option.choices or []:
                    _choice_step(
                        ctx,
                        choice,
                        prefix + str(choice.get("key")),
                        option.name,
                        _count(ctx, choice, ctx.level),
                        prefix,
                    )
            continue
        if kind == "feat":
            feat = catalog.get_feat(ctx.db, value)
            if feat is None:
                continue
            _asi_step(ctx, feat, prefix + "asi")
            for choice in feat.choices or []:
                if choice.get("timing") == "level_up_replace":
                    continue
                _choice_step(
                    ctx,
                    choice,
                    prefix + str(choice.get("key")),
                    feat.name,
                    _count(ctx, choice, ctx.level),
                    prefix,
                )
        elif kind == "option":
            option = catalog.get_option(ctx.db, str(step.data["choice"].get("group")), value)
            if option is None:
                continue
            for choice in option.choices or []:
                _choice_step(
                    ctx,
                    choice,
                    prefix + str(choice.get("key")),
                    option.name,
                    _count(ctx, choice, ctx.level),
                    prefix,
                )


def _asi_step(ctx: _Ctx, feat: RulesFeat, step_id: str) -> None:
    increase = feat.ability_increase or {}
    mode = increase.get("mode")
    if mode not in ("plus_2_one_or_plus_1_two", "plus_1_one"):
        return
    scores = _scores(ctx.combat)
    names = list(increase.get("abilities") or ABILITY_KEYS)
    if increase.get("restriction") == "lacks_save_proficiency":
        names = [n for n in names if not _save_proficient(ctx, ABILITY_KEYS[n])]
    cap = int(increase.get("cap") or 20)
    options = [
        Choice(ABILITY_KEYS[n], n, f"Score {scores[n]}" if n in scores else "")
        for n in names
        if n in ABILITY_KEYS and scores.get(n, 0) < cap
    ]
    two = mode == "plus_2_one_or_plus_1_two"
    _add(
        ctx,
        Step(
            step_id,
            "asi",
            "Ability Score Increase",
            (
                "Increase one ability score by 2, or two ability scores by 1 (choose the same "
                f"ability twice for +2). No score can go above {cap}."
                if two
                else f"Increase one ability score by 1. No score can go above {cap}."
            ),
            feat.name,
            2 if two else 1,
            options=options,
            data={
                "cap": cap,
                "kind": "asi",
                "scores": {ABILITY_KEYS[n]: scores[n] for n in names if n in scores},
            },
        ),
    )


def _replace_step(
    ctx: _Ctx,
    step_id: str,
    title: str,
    source: str,
    drops: list[Choice],
    takes: list[Choice],
    data: dict[str, Any],
) -> None:
    if not drops or not takes:
        return
    _add(
        ctx,
        Step(
            step_id,
            "replace",
            title,
            "You may replace one of them (optional): pick what you give up and what you take.",
            source,
            1,
            options=takes,
            drops=drops,
            data=data,
        ),
    )


def _earlier_feature_steps(ctx: _Ctx) -> None:
    """Choices of features gained before this level that act again now: a count that grows
    with the class table (`count_column`), « on level up you may replace one » (`replace`), and
    more spells when a new spell slot level opens (`then`)."""
    sub_name = ctx.subclass.name if ctx.subclass else None
    old_max, new_max = _max_level(ctx, ctx.old_row), _max_level(ctx, ctx.new_row)
    for feature in catalog.features_up_to(ctx.db, ctx.rules_class.name, ctx.level - 1, sub_name):
        for choice in feature.choices or []:
            base = f"{feature.key}:{choice.get('key')}"
            column = choice.get("count_column")
            if column:
                old = lp.number(ctx.old_row.counters.get(column)) or 0
                new = lp.number(ctx.new_row.counters.get(column)) or 0
                if new > old:
                    _choice_step(ctx, choice, base + ":more", feature.label, new - old)
            then = choice.get("then") or {}
            if then.get("on") == "new_spell_slot_level" and new_max > old_max:
                more = {**choice, "max_level": new_max}
                _choice_step(ctx, more, base + ":then", feature.label, int(then.get("count") or 1))
            replace = choice.get("replace") or {}
            if replace.get("when") == "level_up":
                _replace_choice(ctx, feature, choice, base + ":replace")


def _replace_choice(ctx: _Ctx, feature: RulesFeature, choice: dict[str, Any], step_id: str) -> None:
    kind = choice.get("kind")
    title = f"{choice.get('label') or feature.label}: Replace One"
    if kind == "option":
        group = str(choice.get("group"))
        names = sorted(
            o.name for o in catalog.options(ctx.db, group) if o.name in ctx.options_taken
        )
        facts = _facts(ctx)
        takes = [
            Choice(o.name, o.name, _option_note(o))
            for o in catalog.available_options(ctx.db, group, facts)
        ]
        drops = [Choice(name, name) for name in names]
        _replace_step(
            ctx,
            step_id,
            title,
            feature.label,
            drops,
            takes,
            {"kind": "option_replace", "group": group},
        )
    elif kind == "feat":
        categories = choice.get("categories") or []
        feats = {f.name: f for f in catalog.feats(ctx.db)}
        drops = [
            Choice(n, n)
            for n in sorted(ctx.feats_taken)
            if n in feats and (not categories or feats[n].category in categories)
        ]
        takes = [
            Choice(f.name, f.name)
            for f in catalog.available_feats(ctx.db, _facts(ctx))
            if not categories or f.category in categories
        ]
        _replace_step(ctx, step_id, title, feature.label, drops, takes, {"kind": "feat_replace"})
    elif kind in ("spell", "cantrip"):
        rows = [
            r
            for r in ctx.character.spells
            if text_tools.slug(r.source) == text_tools.slug(feature.label)
        ]
        drops = [
            Choice(r.name, r.name, f"Level {r.level} Spell" if r.level else "Cantrip") for r in rows
        ]
        level = 0 if kind == "cantrip" else choice.get("level")
        takes = _spell_options(
            ctx,
            list(choice.get("lists") or []),
            level=int(level) if level is not None else None,
            max_level=None if level is not None else _max_level(ctx, ctx.new_row),
            exclude=_known_keys(ctx),
        )
        _replace_step(
            ctx,
            step_id,
            title,
            feature.label,
            drops,
            takes,
            {
                "kind": "spell_replace",
                "always": bool(choice.get("always_prepared")),
                "spell_kind": "spell",
            },
        )


def _feat_replace_steps(ctx: _Ctx) -> None:
    """Feats taken earlier whose choices say « when you gain a level you may replace one »
    (Magic Initiate): the spells the feat gave can be swapped for one of the same level."""
    for name in sorted(ctx.feats_taken):
        feat = catalog.get_feat(ctx.db, name)
        if feat is None:
            continue
        for choice in feat.choices or []:
            if choice.get("timing") != "level_up_replace" or choice.get("kind") not in (
                "spell",
                "cantrip",
            ):
                continue
            rows = [
                r
                for r in ctx.character.spells
                if text_tools.slug(feat.name) in text_tools.slug(r.source)
            ]
            if not rows:
                continue
            listed = re.search(rf"{re.escape(feat.name)}\s*\(([A-Za-z]+)\)", ctx.corpus)
            lists = [listed.group(1)] if listed else []
            if not lists:
                for sibling in feat.choices or []:
                    if sibling.get("kind") == "spell_list":
                        lists = list(sibling.get("options") or [])
            levels = sorted({r.level for r in rows})
            takes: list[Choice] = []
            for level in levels:
                takes += _spell_options(ctx, lists, level=level, exclude=_known_keys(ctx))
            drops = [
                Choice(r.name, r.name, f"Level {r.level} Spell" if r.level else "Cantrip")
                for r in rows
            ]
            _replace_step(
                ctx,
                f"feat:{feat.key}:{choice.get('key')}:replace",
                f"{feat.name}: Replace a Spell",
                feat.name,
                drops,
                takes,
                {
                    "kind": "spell_replace",
                    "same_level": True,
                    "feat": feat.name,
                    "spell_kind": "spell",
                },
            )


def _spell_steps(ctx: _Ctx) -> None:
    rules = ctx.rules_class.preparation or {}
    if not rules and not (ctx.subclass and ctx.subclass.spellcasting):
        return
    class_list = _class_list(ctx)
    new_max = _max_level(ctx, ctx.new_row)
    book = rules.get("source") == "spellbook"
    if book:
        per_level = int((rules.get("spellbook") or {}).get("per_level") or 0)
        if per_level:
            exclude = _known_keys(ctx, book=True) | {
                spell_rules.key_of(n) for n in _picked(ctx, {"spell"})
            }
            options = _spell_options(ctx, [class_list], max_level=new_max, exclude=exclude)
            _add(
                ctx,
                Step(
                    "class:spellbook",
                    "pick",
                    "Spellbook",
                    f"Copy {per_level} {class_list} spells into your Spellbook, of a level you "
                    "have spell slots for.",
                    ctx.rules_class.name,
                    per_level,
                    options=options,
                    data={"spell_kind": "spellbook"},
                ),
            )
    new_cantrips = (ctx.new_row.cantrips or 0) - (ctx.old_row.cantrips or 0)
    if new_cantrips > 0:
        options = _spell_options(ctx, [class_list], level=0, exclude=_known_keys(ctx))
        _add(
            ctx,
            Step(
                "class:cantrips",
                "pick",
                "New Cantrips",
                f"Learn {new_cantrips} new {class_list} cantrip{'s' if new_cantrips > 1 else ''}.",
                ctx.rules_class.name,
                new_cantrips,
                options=options,
                data={"spell_kind": "cantrip"},
            ),
        )
    new_prepared = _prepared(ctx, ctx.new_row) - _prepared(ctx, ctx.old_row)
    if new_prepared > 0:
        taken = _known_keys(ctx) - {
            key
            for key, row in _rows(ctx).items()
            if row.in_spellbook and not row.prepared and not row.always_prepared and row.level > 0
        }
        # spells the new level makes Always Prepared (subclass table, features) never count
        sub_name = ctx.subclass.name if ctx.subclass else None
        taken |= {
            spell_rules.key_of(name)
            for name in catalog.always_prepared(ctx.db, ctx.rules_class.name, ctx.level, sub_name)
        }
        rows = _rows(ctx)
        if book:
            names = {
                row.name: row.level
                for row in ctx.character.spells
                if row.in_spellbook
                and not row.prepared
                and not row.always_prepared
                and 1 <= row.level <= new_max
            }
            for name in _picked(ctx, {"spellbook", "spell"}):
                spell = catalog.get_spell(ctx.db, name)
                row = rows.get(spell.key) if spell is not None else None
                if row is not None and (row.prepared or row.always_prepared):
                    continue
                if spell is not None and 1 <= spell.level <= new_max and spell.key not in taken:
                    names.setdefault(spell.name, spell.level)
            names = {n: lvl for n, lvl in names.items() if spell_rules.key_of(n) not in taken}
            options = [
                Choice(n, n, f"Level {lvl} Spell")
                for n, lvl in sorted(names.items(), key=lambda item: (item[1], item[0]))
            ]
        else:
            options = _spell_options(ctx, [class_list], max_level=new_max, exclude=taken)
        _add(
            ctx,
            Step(
                "class:prepared",
                "pick",
                "New Prepared Spells",
                f"You can prepare {new_prepared} more spell{'s' if new_prepared > 1 else ''}: "
                "choose them now.",
                ctx.rules_class.name,
                new_prepared,
                options=options,
                data={"spell_kind": "prepared"},
            ),
        )
    cantrip_rule = (rules.get("cantrips") or {}).get("replace") or {}
    if cantrip_rule.get("when") == "level_up":
        spells = catalog.spells_by_name(
            ctx.db, [r.name for r in ctx.character.spells if r.level == 0]
        )
        drops = [
            Choice(r.name, r.name)
            for r in ctx.character.spells
            if r.level == 0
            and (not r.source or r.source == ctx.rules_class.name)
            and (
                spells.get(r.spell_key) is None or class_list in (spells[r.spell_key].classes or [])
            )
        ]
        exclude = _known_keys(ctx) | {spell_rules.key_of(n) for n in _picked(ctx, {"cantrip"})}
        takes = _spell_options(ctx, [class_list], level=0, exclude=exclude)
        _replace_step(
            ctx,
            "class:cantrip-replace",
            "Replace a Cantrip",
            ctx.rules_class.name,
            drops,
            takes,
            {"kind": "spell_replace", "spell_kind": "cantrip"},
        )


def _context(db: Session, character: Character, record: CharacterLevelUp) -> _Ctx:
    spell_rules.ensure_spells(db, character)
    caster = spell_rules.caster_of(db, character)
    if caster.rules_class is None:
        raise LevelUpError("no_class")
    rules_class = caster.rules_class
    old_row = catalog.class_level(db, rules_class.name, record.from_level)
    new_row = catalog.class_level(db, rules_class.name, record.to_level)
    if old_row is None or new_row is None:
        raise LevelUpError("no_class")
    combat = copy.deepcopy((character.profile.combat if character.profile else None) or {})
    ctx = _Ctx(
        db=db,
        character=character,
        record=record,
        caster=caster,
        rules_class=rules_class,
        old_row=old_row,
        new_row=new_row,
        combat=combat,
        answers=dict(record.choices or {}),
        subclass=caster.subclass,
    )
    ctx.corpus = _corpus(combat)
    _taken(db, ctx)
    return ctx


def build_plan(db: Session, character: Character, record: CharacterLevelUp | None = None) -> Plan:
    record = record or open_record(character)
    if record is None:
        raise LevelUpError("not_open")
    ctx = _context(db, character, record)
    hit_die = ctx.rules_class.hit_die
    _add(
        ctx,
        Step(
            "hp",
            "hp",
            "Hit Points",
            f"Roll your Hit Point Die (d{hit_die}) with a real die and type the result, or take "
            "the fixed value.",
            ctx.rules_class.name,
            1,
            data={"die": hit_die, "fixed": ctx.rules_class.hp_per_level},
        ),
    )
    features = list(catalog.features_at(db, ctx.rules_class.name, ctx.level))
    for feature in [f for f in features if f.subclass_id is None]:
        for choice in feature.choices or []:
            if choice.get("kind") == "subclass":
                step = Step(
                    f"{feature.key}:{choice.get('key')}",
                    "pick",
                    "Subclass",
                    f"Choose your {ctx.rules_class.name} subclass.",
                    feature.label,
                    1,
                    options=_options(ctx, choice, "subclass", "", ""),
                    data={"choice": choice, "kind": "subclass"},
                )
                _add(ctx, step)
                if step.answer and step.answer.get("picks"):
                    ctx.subclass = catalog.get_subclass(
                        db, ctx.rules_class.name, step.answer["picks"][0]
                    )
    if ctx.subclass is not None:
        features = catalog.features_at(db, ctx.rules_class.name, ctx.level, ctx.subclass.name)
    for feature in features:
        for choice in feature.choices or []:
            if choice.get("kind") == "subclass":
                continue
            if choice.get("timing") == "level_up_replace":
                continue
            _choice_step(
                ctx,
                choice,
                f"{feature.key}:{choice.get('key')}",
                feature.label,
                _count(ctx, choice, ctx.level),
                recharge=feature.recharge,
            )
    _earlier_feature_steps(ctx)
    _feat_replace_steps(ctx)
    _spell_steps(ctx)
    gains, notes = _gains(ctx, features)
    _attach_rules(ctx, features)
    return Plan(
        record=record,
        character=character,
        class_name=ctx.rules_class.name,
        rules_class=ctx.rules_class,
        old_row=ctx.old_row,
        new_row=ctx.new_row,
        subclass=ctx.subclass,
        features=list(features),
        steps=ctx.steps,
        gains=gains,
        notes=notes,
    )


def _attach_rules(ctx: _Ctx, features: list[RulesFeature]) -> None:
    """The rules entry of every step's feature and of every option offered (read in a sheet)."""
    by_label = {feature.label: feature for feature in features}
    spell_values: list[str] = []
    feat_values: list[str] = []
    for step in ctx.steps:
        feature = by_label.get(step.source)
        if feature is not None:
            step.entry = rules_reference.entry_of_feature(feature)
        kind = step.data.get("kind")
        if kind in ("cantrip", "spell"):
            spell_values += [choice.value for choice in step.options]
        elif kind == "feat":
            feat_values += [c.value for c in step.options if not c.value.startswith("option:")]
    spells = catalog.spells_by_name(ctx.db, spell_values)
    feats = {feat.name: feat for feat in catalog.feats_by_name(ctx.db, feat_values)}
    for step in ctx.steps:
        kind = step.data.get("kind")
        group = str((step.data.get("choice") or {}).get("group") or "")
        for choice in step.options:
            entry = None
            if kind in ("cantrip", "spell"):
                spell = spells.get(catalog.spell_lookup_key(choice.value))
                entry = rules_reference.entry_of(spell) if spell else None
            elif kind == "feat" and choice.value.startswith("option:"):
                _, option_group, name = choice.value.split(":", 2)
                option = catalog.get_option(ctx.db, option_group, name)
                entry = rules_reference.entry_of_option(option) if option else None
            elif kind == "feat":
                feat = feats.get(choice.value)
                entry = rules_reference.entry_of_feat(feat) if feat else None
            elif kind == "option" and group:
                option = catalog.get_option(ctx.db, group, choice.value)
                entry = rules_reference.entry_of_option(option) if option else None
            elif kind == "subclass":
                sub = catalog.get_subclass(ctx.db, ctx.rules_class.name, choice.value)
                entry = rules_reference.entry_of_subclass(sub) if sub else None
            choice.entry = entry if entry is not None and entry.has_text else None


# ------------------------------------------------------------------------------------ gains
def feature_facts(feature: RulesFeature) -> str:
    parts = [ACTION_COSTS.get(feature.action_cost, ""), RECHARGE_LABELS.get(feature.recharge, "")]
    return " · ".join(part for part in parts if part)


def _gains(ctx: _Ctx, features: list[RulesFeature]) -> tuple[list[Gain], list[str]]:
    gains: list[Gain] = []
    notes: list[str] = []
    old, new = ctx.old_row, ctx.new_row
    gains.append(Gain("Level", f"{ctx.rules_class.name} level {ctx.level}"))
    old_pb = lp.number(ctx.sheet.get("proficiency_bonus")) or old.proficiency_bonus
    if new.proficiency_bonus != old_pb:
        gains.append(
            Gain(
                "Proficiency Bonus",
                f"from {lp.signed(old_pb)} to {lp.signed(new.proficiency_bonus)}",
            )
        )
    gains.append(Gain("Hit Point Dice", f"one more d{ctx.rules_class.hit_die}"))
    for feature in features:
        facts = feature_facts(feature)
        label = feature.label + (" (subclass)" if feature.subclass_id else "")
        gains.append(
            Gain(
                "Feature",
                f"{label}{' · ' + facts if facts else ''}",
                rules_reference.entry_of_feature(feature),
            )
        )
    old_slots, new_slots = _slots(ctx, old), _slots(ctx, new)
    for index, count in enumerate(new_slots):
        before = old_slots[index] if index < len(old_slots) else 0
        if count != before:
            gains.append(Gain(f"Spell Slots (Level {index + 1})", f"from {before} to {count}"))
    if (new.pact_slots, new.pact_slot_level) != (
        old.pact_slots,
        old.pact_slot_level,
    ) and new.pact_slots:
        gains.append(
            Gain(
                "Pact Magic Slots",
                f"{new.pact_slots} slots of level {new.pact_slot_level} "
                f"(were {old.pact_slots or 0} of level {old.pact_slot_level or 0})",
            )
        )
    if (new.cantrips or 0) != (old.cantrips or 0):
        gains.append(Gain("Cantrips Known", f"from {old.cantrips or 0} to {new.cantrips or 0}"))
    old_prep, new_prep = _prepared(ctx, old), _prepared(ctx, new)
    if new_prep != old_prep:
        gains.append(Gain("Prepared Spells", f"from {old_prep} to {new_prep}"))
    for column in ctx.rules_class.counters or []:
        before, after = old.counters.get(column) or "", new.counters.get(column) or ""
        if before != after and after:
            gains.append(Gain(column, f"from {before or 'none'} to {after}"))
    rules = ctx.rules_class.preparation or {}
    change = rules.get("change") or {}
    if change.get("when") == "level_up":
        count = change.get("count", 1)
        gains.append(
            Gain(
                "Spell Swap",
                f"after you confirm, you can replace {count} prepared spell"
                f"{'s' if count != 1 else ''} on your Spells page",
            )
        )
    sub_name = ctx.subclass.name if ctx.subclass else None
    before_always = set(
        catalog.always_prepared(ctx.db, ctx.rules_class.name, ctx.level - 1, sub_name)
    )
    for name in catalog.always_prepared(ctx.db, ctx.rules_class.name, ctx.level, sub_name):
        if name not in before_always:
            gains.append(Gain("Always Prepared", name))
    for feature in features:
        for cast in (feature.grants or {}).get("free_casts") or []:
            gains.append(
                Gain(
                    "Free Cast",
                    f"{cast.get('spell')} without a Spell Slot, once per "
                    f"{cast.get('recharge') or 'Long Rest'}",
                )
            )
    return gains, notes


# ---------------------------------------------------------------------------------- answers
def save_answer(
    db: Session, character: Character, step_id: str, form: dict[str, list[str]]
) -> Step:
    """Check and store one step's answer (the flow then moves on)."""
    record = open_record(character)
    if record is None:
        raise LevelUpError("not_open")
    plan = build_plan(db, character, record)
    step = plan.step(step_id)
    if step is None:
        raise LevelUpError("unknown_step")
    answer = _validate(step, form)
    choices = dict(record.choices or {})
    choices[step.id] = answer
    record.choices = choices
    record.status = "in_progress"
    record.updated_at = utcnow()
    db.flush()
    return step


def _validate(step: Step, form: dict[str, list[str]]) -> dict[str, Any]:
    values = {item.value for item in step.options}
    if step.form == "hp":
        method = (form.get("method") or [""])[0]
        if method == "fixed":
            return {"method": "fixed"}
        roll = (form.get("roll") or [""])[0].strip()
        die = int(step.data["die"])
        if method != "roll" or not roll.isdigit() or not 1 <= int(roll) <= die:
            raise LevelUpError("bad_roll")
        return {"method": "roll", "roll": int(roll)}
    if step.form == "pick":
        picks = [v for v in form.get("pick", []) if v]
        if len(picks) != step.count or len(set(picks)) != len(picks):
            raise LevelUpError("count")
        if any(v not in values for v in picks):
            raise LevelUpError("invalid")
        return {"picks": picks}
    if step.form == "asi":
        picks = [v for v in form.get("pick", []) if v]
        if len(picks) != step.count or any(v not in values for v in picks):
            raise LevelUpError("count")
        scores = step.data.get("scores") or {}
        for value in set(picks):
            if int(scores.get(value) or 0) + picks.count(value) > int(step.data["cap"]):
                raise LevelUpError("cap")
        return {"picks": picks}
    if step.form == "text":
        texts = [" ".join(v.split())[:MAX_TEXT] for v in form.get("text", [])]
        texts = [v for v in texts if v]
        if len(texts) != step.count:
            raise LevelUpError("count")
        return {"texts": texts}
    if step.form == "replace":
        drop = (form.get("drop") or [""])[0]
        take = (form.get("take") or [""])[0]
        if not drop and not take:
            return {"drop": "", "take": ""}
        drops = {item.value for item in step.drops}
        if drop not in drops or take not in values or drop == take:
            raise LevelUpError("replace")
        return {"drop": drop, "take": take}
    if step.form == "decide":
        note = " ".join((form.get("note") or [""])[0].split())[:300]
        return {"text": note}
    raise LevelUpError("invalid")


# ------------------------------------------------------------------------------- the patch
@dataclass
class _Built:
    ops: list[dict[str, Any]] = field(default_factory=list)
    spells: list[dict[str, Any]] = field(default_factory=list)
    lines: list[tuple[str, str]] = field(default_factory=list)  # (section title, line)
    notes: list[str] = field(default_factory=list)
    taken: dict[str, list[str]] = field(default_factory=dict)
    hp_gain: int = 0


def _section_titles(ctx: _Ctx, plan: Plan) -> tuple[str, str]:
    sections = [
        str(s.get("title") or "") for s in ctx.sheet.get("sections") or [] if isinstance(s, dict)
    ]

    def find(name: str) -> str:
        wanted = text_tools.slug(name)
        for title in sections:
            if text_tools.slug(title) == wanted or text_tools.slug(title).startswith(wanted):
                return title
        return name

    class_title = find(plan.class_name)
    sub_title = find(plan.subclass.label) if plan.subclass else class_title
    return class_title, sub_title


def _build(db: Session, character: Character, plan: Plan) -> _Built:
    ctx = _context(db, character, plan.record)
    ctx.subclass = plan.subclass
    built = _Built()
    level = plan.level
    klass = plan.rules_class
    class_title, sub_title = _section_titles(ctx, plan)
    taken: dict[str, list[str]] = {
        "feats": [],
        "options": [],
        "dropped_options": [],
        "dropped_feats": [],
    }

    # class and level
    built.ops.append(
        {
            "op": "class_level",
            "level": level,
            "subclass": plan.subclass.label if plan.subclass else None,
        }
    )
    old_pb = lp.number(ctx.sheet.get("proficiency_bonus")) or plan.old_row.proficiency_bonus
    new_pb = plan.new_row.proficiency_bonus
    dpb = new_pb - old_pb
    built.ops.append({"op": "proficiency_bonus", "value": new_pb})

    # ability increases, new skill / save proficiencies, expertise
    increases: dict[str, int] = {}
    new_saves: set[str] = set()
    new_skills: set[str] = set()
    new_expertise: set[str] = set()
    for step in plan.steps:
        if not step.answer:
            continue
        kind = step.data.get("kind")
        if step.form == "asi":
            for key in step.answer.get("picks", []):
                increases[key] = increases.get(key, 0) + 1
        elif kind == "saving_throw":
            new_saves |= {
                ABILITY_KEYS[n] for n in step.answer.get("picks", []) if n in ABILITY_KEYS
            }
        elif kind == "skill_proficiency":
            for name in step.answer.get("picks", []):
                proficient = _skill_bonus(ctx, name)[1]
                (new_expertise if proficient else new_skills).add(name)
        elif kind == "expertise":
            new_expertise |= set(step.answer.get("picks", []))
        elif kind == "skill_or_tool":
            for name in step.answer.get("texts", []):
                match = next((s for s in SKILL_NAMES if s.casefold() == name.casefold()), None)
                if match and not _skill_bonus(ctx, match)[1]:
                    new_skills.add(match)

    old_mod: dict[str, int] = {}
    dmod: dict[str, int] = {}
    for key in ABILITY_NAMES:
        entry = lp.ability_entry(ctx.combat, key)
        modifier = lp.ability_modifier(ctx.combat, key)
        if entry is None or modifier is None:
            continue
        old_mod[key] = modifier
        score = lp.number(entry.get("score"))
        bump = increases.get(key, 0)
        new_modifier = (score + bump - 10) // 2 if score is not None else modifier
        if score is not None and score + bump > 30:
            raise LevelUpError("cap")
        dmod[key] = new_modifier - modifier
        proficient = bool(entry.get("save_proficient"))
        save_by = dmod[key] + (dpb if proficient else 0)
        if key in new_saves and not proficient:
            save_by += new_pb
        op: dict[str, Any] = {"op": "ability", "ability": key}
        if bump:
            op["score_by"] = bump
        if dmod[key]:
            op["modifier_by"] = dmod[key]
        if save_by:
            op["save_by"] = save_by
        if key in new_saves:
            op["save_proficient"] = True
        if len(op) > 2:
            built.ops.append(op)

    if old_mod:
        for _french, english, ability in SKILLS:
            bonus, proficient, expertise = _skill_bonus(ctx, english)
            delta = dmod.get(ability, 0)
            multiple = 2 if expertise else (1 if proficient else 0)
            delta += multiple * dpb
            if english in new_skills:
                delta += new_pb
            if english in new_expertise and proficient and not expertise:
                delta += new_pb
            if bonus is None:
                if english in new_skills:
                    built.ops.append(
                        {
                            "op": "skill",
                            "skill": english,
                            "bonus": old_mod.get(ability, 0) + dmod.get(ability, 0) + new_pb,
                            "proficient": True,
                        }
                    )
                continue
            if delta or english in new_skills:
                built.ops.append(
                    {
                        "op": "skill",
                        "skill": english,
                        "by": delta,
                        "proficient": english in new_skills or None,
                    }
                )

    stats = lp.stats_of(ctx.combat)
    if dmod.get("dex"):
        built.ops.append({"op": "stat_add", "key": "initiative", "by": dmod["dex"]})
    if dmod.get("con"):
        built.ops.append({"op": "stat_add", "key": "constitution_modifier", "by": dmod["con"]})
    cast_key = ABILITY_KEYS.get(klass.spellcasting_ability or "")
    if ctx.subclass is not None and (ctx.subclass.spellcasting or {}).get("ability"):
        cast_key = ABILITY_KEYS.get(str(ctx.subclass.spellcasting["ability"]), cast_key)
    cast_by = dpb + (dmod.get(cast_key, 0) if cast_key else 0)
    if cast_key and cast_by:
        built.ops.append({"op": "stat_add", "key": "spell_save_dc", "by": cast_by})
        built.ops.append({"op": "stat_add", "key": "spell_attack", "by": cast_by})

    # Hit Points (PHB extraction l.1113-1115: roll (minimum 1) or fixed, plus the Constitution
    # modifier; a raised Constitution modifier adds its change once per character level)
    hp_answer = (plan.step("hp").answer if plan.step("hp") else None) or {}
    con_old = old_mod.get("con")
    if con_old is None:
        con_old = lp.number(stats.get("constitution_modifier")) or 0
    if hp_answer.get("method") == "roll":
        gain = max(1, int(hp_answer.get("roll") or 1) + con_old)
    else:
        gain = int(klass.hp_per_level or 0) + con_old
    gain += dmod.get("con", 0) * level
    built.hp_gain = gain
    built.ops.append({"op": "stat_add", "key": "hit_points", "by": gain})
    built.ops.append({"op": "hit_dice", "by": 1})

    # attack and spell lines of the actions
    old_dc = lp.number(stats.get("spell_save_dc"))
    for action in character.actions:
        op = {"op": "action_edit", "name": action.name}
        hit = lp.number(action.hit)
        spell = spell_rules.play_rules.spell_level(action.category) is not None
        damage = lp.DAMAGE_MOD_RE.match(action.damage or "")
        damage_mod = None
        if damage:
            damage_mod = int(damage.group(3)) * (-1 if damage.group(2) in "-−" else 1)
        if hit is not None:
            if spell and cast_key:
                op["hit_by"] = cast_by
                if damage_mod is not None and damage_mod == old_mod.get(cast_key):
                    op["damage_by"] = dmod.get(cast_key, 0)
            else:
                # the ability whose modifier + Proficiency Bonus gives the written bonus (PHB
                # extraction l.1102-1104); several abilities that move differently: the DM decides
                candidates = [k for k, m in old_mod.items() if m + old_pb == hit]
                deltas = {dmod.get(k, 0) for k in candidates}
                if candidates and len(deltas) == 1:
                    op["hit_by"] = dpb + deltas.pop()
                    match = [k for k in candidates if damage_mod == old_mod[k]]
                    if match and dmod.get(match[0]):
                        op["damage_by"] = dmod[match[0]]
                elif dpb or any(dmod.get(k) for k in candidates):
                    which = " or ".join(ABILITY_NAMES[k] for k in candidates)
                    built.notes.append(
                        f"Check the attack bonus of « {action.name} » ({action.hit})"
                        + (f": it may use {which}." if which else ".")
                    )
        found = lp.SAVE_DC_RE.search(action.save or "")
        save_dc = int(found.group(1)) if found else None
        if save_dc is not None and old_dc is not None and save_dc == old_dc and cast_by:
            if spell:
                op["save_by"] = cast_by
            else:
                built.notes.append(f"Check the save DC of « {action.name} » ({action.save}).")
        op = {k: v for k, v in op.items() if v}
        if len(op) > 2:
            built.ops.append(op)

    # spell slots, Pact Magic slots
    old_slots, new_slots = _slots(ctx, plan.old_row), _slots(ctx, plan.new_row)
    for index, count in enumerate(new_slots):
        before = old_slots[index] if index < len(old_slots) else 0
        if count and count != before:
            built.ops.append(
                {
                    "op": "resource",
                    "name": spell_rules.play_rules.SPELL_SLOTS.format(level=index + 1),
                    "uses": count,
                    "recharge": "Long Rest",
                    "slot": True,
                }
            )
    old_row, new_row = plan.old_row, plan.new_row
    pact_changed = (new_row.pact_slots, new_row.pact_slot_level) != (
        old_row.pact_slots,
        old_row.pact_slot_level,
    )
    if new_row.pact_slots and pact_changed:
        old_name = spell_rules.play_rules.PACT_SLOTS.format(level=old_row.pact_slot_level)
        recharge = next(
            (
                str(entry.get("recharge"))
                for entry in ctx.combat.get("resources") or []
                if isinstance(entry, dict)
                and entry.get("name") == old_name
                and entry.get("recharge")
            ),
            "Short Rest or Long Rest",
        )
        if old_row.pact_slot_level != new_row.pact_slot_level:
            built.ops.append({"op": "resource_remove", "name": old_name})
        built.ops.append(
            {
                "op": "resource",
                "name": spell_rules.play_rules.PACT_SLOTS.format(level=new_row.pact_slot_level),
                "uses": new_row.pact_slots,
                "recharge": recharge,
                "slot": True,
            }
        )

    # class counters (Channel Divinity, Rages, Sorcery Points...)
    resources = [e for e in ctx.combat.get("resources") or [] if isinstance(e, dict)]
    counted = {
        str(c.get("count_column"))
        for f in catalog.features_up_to(db, klass.name, 20)
        for c in f.choices or []
        if c.get("count_column")
    }
    pools_touched: set[str] = set()
    for column in klass.counters or []:
        before = old_row.counters.get(column) or ""
        after = new_row.counters.get(column) or ""
        if before == after or not after or column in counted:
            continue
        value = lp.number(after)
        feature = next(
            (
                f
                for f in catalog.features_up_to(db, klass.name, level)
                if text_tools.slug(f.resource) == text_tools.slug(column)
            ),
            None,
        )
        names = {text_tools.slug(column), text_tools.slug(column.rstrip("s"))}
        if feature is not None:
            names.add(text_tools.slug(feature.name))
        pool = next(
            (
                e
                for e in resources
                if text_tools.slug(lp.base_name(str(e.get("name") or ""))) in names
            ),
            None,
        )
        if value is None:
            built.lines.append((class_title, f"[b]{column}[/b]: {after} (level {level})"))
            continue
        if pool is not None:
            built.ops.append({"op": "resource", "name": pool["name"], "uses": value})
            pools_touched.add(str(pool["name"]))
        elif feature is not None and feature.recharge in POOL_RECHARGES:
            built.ops.append(
                {
                    "op": "resource",
                    "name": feature.label,
                    "uses": value,
                    "recharge": POOL_RECHARGES[feature.recharge],
                }
            )
            pools_touched.add(feature.label)
        else:
            built.notes.append(f"Add a counter for {column}: {after}.")

    # features gained: listed in the class or subclass section; an action tile when the feature
    # has an action cost and a tracked counter; free casts as counters
    pool_names = {
        text_tools.slug(lp.base_name(str(e.get("name") or ""))): str(e.get("name"))
        for e in resources
    }
    for op in built.ops:
        if op.get("op") == "resource":
            pool_names[text_tools.slug(lp.base_name(str(op["name"])))] = str(op["name"])
    for feature in plan.features:
        facts = feature_facts(feature)
        title = sub_title if feature.subclass_id else class_title
        if not feature.choices:
            # a feature with choices is written by its answers (« Ability Score Improvement
            # (level 4): Charisma +2 »)
            line = f"[b]{feature.label}[/b] (level {level}){' · ' + facts if facts else ''}"
            built.lines.append((title, line))
        resource_slug = text_tools.slug(feature.resource)
        pool_name = pool_names.get(resource_slug) or pool_names.get(text_tools.slug(feature.name))
        if feature.action_cost in ACTION_KINDS and pool_name and resource_slug:
            built.ops.append(
                {
                    "op": "action_add",
                    "values": {
                        "kind": ACTION_KINDS[feature.action_cost],
                        "name": feature.label,
                        "category": plan.subclass.label
                        if feature.subclass_id and plan.subclass
                        else klass.name,
                        "uses": f"1 {lp.base_name(pool_name)}",
                        "text": "",
                    },
                }
            )
        grants = feature.grants or {}
        for cast in grants.get("free_casts") or []:
            spell_name = str(cast.get("spell") or "")
            if spell_name:
                built.ops.append(
                    {
                        "op": "resource",
                        "name": f"{spell_name} without a Spell Slot",
                        "uses": int(cast.get("count") or 1),
                        "recharge": str(cast.get("recharge") or "Long Rest"),
                    }
                )
        for cantrip in grants.get("cantrips") or []:
            built.spells.append({"name": str(cantrip), "source": feature.label, "level": 0})
        for language in grants.get("languages") or []:
            built.lines.append(("Languages", str(language)))

    # the answers
    for step in plan.steps:
        _answer_ops(ctx, plan, step, built, class_title, taken)

    # Mystic Arcanum and the like: a chosen spell from a feature recharging on a Long Rest
    rules = klass.preparation or {}
    change = rules.get("change") or {}
    built.taken = taken
    tracked = {
        str(e.get("name"))
        for e in resources
        if lp.number(e.get("uses")) is not None and e.get("recharge")
    }
    slot_names = ("Spell Slots", "Pact Magic Slots", "Emplacements")
    known = {text_tools.slug(column) for column in klass.counters or []}
    known |= {text_tools.slug(column.rstrip("s")) for column in klass.counters or []}
    known |= {
        text_tools.slug(f.name)
        for f in catalog.features_up_to(db, klass.name, level)
        if text_tools.slug(f.resource) in known
    }
    for name in sorted(tracked):
        if name.startswith(slot_names) or "without a Spell Slot" in name or name in pools_touched:
            continue
        if text_tools.slug(lp.base_name(name)) in known:
            continue  # a class counter the table leaves unchanged at this level
        if text_tools.slug(name).endswith("-sans-emplacement"):
            continue
        built.notes.append(f"Check the counter « {name} » (it is not in the class table).")
    if change.get("when") == "level_up":
        built.notes.append(
            "The player can swap prepared spells on the Spells page (level-up permission)."
        )
    return built


def _line_for(step: Step, level: int) -> str:
    return f"[b]{step.title}[/b] (level {level}): {step.summary}"


def _answer_ops(
    ctx: _Ctx, plan: Plan, step: Step, built: _Built, class_title: str, taken: dict[str, list[str]]
) -> None:
    answer = step.answer or {}
    kind = step.data.get("kind")
    spell_kind = step.data.get("spell_kind")
    level = plan.level
    if step.form == "hp" or not answer:
        return
    choice = step.data.get("choice") or {}
    if (
        spell_kind in ("spellbook", "prepared", "cantrip")
        and step.id.startswith("class:")
        and step.form == "pick"
    ):
        for name in answer.get("picks", []):
            built.spells.append(
                {
                    "name": name,
                    "source": plan.class_name,
                    "spellbook": spell_kind == "spellbook",
                    "prepared": spell_kind == "prepared",
                    "level": 0 if spell_kind == "cantrip" else None,
                }
            )
        return
    if step.form == "replace":
        if not answer.get("drop"):
            return
        data_kind = step.data.get("kind")
        if data_kind == "spell_replace":
            dropped = spell_rules.key_of(answer["drop"])
            row = _rows(ctx).get(dropped)
            take = catalog.get_spell(ctx.db, answer["take"])
            if (
                step.data.get("same_level")
                and row is not None
                and take is not None
                and take.level != row.level
            ):
                raise LevelUpError("same_level")
            built.spells.append({"drop": answer["drop"]})
            # the dossier's tile of the spell given up goes too (else the next read re-seeds it)
            built.ops.append({"op": "action_remove", "name": answer["drop"]})
            built.spells.append(
                {
                    "name": answer["take"],
                    "source": row.source if row is not None else step.source,
                    "level": 0 if step.data.get("spell_kind") == "cantrip" else None,
                    "always": bool(step.data.get("always")) or bool(row and row.always_prepared),
                    "prepared": bool(row and row.prepared),
                    "spellbook": bool(row and row.in_spellbook),
                }
            )
        elif data_kind == "option_replace":
            taken["dropped_options"].append(answer["drop"])
            taken["options"].append(answer["take"])
        elif data_kind == "feat_replace":
            taken["dropped_feats"].append(answer["drop"])
            taken["feats"].append(answer["take"])
        built.lines.append((class_title, _line_for(step, level)))
        return
    if step.form == "decide":
        built.lines.append(
            (
                class_title,
                f"[b]{step.title}[/b] (level {level}): decided with the DM"
                + (f": {answer['text']}" if answer.get("text") else ""),
            )
        )
        built.notes.append(
            f"Settle « {step.title} » ({step.source}) with the player"
            + (f": they wrote « {answer['text']} »." if answer.get("text") else ".")
        )
        return
    if step.form == "text":
        if kind == "language":
            for name in answer.get("texts", []):
                built.lines.append(("Languages", name))
        else:
            built.lines.append((class_title, _line_for(step, level)))
        return
    if step.form == "asi":
        built.lines.append((class_title, f"[b]{step.source}[/b] (level {level}): {step.summary}"))
        return
    picks = answer.get("picks", [])
    if kind == "subclass":
        built.lines.append((class_title, f"[b]Subclass[/b] (level {level}): {step.summary}"))
        return
    if kind == "feat":
        for value in picks:
            if value.startswith("option:"):
                name = value.split(":", 2)[2]
                taken["options"].append(name)
                built.lines.append((class_title, f"[b]{step.title}[/b] (level {level}): {name}"))
                continue
            taken["feats"].append(value)
            feat = catalog.get_feat(ctx.db, value)
            if feat is not None and feat.resources:
                built.notes.append(f"Feat {value}: add its counters to the dossier by hand.")
            if value != "Ability Score Improvement":
                built.lines.append((class_title, f"[b]Feat[/b] (level {level}): {value}"))
        return
    if kind == "option":
        taken["options"] += picks
        built.lines.append((class_title, _line_for(step, level)))
        return
    if kind in ("cantrip", "spell"):
        for name in picks:
            built.spells.append(
                {
                    "name": name,
                    "source": step.source,
                    "level": 0 if kind == "cantrip" else None,
                    "spellbook": bool(choice.get("spellbook")),
                    "always": bool(choice.get("always_prepared")) or not choice.get("spellbook"),
                }
            )
            if choice.get("from") == "spellbook" and choice.get("always_prepared") is None:
                built.spells[-1]["always"] = False
        if step.data.get("recharge") == "long_rest" and not choice.get("spellbook"):
            # Mystic Arcanum: the chosen spell is cast once per Long Rest without a slot
            for name in picks:
                built.ops.append(
                    {
                        "op": "resource",
                        "name": f"{name} without a Spell Slot",
                        "uses": 1,
                        "recharge": "Long Rest",
                    }
                )
        built.lines.append((class_title, _line_for(step, level)))
        return
    built.lines.append((class_title, _line_for(step, level)))


def _finish_ops(built: _Built) -> list[dict[str, Any]]:
    ops = list(built.ops)
    languages = [line for title, line in built.lines if title == "Languages"]
    if languages:
        ops.append({"op": "languages", "names": languages})
    for title, line in built.lines:
        if title != "Languages":
            ops.append({"op": "section_line", "title": title, "line": line})
    return ops


# --------------------------------------------------------------------------- applying it
def _snapshot(character: Character) -> dict[str, Any]:
    return {
        "combat": copy.deepcopy((character.profile.combat if character.profile else None) or {}),
        "actions": [lp.action_dict(action) for action in character.actions],
    }


def _write_profile(character: Character, ops: list[dict[str, Any]]) -> dict[str, Any]:
    before = _snapshot(character)
    combat, actions = lp.apply_ops(before["combat"], list(character.actions), ops)
    character.profile.combat = combat
    character.actions = actions
    return before


@dataclass(frozen=True)
class Preview:
    """What Confirm would write, computed on copies (nothing is saved)."""

    lines: list[str]  # for the DM: what to write in the dossier file
    notes: list[str]  # for the DM: what the app leaves to them
    changes: list[tuple[str, str]]  # for everyone: label, « from X to Y »
    spells: list[str]


def preview(db: Session, character: Character, plan: Plan) -> Preview:
    built = _build(db, character, plan)
    ops = _finish_ops(built)
    combat = (character.profile.combat if character.profile else None) or {}
    copies = [lp.action_from(lp.action_dict(a)) for a in character.actions]
    before_actions = [lp.action_dict(a) for a in copies]
    after, actions = lp.apply_ops(combat, copies, ops)
    lines = lp.describe(combat, after, before_actions, [lp.action_dict(a) for a in actions])
    spells = _spell_lines(built.spells)
    return Preview(
        lines=lines + spells,
        notes=[n for n in built.notes if n],
        changes=lp.friendly(combat, after),
        spells=[line.removeprefix("Spells page: ") for line in spells],
    )


def _spell_lines(spells: list[dict[str, Any]]) -> list[str]:
    lines = []
    for item in spells:
        if item.get("drop"):
            lines.append(f"Spells page: {item['drop']} removed")
            continue
        how = (
            "Spellbook"
            if item.get("spellbook")
            else "Always Prepared"
            if item.get("always")
            else "prepared"
            if item.get("prepared")
            else "Cantrip"
            if item.get("level") == 0
            else "known"
        )
        lines.append(f"Spells page: {item['name']} added ({how})")
    return lines


def complete(db: Session, character: Character, *, by: str) -> CharacterLevelUp:
    record = open_record(character)
    if record is None:
        raise LevelUpError("not_open")
    plan = build_plan(db, character, record)
    if plan.missing:
        raise LevelUpError("incomplete")
    if character.profile is None:
        raise LevelUpError("no_class")
    built = _build(db, character, plan)
    ops = _finish_ops(built)
    before = _write_profile(character, ops)
    record.patch = ops
    record.before = before
    record.changes = lp.describe(
        before["combat"],
        character.profile.combat,
        before["actions"],
        [lp.action_dict(a) for a in character.actions],
    )
    info = _apply_spells(db, character, plan, built)
    info["taken"] = built.taken
    info["notes"] = [n for n in built.notes if n]
    info["lines"] = _spell_lines(built.spells)
    info["caught_up"] = False
    record.spells = info
    record.status = "done"
    record.completed_by = by
    record.completed_at = utcnow()
    db.flush()
    spell_rules.ensure_spells(db, character)
    db.flush()
    return record


def _row_values(row: CharacterSpell) -> dict[str, Any]:
    return {
        "spell_key": row.spell_key,
        "name": row.name,
        "level": row.level,
        "prepared": row.prepared,
        "always_prepared": row.always_prepared,
        "in_spellbook": row.in_spellbook,
        "source": row.source,
        "origin": row.origin,
    }


def _apply_spells(db: Session, character: Character, plan: Plan, built: _Built) -> dict[str, Any]:
    info: dict[str, Any] = {"created": [], "flags": {}, "removed": []}
    state = character.spell_state
    info["allowance"] = (
        {
            "count": state.allowance_count,
            "any": state.allowance_any,
            "source": state.allowance_source,
            "baseline": list(state.baseline or []),
        }
        if state is not None
        else None
    )
    play = character.play_state
    if play is not None and play.current_hp is not None:
        play.current_hp = max(play.current_hp + built.hp_gain, 0)
        info["hp_by"] = built.hp_gain
    for item in built.spells:
        rows = {row.spell_key: row for row in character.spells}
        if item.get("drop"):
            row = rows.get(spell_rules.key_of(item["drop"]))
            if row is not None:
                info["removed"].append(_row_values(row))
                character.spells.remove(row)
                db.flush()
            continue
        key = spell_rules.key_of(item["name"])
        existing = rows.get(key)
        if existing is not None and key not in info["flags"] and key not in info["created"]:
            info["flags"][key] = {
                "prepared": existing.prepared,
                "always_prepared": existing.always_prepared,
                "in_spellbook": existing.in_spellbook,
            }
        row = spell_rules.add_spell(
            db,
            character,
            item["name"],
            level=item.get("level"),
            spellbook=bool(item.get("spellbook")),
            always_prepared=bool(item.get("always")),
            prepared=bool(item.get("prepared")),
            source=str(item.get("source") or ""),
            origin="level_up",
        )
        if existing is None and row.spell_key not in info["created"]:
            info["created"].append(row.spell_key)
    change = (plan.rules_class.preparation or {}).get("change") or {}
    if change.get("when") == "level_up":
        count = change.get("count", 1)
        if count == "any":
            spell_rules.grant_allowance(character, any_number=True, source="level_up")
        else:
            spell_rules.grant_allowance(character, count=int(count or 1), source="level_up")
    return info


def file_level(character: Character) -> int | None:
    combat = (character.profile.combat if character.profile else None) or {}
    written = str((combat.get("sheet") or {}).get("class_level") or "")
    match = spell_rules.CLASS_LEVEL_RE.match(written)
    return int(match.group(2)) if match else None


def reapply_after_import(db: Session, character: Character) -> list[int]:
    """Called by `import_dossier` once the profile and actions are replaced: replay every done
    level the imported file has not reached (in order); a level the file reached is left alone.
    Returns the levels replayed."""
    records = done_records(character)
    if not records or character.profile is None:
        return []
    written = file_level(character)
    replayed: list[int] = []
    for record in records:
        info = dict(record.spells or {})
        if written is not None and record.to_level <= written:
            if not info.get("caught_up"):
                info["caught_up"] = True
                record.spells = info
            continue
        before = _write_profile(character, list(record.patch or []))
        record.before = before
        record.changes = lp.describe(
            before["combat"],
            character.profile.combat,
            before["actions"],
            [lp.action_dict(a) for a in character.actions],
        )
        info["caught_up"] = False
        record.spells = info
        replayed.append(record.to_level)
    return replayed


def undo_last(db: Session, character: Character) -> CharacterLevelUp:
    record = last_done(character)
    if record is None:
        raise LevelUpError("nothing_done")
    if open_record(character) is not None:
        raise LevelUpError("open_after")
    info = dict(record.spells or {})
    if info.get("caught_up"):
        raise LevelUpError("caught_up")
    before = record.before or {}
    if character.profile is not None and "combat" in before:
        character.profile.combat = copy.deepcopy(before["combat"])
        character.actions = [lp.action_from(values) for values in before.get("actions") or []]
    created = set(info.get("created") or [])
    flags = info.get("flags") or {}
    for row in list(character.spells):
        if row.spell_key in created:
            character.spells.remove(row)
        elif row.spell_key in flags:
            for name, value in flags[row.spell_key].items():
                setattr(row, name, bool(value))
    db.flush()
    keys = {row.spell_key for row in character.spells}
    for values in info.get("removed") or []:
        if values["spell_key"] not in keys:
            character.spells.append(CharacterSpell(**values))
    allowance = info.get("allowance")
    if character.spell_state is not None:
        state = character.spell_state
        if allowance:
            state.allowance_count = int(allowance.get("count") or 0)
            state.allowance_any = bool(allowance.get("any"))
            state.allowance_source = str(allowance.get("source") or "")
            state.baseline = list(allowance.get("baseline") or [])
        else:
            spell_rules.close_allowance(character)
    play = character.play_state
    if info.get("hp_by") and play is not None and play.current_hp is not None:
        play.current_hp = max(play.current_hp - int(info["hp_by"]), 0)
    character.level_ups.remove(record)
    db.flush()
    spell_rules.ensure_spells(db, character)
    db.flush()
    return record


# --------------------------------------------------------------------------- page helpers
def waiting(character: Character) -> CharacterLevelUp | None:
    """The open level up of a character, for the player's banner."""
    return open_record(character)
