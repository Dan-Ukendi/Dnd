"""Monster Manual stat blocks (import, browse, stat block view) and DM encounters.

The batch files (`source/monsters/batches/b*.json`, git-ignored) hold the stat blocks as
printed; `import_monsters` stores each one by `key`. Everything rules-related is derived from
the text by `app/services/monster_rules.py`.
"""

import json
import random
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Battle, BattleToken, Encounter, Monster, MonsterInstance
from app.services import dice
from app.services import monster_rules as rules
from app.services.battles import active_battle
from app.services.imports import ImportLine

MAX_COPIES = 20
MAX_AMOUNT = 999
NAME_LENGTH = 100
LABEL_LENGTH = 120
NOTES_LENGTH = 300
KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TEXT_FIELDS = (
    "entry",
    "habitat",
    "treasure",
    "size",
    "creature_type",
    "alignment",
    "hit_dice",
    "speed",
    "skills",
    "vulnerabilities",
    "resistances",
    "immunities",
    "gear",
    "senses",
    "languages",
    "legendary_intro",
)
INT_FIELDS = ("ac", "initiative_bonus", "initiative_score", "hp", "xp", "pb")
NOT_IMPORTED = ("description",)
SORTS = {"name": "Name", "cr": "Challenge Rating"}


class MonsterError(ValueError):
    pass


# Import -------------------------------------------------------------------------------------


def monster_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.json")))
        elif path.is_file():
            files.append(path)
    return files


