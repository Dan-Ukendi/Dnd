"""State of a character during play: Hit Points, rests, resources, spell slots, and their rules."""

import random
import re
from dataclasses import dataclass, field
from typing import Any

from app import text as text_tools
from app.models import Character, CharacterAction, CharacterPlayState, utcnow
from app.services import dice

# Official English terms written in dossiers and by the PDF import. The legacy French forms
# are still read so that older data keeps working until it is converted.
CANTRIP = "Cantrip"
SPELL_LEVEL = "Level {level} Spell"
RITUAL = "Ritual"
AT_WILL = "At Will"
SHORT_REST = "Short Rest"
LONG_REST = "Long Rest"
PARTIAL_SHORT_REST = "Long Rest, {count} regained on a Short Rest"
SPELL_SLOTS = "Spell Slots (Level {level})"
PACT_SLOTS = "Pact Magic Slots (Level {level})"
FREE_CAST = "{name} without a Spell Slot"
FREE_CAST_USES = "Once per Long Rest without a Spell Slot"

SLOT_RE = re.compile(
    r"^(?:emplacements?-de-(sorts?|magie-de-pacte|pacte)\b.*?\bniv(?:eau)?"
    r"|(spell|pact-magic)-slots?\b.*?\blevel)-(\d)\b"
)
SPELL_LEVEL_RE = re.compile(r"^(?:sorts?-niv|level)-(\d)\b")
CANTRIP_RE = re.compile(r"^(?:sorts?-mineurs?|cantrips?)\b")
PARTIAL_SHORT_RE = re.compile(r"(\d+)-(?:recuperees?-au-repos-court|regained-on-a-short-rest)")
HIT_DICE_RE = re.compile(r"^\s*(\d{1,2})\s*d\s*(\d{1,2})\s*$", re.I)
FREE_SUFFIXES = ("-without-a-spell-slot", "-sans-emplacement")
# « Dawn, 1d3 regained »: the amount the player rolls with physical dice after a Long Rest.
DAWN_ROLL_RE = re.compile(r"\b(\d{1,2}d\d{1,2}(?:\s*[+-]\s*\d{1,2})?)\b", re.I)
POOL_THRESHOLD = 6
MAX_AMOUNT = 999
MAX_HIT_DICE_SPENT = 20


class PlayError(ValueError):
    pass


slug = text_tools.slug


def base_slug(name: str) -> str:
    return slug(name.split("(", 1)[0])


def display_name(name: str) -> str:
    """Name shown to players: no parenthetical suffix (« Lay On Hands (Healing Pool) »)."""
    return name.split("(", 1)[0].strip() or name


