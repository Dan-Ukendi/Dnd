"""Travel: the rules arithmetic, `import-travel`, the Monster Manual draw, the day engine and the
DM pages. Book files are INVENTED copies of the shapes (`tests/travel_books.py`); monsters and
names are invented (`tests/test_monsters.py`)."""

import random
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import IMPORT_ALL_STEPS
from app.models import (
    Character,
    CharacterProfile,
    Encounter,
    Journey,
    JourneyStep,
    Monster,
    Role,
    TravelTable,
)
from app.routes.play import get_rng
from app.services import units
from app.services.monsters import difficulty, monsters
from app.services.travel import engine, road_tables, travel_data, travel_import
from app.services.travel import journeys as jr
from app.services.travel import travel_rules as rules
from app.services.travel.travel_data import Pace, Terrain, TravelDataError, Vessel
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user
from tests.test_monsters import LURKER, MITES, SOVEREIGN, _batch, _monster
from tests.travel_books import write_books

ORDER = ("slow", "normal", "fast")
FOREST = Terrain("forest", "Forest", "normal", "", "2d6", 10, 10, 15, 15, ("Forest",))
GRASS = Terrain("grassland", "Grassland", "fast", "", "", 1, 15, 5, 15, ("Grassland",))
ARCTIC = Terrain("arctic", "Arctic", "fast", "", "", 1, 20, 10, 10, ("Arctic",))
FAST = Pace("fast", "Fast", 4, 30, "")
NORMAL = Pace("normal", "Normal", 3, 24, "")
WISP = _monster("dust-wisp", "Dust Wisp", habitat="Any", cr="1/4", xp=50)

# Rules ----------------------------------------------------------------------------------------


def test_pace_caps() -> None:
    assert rules.max_pace(ORDER, FOREST) == "normal"
    assert rules.max_pace(ORDER, FOREST, road=True) == "fast"
    assert rules.max_pace(ORDER, GRASS, slowest_speed_ft=15) == "slow"
    assert rules.max_pace(ORDER, GRASS, slowest_speed_ft=20) == "fast"
    # Exhaustion lowers Speed by 5 ft a level: 30 ft with 3 levels is 15 ft, so Slow.
    speed = rules.speed_with_exhaustion(30, 3)
    assert speed == 15
    assert rules.max_pace(ORDER, FOREST, slowest_speed_ft=speed) == "slow"
    assert rules.max_pace(ORDER, FOREST, all_flying=True) == "fast"
    assert rules.max_pace(ORDER, ARCTIC) == "normal"
    assert rules.max_pace(ORDER, ARCTIC, gear=True) == "fast"


def test_forced_march_heat_and_easy_checks() -> None:
    assert [rules.forced_march_dc(h) for h in (9, 10, 11)] == [11, 12, 13]
    assert [rules.heat_dc(h) for h in (1, 2, 3)] == [5, 6, 7]
    assert not rules.needs_check(5)
    assert rules.needs_check(10)
    assert rules.navigation_delay(3) == 30
    assert rules.forage_yield(2, -3) == 0
    assert rules.forage_yield(4, 2) == 6


def test_hunger_thirst_and_rest() -> None:
    assert rules.meal(1, 1, 1, 1).full
    assert rules.meal(1, 1, 0.25, 1).dehydrated
    assert rules.meal(0.25, 1, 1, 1).malnourished
    assert rules.meal(0, 1, 1, 1).starving
    assert [rules.starvation_exhaustion(d) for d in (1, 4, 5, 6)] == [0, 0, 1, 1]
    assert rules.after_long_rest(2, 0) == 1
    assert rules.after_long_rest(2, 2) == 2
    assert rules.d20_bonus(5, 2) == 1