def load_monster_file(path: Path) -> list[Any]:
    """The `monsters` list of a batch file; raises MonsterError on anything unreadable."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MonsterError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("monsters"), list):
        raise MonsterError(f"{path.name}: no 'monsters' list")
    return document["monsters"]


def _check_entries(raw: dict[str, Any], section: str) -> None:
    entries = raw.get(section, [])
    if not isinstance(entries, list):
        raise MonsterError(f"'{section}' must be a list")
    for number, entry in enumerate(entries, 1):
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or not isinstance(entry.get("text"), str)
            or not entry["name"].strip()
        ):
            raise MonsterError(f"{section} entry {number} needs a 'name' and a 'text'")


def prepare_monster(raw: object) -> dict[str, Any]:
    """Check one transcribed stat block and return the columns of its row."""
    if not isinstance(raw, dict):
        raise MonsterError("a monster must be an object")
    key = raw.get("key")
    name = raw.get("name")
    if not isinstance(key, str) or not KEY_RE.match(key) or len(key) > 120:
        raise MonsterError("'key' must be a lowercase slug")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise MonsterError("'name' is required")
    for item in TEXT_FIELDS:
        if not isinstance(raw.get(item, ""), str):
            raise MonsterError(f"'{item}' must be text")
    for item in INT_FIELDS:
        value = raw.get(item)
        if not isinstance(value, int) or isinstance(value, bool):
            raise MonsterError(f"'{item}' must be a whole number")
    if raw.get("xp_lair") is not None and not isinstance(raw.get("xp_lair"), int):
        raise MonsterError("'xp_lair' must be a whole number")
    page = raw.get("page")
    if page is not None and not isinstance(page, int):
        raise MonsterError("'page' must be a whole number")
    try:
        cr_value = rules.cr_value(str(raw.get("cr", "")))
    except ValueError as exc:
        raise MonsterError(str(exc)) from exc
    abilities = raw.get("abilities")
    if not isinstance(abilities, dict):
        raise MonsterError("'abilities' is required")
    for ability in rules.ABILITY_KEYS:
        values = abilities.get(ability)
        if not isinstance(values, dict) or not all(
            isinstance(values.get(part), int) for part in ("score", "mod", "save")
        ):
            raise MonsterError(f"ability '{ability}' needs score, mod and save")
    for section, _ in rules.SECTIONS:
        _check_entries(raw, section)
    data = {item: value for item, value in raw.items() if item not in NOT_IMPORTED}
    for limit, item in ((200, "entry"), (40, "size"), (120, "creature_type"), (120, "alignment")):
        if len(data.get(item, "")) > limit:
            raise MonsterError(f"'{item}' is longer than {limit} characters")
    return {
        "key": key,
        "name": name.strip(),
        "entry": data.get("entry", ""),
        "page": page,
        "size": data.get("size", ""),
        "creature_type": data.get("creature_type", ""),
        "creature_types": rules.creature_types(data.get("creature_type", "")),
        "alignment": data.get("alignment", ""),
        "armor_class": data["ac"],
        "hit_points": data["hp"],
        "hit_dice": data.get("hit_dice", "")[:60],
        "cr": str(raw["cr"]).strip(),
        "cr_value": cr_value,
        "xp": data["xp"],
        "xp_lair": data.get("xp_lair"),
        "proficiency_bonus": data["pb"],
        "habitats": rules.habitats(data.get("habitat", "")),
        "treasure": data.get("treasure", "")[:200],
        "data": data,
    }


def import_monsters(db: Session, files: list[Path], *, dry_run: bool = False) -> list[ImportLine]:
    """Create or update every stat block of the files by `key` (unchanged rows are left
    alone). A bad file or stat block is reported as failed; the others are still imported."""
    lines: list[ImportLine] = []
    seen: dict[str, str] = {}
    existing = {monster.key: monster for monster in db.scalars(select(Monster))}
    for path in files:
        try:
            raws = load_monster_file(path)
        except MonsterError as exc:
            lines.append(ImportLine("failed", path.name, str(exc)))
            continue
        for number, raw in enumerate(raws, 1):
            label = raw.get("name") if isinstance(raw, dict) else None
            label = f"{label or f'monster {number}'} ({path.name})"
            try:
                values = prepare_monster(raw)
            except MonsterError as exc:
                lines.append(ImportLine("failed", label, str(exc)))
                continue
            key = values["key"]
            if key in seen:
                lines.append(ImportLine("failed", label, f"key '{key}' already in {seen[key]}"))
                continue
            seen[key] = path.name
            values["source"] = path.name
            row = existing.get(key)
            if row is None:
                db.add(Monster(**values))
                lines.append(ImportLine("created", label, f"CR {values['cr']}"))
                continue
            if all(getattr(row, column) == value for column, value in values.items()):
                lines.append(ImportLine("unchanged", label, ""))
                continue
            for column, value in values.items():
                setattr(row, column, value)
            lines.append(ImportLine("updated", label, f"CR {values['cr']}"))
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines


# Browse -------------------------------------------------------------------------------------


def _cr_param(value: str | None) -> float | None:
    try:
        return rules.cr_value(value) if value else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Filters:
    q: str = ""
    type: str = ""
    habitat: str = ""
    cr_min: str = ""
    cr_max: str = ""
    sort: str = "name"

    @classmethod
    def parse(cls, params: dict[str, str]) -> "Filters":
        sort = params.get("tri", "name")
        return cls(
            q=params.get("q", "").strip()[:100],
            type=params.get("type", "").strip()[:40],
            habitat=params.get("habitat", "").strip()[:40],
            cr_min=params.get("cr_min", "").strip()[:10]
            if _cr_param(params.get("cr_min")) is not None
            else "",
            cr_max=params.get("cr_max", "").strip()[:10]
            if _cr_param(params.get("cr_max")) is not None
            else "",
            sort=sort if sort in SORTS else "name",
        )

    @property
    def active(self) -> bool:
        return bool(self.q or self.type or self.habitat or self.cr_min or self.cr_max)


def browse(db: Session, filters: Filters) -> list[Monster]:
    query = select(Monster)
    if filters.q:
        pattern = f"%{filters.q}%"
        query = query.where(or_(Monster.name.ilike(pattern), Monster.entry.ilike(pattern)))
    if filters.type:
        query = query.where(Monster.creature_types.contains([filters.type]))
    if filters.habitat:
        query = query.where(Monster.habitats.contains([filters.habitat]))
    low, high = _cr_param(filters.cr_min), _cr_param(filters.cr_max)
    if low is not None:
        query = query.where(Monster.cr_value >= low)
    if high is not None:
        query = query.where(Monster.cr_value <= high)
    if filters.sort == "cr":
        query = query.order_by(Monster.cr_value, func.lower(Monster.name))
    else:
        query = query.order_by(func.lower(Monster.name))
    return list(db.scalars(query))


@dataclass(frozen=True)
class FilterOptions:
    types: list[str]
    habitats: list[str]
    crs: list[str]
    total: int


def filter_options(db: Session) -> FilterOptions:
    rows = db.execute(
        select(Monster.creature_types, Monster.habitats, Monster.cr, Monster.cr_value)
    )
    types: set[str] = set()
    places: set[str] = set()
    crs: dict[str, float] = {}
    total = 0
    for creature_types, habitats, cr, value in rows:
        total += 1
        types.update(creature_types or [])
        places.update(habitats or [])
        crs[cr] = value
    return FilterOptions(
        sorted(types),
        sorted(places),
        sorted(crs, key=lambda cr: crs[cr]),
        total,
    )


def get_monster(db: Session, key: str) -> Monster | None:
    return db.scalar(select(Monster).where(Monster.key == key))


def find_monster(db: Session, text: str) -> Monster | None:
    """A monster by key or by exact name (case-insensitive)."""
    value = " ".join((text or "").split())
    if not value:
        return None
    return get_monster(db, value) or db.scalar(
        select(Monster).where(func.lower(Monster.name) == value.lower()).limit(1)
    )


def monster_names(db: Session) -> list[str]:
    return list(db.scalars(select(Monster.name).order_by(func.lower(Monster.name))))


# Stat block view ----------------------------------------------------------------------------


@dataclass(frozen=True)
class AbilityView:
    key: str
    name: str
    abbreviation: str
    score: int
    mod: int
    save: int

    @property
    def mod_text(self) -> str:
        return rules.signed(self.mod)

    @property
    def save_text(self) -> str:
        return rules.signed(self.save)


@dataclass(frozen=True)
class SectionView:
    key: str
    title: str
    entries: list[rules.EntryRules]


@dataclass(frozen=True)
class StatBlock:
    monster: Monster
    data: dict[str, Any]
    abilities: list[AbilityView]
    skills: list[tuple[str, int]]
    sections: list[SectionView]
    legendary_intro: tuple[rules.Segment, ...]
    legendary: rules.Legendary | None
    initiative: int
    initiative_score: int
    hit_dice_roll: str
    challenge: str
    has_lair: bool

    def line(self, key: str) -> str:
        return str(self.data.get(key) or "")

    @property
    def initiative_text(self) -> str:
        return rules.signed(self.initiative)

    @property
    def skill_rolls(self) -> list[tuple[str, str]]:
        return [(name, rules.signed(bonus)) for name, bonus in self.skills]


def _challenge(monster: Monster) -> str:
    xp = f"XP {monster.xp:,}"
    if monster.xp_lair is not None:
        xp += f", or {monster.xp_lair:,} in lair"
    return f"{monster.cr} ({xp}; PB {rules.signed(monster.proficiency_bonus)})"


def stat_block(monster: Monster) -> StatBlock:
    data = monster.data or {}
    raw_abilities = data.get("abilities") or {}
    abilities = []
    for key in rules.ABILITY_KEYS:
        values = raw_abilities.get(key) or {}
        abilities.append(
            AbilityView(
                key,
                rules.ABILITY_NAMES[key],
                key.upper(),
                int(values.get("score", 10)),
                int(values.get("mod", 0)),
                int(values.get("save", values.get("mod", 0))),
            )
        )
    entries = rules.entries_of(data)
    sections = [
        SectionView(key, title, entries[key]) for key, title in rules.SECTIONS if entries[key]
    ]
    hit_dice = rules.dice_expression(str(data.get("hit_dice") or ""))
    try:
        dice.parse(hit_dice)
    except dice.DiceError:
        hit_dice = ""
    intro = str(data.get("legendary_intro") or "")
    return StatBlock(
        monster=monster,
        data=data,
        abilities=abilities,
        skills=rules.parse_skills(str(data.get("skills") or "")),
        sections=sections,
        legendary_intro=tuple(rules.segments(intro)),
        legendary=rules.parse_legendary(intro),
        initiative=int(data.get("initiative_bonus") or 0),
        initiative_score=int(data.get("initiative_score") or 0),
        hit_dice_roll=hit_dice,
        challenge=_challenge(monster),
        has_lair=rules.has_lair_values(data),
    )


# Encounters ---------------------------------------------------------------------------------


def list_encounters(db: Session) -> list[Encounter]:
    return list(db.scalars(select(Encounter).order_by(Encounter.created_at.desc(), Encounter.id)))


def _name(name: str) -> str:
    value = " ".join((name or "").split())
    if not value:
        raise MonsterError("Enter a name for the encounter.")
    if len(value) > NAME_LENGTH:
        raise MonsterError(f"The name is longer than {NAME_LENGTH} characters.")
    return value


def default_encounter_name(db: Session) -> str:
    count = db.scalar(select(func.count()).select_from(Encounter)) or 0
    return f"Encounter {count + 1}"


def create_encounter(db: Session, name: str) -> Encounter:
    encounter = Encounter(name=_name(name))
    db.add(encounter)
    db.flush()
    return encounter


def rename_encounter(encounter: Encounter, name: str) -> None:
    encounter.name = _name(name)


def add_monsters(
    db: Session, encounter: Encounter, monster: Monster, count: int
) -> list[MonsterInstance]:
    """Add `count` copies labelled `<name> N`, numbered after the copies already there."""
    if not 1 <= count <= MAX_COPIES:
        raise MonsterError(f"Add from 1 to {MAX_COPIES} copies at a time.")
    pattern = re.compile(rf"^{re.escape(monster.name)} (\d+)$")
    numbers = [
        int(match.group(1))
        for instance in encounter.instances
        if (match := pattern.match(instance.label))
    ]
    taken = {instance.label for instance in encounter.instances}
    position = max((instance.position for instance in encounter.instances), default=-1) + 1
    start = max(numbers, default=0) + 1
    added = []
    number = start
    for _ in range(count):
        while f"{monster.name} {number}" in taken:
            number += 1
        label = f"{monster.name} {number}"[:LABEL_LENGTH]
        taken.add(label)
        instance = MonsterInstance(
            monster=monster,
            label=label,
            position=position,
            max_hp=monster.hit_points,
            current_hp=monster.hit_points,
            temp_hp=0,
            uses={},
        )
        encounter.instances.append(instance)
        added.append(instance)
        position += 1
        number += 1
    db.flush()
    return added


@dataclass(frozen=True)
class PoolState:
    pool: rules.Pool
    used: int
    total: int

    @property
    def key(self) -> str:
        return self.pool.key

    @property
    def left(self) -> int:
        return max(self.total - self.used, 0)

    @property
    def spent(self) -> bool:
        return self.left == 0

    @property
    def text(self) -> str:
        if self.pool.kind == "recharge":
            return "Spent" if self.spent else "Ready"
        if self.pool.kind == "rest":
            return "Spent" if self.spent else "Ready"
        return f"{self.left} / {self.total} left"


def _pools(instance: MonsterInstance) -> list[rules.Pool]:
    return rules.pools_of(instance.monster.data or {})


def _pool(instance: MonsterInstance, key: str) -> rules.Pool:
    for pool in _pools(instance):
        if pool.key == key:
            return pool
    raise MonsterError("This ability has no limited uses.")


def _used(instance: MonsterInstance, pool: rules.Pool) -> int:
    value = (instance.uses or {}).get(pool.key, 0)
    total = pool.total(in_lair=instance.in_lair)
    return min(max(int(value), 0), total) if isinstance(value, int) else 0


def _set_used(instance: MonsterInstance, pool: rules.Pool, used: int) -> None:
    uses = dict(instance.uses or {})
    if used:
        uses[pool.key] = used
    else:
        uses.pop(pool.key, None)
    instance.uses = uses


def pool_states(instance: MonsterInstance) -> list[PoolState]:
    return [
        PoolState(pool, _used(instance, pool), pool.total(in_lair=instance.in_lair))
        for pool in _pools(instance)
    ]


def _amount(amount: int) -> int:
    if not 1 <= amount <= MAX_AMOUNT:
        raise MonsterError(f"Enter a number from 1 to {MAX_AMOUNT}.")
    return amount


def _hp(instance: MonsterInstance) -> str:
    return f"{instance.current_hp} / {instance.max_hp} HP"


def _mark_token(instance: MonsterInstance, *, defeated: bool) -> None:
    token = instance.battle_token
    if token is None:
        return
    token.defeated = defeated
    if defeated:
        token.col = None
        token.row = None
        token.facing = None


def set_defeated(instance: MonsterInstance, *, defeated: bool) -> str:
    instance.defeated = defeated
    _mark_token(instance, defeated=defeated)
    return (
        f"{instance.label} is defeated." if defeated else f"{instance.label} is back in the fight."
    )


def take_damage(instance: MonsterInstance, amount: int) -> str:
    amount = _amount(amount)
    absorbed = min(instance.temp_hp, amount)
    instance.temp_hp -= absorbed
    instance.current_hp = max(instance.current_hp - (amount - absorbed), 0)
    detail = f" ({absorbed} absorbed by Temporary Hit Points)" if absorbed else ""
    message = f"{instance.label} took {amount} damage{detail}: {_hp(instance)}."
    if instance.current_hp == 0 and not instance.defeated:
        message += " " + set_defeated(instance, defeated=True)
    return message


def heal(instance: MonsterInstance, amount: int) -> str:
    amount = _amount(amount)
    instance.current_hp = min(instance.current_hp + amount, instance.max_hp)
    message = f"{instance.label} regained {amount} Hit Points: {_hp(instance)}."
    if instance.defeated and instance.current_hp > 0:
        message += " " + set_defeated(instance, defeated=False)
    return message


def set_temp_hp(instance: MonsterInstance, amount: int) -> str:
    if not 0 <= amount <= MAX_AMOUNT:
        raise MonsterError(f"Enter a number from 0 to {MAX_AMOUNT}.")
    instance.temp_hp = amount
    if amount:
        return f"{instance.label} has {amount} Temporary Hit Points."
    return f"{instance.label} has no Temporary Hit Points."


def spend(instance: MonsterInstance, key: str) -> str:
    pool = _pool(instance, key)
    total = pool.total(in_lair=instance.in_lair)
    used = _used(instance, pool)
    if used >= total:
        raise MonsterError(f"{pool.label}: no use left.")
    _set_used(instance, pool, used + 1)
    if pool.kind in {"recharge", "rest"}:
        return f"{instance.label} used {pool.label}."
    if pool.kind == "legendary":
        return f"{instance.label} took a Legendary Action: {total - used - 1} / {total} left."
    return f"{instance.label} used {pool.label}: {total - used - 1} / {total} left."


def restore(instance: MonsterInstance, key: str) -> str:
    pool = _pool(instance, key)
    total = pool.total(in_lair=instance.in_lair)
    used = _used(instance, pool)
    if used <= 0:
        raise MonsterError(f"{pool.label} is already fully available.")
    _set_used(instance, pool, used - 1)
    if pool.kind in {"recharge", "rest"}:
        return f"{instance.label}: {pool.label} is available again."
    if pool.kind == "legendary":
        return f"{instance.label}: Legendary Actions {total - used + 1} / {total} left."
    return f"{instance.label}: {pool.label} {total - used + 1} / {total} left."


@dataclass(frozen=True)
class RechargeRoll:
    pool: rules.Pool
    value: int
    recharged: bool

    @property
    def text(self) -> str:
        outcome = "recharged" if self.recharged else "still spent"
        return f"{self.pool.label} (Recharge {_range(self.pool)}): rolled {self.value}, {outcome}."


def _range(pool: rules.Pool) -> str:
    low = pool.recharge_min or 6
    return "6" if low == 6 else f"{low}-6"


def _roll_recharge(instance: MonsterInstance, pool: rules.Pool, rng: random.Random) -> RechargeRoll:
    value = rng.randint(1, 6)
    recharged = value >= (pool.recharge_min or 6)
    if recharged:
        _set_used(instance, pool, 0)
    return RechargeRoll(pool, value, recharged)


def roll_recharge(instance: MonsterInstance, key: str, rng: random.Random) -> str:
    pool = _pool(instance, key)
    if pool.kind != "recharge":
        raise MonsterError(f"{pool.label} does not recharge on a die.")
    if _used(instance, pool) == 0:
        raise MonsterError(f"{pool.label} is ready: nothing to roll.")
    return f"{instance.label}: {_roll_recharge(instance, pool, rng).text}"


@dataclass
class TurnReport:
    message: str
    details: list[str] = field(default_factory=list)


def start_turn(instance: MonsterInstance, rng: random.Random) -> TurnReport:
    """Start of the monster's turn: Legendary Action Uses come back and every spent Recharge
    ability rolls its d6."""
    details = []
    for pool in _pools(instance):
        if pool.kind == "legendary" and _used(instance, pool):
            _set_used(instance, pool, 0)
            details.append(f"{pool.label}: all {pool.total(in_lair=instance.in_lair)} regained.")
        elif pool.kind == "recharge" and _used(instance, pool):
            details.append(_roll_recharge(instance, pool, rng).text)
    message = f"Start of {instance.label}'s turn."
    if not details:
        message += " Nothing to recharge."
    return TurnReport(message, details)


def long_rest(instance: MonsterInstance) -> str:
    instance.current_hp = instance.max_hp
    instance.temp_hp = 0
    instance.uses = {}
    if instance.defeated:
        set_defeated(instance, defeated=False)
    return f"{instance.label} finished a Long Rest: {_hp(instance)}, every use regained."


def set_lair(instance: MonsterInstance, *, in_lair: bool) -> str:
    instance.in_lair = in_lair
    return f"{instance.label} is {'in' if in_lair else 'out of'} its lair."


def set_notes(instance: MonsterInstance, text: str) -> str:
    value = " ".join((text or "").split())
    if len(value) > NOTES_LENGTH:
        raise MonsterError(f"Notes are limited to {NOTES_LENGTH} characters.")
    instance.notes = value
    return f"Notes of {instance.label} saved."


def enemy_tokens(db: Session) -> tuple[Battle | None, list[BattleToken]]:
    battle = active_battle(db)
    if battle is None:
        return None, []
    return battle, [token for token in battle.tokens if token.character_id is None]


def link_token(db: Session, instance: MonsterInstance, token_id: int | None) -> str:
    if token_id is None:
        instance.battle_token = None
        return f"{instance.label} is no longer linked to a battle token."
    _, tokens = enemy_tokens(db)
    token = next((token for token in tokens if token.id == token_id), None)
    if token is None:
        raise MonsterError("This token is not an enemy of the running battle.")
    instance.battle_token = token
    if instance.defeated:
        _mark_token(instance, defeated=True)
    return f"{instance.label} is linked to the token {token.label}."


# Encounter view -----------------------------------------------------------------------------


@dataclass(frozen=True)
class InstanceView:
    """One instance of an encounter. The roster only reads HP; the stat block and counters are
    parsed on first use (for the selected instance)."""

    instance: MonsterInstance

    @cached_property
    def sheet(self) -> StatBlock:
        return stat_block(self.instance.monster)

    @cached_property
    def pools(self) -> list[PoolState]:
        return pool_states(self.instance)

    @cached_property
    def by_entry(self) -> dict[tuple[str, str], PoolState]:
        return {
            (state.pool.section, state.pool.entry): state
            for state in self.pools
            if state.pool.kind in {"day", "recharge", "rest"}
        }

    @cached_property
    def spells(self) -> dict[tuple[str, str, str], PoolState]:
        return {
            (state.pool.section, state.pool.entry, state.pool.label): state
            for state in self.pools
            if state.pool.kind == "spell"
        }

    @property
    def legendary(self) -> PoolState | None:
        return next((state for state in self.pools if state.pool.kind == "legendary"), None)

    @property
    def hp_percent(self) -> int:
        maximum = self.instance.max_hp
        return round(100 * self.instance.current_hp / maximum) if maximum else 0

    @property
    def hp_band(self) -> str:
        if self.instance.defeated or self.instance.current_hp == 0:
            return "down"
        if self.hp_percent <= 50:
            return "bloodied"
        return "healthy"


def instance_view(instance: MonsterInstance) -> InstanceView:
    return InstanceView(instance)


@dataclass(frozen=True)
class EncounterView:
    encounter: Encounter
    rows: list[InstanceView]
    selected: InstanceView | None
    battle: Battle | None
    tokens: list[BattleToken]

    @property
    def xp(self) -> int:
        return sum(row.instance.monster.xp for row in self.rows)


def encounter_view(db: Session, encounter: Encounter, selected_id: int | None) -> EncounterView:
    rows = [instance_view(instance) for instance in encounter.instances]
    selected = next((row for row in rows if row.instance.id == selected_id), None)
    if selected is None:
        selected = next((row for row in rows if not row.instance.defeated), None)
        selected = selected or (rows[0] if rows else None)
    battle, tokens = enemy_tokens(db)
    return EncounterView(encounter, rows, selected, battle, tokens)
