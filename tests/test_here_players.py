"""Here and Now, stage 3: the DM switch, the players' place / time line, the idle TV line, the
« You are here » / « Visited » marks of the player maps, and the Footprints of the Here page.

The leak matrix: switch off / on x place hidden / visible / ancestor visible x player pages,
player tier map, player City Map, TV idle; another player; a visitor. Invented names only (the
City Map test world of `test_place_map`: Tower Town, Low Ward, The Ferry Gate...).
"""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CampaignPresent, Place, SceneSettings
from app.services.here import present
from app.services.maps import place_maps, tier_maps
from app.services.places.structures import Viewer
from app.services.scenes import scene_images as si
from tests.factories import bare_numbers, csrf_token, login, make_character
from tests.test_tier_maps import LOW as DM_LOW
from tests.test_tier_maps import PLAYER_LOW, _painted, _setup

PLAYER_PAGES = ("/joueur/jets", "/joueur/actions", "/joueur/fiche", "/joueur/profil")
LINE = 'class="here-line"'
LINE_TEXT = re.compile(
    r'class="here-line"[^>]*><span class="here-line__label">Now</span> ([^<]*)</p>'
)
HIDDEN_NAME = "The Smugglers Hole"  # a DM-only place under the Ferry Gate, on no map
PLAYER_CITY = "/joueur/lieux/tower-town/plan"
MARK_CLASSES = re.compile(
    r"tiermap__mark--here|tiermap__mark--visited|citymap__node--here|citymap__node--visited"
    r"|citymap-inset__spot--here|citymap-inset__spot--visited|You are here|Visited"
)


def _place(db: Session, key: str) -> Place:
    db.expire_all()
    place = db.scalar(select(Place).where(Place.key == key))
    assert place is not None
    return place


def _players(db: Session, client: TestClient, other_client: TestClient) -> None:
    from app.models import User

    for user_login, name in (("zed", "Zed Test"), ("yara", "Yara Test")):
        user = db.scalar(select(User).where(User.login == user_login))
        make_character(db, name, user)
    login(client, "zed")
    login(other_client, "yara")


def _reveal(db: Session, *keys: str) -> None:
    db.expire_all()
    for place in db.scalars(select(Place).where(Place.key.in_(keys))):
        place.visibility = "joueurs"
    db.commit()


def _switch(db: Session, on: bool) -> None:
    present.set_show_players(db, on)


def _move(db: Session, key: str) -> None:
    present.move_to(db, _place(db, key))


def _player_html(client: TestClient) -> str:
    pages = []
    for path in PLAYER_PAGES:
        answer = client.get(path)
        assert answer.status_code == 200, path
        pages.append(answer.text)
    return "\n".join(pages)


@pytest.fixture
def town(db: Session, tmp_path: Path, client: TestClient, other_client: TestClient) -> None:
    row = _setup(db, tmp_path)
    gate = _place(db, "ferry-gate")
    db.add(Place(key="smugglers-hole", name=HIDDEN_NAME, kind="piece", parent_id=gate.id))
    row.visibility = "joueurs"
    db.commit()
    _painted(db, row, "dm")
    _players(db, client, other_client)


# --- the switch ---------------------------------------------------------------------------------


