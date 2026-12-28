"""The spells a character has and prepares: state, preparation rules, rests, Actions tiles.

App-owned like the play state (`character_spells`, `character_spell_states`): a dossier import
never touches them. `ensure_spells` seeds them from the dossier the first time a page reads them
and afterwards only adds what the dossier or the rules catalogue newly grant (see the guide,
characters.md « Spells »). Preparation follows `rules_classes.preparation` (`catalog`): the pool
(class list or Spellbook), the limit (class table « Prepared Spells ») and when changes are
allowed (an allowance opened by a Long Rest, a Short Rest from Memorize Spell, a level up or the
DM). The DM bypasses every limit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import text as text_tools
from app.models import (
    Character,
    CharacterAction,
    CharacterSpell,
    CharacterSpellState,
    RulesClass,
    RulesClassLevel,
    RulesSpell,
    RulesSubclass,
    utcnow,
)
from app.services.characters import play as play_rules
from app.services.rules import catalog

# « Paladin 3 (Oathbreaker) », « Wizard 3 (Enchanter) »; a multiclass « Fighter 2 / Wizard 3 »
# keeps its first class (multiclassing is not handled).
CLASS_LEVEL_RE = re.compile(r"^\s*([A-Za-z][A-Za-z' -]*?)\s+(\d{1,2})\b\s*(?:\(([^)]*)\))?")
MULTICLASS_RE = re.compile(r"[A-Za-z]+\s+\d")
ALWAYS_RE = re.compile(r"\(\s*always prepared\s*\)", re.I)
SPELLBOOK_BLOCK_RE = re.compile(
    r"\[b\](Cantrips|Spellbook, Level (\d))[^\[]*\[/b\]\s*\[ul\](.*?)\[/ul\]", re.I | re.S
)
SPELLBOOK_ITEM_RE = re.compile(r"\[li\]\s*\[b\]([^\[]+?)\[/b\]", re.I)
ABILITIES = {
    "strength": "STR",
    "dexterity": "DEX",
    "constitution": "CON",
    "intelligence": "INT",
    "wisdom": "WIS",
    "charisma": "CHA",
}
ABILITY_RE = re.compile(
    r"\b(strength|dexterity|constitution|intelligence|wisdom|charisma|str|dex|con|int|wis|cha)\b",
    re.I,
)
SPELL_ATTACK_RE = re.compile(
    r"\b(melee|ranged)\s+spell\s+attack\b|\battack\s+(melee|ranged)\s+spell\b", re.I
)
REST_SOURCES = ("long_rest", "short_rest")


class SpellError(ValueError):
    """`code` is a key of the routes' English message dict."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


key_of = catalog.spell_lookup_key


# ------------------------------------------------------------------------------------ the caster
@dataclass(frozen=True)
class Caster:
    """The class the Spells page reads, parsed from the sheet's « Class & Level »."""

    class_name: str = ""
    level: int | None = None
    subclass_name: str = ""
    multiclass: bool = False
    rules_class: RulesClass | None = None
    subclass: RulesSubclass | None = None
    level_row: RulesClassLevel | None = None

    @property
    def resolved(self) -> bool:
        return self.rules_class is not None and self.level_row is not None

    @property
    def rules(self) -> dict[str, Any]:
        return dict(self.rules_class.preparation or {}) if self.rules_class else {}

    @property
    def casts(self) -> bool:
        return bool(self.rules_class and self.rules_class.caster != "none" and self.rules)

    @property
    def uses_spellbook(self) -> bool:
        return self.rules.get("source") == "spellbook"

    @property
    def prepared_limit(self) -> int | None:
        return self.level_row.prepared_spells if self.level_row else None

    @property
    def cantrip_limit(self) -> int | None:
        return self.level_row.cantrips if self.level_row else None

    @property
    def max_level(self) -> int:
        return catalog.max_spell_level(self.level_row)

    @property
    def spell_list(self) -> str:
        return str(self.rules.get("list") or (self.rules_class.name if self.rules_class else ""))

    @property
    def subclass_label(self) -> str:
        return self.subclass.label if self.subclass else self.subclass_name

    @property
    def label(self) -> str:
        name = self.rules_class.name if self.rules_class else self.class_name
        parts = [f"{name} {self.level}" if self.level else name]
        if self.subclass_label:
            parts.append(self.subclass_label)
        return " · ".join(part for part in parts if part)

    @property
    def ritual_from_spellbook(self) -> bool:
        return bool(self.rules.get("ritual_from_spellbook"))