def test_distances_altitude_and_vessels() -> None:
    assert rules.miles_between(FAST.mph, 0, 5) == 20  # 20 miles in 5 hours at Fast
    assert NORMAL.per_day * 4 == 96  # 96 miles in 4 days at Normal
    assert rules.miles_per_hour(NORMAL, altitude_high=True).mph == 1.5
    barge = Vessel("River Barge", 1, True)
    cutter = Vessel("Swift Cutter", 4, False)
    assert rules.miles_per_hour(NORMAL, vessel=cutter, headwind=True).mph == 2
    assert rules.miles_per_hour(NORMAL, vessel=barge, downstream=True, downstream_mph=3).mph == 4
    assert rules.miles_per_hour(NORMAL, vessel=cutter, downstream=True, downstream_mph=3).mph == 4
    assert rules.miles_between(3, 0, 2, burst=2) == 9  # first hour counts double
    assert rules.hours_to_cover(3, 0, 9, burst=2) == 2


def test_weather_band_edges_and_temperature_label(tmp_path: Path) -> None:
    folder = write_books(tmp_path / "books")
    doc = travel_import.load_travel_file(folder / "weather.toml")
    entries = doc["temperature"]["entries"]
    keys = {roll: rules.entry_for(entries, roll)["key"] for roll in (1, 14, 15, 17, 18, 20)}
    assert keys == {
        1: "normal",
        14: "normal",
        15: "colder",
        17: "colder",
        18: "warmer",
        20: "warmer",
    }
    assert units.temperature_label(32) == "32 °F (0 °C)"
    assert units.temperature_label(-4) == "-4 °F (-20 °C)"


def test_budget_examples_are_the_part_a_function() -> None:
    assert difficulty.budget([1] * 4, "low") == 200
    assert difficulty.budget([3] * 5, "moderate") == 1125
    assert difficulty.budget([15] * 6, "high") == 46800
    assert difficulty.budget([1, 2], "low") == 50 + 100


# Importer -------------------------------------------------------------------------------------


def _docs(folder: Path) -> list[dict]:
    return [travel_import.load_travel_file(p) for p in travel_import.travel_files([folder])]


def _count(db: Session) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(TravelTable)) or 0


def test_books_import_idempotent_and_dry_run(db: Session, tmp_path: Path) -> None:
    folder = write_books(tmp_path / "travel")
    (folder / "campaign-tables.template.toml").write_text("not = [toml", encoding="utf-8")
    assert len(travel_import.travel_files([folder])) == 7  # the template is skipped
    lines = travel_import.import_travel(db, _docs(folder), dry_run=True)
    assert {line.status for line in lines} == {"created"}
    assert _count(db) == 0
    lines = travel_import.import_travel(db, _docs(folder))
    assert [line.status for line in lines] == ["created"] * 7
    assert travel_data.load(db) is not None
    lines = travel_import.import_travel(db, _docs(folder))
    assert {line.status for line in lines} == {"unchanged"}
    pace = (folder / "pace.toml").read_text(encoding="utf-8").replace("Steady.", "Even.")
    (folder / "pace.toml").write_text(pace, encoding="utf-8")
    lines = travel_import.import_travel(db, _docs(folder))
    assert [line.status for line in lines if line.status != "unchanged"] == ["updated"]


def test_missing_book_keys_are_listed_in_one_error(db: Session, tmp_path: Path) -> None:
    folder = write_books(
        tmp_path / "travel",
        **{
            "pace.toml": 'kind = "book"\nkey = "pace"\n',
            "survival.toml": 'kind = "book"\nkey = "survival"\nneeds = []\n',
        },
    )
    with pytest.raises(TravelDataError) as error:
        travel_import.import_travel(db, _docs(folder))
    message = str(error.value)
    assert "missing pace 'fast'" in message
    assert "missing [day] travel_hours_default" in message
    assert "needs has no size 'Gargantuan'" in message
    assert _count(db) == 0


CAMPAIGN = """
kind = "campaign"
key = "{key}"
[settings]
scope = "per_day_of_travel"
night_table = "{night}"
[[tables]]
key = "woods"
name = "Woods Road"
die = "1d2"
terrains = ["forest"]
entries = [{entries}]
[[tables]]
key = "nights"
name = "Night Watch"
die = "1d2"
entries = [{night_entries}]
"""
HOSTILE = (
    '{ range = [1, 2], kind = "encounter", attitude_die = "1", '
    'monsters = [{ key = "murkfen-lurker", count = "1" }] }'
)
EVENT = '{ range = [1, 2], kind = "event", text = "A fallen oak blocks the way." }'
FRIENDLY_NIGHT = (
    '{ range = [1, 2], kind = "encounter", attitude_die = "12", '
    'monsters = [{ key = "swarm-of-pebble-mites", count = "2" }] }'
)


