"""Encounter difficulty (DMG 2024): the XP budget of the party and where an encounter stands.

ONE owner of the budget: the encounter page (`/mj/rencontres/{id}`) and the travel system's
Monster Manual draws both call `budget` / `assess`. The table below is a short numeric table of
game mechanics, kept in code so that production (which has no `source/` folder) has it; its
values are those of `source/rules/dmg-2024-base-de-donnees-app-mj.md:2924-2947` (« XP Budget per
Character »), also transcribed in `source/rules/travel/encounters.toml` [xp_budget]. The printed
checks of dmg:2949 are unit tests. The warnings are short app sentences built on the DMG advice of
dmg:2075-2082 and dmg:200-201; no book prose lives here.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Character, Encounter, Role, User
from app.services.characters import level_up
from app.services.monsters import monster_rules, monsters

DIFFICULTIES = ("low", "moderate", "high")
DIFFICULTY_LABELS = {"low": "Low", "moderate": "Moderate", "high": "High"}

# party level: (low, moderate, high) XP per character. dmg:2924-2947.
XP_BUDGET: dict[int, tuple[int, int, int]] = {
    1: (50, 75, 100),
    2: (100, 150, 200),
    3: (150, 225, 400),
    4: (250, 375, 500),
    5: (500, 750, 1100),
    6: (600, 1000, 1400),
    7: (750, 1300, 1700),
    8: (1000, 1700, 2100),
    9: (1300, 2000, 2600),
    10: (1600, 2300, 3100),
    11: (1900, 2900, 4100),
    12: (2200, 3700, 4700),
    13: (2600, 4200, 5400),
    14: (2900, 4900, 6200),
    15: (3300, 5400, 7800),
    16: (3800, 6100, 9800),
    17: (4500, 7200, 11700),
    18: (5000, 8700, 14200),
    19: (5500, 10700, 17200),
    20: (6400, 13200, 22000),
}
MAX_PER_CHARACTER = 2  # dmg:2079: more than 2 creatures per character -> fragile ones
MAX_STAT_BLOCKS = 3  # dmg:200-201: 2 or 3 different stat blocks at most
SESSION_ABSENT = "party_absent"  # session key: character ids the DM unticked


def per_character(level: int, difficulty: str) -> int:
    """The table value for one character of `level` (clamped to 1-20)."""
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"unknown difficulty '{difficulty}'")
    row = XP_BUDGET[min(max(int(level), 1), 20)]
    return row[DIFFICULTIES.index(difficulty)]


def budget(levels: Iterable[int], difficulty: str) -> int:
    """XP budget of a party: the table value times the number of characters (dmg:2075); with
    mixed levels, the sum of each character's value (equal to it when all share a level)."""
    return sum(per_character(level, difficulty) for level in levels)


@dataclass(frozen=True)
class Member:
    character_id: int
    name: str
    level: int | None
    present: bool = True


def character_level(character: Character) -> int | None:
    """The level the Level Up feature reads (`sheet.class_level`, « Warlock 3 (Fiend) » -> 3)."""
    return level_up.file_level(character)


def party(db: Session, absent: Iterable[int] = ()) -> list[Member]:
    """The played characters of the active players (guests included), the DM's absent ones
    unticked."""
    missing = set(absent)
    rows = db.scalars(
        select(Character)
        .join(User, Character.player_id == User.id)
        .where(User.is_active.is_(True), User.role == Role.PLAYER)
        .options(selectinload(Character.profile))
        .order_by(Character.name)
    )
    return [Member(row.id, row.name, character_level(row), row.id not in missing) for row in rows]


@dataclass(frozen=True)
class Creature:
    name: str
    xp: int
    cr: str
    count: int = 1

    @property
    def cr_value(self) -> float | None:
        try:
            return monster_rules.cr_value(self.cr.split("(")[0].strip())
        except ValueError:
            return None