def _sheet(character: Character) -> dict[str, Any]:
    combat = (character.profile.combat if character.profile else None) or {}
    sheet = combat.get("sheet") if isinstance(combat, dict) else None
    return sheet if isinstance(sheet, dict) else {}


def caster_of(db: Session, character: Character) -> Caster:
    written = str(_sheet(character).get("class_level") or "").strip()
    match = CLASS_LEVEL_RE.match(written)
    if not match:
        return Caster(class_name=written)
    name, level, subclass = match.group(1).strip(), int(match.group(2)), match.group(3) or ""
    rules_class = catalog.get_class(db, name)
    sub = catalog.get_subclass(db, name, subclass.strip()) if rules_class and subclass else None
    return Caster(
        class_name=name,
        level=level,
        subclass_name=subclass.strip(),
        multiclass=bool(MULTICLASS_RE.search(written[match.end() :])),
        rules_class=rules_class,
        subclass=sub,
        level_row=catalog.class_level(db, name, level) if rules_class else None,
    )


def catalogue_always(db: Session, caster: Caster) -> list[tuple[str, str]]:
    """(spell name, source) always prepared at the caster's level: the subclass spell table
    rows reached (source = subclass label) and the features' `always_prepared` grants."""
    if not caster.resolved or caster.level is None:
        return []
    found: dict[str, tuple[str, str]] = {}
    if caster.subclass is not None:
        for row in caster.subclass.always_prepared or []:
            if int(row.get("level", 99)) <= caster.level:
                for name in row.get("spells", []):
                    found.setdefault(key_of(name), (name, caster.subclass.label))
    sub_name = caster.subclass.name if caster.subclass else None
    for feature in catalog.features_up_to(db, caster.class_name, caster.level, sub_name):
        for name in (feature.grants or {}).get("always_prepared", []):
            found.setdefault(key_of(name), (name, feature.label))
    return list(found.values())


# ------------------------------------------------------------------------------- dossier reading
@dataclass(frozen=True)
class DossierSpell:
    """A spell action of the dossier, read from its category."""

    name: str
    key: str
    level: int
    always: bool
    source: str
    ritual_only: bool


def dossier_spell(action: CharacterAction) -> DossierSpell | None:
    """« Level 1 Spell, Oathbreaker (always prepared) », « Level 1 Spell, Drow Lineage »,
    « Level 1 Spell, Ritual Only »: a qualifier other than Ritual names what grants the spell,
    so the spell is Always Prepared (not counted against the limit)."""
    level = play_rules.spell_level(action.category)
    if level is None:
        return None
    parts = [part.strip() for part in (action.category or "").split(",")[1:]]
    ritual_only = any(play_rules.slug(part) == "ritual-only" for part in parts)
    qualifiers = [part for part in parts if play_rules.slug(part) not in ("ritual", "ritual-only")]
    always = bool(qualifiers)
    source = ", ".join(ALWAYS_RE.sub("", part).strip() for part in qualifiers)
    return DossierSpell(
        action.name.split("(", 1)[0].strip() or action.name,
        key_of(action.name),
        level,
        always and level > 0,
        source,
        ritual_only,
    )


