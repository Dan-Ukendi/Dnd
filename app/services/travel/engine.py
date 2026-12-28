"""The day loop of a journey: Next Interaction, Next Day, resolving a step.

A day runs dawn -> march -> evening. `journeys.state` is the cursor:
`{"day", "phase": dawn|morning|travel|evening|done, "today": {...}, "used_once": [...],
"last_advance": [step ids]}`. `advance(db, journey, data, mode, rng)` runs beats until one needs
the DM (Next Interaction) or until the day's summary (Next Day); `resolve(...)` answers an open
step. Every beat is a small function returning a `Draft` that becomes one `JourneyStep`.
Rolls: the app rolls the DM's dice; a player check is asked (DC, mode, who) and answered
« Passed » / « Failed » per character, or « Let the app roll » (stored bonus - 2 x
Exhaustion).
"""

import copy
import random
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Journey, JourneyLeg, JourneyStep, Monster, Npc, NpcRole
from app.models import StatBlock as AppStatBlock
from app.services import dice
from app.services.monsters import monsters
from app.services.travel import journeys as jr
from app.services.travel import road_tables
from app.services.travel import travel_rules as rules
from app.services.travel.travel_data import TravelData

MODES = ("interaction", "jour")
ISSUES = (
    "success",
    "failure",
    "app",
    "players",
    "played",
    "avoided",
    "skip",
    "camp",
    "push",
    "setoff",
    "search",
)
HOSTILE = "hostile"


@dataclass
class Draft:
    kind: str
    title: str
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    status: str = "done"
    outcome: str = ""
    rolled_by: str = ""
    attention: bool = True
    hour: float | None = None
    leg_id: int | None = None


class _Run:
    """One advance or resolve: working copies of the JSON columns, written back by `save`."""

    def __init__(self, db: Session, journey: Journey, data: TravelData, rng: random.Random) -> None:
        self.db = db
        self.journey = journey
        self.data = data
        self.rng = rng
        self.state: dict[str, Any] = copy.deepcopy(journey.state or {})
        self.state.setdefault("day", journey.day or 1)
        self.state.setdefault("phase", "dawn")
        self.state.setdefault("today", {})
        self.state.setdefault("used_once", [])
        self.party: list[dict[str, Any]] = copy.deepcopy(journey.party or [])
        self.supplies: dict[str, Any] = copy.deepcopy(journey.supplies or {})
        self.settings: dict[str, Any] = journey.settings or {}
        self.created: list[JourneyStep] = []

    @property
    def today(self) -> dict[str, Any]:
        return self.state["today"]

    @property
    def day(self) -> int:
        return int(self.state["day"])

    def save(self) -> None:
        self.journey.state = self.state
        self.journey.party = self.party
        self.journey.supplies = self.supplies
        self.journey.day = self.day

    def add(self, draft: Draft, undo: dict[str, Any] | None = None) -> JourneyStep:
        position = max((step.position for step in self.journey.steps), default=0) + 1
        step = JourneyStep(
            position=position,
            day=self.day,
            hour=draft.hour,
            leg_id=draft.leg_id,
            kind=draft.kind,
            title=draft.title[:200],
            text=draft.text,
            data=draft.data,
            status=draft.status,
            outcome=draft.outcome,
            rolled_by=draft.rolled_by,
            undo=undo,
        )
        self.journey.steps.append(step)
        self.db.flush()
        self.created.append(step)
        return step

    # helpers --------------------------------------------------------------------------------

    def legs(self) -> list[JourneyLeg]:
        return list(self.journey.legs)

    def current_leg(self) -> JourneyLeg | None:
        return next((leg for leg in self.journey.legs if leg.status != "done"), None)

    def last_leg(self) -> JourneyLeg | None:
        current = self.current_leg()
        if current is not None:
            return current
        return self.journey.legs[-1] if self.journey.legs else None

    def characters(self) -> list[dict[str, Any]]:
        return jr.characters(self.party)

    def name(self, traveller_id: str) -> str:
        found = jr.traveller(self.party, traveller_id)
        return str(found["name"]) if found else "Nobody"

    def encounter_settings(self) -> dict[str, Any]:
        return self.settings.get("encounters") or {}

    def roll(self, expression: str) -> road_tables.Rolled:
        return road_tables.roll(expression, self.rng)


# Rolls and checks -------------------------------------------------------------------------------


def _check(
    label: str,
    ability: str,
    dc: int,
    who: list[str],
    *,
    skill: str = "",
    kind: str = "check",
    mode: str = "normal",
    group: bool = False,
) -> dict[str, Any]:
    return {
        "label": label,
        "ability": ability,
        "skill": skill,
        "kind": kind,
        "dc": dc,
        "mode": mode,
        "who": who,
        "group": group,
    }


def check_label(ability: str, skill: str = "", kind: str = "check") -> str:
    if kind == "save":
        return f"{ability} Saving Throw"
    return f"{ability} ({skill})" if skill else f"{ability} Check"


def _app_roll(run: _Run, traveller: dict[str, Any], check: dict[str, Any], mode: str) -> dict:
    bonus = jr.bonus_for(traveller, check["ability"], check.get("skill", ""), check["kind"])
    exhaustion = int(traveller.get("exhaustion") or 0)
    total_bonus = rules.d20_bonus(bonus, exhaustion)
    result = dice.roll_d20(total_bonus, run.rng, kind=check["kind"], mode=mode)
    return {
        "d20": [die.value for die in result.dice],
        "kept": result.natural,
        "bonus": bonus,
        "exhaustion": exhaustion,
        "total": result.total,
        "mode": mode,
    }


def _mode_for(traveller: dict[str, Any], check: dict[str, Any]) -> str:
    modes = check.get("modes") or {}
    return str(modes.get(traveller["id"], check.get("mode", "normal")))


def _settle_check(
    run: _Run, step: JourneyStep, issue: str, form: Mapping[str, Any]
) -> dict[str, bool]:
    """Who passed: {traveller id: passed}. `players` reads the per-traveller failures
    (`echecs`), `success` / `failure` answer for everyone asked, `app` rolls every one."""
    check = step.data["check"]
    results: dict[str, Any] = {}
    failed = set(_list(form, "echecs"))
    passed: dict[str, bool] = {}
    for traveller_id in check["who"]:
        traveller = jr.traveller(run.party, traveller_id)
        if traveller is None:
            continue
        auto = traveller_id in (check.get("auto_success") or [])
        if auto:
            passed[traveller_id] = True
            results[traveller_id] = {"auto": True}
            continue
        if issue == "app" or traveller.get("kind") != "character":
            rolled = _app_roll(run, traveller, check, _mode_for(traveller, check))
            passed[traveller_id] = rolled["total"] >= check["dc"]
            results[traveller_id] = {"roll": rolled}
        elif issue == "players":
            passed[traveller_id] = traveller_id not in failed
        else:
            passed[traveller_id] = issue == "success"
    for traveller_id, ok in passed.items():
        results.setdefault(traveller_id, {})["passed"] = ok
    step.data = {**step.data, "results": results}
    step.rolled_by = "app" if issue == "app" else "players"
    values = set(passed.values())
    step.outcome = "success" if values == {True} else "failure" if values == {False} else "mixed"
    return passed


def _list(form: Mapping[str, Any], name: str) -> list[str]:
    getter = getattr(form, "getlist", None)
    if getter is not None:
        return [str(value) for value in getter(name)]
    value = form.get(name)
    if isinstance(value, list | tuple):
        return [str(item) for item in value]
    return [str(value)] if value else []


def _roll_line(check: dict[str, Any], results: dict[str, Any], run: _Run) -> str:
    parts = []
    for traveller_id in check["who"]:
        result = results.get(traveller_id) or {}
        name = run.name(traveller_id)
        verdict = "passed" if result.get("passed") else "failed"
        if result.get("auto"):
            parts.append(f"{name}: automatic success")
        elif "roll" in result:
            roll = result["roll"]
            faces = " / ".join(str(v) for v in roll["d20"])
            parts.append(f"{name}: 1d20 {faces}, total {roll['total']} ({verdict})")
        else:
            parts.append(f"{name}: {verdict}")
    return "; ".join(parts)