@dataclass(frozen=True)
class Band:
    key: str
    label: str
    xp: int


@dataclass(frozen=True)
class Readout:
    members: list[Member]
    levels: list[int]
    bands: list[Band]
    total_xp: int
    creatures: int
    standing: str  # "" (nothing to rate), low, moderate, high, above
    warnings: list[str] = field(default_factory=list)

    @property
    def party_level(self) -> int | None:
        return max(self.levels) if self.levels else None

    @property
    def present(self) -> list[Member]:
        return [member for member in self.members if member.present]

    @property
    def standing_label(self) -> str:
        if not self.levels:
            return "No present character with a level"
        if not self.creatures:
            return "No creature yet"
        if self.standing == "above":
            return "Above the High budget"
        return f"Within the {DIFFICULTY_LABELS[self.standing]} budget"


def _cr_label(value: float) -> str:
    return {0.125: "1/8", 0.25: "1/4", 0.5: "1/2"}.get(value, f"{value:g}")


def assess(members: list[Member], creatures: list[Creature]) -> Readout:
    """Budgets of the present characters and where the creatures' total XP stands."""
    levels = [member.level for member in members if member.present and member.level]
    bands = [Band(key, DIFFICULTY_LABELS[key], budget(levels, key)) for key in DIFFICULTIES]
    total = sum(creature.xp * creature.count for creature in creatures)
    count = sum(creature.count for creature in creatures)
    standing = ""
    if levels and count:
        standing = next((band.key for band in bands if total <= band.xp), "above")
    warnings: list[str] = []
    unknown = [m.name for m in members if m.present and not m.level]
    if unknown:
        warnings.append(f"No level found for {', '.join(unknown)}: not counted in the budget.")
    if levels:
        top = max(levels)
        seen: set[str] = set()
        for creature in creatures:
            value = creature.cr_value
            if value is not None and value > top and creature.name not in seen:
                seen.add(creature.name)
                warnings.append(
                    f"{creature.name}: CR {_cr_label(value)} is above the party level "
                    f"(level {top}): it can drop a character with a single action."
                )
        if count > MAX_PER_CHARACTER * len(levels):
            warnings.append(
                f"{count} creatures for {len(levels)} characters, more than "
                f"{MAX_PER_CHARACTER} per character: include fragile creatures that go down "
                "fast (stricter at levels 1 and 2)."
            )
        if standing == "above":
            warnings.append(
                f"The total of {total:,} XP is above the High budget of {bands[-1].xp:,} XP."
            )
    zero = sorted({c.name for c in creatures if c.xp == 0 and c.cr_value == 0})
    for name in zero:
        warnings.append(f"{name}: CR 0 worth 0 XP has limited use; a swarm suits better.")
    blocks = len({creature.name for creature in creatures})
    if blocks > MAX_STAT_BLOCKS:
        warnings.append(f"{blocks} different stat blocks: 2 or 3 at most are advised.")
    return Readout(members, levels, bands, total, count, standing, warnings)


def encounter_creatures(encounter: Encounter) -> list[Creature]:
    """The creatures of an encounter, one entry per instance (defeated ones included: the
    budget is about the encounter as built)."""
    creatures = []
    for instance in encounter.instances:
        source = monsters.source_of(instance)
        creatures.append(Creature(source.name, source.xp, source.cr or ""))
    return creatures


def encounter_readout(db: Session, encounter: Encounter, absent: Iterable[int]) -> Readout:
    return assess(party(db, absent), encounter_creatures(encounter))


def absent_ids(session: dict) -> list[int]:
    return [int(value) for value in session.get(SESSION_ABSENT) or [] if str(value).isdigit()]


def set_present(session: dict, members: list[Member], present: Iterable[int]) -> None:
    """Remember who the DM unticked (shared by every encounter page and journey form)."""
    ticked = set(present)
    session[SESSION_ABSENT] = [m.character_id for m in members if m.character_id not in ticked]
