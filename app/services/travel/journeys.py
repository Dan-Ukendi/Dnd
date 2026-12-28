"""Journeys: the « New Journey » form, the party snapshot, legs, settings, supplies, undo.

A journey never writes to characters, play states, battles or monsters (only an Encounter when
the DM prepares one). Everything is DM only.
"""

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    TRAVEL_PACES,
    TRAVEL_TERRAINS,
    Character,
    Journey,
    JourneyLeg,
    JourneyStep,
    Place,
    Role,
    User,
)
from app.services.characters import rolls as roll_rules
from app.services.monsters import difficulty
from app.services.travel.travel_data import SIZES, TravelData

MAX_NAME = 100
MAX_TEXT = 200
MAX_LEGS = 30
MAX_MILES = 10_000
MAX_NOTE = 2000
MAX_COMPANIONS = 3
FORM_LEGS = 3
MAX_HOURS = 24
CHANCES = {
    "never": None,
    "1d20:1": {"die": "1d20", "on": [1, 1]},
    "1d12:1": {"die": "1d12", "on": [1, 1]},
    "1d8:1": {"die": "1d8", "on": [1, 1]},
    "1d6:1": {"die": "1d6", "on": [1, 1]},
    "1d6:2": {"die": "1d6", "on": [1, 2]},
    "1d6:3": {"die": "1d6", "on": [1, 3]},
}
CHANCE_LABELS = {
    "never": "Never",
    "1d20:1": "1 in 20 (1d20: 1)",
    "1d12:1": "1 in 12 (1d12: 1)",
    "1d8:1": "1 in 8 (1d8: 1)",
    "1d6:1": "1 in 6 (1d6: 1)",
    "1d6:2": "2 in 6 (1d6: 1-2)",
    "1d6:3": "3 in 6 (1d6: 1-3)",
}
SPEED_RE = re.compile(r"(\d+)")


