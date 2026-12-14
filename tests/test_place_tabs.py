"""Place page tabs (DM, 2026-12-05): Description / Inhabitants / Districts | Architecture |
Places Within / About / Intrigue (DM only), every fold closed on load. Invented data only."""

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Role
from app.services.places.fiches import GROUP_BUILDING, GROUP_DISTRICT, GROUP_PLACE, place_group
from app.services.places.structure_import import import_structures
from app.services.places.structures import (
    TAB_ABOUT,
    TAB_DESCRIPTION,
    TAB_INHABITANTS,
    TAB_INTRIGUE,
    TAB_WITHIN,
    section_tab,
)
from tests.factories import login, make_user

HOOK = "A courier sells forged seals at dawn."
TENSION = "The wardens and the millers both claim the old well."
EXPLICIT_INTRIGUE = "The bell-ringer is paid twice."
ABOUT_TEXT = "The guild weighs every sack of flour."
EXPLICIT_ABOUT = "The tolls change with the moon."
LOOK = "Grey roofs climb the slope."
GM_NOTE = "The mayor is an impostor."
WORKERS = "Two millers and a clerk."
ROOM_SECRET = "The loft floor hides a trapdoor."


def _place(key: str, name: str, kind: str, **extra: Any) -> dict[str, Any]:
    return {"key": key, "name": name, "kind": kind, "visibility": "joueurs", **extra}


def _documents(visibility: str = "joueurs") -> list[tuple[str, dict[str, Any]]]:
    return [
        (
            "town.toml",
            {
                "organisations": [
                    {"key": "millers", "name": "The Millers", "visibility": visibility}
                ],
                "places": [
                    _place(
                        "town",
                        "Fernwick",
                        "ville",
                        owner_key="millers",
                        description="A town of mills.",
                        gm_notes=GM_NOTE,
                        visibility=visibility,
                        sections=[
                            {"title": "At a Glance", "text": LOOK},
                            {"title": "Économie", "text": ABOUT_TEXT},
                            {"title": "Tolls", "text": EXPLICIT_ABOUT, "tab": "about"},
                            {"title": "Hooks", "text": HOOK},
                            {"title": "The Central Tension", "text": TENSION},
                            {"title": "Bells", "text": EXPLICIT_INTRIGUE, "tab": "intrigue"},
                            {"title": "Function", "text": "Pinned here.", "tab": "intrigue"},
                        ],
                    ),
                    _place("lowtown", "Lowtown", "quartier", parent="town"),
                    _place(
                        "mill",
                        "The Great Mill",
                        "batiment",
                        parent="lowtown",
                        description="Stone wheels.",
                    ),
                    _place(
                        "loft",
                        "The Loft",
                        "niveau",
                        parent="mill",
                        sections=[
                            {"title": "Qui travaille ici", "text": WORKERS},
                            {"title": "The Central Tension", "text": ROOM_SECRET},
                        ],
                    ),
                    _place("bin", "The Grain Bin", "piece", parent="loft"),
                    _place("hut", "Lone Hut", "lieu", description="Only a description."),
                ],
                "positions": [
                    {
                        "key": "town-reeve",
                        "organisation_key": "millers",
                        "name": "Reeve Odo",
                        "title": "Reeve",
                        "head": True,
                        "site": "town",
                        "visibility": visibility,
                    }
                ],
            },
        )
    ]


@pytest.fixture
def town(db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "zed")
    lines = import_structures(db, _documents())
    assert all(line.status != "failed" for line in lines), lines


def _tabs(html: str) -> list[str]:
    return re.findall(r'role="tab" id="lieu-tab-([a-z-]+)"', html)


def _panel(html: str, key: str) -> str:
    start = html.index(f'id="lieu-{key}" role="tabpanel"')
    following = html.find('class="tabs__panel', start)
    return html[start : following if following > 0 else len(html)]


def test_section_tab_fallback_and_explicit_tab() -> None:
    assert section_tab("Hooks") == TAB_INTRIGUE
    assert section_tab("SECRET (MJ)") == TAB_INTRIGUE
    assert section_tab("Événements de la session 3") == TAB_INTRIGUE
    assert section_tab("Économie") == TAB_ABOUT
    assert section_tab("Le fonctionnement") == TAB_ABOUT
    assert section_tab("Qui vit ici") == TAB_INHABITANTS
    assert section_tab("Places Within") == TAB_WITHIN
    assert section_tab("Le lieu") == TAB_DESCRIPTION
    assert section_tab("Hooks", "about") == TAB_ABOUT
    assert section_tab("Le lieu", "intrigue") == TAB_INTRIGUE