def _add_exhaustion(run: _Run, traveller_id: str, levels: int, *, locked: bool = False) -> None:
    traveller = jr.traveller(run.party, traveller_id)
    if traveller is None or levels <= 0:
        return
    before = int(traveller.get("exhaustion") or 0)
    after = min(before + levels, run.data.exhaustion_max)
    traveller["exhaustion"] = after
    if locked:
        traveller["exhaustion_locked"] = min(
            int(traveller.get("exhaustion_locked") or 0) + (after - before), after
        )


# Speed and pace -------------------------------------------------------------------------------


def _slowest_speed(run: _Run) -> int | None:
    speeds = [
        rules.speed_with_exhaustion(int(t.get("speed_ft") or 0), int(t.get("exhaustion") or 0))
        for t in run.party
        if not (t.get("kind") == "character" and t.get("mounted"))
    ]
    return min(speeds) if speeds else None


def leg_max_pace(run: _Run, leg: JourneyLeg) -> str:
    terrain = run.data.terrains[leg.terrain]
    return rules.max_pace(
        run.data.pace_order,
        terrain,
        road=leg.road,
        slowest_speed_ft=_slowest_speed(run),
        all_flying=bool(run.party) and all(t.get("flying") for t in run.party),
        gear=bool(run.today.get("gear")),
        slow_at_ft=int(run.settings.get("slow_at_ft") or rules.SLOW_SPEED_FT),
    )


def leg_pace(run: _Run, leg: JourneyLeg) -> str:
    chosen = str(run.today.get("pace") or leg.pace)
    return rules.slowest(run.data.pace_order, chosen, leg_max_pace(run, leg))


def leg_speed(run: _Run, leg: JourneyLeg) -> rules.Speed:
    pace = run.data.pace(leg_pace(run, leg))
    vessel = run.data.vessels.get(leg.vehicle)
    override = run.today.get("speed_override")
    return rules.miles_per_hour(
        pace,
        vessel=vessel,
        headwind=bool(run.today.get("headwind")),
        headwind_divisor=run.data.headwind_divisor,
        downstream=leg.downstream,
        downstream_mph=run.data.downstream_mph,
        altitude_high=leg.altitude_high,
        override=float(override) if override else None,
    )


def _burst(run: _Run) -> int:
    return run.data.burst_multiplier if run.today.get("gallop") else 1


def _miles(value: float) -> str:
    return f"{value:,.1f}".replace(".0", "") + (" mile" if value == 1 else " miles")


# Weather and morning ----------------------------------------------------------------------------


def _weather(run: _Run) -> dict[str, Any]:
    data = run.data
    normal = run.settings.get("normal_temperature_f")
    result: dict[str, Any] = {"normal_f": normal}
    for name in ("temperature", "wind", "precipitation"):
        table = data.weather[name]
        rolled = run.roll(str(table.get("die") or "1d20"))
        entry = rules.entry_for(table.get("entries") or [], rolled.total) or {}
        result[name] = {
            "roll": rolled.total,
            "key": entry.get("key", ""),
            "text": entry.get("text", ""),
            "effect": entry.get("effect", ""),
        }
    temperature = result["temperature"]
    delta = 0
    if temperature["key"] in ("colder", "warmer"):
        tens = run.roll("1d4")
        delta = tens.total * 10 * (-1 if temperature["key"] == "colder" else 1)
        temperature["delta_roll"] = tens.total
    temperature["delta_f"] = delta
    degrees = (float(normal) + delta) if normal is not None else None
    temperature["degrees_f"] = degrees
    effects = []
    for name in ("wind", "precipitation"):
        effect = result[name]["effect"]
        if effect:
            effects.append(effect)
    cold = data.weather_effects.get("extreme_cold") or {}
    heat = data.weather_effects.get("extreme_heat") or {}
    if degrees is not None and "threshold_f" in cold and degrees <= cold["threshold_f"]:
        effects.append("extreme_cold")
    if degrees is not None and "threshold_f" in heat and degrees >= heat["threshold_f"]:
        effects.append("extreme_heat")
    result["effects"] = effects
    snow = rules.is_snow(degrees)
    result["snow"] = snow
    return result


def weather_lines(data: TravelData, weather: dict[str, Any]) -> list[str]:
    from app.services.units import temperature_label

    lines = []
    temperature = weather.get("temperature") or {}
    line = f"Temperature (1d20: {temperature.get('roll')}): {temperature.get('text', '')}"
    if temperature.get("delta_roll"):
        line += f" (1d4: {temperature['delta_roll']}, {abs(temperature['delta_f'])} °F)"
    if temperature.get("degrees_f") is not None:
        line += f", {temperature_label(temperature['degrees_f'])}"
    lines.append(line)
    wind = weather.get("wind") or {}
    lines.append(f"Wind (1d20: {wind.get('roll')}): {wind.get('text', '')}")
    rain = weather.get("precipitation") or {}
    lines.append(f"Precipitation (1d20: {rain.get('roll')}): {precipitation_text(weather)}")
    return lines


def precipitation_text(weather: dict[str, Any]) -> str:
    rain = weather.get("precipitation") or {}
    if rain.get("key") in ("light", "heavy") and weather.get("snow") is not None:
        word = "snowfall" if weather["snow"] else "rain"
        return f"{'Heavy' if rain.get('key') == 'heavy' else 'Light'} {word}"
    return str(rain.get("text", ""))


def weather_brief(weather: dict[str, Any]) -> str:
    """« 70 °F (21 °C), wind: None, Light rain »: the day's weather on one line."""
    from app.services.units import temperature_label

    temperature = weather.get("temperature") or {}
    if temperature.get("degrees_f") is not None:
        heat = temperature_label(temperature["degrees_f"])
    else:
        heat = str(temperature.get("text") or "")
    wind = str((weather.get("wind") or {}).get("text") or "")
    return f"{heat}, wind: {wind}, {precipitation_text(weather)}"


def effect_names(data: TravelData, weather: dict[str, Any]) -> list[str]:
    names = []
    for key in weather.get("effects") or []:
        effect = data.weather_effects.get(key) or data.effects.get(key) or {}
        names.append(str(effect.get("name") or key.replace("_", " ").title()))
    return names


def _morning(run: _Run) -> Draft:
    leg = run.current_leg()
    weather = _weather(run)
    run.today.clear()
    run.today.update({"weather": weather, "hour": 0.0, "miles": 0.0})
    data: dict[str, Any] = {"weather": weather}
    lines = weather_lines(run.data, weather)
    if leg is not None:
        maximum = leg_max_pace(run, leg)
        data.update(
            {
                "leg": leg.id,
                "max_pace": maximum,
                "pace": rules.slowest(run.data.pace_order, leg.pace, maximum),
                "remaining": round(leg.length - leg.miles_done, 2),
                "terrain": leg.terrain,
                "vessel": leg.vehicle if leg.vehicle in run.data.vessels else "",
            }
        )
    for name in effect_names(run.data, weather):
        lines.append(f"Effect: {name}")
    return Draft(
        "morning",
        f"Day {run.day}: morning",
        "\n".join(lines),
        data,
        status="open",
        hour=None,
        leg_id=leg.id if leg else None,
    )


