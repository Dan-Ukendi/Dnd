"""Scene Images, polish pass: guards, show-when-ready, Display state, Remote, reel, idle rotation,
clean up, coverage, picker, remembered choices, place page panel. Never calls Google."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import (
    Place,
    PlaceOccupant,
    PlaceVisual,
    Role,
    SceneImage,
    SceneSettings,
    SceneShowing,
    utcnow,
)
from app.services.here import present
from app.services.scenes import scene_images as si
from app.services.scenes.scene_images import SceneGenerationError
from tests.factories import bare_numbers, csrf_token, login, make_article, make_character, make_user
from tests.test_scene_images import SECRET, FakeSource, _world, png
from tests.test_scenes_pages import MESSAGE, _dm, _done, _post

REMOTE = {"HX-Request": "true", "HX-Target": "display-remote"}
STRIP = {"HX-Request": "true", "HX-Target": "scene-now"}


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Background jobs are recorded, not run: the scenes stay pending until the test decides."""
    scheduled: list[int] = []
    monkeypatch.setattr("app.routes.scenes.run_scene_job", scheduled.append)
    return scheduled


@pytest.fixture
def fake_job(monkeypatch: pytest.MonkeyPatch) -> FakeSource:
    """The background job runs at once with a fake source instead of Google."""
    source = FakeSource()
    monkeypatch.setattr(
        "app.routes.scenes.run_scene_job", lambda sid: si.run_scene_job(sid, source)
    )
    return source


def _press(client: TestClient, path: str, data: dict | None = None, headers: dict | None = None):
    token = csrf_token(client, "/mj/scenes")
    return client.post(
        path,
        data={**(data or {}), "csrf_token": token},
        headers=headers or {},
        follow_redirects=False,
    )


def _state(client: TestClient) -> dict[str, str]:
    response = client.get("/mj/display/etat")
    assert response.status_code == 200 and "<html" not in response.text
    return {
        key.removeprefix("x-display-"): value
        for key, value in response.headers.items()
        if key.startswith("x-display-")
    }


def _settings(db: Session) -> SceneSettings:
    db.expire_all()
    return db.get(SceneSettings, 1)


# --- paid-generation guards --------------------


def test_a_double_submit_buys_one_image(db: Session, client: TestClient, jobs: list[int]) -> None:
    world = _dm(db, client)
    data = {"lieu": "hall", "message": MESSAGE, "occupant": [str(world["own"].id)], "vue": "inside"}
    first = _post(client, "/mj/scenes", data)
    second = _post(client, "/mj/scenes", data)
    assert first.headers["location"] == second.headers["location"] == "/mj/scenes/1"
    assert jobs == [1]
    other = _post(client, "/mj/scenes", {**data, "vue": "outside"})  # a real change: a new image
    assert other.headers["location"] == "/mj/scenes/2" and jobs == [1, 2]

    # Regenerate twice in a row: the second answer is the scene still being generated.
    si.run_scene_job(1, FakeSource())
    again = _post(client, "/mj/scenes/1/regenerer")
    twice = _post(client, "/mj/scenes/1/regenerer")
    assert again.headers["location"] == twice.headers["location"] == "/mj/scenes/3"
    assert jobs == [1, 2, 3]

    # After the window the same request is a new image again.
    for scene in db.scalars(select(SceneImage)):
        scene.created_at = utcnow() - si.DUPLICATE_WINDOW * 2
    db.commit()
    later = _post(client, "/mj/scenes", data)
    assert later.headers["location"] == "/mj/scenes/4"


