"""Pure travel arithmetic (no database, no dice): pace, distance, DCs, Exhaustion, supplies.

Numbers the imported files give (miles per hour, terrain DCs, weather bands, needs by size) are
passed in from `travel_data`; the few mechanics below that the files only state in words live here
with their source line (dmg = source/rules/dmg-2024-base-de-donnees-app-mj.md, phb =
source/rules/PHB-2024-extraction-complete.md). Design choices of the spec carry « design ».
"""

from dataclasses import dataclass

from app.services.travel.travel_data import Pace, Terrain, Vessel

FORCED_MARCH_BASE_DC = 10  # dmg:1986: DC 10 + (hours marched - 8)
AUTO_SUCCESS_DC = 5  # dmg:2802: a DC 5 task is granted without a roll
ALTITUDE_FACTOR = 2  # dmg:2024: at 10,000 ft or more each hour of travel counts as two
EXHAUSTION_D20 = 2  # phb:13220-13223: -2 x level on every D20 Test
EXHAUSTION_SPEED_FT = 5  # phb:13220-13223: Speed -5 ft x level
MALNUTRITION_DC = 10  # phb:12940-12942: Constitution save DC 10
STARVATION_DAYS = 5  # phb:13309-13311: 1 Exhaustion on the 5th day without food, then daily
NAVIGATION_DELAY_DIE = "1d6"  # dmg:1988: failure lengthens the stage by 1d6 x 10 %
NAVIGATION_DELAY_STEP = 10
SNOW_AT_F = 32  # design: snow rather than rain at 32 degrees F or colder
SLOW_SPEED_FT = 15  # design (O11): half of a normal Speed of 30 ft
ARCTIC_GEAR_TERRAIN = "arctic"  # dmg:2827: Fast needs appropriate equipment (O12)
PACE_CHECK_SKILLS = ("Perception", "Survival")  # phb:733-737


def step_up(order: tuple[str, ...], pace: str) -> str:
    index = order.index(pace)
    return order[min(index + 1, len(order) - 1)]


def slowest(order: tuple[str, ...], *paces: str) -> str:
    return min(paces, key=order.index)


def speed_with_exhaustion(speed_ft: int, exhaustion: int) -> int:
    return speed_ft - EXHAUSTION_SPEED_FT * exhaustion


def max_pace(
    order: tuple[str, ...],
    terrain: Terrain,
    *,
    road: bool = False,
    slowest_speed_ft: int | None = None,
    all_flying: bool = False,
    gear: bool = False,
    slow_at_ft: int = SLOW_SPEED_FT,
) -> str:
    """dmg:1985: the terrain's maximum pace, one step up on a good road, slow when the slowest
    traveller's Speed is half a normal Speed or less, fast when everyone flies. A « special »
    terrain (Waterborne) without a vessel is read as Normal."""
    if all_flying:
        return order[-1]
    pace = terrain.max_pace if terrain.max_pace in order else "normal"
    if terrain.key == ARCTIC_GEAR_TERRAIN and not gear and pace == order[-1]:
        pace = order[-2]
    if road:
        pace = step_up(order, pace)
    if slowest_speed_ft is not None and slowest_speed_ft <= slow_at_ft:
        pace = order[0]
    return pace


@dataclass(frozen=True)
class Speed:
    mph: float
    reason: str  # what changed the pace's miles per hour, for the step text


def miles_per_hour(
    pace: Pace,
    *,
    vessel: Vessel | None = None,
    headwind: bool = False,
    headwind_divisor: float = 2,
    downstream: bool = False,
    downstream_mph: float = 0,
    altitude_high: bool = False,
    override: float | None = None,
) -> Speed:
    reasons: list[str] = []
    if override is not None and override > 0:
        mph = override
        reasons.append("speed set by the DM")
    elif vessel is not None:
        mph = vessel.mph
        reasons.append(f"{vessel.name} speed")
        if headwind:
            mph /= headwind_divisor
            reasons.append("strong headwind")
        if downstream and vessel.inland_only:
            mph += downstream_mph
            reasons.append("downstream")
    else:
        mph = pace.mph
    if altitude_high:
        mph /= ALTITUDE_FACTOR
        reasons.append("high altitude: each hour counts double")
    return Speed(mph, ", ".join(reasons))