def campaign(key: str = "roads", entries: str = HOSTILE, night: str = "nights") -> str:
    return CAMPAIGN.format(key=key, entries=entries, night=night, night_entries=FRIENDLY_NIGHT)


def test_campaign_errors_and_warnings(db: Session, tmp_path: Path) -> None:
    folder = write_books(tmp_path / "travel")
    gap = campaign(entries='{ range = [1, 1], kind = "nothing" }')
    bad = gap.replace('terrains = ["forest"]', 'terrains = ["forrest"]')
    (folder / "campaign.toml").write_text(bad, encoding="utf-8")
    with pytest.raises(TravelDataError) as error:
        travel_import.import_travel(db, _docs(folder))
    message = str(error.value)
    assert "no entry covers 2-2" in message
    assert "unknown terrain 'forrest' (did you mean 'forest'?)" in message
    overlap = campaign(entries='{ range = [1, 2], kind = "nothing" }, { range = [2, 2] }')
    (folder / "campaign.toml").write_text(overlap, encoding="utf-8")
    with pytest.raises(TravelDataError, match="entries overlap at 2"):
        travel_import.import_travel(db, _docs(folder))
    # An unknown monster key is a warning only (monsters are imported apart).
    (folder / "campaign.toml").write_text(campaign(), encoding="utf-8")
    lines = travel_import.import_travel(db, _docs(folder))
    warnings = [line for line in lines if line.status == "warning"]
    assert any("murkfen-lurker" in line.detail for line in warnings)
    assert _count(db) == 8


def test_a_campaign_key_that_left_its_file_is_deleted(db: Session, tmp_path: Path) -> None:
    folder = write_books(tmp_path / "travel")
    (folder / "campaign.toml").write_text(campaign("roads"), encoding="utf-8")
    travel_import.import_travel(db, _docs(folder))
    (folder / "campaign.toml").write_text(campaign("roads-two"), encoding="utf-8")
    lines = travel_import.import_travel(db, _docs(folder))
    assert ("deleted", "campaign roads") in [(line.status, line.label) for line in lines]
    assert db.scalar(select(TravelTable).where(TravelTable.key == "roads")) is None


def test_import_all_has_the_travel_step() -> None:
    names = [step.name for step in IMPORT_ALL_STEPS]
    assert names.index("shops") < names.index("travel") < names.index("dossiers")


# Draw -----------------------------------------------------------------------------------------


@pytest.fixture
def library(db: Session, tmp_path: Path) -> None:
    monsters.import_monsters(db, [_batch(tmp_path, "b01.json", LURKER, SOVEREIGN, MITES, WISP)])


def test_draw_on_the_budget(db: Session, library: None) -> None:
    rng = random.Random(1)  # noqa: S311
    # Two level 3 characters: low 300 XP; the lurker (700 XP) does not fit, high (800) does.
    none = road_tables.draw(db, rng, habitats=["Swamp"], levels=[3, 3])
    assert none.groups == [] and "No Monster Manual creature fits" in none.message
    high = road_tables.draw(db, rng, habitats=["Swamp"], levels=[3, 3], level="high")
    assert [(g["name"], g["count"]) for g in high.groups] == [("Murkfen Lurker", 1)]
    # 300 // 25 = 12 mites, capped at 2 per character.
    mites = road_tables.draw(db, rng, habitats=["Hill"], levels=[3, 3])
    assert mites.groups[0]["count"] == 4
    capped = road_tables.draw(db, rng, habitats=["Hill"], levels=[3] * 15, per_character=2)
    assert capped.groups[0]["count"] == monsters.MAX_COPIES
    typed = road_tables.draw(db, rng, habitats=["Swamp"], levels=[3, 3], level="high",
                             types=["Dragon"])  # fmt: skip
    assert typed.groups == []
    # « Any » habitat only when the toggle is on.
    assert road_tables.draw(db, rng, habitats=["Desert"], levels=[3]).groups == []
    wisp = road_tables.draw(db, rng, habitats=["Desert"], levels=[3], include_any=True)
    assert wisp.groups[0]["name"] == "Dust Wisp"
    assert road_tables.draw(db, rng, habitats=["Hill"], levels=[]).message