def _set_off(run: _Run, step: JourneyStep, form: Mapping[str, Any]) -> list[Draft]:
    pace = str(form.get("allure") or step.data.get("pace") or "normal")
    if pace not in run.data.pace_order:
        raise jr.TravelError("pace")
    today = run.today
    today["pace"] = pace
    ids = {t["id"] for t in run.party}
    settings = dict(run.settings)
    for field_name, key in (("navigateur", "navigator"), ("fourrageur", "forager")):
        if field_name in form:
            value = str(form.get(field_name) or "")
            settings[key] = value if value in ids else ""
    run.journey.settings = settings
    run.settings = settings
    today["gear"] = _checked(form, "equipement")
    today["headwind"] = _checked(form, "vent_contraire")
    tracked = bool(run.supplies.get("tracked"))
    has_water = (not tracked) or float(run.supplies.get("water_gallons") or 0) > 0
    today["drinkable_water"] = _checked(form, "eau_potable") if "eau_potable" in form else has_water
    speed = jr._float(form.get("vitesse"))
    today["speed_override"] = speed if speed and speed > 0 else None
    gallop = _checked(form, "galop")
    mounted = [t for t in run.characters()]
    if gallop and not all(t.get("mounted") for t in mounted):
        gallop = False
    today["gallop"] = gallop
    helper = jr.traveller(run.party, str(form.get("aide") or ""))
    today["helper"] = helper["id"] if helper and helper.get("survival_proficient") else ""
    hours = int(run.settings.get("travel_hours") or run.data.travel_hours)
    today["march_hours"] = hours
    today["pushed"] = 0
    today["push_decided"] = False
    scope = run.encounter_settings().get("scope") or run.data.settings.scope
    if scope == "per_day_of_travel":
        today["road_hour"] = run.roll(f"1d{hours}").total
        today["road_done"] = False
    else:
        today["road_done"] = True
    weather = today.get("weather") or {}
    effects = list(weather.get("effects") or [])
    if "extreme_heat" in effects and today["drinkable_water"]:
        effects.remove("extreme_heat")
    today["exposure"] = [e for e in effects if e in ("extreme_cold", "extreme_heat")]
    run.state["phase"] = "travel"
    leg = run.current_leg()
    lines = [f"Pace: {run.data.pace(pace).name}"]
    if leg is not None:
        effective = leg_pace(run, leg)
        if effective != pace:
            lines.append(f"Capped at {run.data.pace(effective).name} on this leg")
        speed_info = leg_speed(run, leg)
        lines.append(
            f"{_miles(speed_info.mph)} per hour"
            + (f" ({speed_info.reason})" if speed_info.reason else "")
        )
    if gallop:
        lines.append("Gallop: the first hour counts double")
    step.status, step.outcome = "done", ""
    data = dict(step.data)
    data["set_off"] = {
        "pace": pace,
        "gallop": gallop,
        "headwind": today["headwind"],
        "gear": today["gear"],
    }
    step.data = data
    step.text = step.text + "\n" + "\n".join(lines)
    return []


def _checked(form: Mapping[str, Any], name: str) -> bool:
    return str(form.get(name) or "") in ("1", "on", "true", "yes")


# Leg start: navigation, foraging ---------------------------------------------------------------


def _navigation(run: _Run, leg: JourneyLeg) -> Draft:
    terrain = run.data.terrains[leg.terrain]
    dc = terrain.navigation_dc
    leg.navigated = True
    title = f"Navigation: Wisdom (Survival) DC {dc}"
    if leg.road and run.settings.get("road_exempt_navigation"):
        return Draft(
            "navigation",
            title,
            "Good road: no navigation check (your setting).",
            {"auto": True, "dc": dc},
            attention=False,
            outcome="success",
            hour=run.today.get("hour"),
            leg_id=leg.id,
        )
    if not rules.needs_check(dc):
        return Draft(
            "navigation",
            title,
            f"Navigation DC {dc}: no check needed.",
            {"auto": True, "dc": dc},
            attention=False,
            outcome="success",
            hour=run.today.get("hour"),
            leg_id=leg.id,
        )
    navigator = jr.traveller(run.party, str(run.settings.get("navigator") or ""))
    navigator = navigator or jr.best(run.party, "survival")
    who = [navigator["id"]] if navigator else []
    pace = leg_pace(run, leg)
    helper = str(run.today.get("helper") or "")
    mode = rules.pace_mode(pace, "Survival", helped=bool(helper))
    check = _check("Wisdom (Survival)", "Wisdom", dc, who, skill="Survival", mode=mode)
    asked = run.name(who[0]) if who else "the navigator"
    text = f"{terrain.name}: ask {asked} for a Wisdom (Survival) check."
    return Draft(
        "navigation",
        title,
        text,
        {"check": check, "terrain": leg.terrain},
        status="open",
        hour=run.today.get("hour"),
        leg_id=leg.id,
    )


def _after_navigation(run: _Run, step: JourneyStep, passed: dict[str, bool]) -> list[Draft]:
    leg = run.db.get(JourneyLeg, step.leg_id) if step.leg_id else None
    if leg is None:
        return []
    data = dict(step.data)
    if all(passed.values()) and passed:
        step.text += "\nOn course."
        return []
    rolled = run.roll(rules.NAVIGATION_DELAY_DIE)
    percent = rules.navigation_delay(rolled.total)
    before = leg.length
    leg.delay_percent += percent
    after = leg.length
    data["delay"] = {
        "die": rolled.die,
        "faces": rolled.faces,
        "percent": percent,
        "miles_before": round(before, 2),
        "miles_after": round(after, 2),
    }
    step.data = data
    grown = _miles(after - before)
    step.text += f"\nLost ({rolled.die}: {rolled.total}): the leg grows by {percent} % (+{grown})."
    return []


def _foraging(run: _Run, leg: JourneyLeg) -> Draft | None:
    forager = jr.traveller(run.party, str(run.settings.get("forager") or ""))
    if forager is None:
        return None
    terrain = run.data.terrains[leg.terrain]
    pace = leg_pace(run, leg)
    check = _check(
        "Wisdom (Survival)",
        "Wisdom",
        terrain.foraging_dc,
        [forager["id"]],
        skill="Survival",
        mode=rules.pace_mode(pace, "Survival"),
    )
    return Draft(
        "foraging",
        f"Foraging: Wisdom (Survival) DC {terrain.foraging_dc}",
        f"{terrain.name}: ask {forager['name']} for a Wisdom (Survival) check.",
        {"check": check},
        status="open",
        hour=run.today.get("hour"),
        leg_id=leg.id,
    )


def _after_foraging(run: _Run, step: JourneyStep, passed: dict[str, bool]) -> list[Draft]:
    leg = run.db.get(JourneyLeg, step.leg_id) if step.leg_id else None
    if leg is None:
        return []
    if not any(passed.values()):
        leg.forage = {"food_lb": 0, "water_gal": 0}
        step.text += "\nNothing found."
        return []
    forager = jr.traveller(run.party, step.data["check"]["who"][0]) or {}
    wis = int(forager.get("wis_mod") or 0)
    food, water = run.roll("1d6"), run.roll("1d6")
    pounds, gallons = rules.forage_yield(food.total, wis), rules.forage_yield(water.total, wis)
    leg.forage = {"food_lb": pounds, "water_gal": gallons}
    data = dict(step.data)
    data["yield"] = {
        "food": food.faces,
        "water": water.faces,
        "wis_mod": wis,
        "food_lb": pounds,
        "water_gal": gallons,
    }
    step.data = data
    step.text += (
        f"\nFood (1d6: {food.total}, WIS {wis:+d}): {pounds} lb. per day; "
        f"water (1d6: {water.total}, WIS {wis:+d}): {gallons} gallons per day, "
        "every day of this leg."
    )
    return []


# Road: tables, encounters, obstacles ------------------------------------------------------------


def _hostile(data: dict[str, Any]) -> bool:
    return bool(data.get("hostile"))


def _attitude(run: _Run, die: str) -> dict[str, Any]:
    table = run.data.attitude or {}
    rolled = run.roll(die or str(table.get("die") or "1d12"))
    entry = rules.entry_for(table.get("entries") or [], rolled.total) or {}
    return {
        "die": rolled.die,
        "faces": rolled.faces,
        "total": rolled.total,
        "key": entry.get("key", ""),
        "label": entry.get("text", ""),
    }


def _side_roll(run: _Run, table: dict[str, Any]) -> dict[str, Any] | None:
    if not table:
        return None
    rolled = run.roll(str(table.get("die") or "1d6"))
    entry = rules.entry_for(table.get("entries") or [], rolled.total) or {}
    return {"die": rolled.die, "total": rolled.total, "text": entry.get("text", "")}


def draw_for(run: _Run, leg: JourneyLeg, spec: dict[str, Any], level: str) -> road_tables.Draw:
    settings = run.encounter_settings()
    terrain = run.data.terrains[leg.terrain]
    habitats = list(spec.get("habitats") or terrain.habitats)
    max_cr = spec.get("max_cr")
    try:
        max_value = float(eval_cr(max_cr)) if max_cr not in (None, "") else None
    except ValueError:
        max_value = None
    return road_tables.draw(
        run.db,
        run.rng,
        habitats=habitats,
        levels=jr.levels(run.party),
        level=str(spec.get("difficulty") or level),
        types=list(spec.get("types") or []) or None,
        include_any=bool(settings.get("include_any")),
        max_cr=max_value,
        exclude_above_level=bool(settings.get("exclude_above_level", True)),
        exclude_legendary=bool(settings.get("exclude_legendary", True)),
        per_character=int(settings.get("per_character") or 2),
    )


