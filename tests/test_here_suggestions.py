"""Here and Now, stage 2: actions SUGGEST a move (« We Are Here / Not Now » bar) and Travel
drives the clock while a journey is linked.

Invented names only (the scene test world: Land of Test > Town of Test > Test Hall > The Vault;
the travel test party Wren Ashdown and Odo Fallow).
"""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleMap,
    CampaignPresent,
    Journey,
    PartyFootprint,
    Role,
    SceneImage,
)
from app.services.here import present
from app.services.scenes import scene_images as si
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user
from tests.test_scene_images import FakeSource, _world
from tests.test_scenes_pages import MESSAGE, _done
from tests.test_travel import _journey, _post, dm, library, table

TRAVEL_FIXTURES = (dm, library, table)  # the travel test party and its DM client

BAR = 'class="here-suggestion"'


def _dm(db: Session, client: TestClient) -> dict:
    world = _world(db)
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    return world


def _send(client: TestClient, path: str, data: dict | None = None, page: str = "/mj/ici"):
    token = csrf_token(client, page)
    return client.post(path, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


def _row(db: Session) -> CampaignPresent:
    db.expire_all()
    return present.get(db)


def _map(db: Session, place_id: int | None, name: str = "Hall Floor") -> BattleMap:
    battle_map = BattleMap(
        name=name,
        cols=10,
        rows=10,
        image=b"",
        image_type="image/webp",
        image_sha256=name[:12],
        generated=place_id is not None,
        place_id=place_id,
    )
    db.add(battle_map)
    db.commit()
    return battle_map


# --- guards ---


def test_the_answer_route_is_dm_only(
    db: Session, client: TestClient, other_client: TestClient
) -> None:
    _world(db)
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zed Test", make_user(db, "zed", Role.PLAYER))
    answer = client.post("/mj/ici/suggestion", data={"valeur": "oui"}, follow_redirects=False)
    assert answer.status_code in (303, 403)
    login(other_client, "zed")
    token = csrf_token(other_client, "/joueur/jets")
    answer = other_client.post(
        "/mj/ici/suggestion", data={"valeur": "oui", "csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 404


# --- suggestions from actions ---


def test_showing_a_place_suggests_it_and_the_bar_answers(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    world["hall"].display_text = "A squat hall full of smoke."
    db.commit()
    present.move_to(db, world["city"])
    _send(client, "/mj/display/lieu", {"cle": "hall", "retour": "/mj/ici"})
    row = _row(db)
    assert (row.suggested_place_id, row.suggested_source) == (world["hall"].id, "display")
    assert row.place_id == world["city"].id  # a suggestion never moves the party
    page = client.get("/mj/combat").text
    assert BAR in page and "Test Hall · Town of Test" in page
    assert "(shown on the Display)" in page and 'name="retour" value="/mj/combat"' in page
    assert bare_numbers(page) == []
    # The TV Display never shows it.
    assert "here-suggestion" not in client.get("/mj/display").text
    # « We Are Here »: one footprint with the suggestion's source, the bar is gone.
    answer = _send(client, "/mj/ici/suggestion", {"valeur": "oui", "retour": "/mj/combat"})
    assert answer.headers["location"] == "/mj/combat"
    row = _row(db)
    assert row.place_id == world["hall"].id and row.suggested_place_id is None
    newest = db.scalars(select(PartyFootprint).order_by(PartyFootprint.id.desc())).first()
    assert (newest.place_name, newest.source) == ("Test Hall", "display")
    assert BAR not in client.get("/mj").text
    # Same place again: nothing suggested.
    _send(client, "/mj/display/lieu", {"cle": "hall", "retour": "/mj/ici"})
    assert _row(db).suggested_place_id is None


def test_not_now_clears_and_a_foreign_return_path_is_ignored(
    db: Session, client: TestClient
) -> None:
    world = _dm(db, client)
    assert present.suggest(db, world["room"], "display")
    assert not present.suggest(db, world["room"], "battle")  # already proposed
    answer = _send(client, "/mj/ici/suggestion", {"valeur": "non", "retour": "https://x.test/"})
    assert answer.headers["location"] == "/mj/ici"
    row = _row(db)
    assert row.suggested_place_id is None and row.place_id is None
    assert db.scalar(select(PartyFootprint)) is None
    # Nothing pending: a flash error, still a redirect.
    answer = _send(client, "/mj/ici/suggestion", {"valeur": "oui"})
    assert answer.status_code == 303
    assert "no suggested move" in client.get("/mj/ici").text
    # Answered on the dashboard (`retour=/mj`, what base.html prints there): back to the dashboard.
    assert present.suggest(db, world["room"], "display")
    assert 'name="retour" value="/mj"' in client.get("/mj").text
    answer = _send(client, "/mj/ici/suggestion", {"valeur": "non", "retour": "/mj"})
    assert answer.headers["location"] == "/mj"
    assert _send(client, "/mj/ici/suggestion", {"valeur": "maybe"}).status_code == 400


def test_moving_there_by_hand_answers_the_suggestion(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    present.suggest(db, world["room"], "scene")
    present.move_to(db, world["room"])
    assert _row(db).suggested_place_id is None
    assert present.pending_suggestion(db) is None


def test_sending_a_scene_suggests_its_place(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["room"])
    _send(client, f"/mj/scenes/{scene.id}/afficher", page="/mj/scenes")
    row = _row(db)
    assert (row.suggested_place_id, row.suggested_source) == (world["room"].id, "scene")
    assert "(scene sent to the Display)" in client.get("/mj/scenes").text
    _send(client, "/mj/ici/suggestion", {"valeur": "oui"})
    newest = db.scalars(select(PartyFootprint)).one()
    assert newest.source == "scene"


def test_a_scene_shown_when_ready_suggests_nothing(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = si.start_scene(db, world["hall"], MESSAGE, [], [])
    scene.show_when_ready = True
    db.commit()
    si.run_scene_job(scene.id, FakeSource())
    db.expire_all()
    assert db.get(SceneImage, scene.id).on_display is True
    assert _row(db).suggested_place_id is None


def test_starting_a_battle_on_a_place_map_suggests_the_place(
    db: Session, client: TestClient
) -> None:
    world = _dm(db, client)
    library_map = _map(db, None, "Plain Field")
    _send(client, "/mj/combat", {"carte": str(library_map.id)}, page="/mj/combat")
    assert db.scalar(select(Battle)) is not None
    assert _row(db).suggested_place_id is None  # a library map has no place
    hall_map = _map(db, world["hall"].id)
    _send(client, "/mj/combat", {"carte": str(hall_map.id)}, page="/mj/combat")
    row = _row(db)
    assert (row.suggested_place_id, row.suggested_source) == (world["hall"].id, "battle")
    assert "(battle started)" in client.get("/mj").text


def test_the_bar_never_reaches_a_player(
    db: Session, client: TestClient, other_client: TestClient
) -> None:
    world = _dm(db, client)
    make_character(db, "Zed Test", make_user(db, "zed", Role.PLAYER))
    present.suggest(db, world["hall"], "display")
    login(other_client, "zed")
    for path in ("/joueur/jets", "/joueur/actions", "/joueur/fiche", "/joueur/profil"):
        page = other_client.get(path)
        assert page.status_code == 200, path
        assert "here-suggestion" not in page.text and "We Are Here" not in page.text, path
        assert "/mj/ici" not in page.text, path


# --- Travel drives the clock ---


def _clock(db: Session) -> tuple[int, str, int | None]:
    row = _row(db)
    return row.day, row.part, row.journey_id


def _fresh(db: Session, journey: Journey) -> Journey:
    db.expire_all()
    found = db.get(Journey, journey.id)
    assert found is not None
    return found


def test_travel_links_the_journey_and_sets_the_clock_absolutely(
    db: Session, dm: TestClient, table: dict
) -> None:
    present.set_clock(db, 5, "morning")
    journey = _journey(db, table)
    # A note on a journey that has not set off links nothing.
    _post(dm, journey, "/note", {"texte": "Packing."})
    assert _clock(db) == (5, "morning", None)
    _post(dm, journey, "/suivant", {"mode": "interaction"})  # dawn -> the morning step
    assert _clock(db) == (5, "morning", journey.id)
    assert _fresh(db, journey).world_day_start == 5
    _post(dm, journey, "/suivant", {"mode": "jour"})  # settles the day: night of day 1
    assert _clock(db) == (5, "night", journey.id)
    _post(dm, journey, "/suivant", {"mode": "jour"})  # day 2
    assert _clock(db) == (6, "night", journey.id)
    page = dm.get("/mj/ici").text
    assert "Time follows the journey" in page and f'href="/mj/voyages/{journey.id}"' in page
    # Undo takes the clock back with the journey (absolute, never added).
    _post(dm, journey, "/annuler")
    assert _clock(db) == (5, "night", journey.id)
    # The DM's buttons still work; the next travel action sets the clock again.
    present.advance(db, "dawn")
    assert _clock(db)[:2] == (6, "dawn")
    _post(dm, journey, "/note", {"texte": "Still at camp."})
    assert _clock(db) == (5, "night", journey.id)


def test_a_journey_started_late_in_the_day_sets_off_tomorrow(
    db: Session, dm: TestClient, table: dict
) -> None:
    present.set_clock(db, 5, "evening")
    journey = _journey(db, table)
    _post(dm, journey, "/suivant", {"mode": "interaction"})
    assert _clock(db) == (6, "morning", journey.id)


def test_march_hours_map_to_parts_of_the_day() -> None:
    assert [present._march_part(h) for h in (None, 0, 3, 3.5, 5, 6, 10)] == [
        "morning",
        "morning",
        "morning",
        "midday",
        "midday",
        "afternoon",
        "afternoon",
    ]


def test_arrival_at_a_place_suggests_it_and_unlinks(
    db: Session, dm: TestClient, table: dict
) -> None:
    world = _world(db)
    present.set_clock(db, 3, "dawn")
    journey = _journey(db, table, t1_distance="6", arrivee=str(world["hall"].id))
    html = _post(dm, journey, "/suivant", {"mode": "jour"})
    ended = _fresh(db, journey)
    assert ended.status == "arrived" and ended.world_day_start == 3
    # 6 miles at 3 miles an hour: arrived in the morning; the clock is the DM's again.
    assert _clock(db) == (3, "morning", None)
    row = _row(db)
    assert (row.suggested_place_id, row.suggested_source) == (world["hall"].id, "journey")
    page = dm.get(f"/mj/voyages/{journey.id}").text
    assert page.count(BAR) == 1 and "(journey arrived)" in page  # in the play area only
    assert f'name="retour" value="/mj/voyages/{journey.id}"' in page
    assert BAR in dm.get("/mj").text
    # The HTMX play answer of the arrival shows the bar too.
    assert "Arrived" in html
    # Undo the arrival: the journey is followed again and the proposal is dropped.
    _post(dm, journey, "/annuler")
    assert _fresh(db, journey).status == "active"
    assert _clock(db) == (3, "dawn", journey.id)  # back to the journey's first dawn
    assert _row(db).suggested_place_id is None


def test_the_htmx_arrival_answer_carries_the_bar(db: Session, dm: TestClient, table: dict) -> None:
    world = _world(db)
    journey = _journey(db, table, t1_distance="6", t1_fin=str(world["room"].id))
    token = csrf_token(dm, f"/mj/voyages/{journey.id}")
    answer = dm.post(
        f"/mj/voyages/{journey.id}/suivant",
        data={"mode": "jour"},
        headers={"HX-Request": "true", "HX-Target": "journey-play", "X-CSRF-Token": token},
    )
    assert answer.status_code == 200 and "<html" not in answer.text
    assert BAR in answer.text and "The Vault · Test Hall" in answer.text


def test_arrival_at_a_text_destination_suggests_nothing(
    db: Session, dm: TestClient, table: dict
) -> None:
    journey = _journey(db, table, t1_distance="6", arrivee_texte="Mill")
    _post(dm, journey, "/suivant", {"mode": "jour"})
    assert _fresh(db, journey).status == "arrived"
    row = _row(db)
    assert row.suggested_place_id is None and row.journey_id is None


def test_abandoning_unlinks_the_journey(db: Session, dm: TestClient, table: dict) -> None:
    journey = _journey(db, table)
    _post(dm, journey, "/suivant", {"mode": "interaction"})
    assert _clock(db)[2] == journey.id
    token = csrf_token(dm, f"/mj/voyages/{journey.id}")
    dm.post(f"/mj/voyages/{journey.id}/terminer", data={"csrf_token": token})
    assert _clock(db)[2] is None


def test_a_second_active_journey_does_not_take_the_clock(
    db: Session, dm: TestClient, table: dict
) -> None:
    present.set_clock(db, 2, "dawn")
    first = _journey(db, table)
    second = _journey(db, table, nom="Other Road")
    _post(dm, first, "/suivant", {"mode": "interaction"})
    _post(dm, second, "/suivant", {"mode": "jour"})
    assert _clock(db) == (2, "morning", first.id)
    assert _fresh(db, second).world_day_start is None


def test_a_journey_followed_mid_way_carries_on_from_today(
    db: Session, dm: TestClient, table: dict
) -> None:
    present.set_clock(db, 10, "dawn")
    first = _journey(db, table)
    second = _journey(db, table, nom="Other Road")
    _post(dm, first, "/suivant", {"mode": "interaction"})
    _post(dm, second, "/suivant", {"mode": "jour"})  # night of its day 1, unfollowed
    _post(dm, second, "/suivant", {"mode": "jour"})  # night of its day 2, unfollowed
    assert _clock(db) == (10, "morning", first.id)
    token = csrf_token(dm, f"/mj/voyages/{first.id}")
    dm.post(f"/mj/voyages/{first.id}/terminer", data={"csrf_token": token})
    assert _clock(db) == (10, "morning", None)
    # The second journey is followed from now on: its day 2 is today, never Day 11.
    _post(dm, second, "/note", {"texte": "Camp."})
    assert _clock(db) == (10, "night", second.id)
    assert _fresh(db, second).world_day_start == 9