def test_draw_excludes_high_cr_and_legendary(db: Session, library: None) -> None:
    rng = random.Random(1)  # noqa: S311
    levels = [20] * 4
    legendary = road_tables.draw(db, rng, habitats=["Mountain"], levels=levels, level="high")
    assert legendary.groups == []
    allowed = road_tables.draw(
        db, rng, habitats=["Mountain"], levels=levels, level="high", exclude_legendary=False
    )
    assert allowed.groups[0]["name"] == "Glimmerwing Sovereign"
    low_party = road_tables.draw(
        db, rng, habitats=["Mountain"], levels=[10] * 8, level="high", exclude_legendary=False
    )
    assert low_party.groups == []  # CR 15 is above the party level


# Engine ---------------------------------------------------------------------------------------


@pytest.fixture
def table(db: Session, tmp_path: Path, library: None) -> dict[str, object]:
    make_user(db, "maitre", Role.DM)
    heroes = []
    for name, login_name in (("Wren Ashdown", "wren"), ("Odo Fallow", "odo")):
        character = make_character(db, name, make_user(db, login_name))
        db.add(
            CharacterProfile(
                character_id=character.id, combat={"sheet": {"class_level": "Ranger 3"}}
            )
        )
        heroes.append(character)
    db.commit()
    folder = write_books(tmp_path / "travel")
    return {"folder": folder, "heroes": heroes}


def _load(db: Session, folder: Path, campaign_text: str | None = None) -> travel_data.TravelData:
    if campaign_text is not None:
        (folder / "campaign.toml").write_text(campaign_text, encoding="utf-8")
    travel_import.import_travel(db, _docs(folder))
    data = travel_data.load(db)
    assert data is not None
    return data


def _form(heroes: list[Character], **extra: str) -> dict[str, str]:
    form = {
        "nom": "Test Road",
        "allure": "normal",
        "t1_terrain": "forest",
        "t1_distance": "100",
        "chance": "never",
        "exclure_cr": "1",
        "exclure_legendaire": "1",
        "arret_hostile": "1",
        "jets_auto": "1",
    }
    for hero in heroes:
        form[f"pj_{hero.id}"] = "1"
    form.update(extra)
    return form


def _journey(db: Session, table: dict, campaign_text: str | None = None, **extra: str) -> Journey:
    data = _load(db, table["folder"], campaign_text)
    journey = jr.create_journey(db, data, _form(table["heroes"], **extra))
    db.commit()
    return journey


def _steps(db: Session, journey: Journey) -> list[JourneyStep]:
    db.expire_all()
    return list(db.scalars(select(JourneyStep).where(JourneyStep.journey_id == journey.id)))


@pytest.fixture
def dm(app: FastAPI, client: TestClient, table: dict) -> Iterator[TestClient]:
    rng = random.Random(4)  # noqa: S311
    app.dependency_overrides[get_rng] = lambda: rng
    login(client, "maitre")
    yield client
    app.dependency_overrides.pop(get_rng, None)


def _post(client: TestClient, journey: Journey, path: str, data: dict | None = None) -> str:
    page = f"/mj/voyages/{journey.id}"
    token = csrf_token(client, page)
    response = client.post(page + path, data={**(data or {}), "csrf_token": token})
    assert response.status_code == 200
    return response.text


def test_next_interaction_stops_on_each_answer(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table)
    _post(dm, journey, "/suivant", {"mode": "interaction"})
    steps = _steps(db, journey)
    assert [(s.kind, s.status) for s in steps] == [("morning", "open")]
    html = _post(dm, journey, "/suivant", {"mode": "interaction"})
    assert "Answer the current step first." in html
    _post(dm, journey, f"/etapes/{steps[0].id}", {"issue": "setoff", "allure": "normal"})
    _post(dm, journey, "/suivant", {"mode": "interaction"})
    navigation = _steps(db, journey)[-1]
    assert (navigation.kind, navigation.status) == ("navigation", "open")
    _post(dm, journey, f"/etapes/{navigation.id}", {"issue": "failure"})
    db.expire_all()
    leg = db.get(Journey, journey.id).legs[0]
    assert leg.delay_percent > 0
    assert leg.length > 100