def spellbook_names(character: Character) -> list[tuple[str, int]]:
    """(name, level) listed in a sheet section titled « Spellbook » (Lilith's dossier):
    « [b]Cantrips (4)[/b] [ul][li][b]Light[/b]… » and « [b]Spellbook, Level 1 (8)[/b] [ul]… »."""
    found: list[tuple[str, int]] = []
    for section in _sheet(character).get("sections") or []:
        if not isinstance(section, dict):
            continue
        if not str(section.get("title", "")).strip().casefold().startswith("spellbook"):
            continue
        for block in SPELLBOOK_BLOCK_RE.finditer(str(section.get("text", ""))):
            level = int(block.group(2)) if block.group(2) else 0
            for item in SPELLBOOK_ITEM_RE.finditer(block.group(3)):
                name = item.group(1).strip().rstrip(":").strip()
                if name:
                    found.append((name, level))
    return found


def spell_actions(character: Character) -> dict[str, tuple[CharacterAction, DossierSpell]]:
    """The dossier's spell actions by spell key (the first one of a name wins)."""
    found: dict[str, tuple[CharacterAction, DossierSpell]] = {}
    for action in character.actions:
        spell = dossier_spell(action)
        if spell is not None and spell.key not in found:
            found[spell.key] = (action, spell)
    return found


# ----------------------------------------------------------------------------- state and seeding
def _rows(character: Character) -> dict[str, CharacterSpell]:
    return {row.spell_key: row for row in character.spells}


def _new_row(character: Character, name: str, level: int, **values: object) -> CharacterSpell:
    row = CharacterSpell(
        spell_key=key_of(name),
        name=name[:120],
        level=max(0, min(level, 9)),
        prepared=bool(values.get("prepared", False)),
        always_prepared=bool(values.get("always_prepared", False)),
        in_spellbook=bool(values.get("in_spellbook", False)),
        source=str(values.get("source") or "")[:80],
        origin=str(values.get("origin", "dossier")),
    )
    character.spells.append(row)
    return row


def ensure_spells(db: Session, character: Character) -> bool:
    """Seed (first read) or top up the character's spells; True when something was written.

    First read: one row per dossier spell action (cantrip; Always Prepared when its category
    names a granting feature or the rules catalogue says so; « Ritual Only » = Spellbook, not
    prepared; else prepared), the « Spellbook » sheet section (Wizard), and the catalogue's
    Always Prepared spells for the class, level and subclass. Later reads add only what is new
    (a new spell action, a new catalogue grant) and drop the rows that came from a dossier
    action or a catalogue grant that no longer exists (unless they are in the Spellbook). Rows the
    player, the DM or a level up added, and every prepared choice, are never changed here.
    """
    actions = spell_actions(character)
    caster = caster_of(db, character)
    state = character.spell_state
    if state is None and not actions and not caster.casts:
        return False
    changed = False
    if state is None:
        character.spell_state = CharacterSpellState(character_id=character.id)
        changed = True
    rows = _rows(character)
    book = caster.uses_spellbook
    always = {key_of(name): (name, source) for name, source in catalogue_always(db, caster)}
    book_names = spellbook_names(character)
    book_keys = {key_of(name) for name, level in book_names if level > 0}

    for key, (_action, spell) in actions.items():
        if key in rows:
            continue
        granted = key in always and spell.level > 0
        is_always = spell.always or granted
        prepared = spell.level > 0 and not is_always and not spell.ritual_only
        rows[key] = _new_row(
            character,
            spell.name,
            spell.level,
            prepared=prepared,
            always_prepared=is_always,
            # « Ritual Only » in a dossier = a Spellbook ritual, whatever the class resolves to
            in_spellbook=spell.level > 0
            and (spell.ritual_only or (book and (prepared or key in book_keys))),
            source=always[key][1] if granted and not spell.source else spell.source,
        )
        changed = True

    for name, level in book_names:
        key = key_of(name)
        row = rows.get(key)
        if row is None:
            rows[key] = _new_row(character, name, level, in_spellbook=level > 0)
            changed = True
        elif level > 0 and book and not row.in_spellbook:
            row.in_spellbook = True
            changed = True

    found = catalog.spells_by_name(db, [name for name, _ in always.values()])
    for key, (name, source) in always.items():
        row = rows.get(key)
        if row is None:
            spell = found.get(key)
            rows[key] = _new_row(
                character,
                spell.name if spell else name,
                spell.level if spell else 1,
                always_prepared=True,
                source=source,
                origin="catalogue",
            )
            changed = True
        elif row.level > 0 and not row.always_prepared:
            row.always_prepared, row.prepared = True, False
            row.source = row.source or source
            changed = True

    for key, row in list(rows.items()):
        gone = (row.origin == "dossier" and key not in actions) or (
            row.origin == "catalogue" and key not in always
        )
        if gone and not row.in_spellbook and key not in book_keys:
            character.spells.remove(row)
            changed = True
    if changed:
        db.flush()
    return changed