def test_forms_that_cost_money_are_sent_once(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    form = client.get("/mj/scenes/nouvelle?lieu=hall").text
    assert 'action="/mj/scenes" data-once data-scene-form' in form
    page = client.get(f"/mj/scenes/{scene.id}").text
    assert f'action="/mj/scenes/{scene.id}/regenerer" data-once' in page
    assert "It is a new paid image; this one is kept." in page


# --- show when ready, curtain --------------------


def test_show_when_ready_puts_the_finished_image_on_the_display(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    world = _dm(db, client)
    shown = _done(db, world["room"])
    si.set_display(db, shown)
    si.set_filter(db, "alarm")
    response = _post(
        client,
        "/mj/scenes",
        {"lieu": "hall", "message": MESSAGE, "quand_pret": ["0", "1"], "rideau": ["0", "1"]},
    )
    scene_id = int(response.headers["location"].rsplit("/", 1)[1])
    assert _settings(db).display_curtain is True  # lowered while it generates
    assert _state(client) == {
        "key": f"scene-{shown.id}",
        "curtain": "1",
        "filter": "alarm",
        "focus": "",
        "entrance": "fade",
    }
    pending = client.get(f"/mj/scenes/{scene_id}").text
    assert "It will go to the Display by itself." in pending
    strip = client.get("/mj/display/maintenant").text
    assert "Curtain down" in strip and "Generating: Test Hall" in strip

    si.run_scene_job(scene_id, FakeSource())
    state = _state(client)
    assert state["key"] == f"scene-{scene_id}"
    assert state["curtain"] == "0" and state["filter"] == ""  # a new picture arrives clean
    db.expire_all()
    assert db.get(SceneImage, shown.id).on_display is False
    assert [row.scene_image_id for row in db.scalars(select(SceneShowing).order_by("id"))] == [
        shown.id,
        scene_id,
    ]


def test_a_failed_show_when_ready_changes_nothing_on_the_display(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    world = _dm(db, client)
    shown = _done(db, world["room"])
    si.set_display(db, shown)
    response = _post(client, "/mj/scenes", {"lieu": "hall", "message": MESSAGE, "quand_pret": "1"})
    scene_id = int(response.headers["location"].rsplit("/", 1)[1])
    si.run_scene_job(scene_id, FakeSource(error=SceneGenerationError("blocked")))
    assert _state(client)["key"] == f"scene-{shown.id}"
    db.expire_all()
    assert db.get(SceneImage, scene_id).on_display is False


def test_without_the_tick_the_finished_image_waits(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    _dm(db, client)
    _post(client, "/mj/scenes", {"lieu": "hall", "message": MESSAGE, "quand_pret": "0"})
    si.run_scene_job(1, FakeSource())
    assert _state(client)["key"] == "generic"
    assert db.scalar(select(SceneShowing)) is None


# --- Display state --------------------


def test_display_state_transitions_and_headers(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    first, second = _done(db, world["hall"]), _done(db, world["room"], (10, 90, 200))
    assert _state(client) == {
        "key": "generic",
        "curtain": "0",
        "filter": "",
        "focus": "",
        "entrance": "fade",
    }
    # Nothing shown: no spotlight; a filter is stored but only a still scene wears it.
    assert _press(client, "/mj/display/zoom", {"x": "10", "y": "20"}).status_code == 303
    assert _settings(db).display_focus_x is None

    _press(client, f"/mj/scenes/{first.id}/afficher")
    _press(client, "/mj/display/filtre", {"valeur": "firelight"})
    _press(client, "/mj/display/zoom", {"x": "30", "y": "140"})  # out of range: refused
    assert _state(client)["focus"] == ""
    _press(client, "/mj/display/zoom", {"x": "30", "y": "70"})
    _press(client, "/mj/display/entree", {"valeur": "unblur"})
    _press(client, "/mj/display/rideau", {"valeur": "1"})
    assert _state(client) == {
        "key": f"scene-{first.id}",
        "curtain": "1",
        "filter": "firelight",
        "focus": "30,70",
        "entrance": "unblur",
    }
    page = client.get("/mj/display").text
    assert 'data-curtain="1"' in page and 'data-filter="firelight"' in page
    assert 'data-focus="30,70"' in page and 'data-zoom="2.2"' in page
    assert "display__stage--unblur" in page and f'data-display-key="scene-{first.id}"' in page
    assert "style=" not in page and "<script>" not in page and "csrf_token" not in page
    assert "data-display-lost hidden" in page

    _press(client, "/mj/display/zoom/retirer")
    _press(client, "/mj/display/rideau", {"valeur": "0"})
    state = _state(client)
    assert state["focus"] == "" and state["curtain"] == "0" and state["filter"] == "firelight"

    # The next image arrives clean; the entrance chosen stays.
    _press(client, "/mj/display/zoom", {"x": "5", "y": "5"})
    _press(client, f"/mj/scenes/{second.id}/afficher")
    assert _state(client) == {
        "key": f"scene-{second.id}",
        "curtain": "0",
        "filter": "",
        "focus": "",
        "entrance": "unblur",
    }
    _press(client, "/mj/display/filtre", {"valeur": "dream"})
    _press(client, "/mj/display/vider")
    assert _state(client) == {
        "key": "generic",
        "curtain": "0",
        "filter": "",
        "focus": "",
        "entrance": "unblur",
    }
    for path, value in (("entree", "wipe"), ("filtre", "sepia")):
        assert _press(client, f"/mj/display/{path}", {"valeur": value}).status_code == 400


def test_title_card_on_the_display(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    si.set_display(db, scene)
    stage = client.get("/mj/display/etat").text
    assert "display__card-title" in stage and "Test Hall" in stage and "Town of Test" in stage
    assert MESSAGE in stage  # only as the alt text of the picture

    _press(
        client, f"/mj/scenes/{scene.id}/titre", {"titre": ["0", "1"], "legende": " Trois  jours "}
    )
    stage = client.get("/mj/display/etat").text
    assert "Trois jours" in stage and "Test Hall" not in stage and "Town of Test" not in stage
    assert "Shows « Trois jours »" in client.get(f"/mj/scenes/{scene.id}").text

    _press(client, f"/mj/scenes/{scene.id}/titre", {"titre": "0", "legende": "Trois jours"})
    stage = client.get("/mj/display/etat").text
    assert "display__card" not in stage and "Trois jours" not in stage
    assert "Nothing is written over the picture." in client.get(f"/mj/scenes/{scene.id}").text

    # Chosen on the form too.
    _post(
        client, "/mj/scenes", {"lieu": "vault", "message": "", "titre": "0", "legende": "Plus bas"}
    )
    made = db.scalar(select(SceneImage).order_by(SceneImage.id.desc()))
    assert made.show_title is False and made.caption == "Plus bas"


# --- strip and Remote --------------------


def test_now_strip_on_every_scene_page(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    for path in ("/mj/scenes", "/mj/scenes/nouvelle?lieu=hall", "/mj/scenes/couverture"):
        page = client.get(path).text
        assert 'id="scene-now"' in page and "Display idle" in page, path
        assert "The world's title screen is showing." in page
    si.set_idle(db, scene)
    assert "The idle background is showing." in client.get("/mj/display/maintenant").text
    si.set_display(db, scene)
    strip = client.get("/mj/display/maintenant")
    assert "<html" not in strip.text and "Now on Display" in strip.text
    assert "Test Hall · Town of Test" in strip.text
    assert f"/mj/scenes/{scene.id}/vignette" in strip.text
    assert 'hx-trigger="every 5s"' in strip.text
    # One slim line: the place, the state and the buttons; the scene message is not repeated.
    assert MESSAGE not in strip.text and "scene-now__message" not in strip.text
    assert strip.text.count("<img") == 1

    # HTMX actions from the strip answer the strip itself.
    lowered = _press(client, "/mj/display/rideau", {"valeur": "1"}, STRIP)
    assert lowered.status_code == 200 and lowered.text.lstrip().startswith("<aside")
    assert "Curtain down" in lowered.text and "Lift the Curtain" in lowered.text
    cleared = _press(client, "/mj/display/vider", headers=STRIP)
    assert "Display idle" in cleared.text and "Curtain down" not in cleared.text
    assert bare_numbers(strip.text) == []


def test_remote_page_and_actions(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    first, second = _done(db, world["hall"]), _done(db, world["room"], (10, 90, 200))
    page = client.get("/mj/display/telecommande").text
    assert "The Display is idle" in page and 'id="display-remote"' in page
    assert "Latest images" in page and f"/mj/scenes/{second.id}/vignette" in page
    for label in ("Curtain", "Blackout", "Previous", "Next", "Lights Out", "Hard Cut"):
        assert label in page, label
    assert "Play Tonight" in page
    assert bare_numbers(page) == []
    partial = client.get("/mj/display/telecommande", headers=REMOTE).text
    assert "<html" not in partial and partial.lstrip().startswith("<div")

    shown = _press(client, f"/mj/scenes/{first.id}/afficher", headers=REMOTE)
    assert shown.status_code == 200 and "<html" not in shown.text
    assert "On the Display" in shown.text and "data-spotlight" in shown.text
    assert "Test Hall · Town of Test" in shown.text

    spot = _press(client, "/mj/display/zoom", {"x": "25", "y": "60"}, REMOTE)
    assert 'data-focus="25,60"' in spot.text and "Pull Back" in spot.text
    assert "The Display is pushed in." in spot.text
    back = _press(client, "/mj/display/zoom/retirer", headers=REMOTE)
    assert "Pull Back" not in back.text and "data-focus" not in back.text

    mood = _press(client, "/mj/display/filtre", {"valeur": "lights_out"}, REMOTE)
    assert "Filter: Lights Out" in mood.text
    entrance = _press(client, "/mj/display/entree", {"valeur": "cut"}, REMOTE)
    assert _state(client)["entrance"] == "cut" and "Hard Cut" in entrance.text

    black = _press(client, "/mj/display/vider", headers=REMOTE)
    assert "The Display is idle" in black.text
    refused = _press(client, "/mj/display/zoom", {"x": "25", "y": "60"}, REMOTE)
    assert refused.status_code == 200 and "No scene is on the Display." in refused.text

    # Without HTMX every button still works: flash, then back to the Remote.
    plain = _press(
        client, "/mj/display/rideau", {"valeur": "1", "retour": "/mj/display/telecommande"}
    )
    assert plain.status_code == 303 and plain.headers["location"] == "/mj/display/telecommande"
    assert "Curtain lowered." in client.get("/mj/display/telecommande").text


def test_send_to_display_returns_where_it_was_pressed(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    for retour, expected in (
        ("/mj/scenes/archives?etat=", "/mj/scenes/archives?etat="),
        ("/mj/lieux/hall", "/mj/lieux/hall"),
        ("/mj/scenes/nouvelle?lieu=hall", "/mj/scenes/nouvelle?lieu=hall"),
        ("https://evil.example/", f"/mj/scenes/{scene.id}"),
        ("//evil.example/", f"/mj/scenes/{scene.id}"),
        ("/mj//evil", f"/mj/scenes/{scene.id}"),
        ("/joueur/profil", f"/mj/scenes/{scene.id}"),
    ):
        response = _press(client, f"/mj/scenes/{scene.id}/afficher", {"retour": retour})
        assert response.headers["location"] == expected, retour
    listing = client.get("/mj/scenes/archives").text
    assert "On Display" in listing
    assert f'action="/mj/scenes/{scene.id}/afficher"' not in listing  # already shown
    db.expire_all()
    si.clear_display(db)
    archives = client.get("/mj/scenes/archives").text
    assert f'action="/mj/scenes/{scene.id}/afficher" data-once' in archives


# --- tonight's journey --------------------


def test_previous_next_and_the_reel(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    a, b, c = (_done(db, world[key]) for key in ("hall", "room", "city"))
    never = _done(db, world["country"])
    assert _press(client, "/mj/display/parcours", {"valeur": "1"}, REMOTE).text.count(
        "Nothing was shown on the Display tonight."
    )
    for scene in (a, b, a, c):  # « a » twice: once in the journey, where it first appeared
        _press(client, f"/mj/scenes/{scene.id}/afficher")
    assert [scene.id for scene in si.reel_scenes(db)] == [a.id, b.id, c.id]
    assert "3 images shown tonight." in client.get("/mj/display/telecommande").text

    _press(client, "/mj/display/precedent")
    assert _state(client)["key"] == f"scene-{b.id}"
    _press(client, "/mj/display/precedent")
    assert _state(client)["key"] == f"scene-{a.id}"
    refused = _press(client, "/mj/display/precedent", headers=REMOTE)
    assert "Nothing earlier was shown tonight." in refused.text
    _press(client, "/mj/display/suivant")
    _press(client, "/mj/display/suivant")
    assert _state(client)["key"] == f"scene-{c.id}"
    assert (
        "Nothing later was shown tonight."
        in _press(client, "/mj/display/suivant", headers=REMOTE).text
    )
    db.expire_all()
    assert len(db.scalars(select(SceneShowing)).all()) == 4  # walking is not a new showing

    playing = _press(client, "/mj/display/parcours", {"valeur": "1"}, REMOTE)
    assert "journey is playing" in playing.text and "Stop the Journey" in playing.text
    state = _state(client)
    assert state["key"] == f"reel-{a.id}-{b.id}-{c.id}" and state["filter"] == ""
    stage = client.get("/mj/display/etat").text
    assert stage.count("data-slide") == 3 and f'data-interval="{si.REEL_INTERVAL}"' in stage
    assert stage.count('class="display__image" src=') == 1  # the others load when their turn comes
    assert f"/mj/scenes/{never.id}/image" not in stage
    assert "journey is playing" in client.get("/mj/display/maintenant").text

    _press(client, "/mj/display/parcours", {"valeur": "0"})
    assert _state(client)["key"] == f"scene-{c.id}"
    _press(client, "/mj/display/parcours", {"valeur": "1"})
    _press(client, f"/mj/scenes/{never.id}/afficher")  # a new image stops the reel
    assert _state(client)["key"] == f"scene-{never.id}"

    # Yesterday's showings are not tonight's journey; a deleted image leaves it.
    for showing in db.scalars(select(SceneShowing).where(SceneShowing.scene_image_id == a.id)):
        showing.shown_at = utcnow() - si.REEL_WINDOW - timedelta(hours=1)
    db.commit()
    si.delete_scene(db, b)
    assert [scene.id for scene in si.reel_scenes(db)] == [c.id, never.id]


# --- idle rotation --------------------


def test_idle_rotation_of_starred_images(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    a, b, c = (_done(db, world[key]) for key in ("hall", "room", "city"))
    _press(client, f"/mj/scenes/{b.id}/etoile", {"valeur": "1"})
    state = _state(client)
    assert state["key"] == f"idle-{b.id}"
    stage = client.get("/mj/display/etat").text
    assert 'data-interval="0"' in stage and "display__corner" in stage

    _press(client, f"/mj/scenes/{c.id}/etoile", {"valeur": "1"})
    _press(client, f"/mj/scenes/{a.id}/fond")
    assert _state(client)["key"] == f"idle-{a.id}-{b.id}-{c.id}"  # the idle background first
    stage = client.get("/mj/display/etat").text
    assert f'data-interval="{si.IDLE_INTERVAL}"' in stage and stage.count("data-slide") == 3
    assert "The Vault · Test Hall" in stage  # a postcard caption, never the scene message
    assert MESSAGE not in stage
    page = client.get(f"/mj/scenes/{b.id}").text
    assert "Idle Rotation" in page and "Remove from the Idle Rotation" in page
    assert "Idle Rotation" in client.get("/mj/scenes/archives").text

    _press(client, f"/mj/scenes/{b.id}/etoile", {"valeur": "0"})
    assert _state(client)["key"] == f"idle-{a.id}-{c.id}"
    si.set_display(db, b)
    assert _state(client)["key"] == f"scene-{b.id}"
    pending = si.start_scene(db, world["hall"], "Autre", [], [])
    _press(client, f"/mj/scenes/{pending.id}/etoile", {"valeur": "1"})
    db.expire_all()
    assert db.get(SceneImage, pending.id).idle_star is False


# --- clean up --------------------


def _aged(db: Session, place: Place, days: int = 45) -> SceneImage:
    scene = _done(db, place)
    scene.created_at = utcnow() - timedelta(days=days)
    db.commit()
    return scene


def test_clean_up_is_a_button_and_keeps_what_is_used(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    hall, room = world["hall"], world["room"]
    old, fresh = _aged(db, hall), _done(db, hall)
    pinned, idle, starred, shown = (_aged(db, room) for _ in range(4))
    si.pin_as_place_look(db, pinned)
    si.set_idle(db, idle)
    si.set_star(db, starred, True)
    si.set_display(db, shown)
    failed = si.start_scene(db, hall, "Raté", [], [])
    si.run_scene_job(failed.id, FakeSource(error=SceneGenerationError("blocked")))
    stale = si.start_scene(db, hall, "Trop long", [], [])
    stale.created_at = utcnow() - si.STALE_AFTER * 2
    running = si.start_scene(db, hall, "En cours", [], [])
    db.commit()
    old, fresh, pinned, idle, starred, shown, failed, stale, running = (
        scene.id for scene in (old, fresh, pinned, idle, starred, shown, failed, stale, running)
    )

    preview = si.cleanup_preview(db)
    assert (preview.failed, preview.old) == (2, 1) and preview.old_bytes > 0
    count, size = si.storage(db)
    assert count == 6 and size > preview.old_bytes
    page = client.get("/mj/scenes/archives").text
    assert "6 images stored" in page
    assert "Nothing is ever deleted automatically." in page
    assert "Delete failed scenes (2)" in page
    assert "Delete unused images older than 30 days (1, " in page
    assert bare_numbers(page) == []
    assert _press(client, "/mj/scenes/nettoyage", {"quoi": "tout"}).status_code == 400
    assert len(db.scalars(select(SceneImage)).all()) == 9  # looking deletes nothing

    response = _press(client, "/mj/scenes/nettoyage", {"quoi": "anciennes"})
    assert response.status_code == 303 and response.headers["location"] == "/mj/scenes/archives"
    assert "Clean up done: 1 old images deleted." in client.get("/mj/scenes/archives").text
    db.expire_all()
    left = {scene.id for scene in db.scalars(select(SceneImage))}
    assert old not in left
    assert {fresh, pinned, idle, starred, shown, failed, stale, running} <= left

    _press(client, "/mj/scenes/nettoyage", {"quoi": "echecs"})
    db.expire_all()
    left = {scene.id for scene in db.scalars(select(SceneImage))}
    assert left == {fresh, pinned, idle, starred, shown, running}
    assert si.cleanup_preview(db) == si.CleanupPreview(0, 0, 0)
    assert "Delete failed scenes (0)" in client.get("/mj/scenes/archives").text


# --- gallery --------------------


def test_gallery_filters_days_and_pages(
    db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _dm(db, client)
    monkeypatch.setattr(si, "GALLERY_PAGE", 2)
    in_room, in_hall, in_city = (_done(db, world[key]) for key in ("room", "hall", "city"))
    failed = si.start_scene(db, world["hall"], "Raté", [], [])
    si.run_scene_job(failed.id, FakeSource(error=SceneGenerationError("blocked")))
    in_room.created_at = utcnow() - timedelta(days=3)
    db.commit()
    si.pin_as_place_look(db, in_hall)

    page = client.get("/mj/scenes/archives").text
    assert f'id="scene-card-{failed.id}"' in page and f'id="scene-card-{in_city.id}"' in page
    assert f'id="scene-card-{in_hall.id}"' not in page and "Show more" in page
    assert page.count('class="scene-day"') == 1
    more = client.get(
        f"/mj/scenes/archives?etat=&avant={in_city.id}",
        headers={"HX-Request": "true", "HX-Target": "scene-gallery-more"},
    ).text
    assert "<html" not in more and f'id="scene-card-{in_hall.id}"' in more
    assert f'id="scene-card-{in_room.id}"' in more and "Show more" not in more
    assert more.count('class="scene-day"') == 2  # today again, then three days ago

    only_failed = client.get("/mj/scenes/archives?etat=echecs").text
    assert f'id="scene-card-{failed.id}"' in only_failed
    assert f'id="scene-card-{in_city.id}"' not in only_failed
    used = client.get("/mj/scenes/archives?etat=utilisees").text
    assert f'id="scene-card-{in_hall.id}"' in used and f'id="scene-card-{failed.id}"' not in used

    # A place and everything under it.
    under_hall = client.get("/mj/scenes/archives?lieu=hall").text
    assert "In Test Hall" in under_hall and f'id="scene-card-{in_city.id}"' not in under_hall
    assert f'id="scene-card-{failed.id}"' in under_hall
    deeper = client.get(f"/mj/scenes/archives?lieu=hall&avant={in_hall.id}").text
    assert f'id="scene-card-{in_room.id}"' in deeper
    nothing = client.get("/mj/scenes/archives?lieu=land&etat=utilisees&avant=1").text
    assert "No scene matches" in nothing

    partial = client.get(
        "/mj/scenes/archives?etat=", headers={"HX-Request": "true", "HX-Target": "scene-gallery"}
    ).text
    assert "<html" not in partial and 'id="scene-gallery"' in partial
    assert "every 3s" not in partial
    si.start_scene(db, world["hall"], "En cours", [], [])
    assert (
        "every 3s" in client.get("/mj/scenes/archives").text
    )  # refreshes only while one is generating


def test_tonight_counter_and_recent_places(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    assert "tonight, about" not in client.get("/mj/scenes").text
    _done(db, world["hall"])
    _done(db, world["room"])
    failed = si.start_scene(db, world["hall"], "Raté", [], [])
    si.run_scene_job(failed.id, FakeSource(error=SceneGenerationError("blocked")))
    old = _done(db, world["city"])
    old.created_at = utcnow() - si.TONIGHT_WINDOW * 2
    db.commit()
    assert "Current place" not in client.get("/mj/scenes").text  # no present set yet
    present.move_to(db, world["city"])
    page = client.get("/mj/scenes").text
    assert "2 images tonight, about $0.27" in page
    assert "2 images tonight, about $0.27" in client.get("/mj/scenes/archives").text
    assert bare_numbers(page) == []
    # Where the party is (the present) first, then the places last used, newest first.
    recent = page.split('class="scene-recent"')[1].split("</p>")[0]
    assert recent.index("lieu=town") < recent.index("lieu=hall") < recent.index("lieu=vault")
    assert recent.count("Current place") == 1 and "The Vault · Test Hall" in recent


# --- picker --------------------


def test_picker_search_ignores_accents_case_and_punctuation(
    db: Session, client: TestClient
) -> None:
    world = _dm(db, client)
    db.add_all(
        [
            Place(
                key="marche-noir", name="Le Marché Noir", kind="lieu", parent_id=world["city"].id
            ),
            Place(
                key="honneur", name="Tableau d'honneur", kind="piece", parent_id=world["hall"].id
            ),
        ]
    )
    db.commit()
    for query in ("marche noir", "MARCHÉ", "noir marche", "le marché-noir"):
        found = client.get("/mj/scenes", params={"q": query}).text
        assert "Le Marché Noir" in found and "1 place found" in found, query
        assert "Tableau" not in found
    assert (
        "Tableau d&#39;honneur" in client.get("/mj/scenes", params={"q": "tableau d honneur"}).text
    )
    assert "Le Marché Noir" in client.get("/mj/scenes", params={"q": "marche-noir"}).text  # the key
    assert si.fold("  L'Épée-Brisée ! ") == "l epee brisee"
    partial = client.get(
        "/mj/scenes",
        params={"q": "noir"},
        headers={"HX-Request": "true", "HX-Target": "scene-places"},
    ).text
    assert "<html" not in partial and partial.lstrip().startswith("<div")
    assert 'id="scene-places"' in partial and "Le Marché Noir" in partial


def _tree(page: str) -> str:
    """The dropdown tree of the places, as HTML."""
    return page.split('id="place-tree"')[1].split('class="scene-home__foot"')[0]


def _node(page: str, key: str) -> str:
    """The opening tag of the place `key` in the tree."""
    tree = _tree(page)
    start = tree.rindex("<", 0, tree.index(f'data-place="{key}"'))
    return tree[start : tree.index(">", tree.index(f'data-place="{key}"')) + 1]


def test_places_are_a_dropdown_tree(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    top = client.get("/mj/scenes").text
    # Never an empty state before a search.
    assert "No place found" not in top and "empty-state" not in top
    assert 'class="place-tree"' in top and 'aria-controls="place-tree"' in top
    assert 'data-disclosure-all="open"' in top and 'data-disclosure-all="close"' in top
    tree = _tree(top)
    # Nested to any depth: territory > city > building > room, in that order.
    assert tree.index('data-place="land"') < tree.index('data-place="town"')
    assert tree.index('data-place="town"') < tree.index('data-place="hall"')
    assert tree.index('data-place="hall"') < tree.index('data-place="vault"')
    # A place that holds others is a dropdown in the style of the organisation place cards.
    assert _node(top, "town").startswith('<details class="place-card place-tree__node"')
    assert "place-card__chevron" in tree and "place-card__glyph" in tree
    assert 'class="place-card__count">1 place</span>' in tree
    # Its « New scene » pill opens the desk; a place with nothing inside is one plain link.
    assert 'href="/mj/scenes/nouvelle?lieu=town" aria-label="New scene: Town of Test"' in tree
    assert 'href="/mj/scenes/nouvelle?lieu=land"' in tree
    vault = _node(top, "vault")
    assert vault.startswith('<a class="place-card place-tree__node place-tree__leaf"')
    assert 'href="/mj/scenes/nouvelle?lieu=vault"' in vault
    assert 'aria-label="New scene: The Vault"' in vault and "<details" not in vault
    # Every node starts closed (DM rule 2026-12-05): nothing is unfolded on page load.
    assert " open>" not in tree and " open " not in tree
    assert "place-tree__node--selected" not in tree and "Current place" not in tree
    assert "?dans=" not in tree
    assert bare_numbers(top) == []

    # `?dans=<key>`: the way down to that place is unfolded, the place itself selected.
    deep = client.get("/mj/scenes?dans=hall").text
    for key in ("land", "town", "hall"):
        assert _node(deep, key).endswith(" open>"), key
    assert "place-tree__node--selected" in _node(deep, "hall")
    assert _tree(deep).count("place-tree__node--selected") == 1
    assert 'aria-current="true"' in _tree(deep)
    leaf = client.get("/mj/scenes?dans=vault").text
    assert "place-tree__node--selected" in _node(leaf, "vault")
    assert _node(leaf, "hall").endswith(" open>")
    assert bare_numbers(deep) == []

    # `haut` unfolds nothing; an unknown key neither.
    for query in ("haut=1", "dans=nowhere"):
        tree = _tree(client.get(f"/mj/scenes?{query}").text)
        assert " open>" not in tree and "place-tree__node--selected" not in tree, query
    partial = client.get(
        "/mj/scenes?dans=hall", headers={"HX-Request": "true", "HX-Target": "scene-places"}
    ).text
    assert "<html" not in partial and partial.lstrip().startswith("<div")
    assert 'id="scene-places"' in partial and "place-tree__node--selected" in partial

    # Where the party is (the present) is marked « Current place » but nothing is unfolded.
    _done(db, world["room"])
    present.move_to(db, world["room"])
    here = client.get("/mj/scenes").text
    assert " open>" not in _tree(here)
    assert not any(node.open for node in si.place_tree(db))
    assert "place-tree__node--here" in _node(here, "vault")
    assert _tree(here).count("place-tree__node--here") == 1
    assert 'place-mark--here">Current place' in _tree(here) and "1 image" in _tree(here)

    # Sorted by position, then by name without its article; the party's territory first.
    db.add_all(
        [
            Place(key="b", name="La Zone", kind="lieu", parent_id=world["city"].id, position=0),
            Place(key="c", name="L'Arène", kind="lieu", parent_id=world["city"].id, position=0),
            Place(key="d", name="Dernier", kind="lieu", parent_id=world["city"].id, position=5),
            Place(key="aaa-land", name="Aaa Land", kind="territoire"),
        ]
    )
    db.commit()
    roots = si.place_tree(db)
    assert [node.row.place.key for node in roots] == ["land", "aaa-land"]
    town = roots[0].children[0]
    assert [node.row.place.name for node in town.children] == [
        "L'Arène",
        "Test Hall",
        "La Zone",
        "Dernier",
    ]
    assert not roots[1].open and not roots[1].children
    assert si.place_tree(db, top=True)[0].row.place.key == "land"


def test_no_place_found_shows_only_after_a_search(db: Session, client: TestClient) -> None:
    _dm(db, client)
    for path in ("/mj/scenes", "/mj/scenes?q=", "/mj/scenes?q=%20%20", "/mj/scenes?haut=1"):
        page = client.get(path).text
        assert "No place found" not in page and 'class="place-tree"' in page, path
    nothing = client.get("/mj/scenes?q=zzzz").text
    assert "No place found for « zzzz »" in nothing and "empty-state" not in nothing
    assert 'class="place-tree"' not in nothing and "Show all places" in nothing
    found = client.get("/mj/scenes?q=vault").text
    assert "1 place found" in found and 'class="place-found__row"' in found
    assert 'class="place-tree"' not in found


def test_scene_form_opens_for_every_place(db: Session, client: TestClient) -> None:
    """Territory, city, building, room, and a place with nothing stored: never a server error."""
    world = _dm(db, client)
    db.add(Place(key="bare", name="Bare Yard", kind="lieu", parent_id=world["city"].id))
    make_character(db, "Khaetar Voss", make_user(db, "keator"))
    db.commit()
    for place in db.scalars(select(Place)):
        answer = client.get(f"/mj/scenes/nouvelle?lieu={place.key}")
        assert answer.status_code == 200, place.key
        assert place.name in answer.text and 'action="/mj/scenes"' in answer.text


# --- form --------------------


def test_form_controls_fit_the_place(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    hall = client.get("/mj/scenes/nouvelle?lieu=hall").text
    for field in ("vue", "distance", "angle", "ambiance", "lumiere", "heure"):
        assert _selected(hall, field, ""), field  # the default of every dial: « As stored »
    assert 'name="meteo"' not in hall  # under a roof: no weather, no sky
    assert '<option value="busy">' in hall and '<option value="dawn">' not in hall
    assert "No: no sky and no weather." in hall
    vault = client.get("/mj/scenes/nouvelle?lieu=vault").text
    assert 'name="vue"' not in vault  # only an interior is written

    visual = db.get(PlaceVisual, world["city"].id)
    visual.open_air = True
    visual.exterior = "Roofs under a wide sky."
    db.commit()
    town = client.get("/mj/scenes/nouvelle?lieu=town").text
    assert 'name="meteo"' in town and '<option value="rain">' in town
    assert '<option value="dawn">' in town
    assert "Yes: hour of the day and weather can be chosen." in town
    assert "Leave it empty for a plain view of the place." in town
    assert "no visual description yet" not in town
    assert SECRET not in hall + vault + town
    assert bare_numbers(hall) == [] and bare_numbers(town) == []


def test_form_walks_to_nearby_places_and_shows_earlier_images(
    db: Session, client: TestClient
) -> None:
    world = _dm(db, client)
    db.add(Place(key="inn", name="The Inn", kind="batiment", parent_id=world["city"].id))
    db.commit()
    pinned, other = _done(db, world["hall"]), _done(db, world["hall"], (10, 90, 200))
    si.pin_as_place_look(db, pinned)
    si.set_display(db, other)
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    walk = page.split('aria-label="Nearby places"')[1].split("</nav>")[0]
    for key in ("land", "town", "vault", "inn"):
        assert f'href="/mj/scenes/nouvelle?lieu={key}"' in walk, key
    assert "Up" in walk and "Inside" in walk and "Next to it" in walk
    earlier = page.split('id="scene-earlier"')[1].split("</details>")[0]
    assert "Showing one again costs nothing" in earlier
    assert earlier.index(f"/mj/scenes/{pinned.id}/vignette") < earlier.index(
        f"/mj/scenes/{other.id}/vignette"
    )
    assert "Place's Look" in earlier and "On Display" in earlier
    # Inside the scene form the strip holds buttons only: their forms come after it.
    assert "<form" not in earlier and f'form="scene-send-{pinned.id}"' in earlier
    assert f'form="scene-send-{other.id}"' not in earlier
    after = page.split('id="scene-form"')[1].split("</form>", 1)[1]
    assert (
        f'id="scene-send-{pinned.id}" method="post" action="/mj/scenes/{pinned.id}/afficher"'
        in after
    )
    assert f'action="/mj/scenes/{other.id}/afficher"' not in page
    assert 'value="/mj/scenes/nouvelle?lieu=hall"' in after
    assert "A pinned image will be attached as a reference." in page
    assert 'id="scene-earlier"' not in client.get("/mj/scenes/nouvelle?lieu=inn").text


def _ticked(page: str, name: str, value: object) -> bool:
    tag = page.split(f'name="{name}" value="{value}"')[1].split(">")[0]
    return "checked" in tag


def _selected(page: str, name: str, value: str) -> bool:
    """The chosen option of a « Framing and mood » select."""
    select_box = page.split(f'name="{name}">')[1].split("</select>")[0]
    return f'<option value="{value}" selected>' in select_box


def test_form_remembers_who_is_at_the_table(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    world = _dm(db, client)
    zilvra = make_character(db, "Zilvra", make_user(db, "zilvra", Role.PLAYER))
    khaetar = make_character(db, "Khaetar", make_user(db, "keator", Role.PLAYER))
    first = client.get("/mj/scenes/nouvelle?lieu=hall").text
    assert _ticked(first, "personnage", zilvra.id) and _ticked(first, "personnage", khaetar.id)
    assert _ticked(first, "quand_pret", 1) and _ticked(first, "titre", 1)  # the defaults
    assert _ticked(first, "montrer", 1)

    _post(
        client,
        "/mj/scenes",
        {"lieu": "hall", "message": MESSAGE, "personnage": [str(zilvra.id)], "quand_pret": "1"},
    )
    # Another place the same night: the same people, the same « show when ready ».
    after = client.get("/mj/scenes/nouvelle?lieu=vault").text
    assert _ticked(after, "personnage", zilvra.id) and not _ticked(after, "personnage", khaetar.id)
    assert _ticked(after, "quand_pret", 1)
    # Someone who joined the campaign since then is ticked.
    lilith = make_character(db, "Lilith", make_user(db, "lilith", Role.PLAYER))
    assert _ticked(client.get("/mj/scenes/nouvelle?lieu=vault").text, "personnage", lilith.id)
    # A scene without anybody does not make the form forget the table.
    _post(client, "/mj/scenes", {"lieu": "vault", "message": "Vide", "quand_pret": "0"})
    empty = client.get("/mj/scenes/nouvelle?lieu=hall").text
    assert _ticked(empty, "personnage", zilvra.id) and not _ticked(empty, "personnage", khaetar.id)
    assert not _ticked(empty, "quand_pret", 1)
    assert world["hall"].key == "hall"


def test_right_now_states_and_edit_and_retry(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    world = _dm(db, client)
    zilvra = make_character(db, "Zilvra", make_user(db, "zilvra", Role.PLAYER))
    khaetar = make_character(db, "Khaetar", make_user(db, "keator", Role.PLAYER))
    lilith = make_character(db, "Lilith", make_user(db, "lilith", Role.PLAYER))
    data = {
        "lieu": "hall",
        "message": MESSAGE,
        "personnage": [str(zilvra.id), str(khaetar.id), str(lilith.id)],
        "occupant": [str(world["fallback"].id)],
        "etat": [f"{zilvra.id}:hood", f"{zilvra.id}:weapon", f"{lilith.id}:nonsense"],
        # Every character sends its note field, filled or not: the lists stay aligned.
        "note_id": [str(zilvra.id), str(khaetar.id), str(lilith.id)],
        "note": ["", "carrying  the wounded guard.", ""],
        "ambiance": "tense",
        "lumiere": "dim",
        "distance": "nonsense",
        "meteo": "rain",  # the Hall is under a roof
        "montrer": ["0", "1"],
        "legende": "Le soir",
    }
    assert _post(client, "/mj/scenes", data).headers["location"] == "/mj/scenes/1"
    scene = db.get(SceneImage, 1)
    assert scene.options == {"mood": "tense", "light": "dim", "weather": "rain"}
    text = scene.prompt
    assert "Right now: weapon drawn and held ready; hood up, the face partly in shadow." in text
    assert "Right now: carrying the wounded guard." in text
    assert text.count("Right now:") == 2
    assert si.MOOD.get("tense").phrase in text and si.LIGHT.get("dim").phrase in text
    assert si.WEATHER.get("rain").phrase not in text

    page = client.get("/mj/scenes/1").text
    assert "Zilvra (weapon drawn and held ready; hood up, the face partly in shadow)" in page
    assert "Khaetar (carrying the wounded guard)" in page and "Lilith" in page
    assert "Mood: Tense" in page and "Light: Dim" in page
    assert "Clerk Orm" in page
    assert "/mj/scenes/nouvelle?lieu=hall&amp;depuis=1" in page and "Edit and Retry" in page
    assert "Next Beat" not in page  # nothing to continue before the image exists

    retry = client.get("/mj/scenes/nouvelle?lieu=hall&depuis=1").text
    assert MESSAGE + "</textarea>" in retry
    assert _ticked(retry, "etat", f"{zilvra.id}:hood") and _ticked(
        retry, "etat", f"{zilvra.id}:weapon"
    )
    assert not _ticked(retry, "etat", f"{khaetar.id}:hood")
    assert 'value="carrying the wounded guard."' in retry
    assert _selected(retry, "ambiance", "tense") and _selected(retry, "lumiere", "dim")
    assert _ticked(retry, "occupant", world["fallback"].id)
    assert not _ticked(retry, "occupant", world["own"].id)
    assert 'value="Le soir"' in retry
    assert 'name="suite"' not in retry

    # The message is kept when the same choices are tried in another place, not the occupants.
    elsewhere = client.get("/mj/scenes/nouvelle?lieu=vault&depuis=1").text
    assert MESSAGE + "</textarea>" in elsewhere and _selected(elsewhere, "ambiance", "tense")
    assert client.get("/mj/scenes/nouvelle?lieu=hall&depuis=999").status_code == 200

    hidden = _post(client, "/mj/scenes", {**data, "montrer": "0", "message": "Vu par leurs yeux"})
    made = db.get(SceneImage, int(hidden.headers["location"].rsplit("/", 1)[1]))
    assert made.options["show_characters"] is False
    assert si.HIDDEN_CHARACTERS_PHRASE in made.prompt and "Right now:" not in made.prompt
    assert "Player characters: Not in the image" in client.get(f"/mj/scenes/{made.id}").text


def test_next_beat_starts_from_the_previous_image(
    db: Session, client: TestClient, fake_job: FakeSource
) -> None:
    world = _dm(db, client)
    zilvra = make_character(db, "Zilvra", make_user(db, "zilvra", Role.PLAYER))
    khaetar = make_character(db, "Khaetar", make_user(db, "keator", Role.PLAYER))
    token = csrf_token(client, "/mj/scenes")
    client.post(
        "/mj/scenes",
        data={
            "csrf_token": token,
            "lieu": "hall",
            "message": MESSAGE,
            "personnage": [str(zilvra.id)],
            "occupant": [str(world["own"].id)],
            "ambiance": "festive",
        },
    )
    assert "Next Beat" in client.get("/mj/scenes/1").text
    form = client.get("/mj/scenes/nouvelle?lieu=hall&suite=1").text
    assert 'name="suite" value="1"' in form and "Next beat." in form
    assert "Start fresh instead" in form and "/mj/scenes/1/vignette" in form
    assert MESSAGE + "</textarea>" not in form  # a new moment: the message starts empty
    assert _ticked(form, "personnage", zilvra.id) and not _ticked(form, "personnage", khaetar.id)
    assert _ticked(form, "occupant", world["own"].id)
    assert not _ticked(form, "occupant", world["fallback"].id)
    assert _selected(form, "ambiance", "festive")
    # Another place, or an unfinished image, cannot be continued.
    assert 'name="suite"' not in client.get("/mj/scenes/nouvelle?lieu=vault&suite=1").text

    response = client.post(
        "/mj/scenes",
        data={
            "csrf_token": token,
            "lieu": "hall",
            "message": "La porte s'ouvre.",
            "personnage": [str(zilvra.id)],
            "suite": "1",
        },
        follow_redirects=False,
    )
    assert response.headers["location"] == "/mj/scenes/2"
    made = db.get(SceneImage, 2)
    assert made.parent_id == 1
    prompt = fake_job.prompts[-1]
    assert si.NEXT_BEAT_LINE.format(n=1) in prompt.text
    assert prompt.images[0].data[:4] == b"RIFF"  # the previous image itself is attached
    page = client.get("/mj/scenes/2").text
    assert "Next beat of" in page and 'href="/mj/scenes/1"' in page

    wrong = client.post(
        "/mj/scenes",
        data={"csrf_token": token, "lieu": "vault", "message": "Ailleurs", "suite": "1"},
        follow_redirects=False,
    )
    assert wrong.status_code == 400
    assert "The scene to continue has no finished image of this place." in wrong.text
    assert ">Ailleurs</textarea>" in wrong.text and 'name="suite"' not in wrong.text
    si.delete_scene(db, db.get(SceneImage, 1))
    db.expire_all()
    assert db.get(SceneImage, 2).parent_id is None  # the later beat survives


def test_long_occupant_lists_stay_compact(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    for index in range(7):
        db.add(
            PlaceOccupant(
                place_id=world["hall"].id,
                position=10 + index,
                label=f"Guard {chr(65 + index)}",
                appearance="A guard in grey.",
                spot="at the gate",
                present=index == 6,
            )
        )
    db.commit()
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    # Everybody is a chip (where and what in the tooltip), nothing hidden behind a fold.
    assert page.count('name="occupant"') == 9 and "Show all" not in page
    assert 'title="at the gate"' in page and "Guard A" in page and "Guard G" in page
    assert 'data-pick-all="none"' in page and 'data-pick-all="default"' in page
    assert 'data-default="1" checked' in page and 'data-default="0">' in page


# --- coverage --------------------


def _gaps(db: Session, world: dict) -> None:
    db.add(Place(key="bare", name="Bare Yard", kind="lieu", parent_id=world["city"].id))
    db.add(PlaceOccupant(place_id=world["room"].id, position=1, label="A shape", appearance=""))
    db.get(PlaceVisual, world["city"].id).style = ""
    make_character(db, "Zilvra", make_user(db, "zilvra", Role.PLAYER))
    db.commit()


def test_coverage_page(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    _gaps(db, world)
    page = client.get("/mj/scenes/couverture").text
    assert "The Whole World: 3 of 5 places described" in page
    assert "Places without a description: 2" in page  # the yard, and the city without any text
    assert "Described places without any occupant: 1" in page  # the country
    assert "Places above described ones without a style line: 1" in page
    assert "Player characters with something missing: 1" in page
    assert "No visual sheet, No portrait" in page
    assert "Occupants without an appearance: 1" in page and "A shape" in page
    assert "<code>bare</code>" in page and 'href="/mj/scenes/nouvelle?lieu=bare"' in page
    assert "python -m app.cli scene-coverage" in page
    assert SECRET not in page
    assert bare_numbers(page) == []

    town = client.get("/mj/scenes/couverture?sous=town").text
    assert "Town of Test: 2 of 4 places described" in town
    assert "scene-coverage --under town" in town and "See the whole world" in town
    hall = client.get("/mj/scenes/couverture?sous=hall").text
    assert "Test Hall: 2 of 2 places described" in hall
    assert "Every place has a description." in hall


def test_cli_scene_coverage(db: Session, capsys: pytest.CaptureFixture[str]) -> None:
    world = _world(db)
    _gaps(db, world)
    assert cli_main(["scene-coverage"]) == 0
    out = capsys.readouterr().out
    assert "Described places: 3 of 5" in out
    assert "Land of Test (Territory): 3 of 5 described" in out
    assert "Town of Test (City): 2 of 4 described" in out
    assert "Places without a description: 2" in out
    assert "  bare  (Place, in Town of Test): Bare Yard" in out
    assert "  Zilvra: No visual sheet, No portrait" in out
    assert "  A shape (vault)" in out
    assert SECRET not in out
    assert cli_main(["scene-coverage", "--under", "hall"]) == 0
    assert "Described places: 2 of 2" in capsys.readouterr().out
    assert cli_main(["scene-coverage", "--under", "nowhere"]) == 1


# --- place page --------------------


def test_place_page_panel_is_for_the_dm_only(
    db: Session, client: TestClient, other_client: TestClient
) -> None:
    world = _dm(db, client)
    article = make_article(db, "Hall Article", template_type="landmark")
    world["hall"].wa_article_id = article.wa_id
    for place in (world["country"], world["city"], world["hall"], world["room"]):
        place.visibility = "joueurs"
    db.commit()
    pinned, other = _done(db, world["hall"]), _done(db, world["hall"], (10, 90, 200))
    si.pin_as_place_look(db, pinned)
    si.set_display(db, other)

    page = client.get("/mj/lieux/hall").text
    panel = page.split('class="place-scenes"')[1].split("</section>")[0]
    assert "Generate Scene" in panel and 'href="/mj/scenes/archives?lieu=hall"' in panel
    assert f'href="/mj/scenes/{pinned.id}"' in panel  # the pinned look illustrates the place
    assert "Place's Look" in panel and "On Display" in panel
    assert f'action="/mj/scenes/{pinned.id}/afficher"' in panel
    assert 'name="retour" value="/mj/lieux/hall"' in panel
    assert "Scene of a place inside" in panel and "/mj/scenes/nouvelle?lieu=vault" in panel
    assert "No description for scene images" not in panel
    assert bare_numbers(page) == []
    db.add(Place(key="bare", name="Bare Yard", kind="lieu"))
    db.commit()
    assert "No description for scene images" in client.get("/mj/lieux/bare").text

    player = make_user(db, "zilvra", Role.PLAYER)
    make_character(db, "Zilvra", player, extras=[article])
    login(other_client, "zilvra")
    seen = other_client.get("/joueur/lieux/hall")
    assert seen.status_code == 200 and "Test Hall" in seen.text
    for hidden in ("place-scenes", "/mj/scenes", "Generate Scene", "/mj/display", "vignette"):
        assert hidden not in seen.text, hidden
    for path in (f"/mj/scenes/{pinned.id}/vignette", f"/mj/scenes/{pinned.id}/image"):
        assert other_client.get(path).status_code == 404


def test_secrets_never_reach_a_prompt_built_from_the_form(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    world = _dm(db, client)
    world["room"].description = f"room {SECRET}"
    world["room"].gm_notes = f"notes {SECRET}"
    db.commit()
    _post(
        client,
        "/mj/scenes",
        {
            "lieu": "hall",
            "message": MESSAGE,
            "occupant": [str(world["own"].id), str(world["fallback"].id)],
            "vue": "outside",
            "ambiance": "menacing",
        },
    )
    scene = db.get(SceneImage, 1)
    assert SECRET not in scene.prompt
    assert si.OUTSIDE_PHRASE in scene.prompt
    for path in ("/mj/scenes/1", "/mj/scenes/nouvelle?lieu=hall&depuis=1", "/mj/scenes"):
        assert SECRET not in client.get(path).text, path
    assert png()[:4] == b"\x89PNG"