def test_next_day_writes_one_summary(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table)
    _post(dm, journey, "/suivant", {"mode": "jour"})
    steps = _steps(db, journey)
    assert [s.kind for s in steps].count("summary") == 1
    assert all(s.status == "done" for s in steps)
    db.expire_all()
    assert db.get(Journey, journey.id).miles_done == pytest.approx(24)
    assert "Day 1: 24 miles (Forest, Normal pace)" in steps[-1].text


def test_next_day_stops_on_a_hostile_encounter(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table, campaign(), tables="1")
    _post(dm, journey, "/suivant", {"mode": "jour"})
    last = _steps(db, journey)[-1]
    assert (last.kind, last.status) == ("encounter", "open")
    assert last.title == "Encounter: 1 × Murkfen Lurker"
    # Prepare the encounter twice: one Encounter, in the battle list; undo keeps it.
    _post(dm, journey, f"/etapes/{last.id}/rencontre")
    _post(dm, journey, f"/etapes/{last.id}/rencontre")
    db.expire_all()
    prepared = list(db.scalars(select(Encounter)))
    assert len(prepared) == 1 and prepared[0].name == "Test Road · Day 1"
    assert len(prepared[0].instances) == 1
    assert prepared[0].id in [e.id for e in monsters.prepared_encounters(db)]
    _post(dm, journey, "/annuler")
    assert _steps(db, journey) == []
    db.expire_all()
    assert db.get(Journey, journey.id).state["phase"] == "dawn"
    assert db.scalar(select(func.count()).select_from(Encounter)) == 1


def test_next_day_runs_through_when_the_stop_is_off(
    db: Session, dm: TestClient, table: dict
) -> None:
    journey = _journey(db, table, campaign(), tables="1", arret_hostile="")
    _post(dm, journey, "/suivant", {"mode": "jour"})
    steps = _steps(db, journey)
    assert steps[-1].kind == "summary"
    encounter = next(s for s in steps if s.kind == "encounter")
    assert "Not stopped by Next Day" in encounter.text


def test_app_rolls_take_exhaustion_off(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table)
    party = [dict(t) for t in journey.party]
    party[0]["exhaustion"] = 2
    journey.party = party
    db.commit()
    _post(dm, journey, "/suivant", {"mode": "interaction"})
    morning = _steps(db, journey)[0]
    _post(dm, journey, f"/etapes/{morning.id}", {"issue": "setoff", "navigateur": party[0]["id"]})
    _post(dm, journey, "/suivant", {"mode": "interaction"})
    navigation = _steps(db, journey)[-1]
    _post(dm, journey, f"/etapes/{navigation.id}", {"issue": "app"})
    db.expire_all()
    roll = db.get(JourneyStep, navigation.id).data["results"][party[0]["id"]]["roll"]
    assert roll["exhaustion"] == 2
    assert roll["total"] == roll["kept"] + roll["bonus"] - 4


def test_legs_chain_on_the_same_day_and_the_last_arrives(
    db: Session, dm: TestClient, table: dict
) -> None:
    journey = _journey(
        db, table, t1_distance="6", t2_terrain="grassland", t2_distance="6", arrivee_texte="Mill"
    )
    _post(dm, journey, "/suivant", {"mode": "jour"})
    steps = _steps(db, journey)
    titles = [s.title for s in steps]
    assert "Reached the end of leg 1" in " ".join(titles)
    assert "Arrived: Mill" in titles
    assert all(s.day == 1 for s in steps)
    db.expire_all()
    ended = db.get(Journey, journey.id)
    assert ended.status == "arrived" and ended.ended_at is not None


def test_pushing_on_two_hours_asks_two_forced_march_saves(
    db: Session, dm: TestClient, table: dict
) -> None:
    journey = _journey(db, table, pousser="2", t1_distance="200")
    _post(dm, journey, "/suivant", {"mode": "jour"})
    forced = [s.title for s in _steps(db, journey) if s.kind == "forced_march"]
    assert forced == [
        "Forced march, hour 9: Constitution Saving Throw DC 11",
        "Forced march, hour 10: Constitution Saving Throw DC 12",
    ]