def seed_spells(db: Session, character: Character) -> bool:
    """`ensure_spells` + commit, for the pages (a write on GET). Two pages of one player can seed
    at once (Actions and the battle poll): the second commit then meets the rows of the first
    (unique key) and is rolled back; the rows are read again and topped up once more."""
    for _attempt in range(2):
        try:
            if not ensure_spells(db, character):
                return False
            db.commit()
        except IntegrityError:
            db.rollback()
            db.refresh(character)
            continue
        return True
    return False


def state_of(character: Character) -> CharacterSpellState:
    if character.spell_state is None:
        character.spell_state = CharacterSpellState(character_id=character.id)
    return character.spell_state


def prepared_keys(character: Character) -> set[str]:
    return {
        row.spell_key
        for row in character.spells
        if row.prepared and not row.always_prepared and row.level > 0
    }


# ---------------------------------------------------------------------------------- allowances
@dataclass(frozen=True)
class Allowance:
    open: bool
    any: bool = False
    left: int = 0
    source: str = ""


def allowance_of(character: Character) -> Allowance:
    state = character.spell_state
    if state is None or not (state.allowance_any or state.allowance_count):
        return Allowance(False)
    added = len(prepared_keys(character) - set(state.baseline or []))
    left = max(state.allowance_count - added, 0)
    return Allowance(True, state.allowance_any, left, state.allowance_source)


def grant_allowance(
    character: Character, *, count: int | None = None, any_number: bool = False, source: str = "dm"
) -> None:
    """Open a permission to change prepared spells: `any_number`, or `count` new spells
    (stage 3 « level up » calls it with source `level_up`). Replaces an open one; count 0 and
    not `any_number` closes it."""
    state = state_of(character)
    state.allowance_any = any_number
    state.allowance_count = 0 if any_number else max(int(count or 0), 0)
    state.allowance_source = source if (any_number or state.allowance_count) else ""
    state.baseline = sorted(prepared_keys(character))
    state.updated_at = utcnow()


def close_allowance(character: Character) -> None:
    grant_allowance(character, count=0)


def _change_rule(caster: Caster) -> dict[str, Any]:
    change = caster.rules.get("change")
    return change if isinstance(change, dict) else {}


def _allowance_args(count: object) -> dict[str, Any]:
    return {"any_number": True} if count == "any" else {"count": int(count or 0)}


def on_long_rest(db: Session, character: Character) -> str | None:
    """A Long Rest opens the class's change (« any » or a count) when its rules say `long_rest`."""
    ensure_spells(db, character)
    caster = caster_of(db, character)
    change = _change_rule(caster)
    if not caster.resolved or change.get("when") != "long_rest":
        return None
    grant_allowance(character, source="long_rest", **_allowance_args(change.get("count", 1)))
    return "Choose your prepared spells on the Spells page."


def on_short_rest(db: Session, character: Character) -> str | None:
    """`also_change` with `when = short_rest` (Wizard's Memorize Spell from level 5): one change,
    unless a larger permission is already open."""
    caster = caster_of(db, character)
    if not caster.resolved or caster.level is None or allowance_of(character).open:
        return None
    for extra in caster.rules.get("also_change") or []:
        if extra.get("when") == "short_rest" and caster.level >= int(extra.get("min_level") or 0):
            count = _allowance_args(extra.get("count", 1))
            grant_allowance(character, source="short_rest", **count)
            return f"{extra.get('feature') or 'Short Rest'}: you can change a prepared spell."
    return None


