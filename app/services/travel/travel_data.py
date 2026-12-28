"""Travel data: the book rules files and the DM's own tables, read from `travel_tables`.

The files live in `source/rules/travel/` (git-ignored; production has no `source/`): the importer
(`travel_import.py`) stores each file whole in `travel_tables.data`; `load(db)` builds frozen
dataclasses from those rows for the engine. `book_problems` / `campaign_problems` validate a
parsed file (all problems at once, with « did you mean »). No rules text lives in this module:
names and texts come from the imported files.
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import text as text_tools
from app.models import TRAVEL_PACES, TRAVEL_TERRAINS, TravelTable
from app.services import dice

BOOK_KEYS = (
    "pace",
    "terrain",
    "weather",
    "survival",
    "environment",
    "encounters",
    "mounts_vehicles",
)
REQUIRED_BOOK_KEYS = ("pace", "terrain", "weather", "survival", "encounters")
SIZES = ("Tiny", "Small", "Medium", "Large", "Huge", "Gargantuan")
ABILITIES = ("Strength", "Dexterity", "Constitution", "Intelligence", "Wisdom", "Charisma")
SKILLS = (
    "Acrobatics",
    "Animal Handling",
    "Arcana",
    "Athletics",
    "Deception",
    "History",
    "Insight",
    "Intimidation",
    "Investigation",
    "Medicine",
    "Nature",
    "Perception",
    "Performance",
    "Persuasion",
    "Religion",
    "Sleight of Hand",
    "Stealth",
    "Survival",
)
ENTRY_KINDS = ("nothing", "encounter", "obstacle", "discovery", "event")
CONSEQUENCES = ("delay", "combat_encounter", "damage", "exhaustion_levels", "other_condition")
STAGING = ("ambush", "aerial_attack", "spotted_at_distance", "chance_discovery", "pursuit")
SCOPES = ("per_day_of_travel", "per_journey_stage")
WHENS = ("travel", "camp", "night", "any")
DIFFICULTIES = ("low", "moderate", "high")
WEATHER_TABLES = ("temperature", "wind", "precipitation")


class TravelDataError(ValueError):
    pass


# Validation -----------------------------------------------------------------------------------


def _covers(entries: list[Any], low: int, high: int, where: str, problems: list[str]) -> None:
    """Entry ranges cover [low, high] once: no gap, no overlap (`[9, 99]` may run past the
    die's top, as the book's « 9 or more »)."""
    seen: list[tuple[int, int]] = []
    for index, entry in enumerate(entries):
        span = entry.get("range") if isinstance(entry, dict) else None
        if not (
            isinstance(span, list) and len(span) == 2 and all(isinstance(v, int) for v in span)
        ):
            problems.append(f"{where} entry {index + 1}: 'range' must be two whole numbers")
            return
        seen.append((span[0], span[1]))
    seen.sort()
    expected = low
    for start, end in seen:
        if start > expected:
            problems.append(f"{where}: no entry covers {expected}-{start - 1}")
        elif start < expected:
            problems.append(f"{where}: entries overlap at {start}")
        expected = max(expected, end + 1)
    if expected <= high:
        problems.append(f"{where}: no entry covers {expected}-{high}")


def die_range(text: str) -> tuple[int, int]:
    """Lowest and highest total of a dice expression (`1d20` -> 1, 20; `1d6+3` -> 4, 9)."""
    expression = dice.parse(text)
    low = high = 0
    for term in expression.terms:
        if term.is_constant:
            low += term.sign * term.count
            high += term.sign * term.count
        elif term.sign > 0:
            low += term.count
            high += term.count * term.sides
        else:
            low -= term.count * term.sides
            high -= term.count
    return low, high


def book_problems(doc: dict[str, Any]) -> list[str]:
    """Required keys of a book file (one list of every problem)."""
    key = str(doc.get("key") or "")
    problems: list[str] = []
    if key not in BOOK_KEYS:
        return [f"unknown book key '{key}'{text_tools.suggest(key, BOOK_KEYS)}"]
    if key == "pace":
        paces = {p.get("key"): p for p in doc.get("paces") or [] if isinstance(p, dict)}
        for name in TRAVEL_PACES:
            pace = paces.get(name)
            if pace is None:
                problems.append(f"pace: missing pace '{name}'")
            elif not isinstance(pace.get("per_hour_miles"), int | float):
                problems.append(f"pace '{name}': missing per_hour_miles")
        if not isinstance((doc.get("day") or {}).get("travel_hours_default"), int):
            problems.append("pace: missing [day] travel_hours_default")
    elif key == "terrain":
        terrains = {t.get("key"): t for t in doc.get("terrains") or [] if isinstance(t, dict)}
        for name in TRAVEL_TERRAINS:
            terrain = terrains.get(name)
            if terrain is None:
                problems.append(f"terrain: missing terrain '{name}'")
                continue
            for field_name in ("foraging_dc", "navigation_dc", "search_dc"):
                if not isinstance(terrain.get(field_name), int):
                    problems.append(f"terrain '{name}': missing {field_name}")
            if terrain.get("max_pace") not in (*TRAVEL_PACES, "special"):
                problems.append(f"terrain '{name}': max_pace must be slow, normal, fast or special")
        for extra in terrains:
            if extra not in TRAVEL_TERRAINS:
                problems.append(
                    f"terrain: unknown terrain '{extra}'"
                    f"{text_tools.suggest(str(extra), TRAVEL_TERRAINS)}"
                )
    elif key == "weather":
        for name in WEATHER_TABLES:
            table = doc.get(name)
            if not isinstance(table, dict):
                problems.append(f"weather: missing table '{name}'")
                continue
            _covers(table.get("entries") or [], 1, 20, f"weather {name}", problems)
    elif key == "encounters":
        budget = doc.get("xp_budget") or {}
        for level in range(1, 21):
            row = budget.get(str(level))
            if not (isinstance(row, list) and len(row) == 3):
                problems.append(f"encounters: xp_budget level {level} needs three numbers")
    elif key == "survival":
        sizes = {n.get("size") for n in doc.get("needs") or [] if isinstance(n, dict)}
        for size in SIZES:
            if size not in sizes:
                problems.append(f"survival: needs has no size '{size}'")
    return problems


def _known(value: str, known: list[str] | tuple[str, ...], what: str, where: str) -> str | None:
    if value in known:
        return None
    return f"{where}: unknown {what} '{value}'{text_tools.suggest(value, known)}"


@dataclass
class CampaignCheck:
    """What a campaign file may name: filled by the importer from the database and the run."""

    places: set[str] = field(default_factory=set)
    hazards: set[str] = field(default_factory=set)
    monsters: set[str] = field(default_factory=set)
    npcs: set[str] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)


def _check_entry(
    entry: dict[str, Any], where: str, known: CampaignCheck, problems: list[str], warns: list[str]
) -> None:
    kind = str(entry.get("kind") or "")
    if problem := _known(kind, ENTRY_KINDS, "kind", where):
        problems.append(problem)
    when = str(entry.get("when") or "travel")
    if problem := _known(when, WHENS, "when", where):
        problems.append(problem)
    check = entry.get("check")
    if isinstance(check, dict):
        ability = str(check.get("ability") or "")
        if problem := _known(ability, ABILITIES, "ability", where):
            problems.append(problem)
        skill = str(check.get("skill") or "")
        if skill and (problem := _known(skill, SKILLS, "skill", where)):
            problems.append(problem)
        if check.get("kind", "check") not in ("check", "save"):
            problems.append(f"{where}: check kind must be check or save")
        if not isinstance(check.get("dc"), int):
            problems.append(f"{where}: the check needs a whole-number dc")
    consequence = str(entry.get("consequence") or "")
    if consequence and (problem := _known(consequence, CONSEQUENCES, "consequence", where)):
        problems.append(problem)
    staging = str(entry.get("staging") or "")
    if staging and (problem := _known(staging, STAGING, "staging", where)):
        problems.append(problem)
    hazard = str(entry.get("hazard") or "")
    if hazard and (problem := _known(hazard, sorted(known.hazards), "hazard", where)):
        problems.append(problem)
    place = str(entry.get("place") or "")
    if place and (problem := _known(place, sorted(known.places), "place", where)):
        problems.append(problem)
    draw = entry.get("draw")
    if isinstance(draw, dict):
        level = str(draw.get("difficulty") or "low")
        if problem := _known(level, DIFFICULTIES, "difficulty", where):
            problems.append(problem)
    for item in entry.get("monsters") or []:
        key = str((item or {}).get("key") or "")
        if key not in known.monsters:
            warns.append(
                f"{where}: monster '{key}' is not in the Monster Manual of this database"
                f"{text_tools.suggest(key, known.monsters)}"
            )
    for name, pool in (("npc", known.npcs), ("role", known.roles)):
        value = str(entry.get(name) or "")
        if value and value not in pool:
            warns.append(f"{where}: {name} '{value}' not found{text_tools.suggest(value, pool)}")
    for name in ("delay_hours", "attitude_die"):
        value = entry.get(name)
        if isinstance(value, str) and value:
            try:
                dice.parse(value)
            except dice.DiceError:
                problems.append(f"{where}: {name} '{value}' is not a dice expression")


def campaign_problems(doc: dict[str, Any], known: CampaignCheck) -> tuple[list[str], list[str]]:
    """(errors, warnings) of a campaign file."""
    problems: list[str] = []
    warns: list[str] = []
    settings = doc.get("settings") or {}
    scope = str(settings.get("scope") or "per_day_of_travel")
    if problem := _known(scope, SCOPES, "scope", "settings"):
        problems.append(problem)
    fallback = settings.get("fallback_encounter")
    if isinstance(fallback, dict):
        try:
            low, high = die_range(str(fallback.get("die") or ""))
        except dice.DiceError:
            problems.append("settings: fallback_encounter die is not a dice expression")
        else:
            on = fallback.get("on")
            if not (isinstance(on, list) and len(on) == 2 and low <= on[0] <= on[1] <= high):
                problems.append(f"settings: fallback_encounter 'on' must be within {low}-{high}")
    level = str(settings.get("fallback_difficulty") or "low")
    if problem := _known(level, DIFFICULTIES, "difficulty", "settings"):
        problems.append(problem)
    table_keys = [str(t.get("key") or "") for t in doc.get("tables") or [] if isinstance(t, dict)]
    night = str(settings.get("night_table") or "")
    if night and (problem := _known(night, table_keys, "night_table", "settings")):
        problems.append(problem)
    for index, season in enumerate(doc.get("seasons") or []):
        where = f"seasons[{index + 1}] « {season.get('key', '')} »"
        if not season.get("key"):
            problems.append(f"{where}: missing 'key'")
        region = str(season.get("region") or "")
        if region and (problem := _known(region, sorted(known.places), "place", where)):
            problems.append(problem)
        if season.get("normal_temperature_f") is not None and not isinstance(
            season.get("normal_temperature_f"), int | float
        ):
            problems.append(f"{where}: normal_temperature_f must be a number")
    for index, table in enumerate(doc.get("tables") or []):
        where = f"tables[{index + 1}] « {table.get('key', '')} »"
        if not table.get("key"):
            problems.append(f"{where}: missing 'key'")
        try:
            low, high = die_range(str(table.get("die") or ""))
        except dice.DiceError:
            problems.append(f"{where}: 'die' is not a dice expression")
            continue
        for terrain in table.get("terrains") or []:
            if problem := _known(str(terrain), TRAVEL_TERRAINS, "terrain", where):
                problems.append(problem)
        for region in table.get("regions") or []:
            if problem := _known(str(region), sorted(known.places), "place", where):
                problems.append(problem)
        entries = [e for e in table.get("entries") or [] if isinstance(e, dict)]
        if not entries:
            problems.append(f"{where}: no entries")
            continue
        _covers(entries, low, high, where, problems)
        for number, entry in enumerate(entries, 1):
            _check_entry(entry, f"{where} entry {number}", known, problems, warns)
    for index, route in enumerate(doc.get("routes") or []):
        where = f"routes[{index + 1}] « {route.get('key', '')} »"
        if not route.get("key"):
            problems.append(f"{where}: missing 'key'")
        for end in ("from", "to"):
            value = str(route.get(end) or "")
            if value and text_tools.slug(value) == value and value not in known.places:
                # a key-shaped value that is no place: tell, it may be a typo
                warns.append(
                    f"{where}: '{value}' is no place key, kept as free text"
                    f"{text_tools.suggest(value, known.places)}"
                )
        for number, leg in enumerate(route.get("legs") or [], 1):
            spot = f"{where} leg {number}"
            if problem := _known(str(leg.get("terrain") or ""), TRAVEL_TERRAINS, "terrain", spot):
                problems.append(problem)
            if not isinstance(leg.get("miles"), int | float) or leg.get("miles") <= 0:
                problems.append(f"{spot}: miles must be a positive number")
            region = str(leg.get("region") or "")
            if region and (problem := _known(region, sorted(known.places), "place", spot)):
                problems.append(problem)
    return problems, warns


# Loaded data ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Pace:
    key: str
    name: str
    mph: float
    per_day: float
    effect: str


@dataclass(frozen=True)
class Terrain:
    key: str
    name: str
    max_pace: str
    max_pace_note: str
    distance_dice: str
    distance_multiplier: int
    foraging_dc: int
    navigation_dc: int
    search_dc: int
    habitats: tuple[str, ...]


@dataclass(frozen=True)
class Vessel:
    name: str
    mph: float
    inland_only: bool


@dataclass(frozen=True)
class Mount:
    name: str
    size: str
    speed_ft: int


@dataclass(frozen=True)
class Season:
    key: str
    name: str
    region: str
    normal_temperature_f: float | None


@dataclass(frozen=True)
class RoadTable:
    key: str
    name: str
    die: str
    terrains: tuple[str, ...]
    regions: tuple[str, ...]
    note: str
    entries: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class Route:
    key: str
    name: str
    origin: str
    destination: str
    legs: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class CampaignSettings:
    scope: str = "per_day_of_travel"
    night_roll: bool = False
    night_table: str = ""
    fallback_die: str = "1d6"
    fallback_on: tuple[int, int] = (1, 1)
    fallback_difficulty: str = "low"
    has_fallback: bool = False


@dataclass(frozen=True)
class TravelData:
    paces: dict[str, Pace]
    pace_order: tuple[str, ...]
    travel_hours: int
    passive_advantage: int
    passive_disadvantage: int
    burst_multiplier: int
    headwind_divisor: float
    downstream_mph: float
    terrains: dict[str, Terrain]
    weather: dict[str, dict[str, Any]]
    weather_effects: dict[str, dict[str, Any]]
    needs: dict[str, tuple[float, float]]  # size -> (food lb, water gallons)
    exhaustion_max: int
    effects: dict[str, dict[str, Any]]
    hazards: dict[str, dict[str, Any]]
    severity: dict[str, dict[str, str]]
    level_bands: tuple[str, ...]
    attitude: dict[str, Any]
    personality: dict[str, Any]
    relationship: dict[str, Any]
    mounts: tuple[Mount, ...]
    vessels: dict[str, Vessel]
    settings: CampaignSettings
    seasons: tuple[Season, ...]
    tables: tuple[RoadTable, ...]
    routes: dict[str, Route]
    campaign_files: int

    def pace(self, key: str) -> Pace:
        return self.paces[key]

    def table(self, key: str) -> RoadTable | None:
        return next((table for table in self.tables if table.key == key), None)


def _number(text: object, pattern: str, default: float) -> float:
    import re

    match = re.search(pattern, str(text or ""))
    return float(match.group(1)) if match else default


def _speed(text: object) -> int:
    return int(_number(text, r"(\d+)", 0))


def build(rows: list[TravelTable]) -> TravelData | None:
    """Frozen data from the imported rows; None when a required book file is missing."""
    books = {row.key: row.data for row in rows if row.kind == "book"}
    if any(key not in books for key in REQUIRED_BOOK_KEYS):
        return None
    pace_doc, terrain_doc = books["pace"], books["terrain"]
    weather_doc, survival_doc = books["weather"], books["survival"]
    encounters_doc = books["encounters"]
    environment_doc = books.get("environment") or {}
    mounts_doc = books.get("mounts_vehicles") or {}
    paces = {
        p["key"]: Pace(
            p["key"],
            str(p.get("name") or p["key"].title()),
            float(p["per_hour_miles"]),
            float(p.get("per_day_miles") or 0),
            str(p.get("effect") or ""),
        )
        for p in pace_doc.get("paces") or []
    }
    day = pace_doc.get("day") or {}
    passive = pace_doc.get("passive_modifier") or {}
    modifiers = (pace_doc.get("vehicles") or {}).get("modifiers") or {}
    terrains = {}
    for t in terrain_doc.get("terrains") or []:
        distance = t.get("encounter_distance") or {}
        terrains[t["key"]] = Terrain(
            t["key"],
            str(t.get("name") or t["key"].title()),
            str(t.get("max_pace") or "normal"),
            str(t.get("max_pace_note") or ""),
            str(distance.get("dice") or ""),
            int(distance.get("multiplier") or 1),
            int(t["foraging_dc"]),
            int(t["navigation_dc"]),
            int(t["search_dc"]),
            tuple(str(h) for h in t.get("habitats") or []),
        )
    effects = {e["key"]: e for e in environment_doc.get("effects") or [] if isinstance(e, dict)}
    hazards = {h["key"]: h for h in environment_doc.get("hazards") or [] if isinstance(h, dict)}
    severity = {
        band: values
        for band, values in (environment_doc.get("severity_by_level") or {}).items()
        if isinstance(values, dict)
    }
    mounts = tuple(
        Mount(str(m.get("name")), str(m.get("size") or "Large"), _speed(m.get("speed")))
        for m in mounts_doc.get("mounts") or []
    )
    vessels = {
        str(v.get("name")): Vessel(
            str(v.get("name")), float(v.get("speed_mph") or 0), bool(v.get("inland_only"))
        )
        for v in mounts_doc.get("vessels") or []
    }
    settings = CampaignSettings()
    seasons: list[Season] = []
    tables: list[RoadTable] = []
    routes: dict[str, Route] = {}
    campaigns = [row for row in rows if row.kind == "campaign"]
    for row in sorted(campaigns, key=lambda r: r.key):
        doc = row.data
        raw = doc.get("settings") or {}
        if raw:
            fallback = raw.get("fallback_encounter") or {}
            settings = CampaignSettings(
                scope=str(raw.get("scope") or settings.scope),
                night_roll=bool(raw.get("night_roll", settings.night_roll)),
                night_table=str(raw.get("night_table") or settings.night_table),
                fallback_die=str(fallback.get("die") or settings.fallback_die),
                fallback_on=tuple(fallback.get("on") or settings.fallback_on),
                fallback_difficulty=str(
                    raw.get("fallback_difficulty") or settings.fallback_difficulty
                ),
                has_fallback=bool(fallback) or settings.has_fallback,
            )
        for season in doc.get("seasons") or []:
            temperature = season.get("normal_temperature_f")
            seasons.append(
                Season(
                    str(season.get("key")),
                    str(season.get("name") or season.get("key")),
                    str(season.get("region") or ""),
                    float(temperature) if isinstance(temperature, int | float) else None,
                )
            )
        for table in doc.get("tables") or []:
            tables.append(
                RoadTable(
                    str(table.get("key")),
                    str(table.get("name") or table.get("key")),
                    str(table.get("die")),
                    tuple(table.get("terrains") or ()),
                    tuple(table.get("regions") or ()),
                    str(table.get("note") or ""),
                    tuple(e for e in table.get("entries") or [] if isinstance(e, dict)),
                )
            )
        for route in doc.get("routes") or []:
            routes[str(route.get("key"))] = Route(
                str(route.get("key")),
                str(route.get("name") or route.get("key")),
                str(route.get("from") or ""),
                str(route.get("to") or ""),
                tuple(leg for leg in route.get("legs") or [] if isinstance(leg, dict)),
            )
    weather = {name: weather_doc.get(name) or {} for name in WEATHER_TABLES}
    return TravelData(
        paces=paces,
        pace_order=tuple(day.get("pace_order") or TRAVEL_PACES),
        travel_hours=int(day.get("travel_hours_default") or 8),
        passive_advantage=int(passive.get("advantage", 5)),
        passive_disadvantage=int(passive.get("disadvantage", -5)),
        burst_multiplier=int((pace_doc.get("mounted_burst") or {}).get("multiplier") or 2),
        headwind_divisor=_number(modifiers.get("strong_headwind"), r"/\s*(\d+(?:\.\d+)?)", 2),
        downstream_mph=_number(
            modifiers.get("downstream_keelboat_rowboat"), r"\+\s*(\d+(?:\.\d+)?)", 0
        ),
        terrains=terrains,
        weather=weather,
        weather_effects=dict(weather_doc.get("effects") or {}),
        needs={
            str(n["size"]): (float(n["food_pounds"]), float(n["water_gallons"]))
            for n in survival_doc.get("needs") or []
        },
        exhaustion_max=int((survival_doc.get("exhaustion") or {}).get("max_level") or 6),
        effects=effects,
        hazards=hazards,
        severity=severity,
        level_bands=tuple(environment_doc.get("level_bands") or ("1-4", "5-10", "11-16", "17-20")),
        attitude=dict(encounters_doc.get("attitude") or {}),
        personality=dict(encounters_doc.get("personality") or {}),
        relationship=dict(encounters_doc.get("relationship") or {}),
        mounts=mounts,
        vessels=vessels,
        settings=settings,
        seasons=tuple(seasons),
        tables=tuple(tables),
        routes=routes,
        campaign_files=len(campaigns),
    )


def load(db: Session) -> TravelData | None:
    """The travel data of this database, cached on the session for the request."""
    cache = db.info.get("travel_data")
    if cache is not None and cache[0] == id(db):
        return cache[1]
    data = build(list(db.scalars(select(TravelTable).order_by(TravelTable.key))))
    db.info["travel_data"] = (id(db), data)
    return data


def forget(db: Session) -> None:
    db.info.pop("travel_data", None)