def eval_cr(value: object) -> float:
    from app.services.monsters import monster_rules

    return monster_rules.cr_value(str(value))


def _fixed_groups(run: _Run, entry: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    groups, notes = [], []
    for item in entry.get("monsters") or []:
        monster = monsters.get_monster(run.db, str(item.get("key") or ""))
        if monster is None:
            notes.append(f"Unknown monster key {item.get('key')}.")
            continue
        count = run.roll(str(item.get("count") or "1")).total
        groups.append(road_tables.group_of(monster, max(min(count, monsters.MAX_COPIES), 1)))
    for name, model in (("npc", Npc), ("role", NpcRole)):
        key = str(entry.get(name) or "")
        if not key:
            continue
        row = run.db.scalar(select(model).where(model.key == key))
        block = run.db.get(AppStatBlock, row.stat_block_id) if row and row.stat_block_id else None
        if block is None:
            notes.append(f"{name.upper()} {key} has no stat block.")
            continue
        groups.append(
            {
                "stat_block_id": block.id,
                "name": block.name,
                "count": 1,
                "xp": 0,
                "cr": block.challenge or "",
            }
        )
    return groups, notes


def _encounter(
    run: _Run, leg: JourneyLeg, entry: dict[str, Any], source: str, level: str | None = None
) -> Draft:
    settings = run.encounter_settings()
    level = level or str(settings.get("difficulty") or "low")
    terrain = run.data.terrains[leg.terrain]
    data: dict[str, Any] = {"source": source, "text": str(entry.get("text") or "")}
    notes: list[str] = []
    if entry.get("monsters") or entry.get("npc") or entry.get("role"):
        groups, notes = _fixed_groups(run, entry)
        data.update(
            {
                "groups": groups,
                "budget": 0,
                "difficulty": level,
                "habitats": [],
                "message": " ".join(notes),
            }
        )
        data["draw_params"] = None
    else:
        spec = dict(entry.get("draw") or {})
        result = draw_for(run, leg, spec, level)
        data.update(result.as_data())
        data["draw_params"] = {**spec, "difficulty": result.difficulty}
    if terrain.distance_dice:
        rolled = run.roll(terrain.distance_dice)
        data["distance"] = {
            "die": rolled.die,
            "faces": rolled.faces,
            "feet": rolled.total * terrain.distance_multiplier,
            "multiplier": terrain.distance_multiplier,
        }
    attitude = _attitude(run, str(entry.get("attitude_die") or ""))
    data["attitude"] = attitude
    data["hostile"] = attitude["key"] == HOSTILE
    if entry.get("personality"):
        data["personality"] = _side_roll(run, run.data.personality)
    if entry.get("relationship"):
        data["relationship"] = _side_roll(run, run.data.relationship)
    data["staging"] = str(entry.get("staging") or "")
    best = max(run.characters(), key=lambda t: int(t.get("passive_perception") or 0), default=None)
    if best is not None:
        pace = leg_pace(run, leg)
        data["passive"] = {
            "name": best["name"],
            "value": rules.passive_with_pace(
                int(best.get("passive_perception") or 10),
                pace,
                run.data.passive_advantage,
                run.data.passive_disadvantage,
            ),
            "pace": pace,
        }
    names = ", ".join(f"{g['count']} × {g['name']}" for g in data.get("groups") or [])
    title = f"Encounter: {names}" if names else "Encounter"
    lines = [source]
    if data["text"]:
        lines.append(data["text"])
    if data.get("message"):
        lines.append(data["message"])
    lines.append(f"Attitude ({attitude['die']}: {attitude['total']}): {attitude['label']}")
    return Draft(
        "encounter",
        title,
        "\n".join(lines),
        data,
        status="open",
        hour=run.today.get("hour"),
        leg_id=leg.id,
    )


def _hazard_lines(run: _Run, key: str) -> dict[str, Any] | None:
    item = run.data.hazards.get(key) or run.data.effects.get(key)
    if item is None:
        return None
    band = rules.level_band(max(jr.levels(run.party) or [1]), run.data.level_bands)
    lines = []
    for name, value in item.items():
        if name in ("key", "name", "source", "threat"):
            continue
        if isinstance(value, dict) and band in value:
            value = value[band]
        if isinstance(value, dict):
            value = ", ".join(f"{k}: {v}" for k, v in value.items())
        lines.append([name.replace("_", " ").capitalize(), str(value)])
    threat = (item.get("threat") or {}).get(band, "")
    return {"name": item.get("name", key), "band": band, "threat": threat, "lines": lines}


def _who_for(run: _Run, check: dict[str, Any]) -> list[str]:
    people = run.characters()
    if check.get("group"):
        return [t["id"] for t in people]
    if not people:
        return []
    best = max(
        people,
        key=lambda t: jr.bonus_for(
            t, check["ability"], check.get("skill", ""), check.get("kind", "check")
        ),
    )
    return [best["id"]]


def _entry_check(run: _Run, leg: JourneyLeg, raw: dict[str, Any]) -> dict[str, Any]:
    ability, skill = str(raw.get("ability")), str(raw.get("skill") or "")
    kind = str(raw.get("kind") or "check")
    check = _check(
        check_label(ability, skill, kind),
        ability,
        int(raw["dc"]),
        [],
        skill=skill,
        kind=kind,
        group=bool(raw.get("group")),
    )
    check["who"] = _who_for(run, check)
    if skill:
        check["mode"] = rules.pace_mode(leg_pace(run, leg), skill)
    return check


def _obstacle(
    run: _Run, leg: JourneyLeg, entry: dict[str, Any], source: str
) -> Draft | list[Draft]:
    data: dict[str, Any] = {"source": source, "text": str(entry.get("text") or ""), "entry": entry}
    if entry.get("hazard"):
        data["hazard"] = _hazard_lines(run, str(entry["hazard"]))
    lines = [source]
    if data["text"]:
        lines.append(data["text"])
    hour = run.today.get("hour")
    if isinstance(entry.get("check"), dict):
        check = _entry_check(run, leg, entry["check"])
        data["check"] = check
        who = ", ".join(run.name(t) for t in check["who"]) or "the party"
        lines.append(f"Ask {who} for {check['label']} DC {check['dc']}.")
        data["hostile"] = entry.get("consequence") == "combat_encounter"
        return Draft(
            "obstacle",
            f"Obstacle: {check['label']} DC {check['dc']}",
            "\n".join(lines),
            data,
            status="open",
            hour=hour,
            leg_id=leg.id,
        )
    draft = Draft("obstacle", "Obstacle", "\n".join(lines), data, hour=hour, leg_id=leg.id)
    extra = _consequence(run, leg, entry, [t["id"] for t in run.characters()], draft)
    return [draft, *extra]


def _consequence(
    run: _Run, leg: JourneyLeg, entry: dict[str, Any], failed: list[str], draft: Draft | JourneyStep
) -> list[Draft]:
    """Apply an obstacle's consequence to the travellers who failed (or everyone, no check)."""
    kind = str(entry.get("consequence") or "")
    lines: list[str] = []
    extra: list[Draft] = []
    if not failed or not kind:
        return []
    if kind == "delay":
        rolled = run.roll(str(entry.get("delay_hours") or "1"))
        run.today["hour"] = float(run.today.get("hour") or 0) + rolled.total
        lines.append(f"Delay ({rolled.die}: {rolled.total}): {rolled.total} hours of march lost.")
    elif kind == "damage":
        damage = str(entry.get("damage") or "")
        if damage in ("nuisance", "deadly"):
            band = rules.level_band(max(jr.levels(run.party) or [1]), run.data.level_bands)
            value = (run.data.severity.get(band) or {}).get(damage, "")
            lines.append(
                f"Damage ({damage}, levels {band}): {value} for "
                + ", ".join(run.name(t) for t in failed)
                + "."
            )
        else:
            lines.append(f"Damage: {damage} for " + ", ".join(run.name(t) for t in failed) + ".")
    elif kind == "exhaustion_levels":
        levels = int(entry.get("exhaustion") or 1)
        for traveller_id in failed:
            _add_exhaustion(run, traveller_id, levels)
        lines.append(f"+{levels} Exhaustion: " + ", ".join(run.name(t) for t in failed) + ".")
    elif kind == "other_condition":
        lines.append(
            f"{entry.get('condition') or 'Condition'}: "
            + ", ".join(run.name(t) for t in failed)
            + "."
        )
    elif kind == "combat_encounter":
        lines.append("It turns into a fight.")
        extra.append(_encounter(run, leg, {**entry, "attitude_die": "1"}, "From the obstacle"))
        extra[-1].data["hostile"] = True
    draft.text = (draft.text + "\n" + "\n".join(lines)).strip()
    return extra


def _discovery(run: _Run, leg: JourneyLeg, entry: dict[str, Any], source: str) -> Draft:
    data: dict[str, Any] = {"source": source, "text": str(entry.get("text") or ""), "entry": entry}
    place_key = str(entry.get("place") or "")
    if place_key:
        data["place"] = place_key
    lines = [source, data["text"]] if data["text"] else [source]
    hour = run.today.get("hour")
    if isinstance(entry.get("check"), dict):
        check = _entry_check(run, leg, entry["check"])
        data["check"] = check
        lines.append(
            f"Found only on a success: ask {', '.join(run.name(t) for t in check['who'])} "
            f"for {check['label']} DC {check['dc']}."
        )
        return Draft(
            "discovery",
            f"Discovery: {check['label']} DC {check['dc']}",
            "\n".join(lines),
            data,
            status="open",
            hour=hour,
            leg_id=leg.id,
        )
    return Draft("discovery", "Discovery", "\n".join(lines), data, hour=hour, leg_id=leg.id)


def _from_entry(run: _Run, leg: JourneyLeg, entry: dict[str, Any], source: str) -> list[Draft]:
    kind = str(entry.get("kind") or "nothing")
    hour = run.today.get("hour")
    if kind == "encounter":
        return [_encounter(run, leg, entry, source)]
    if kind == "obstacle":
        result = _obstacle(run, leg, entry, source)
        return result if isinstance(result, list) else [result]
    if kind == "discovery":
        return [_discovery(run, leg, entry, source)]
    if kind == "event":
        return [
            Draft(
                "event",
                "Event",
                "\n".join(x for x in (source, str(entry.get("text") or "")) if x),
                {"source": source, "text": str(entry.get("text") or "")},
                hour=hour,
                leg_id=leg.id,
            )
        ]
    return [
        Draft(
            "nothing",
            "Nothing notable",
            source,
            {"source": source},
            attention=False,
            hour=hour,
            leg_id=leg.id,
        )
    ]


def _road(run: _Run, leg: JourneyLeg, when: str = "travel") -> list[Draft]:
    """One roll on the road table of the leg, or the fallback chance."""
    settings = run.encounter_settings()
    table = None
    if settings.get("use_tables"):
        regions = road_tables.ancestors(run.db, leg.region_place_id)
        table = road_tables.choose_table(run.data, leg.terrain, regions)
        if when == "night":
            night_key = run.data.settings.night_table
            table = run.data.table(night_key) if night_key else table
    if table is not None:
        used = set(run.state.get("used_once") or [])
        rolled, entry = road_tables.roll_entry(table, run.rng, used)
        if entry.get("once"):
            run.state["used_once"] = [*used, road_tables.entry_id(table, entry)]
        source = f"Road table « {table.name} » ({rolled.die}: {rolled.total})"
        entry_when = str(entry.get("when") or "travel")
        if entry_when == "any":
            entry_when = ("travel", "camp", "night")[run.roll("1d3").total - 1]
            source += f", 1d3 for the moment: {entry_when}"
        if entry_when != when and when == "travel" and entry_when in ("camp", "night"):
            run.today.setdefault("deferred", []).append(
                {"when": entry_when, "entry": entry, "source": source}
            )
            return []
        return _from_entry(run, leg, entry, source)
    fallback = settings.get("fallback")
    if not fallback:
        return [
            Draft(
                "nothing",
                "Nothing notable",
                "No road table, and the fallback chance is Never.",
                {},
                attention=False,
                hour=run.today.get("hour"),
                leg_id=leg.id,
            )
        ]
    rolled = run.roll(str(fallback["die"]))
    low, high = fallback["on"]
    source = f"Fallback chance ({rolled.die}: {rolled.total}, an encounter on {low}" + (
        f"-{high})" if high != low else ")"
    )
    if low <= rolled.total <= high:
        level = str(settings.get("difficulty") or "low")
        return [_encounter(run, leg, {"kind": "encounter"}, source, level)]
    return [
        Draft(
            "nothing",
            "Nothing notable",
            source,
            {"source": source},
            attention=False,
            hour=run.today.get("hour"),
            leg_id=leg.id,
        )
    ]


# Arrival, end of march, forced march ------------------------------------------------------------


def _end_label(leg: JourneyLeg) -> str:
    if leg.end_place is not None:
        return leg.end_place.name
    if leg.end_text:
        return leg.end_text
    journey = leg.journey
    if journey is not None and journey.legs and leg is journey.legs[-1]:
        if journey.destination_place is not None:
            return journey.destination_place.name
        if journey.destination_text:
            return journey.destination_text
    return f"the end of leg {leg.position}" + (f" ({leg.label})" if leg.label else "")


def _arrive(run: _Run, leg: JourneyLeg) -> list[Draft]:
    hour = run.today.get("hour")
    if leg.hidden_destination and not run.today.get(f"found_{leg.id}"):
        terrain = run.data.terrains[leg.terrain]
        people = run.characters()
        best = max(people, key=lambda t: int(t.get("perception") or 0), default=None)
        check = _check(
            "Wisdom (Perception)",
            "Wisdom",
            terrain.search_dc,
            [best["id"]] if best else [],
            skill="Perception",
            mode=rules.pace_mode(leg_pace(run, leg), "Perception"),
        )
        return [
            Draft(
                "arrival",
                f"Search: Wisdom (Perception) DC {terrain.search_dc}",
                f"{_end_label(leg)} is hidden: ask {best['name'] if best else 'the party'} "
                "for a Wisdom (Perception) check.",
                {"check": check, "search": True},
                status="open",
                hour=hour,
                leg_id=leg.id,
            )
        ]
    leg.status = "done"
    leg.miles_done = leg.length
    data: dict[str, Any] = {"place_id": leg.end_place_id}
    following = run.current_leg()
    if following is None:
        run.journey.status = "arrived"
        run.journey.ended_at = datetime.now(UTC)
        run.today["road_done"] = True
        run.today["pushed"] = 0
        run.today["push_decided"] = True
        run.today["deferred"] = []
        run.state["phase"] = "evening"
        data["final"] = True
        return [
            Draft(
                "arrival",
                f"Arrived: {_end_label(leg)}",
                f"Hour {_hour(hour)} of the march: the journey is over.",
                data,
                hour=hour,
                leg_id=leg.id,
            )
        ]
    following.status = "current"
    return [
        Draft(
            "arrival",
            f"Reached {_end_label(leg)}",
            f"Hour {_hour(hour)} of the march; next leg: "
            f"{following.label or run.data.terrains[following.terrain].name}.",
            data,
            hour=hour,
            leg_id=leg.id,
        )
    ]


def _hour(value: object) -> str:
    number = float(value or 0)
    return f"{number:g}" if number == int(number) else f"{number:.1f}"


def _end_of_march(run: _Run, leg: JourneyLeg) -> Draft:
    left = leg.length - leg.miles_done
    hours = run.today.get("march_hours")
    return Draft(
        "end_of_march",
        f"End of the march: {hours} hours",
        f"{hours} hours of march done; {_miles(left)} left on this leg.",
        {"left": round(left, 2)},
        status="open",
        hour=run.today.get("hour"),
        leg_id=leg.id,
    )


def _forced_march(run: _Run, leg: JourneyLeg | None, extra: int) -> Draft:
    marched = int(run.today.get("march_hours") or 8) + extra
    dc = rules.forced_march_dc(marched, int(run.today.get("march_hours") or 8))
    who = [t["id"] for t in run.party]
    check = _check("Constitution Saving Throw", "Constitution", dc, who, kind="save")
    return Draft(
        "forced_march",
        f"Forced march, hour {marched}: Constitution Saving Throw DC {dc}",
        "Every traveller saves; a failure gives 1 level of Exhaustion. Mounts and "
        "companions are rolled by the app.",
        {"check": check, "extra": extra},
        status="open",
        hour=run.today.get("hour"),
        leg_id=leg.id if leg else None,
    )


# Evening: exposure, camp, night, rest, summary --------------------------------------------------


def _exposure(run: _Run) -> Draft | None:
    kinds = run.today.get("exposure") or []
    if not kinds:
        return None
    key = kinds[0]
    hours = max(round(float(run.today.get("hour") or 0)), 1)
    effect = run.data.weather_effects.get(key) or {}
    save = effect.get("save") or {}
    who, auto = [], []
    for t in run.party:
        resistant = t.get("resist_cold") if key == "extreme_cold" else t.get("resist_heat")
        who.append(t["id"])
        if resistant:
            auto.append(t["id"])
    if key == "extreme_cold":
        dcs = [int(save.get("dc") or 10)] * hours
    else:
        dcs = [rules.heat_dc(hour) for hour in range(1, hours + 1)]
    check = _check("Constitution Saving Throw", "Constitution", dcs[0], who, kind="save")
    check["auto_success"] = auto
    check["dcs"] = dcs
    check["modes"] = {
        t["id"]: "disadvantage" for t in run.party if key == "extreme_heat" and t.get("heavy_armor")
    }
    name = str(effect.get("name") or key)
    dc_text = f"DC {dcs[0]}" if key == "extreme_cold" else f"DC {dcs[0]} to DC {dcs[-1]}"
    return Draft(
        "exposure",
        f"{name}: {hours} hourly Constitution Saving Throws",
        f"One save per hour of march ({dc_text}); each failure gives 1 level of Exhaustion.",
        {"check": check, "effect": key, "hours": hours},
        status="open",
        hour=run.today.get("hour"),
    )


def _camp(run: _Run) -> Draft:
    hours = _hour(run.today.get("hour") or 0)
    if not run.supplies.get("tracked"):
        return Draft(
            "camp",
            "Camp",
            f"Camp made after {hours} hours of march.",
            {},
            attention=False,
            hour=run.today.get("hour"),
        )
    leg = run.last_leg()
    forage = dict(leg.forage) if leg is not None and leg.forage else {}
    pool_food = float(forage.get("food_lb") or 0)
    water_free = leg is not None and leg.water_available
    pool_water = float(forage.get("water_gal") or 0)
    rations = float(run.supplies.get("rations_days") or 0)
    feed = float(run.supplies.get("feed_days") or 0)
    water = float(run.supplies.get("water_gallons") or 0)
    lines = [f"Camp made after {hours} hours of march."]
    shortages: list[str] = []
    malnourished: list[str] = []
    for t in run.party:
        food_need, water_need = run.data.needs.get(str(t.get("size")), (1.0, 1.0))
        eaten = min(pool_food, food_need)
        pool_food -= eaten
        if t.get("kind") == "mount":
            if eaten < food_need and feed >= 1:
                feed -= 1
                eaten = food_need
        elif eaten < food_need:
            take = min(rations, food_need - eaten)
            rations -= take
            eaten += take
        drunk = water_need if water_free else min(pool_water, water_need)
        if not water_free:
            pool_water -= drunk
            if drunk < water_need:
                take = min(water, water_need - drunk)
                water -= take
                drunk += take
        meal = rules.meal(eaten, food_need, drunk, water_need)
        if meal.full:
            t["exhaustion_locked"] = 0
            t["days_without_food"] = 0
            continue
        if meal.dehydrated:
            _add_exhaustion(run, t["id"], 1, locked=True)
            shortages.append(f"{t['name']}: not enough water, +1 Exhaustion")
        if meal.starving:
            t["days_without_food"] = int(t.get("days_without_food") or 0) + 1
            gained = rules.starvation_exhaustion(t["days_without_food"])
            _add_exhaustion(run, t["id"], gained, locked=True)
            shortages.append(
                f"{t['name']}: day {t['days_without_food']} without food"
                + (", +1 Exhaustion" if gained else "")
            )
        elif meal.malnourished:
            t["days_without_food"] = 0
            malnourished.append(t["id"])
            shortages.append(f"{t['name']}: less than half a day's food")
        else:
            t["days_without_food"] = 0
    run.supplies.update(
        {
            "rations_days": round(rations, 2),
            "feed_days": round(feed, 2),
            "water_gallons": round(water, 2),
        }
    )
    lines.append(
        f"Supplies left: {_days(rations)} of Rations, {_days(feed)} of Feed, "
        f"{water:g} gallons of water."
    )
    lines.extend(shortages)
    data: dict[str, Any] = {"shortages": shortages}
    if malnourished:
        check = _check(
            "Constitution Saving Throw",
            "Constitution",
            rules.MALNUTRITION_DC,
            malnourished,
            kind="save",
        )
        data["check"] = check
        lines.append(
            f"Malnutrition: Constitution Saving Throw DC {rules.MALNUTRITION_DC}; "
            "a failure gives 1 level of Exhaustion."
        )
        return Draft(
            "camp",
            "Camp: malnutrition saves",
            "\n".join(lines),
            data,
            status="open",
            hour=run.today.get("hour"),
        )
    return Draft(
        "camp",
        "Camp",
        "\n".join(lines),
        data,
        attention=bool(shortages),
        hour=run.today.get("hour"),
    )


def _days(value: float) -> str:
    return f"{value:g} day" + ("" if value == 1 else "s")


def _night(run: _Run) -> list[Draft]:
    drafts: list[Draft] = []
    leg = run.last_leg()
    if leg is None:
        return drafts
    for item in [d for d in run.today.get("deferred") or [] if d["when"] == "night"]:
        drafts.extend(_from_entry(run, leg, item["entry"], item["source"] + " (at night)"))
    if run.encounter_settings().get("night_roll"):
        drafts.extend(_road(run, leg, "night"))
    for draft in drafts:
        draft.hour = None
        if draft.kind == "encounter":
            hour = run.roll("1d8").total
            rest = run.today.setdefault("rest", {"interruptions": 0})
            rest["interruptions"] = int(rest.get("interruptions") or 0) + 1
            note = f"It comes at hour {hour} of the night: the Long Rest is interrupted"
            note += (
                "; with 1 hour or more of rest the travellers get the benefits of a Short Rest."
                if hour > 1
                else "."
            )
            draft.text += "\n" + note
            draft.data["night_hour"] = hour
    if not drafts and run.encounter_settings().get("night_roll"):
        drafts.append(Draft("night", "Night", "A quiet night.", {}, attention=False))
    for draft in drafts:
        if draft.kind == "nothing":
            draft.kind, draft.title = "night", "Night"
    return drafts


def _rest(run: _Run) -> Draft:
    interruptions = int((run.today.get("rest") or {}).get("interruptions") or 0)
    lines = []
    for t in run.party:
        before = int(t.get("exhaustion") or 0)
        after = rules.after_long_rest(before, int(t.get("exhaustion_locked") or 0))
        t["exhaustion"] = after
        if before != after:
            lines.append(f"{t['name']}: Exhaustion {before} → {after}")
        elif before and after == before:
            lines.append(f"{t['name']}: Exhaustion {before} stays (food or water first)")
    hours = 8 + interruptions
    text = f"Long Rest completed ({hours} hours" + (
        f", {interruptions} interruption{'s' if interruptions > 1 else ''})"
        if interruptions
        else ")"
    )
    return Draft("rest", "Long Rest", "\n".join([text, *lines]), {"hours": hours}, attention=False)


def summary_text(run: _Run) -> str:
    steps = [s for s in run.journey.steps if s.day == run.day and s.kind != "summary"]
    legs = {leg.id: leg for leg in run.journey.legs}
    terrains = []
    for step in steps:
        leg = legs.get(step.leg_id) if step.leg_id else None
        if leg is not None:
            name = run.data.terrains[leg.terrain].name
            if name not in terrains:
                terrains.append(name)
    pace = run.today.get("pace")
    head = f"Day {run.day}: {_miles(float(run.today.get('miles') or 0))}"
    detail = ", ".join(terrains)
    if pace:
        detail += (", " if detail else "") + f"{run.data.pace(pace).name} pace"
    parts = [f"{head} ({detail})" if detail else head]
    weather = run.today.get("weather") or {}
    if weather:
        parts.append("weather: " + weather_brief(weather))
    words = {"success": "passed", "failure": "failed", "mixed": "mixed"}
    for step in steps:
        if step.kind in ("navigation", "foraging") and step.outcome:
            parts.append(f"{step.kind} {words.get(step.outcome, step.outcome)}")
        elif step.kind == "encounter":
            attitude = (step.data.get("attitude") or {}).get("label") or ""
            what = step.title.removeprefix("Encounter: ")
            prepared = (
                f", prepared as « {step.data.get('encounter_name')} »" if step.encounter_id else ""
            )
            parts.append(f"{what} ({attitude}{prepared})")
        elif step.kind in ("obstacle", "discovery", "event", "arrival"):
            parts.append(step.title)
    tired = [f"{t['name']} {t['exhaustion']}" for t in run.party if int(t.get("exhaustion") or 0)]
    if tired:
        parts.append("Exhaustion: " + ", ".join(tired))
    if run.supplies.get("tracked"):
        parts.append(f"supplies: {_days(float(run.supplies.get('rations_days') or 0))} of Rations")
    return "; ".join(parts) + "."


def _summary(run: _Run) -> Draft:
    return Draft("summary", f"Day {run.day} summary", summary_text(run), {}, attention=False)


# The loop -----------------------------------------------------------------------------------------


def _leg_beats(run: _Run, leg: JourneyLeg) -> list[Draft] | None:
    """Once per leg (kept across days in the state): navigation, foraging, the stage roll."""
    done = run.state.setdefault("leg_beats", {})
    beats = done.setdefault(str(leg.id), [])
    if leg.status == "planned":
        leg.status = "current"
    if "navigation" not in beats:
        beats.append("navigation")
        if not leg.navigated:
            return [_navigation(run, leg)]
    if "foraging" not in beats:
        beats.append("foraging")
        if not leg.forage:
            draft = _foraging(run, leg)
            if draft is not None:
                return [draft]
    scope = run.encounter_settings().get("scope") or run.data.settings.scope
    if "road" not in beats and scope == "per_journey_stage":
        beats.append("road")
        drafts = _road(run, leg)
        if drafts:
            return drafts
    return None


def _travel(run: _Run) -> list[Draft] | None:
    today = run.today
    leg = run.current_leg()
    if leg is None:
        run.state["phase"] = "evening"
        return None
    hour = float(today.get("hour") or 0)
    available = float(today.get("march_hours") or 8) + float(today.get("pushed") or 0)
    searching = today.get("search_pending") == leg.id
    if searching and hour < available:
        today["search_pending"] = None
        today["hour"] = min(hour + 1, available)
        return _arrive(run, leg)
    if hour < available:
        beats = _leg_beats(run, leg)
        if beats is not None:
            return beats
    speed = leg_speed(run, leg)
    burst = _burst(run)
    remaining = max(leg.length - leg.miles_done, 0)
    arrive_at = hour + rules.hours_to_cover(speed.mph, hour, remaining, burst=burst)
    events: list[tuple[float, int, str, int]] = []
    if not today.get("road_done") and today.get("road_hour") is not None:
        events.append((float(today["road_hour"]), 0, "road", 0))
    if not searching:
        events.append((arrive_at, 1, "arrive", 0))
    for extra in range(1, int(today.get("pushed") or 0) + 1):
        if extra not in (today.get("forced_done") or []):
            events.append((float(today.get("march_hours") or 8) + extra, 2, "forced", extra))
    events.append((available, 3, "end", 0))
    at, _order, kind, extra = min(events)
    at = max(at, hour)
    if kind != "end" or at > hour:
        moved = rules.miles_between(speed.mph, hour, at, burst=burst)
        moved = min(moved, remaining)
        leg.miles_done = min(leg.miles_done + moved, leg.length)
        run.journey.miles_done = round(run.journey.miles_done + moved, 3)
        today["miles"] = float(today.get("miles") or 0) + moved
        today["hour"] = at
    if kind == "road":
        today["road_done"] = True
        return _road(run, leg) or []
    if kind == "arrive":
        return _arrive(run, leg)
    if kind == "forced":
        today.setdefault("forced_done", []).append(extra)
        return [_forced_march(run, leg, extra)]
    if not today.get("push_decided"):
        today["push_decided"] = True
        return [_end_of_march(run, leg)]
    run.state["phase"] = "evening"
    return None


def _evening(run: _Run) -> list[Draft] | None:
    today = run.today
    if not today.get("exposure_done"):
        today["exposure_done"] = True
        draft = _exposure(run)
        if draft is not None:
            return [draft]
    if not today.get("camp_done"):
        today["camp_done"] = True
        drafts: list[Draft] = []
        leg = run.last_leg()
        for item in [d for d in today.get("deferred") or [] if d["when"] == "camp"]:
            if leg is not None:
                drafts.extend(_from_entry(run, leg, item["entry"], item["source"] + " (at camp)"))
        return [*drafts, _camp(run)]
    if not today.get("night_done"):
        today["night_done"] = True
        drafts = _night(run)
        if drafts:
            return drafts
    if not today.get("rest_done"):
        today["rest_done"] = True
        return [_rest(run)]
    run.state["phase"] = "done"
    return [_summary(run)]


def _next(run: _Run) -> list[Draft] | None:
    """The next beat's drafts; None = nothing more to run now (journey over)."""
    phase = run.state["phase"]
    if phase == "done":
        if run.journey.status != "active":
            return None
        run.state["day"] = run.day + 1
        run.state["phase"] = "dawn"
        phase = "dawn"
    if phase == "dawn":
        if run.journey.status != "active":
            return None
        run.state["phase"] = "morning"
        return [_morning(run)]
    if phase == "travel":
        return _travel(run)
    if phase == "evening":
        return _evening(run)
    return None


def _auto_resolve(run: _Run, step: JourneyStep) -> bool:
    """Next Day settles an open step itself when the settings allow it. False = stop here."""
    next_day = run.settings.get("next_day") or {}
    if step.kind == "morning":
        _apply(run, step, "setoff", {})
        return True
    if step.kind == "end_of_march":
        push = int(next_day.get("push_hours") or 0)
        _apply(run, step, "push" if push else "camp", {"heures": str(push)})
        return True
    if (
        step.kind in ("encounter", "obstacle")
        and _hostile(step.data)
        and next_day.get("stop_on_hostile", True)
    ):
        return False
    if step.kind == "encounter":
        step.status, step.rolled_by = "done", "app"
        step.text += "\nNot stopped by Next Day: play it at the table if you wish."
        return True
    if "check" in step.data and next_day.get("app_rolls", True):
        _apply(run, step, "app", {})
        return True
    return False


def advance(
    db: Session, journey: Journey, data: TravelData, mode: str, rng: random.Random
) -> list[JourneyStep]:
    if mode not in MODES:
        raise jr.TravelError("mode")
    if journey.status != "active":
        raise jr.TravelError("over")
    run = _Run(db, journey, data, rng)
    undo = jr.snapshot(journey)
    open_step = jr.open_step(journey)
    if open_step is not None and mode == "interaction":
        raise jr.TravelError("open_step")
    guard = 0
    first = True
    while guard < 200:
        guard += 1
        open_step = jr.open_step(journey)
        if open_step is not None:
            if mode == "interaction" or not _auto_resolve(run, open_step):
                break
            continue
        drafts = _next(run)
        if drafts is None:
            if run.state["phase"] in ("travel", "evening") and journey.status == "active":
                continue
            break
        stop = False
        for draft in drafts:
            run.add(draft, undo if first else None)
            first = False
            if mode == "interaction" and draft.attention:
                stop = True
            if mode == "jour" and draft.kind == "summary":
                stop = True
        if stop:
            break
        if journey.status != "active" and run.state["phase"] == "done":
            break
    run.state["last_advance"] = [step.id for step in run.created]
    run.save()
    db.flush()
    return run.created


# Resolving an open step ---------------------------------------------------------------------


def _apply(run: _Run, step: JourneyStep, issue: str, form: Mapping[str, Any]) -> list[Draft]:
    extra: list[Draft] = []
    if step.kind == "morning":
        return _set_off(run, step, form)
    if step.kind == "end_of_march":
        if issue == "push":
            hours = min(max(jr._int(form.get("heures"), 1), 1), 4)
            run.today["pushed"] = hours
            step.text += f"\nPush on {hours} more hour{'s' if hours > 1 else ''}."
            step.outcome = ""
        else:
            run.today["pushed"] = 0
            step.text += "\nMake camp."
        step.status = "done"
        return []
    if step.kind == "encounter":
        if issue not in ("played", "avoided", "skip"):
            raise jr.TravelError("issue")
        step.status = "done"
        step.outcome = "" if issue == "skip" else issue
        note = " ".join(str(form.get("note") or "").split())[:300]
        if note:
            step.text += f"\nNote: {note}"
        return []
    if "check" not in step.data:
        step.status = "done"
        return []
    if issue not in ("success", "failure", "app", "players"):
        raise jr.TravelError("issue")
    if step.kind == "exposure":
        return _settle_exposure(run, step, issue, form)
    passed = _settle_check(run, step, issue, form)
    step.status = "done"
    results = step.data.get("results") or {}
    step.text += "\n" + _roll_line(step.data["check"], results, run)
    failed = [tid for tid, ok in passed.items() if not ok]
    leg = run.db.get(JourneyLeg, step.leg_id) if step.leg_id else run.current_leg()
    if step.kind == "navigation":
        extra = _after_navigation(run, step, passed)
    elif step.kind == "foraging":
        extra = _after_foraging(run, step, passed)
    elif step.kind == "arrival":
        if failed and leg is not None:
            run.today["search_pending"] = leg.id
            step.text += "\nNot found: the party searches one more hour, then asks again."
        elif leg is not None:
            run.today[f"found_{leg.id}"] = True
            step.text += "\nFound."
            extra = _arrive(run, leg)
    elif step.kind == "obstacle" and leg is not None:
        extra = _consequence(run, leg, step.data.get("entry") or {}, failed, step)
    elif step.kind == "discovery":
        step.text += "\nFound." if not failed else "\nNot found."
    elif step.kind == "tracking":
        step.text += "\nOn the trail." if not failed else "\nThe trail is lost."
    elif step.kind in ("forced_march", "camp"):
        for traveller_id in failed:
            _add_exhaustion(run, traveller_id, 1, locked=step.kind == "camp")
        if failed:
            step.text += "\n+1 Exhaustion: " + ", ".join(run.name(t) for t in failed) + "."
    return extra


def _settle_exposure(
    run: _Run, step: JourneyStep, issue: str, form: Mapping[str, Any]
) -> list[Draft]:
    check = step.data["check"]
    dcs = check.get("dcs") or [check["dc"]]
    lines = []
    failures: dict[str, int] = {}
    for traveller_id in check["who"]:
        traveller = jr.traveller(run.party, traveller_id)
        if traveller is None:
            continue
        if traveller_id in (check.get("auto_success") or []):
            failures[traveller_id] = 0
            lines.append(f"{traveller['name']}: automatic success (Resistance)")
            continue
        if issue == "app" or traveller.get("kind") != "character":
            count = 0
            mode = _mode_for(traveller, check)
            for dc in dcs:
                rolled = _app_roll(run, traveller, {**check, "dc": dc}, mode)
                count += int(rolled["total"] < dc)
            failures[traveller_id] = count
        else:
            failures[traveller_id] = min(
                max(jr._int(form.get(f"n_{traveller_id}"), 0), 0), len(dcs)
            )
        _add_exhaustion(run, traveller_id, failures[traveller_id])
        lines.append(f"{traveller['name']}: {failures[traveller_id]} failed of {len(dcs)}")
    data = dict(step.data)
    data["failures"] = failures
    step.data = data
    step.status = "done"
    step.rolled_by = "app" if issue == "app" else "players"
    step.outcome = "success" if not any(failures.values()) else "failure"
    step.text += "\n" + "; ".join(lines)
    return []


def resolve(
    db: Session,
    journey: Journey,
    data: TravelData,
    step: JourneyStep,
    issue: str,
    form: Mapping[str, Any],
    rng: random.Random,
) -> None:
    if step.status != "open":
        raise jr.TravelError("not_open")
    if issue not in ISSUES:
        raise jr.TravelError("issue")
    run = _Run(db, journey, data, rng)
    extra = _apply(run, step, issue, form)
    for draft in extra:
        run.add(draft)
    run.save()
    db.flush()


# Manual steps and encounter tools ---------------------------------------------------------------


def tracking(
    db: Session,
    journey: Journey,
    data: TravelData,
    traveller_id: str,
    mode: str,
    rng: random.Random,
) -> JourneyStep:
    run = _Run(db, journey, data, rng)
    leg = run.last_leg()
    if leg is None:
        raise jr.TravelError("legs")
    who = jr.traveller(run.party, traveller_id) or jr.best(run.party, "survival")
    if who is None:
        raise jr.TravelError("traveller")
    dc = data.terrains[leg.terrain].search_dc
    if mode not in dice.MODES:
        mode = "normal"
    check = _check("Wisdom (Survival)", "Wisdom", dc, [who["id"]], skill="Survival", mode=mode)
    step = run.add(
        Draft(
            "tracking",
            f"Tracking: Wisdom (Survival) DC {dc}",
            f"Ask {who['name']} for a Wisdom (Survival) check.",
            {"check": check},
            status="open",
            hour=run.today.get("hour"),
            leg_id=leg.id,
        )
    )
    run.save()
    return step


def note(
    db: Session,
    journey: Journey,
    data: TravelData,
    text: str,
    rng: random.Random,
    kind: str = "note",
    title: str = "Note",
) -> JourneyStep:
    run = _Run(db, journey, data, rng)
    leg = run.last_leg()
    step = run.add(
        Draft(kind, title, text, {}, hour=run.today.get("hour"), leg_id=leg.id if leg else None)
    )
    run.save()
    return step


def draw_again(
    db: Session, journey: Journey, data: TravelData, step: JourneyStep, rng: random.Random
) -> None:
    if step.kind != "encounter" or step.encounter_id is not None:
        raise jr.TravelError("not_encounter")
    params = step.data.get("draw_params")
    if params is None:
        raise jr.TravelError("fixed_encounter")
    run = _Run(db, journey, data, rng)
    leg = db.get(JourneyLeg, step.leg_id) if step.leg_id else run.last_leg()
    if leg is None:
        raise jr.TravelError("legs")
    result = draw_for(run, leg, params, str(params.get("difficulty") or "low"))
    step.data = {**step.data, **result.as_data()}
    _retitle(step)


def _retitle(step: JourneyStep) -> None:
    names = ", ".join(f"{g['count']} × {g['name']}" for g in step.data.get("groups") or [])
    step.title = (f"Encounter: {names}" if names else "Encounter")[:200]
    step.data = {
        **step.data,
        "spent": sum(g["xp"] * g["count"] for g in step.data.get("groups") or []),
    }


def choose_creature(db: Session, step: JourneyStep, text: str, count: int, *, add: bool) -> Monster:
    if step.kind != "encounter" or step.encounter_id is not None:
        raise jr.TravelError("not_encounter")
    monster = monsters.find_monster(db, text)
    if monster is None:
        raise jr.TravelError("monster")
    if not 1 <= count <= monsters.MAX_COPIES:
        raise jr.TravelError("count")
    group = road_tables.group_of(monster, count)
    groups = list(step.data.get("groups") or []) if add else []
    groups.append(group)
    step.data = {**step.data, "groups": groups}
    _retitle(step)
    return monster


def prepare(db: Session, journey: Journey, step: JourneyStep) -> int:
    """« Prepare the encounter »: one Encounter (idempotent) with the step's groups."""
    if step.kind != "encounter":
        raise jr.TravelError("not_encounter")
    if step.encounter_id is not None:
        return step.encounter_id
    groups = step.data.get("groups") or []
    if not groups:
        raise jr.TravelError("no_creature")
    name = f"{journey.name} · Day {step.day}"[:100]
    encounter = monsters.create_encounter(db, name)
    for group in groups:
        source: Monster | AppStatBlock | None
        if group.get("monster_key"):
            source = monsters.get_monster(db, group["monster_key"])
        else:
            source = db.get(AppStatBlock, group.get("stat_block_id"))
        if source is None:
            raise jr.TravelError("monster")
        monsters.add_monsters(db, encounter, source, int(group["count"]))
    step.encounter_id = encounter.id
    step.data = {**step.data, "encounter_name": encounter.name}
    db.flush()
    return encounter.id