class TravelError(ValueError):
    """`code` -> an English message in `app/routes/travel.py`."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


# Party ----------------------------------------------------------------------------------------


def _int(value: object, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _float(value: object) -> float | None:
    try:
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def _bonus(text: str | None) -> int:
    match = re.match(r"\s*([+-]?\d+)", (text or "").replace("−", "-"))
    return int(match.group(1)) if match else 0


def traveller_from(character: Character) -> dict[str, Any]:
    """A character as a traveller: bonuses read from the sheet (`rolls.build_rolls`)."""
    combat = (character.profile.combat if character.profile else None) or {}
    sheet = combat.get("sheet") if isinstance(combat.get("sheet"), dict) else {}
    stats = combat.get("stats") if isinstance(combat.get("stats"), dict) else {}
    rolls = roll_rules.build_rolls(sheet, stats)
    bonuses: dict[str, int] = {}
    survival_level = "none"
    passive = None
    if rolls is not None:
        for ability in rolls.abilities:
            bonuses[ability.name] = _bonus(ability.check.modifier)
            bonuses[f"{ability.name} save"] = _bonus(ability.save.modifier)
            for skill in ability.skills:
                bonuses[skill.label] = _bonus(skill.modifier)
                if skill.label == "Survival":
                    survival_level = skill.level
            for item in ability.passives:
                if item.label == "Passive Perception":
                    passive = item.value
    wis = bonuses.get("Wisdom", 0)
    perception = bonuses.get("Perception", wis)
    speed = SPEED_RE.search(str(stats.get("speed") or ""))
    return {
        "id": f"c{character.id}",
        "character_id": character.id,
        "kind": "character",
        "name": character.name,
        "level": difficulty.character_level(character) or 1,
        "size": "Medium",
        "speed_ft": int(speed.group(1)) if speed else 30,
        "survival": bonuses.get("Survival", wis),
        "survival_proficient": survival_level in ("proficient", "expertise"),
        "perception": perception,
        "passive_perception": passive if passive is not None else 10 + perception,
        "wis_mod": wis,
        "con_save": bonuses.get("Constitution save", bonuses.get("Constitution", 0)),
        "bonuses": bonuses,
        "heavy_armor": False,
        "resist_cold": False,
        "resist_heat": False,
        "flying": False,
        "mounted": False,
        "exhaustion": 0,
        "exhaustion_locked": 0,
        "days_without_food": 0,
    }


def party_characters(db: Session) -> list[Character]:
    return list(
        db.scalars(
            select(Character)
            .join(User, Character.player_id == User.id)
            .where(User.is_active.is_(True), User.role == Role.PLAYER)
            .options(selectinload(Character.profile))
            .order_by(Character.name)
        )
    )


def default_party(db: Session, absent: list[int]) -> list[dict[str, Any]]:
    """Every character of every active player, with `present` from the encounter pages."""
    travellers = []
    for character in party_characters(db):
        traveller = traveller_from(character)
        traveller["present"] = character.id not in absent
        travellers.append(traveller)
    return travellers


def characters(party: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in party if t.get("kind") == "character"]


def best(party: list[dict[str, Any]], field: str) -> dict[str, Any] | None:
    people = characters(party)
    return max(people, key=lambda t: _int(t.get(field))) if people else None


def bonus_for(traveller: dict[str, Any], ability: str, skill: str = "", kind: str = "check") -> int:
    bonuses = traveller.get("bonuses") or {}
    if kind == "save":
        if ability == "Constitution" and "con_save" in traveller:
            return _int(traveller.get("con_save"))
        return _int(bonuses.get(f"{ability} save", bonuses.get(ability, 0)))
    if skill == "Survival":
        return _int(traveller.get("survival"))
    if skill == "Perception":
        return _int(traveller.get("perception"))
    if skill:
        return _int(bonuses.get(skill, bonuses.get(ability, 0)))
    if ability == "Wisdom":
        return _int(traveller.get("wis_mod"))
    return _int(bonuses.get(ability, 0))


def traveller(party: list[dict[str, Any]], traveller_id: str) -> dict[str, Any] | None:
    return next((t for t in party if t.get("id") == traveller_id), None)


def party_members(party: list[dict[str, Any]]) -> list[difficulty.Member]:
    """The characters as difficulty members (mounts and companions never count: O7)."""
    return [
        difficulty.Member(_int(t.get("character_id")), str(t["name"]), _int(t.get("level")) or None)
        for t in characters(party)
    ]


def levels(party: list[dict[str, Any]]) -> list[int]:
    return [_int(t.get("level")) for t in characters(party) if _int(t.get("level"))]


# Form -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PlaceOption:
    id: int
    name: str
    kind: str
    key: str


def place_options(db: Session) -> list[PlaceOption]:
    rows = db.scalars(select(Place).order_by(Place.kind, Place.name))
    return [PlaceOption(row.id, row.name, row.kind, row.key) for row in rows]


def _place(db: Session, value: object) -> Place | None:
    number = _int(value, 0)
    return db.get(Place, number) if number else None


def _checked(form: Mapping[str, Any], name: str) -> bool:
    return str(form.get(name) or "") in ("1", "on", "true", "yes")


def default_settings(data: TravelData, party: list[dict[str, Any]]) -> dict[str, Any]:
    navigator = best(party, "survival")
    campaign = data.settings
    fallback = {"die": campaign.fallback_die, "on": list(campaign.fallback_on)}
    return {
        "travel_hours": data.travel_hours,
        "navigator": navigator["id"] if navigator else "",
        "forager": navigator["id"] if navigator else "",
        "season": "",
        "normal_temperature_f": None,
        "road_exempt_navigation": False,
        "slow_at_ft": 15,
        "encounters": {
            "use_tables": data.campaign_files > 0,
            "scope": campaign.scope,
            "fallback": fallback,
            "difficulty": campaign.fallback_difficulty,
            "include_any": False,
            "night_roll": campaign.night_roll,
            "exclude_above_level": True,
            "exclude_legendary": True,
            "per_character": 2,
        },
        "next_day": {"stop_on_hostile": True, "app_rolls": True, "push_hours": 0},
    }


def chance_key(fallback: dict[str, Any] | None) -> str:
    if not fallback:
        return "never"
    for key, value in CHANCES.items():
        if value == {"die": fallback.get("die"), "on": list(fallback.get("on") or [])}:
            return key
    return "1d6:1"


def _party_from_form(
    db: Session, data: TravelData, form: Mapping[str, Any]
) -> list[dict[str, Any]]:
    party: list[dict[str, Any]] = []
    for character in party_characters(db):
        cid = character.id
        if not _checked(form, f"pj_{cid}"):
            continue
        t = traveller_from(character)
        t["level"] = min(max(_int(form.get(f"niveau_{cid}"), t["level"]), 1), 20)
        size = str(form.get(f"taille_{cid}") or t["size"])
        t["size"] = size if size in SIZES else "Medium"
        t["speed_ft"] = max(_int(form.get(f"vitesse_{cid}"), t["speed_ft"]), 0)
        for name, key in (
            ("survie", "survival"),
            ("perception", "perception"),
            ("passive", "passive_perception"),
            ("sag", "wis_mod"),
            ("con", "con_save"),
        ):
            t[key] = _int(form.get(f"{name}_{cid}"), t[key])
        for name, key in (
            ("armure", "heavy_armor"),
            ("froid", "resist_cold"),
            ("chaleur", "resist_heat"),
            ("vol", "flying"),
            ("monte", "mounted"),
        ):
            t[key] = _checked(form, f"{name}_{cid}")
        party.append(t)
    mounts = {mount.name: mount for mount in data.mounts}
    for index in range(1, MAX_COMPANIONS + 1):
        name = " ".join(str(form.get(f"comp_nom_{index}") or "").split())[:MAX_TEXT]
        mount_name = str(form.get(f"comp_monture_{index}") or "")
        if not name and not mount_name:
            continue
        mount = mounts.get(mount_name)
        kind = "mount" if str(form.get(f"comp_type_{index}")) == "mount" or mount else "companion"
        size = str(form.get(f"comp_taille_{index}") or (mount.size if mount else "Medium"))
        party.append(
            {
                "id": f"m{index}",
                "character_id": None,
                "kind": kind,
                "name": name or mount_name,
                "size": size if size in SIZES else "Medium",
                "speed_ft": _int(
                    form.get(f"comp_vitesse_{index}"), mount.speed_ft if mount else 30
                ),
                "con_save": _int(form.get(f"comp_con_{index}"), 0),
                "flying": False,
                "resist_cold": False,
                "resist_heat": False,
                "heavy_armor": False,
                "exhaustion": 0,
                "exhaustion_locked": 0,
                "days_without_food": 0,
            }
        )
    return party


def _leg_from_form(
    db: Session, data: TravelData, form: Mapping[str, Any], prefix: str, pace: str
) -> JourneyLeg | None:
    terrain = str(form.get(f"{prefix}terrain") or "")
    distance = _float(form.get(f"{prefix}distance"))
    if not terrain and not distance:
        return None
    if terrain not in TRAVEL_TERRAINS:
        raise TravelError("terrain")
    if distance is None or not 0 < distance <= MAX_MILES:
        raise TravelError("distance")
    if str(form.get(f"{prefix}unite") or "miles") == "jours":
        distance = distance * data.pace(pace).per_day
    vehicle = str(form.get(f"{prefix}vehicule") or "")
    if vehicle not in ("", "land") and vehicle not in data.vessels:
        raise TravelError("vehicle")
    region, end = _place(db, form.get(f"{prefix}region")), _place(db, form.get(f"{prefix}fin"))
    return JourneyLeg(
        label=" ".join(str(form.get(f"{prefix}label") or "").split())[:120],
        terrain=terrain,
        miles=round(distance, 2),
        pace=pace,
        road=_checked(form, f"{prefix}route"),
        altitude_high=_checked(form, f"{prefix}altitude"),
        hidden_destination=_checked(form, f"{prefix}cache"),
        downstream=_checked(form, f"{prefix}courant"),
        water_available=_checked(form, f"{prefix}eau"),
        vehicle=vehicle,
        region_place_id=region.id if region else None,
        end_place_id=end.id if end else None,
        end_text=" ".join(str(form.get(f"{prefix}fin_texte") or "").split())[:MAX_TEXT],
    )


def settings_from_form(
    data: TravelData, form: Mapping[str, Any], party: list[dict[str, Any]], base: dict[str, Any]
) -> dict[str, Any]:
    settings = copy.deepcopy(base)
    hours = _int(form.get("heures"), settings["travel_hours"])
    if not 1 <= hours <= MAX_HOURS:
        raise TravelError("hours")
    settings["travel_hours"] = hours
    ids = {t["id"] for t in party}
    for field_name, key in (("navigateur", "navigator"), ("fourrageur", "forager")):
        if field_name in form:
            value = str(form.get(field_name) or "")
            settings[key] = value if value in ids else ""
    season = str(form.get("saison") or "")
    settings["season"] = season if season in {s.key for s in data.seasons} else ""
    temperature = _float(form.get("temperature"))
    if temperature is None and settings["season"]:
        temperature = next(
            (s.normal_temperature_f for s in data.seasons if s.key == settings["season"]), None
        )
    settings["normal_temperature_f"] = temperature
    settings["road_exempt_navigation"] = _checked(form, "route_sans_navigation")
    settings["slow_at_ft"] = max(_int(form.get("lent_ft"), settings.get("slow_at_ft", 15)), 0)
    encounters = settings["encounters"]
    encounters["use_tables"] = _checked(form, "tables")
    chance = str(form.get("chance") or chance_key(encounters.get("fallback")))
    if chance not in CHANCES:
        raise TravelError("chance")
    encounters["fallback"] = CHANCES[chance]
    level = str(form.get("difficulte") or encounters["difficulty"])
    if level not in difficulty.DIFFICULTIES:
        raise TravelError("difficulty")
    encounters["difficulty"] = level
    encounters["include_any"] = _checked(form, "tout_habitat")
    encounters["night_roll"] = _checked(form, "nuit")
    encounters["exclude_above_level"] = _checked(form, "exclure_cr")
    encounters["exclude_legendary"] = _checked(form, "exclure_legendaire")
    encounters["per_character"] = min(max(_int(form.get("par_personnage"), 2), 1), 20)
    next_day = settings["next_day"]
    next_day["stop_on_hostile"] = _checked(form, "arret_hostile")
    next_day["app_rolls"] = _checked(form, "jets_auto")
    next_day["push_hours"] = min(max(_int(form.get("pousser"), 0), 0), 4)
    return settings


def supplies_from_form(form: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "tracked": _checked(form, "vivres"),
        "rations_days": max(_float(form.get("rations")) or 0, 0),
        "water_gallons": max(_float(form.get("eau_gallons")) or 0, 0),
        "feed_days": max(_float(form.get("fourrage")) or 0, 0),
    }


def journey_name(db: Session, origin: str, destination: str) -> str:
    if origin and destination:
        return f"{origin} → {destination}"[:MAX_NAME]
    count = db.scalar(select(func.count()).select_from(Journey)) or 0
    return f"Journey {count + 1}"


def create_journey(db: Session, data: TravelData, form: Mapping[str, Any]) -> Journey:
    party = _party_from_form(db, data, form)
    if not characters(party):
        raise TravelError("party")
    pace = str(form.get("allure") or "normal")
    if pace not in TRAVEL_PACES:
        raise TravelError("pace")
    legs = []
    for index in range(1, FORM_LEGS + 1):
        leg = _leg_from_form(db, data, form, f"t{index}_", pace)
        if leg is not None:
            legs.append(leg)
    if not legs:
        raise TravelError("legs")
    origin, destination = _place(db, form.get("depart")), _place(db, form.get("arrivee"))
    origin_text = " ".join(str(form.get("depart_texte") or "").split())[:MAX_TEXT]
    destination_text = " ".join(str(form.get("arrivee_texte") or "").split())[:MAX_TEXT]
    name = " ".join(str(form.get("nom") or "").split())[:MAX_NAME]
    if not name:
        name = journey_name(
            db,
            origin.name if origin else origin_text,
            destination.name if destination else destination_text,
        )
    settings = settings_from_form(data, form, party, default_settings(data, party))
    journey = Journey(
        name=name,
        origin_place_id=origin.id if origin else None,
        destination_place_id=destination.id if destination else None,
        origin_text=origin_text,
        destination_text=destination_text,
        party=party,
        supplies=supplies_from_form(form),
        settings=settings,
        state={"day": 1, "phase": "dawn", "today": {}, "used_once": []},
    )
    for position, leg in enumerate(legs, 1):
        leg.position = position
        journey.legs.append(leg)
    db.add(journey)
    db.flush()
    return journey


def route_prefill(data: TravelData, db: Session, key: str) -> dict[str, Any]:
    """Form values of a campaign `[[routes]]` (`?route=<key>`)."""
    route = data.routes.get(key)
    if route is None:
        return {}
    places = {row.key: row.id for row in db.scalars(select(Place))}
    values: dict[str, Any] = {"nom": route.name}
    for end, field_name in ((route.origin, "depart"), (route.destination, "arrivee")):
        if end in places:
            values[field_name] = places[end]
        elif end:
            values[f"{field_name}_texte"] = end
    for index, leg in enumerate(route.legs[:FORM_LEGS], 1):
        prefix = f"t{index}_"
        values[f"{prefix}label"] = leg.get("label", "")
        values[f"{prefix}terrain"] = leg.get("terrain", "")
        values[f"{prefix}distance"] = leg.get("miles", "")
        values[f"{prefix}route"] = bool(leg.get("road"))
        values[f"{prefix}altitude"] = int(leg.get("altitude_feet") or 0) >= 10_000
        values[f"{prefix}eau"] = bool(leg.get("water_available", True))
        values[f"{prefix}cache"] = bool(leg.get("hidden_destination"))
        values[f"{prefix}region"] = places.get(str(leg.get("region") or ""), "")
    return values


# Edits ----------------------------------------------------------------------------------------


def add_leg(db: Session, data: TravelData, journey: Journey, form: Mapping[str, Any]) -> JourneyLeg:
    if len(journey.legs) >= MAX_LEGS:
        raise TravelError("too_many_legs")
    pace = journey.legs[-1].pace if journey.legs else "normal"
    leg = _leg_from_form(db, data, form, "", pace)
    if leg is None:
        raise TravelError("legs")
    leg.position = max((item.position for item in journey.legs), default=0) + 1
    journey.legs.append(leg)
    if journey.status == "arrived":
        journey.status, journey.ended_at = "active", None
        state = dict(journey.state or {})
        state["phase"] = "done"
        journey.state = state
    db.flush()
    return leg


def edit_leg(
    db: Session, data: TravelData, journey: Journey, leg: JourneyLeg, form: Mapping[str, Any]
) -> None:
    if leg.status != "planned":
        raise TravelError("leg_started")
    if _checked(form, "supprimer"):
        journey.legs.remove(leg)
        db.flush()
        return
    new = _leg_from_form(db, data, form, "", leg.pace)
    if new is None:
        raise TravelError("legs")
    for name in (
        "label",
        "terrain",
        "miles",
        "road",
        "altitude_high",
        "hidden_destination",
        "downstream",
        "water_available",
        "vehicle",
        "region_place_id",
        "end_place_id",
        "end_text",
    ):
        setattr(leg, name, getattr(new, name))
    db.flush()


def edit_settings(data: TravelData, journey: Journey, form: Mapping[str, Any]) -> None:
    name = " ".join(str(form.get("nom") or "").split())[:MAX_NAME]
    if not name:
        raise TravelError("name")
    journey.name = name
    journey.settings = settings_from_form(data, form, journey.party, journey.settings)
    supplies = dict(journey.supplies or {})
    supplies["tracked"] = _checked(form, "vivres")
    journey.supplies = supplies


def edit_traveller(journey: Journey, traveller_id: str, form: Mapping[str, Any]) -> str:
    party = copy.deepcopy(journey.party)
    found = traveller(party, traveller_id)
    if found is None:
        raise TravelError("traveller")
    change = str(form.get("exhaustion") or "")
    if change in ("plus", "moins"):
        level = _int(found.get("exhaustion")) + (1 if change == "plus" else -1)
        found["exhaustion"] = min(max(level, 0), 6)
        found["exhaustion_locked"] = min(_int(found.get("exhaustion_locked")), found["exhaustion"])
        message = f"{found['name']}: Exhaustion level {found['exhaustion']}."
    else:
        for name, key in (
            ("niveau", "level"),
            ("vitesse", "speed_ft"),
            ("survie", "survival"),
            ("perception", "perception"),
            ("passive", "passive_perception"),
            ("sag", "wis_mod"),
            ("con", "con_save"),
        ):
            if name in form and key in found:
                found[key] = _int(form.get(name), _int(found.get(key)))
        if found.get("kind") == "character":
            found["level"] = min(max(_int(found.get("level")), 1), 20)
        message = f"{found['name']} updated."
    journey.party = party
    return message


def adjust_supplies(journey: Journey, form: Mapping[str, Any]) -> dict[str, float]:
    supplies = dict(journey.supplies or {})
    changes = {}
    for name, key in (
        ("rations", "rations_days"),
        ("eau", "water_gallons"),
        ("fourrage", "feed_days"),
    ):
        value = _float(form.get(name))
        if value:
            supplies[key] = max(float(supplies.get(key) or 0) + value, 0)
            changes[key] = value
    if not changes:
        raise TravelError("supplies")
    journey.supplies = supplies
    return changes


# Undo -----------------------------------------------------------------------------------------


def snapshot(journey: Journey) -> dict[str, Any]:
    return {
        "state": copy.deepcopy(journey.state),
        "party": copy.deepcopy(journey.party),
        "supplies": copy.deepcopy(journey.supplies),
        "status": journey.status,
        "day": journey.day,
        "miles_done": journey.miles_done,
        "ended": journey.ended_at.isoformat() if journey.ended_at else None,
        "legs": [
            {
                "id": leg.id,
                "miles_done": leg.miles_done,
                "status": leg.status,
                "delay_percent": leg.delay_percent,
                "forage": copy.deepcopy(leg.forage),
                "navigated": leg.navigated,
            }
            for leg in journey.legs
        ],
    }


def undo(db: Session, journey: Journey) -> int:
    """Back to before the last advance: returns the number of steps removed (0: nothing)."""
    from datetime import datetime

    mark = next((step for step in reversed(journey.steps) if step.undo is not None), None)
    if mark is None:
        return 0
    saved = mark.undo or {}
    journey.state = saved["state"]
    journey.party = saved["party"]
    journey.supplies = saved["supplies"]
    journey.status = saved["status"]
    journey.day = saved["day"]
    journey.miles_done = saved["miles_done"]
    journey.ended_at = datetime.fromisoformat(saved["ended"]) if saved.get("ended") else None
    legs = {item["id"]: item for item in saved["legs"]}
    for leg in journey.legs:
        if leg.id in legs:
            item = legs[leg.id]
            leg.miles_done, leg.status = item["miles_done"], item["status"]
            leg.delay_percent, leg.forage = item["delay_percent"], item["forage"]
            leg.navigated = item["navigated"]
    removed = [step for step in journey.steps if step.position >= mark.position]
    for step in removed:
        journey.steps.remove(step)
    db.flush()
    return len(removed)


def open_step(journey: Journey) -> JourneyStep | None:
    return next((step for step in journey.steps if step.status == "open"), None)