def on_cast(character: Character) -> None:
    """Casting a spell ends a change opened by a rest (preparing happens before the day)."""
    state = character.spell_state
    if state is not None and state.allowance_source in REST_SOURCES:
        close_allowance(character)


def rule_text(caster: Caster) -> str:
    """When this class changes its prepared spells, in plain English."""
    if not caster.resolved:
        return "Your DM keeps your spell list up to date."
    change = _change_rule(caster)
    count = change.get("count", 1)
    what = (
        "any of your prepared spells"
        if count == "any"
        else f"{count} prepared spell{'s' if count != 1 else ''}"
    )
    if change.get("when") == "long_rest":
        text = f"You can change {what} when you finish a Long Rest"
        for extra in caster.rules.get("also_change") or []:
            if extra.get("when") == "short_rest":
                level = int(extra.get("min_level") or 0)
                feature = extra.get("feature") or "a feature"
                text += f"; from level {level}, one after a Short Rest ({feature})"
        return text + "."
    if change.get("when") == "level_up":
        return f"You can change {what} when you gain a level."
    return "Your DM keeps your spell list up to date."


# --------------------------------------------------------------------------- choosing spells
def pool(db: Session, character: Character, caster: Caster) -> list[tuple[str, int]]:
    """(key, level) of the levelled spells the character may prepare: the class list up to the
    highest slot level, or the Spellbook; plus its own rows (also when nothing resolves)."""
    found: dict[str, int] = {}
    if caster.resolved and caster.casts:
        top = caster.max_level
        if caster.uses_spellbook:
            for row in character.spells:
                if row.in_spellbook and 1 <= row.level <= top:
                    found[row.spell_key] = row.level
        else:
            for spell in catalog.spells_for_class(db, caster.spell_list, top, min_level=1):
                found[spell.key] = spell.level
    for row in character.spells:
        if row.level > 0 and not row.always_prepared and (not caster.resolved or row.prepared):
            found.setdefault(row.spell_key, row.level)
    return sorted(found.items(), key=lambda item: (item[1], item[0]))


def prepare(db: Session, character: Character, key: str, *, dm: bool = False) -> CharacterSpell:
    ensure_spells(db, character)
    caster = caster_of(db, character)
    rows = _rows(character)
    row = rows.get(key)
    if row is not None and (row.always_prepared or row.level == 0):
        raise SpellError("always")
    if row is not None and row.prepared:
        raise SpellError("already")
    if not dm:
        allowed = dict(pool(db, character, caster))
        if key not in allowed:
            raise SpellError("not_available")
        allowance = allowance_of(character)
        if not allowance.open:
            raise SpellError("closed")
        baseline = set(character.spell_state.baseline or []) if character.spell_state else set()
        if not allowance.any and key not in baseline and allowance.left <= 0:
            raise SpellError("no_changes")
        limit = caster.prepared_limit
        if limit is not None and len(prepared_keys(character)) >= limit:
            raise SpellError("full")
    if row is None:
        spell = db.scalar(select(RulesSpell).where(RulesSpell.key == key))
        if spell is None or spell.level == 0:
            raise SpellError("not_available")
        row = _new_row(
            character,
            spell.name,
            spell.level,
            source=caster.rules_class.name if caster.rules_class else "",
            origin="dm" if dm else "player",
        )
    row.prepared = True
    db.flush()
    return row


def unprepare(db: Session, character: Character, key: str, *, dm: bool = False) -> CharacterSpell:
    row = _rows(character).get(key)
    if row is None or not row.prepared or row.always_prepared:
        raise SpellError("not_prepared")
    if not dm and not allowance_of(character).open:
        raise SpellError("closed")
    row.prepared = False
    if row.origin in ("player", "dm") and not row.in_spellbook:
        # a class-list spell taken from the pool and given back: nothing left to keep
        character.spells.remove(row)
    db.flush()
    return row