def _whole(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _recharge(recharge: str | None, total: int) -> tuple[int, bool]:
    text = slug(recharge or "")
    partial = PARTIAL_SHORT_RE.search(text)
    if partial:
        return min(int(partial.group(1)), total), True
    short = "repos-court" in text or "short-rest" in text
    # DM's rule: a Long Rest ends at dawn, so pools that recharge « at dawn » come back with it.
    long = "repos-long" in text or "long-rest" in text or "dawn" in text or "aube" in text
    return (total if short else 0), short or long


def _dawn_roll(recharge: str | None) -> str | None:
    """Dice the pool regains at dawn (« Dawn, 1d3 regained »), None when it comes back whole."""
    text = (recharge or "").casefold()
    if "dawn" not in text and "aube" not in text:
        return None
    match = DAWN_ROLL_RE.search(text)
    return re.sub(r"\s+", " ", match.group(1)) if match else None


@dataclass(frozen=True)
class Pool:
    key: str
    name: str
    total: int
    recharge: str | None
    short_rest: int
    long_rest: bool
    level: int | None = None
    pact: bool = False
    dawn_roll: str | None = None

    @property
    def consumable(self) -> bool:
        """A stock of items (potions, vials): no recharge, or the recharge « Consumable ».

        It shows how many the character HAS (a plain count), no rest refills it, and it can grow
        past the dossier's starting quantity when the character finds or buys more.
        """
        text = slug(self.recharge or "")
        return not self.is_slot and (not text or text.startswith("consumable"))

    @property
    def is_slot(self) -> bool:
        return self.level is not None

    @property
    def label(self) -> str:
        if self.pact:
            return f"Pact Magic, Level {self.level}"
        return f"Level {self.level}"

    @property
    def is_large(self) -> bool:
        return self.total > POOL_THRESHOLD and not self.consumable


@dataclass(frozen=True)
class Sheet:
    max_hp: int | None
    hit_dice: int | None
    hit_die: int | None
    hit_die_bonus: int | None
    slots: list[Pool]
    resources: list[Pool]
    static_resources: list[dict[str, Any]]

    def pool(self, key: str) -> Pool | None:
        return next((pool for pool in self.slots + self.resources if pool.key == key), None)


def sheet_of(character: Character) -> Sheet:
    combat = (character.profile.combat if character.profile else None) or {}
    stats = combat.get("stats", {}) if isinstance(combat, dict) else {}
    max_hp = _whole(stats.get("hit_points"))
    hit_match = HIT_DICE_RE.match(str(stats.get("hit_dice") or ""))
    bonus = dice.parse_modifier(str(stats.get("constitution_modifier") or ""))
    slots: list[Pool] = []
    resources: list[Pool] = []
    static: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in combat.get("resources", []) if isinstance(combat, dict) else []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        name = str(entry["name"])
        total = _whole(entry.get("uses"))
        if not total:
            static.append(entry)
            continue
        short_rest, long_rest = _recharge(entry.get("recharge"), total)
        name_slug = slug(name)
        slot = SLOT_RE.match(name_slug)
        pact = False
        if slot:
            pact = "pact" in (slot.group(1) or slot.group(2))
            key = f"{'pacte' if pact else 'sort'}-{slot.group(3)}"
            if pact:
                short_rest, long_rest = total, True
        else:
            key = name_slug[:60] or "ressource"
        while key in seen:
            key = f"{key}-bis"
        seen.add(key)
        pool = Pool(
            key,
            name,
            total,
            entry.get("recharge"),
            short_rest,
            long_rest,
            int(slot.group(3)) if slot else None,
            pact,
            None if slot else _dawn_roll(entry.get("recharge")),
        )
        (slots if slot else resources).append(pool)
    slots.sort(key=lambda pool: (pool.level or 0, pool.pact))
    return Sheet(
        max_hp if max_hp else None,
        int(hit_match.group(1)) if hit_match and int(hit_match.group(1)) else None,
        int(hit_match.group(2)) if hit_match and int(hit_match.group(2)) > 1 else None,
        bonus,
        slots,
        resources,
        static,
    )


def state_of(character: Character) -> CharacterPlayState:
    if character.play_state is None:
        character.play_state = CharacterPlayState(
            character_id=character.id,
            current_hp=None,
            temp_hp=0,
            hit_dice_used=0,
            slots_used={},
            resources_used={},
        )
    return character.play_state


def _used(state: CharacterPlayState | None, pool: Pool) -> int:
    if state is None:
        return 0
    store = state.slots_used if pool.is_slot else state.resources_used
    value = (store or {}).get(pool.key, 0)
    return min(max(value, _least_used(pool)), pool.total) if isinstance(value, int) else 0


def _least_used(pool: Pool) -> int:
    """Lowest « used » count: below zero for a consumable, which can exceed its starting stock."""
    return min(pool.total - MAX_AMOUNT, 0) if pool.consumable else 0


def _left_text(pool: Pool, left: int) -> str:
    return f"{left} left" if pool.consumable else f"{left} / {pool.total}"


def _set_used(state: CharacterPlayState, pool: Pool, used: int) -> None:
    used = min(max(used, _least_used(pool)), pool.total)
    if pool.is_slot:
        state.slots_used = {**(state.slots_used or {}), pool.key: used}
    else:
        state.resources_used = {**(state.resources_used or {}), pool.key: used}


def current_hp(sheet: Sheet, state: CharacterPlayState | None) -> int | None:
    if sheet.max_hp is None:
        return None
    if state is None or state.current_hp is None:
        return sheet.max_hp
    return min(max(state.current_hp, 0), sheet.max_hp)


def _hit_dice_left(sheet: Sheet, state: CharacterPlayState | None) -> int:
    used = state.hit_dice_used if state is not None else 0
    return max((sheet.hit_dice or 0) - min(used, sheet.hit_dice or 0), 0)


def _amount(value: int) -> int:
    if not 1 <= value <= MAX_AMOUNT:
        raise PlayError("Enter a number from 1 to 999.")
    return value


def _require_hp(sheet: Sheet) -> int:
    if sheet.max_hp is None:
        raise PlayError("Maximum hit points are not set.")
    return sheet.max_hp


def _touch(state: CharacterPlayState) -> None:
    state.updated_at = utcnow()


def take_damage(character: Character, amount: int) -> str:
    sheet = sheet_of(character)
    _require_hp(sheet)
    amount = _amount(amount)
    state = state_of(character)
    hp = current_hp(sheet, state) or 0
    absorbed = min(state.temp_hp or 0, amount)
    state.temp_hp = (state.temp_hp or 0) - absorbed
    state.current_hp = max(hp - (amount - absorbed), 0)
    _touch(state)
    detail = f" ({absorbed} absorbed by temporary HP)" if absorbed else ""
    return f"Took {amount} damage{detail}: {state.current_hp} / {sheet.max_hp} HP."


def heal(character: Character, amount: int) -> str:
    sheet = sheet_of(character)
    maximum = _require_hp(sheet)
    amount = _amount(amount)
    state = state_of(character)
    state.current_hp = min((current_hp(sheet, state) or 0) + amount, maximum)
    _touch(state)
    return f"Healed {amount} HP: {state.current_hp} / {maximum} HP."


def set_temp_hp(character: Character, amount: int) -> str:
    sheet = sheet_of(character)
    _require_hp(sheet)
    if not 0 <= amount <= MAX_AMOUNT:
        raise PlayError("Enter a number from 0 to 999.")
    state = state_of(character)
    state.temp_hp = amount
    _touch(state)
    return f"Temporary HP: {amount}." if amount else "Temporary HP removed."


@dataclass
class RestReport:
    message: str
    rolls: list[dice.Roll] = field(default_factory=list)


def short_rest(
    character: Character,
    hit_dice_spent: int,
    rng: random.Random,
    regained: int | None = None,
) -> RestReport:
    """Spend Hit Dice and recover Short Rest resources.

    `regained` is the total the player rolled with physical dice;
    without it (DM area) the app rolls.
    """
    sheet = sheet_of(character)
    state = state_of(character)
    parts = []
    rolls = []
    if hit_dice_spent:
        if sheet.hit_dice is None or sheet.hit_die is None or sheet.max_hp is None:
            raise PlayError("Hit Dice are not set.")
        if not 0 < hit_dice_spent <= min(_hit_dice_left(sheet, state), MAX_HIT_DICE_SPENT):
            raise PlayError("Not enough Hit Dice left.")
        if regained is not None and not 0 <= regained <= MAX_AMOUNT:
            raise PlayError("Enter the Hit Points regained, from 0 to 999.")
        bonus = sheet.hit_die_bonus or 0
        healed = regained if regained is not None else 0
        for _ in range(0 if regained is not None else hit_dice_spent):
            result = dice.roll_expression(
                dice.parse(f"1d{sheet.hit_die}{dice.format_modifier(bonus)}"), rng
            )
            rolls.append(result)
            healed += max(result.total, 0)
        state.hit_dice_used = min(state.hit_dice_used + hit_dice_spent, sheet.hit_dice)
        state.current_hp = min((current_hp(sheet, state) or 0) + healed, sheet.max_hp)
        dice_word = "Die" if hit_dice_spent == 1 else "Dice"
        parts.append(f"{hit_dice_spent} Hit {dice_word} spent: {healed} HP regained")
    restored = []
    for pool in sheet.slots + sheet.resources:
        used = _used(state, pool)
        if pool.short_rest and used:
            _set_used(state, pool, used - pool.short_rest)
            restored.append(pool.name)
    if restored:
        parts.append("recovered: " + ", ".join(restored))
    _touch(state)
    detail = "; ".join(parts) if parts else "nothing to recover"
    return RestReport(f"Short Rest finished ({detail}).", rolls)


def long_rest(character: Character) -> RestReport:
    sheet = sheet_of(character)
    state = state_of(character)
    state.current_hp = None
    state.temp_hp = 0
    state.hit_dice_used = 0
    to_roll = []
    for pool in sheet.slots + sheet.resources:
        if not pool.long_rest:
            continue
        if pool.dawn_roll and _used(state, pool):
            # Players roll physical dice: the app never rolls the charges regained at dawn.
            to_roll.append(f"roll {pool.dawn_roll} for {pool.name} and restore that many")
            continue
        _set_used(state, pool, 0)
    _touch(state)
    hp = f": {sheet.max_hp} HP" if sheet.max_hp is not None else ""
    rolled = f" At dawn, {'; '.join(to_roll)}." if to_roll else ""
    return RestReport(f"Long Rest finished{hp}, spell slots and resources recovered.{rolled}")


def _pool(sheet: Sheet, key: str) -> Pool:
    pool = sheet.pool(key)
    if pool is None:
        raise PlayError("This resource is no longer in the dossier.")
    return pool


def spend(character: Character, key: str, amount: int = 1) -> str:
    pool = _pool(sheet_of(character), key)
    amount = _amount(amount)
    state = state_of(character)
    left = pool.total - _used(state, pool)
    if amount > left:
        if pool.consumable and not left:
            raise PlayError(f"No {display_name(pool.name)} left.")
        raise PlayError(f"Not enough {pool.name} left ({_left_text(pool, left)}).")
    _set_used(state, pool, _used(state, pool) + amount)
    _touch(state)
    return f"{pool.name}: {_left_text(pool, left - amount)}."


def restore(character: Character, key: str, amount: int = 1) -> str:
    pool = _pool(sheet_of(character), key)
    amount = _amount(amount)
    state = state_of(character)
    used = _used(state, pool)
    if used <= _least_used(pool):
        raise PlayError(f"{pool.name} is already full.")
    _set_used(state, pool, used - amount)
    _touch(state)
    return f"{pool.name}: {_left_text(pool, pool.total - _used(state, pool))}."


@dataclass(frozen=True)
class CastOption:
    value: str
    label: str


@dataclass(frozen=True)
class SpellInfo:
    level: int
    at_will: bool
    options: list[CastOption]


def spell_level(category: str | None) -> int | None:
    text = slug(category or "")
    if CANTRIP_RE.match(text):
        return 0
    match = SPELL_LEVEL_RE.match(text)
    return int(match.group(1)) if match else None


def _free_resource(sheet: Sheet, action: CharacterAction) -> Pool | None:
    name = base_slug(action.name)
    for pool in sheet.resources:
        text = slug(pool.name)
        for suffix in FREE_SUFFIXES:
            if text.endswith(suffix) and text[: -len(suffix)] == name:
                return pool
    return None


def spell_info(sheet: Sheet, action: CharacterAction) -> SpellInfo | None:
    level = spell_level(action.category)
    if not level:
        return None
    uses = slug(action.uses or "")
    if "a-volonte" in uses or "at-will" in uses:
        return SpellInfo(level, True, [])
    options = [
        CastOption(f"slot:{pool.key}", pool.label)
        for pool in sheet.slots
        if pool.level is not None and pool.level >= level
    ]
    free = _free_resource(sheet, action)
    if free is not None:
        options.append(CastOption(f"free:{free.key}", "Without a spell slot"))
    category = slug(action.category or "")
    if "rituel-uniquement" in category or "ritual-only" in category:
        options = []
    if "rituel" in category or "ritual" in category:
        options.append(CastOption("ritual", "As a Ritual"))
    return SpellInfo(level, False, options)


def linked_resource(sheet: Sheet, action: CharacterAction) -> Pool | None:
    if spell_level(action.category) is not None:
        return None
    name = base_slug(action.name)
    uses = slug(action.uses or "")
    for pool in sheet.resources:
        base = base_slug(pool.name)
        if base and (base == name or re.search(rf"(?:^|-){re.escape(base)}(?:-|$)", uses)):
            return pool
    return None


def cast(character: Character, action: CharacterAction, option: str) -> str:
    sheet = sheet_of(character)
    info = spell_info(sheet, action)
    if info is None or info.at_will:
        raise PlayError("This spell uses nothing.")
    if option not in {choice.value for choice in info.options}:
        raise PlayError("Choose a valid spell slot for this spell.")
    if option == "ritual":
        return f"{action.name} cast as a Ritual, no spell slot used."
    kind, key = option.split(":", 1)
    pool = _pool(sheet, key)
    state = state_of(character)
    left = pool.total - _used(state, pool)
    if left <= 0:
        if pool.is_slot:
            raise PlayError(f"No spell slot left ({pool.label}): {action.name} not cast.")
        raise PlayError(f"{pool.name} is used up: {action.name} not cast.")
    _set_used(state, pool, _used(state, pool) + 1)
    _touch(state)
    if kind == "free":
        return f"{action.name} cast without a Spell Slot ({pool.name}: {left - 1} / {pool.total})."
    slot = "Pact Magic Slot" if pool.pact else f"{pool.label} Spell Slot"
    return f"{action.name} cast — {slot} used ({left - 1} / {pool.total} left)."


@dataclass(frozen=True)
class PoolView:
    key: str
    name: str
    label: str
    total: int
    left: int
    recharge: str | None
    large: bool
    is_slot: bool = False
    consumable: bool = False

    @property
    def count_text(self) -> str:
        """A plain count for a stock of consumables, « 2 / 3 » for a pool that recharges."""
        return f"× {self.left}" if self.consumable else f"{self.left} / {self.total}"

    @property
    def full(self) -> bool:
        """Nothing to give back (a consumable can always grow)."""
        return not self.consumable and self.left >= self.total

    @property
    def pips(self) -> list[bool]:
        return [index < self.left for index in range(self.total)]


@dataclass(frozen=True)
class PlayView:
    character_id: int
    max_hp: int | None
    hp: int | None
    temp_hp: int
    hit_dice: int | None
    hit_die: int | None
    hit_dice_left: int
    slots: list[PoolView]
    resources: list[PoolView]
    static_resources: list[dict[str, Any]]
    hit_die_bonus: int = 0
    # 0066 (`heroics.py`): the token, the spell held with Concentration ('' = none), the Actions
    # tile it was cast from, and a Constitution Saving Throw still to answer
    heroic_inspiration: bool = False
    concentration: str = ""
    concentration_tile: str = ""
    concentration_dc: int | None = None

    @property
    def tracks_anything(self) -> bool:
        return bool(self.max_hp or self.slots or self.resources)

    @property
    def hp_percent(self) -> int:
        if not self.max_hp or self.hp is None:
            return 0
        return round(100 * self.hp / self.max_hp)

    @property
    def can_spend_hit_dice(self) -> bool:
        return bool(self.hit_die and self.hit_dice and self.max_hp)


def _pool_view(pool: Pool, state: CharacterPlayState | None) -> PoolView:
    return PoolView(
        pool.key,
        pool.name,
        pool.label if pool.is_slot else display_name(pool.name),
        pool.total,
        pool.total - _used(state, pool),
        pool.recharge,
        pool.is_large,
        pool.is_slot,
        pool.consumable,
    )


def play_view(character: Character) -> PlayView:
    sheet = sheet_of(character)
    state = character.play_state
    return PlayView(
        character.id,
        sheet.max_hp,
        current_hp(sheet, state),
        min(state.temp_hp, MAX_AMOUNT) if state is not None else 0,
        sheet.hit_dice,
        sheet.hit_die,
        _hit_dice_left(sheet, state),
        [_pool_view(pool, state) for pool in sheet.slots],
        [_pool_view(pool, state) for pool in sheet.resources],
        sheet.static_resources,
        sheet.hit_die_bonus or 0,
        bool(state and state.heroic_inspiration),
        state.concentration if state is not None else "",
        state.concentration_tile if state is not None else "",
        state.concentration_dc if state is not None else None,
    )