def test_camp_without_water_or_food(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table, vivres="1", rations="0", eau_gallons="0", fourrageur="")
    _post(dm, journey, "/suivant", {"mode": "jour"})
    camp = next(s for s in _steps(db, journey) if s.kind == "camp")
    assert "Wren Ashdown: not enough water, +1 Exhaustion" in camp.text
    assert "Wren Ashdown: day 1 without food" in camp.text
    db.expire_all()
    wren = db.get(Journey, journey.id).party[1]
    assert wren["name"] == "Wren Ashdown"
    # The Long Rest cannot remove a level locked by thirst.
    assert (wren["exhaustion"], wren["exhaustion_locked"]) == (1, 1)


def test_a_night_encounter_interrupts_the_rest(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table, campaign(entries=EVENT), tables="1", nuit="1")
    _post(dm, journey, "/suivant", {"mode": "jour"})
    steps = _steps(db, journey)
    night = [s for s in steps if s.kind == "encounter"]
    assert len(night) == 1 and "the Long Rest is interrupted" in night[0].text
    rest = next(s for s in steps if s.kind == "rest")
    assert "1 interruption" in rest.text
    assert steps[-1].kind == "summary"


# Pages and guards -----------------------------------------------------------------------------


def test_pages_render_for_the_dm(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table)
    _post(dm, journey, "/suivant", {"mode": "jour"})
    for path in ("/mj/voyages", "/mj/voyages/nouveau", f"/mj/voyages/{journey.id}"):
        page = dm.get(path)
        assert page.status_code == 200, path
        assert "<details open" not in page.text, path
        assert bare_numbers(page.text) == [], path


def test_htmx_answers_the_play_area(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table)
    token = csrf_token(dm, f"/mj/voyages/{journey.id}")
    response = dm.post(
        f"/mj/voyages/{journey.id}/suivant",
        data={"mode": "interaction"},
        headers={"HX-Request": "true", "HX-Target": "journey-play", "X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert "<html" not in response.text
    assert "Day 1: morning" in response.text


def test_rules_not_loaded(db: Session, client: TestClient) -> None:
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    for path in ("/mj/voyages", "/mj/voyages/nouveau"):
        page = client.get(path)
        assert page.status_code == 200
        assert "The travel rules are not loaded" in page.text


def test_journeys_are_dm_only(
    db: Session, client: TestClient, other_client: TestClient, table: dict
) -> None:
    journey = _journey(db, table)
    paths = ["/mj/voyages", "/mj/voyages/nouveau", f"/mj/voyages/{journey.id}"]
    for path in paths:
        assert client.get(path, follow_redirects=False).status_code == 303
    login(other_client, "wren")
    for path in paths:
        assert other_client.get(path).status_code == 404
    token = csrf_token(other_client, "/joueur/jets")
    response = other_client.post(
        f"/mj/voyages/{journey.id}/suivant", data={"mode": "jour", "csrf_token": token}
    )
    assert response.status_code == 404
    assert "/mj/voyages" not in other_client.get("/joueur/jets").text


def test_posts_need_the_csrf_token(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table)
    response = dm.post(f"/mj/voyages/{journey.id}/suivant", data={"mode": "jour"})
    assert response.status_code == 403
    assert _steps(db, journey) == []


def test_bonus_reading_of_a_traveller() -> None:
    traveller = {"survival": 5, "wis_mod": 2, "con_save": 3, "bonuses": {"Strength": 1}}
    assert jr.bonus_for(traveller, "Wisdom", "Survival") == 5
    assert jr.bonus_for(traveller, "Constitution", kind="save") == 3
    assert jr.bonus_for(traveller, "Strength") == 1
    assert engine.check_label("Constitution", kind="save") == "Constitution Saving Throw"


def test_monster_rows_are_untouched_by_the_draw(db: Session, library: None) -> None:
    before = db.scalar(select(func.count()).select_from(Monster))
    road_tables.draw(db, random.Random(2), habitats=["Hill"], levels=[3])  # noqa: S311
    assert db.scalar(select(func.count()).select_from(Monster)) == before