def test_dm_city_has_every_tab_in_order(client: TestClient, town: None) -> None:
    login(client, "maitre")
    html = client.get("/mj/lieux/town").text
    assert _tabs(html) == ["description", "habitants", "quartiers", "a-propos", "intrigue"]
    assert ">Districts</button>" in html
    assert LOOK in _panel(html, "description")
    about = _panel(html, "a-propos")
    assert ABOUT_TEXT in about and EXPLICIT_ABOUT in about
    intrigue = _panel(html, "intrigue")
    for text in (HOOK, TENSION, EXPLICIT_INTRIGUE, GM_NOTE, "Pinned here."):
        assert text in intrigue
    assert "Pinned here." not in about  # the stored tab beats the title « Function »
    assert "Reeve Odo" in _panel(html, "habitants")
    within = _panel(html, "quartiers")
    assert "Lowtown" in within and "The Great Mill" in within and "The Grain Bin" in within


def test_no_fold_starts_open(client: TestClient, town: None) -> None:
    login(client, "maitre")
    for key in ("town", "mill", "loft", "hut"):
        html = client.get(f"/mj/lieux/{key}").text
        assert not re.search(r"<details[^>]*\sopen[\s>]", html), key
        assert 'aria-expanded="true"' not in html, key


def test_anchors_live_inside_their_tab(client: TestClient, town: None) -> None:
    login(client, "maitre")
    html = client.get("/mj/lieux/town").text
    assert 'id="hierarchie"' in _panel(html, "habitants")
    assert 'id="habitants-ville"' in _panel(html, "habitants")
    assert 'id="lieu-mill"' in _panel(html, "quartiers")
    building = client.get("/mj/lieux/mill").text
    assert ">Architecture</button>" in building
    assert 'id="architecture"' in _panel(building, "quartiers")


def test_building_and_room_labels(client: TestClient, town: None) -> None:
    login(client, "maitre")
    loft = client.get("/mj/lieux/loft").text
    assert ">Places Within</button>" in loft
    assert WORKERS in _panel(loft, "habitants")


def test_only_description_means_no_tab_bar(client: TestClient, town: None) -> None:
    login(client, "maitre")
    html = client.get("/mj/lieux/hut").text
    assert 'role="tablist"' not in html
    assert "Only a description." in html


def test_player_never_sees_intrigue(client: TestClient, town: None) -> None:
    login(client, "zed")
    response = client.get("/joueur/lieux/town")
    assert response.status_code == 200
    html = response.text
    assert "intrigue" not in _tabs(html)
    assert 'id="lieu-intrigue"' not in html and ">Intrigue<" not in html
    for text in (HOOK, TENSION, EXPLICIT_INTRIGUE, GM_NOTE, "Pinned here."):
        assert text not in html
    assert LOOK in html and ABOUT_TEXT in html
    # A revealed room card never shows an intrigue section either.
    mill = client.get("/joueur/lieux/mill").text
    assert WORKERS in mill and ROOM_SECRET not in mill
    assert ROOM_SECRET not in client.get("/joueur/lieux/loft").text


def test_hidden_place_is_404_for_players(db: Session, client: TestClient) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "zed")
    import_structures(db, _documents("mj"))
    login(client, "zed")
    assert client.get("/joueur/lieux/town").status_code == 404


def _city_documents(hidden_square: str = "joueurs") -> list[tuple[str, dict[str, Any]]]:
    """Ashford: two districts, buildings and places in each and directly under the city."""
    return [
        (
            "ashford.toml",
            {
                "organisations": [
                    {"key": "wardens", "name": "The River Wardens", "visibility": "joueurs"}
                ],
                "places": [
                    _place(
                        "ashford",
                        "Ashford",
                        "ville",
                        owner_key="wardens",
                        description="A river city.",
                    ),
                    _place("upper", "Upper Terrace", "quartier", parent="ashford"),
                    _place("lower", "Lower Quay", "quartier", parent="ashford"),
                    _place("still", "The Still House", "batiment", parent="upper"),
                    _place("still-cellar", "The Cellar", "piece", parent="still"),
                    _place("bell", "The Bell Inn", "batiment", parent="upper"),
                    _place("lantern", "Lantern Square", "lieu", parent="upper"),
                    _place("towers", "The Twin Towers", "lieu", parent="upper"),
                    _place("towers-top", "The Top Floor", "niveau", parent="towers"),
                    _place("rope", "Rope Bridge", "lieu", parent="lower"),
                    _place("slips", "The Boat Slips", "terre", parent="lower"),
                    _place("yards", "The Yards", "quartier", parent="lower"),
                    _place("gatehouse", "The Gatehouse", "batiment", parent="ashford"),
                    _place("ford", "The Old Ford", "lieu", parent="ashford"),
                    _place(
                        "hidden-square",
                        "Whisper Square",
                        "lieu",
                        parent="ashford",
                        visibility=hidden_square,
                    ),
                ],
            },
        )
    ]