def add_spell(
    db: Session,
    character: Character,
    name: str,
    *,
    level: int | None = None,
    spellbook: bool = False,
    always_prepared: bool = False,
    prepared: bool = False,
    source: str = "",
    origin: str = "level_up",
) -> CharacterSpell:
    """Give the character a spell (stage 3 Level Up, DM form). A cantrip is a level 0 spell; the
    level comes from the rules database, else `level`, else 1. Flags are only ever SET on an
    existing row (a spell can be in the Spellbook and Always Prepared); `source` fills an empty one.
    """
    ensure_spells(db, character)
    state_of(character)
    spell = catalog.get_spell(db, name)
    if spell is None and level is None:
        raise SpellError("unknown_spell")
    printed = spell.name if spell else name.strip()
    spell_level = spell.level if spell else int(level or 0)
    if not printed:
        raise SpellError("unknown_spell")
    row = _rows(character).get(key_of(printed))
    if row is None:
        row = _new_row(character, printed, spell_level, source=source, origin=origin)
    if spell_level > 0:
        row.in_spellbook = row.in_spellbook or spellbook
        if always_prepared:
            row.always_prepared, row.prepared = True, False
        elif prepared and not row.always_prepared:
            row.prepared = True
    if source and not row.source:
        row.source = source[:80]
    db.flush()
    return row


def remove_spell(db: Session, character: Character, row_id: int) -> str:
    row = next((row for row in character.spells if row.id == row_id), None)
    if row is None:
        raise SpellError("not_found")
    name = row.name
    character.spells.remove(row)
    db.flush()
    return name


# ------------------------------------------------------------------------- the Actions page
@dataclass
class TilePlan:
    """How the Actions page follows the spell state."""

    rows: dict[str, CharacterSpell] = field(default_factory=dict)
    ritual_book: bool = False
    rituals: frozenset[str] = frozenset()
    spells: dict[str, RulesSpell] = field(default_factory=dict)
    action_keys: frozenset[str] = frozenset()

    def castable(self, row: CharacterSpell) -> bool:
        return row.level == 0 or row.prepared or row.always_prepared

    def ritual_only(self, row: CharacterSpell) -> bool:
        return (
            not self.castable(row)
            and self.ritual_book
            and row.in_spellbook
            and row.spell_key in self.rituals
        )

    def category(self, row: CharacterSpell | None, category: str | None) -> str | None:
        """The category an action is cast with, or None when it is not prepared (hidden)."""
        if row is None:
            return category
        if self.castable(row):
            return re.sub(r"\bRitual Only\b", "Ritual", category or "")
        if self.ritual_only(row):
            if "ritual only" in (category or "").casefold():
                return category
            base = (category or "").split(",", 1)[0]
            return f"{base}, Ritual Only"
        return None

    @property
    def extra_rows(self) -> list[CharacterSpell]:
        """Rows with no dossier action that the Actions page still shows (built from the rules
        database): prepared, Always Prepared, or castable only as a Ritual from the Spellbook."""
        return [
            row
            for key, row in sorted(self.rows.items(), key=lambda item: (item[1].level, item[0]))
            if key not in self.action_keys
            and row.level > 0
            and key in self.spells
            and (self.castable(row) or self.ritual_only(row))
        ]