def test_switch_route_is_dm_only_and_checks_its_value(
    db: Session, client: TestClient, other_client: TestClient, town: None
) -> None:
    # Players (logged in by the fixture): 404 before anything changes.
    token = csrf_token(client, "/joueur/jets")
    answer = client.post(
        "/mj/ici/joueurs", data={"valeur": "1", "csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 404
    assert present.players_see(db) is False
    # A visitor: no token, refused; a GET-less route.
    visitor = TestClient(client.app, base_url="http://testserver")
    assert visitor.post("/mj/ici/joueurs", data={"valeur": "1"}).status_code in (303, 403)
    # The DM.
    dm = TestClient(client.app, base_url="http://testserver")
    login(dm, "maitre")
    token = csrf_token(dm, "/mj/ici")
    for bad in ("2", "", "oui"):
        answer = dm.post(
            "/mj/ici/joueurs", data={"valeur": bad, "csrf_token": token}, follow_redirects=False
        )
        assert answer.status_code == 400
    assert present.players_see(db) is False
    answer = dm.post(
        "/mj/ici/joueurs", data={"valeur": "1", "csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303 and answer.headers["location"] == "/mj/ici"
    db.expire_all()
    assert present.players_see(db) is True
    page = dm.get("/mj/ici").text
    assert "Hide the Time and Place" in page and "Shown to the players" in page
    dm.post("/mj/ici/joueurs", data={"valeur": "0", "csrf_token": token})
    db.expire_all()
    assert present.players_see(db) is False
    assert "Show the Time and Place to Players" in dm.get("/mj/ici").text


def test_the_switch_is_off_by_default(db: Session) -> None:
    assert present.get(db).show_players is False
    assert present.player_line(db) is None


# --- the player line: switch off / on x hidden / visible / ancestor visible -------------------


def test_switch_off_nothing_reaches_a_player(
    db: Session, client: TestClient, other_client: TestClient, town: None
) -> None:
    _reveal(db, "tower-town", "low-ward", "ferry-gate")
    _move(db, "ferry-gate")
    for player in (client, other_client):
        html = _player_html(player)
        assert LINE not in html and "here-line" not in html
        assert "Day 1" not in html and "Morning" not in html
        assert "The Ferry Gate" not in html and HIDDEN_NAME not in html


def test_hidden_place_with_no_visible_ancestor_gives_time_only(
    db: Session, client: TestClient, other_client: TestClient, town: None
) -> None:
    _move(db, "smugglers-hole")
    _switch(db, True)
    line = present.player_line(db)
    assert line is not None and line.text == "Morning, Day 1" and line.place == ""
    for player in (client, other_client):  # another player gets the very same line
        html = _player_html(player)
        assert html.count(LINE) == len(PLAYER_PAGES)
        assert "Morning, Day 1" in html
        for name in (HIDDEN_NAME, "The Ferry Gate", "Low Ward"):
            assert name not in html
        # The given map's own title names the town on the Profile: the line itself does not.
        assert set(LINE_TEXT.findall(html)) == {"Morning, Day 1"}
        assert bare_numbers(html) == []


def test_a_hidden_place_names_only_its_nearest_visible_ancestor(
    db: Session, client: TestClient, town: None
) -> None:
    _reveal(db, "tower-town", "low-ward")  # the Ferry Gate and the hole stay DM only
    _move(db, "smugglers-hole")
    _switch(db, True)
    present.set_clock(db, 14, "dusk")
    assert present.player_line(db).text == "Dusk, Day 14 · Low Ward"
    html = _player_html(client)
    assert "Dusk, Day 14 · Low Ward" in html
    assert HIDDEN_NAME not in html and "The Ferry Gate" not in html


def test_a_visible_place_is_named(db: Session, client: TestClient, town: None) -> None:
    _reveal(db, "tower-town", "low-ward", "ferry-gate")
    _move(db, "ferry-gate")
    _switch(db, True)
    assert "Morning, Day 1 · The Ferry Gate" in _player_html(client)


def test_a_revealed_place_under_a_hidden_one_stays_hidden(
    db: Session, client: TestClient, town: None
) -> None:
    _reveal(db, "low-ward", "ferry-gate")  # Tower Town, above them, stays DM only
    _move(db, "ferry-gate")
    _switch(db, True)
    html = _player_html(client)
    assert "Morning, Day 1" in html
    for name in ("The Ferry Gate", "Low Ward"):
        assert name not in html
    assert set(LINE_TEXT.findall(html)) == {"Morning, Day 1"}


def test_nowhere_gives_time_only(db: Session, client: TestClient, town: None) -> None:
    _switch(db, True)
    assert present.player_line(db).text == "Morning, Day 1"


def test_dm_pages_and_visitors_never_get_the_player_line(
    db: Session, client: TestClient, town: None
) -> None:
    _reveal(db, "tower-town", "low-ward", "ferry-gate")
    _move(db, "ferry-gate")
    _switch(db, True)
    dm = TestClient(client.app, base_url="http://testserver")
    login(dm, "maitre")
    for path in ("/mj", "/mj/ici", "/mj/lieux/ferry-gate"):
        assert LINE not in dm.get(path).text, path
    visitor = TestClient(client.app, base_url="http://testserver")
    for path in PLAYER_PAGES:
        answer = visitor.get(path, follow_redirects=False)
        assert answer.status_code == 303 and LINE not in answer.text
    assert LINE not in visitor.get("/connexion").text


def test_the_line_never_carries_a_suggestion_or_its_source(
    db: Session, client: TestClient, town: None
) -> None:
    _switch(db, True)
    present.suggest(db, _place(db, "ferry-gate"), "display")
    html = _player_html(client)
    assert "shown on the Display" not in html and "The Ferry Gate" not in html
    assert "here-suggestion" not in html


# --- the TV: same switch, same rule, through the existing poll --------------------------------


def _dm_client(client: TestClient) -> TestClient:
    dm = TestClient(client.app, base_url="http://testserver")
    login(dm, "maitre")
    return dm


def test_tv_idle_and_generic_follow_the_switch(db: Session, client: TestClient, town: None) -> None:
    dm = _dm_client(client)
    _move(db, "smugglers-hole")
    _reveal(db, "tower-town", "low-ward")
    state = dm.get("/mj/display/etat")
    assert state.headers["x-display-key"] == "generic" and "display__here" not in state.text
    _switch(db, True)
    state = dm.get("/mj/display/etat")
    key = state.headers["x-display-key"]
    assert key.startswith("generic-h") and "display__here" in state.text
    assert "Morning, Day 1 · Low Ward" in state.text and HIDDEN_NAME not in state.text
    # Unchanged present: the same key (no swap); a clock change: a new key, once.
    assert dm.get("/mj/display/etat").headers["x-display-key"] == key
    present.advance(db, "part")
    moved = dm.get("/mj/display/etat")
    assert moved.headers["x-display-key"] not in (key, "generic")
    assert "Midday, Day 1 · Low Ward" in moved.text
    assert dm.get("/mj/display/etat").headers["x-display-key"] == moved.headers["x-display-key"]
    # The full page carries it too.
    assert "display__here" in dm.get("/mj/display").text
    # Off again: exactly the old key.
    _switch(db, False)
    state = dm.get("/mj/display/etat")
    assert state.headers["x-display-key"] == "generic" and "display__here" not in state.text


def test_tv_place_and_scene_modes_never_show_the_line(
    db: Session, client: TestClient, town: None
) -> None:
    dm = _dm_client(client)
    _reveal(db, "tower-town", "low-ward", "ferry-gate")
    gate = _place(db, "ferry-gate")
    gate.display_text = "The river slaps the stones."
    db.commit()
    _move(db, "ferry-gate")
    _switch(db, True)
    si.show_place(db, gate)
    state = dm.get("/mj/display/etat")
    assert si.display_state(db).mode == "place"
    assert "display__here" not in state.text and "Morning, Day 1" not in state.text


def test_tv_idle_mode_carries_the_line_and_its_digest(
    db: Session, client: TestClient, town: None
) -> None:
    from tests.test_scenes_pages import _done

    dm = _dm_client(client)
    idle = _done(db, _place(db, "low-ward"))
    settings = db.get(SceneSettings, 1) or SceneSettings(id=1)
    db.add(settings)
    settings.idle_image_id = idle.id
    db.commit()
    assert dm.get("/mj/display/etat").headers["x-display-key"] == f"idle-{idle.id}"
    _switch(db, True)
    state = dm.get("/mj/display/etat")
    line = present.player_line(db)
    assert state.headers["x-display-key"] == f"idle-{idle.id}-h{line.digest}"
    assert '<p class="display__here">Morning, Day 1</p>' in state.text
    # A scene on the Display: no line (and the key is the scene's, untouched).
    shown = _done(db, _place(db, "ferry-gate"))
    token = csrf_token(dm, "/mj/scenes")
    dm.post(f"/mj/scenes/{shown.id}/afficher", data={"csrf_token": token})
    state = dm.get("/mj/display/etat")
    assert state.headers["x-display-key"] == f"scene-{shown.id}"
    assert "display__here" not in state.text and "Morning, Day 1" not in state.text


def test_strip_poll_still_answers_204_with_the_switch_on(
    db: Session, client: TestClient, town: None
) -> None:
    from app.routes.scenes import now_context

    dm = _dm_client(client)
    _switch(db, True)
    key = now_context(db)["now_key"]
    assert dm.get(f"/mj/display/maintenant?vue={key}").status_code == 204
    present.advance(db, "part")  # the TV line changed: the strip swaps once
    db.expire_all()
    assert dm.get(f"/mj/display/maintenant?vue={key}").status_code == 200
    key = now_context(db)["now_key"]
    assert dm.get(f"/mj/display/maintenant?vue={key}").status_code == 204


# --- the maps: only markers the player already sees --------------------------------------------


def _tier(client: TestClient) -> str:
    answer = client.get(PLAYER_LOW)
    assert answer.status_code == 200
    return answer.text


def _city(client: TestClient) -> str:
    answer = client.get(PLAYER_CITY)
    assert answer.status_code == 200
    return answer.text


def test_switch_off_no_mark_on_player_maps_but_the_dm_sees_the_party(
    db: Session, client: TestClient, town: None
) -> None:
    _move(db, "ferry-gate-tollbooth")
    _move(db, "ferry-gate")
    for html in (_tier(client), _city(client)):
        assert not MARK_CLASSES.search(html)
    dm = _dm_client(client)
    page = dm.get(DM_LOW).text
    assert "tiermap__mark--here" in page and "The party is here" in page
    assert "tiermap__mark--visited" in page
    city = dm.get("/mj/lieux/tower-town/plan").text
    assert "citymap__node--here" in city and "The party is here" in city


def test_pin_on_a_player_marker(db: Session, client: TestClient, town: None) -> None:
    _move(db, "ferry-gate")
    _switch(db, True)
    page = _tier(client)
    assert re.search(r'tiermap__mark--here[^"]*" [^>]*data-tiermap-marker="ferry-gate"', page)
    assert "You are here" in page and "The party is here" not in page
    city = _city(client)
    assert re.search(r'citymap__node--here[^"]*"[^>]*data-citymap-node="ferry-gate"', city)
    assert "You are here" in city


def test_a_hidden_present_pins_its_nearest_public_marker_never_its_name(
    db: Session, client: TestClient, other_client: TestClient, town: None
) -> None:
    _move(db, "smugglers-hole")
    _switch(db, True)
    for player in (client, other_client):
        page = _tier(player)
        assert re.search(r'tiermap__mark--here[^"]*" [^>]*data-tiermap-marker="ferry-gate"', page)
        assert HIDDEN_NAME not in page and "smugglers-hole" not in page
        city = _city(player)
        assert HIDDEN_NAME not in city and "smugglers-hole" not in city


def test_a_present_on_no_public_marker_pins_nothing(
    db: Session, client: TestClient, town: None
) -> None:
    _move(db, "whisper-vault")  # secret layer, interior tier: on no player map
    _switch(db, True)
    for html in (_tier(client), _city(client)):
        assert "--here" not in html and "You are here" not in html
        assert "Whisper Vault" not in html


def test_visited_marks_only_on_allow_list_markers(
    db: Session, client: TestClient, town: None
) -> None:
    _move(db, "whisper-vault")
    _move(db, "ferry-gate-tollbooth")
    _move(db, "smugglers-hole")
    _move(db, "bell-hall-heart")
    _switch(db, True)
    page = _tier(client)
    assert re.search(
        r'tiermap__mark--visited[^"]*" [^>]*data-tiermap-marker="ferry-gate-tollbooth"', page
    )
    assert "Whisper Vault" not in page and HIDDEN_NAME not in page
    city = _city(client)
    assert "citymap-inset__spot--visited" in city
    # The heart of the Bell Hall is a spot of its rings: its line in the list says so.
    assert re.search(r"The Heart Bell</a> <span class=\"pill pill--ok\">You are here", city) or (
        'The Heart Bell <span class="pill pill--ok">You are here' in city
    )
    assert "Whisper Vault" not in city and "Visited" in city
    marks = present.map_marks(db, {"ferry-gate", "ferry-gate-tollbooth"}, dm=False)
    assert marks.visited == frozenset({"ferry-gate", "ferry-gate-tollbooth"})
    assert marks.here_key == ""


def test_map_marks_for_a_player_are_empty_while_the_switch_is_off(db: Session, town: None) -> None:
    _move(db, "ferry-gate")
    assert present.map_marks(db, {"ferry-gate"}, dm=False) == present.MapMarks()
    assert present.map_marks(db, {"ferry-gate"}, dm=True).here_key == "ferry-gate"
    row = place_maps.get_map(db, _place(db, "tower-town"))
    page = tier_maps.tier_page(
        db, _place(db, "tower-town"), row, "low-ward", viewer=Viewer(dm=False)
    )
    assert page is not None and page.here_key == "" and page.visited == frozenset()


# --- the Here page ------------------------------------------------------------------------------


def test_here_page_lists_footprints_and_the_switch(
    db: Session, client: TestClient, town: None
) -> None:
    dm = _dm_client(client)
    _move(db, "ferry-gate")
    present.set_episode(db, 2)
    present.set_clock(db, 3, "dusk")
    _move(db, "smugglers-hole")
    page = dm.get("/mj/ici").text
    assert "Footprints" in page and "Day 3 · Dusk · Episode 2" in page
    assert HIDDEN_NAME in page and "Day 1 · Morning" in page
    assert "Hidden from the players" in page and "Show the Time and Place to Players" in page
    assert "data-confirm" in page
    assert bare_numbers(page) == []
    assert "<details open" not in page
    for _ in range(6):
        _move(db, "ferry-gate")
        _move(db, "smugglers-hole")
    page = dm.get("/mj/ici").text
    assert 'id="here-footprints-older"' in page and "Older Footprints · " in page
    assert bare_numbers(page) == []


def test_migration_column_default(db: Session) -> None:
    row = present.get(db)
    assert isinstance(row, CampaignPresent) and row.show_players is False
