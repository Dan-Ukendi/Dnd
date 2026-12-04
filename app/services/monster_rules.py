"""Rules read from the printed text of a 2024 Monster Manual stat block.

Pure functions, no database. The stored data keeps the text exactly as printed; everything here
is derived from it at import or render time and never written back into the text: attack rolls,
damage rolls, saving throws, limited uses in entry names, Spellcasting lines, Legendary Action
Uses. Dashes may be a hyphen, an en dash, an em dash or a minus sign: all are accepted.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from fractions import Fraction

DASHES = str.maketrans({"–": "-", "—": "-", "−": "-", "‑": "-"})

ABILITIES = ("Strength", "Dexterity", "Constitution", "Intelligence", "Wisdom", "Charisma")
ABILITY_KEYS = ("str", "dex", "con", "int", "wis", "cha")
ABILITY_ABBREVIATIONS = {key: key.upper() for key in ABILITY_KEYS}
ABILITY_NAMES = dict(zip(ABILITY_KEYS, ABILITIES, strict=True))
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
CREATURE_TYPES = (
    "Aberration",
    "Beast",
    "Celestial",
    "Construct",
    "Dragon",
    "Elemental",
    "Fey",
    "Fiend",
    "Giant",
    "Humanoid",
    "Monstrosity",
    "Ooze",
    "Plant",
    "Undead",
)
PLURAL_TYPES = {"Monstrosities": "Monstrosity", "Fey": "Fey", "Undead": "Undead"}
HABITATS = (
    "Any",
    "Arctic",
    "Coastal",
    "Desert",
    "Forest",
    "Grassland",
    "Hill",
    "Mountain",
    "Planar",
    "Swamp",
    "Underdark",
    "Underwater",
    "Urban",
)
SIZES = ("Tiny", "Small", "Medium", "Large", "Huge", "Gargantuan")
SPEED_MODES = ("Burrow", "Climb", "Fly", "Swim")
SECTIONS = (
    ("traits", "Traits"),
    ("actions", "Actions"),
    ("bonus_actions", "Bonus Actions"),
    ("reactions", "Reactions"),
    ("legendary_actions", "Legendary Actions"),
)

_ABILITY = "|".join(ABILITIES)
_DAMAGE_TYPE = "|".join(DAMAGE_TYPES)
_DICE = r"\d+d\d+(?:\s*[+-]\s*\d+)?"

TRAILING_PAREN_RE = re.compile(r"\s*\(([^()]*)\)\s*$")
DAY_RE = re.compile(r"^(\d+)/Day(?:,?\s*or\s+(\d+)/Day\s+in\s+Lair)?$", re.I)
RECHARGE_RE = re.compile(r"^Recharge\s+(\d)(?:\s*-\s*(\d))?$", re.I)
REST_RE = re.compile(r"^Recharge\s+after\s+a\s+(Short\s+or\s+Long|Long)\s+Rest$", re.I)

ATTACK_RE = re.compile(r"\b(Melee or Ranged|Melee|Ranged) Attack Roll:\s*([+-]\s?\d+)")
SAVE_RE = re.compile(
    rf"\b({_ABILITY})(?:\s+or\s+({_ABILITY}))?\s+Saving Throw:\s*DC\s*(\d+)",
)
INLINE_SAVE_RE = re.compile(
    rf"\bDC\s*(\d+)\s+({_ABILITY})(?:\s+or\s+({_ABILITY}))?\s+saving throw",
)
SPELL_DC_RE = re.compile(r"\bspell save DC\s*(\d+)", re.I)
SPELL_ATTACK_RE = re.compile(r"([+-]\d+)\s+to hit with spell attacks", re.I)
SPELL_ABILITY_RE = re.compile(rf"\busing ({_ABILITY}) as the spellcasting", re.I)
AVERAGE_DICE_RE = re.compile(rf"\b(\d+)\s*\(({_DICE})\)")
DAMAGE_RE = re.compile(rf"\b(\d+)\s*\(({_DICE})\)\s+({_DAMAGE_TYPE}) damage")
FLAT_DAMAGE_RE = re.compile(rf"(?<![\d(])\b(\d+)\s+({_DAMAGE_TYPE}) damage")
BARE_DICE_RE = re.compile(rf"(?<![\w(])({_DICE})(?![\w])")
SPELL_LINE_RE = re.compile(r"^(At Will|(\d+)/Day(?: Each)?)(?:\s*\(([^)]*)\))?:\s*(.+)$", re.I)
LEGENDARY_RE = re.compile(r"Legendary Action Uses:\s*(\d+)(?:\s*\((\d+)\s+in\s+Lair\))?", re.I)
SLUG_RE = re.compile(r"[^a-z0-9]+")


def normalize(text: str | None) -> str:
    """The text with every dash as an ASCII hyphen (same length: spans stay valid)."""
    return (text or "").translate(DASHES)


def slug(value: str) -> str:
    return SLUG_RE.sub("-", normalize(value).lower()).strip("-")


def dice_expression(text: str) -> str:
    """`1d8 + 3` -> `1d8+3` (the form `/des` and the dice buttons use)."""
    return re.sub(r"\s+", "", normalize(text))


def signed(value: int) -> str:
    return f"+{value}" if value >= 0 else f"-{-value}"


def _signed_int(text: str) -> int:
    return int(re.sub(r"\s+", "", normalize(text)))


def cr_value(cr: str) -> float:
    """`"1/4"` -> 0.25; raises ValueError on anything else than a number or a fraction."""
    text = normalize(str(cr)).strip()
    if not re.fullmatch(r"\d+(?:/\d+)?", text):
        raise ValueError(f"invalid Challenge Rating '{cr}'")
    return float(Fraction(text))


def split_top_level(text: str, separator: str = ",") -> list[str]:
    """Split on `separator` outside parentheses."""
    parts: list[str] = []
    depth = 0
    current = []
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        if char == separator and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    parts.append("".join(current).strip())
    return [part for part in parts if part]


def creature_types(text: str) -> list[str]:
    """Base creature types of a type line: `Fiend (Demon)` -> [Fiend];
    `Swarm of Tiny Monstrosities` -> [Monstrosity]; `Celestial or Fiend (Titan)` -> both."""
    bare = re.sub(r"\([^)]*\)", " ", text or "")
    found: list[str] = []
    for word in re.findall(r"[A-Za-z]+", bare):
        name = PLURAL_TYPES.get(word) or (word[:-1] if word.endswith("s") else word)
        if name in CREATURE_TYPES and name not in found:
            found.append(name)
    return found


def habitats(text: str) -> list[str]:
    """Habitat names without their parenthesis: `Planar (Abyss), Underdark` -> [Planar,
    Underdark]. A piece holding several known names without a comma is split on them."""
    bare = re.sub(r"\([^)]*\)", " ", text or "")
    found: list[str] = []
    for piece in bare.split(","):
        name = " ".join(piece.split())
        if not name:
            continue
        known = [word for word in name.split() if word in HABITATS]
        names = known if known and len(known) > 1 else [name]
        for item in names:
            if item not in found:
                found.append(item)
    return found


def sizes(text: str) -> list[str]:
    """Sizes of a size line, smallest first: `Medium or Small` -> [Small, Medium]."""
    words = {word.capitalize() for word in re.findall(r"[A-Za-z]+", text or "")}
    return [size for size in SIZES if size in words]


def speed_modes(text: str) -> list[str]:
    """Special movement of a Speed line: `30 ft., Fly 60 ft. (hover)` -> [Fly]."""
    words = {word.capitalize() for word in re.findall(r"[A-Za-z]+", text or "")}
    return [mode for mode in SPEED_MODES if mode in words]


def is_legendary(data: dict) -> bool:
    return bool(data.get("legendary_actions")) or bool(
        str(data.get("legendary_intro") or "").strip()
    )


def is_spellcaster(data: dict) -> bool:
    """True when an entry of the stat block is named Spellcasting (any limit in parentheses)."""
    return any(
        isinstance(item, dict)
        and str(item.get("name", "")).strip().lower().startswith("spellcasting")
        for section, _ in SECTIONS
        for item in data.get(section) or []
    )


def fold(text: str | None) -> str:
    """Lowercase text without accents, with single spaces: the form names are searched in."""
    plain = unicodedata.normalize("NFKD", normalize(text))
    return " ".join(
        "".join(char for char in plain if not unicodedata.combining(char)).lower().split()
    )


def search_text(name: str, entry: str, creature_type: str) -> str:
    """Folded name, entry and type line, one per line (the name always first)."""
    return "\n".join(fold(part) for part in (name, entry, creature_type))


@dataclass(frozen=True)
class Limit:
    """A limited use printed in an entry name.

    kind `day` (N/Day, optionally M/Day in Lair), `recharge` (Recharge X-Y: d6 at the start of
    the monster's turn), `rest` (Recharge after a Short or Long Rest)."""

    kind: str
    text: str
    uses: int = 1
    lair_uses: int | None = None
    recharge_min: int | None = None
    rest: str = ""

    def total(self, *, in_lair: bool = False) -> int:
        if in_lair and self.lair_uses is not None:
            return self.lair_uses
        return self.uses

    @property
    def recharge_range(self) -> str:
        if self.recharge_min is None:
            return ""
        return "6" if self.recharge_min == 6 else f"{self.recharge_min}-6"


def parse_limit(text: str) -> Limit | None:
    value = " ".join(normalize(text).split())
    match = DAY_RE.match(value)
    if match:
        lair = int(match.group(2)) if match.group(2) else None
        return Limit("day", text, uses=int(match.group(1)), lair_uses=lair)
    match = RECHARGE_RE.match(value)
    if match:
        low = int(match.group(1))
        high = int(match.group(2) or low)
        if 1 <= low <= high == 6:
            return Limit("recharge", text, recharge_min=low)
        return None
    match = REST_RE.match(value)
    if match:
        rest = "Short or Long Rest" if "short" in match.group(1).lower() else "Long Rest"
        return Limit("rest", text, rest=rest)
    return None


@dataclass(frozen=True)
class EntryName:
    printed: str
    base: str
    limit: Limit | None = None
    notes: tuple[str, ...] = ()


def parse_name(name: str) -> EntryName:
    """`Fire Breath (Recharge 5-6)` -> base `Fire Breath` + a recharge limit. Other
    parentheses (`Bear or Hybrid Form Only`, `Requires Soul Tome`) are kept as notes."""
    base = (name or "").strip()
    limit: Limit | None = None
    notes: list[str] = []
    while True:
        match = TRAILING_PAREN_RE.search(base)
        if match is None or match.start() == 0:
            break
        for part in reversed([part.strip() for part in match.group(1).split(";")]):
            parsed = parse_limit(part) if limit is None else None
            if parsed is not None:
                limit = parsed
            elif part:
                notes.insert(0, part)
        base = base[: match.start()].rstrip()
    return EntryName(name, base, limit, tuple(notes))


@dataclass(frozen=True)
class Attack:
    kind: str
    bonus: int

    @property
    def label(self) -> str:
        return f"{self.kind} Attack Roll"

    @property
    def bonus_text(self) -> str:
        return signed(self.bonus)


@dataclass(frozen=True)
class Save:
    abilities: tuple[str, ...]
    dc: int

    @property
    def label(self) -> str:
        names = " or ".join(self.abilities)
        return f"{names} Saving Throw DC {self.dc}"

    @property
    def short(self) -> str:
        keys = {name: key for key, name in ABILITY_NAMES.items()}
        return " or ".join(keys[name].upper() for name in self.abilities) + f" DC {self.dc}"


@dataclass(frozen=True)
class Damage:
    average: int
    dice: str
    type: str

    @property
    def expression(self) -> str:
        return dice_expression(self.dice) if self.dice else ""

    @property
    def text(self) -> str:
        if self.dice:
            return f"{self.average} ({self.dice}) {self.type}"
        return f"{self.average} {self.type}"


@dataclass(frozen=True)
class Spell:
    printed: str
    base: str


@dataclass(frozen=True)
class SpellGroup:
    label: str
    per_day: int | None
    note: str
    spells: tuple[Spell, ...]

    @property
    def at_will(self) -> bool:
        return self.per_day is None


@dataclass(frozen=True)
class Spellcasting:
    ability: str
    save_dc: int | None
    attack_bonus: int | None
    groups: tuple[SpellGroup, ...]

    @property
    def attack_text(self) -> str:
        return signed(self.attack_bonus) if self.attack_bonus is not None else ""


def parse_attacks(text: str) -> list[Attack]:
    source = normalize(text)
    return [Attack(m.group(1), _signed_int(m.group(2))) for m in ATTACK_RE.finditer(source)]


def parse_saves(text: str) -> list[Save]:
    source = normalize(text)
    found: list[tuple[int, Save]] = []
    for match in SAVE_RE.finditer(source):
        names = tuple(name for name in (match.group(1), match.group(2)) if name)
        found.append((match.start(), Save(names, int(match.group(3)))))
    for match in INLINE_SAVE_RE.finditer(source):
        names = tuple(name for name in (match.group(2), match.group(3)) if name)
        found.append((match.start(), Save(names, int(match.group(1)))))
    saves: list[Save] = []
    for _, save in sorted(found, key=lambda item: item[0]):
        if save not in saves:
            saves.append(save)
    return saves


def parse_damage(text: str) -> list[Damage]:
    source = normalize(text)
    found: list[tuple[int, Damage]] = []
    taken: list[tuple[int, int]] = []
    for match in DAMAGE_RE.finditer(source):
        found.append((match.start(), Damage(int(match.group(1)), match.group(2), match.group(3))))
        taken.append(match.span())
    for match in FLAT_DAMAGE_RE.finditer(source):
        if any(start <= match.start() < end for start, end in taken):
            continue
        found.append((match.start(), Damage(int(match.group(1)), "", match.group(2))))
    return [damage for _, damage in sorted(found, key=lambda item: item[0])]


def parse_spellcasting(text: str) -> Spellcasting | None:
    """The spell lists of a Spellcasting entry (`At Will:`, `1/Day Each:`, `2/Day:`)."""
    lines = normalize(text).split("\n")
    groups: list[SpellGroup] = []
    for line in lines[1:]:
        match = SPELL_LINE_RE.match(line.strip())
        if match is None:
            continue
        per_day = int(match.group(2)) if match.group(2) else None
        spells = tuple(
            Spell(item, TRAILING_PAREN_RE.sub("", item).strip())
            for item in split_top_level(match.group(4).rstrip(". "))
        )
        label = match.group(1)
        groups.append(SpellGroup(label, per_day, match.group(3) or "", spells))
    head = lines[0]
    dc = SPELL_DC_RE.search(head)
    attack = SPELL_ATTACK_RE.search(head)
    ability = SPELL_ABILITY_RE.search(head)
    if not groups and dc is None and attack is None:
        return None
    return Spellcasting(
        ability.group(1).capitalize() if ability else "",
        int(dc.group(1)) if dc else None,
        int(attack.group(1)) if attack else None,
        tuple(groups),
    )


@dataclass(frozen=True)
class Legendary:
    uses: int
    lair_uses: int | None

    def total(self, *, in_lair: bool = False) -> int:
        if in_lair and self.lair_uses is not None:
            return self.lair_uses
        return self.uses


def parse_legendary(intro: str) -> Legendary | None:
    match = LEGENDARY_RE.search(normalize(intro))
    if match is None:
        return None
    return Legendary(int(match.group(1)), int(match.group(2)) if match.group(2) else None)


@dataclass(frozen=True)
class Segment:
    """A piece of printed text; `roll` is set when the piece is a dice button."""

    text: str
    roll: str = ""
    kind: str = ""


def segments(text: str) -> list[Segment]:
    """The printed text cut into plain pieces and roll pieces: the attack bonus after
    `Attack Roll:` and `+N to hit` (d20 attack), `N (XdY + Z)` and bare `XdY` (dice)."""
    source = normalize(text)
    spans: list[tuple[int, int, str, str]] = []

    def free(start: int, end: int) -> bool:
        return all(end <= taken_start or start >= taken_end for taken_start, taken_end, *_ in spans)

    for match in ATTACK_RE.finditer(source):
        start, end = match.span(2)
        spans.append((start, end, re.sub(r"\s+", "", match.group(2)), "attack"))
    for match in re.finditer(r"([+-]\d+)(?=\s+to hit\b)", source):
        if free(*match.span(1)):
            spans.append((*match.span(1), match.group(1), "attack"))
    for match in AVERAGE_DICE_RE.finditer(source):
        if free(*match.span()):
            spans.append((*match.span(), dice_expression(match.group(2)), "damage"))
    for match in BARE_DICE_RE.finditer(source):
        if free(*match.span(1)):
            spans.append((*match.span(1), dice_expression(match.group(1)), "damage"))
    spans.sort()
    pieces: list[Segment] = []
    position = 0
    original = text or ""
    for start, end, roll, kind in spans:
        if start > position:
            pieces.append(Segment(original[position:start]))
        pieces.append(Segment(original[start:end], roll, kind))
        position = end
    if position < len(original):
        pieces.append(Segment(original[position:]))
    return pieces


@dataclass(frozen=True)
class EntryRules:
    section: str
    name: EntryName
    text: str
    attacks: tuple[Attack, ...] = ()
    saves: tuple[Save, ...] = ()
    damage: tuple[Damage, ...] = ()
    spellcasting: Spellcasting | None = None
    paragraphs: tuple[tuple[Segment, ...], ...] = field(default=())

    @property
    def damage_rolls(self) -> list[str]:
        """Dice of the damage, for the doubled-dice follow-up of a Critical Hit."""
        rolls = []
        for damage in self.damage:
            if damage.expression and damage.expression not in rolls:
                rolls.append(damage.expression)
        return rolls


def parse_entry(section: str, name: str, text: str) -> EntryRules:
    return EntryRules(
        section=section,
        name=parse_name(name),
        text=text or "",
        attacks=tuple(parse_attacks(text)),
        saves=tuple(parse_saves(text)),
        damage=tuple(parse_damage(text)),
        spellcasting=parse_spellcasting(text),
        paragraphs=tuple(tuple(segments(part)) for part in (text or "").split("\n")),
    )


@dataclass(frozen=True)
class Pool:
    """Something an encounter tracks for one monster instance.

    kind `day` (N/Day uses), `spell` (one spell of an N/Day line), `recharge` (one use, comes
    back on a d6), `rest` (one use, comes back after a rest), `legendary` (Legendary Action
    Uses, back at the start of the monster's turn)."""

    key: str
    label: str
    kind: str
    uses: int
    lair_uses: int | None = None
    recharge_min: int | None = None
    section: str = ""
    entry: str = ""

    def total(self, *, in_lair: bool = False) -> int:
        if in_lair and self.lair_uses is not None:
            return self.lair_uses
        return self.uses


def _unique(key: str, taken: set[str]) -> str:
    candidate, number = key, 2
    while candidate in taken:
        candidate = f"{key}-{number}"
        number += 1
    taken.add(candidate)
    return candidate


def entries_of(data: dict) -> dict[str, list[EntryRules]]:
    return {
        section: [
            parse_entry(section, str(item.get("name", "")), str(item.get("text", "")))
            for item in data.get(section) or []
            if isinstance(item, dict)
        ]
        for section, _ in SECTIONS
    }


def pools_of(data: dict) -> list[Pool]:
    """Every counter of a stat block, in printed order (Legendary Action Uses last)."""
    taken: set[str] = set()
    pools: list[Pool] = []
    for section, entries in entries_of(data).items():
        for entry in entries:
            entry_key = f"{section}.{slug(entry.name.base) or 'entry'}"
            limit = entry.name.limit
            if limit is not None:
                pools.append(
                    Pool(
                        key=_unique(entry_key, taken),
                        label=entry.name.base,
                        kind=limit.kind,
                        uses=limit.uses,
                        lair_uses=limit.lair_uses,
                        recharge_min=limit.recharge_min,
                        section=section,
                        entry=entry.name.printed,
                    )
                )
            if entry.spellcasting is None:
                continue
            for group in entry.spellcasting.groups:
                if group.per_day is None:
                    continue
                for spell in group.spells:
                    pools.append(
                        Pool(
                            key=_unique(f"{entry_key}.{slug(spell.base)}", taken),
                            label=spell.base,
                            kind="spell",
                            uses=group.per_day,
                            section=section,
                            entry=entry.name.printed,
                        )
                    )
    legendary = parse_legendary(str(data.get("legendary_intro") or ""))
    if legendary is not None:
        pools.append(
            Pool(
                key=_unique("legendary", taken),
                label="Legendary Action Uses",
                kind="legendary",
                uses=legendary.uses,
                lair_uses=legendary.lair_uses,
                section="legendary_actions",
            )
        )
    return pools


def has_lair_values(data: dict) -> bool:
    return any(pool.lair_uses is not None for pool in pools_of(data)) or bool(data.get("xp_lair"))


SKILL_RE = re.compile(r"^(.*?)\s*([+-]\s?\d+)$")


def parse_skills(text: str) -> list[tuple[str, int]]:
    """`Perception +6, Stealth +7` -> [(Perception, 6), (Stealth, 7)]."""
    skills = []
    for part in split_top_level(normalize(text)):
        match = SKILL_RE.match(part)
        if match:
            skills.append((match.group(1).strip(), _signed_int(match.group(2))))
    return skills