@pytest.fixture
def city(db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "zed")
    lines = import_structures(db, _city_documents("mj"))
    assert all(line.status != "failed" for line in lines), lines


def _fold(html: str, anchor: str) -> str:
    """The `<details id="anchor">` block (up to its matching close)."""
    start = html.index(f'id="{anchor}"')
    start = html.rindex("<details", 0, start)
    depth, index = 0, start
    for match in re.finditer(r"<details\b|</details>", html[start:]):
        depth += 1 if match.group(0) == "<details" else -1
        if depth == 0:
            index = start + match.end()
            break
    return html[start:index]


def _summary(block: str) -> str:
    return block[: block.index("</summary>")]


def test_place_group_rule() -> None:
    assert place_group("batiment") == GROUP_BUILDING
    assert place_group("piece") == GROUP_BUILDING
    assert place_group("lieu", ["niveau"]) == GROUP_BUILDING  # built with floors
    assert place_group("lieu") == GROUP_PLACE
    assert place_group("terre") == GROUP_PLACE
    assert place_group("lieu", ["lieu", "piece"]) == GROUP_PLACE
    assert place_group("quartier") == GROUP_DISTRICT
    assert place_group("niveau") == GROUP_DISTRICT


def test_city_districts_split_buildings_from_places(client: TestClient, city: None) -> None:
    login(client, "maitre")
    html = client.get("/mj/lieux/ashford").text
    within = _panel(html, "quartiers")
    upper = _fold(within, "lieu-upper")
    assert "3 buildings · 1 place" in _summary(upper)
    buildings = _fold(upper, "lieu-upper-batiments")
    assert "3 buildings" in _summary(buildings)
    for name in ("The Still House", "The Bell Inn", "The Twin Towers"):
        assert name in buildings
    assert "The Cellar" in buildings  # nested children stay under their parent
    places = _fold(upper, "lieu-upper-lieux")
    assert "Lantern Square" in places and "The Bell Inn" not in places
    assert "1 place" in _summary(places)
    lower = _fold(within, "lieu-lower")
    assert "1 district · 2 places" in _summary(lower)
    assert 'id="lieu-lower-batiments"' not in lower  # an empty group is hidden
    assert 'id="lieu-yards"' in lower
    # Places directly under the city, in no district.
    top_buildings = _fold(within, "quartiers-batiments")
    assert "The Gatehouse" in top_buildings and "1 building" in _summary(top_buildings)
    top_places = _fold(within, "quartiers-lieux")
    assert "The Old Ford" in top_places and "Whisper Square" in top_places
    assert "2 places" in _summary(top_places)
    assert "The Old Ford" not in upper
    assert 'data-disclosure-all="open" aria-controls="lieu-quartiers-plis"' in within


def test_city_split_folds_start_closed(client: TestClient, city: None) -> None:
    login(client, "maitre")
    for key in ("ashford", "upper", "lower"):
        html = client.get(f"/mj/lieux/{key}").text
        assert not re.search(r"<details[^>]*\sopen[\s>]", html), key
        assert 'aria-expanded="true"' not in html, key


def test_district_page_splits_its_places(client: TestClient, city: None) -> None:
    login(client, "maitre")
    html = client.get("/mj/lieux/lower").text
    within = _panel(html, "quartiers")
    assert ">Places Within</button>" in html
    assert 'id="lieu-yards"' in within
    assert "Rope Bridge" in _fold(within, "quartiers-lieux")
    assert 'id="quartiers-batiments"' not in within
    # A plain place keeps the nested list.
    towers = client.get("/mj/lieux/towers").text
    assert 'id="quartiers-lieux"' not in towers and "The Top Floor" in towers


def test_player_split_shows_only_visible_places(db: Session, client: TestClient) -> None:
    make_user(db, "zed")
    lines = import_structures(db, _city_documents("mj"))
    assert all(line.status != "failed" for line in lines), lines
    login(client, "zed")
    response = client.get("/joueur/lieux/ashford")  # reachable: owned by a revealed order
    assert response.status_code == 200
    html = response.text
    within = _panel(html, "quartiers")
    assert "Whisper Square" not in html
    top_places = _fold(within, "quartiers-lieux")
    assert "The Old Ford" in top_places and "1 place" in _summary(top_places)
    assert "3 buildings · 1 place" in _summary(_fold(within, "lieu-upper"))
    assert "/mj/scenes" not in within
    assert not re.search(r"<details[^>]*\sopen[\s>]", html)


def test_read_aloud_stays_above_the_tabs(db: Session, client: TestClient, town: None) -> None:
    docs = _documents()
    docs[0][1]["places"][0]["display"] = "Wheels creak in the wind."
    import_structures(db, docs)
    login(client, "maitre")
    html = client.get("/mj/lieux/town").text
    assert html.index('id="lecture"') < html.index('role="tablist"')
    assert 'action="/mj/display/lieu"' in html
