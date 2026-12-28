"""Here and Now, stage 1: the party's present, the campaign clock and the DM Here page.

Invented names only (the scene test world: Land of Test > Town of Test > Test Hall > The Vault).
"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleMap,
    CampaignPresent,
    Encounter,
    Npc,
    PartyFootprint,
    Place,
    Role,
    Shop,
)
from app.routes.here import since_label
from app.services.here import present
from app.services.here.present import HereError, Moment
from app.services.scenes import scene_images as si
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user
from tests.test_scene_images import SECRET, _world
from tests.test_scenes_pages import _done

ROUTES = [
    ("get", "/mj/ici", {}),
    ("post", "/mj/ici/lieu", {"cle": "hall"}),
    ("post", "/mj/ici/annuler", {}),
    ("post", "/mj/ici/temps", {"quoi": "part"}),
    ("post", "/mj/ici/episode", {"numero": "2"}),
]


def _dm(db: Session, client: TestClient) -> dict:
    world = _world(db)
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    return world


def _post(client: TestClient, path: str, data: dict | None = None):
    token = csrf_token(client, "/mj/ici")
    return client.post(path, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


def _row(db: Session) -> CampaignPresent:
    db.expire_all()
    return present.get(db)


# --- guards ---


def test_routes_are_dm_only(db: Session, client: TestClient, other_client: TestClient) -> None:
    _world(db)
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zed Test", make_user(db, "zed", Role.PLAYER))
    for method, path, data in ROUTES:
        if method == "get":
            answer = client.get(path, follow_redirects=False)
        else:
            answer = client.post(path, data=data, follow_redirects=False)
        # Visitors: a GET goes to the login page; a POST without token is refused before that.
        assert answer.status_code in (303, 403), path
    login(other_client, "zed")
    for method, path, data in ROUTES:
        if method == "get":
            assert other_client.get(path).status_code == 404, path
        else:
            token = csrf_token(other_client, "/joueur/jets")
            answer = other_client.post(
                path, data={**data, "csrf_token": token}, follow_redirects=False
            )
            assert answer.status_code == 404, path
    assert client.get("/mj/ici", follow_redirects=False).status_code == 303
    login(client, "maitre")
    assert client.get("/mj/ici").status_code == 200
    assert db.scalar(select(PartyFootprint.id)) is None  # nothing moved by the players


# --- clock arithmetic ---


def test_moment_arithmetic() -> None:
    dusk = Moment(14, "dusk")
    assert dusk.label == "Day 14 · Dusk"
    assert dusk.next_part() == Moment(14, "evening")
    assert Moment(14, "night").next_part() == Moment(15, "dawn")
    assert Moment(14, "morning").next_dawn() == Moment(15, "dawn")
    assert Moment(14, "dawn").next_dawn() == Moment(15, "dawn")
    assert dusk.plus_days(3) == Moment(17, "dusk")
    assert Moment(1, "dawn").tick == 0
    assert Moment(2, "dawn").tick == Moment(1, "night").tick + 1


def test_clock_buttons_and_set(db: Session, client: TestClient) -> None:
    _dm(db, client)
    assert (_row(db).day, _row(db).part) == (1, "morning")
    assert _post(client, "/mj/ici/temps", {"quoi": "part"}).status_code == 303
    assert (_row(db).day, _row(db).part) == (1, "midday")
    _post(client, "/mj/ici/temps", {"quoi": "day"})
    assert (_row(db).day, _row(db).part) == (2, "midday")
    _post(client, "/mj/ici/temps", {"quoi": "dawn"})
    assert (_row(db).day, _row(db).part) == (3, "dawn")
    _post(client, "/mj/ici/temps", {"quoi": "set", "jour": "14", "moment": "night"})
    assert (_row(db).day, _row(db).part) == (14, "night")
    assert _row(db).clock_set_at is not None
    _post(client, "/mj/ici/temps", {"quoi": "part"})
    assert (_row(db).day, _row(db).part) == (15, "dawn")
    # Refused: day 0, not a number, unknown part, unknown action.
    for data in (
        {"quoi": "set", "jour": "0", "moment": "dawn"},
        {"quoi": "set", "jour": "x", "moment": "dawn"},
        {"quoi": "set", "jour": "3", "moment": "teatime"},
        {"quoi": "later"},
    ):
        assert _post(client, "/mj/ici/temps", data).status_code == 400, data
    assert (_row(db).day, _row(db).part) == (15, "dawn")
    with pytest.raises(HereError):
        present.set_clock(db, 0, "dawn")
    with pytest.raises(HereError):
        present.advance(db, "week")
    page = client.get("/mj/ici").text
    assert "Day 15 · Dawn" in page and "Long Rest: Next Dawn" in page


def test_episode_in_play(db: Session, client: TestClient) -> None:
    _dm(db, client)
    assert "Episode in Play · none" in client.get("/mj/ici").text
    _post(client, "/mj/ici/episode", {"numero": "3"})
    assert _row(db).episode == 3
    assert "Episode 3 in play" in client.get("/mj/ici").text
    _post(client, "/mj/ici/episode", {"numero": "abc"})
    assert _row(db).episode == 3
    _post(client, "/mj/ici/episode", {"numero": "0"})
    assert _row(db).episode == 3
    _post(client, "/mj/ici/episode", {"numero": ""})
    assert _row(db).episode is None


# --- moves and footprints ---


def test_move_writes_one_footprint_and_undo_restores(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    _post(client, "/mj/ici/temps", {"quoi": "set", "jour": "4", "moment": "dusk"})
    _post(client, "/mj/ici/episode", {"numero": "2"})
    assert _post(client, "/mj/ici/lieu", {"cle": "hall"}).status_code == 303
    rows = list(db.scalars(select(PartyFootprint)))
    assert len(rows) == 1
    step = rows[0]
    assert (step.place_id, step.place_name, step.day, step.part, step.episode, step.source) == (
        world["hall"].id,
        "Test Hall",
        4,
        "dusk",
        2,
        "move",
    )
    assert _row(db).place_id == world["hall"].id and _row(db).place_set_at is not None
    # The same place again writes nothing.
    _post(client, "/mj/ici/lieu", {"cle": "hall"})
    assert len(list(db.scalars(select(PartyFootprint)))) == 1
    _post(client, "/mj/ici/lieu", {"cle": "vault"})
    assert _row(db).place_id == world["room"].id
    assert len(list(db.scalars(select(PartyFootprint)))) == 2
    # Unknown key: 404, nothing moved.
    assert _post(client, "/mj/ici/lieu", {"cle": "nowhere"}).status_code == 404
    assert _row(db).place_id == world["room"].id
    # Undo: back to the hall, then nowhere, then refused.
    _post(client, "/mj/ici/annuler")
    assert _row(db).place_id == world["hall"].id
    _post(client, "/mj/ici/annuler")
    assert _row(db).place_id is None and _row(db).place_set_at is None
    assert db.scalar(select(PartyFootprint.id)) is None
    with pytest.raises(HereError):
        present.undo_move(db)
    answer = _post(client, "/mj/ici/annuler")
    assert answer.status_code == 303
    assert "There is no move to undo." in client.get("/mj/ici").text


def test_a_deleted_place_leaves_its_footprint_readable(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    present.move_to(db, world["room"])
    db.delete(db.get(Place, world["room"].id))
    db.commit()
    step = db.scalars(select(PartyFootprint)).one()
    assert step.place_id is None and step.place_name == "The Vault"
    assert _row(db).place_id is None


def test_since_label() -> None:
    now = datetime(2026, 12, 26, 20, 0, tzinfo=UTC)
    assert since_label(now - timedelta(minutes=20), now) == "since 20:40"
    assert since_label(now - timedelta(days=3), now) == "since 23 Dec"
    assert since_label(None, now) == ""


# --- the page ---


def test_empty_present_shows_only_the_clock_and_move_to(db: Session, client: TestClient) -> None:
    _dm(db, client)
    page = client.get("/mj/ici").text
    assert "Choose where the party is" in page and 'id="here-search"' in page
    assert "People Here" not in page and "Battle Maps" not in page
    assert "Undo Last Move" not in page
    assert bare_numbers(page) == []


def test_search_partial(db: Session, client: TestClient) -> None:
    _dm(db, client)
    partial = client.get(
        "/mj/ici", params={"q": "vault"}, headers={"HX-Request": "true", "HX-Target": "here-places"}
    ).text
    assert "<html" not in partial and partial.lstrip().startswith("<div")
    assert 'id="here-places"' in partial and "The Vault" in partial
    assert 'action="/mj/ici/lieu"' in partial and 'value="vault"' in partial
    assert "We Are Here" in partial
    nothing = client.get(
        "/mj/ici", params={"q": "zzzz"}, headers={"HX-Request": "true", "HX-Target": "here-places"}
    ).text
    assert "No place found for « zzzz »" in nothing


def test_here_lists_everything_for_the_place(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    hall = world["hall"]
    hall.display_text = "A squat hall full of smoke."
    db.add(Npc(key="keeper", name="Keeper Ann", title="Hall Keeper", place_id=hall.id))
    db.add(Shop(key="test-shop", name="Test Shop", place_id=hall.id, shop_type="gear"))
    db.add(
        BattleMap(
            name="Hall Floor",
            cols=10,
            rows=10,
            image=b"",
            image_type="image/webp",
            image_sha256="0" * 12,
            generated=True,
            place_id=hall.id,
        )
    )
    free = Encounter(name="Cellar Rats")
    used = Encounter(name="Used Ambush")
    db.add_all([free, used])
    db.flush()
    db.add(Battle(name="Old Fight", encounter_id=used.id))
    db.commit()
    _done(db, hall)
    present.move_to(db, hall)
    page = client.get("/mj/ici").text
    # Head: place label, since, path, links.
    assert "Test Hall · Town of Test" in page and "since " in page
    assert 'href="/mj/lieux/hall"' in page and 'href="/mj/scenes?dans=hall"' in page
    # People: occupants (with the NPC link) and residents.
    assert "Two porters" in page and "by the door · hauling crates" in page
    assert 'href="/mj/pnj/clerk"' in page and "Clerk Orm" in page
    assert 'href="/mj/pnj/keeper"' in page and "Hall Keeper" in page
    # Shops: Open / Close come back here.
    assert "Test Shop" in page and 'name="retour" value="ici"' in page
    # Display: Read Aloud, the place's scenes, New Scene.
    assert 'action="/mj/display/lieu"' in page and 'value="/mj/ici"' in page
    assert "Send to Display" in page and 'href="/mj/scenes/nouvelle?lieu=hall"' in page
    # Battle maps, New Battle Here, prepared encounters not owned by a battle.
    assert "Hall Floor" in page and 'href="/mj/combat/nouveau?lieu=hall"' in page
    assert "Cellar Rats" in page and "Used Ambush" not in page
    # Neighbours as « We Are Here » chips.
    assert 'aria-label="We Are Here: The Vault"' in page
    assert 'aria-label="We Are Here: Town of Test"' in page
    assert "Undo Last Move" in page and "data-confirm" in page
    # Never a DM note nor a description.
    assert SECRET not in page
    assert bare_numbers(page) == []
    # Every fold closed.
    assert "<details open" not in page and " open>" not in page


def test_shop_open_close_come_back_here(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    db.add(Shop(key="test-shop", name="Test Shop", place_id=world["hall"].id, shop_type="gear"))
    db.commit()
    shop = db.scalars(select(Shop)).one()
    answer = _post(client, f"/mj/boutiques/{shop.id}/ouvrir", {"retour": "ici"})
    assert answer.headers["location"] == "/mj/ici"
    answer = _post(client, f"/mj/boutiques/{shop.id}/fermer", {"retour": "ici"})
    assert answer.headers["location"] == "/mj/ici"


def test_scene_tree_marks_the_present_not_the_latest_scene(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    _done(db, world["room"])
    # A scene alone does not move the party.
    assert not any(_marked(node) for node in si.place_tree(db))
    assert "Current place" not in client.get("/mj/scenes").text
    present.move_to(db, world["city"])
    marked = [key for node in si.place_tree(db) for key in _marked(node)]
    assert marked == ["town"]
    page = client.get("/mj/scenes").text
    chips = page.split('class="scene-recent"')[1].split("</p>")[0]
    assert chips.count("Current place") == 1
    assert chips.index("lieu=town") < chips.index("Current place") < chips.index("lieu=vault")
    wizard = client.get("/mj/combat/nouveau").text
    assert wizard.split('class="scene-recent"')[1].split("</p>")[0].count("Current place") == 1


def _marked(node: si.PlaceNode) -> list[str]:
    found = [node.row.place.key] if node.here else []
    for child in node.children:
        found.extend(_marked(child))
    return found


def test_dashboard_block(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    page = client.get("/mj").text
    assert 'aria-labelledby="here-block-title"' in page and 'href="/mj/ici"' in page
    assert "No place set for the party yet." in page and "Day 1 · Morning" in page
    present.move_to(db, world["hall"])
    present.set_episode(db, 2)
    page = client.get("/mj").text
    assert "Test Hall · Town of Test" in page and "Episode 2 in play" in page
    assert bare_numbers(page) == []