def tile_plan(db: Session, character: Character) -> TilePlan | None:
    """None when the character has no spell state (non-casters): Actions shows every action."""
    if character.spell_state is None:
        return None
    caster = caster_of(db, character)
    rows = _rows(character)
    spells = catalog.spells_by_name(db, [row.name for row in rows.values()])
    actions = spell_actions(character)
    rituals = {key for key, spell in spells.items() if spell.ritual}
    rituals |= {key for key, (_a, spell) in actions.items() if spell.ritual_only}
    rituals |= {
        key
        for key, (action, _s) in actions.items()
        if "ritual" in play_rules.slug(action.category or "")
    }
    return TilePlan(
        rows=rows,
        # a class missing from the rules database keeps the dossier's « Ritual Only » spells
        ritual_book=caster.ritual_from_spellbook or not caster.resolved,
        rituals=frozenset(rituals),
        spells=spells,
        action_keys=frozenset(actions),
    )


def effective_action(plan: TilePlan | None, action: CharacterAction) -> CharacterAction | None:
    """The action as it is cast now (« Ritual Only » while unprepared in a Wizard's Spellbook,
    « Ritual » once prepared), or None when the spell is not prepared."""
    if plan is None or play_rules.spell_level(action.category) in (None, 0):
        return action
    row = plan.rows.get(key_of(action.name))
    category = plan.category(row, action.category)
    if category is None:
        return None
    if category == action.category:
        return action
    return _copy(action, category=category)


def _copy(action: CharacterAction, **changes: object) -> CharacterAction:
    """A transient copy (never added to the session)."""
    values = {
        "id": action.id,
        "kind": action.kind,
        "name": action.name,
        "category": action.category,
        "hit": action.hit,
        "damage": action.damage,
        "save": action.save,
        "range": action.range,
        "uses": action.uses,
        "concentration": action.concentration,
        "text": action.text,
        "position": action.position,
    }
    values.update(changes)
    return CharacterAction(**values)


def economy(casting_time: str) -> str:
    text = text_tools.slug(casting_time)
    if text.startswith("bonus-action"):
        return "bonus"
    if text.startswith("reaction"):
        return "reaction"
    return "action"


def save_ability(save_or_attack: str) -> str | None:
    """« WIS » from « Wisdom save », « save Wisdom », « WIS save… »; None without a save."""
    if "save" not in save_or_attack.casefold():
        return None
    match = ABILITY_RE.search(save_or_attack)
    if not match:
        return None
    word = match.group(1).casefold()
    return ABILITIES.get(word, word.upper())


def spell_attack_kind(save_or_attack: str) -> str | None:
    match = SPELL_ATTACK_RE.search(save_or_attack)
    if not match:
        return None
    return f"{(match.group(1) or match.group(2)).capitalize()} Spell Attack"


def facts_text(spell: RulesSpell) -> str:
    """The facts of a spell in the dossier's own form (read back by `session._split_text`)."""
    parts = []
    for label, value in (
        ("Casting Time", spell.casting_time),
        ("Components", spell.components),
        ("Duration", spell.duration),
    ):
        value = (value or "").strip().rstrip(".")
        if value:
            parts.append(f"[b]{label}:[/b] {value}.")
    return " ".join(parts)


def catalogue_action(
    row: CharacterSpell, spell: RulesSpell, stats: dict[str, Any], *, ritual_only: bool = False
) -> CharacterAction:
    """A transient action for a prepared spell the dossier has no `[[actions]]` entry for."""
    category = "Cantrip" if spell.level == 0 else f"Level {spell.level} Spell"
    if spell.ritual:
        category += ", Ritual Only" if ritual_only else ", Ritual"
    if row.always_prepared and row.source and "ritual" not in play_rules.slug(row.source):
        category += f", {row.source}"
    ability = save_ability(spell.save_or_attack or "")
    dc = str(stats.get("spell_save_dc") or "").strip()
    attack = spell_attack_kind(spell.save_or_attack or "")
    return CharacterAction(
        kind=economy(spell.casting_time or ""),
        name=spell.name,
        category=category[:100],
        hit=(str(stats.get("spell_attack") or "").strip() or None) if attack else None,
        damage=None,
        save=f"{ability} {dc}" if ability and dc.isdigit() else ability,
        range=spell.range or None,
        uses=None,
        concentration=spell.concentration,
        text=facts_text(spell),
        position=0,
    )