def miles_between(mph: float, start: float, end: float, *, burst: int = 1) -> float:
    """Miles covered from hour `start` to hour `end` of the march; with a mounted burst the first
    hour goes `burst` times as far (phb:327)."""
    if end <= start:
        return 0.0
    fast = max(0.0, min(end, 1.0) - min(start, 1.0)) if burst > 1 else 0.0
    return mph * (end - start) + mph * (burst - 1) * fast


def hours_to_cover(mph: float, start: float, miles: float, *, burst: int = 1) -> float:
    """Hours of march from hour `start` needed to cover `miles`."""
    if miles <= 0:
        return 0.0
    if mph <= 0:
        return float("inf")
    if burst > 1 and start < 1:
        fast_miles = mph * burst * (1 - start)
        if miles <= fast_miles:
            return miles / (mph * burst)
        return (1 - start) + (miles - fast_miles) / mph
    return miles / mph


def forced_march_dc(hours_marched: int, normal_hours: int = 8) -> int:
    return FORCED_MARCH_BASE_DC + (hours_marched - normal_hours)


def heat_dc(hour: int, base: int = 5) -> int:
    """dmg:5234: DC 5 the first hour, +1 each further hour."""
    return base + (hour - 1)


def needs_check(dc: int) -> bool:
    return dc > AUTO_SUCCESS_DC


def navigation_delay(face: int) -> int:
    return face * NAVIGATION_DELAY_STEP


def forage_yield(roll: int, wis_mod: int) -> int:
    return max(0, roll + wis_mod)


def combine_modes(advantage: bool, disadvantage: bool) -> str:
    """phb:238: Advantage and Disadvantage cancel out."""
    if advantage and not disadvantage:
        return "advantage"
    if disadvantage and not advantage:
        return "disadvantage"
    return "normal"


def pace_mode(pace: str, skill: str, *, helped: bool = False) -> str:
    """phb:733-737: Fast = Disadvantage on Perception / Survival (and Stealth), Slow = Advantage on
    Perception / Survival; a proficient helper gives Advantage (phb:13274)."""
    advantage = helped or (pace == "slow" and skill in PACE_CHECK_SKILLS)
    disadvantage = pace == "fast" and skill in (*PACE_CHECK_SKILLS, "Stealth")
    if skill == "Stealth" and pace == "normal":
        disadvantage = True
    return combine_modes(advantage, disadvantage)


def passive_with_pace(passive: int, pace: str, advantage: int = 5, disadvantage: int = -5) -> int:
    """phb:12889: +5 with Advantage, -5 with Disadvantage."""
    mode = pace_mode(pace, "Perception")
    if mode == "advantage":
        return passive + advantage
    if mode == "disadvantage":
        return passive + disadvantage
    return passive


def d20_bonus(bonus: int, exhaustion: int) -> int:
    return bonus - EXHAUSTION_D20 * exhaustion


def after_long_rest(exhaustion: int, locked: int) -> int:
    """phb:12902: a Long Rest removes 1 level, never the levels locked by deprivation."""
    if exhaustion <= locked:
        return exhaustion
    return exhaustion - 1


def level_band(level: int, bands: tuple[str, ...]) -> str:
    for band in bands:
        low, _, high = band.partition("-")
        if low.isdigit() and high.isdigit() and int(low) <= level <= int(high):
            return band
    return bands[-1] if bands else ""


def entry_for(entries: list[dict], roll: int) -> dict | None:
    for entry in entries:
        span = entry.get("range") or []
        if len(span) == 2 and span[0] <= roll <= span[1]:
            return entry
    return None


def is_snow(temperature_f: float | None) -> bool | None:
    return None if temperature_f is None else temperature_f <= SNOW_AT_F


@dataclass(frozen=True)
class Meal:
    """What one creature got at camp and what it costs it (phb:12940-12942, 13145-13147,
    13309-13311)."""

    dehydrated: bool  # water below half the need: +1 Exhaustion (locked)
    malnourished: bool  # food eaten but below half: CON DC 10 save
    starving: bool  # no food at all
    full: bool  # a full day's ration of food and water: unlocks the locked levels


def meal(food: float, food_need: float, water: float, water_need: float) -> Meal:
    return Meal(
        dehydrated=water < water_need / 2,
        malnourished=0 < food < food_need / 2,
        starving=food <= 0 and food_need > 0,
        full=food >= food_need and water >= water_need,
    )


def starvation_exhaustion(days_without_food: int) -> int:
    """Levels gained the evening a creature reaches `days_without_food` days without food."""
    return 1 if days_without_food >= STARVATION_DAYS else 0
