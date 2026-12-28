"""What happens on the road: the DM's tables, the fallback chance and Monster Manual draws.

Table choice (spec 4.5): the first campaign table whose `regions` hold the leg's region or one of
its ancestors and whose `terrains` hold the leg's terrain; then a table with no region for that
terrain; else the fallback die of the journey. The draw (spec 4.6) spends the DMG budget of
`monsters.difficulty.budget` (the one owner of the XP table).
"""

import random
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Monster, Place
from app.services import dice
from app.services.monsters import difficulty
from app.services.monsters.monsters import MAX_COPIES
from app.services.travel.travel_data import RoadTable, TravelData

PLANAR = "Planar"
ANY = "Any"


def ancestors(db: Session, place_id: int | None) -> list[str]:
    """Keys of the place and of every place above it."""
    keys: list[str] = []
    seen: set[int] = set()
    while place_id is not None and place_id not in seen:
        seen.add(place_id)
        place = db.get(Place, place_id)
        if place is None:
            break
        keys.append(place.key)
        place_id = place.parent_id
    return keys


def choose_table(data: TravelData, terrain: str, region_keys: list[str]) -> RoadTable | None:
    for table in data.tables:
        if terrain in table.terrains and set(table.regions) & set(region_keys):
            return table
    for table in data.tables:
        if terrain in table.terrains and not table.regions:
            return table
    return None


@dataclass(frozen=True)
class Rolled:
    die: str
    faces: list[int]
    total: int


def roll(expression: str, rng: random.Random) -> Rolled:
    result = dice.roll_expression(dice.parse(expression), rng, kind="free")
    return Rolled(result.expression, [die.value for die in result.dice], result.total)


def roll_entry(
    table: RoadTable, rng: random.Random, used: set[str], tries: int = 20
) -> tuple[Rolled, dict[str, Any]]:
    """Roll the table's die; an entry marked `once` already used is rolled again."""
    rolled = roll(table.die, rng)
    for _ in range(tries):
        entry = next(
            (e for e in table.entries if e["range"][0] <= rolled.total <= e["range"][1]),
            {"kind": "nothing"},
        )
        if not entry.get("once") or entry_id(table, entry) not in used:
            return rolled, entry
        rolled = roll(table.die, rng)
    return rolled, {"kind": "nothing"}


def entry_id(table: RoadTable, entry: dict[str, Any]) -> str:
    span = entry.get("range") or [0, 0]
    return f"{table.key}:{span[0]}-{span[1]}"


@dataclass
class Draw:
    groups: list[dict[str, Any]] = field(default_factory=list)
    budget: int = 0
    difficulty: str = "low"
    habitats: list[str] = field(default_factory=list)
    message: str = ""

    @property
    def spent(self) -> int:
        return sum(group["xp"] * group["count"] for group in self.groups)

    def as_data(self) -> dict[str, Any]:
        return {
            "groups": self.groups,
            "budget": self.budget,
            "spent": self.spent,
            "difficulty": self.difficulty,
            "habitats": self.habitats,
            "message": self.message,
        }


def group_of(monster: Monster, count: int) -> dict[str, Any]:
    return {
        "monster_key": monster.key,
        "name": monster.name,
        "count": count,
        "xp": monster.xp,
        "cr": monster.cr,
    }


def draw(
    db: Session,
    rng: random.Random,
    *,
    habitats: list[str],
    levels: list[int],
    level: str = "low",
    types: list[str] | None = None,
    include_any: bool = False,
    max_cr: float | None = None,
    exclude_above_level: bool = True,
    exclude_legendary: bool = True,
    per_character: int = 2,
) -> Draw:
    """One stat block drawn on the DMG budget: candidates of the habitats (and types), XP above 0
    and within the budget, CR at most the highest character level (unless `max_cr`), not
    Legendary; one picked uniformly; count = budget // XP, at most `per_character` per character
    and MAX_COPIES, at least 1."""
    wanted = list(dict.fromkeys(habitats))  # « Planar » only when named (never a terrain's)
    if include_any and ANY not in wanted:
        wanted.append(ANY)
    budget = difficulty.budget(levels, level)
    result = Draw(budget=budget, difficulty=level, habitats=wanted)
    if not levels:
        result.message = "No character level in the party: no budget to draw on."
        return result
    query = select(Monster).where(
        or_(*(Monster.habitats.contains([name]) for name in wanted)),
        Monster.xp > 0,
        Monster.xp <= budget,
    )
    if types:
        query = query.where(or_(*(Monster.creature_types.contains([name]) for name in types)))
    top = max_cr if max_cr is not None else (max(levels) if exclude_above_level else None)
    if top is not None:
        query = query.where(Monster.cr_value <= top)
    if exclude_legendary:
        query = query.where(Monster.is_legendary.is_(False))
    candidates = list(db.scalars(query.order_by(Monster.key)))
    if not candidates:
        names = ", ".join(wanted) or "no habitat"
        result.message = f"No Monster Manual creature fits ({names}, {budget:,} XP)."
        return result
    monster = rng.choice(candidates)
    count = min(budget // monster.xp, per_character * len(levels), MAX_COPIES)
    result.groups.append(group_of(monster, max(count, 1)))
    return result
