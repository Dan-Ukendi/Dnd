"""A place's Display text (0043): import key `display`, the DM « Read Aloud » block, and the
place played on the TV Display with the priority rules of the other Display modes."""

import io

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FicheSection, Place, PlaceVisual, Role, SceneImage, SceneSettings
from app.services.places.structure_import import import_structures
from app.services.scenes import scene_images as si
from tests.factories import csrf_token, login, make_article, make_user

SOURCE = "Source Article"
READ_ALOUD = "The road ends at the foot of the mountain. A grey arch opens onto stairways."
GM_SECRET = "The clerk sells the list of arrivals."
MJ_SECTION = "Hidden network behind the dye works."
PLAYER_SECTION = "The steps are whitened with bone powder."


def png(size: tuple[int, int] = (64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (40, 60, 90)).save(buffer, "PNG")
    return buffer.getvalue()


def _world(db: Session) -> tuple[Place, Place]:
    make_user(db, "maitre", Role.DM)
    make_user(db, "zed")
    make_article(db, SOURCE, template_type="organization")
    documents = [
        (
            "city.toml",
            {
                "places": [
                    {"key": "city", "name": "The City", "kind": "ville", "source": SOURCE},
                    {
                        "key": "gate",
                        "name": "The Gate",
                        "kind": "lieu",
                        "parent": "city",
                        "source": SOURCE,
                        "description": "A gateless arch.",
                        "display": READ_ALOUD,
                        "gm_notes": GM_SECRET,
                        "sections": [
                            {"title": "Function", "text": PLAYER_SECTION},
                            {"title": "Network", "text": MJ_SECTION, "visibility": "mj"},
                        ],
                    },
                ]
            },
        )
    ]
    lines = import_structures(db, documents)
    assert all(line.status != "failed" for line in lines), lines
    city = db.scalar(select(Place).where(Place.key == "city"))
    gate = db.scalar(select(Place).where(Place.key == "gate"))
    return city, gate


def _post(client: TestClient, path: str, data: dict | None = None, headers: dict | None = None):
    token = csrf_token(client, "/mj/scenes/archives")
    return client.post(
        path,
        data={**(data or {}), "csrf_token": token},
        headers=headers or {},
        follow_redirects=False,
    )


def _tv(client: TestClient) -> tuple[str, dict]:
    response = client.get("/mj/display/etat")
    assert response.status_code == 200
    return response.text, response.headers


def _done_scene(db: Session, place: Place | None = None) -> SceneImage:
    scene = SceneImage(
        place_id=place.id if place else None,
        place_name="The Gate",
        status="done",
        image=png((640, 360)),
        thumbnail=png(),
    )
    db.add(scene)
    db.commit()
    return scene


def test_import_stores_the_display_text_and_is_idempotent(db: Session) -> None:
    _city, gate = _world(db)
    assert gate.display_text == READ_ALOUD
    documents = [("city.toml", {"places": [{"key": "x", "name": "X", "kind": "lieu"}]})]
    lines = import_structures(db, documents, dry_run=True)
    assert not any(line.status == "failed" for line in lines)  # 0044: no source needed
    bad = [
        (
            "bad.toml",
            {"places": [{"key": "y", "name": "Y", "kind": "lieu", "source": SOURCE, "show": "?"}]},
        )
    ]
    assert any("unknown fields" in line.detail for line in import_structures(db, bad))


def test_visitors_and_players_are_refused(db: Session, client: TestClient) -> None:
    _world(db)
    routes = [
        ("/mj/display/lieu", {"cle": "gate"}),
        ("/mj/display/lieu/arreter", {}),
    ]
    token = csrf_token(client, "/connexion/mj")
    for path, data in routes:
        response = client.post(path, data={**data, "csrf_token": token}, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].startswith("/connexion")
    login(client, "zed")
    token = csrf_token(client, "/joueur/profil")
    for path, data in routes:
        response = client.post(path, data={**data, "csrf_token": token}, follow_redirects=False)
        assert response.status_code == 404, path
    assert client.get("/mj/lieux/gate").status_code == 404
    settings = db.get(SceneSettings, 1)
    assert settings is None or settings.display_place_id is None


def test_dm_place_page_shows_read_aloud_and_plays_it(db: Session, client: TestClient) -> None:
    _city, gate = _world(db)
    login(client, "maitre")
    page = client.get("/mj/lieux/gate")
    assert page.status_code == 200
    assert "Read Aloud" in page.text and READ_ALOUD in page.text
    assert 'action="/mj/display/lieu"' in page.text
    response = _post(client, "/mj/display/lieu", {"cle": "gate", "retour": "/mj/lieux/gate"})
    assert response.status_code == 303 and response.headers["location"] == "/mj/lieux/gate"
    page = client.get("/mj/lieux/gate")
    assert "On the Display" in page.text and 'action="/mj/display/lieu/arreter"' in page.text
    assert _post(client, "/mj/display/lieu", {"cle": "nowhere"}).status_code == 404
    html, headers = _tv(client)
    assert headers["x-display-key"].startswith(f"place-{gate.id}-")
    assert 'data-mode="place"' in html and READ_ALOUD in html
    assert "The Gate" in html and "The City" in html  # title and eyebrow
    for secret in (GM_SECRET, MJ_SECTION, PLAYER_SECTION, "A gateless arch."):
        assert secret not in html
    display = client.get("/mj/display")
    assert display.status_code == 200 and READ_ALOUD in display.text
    assert GM_SECRET not in display.text and MJ_SECTION not in display.text
    strip = client.get("/mj/display/maintenant").text
    assert "Place Text on Display" in strip and "/mj/display/lieu/arreter" in strip
    remote = client.get("/mj/display/telecommande").text
    assert "Place Text on the Display" in remote and "Stop the Place Text" in remote
    _post(client, "/mj/display/lieu/arreter")
    assert _tv(client)[1]["x-display-key"] == "generic"


def test_a_place_without_display_text_is_refused(db: Session, client: TestClient) -> None:
    _city, _gate = _world(db)
    login(client, "maitre")
    assert "Read Aloud" not in client.get("/mj/lieux/city").text
    response = _post(
        client,
        "/mj/display/lieu",
        {"cle": "city"},
        {"HX-Request": "true", "HX-Target": "scene-now"},
    )
    assert response.status_code == 200 and "no Display text" in response.text
    assert _tv(client)[1]["x-display-key"] == "generic"


def test_key_changes_with_the_text_and_the_pinned_look(db: Session, client: TestClient) -> None:
    _city, gate = _world(db)
    login(client, "maitre")
    _post(client, "/mj/display/lieu", {"cle": "gate"})
    first = _tv(client)[1]["x-display-key"]
    assert _tv(client)[1]["x-display-key"] == first
    gate = db.get(Place, gate.id)
    gate.display_text = READ_ALOUD + " Porters pass by."
    db.commit()
    second = _tv(client)[1]["x-display-key"]
    assert second != first and second.startswith(f"place-{gate.id}-")
    scene = _done_scene(db, gate)
    si.pin_as_place_look(db, scene)
    html, headers = _tv(client)
    assert headers["x-display-key"] != second
    assert f"/mj/scenes/{scene.id}/image" in html and "display-recap--image" in html
    assert db.get(PlaceVisual, gate.id).reference_image_id == scene.id


def test_priority_with_scenes_reel_clear_and_curtain(db: Session, client: TestClient) -> None:
    _city, gate = _world(db)
    scene = _done_scene(db)
    login(client, "maitre")
    si.set_display(db, scene)
    si.set_filter(db, "alarm")
    _post(client, "/mj/display/lieu", {"cle": "gate"})  # takes over a clean stage
    db.expire_all()
    assert not db.get(SceneImage, scene.id).on_display
    _html, headers = _tv(client)
    assert headers["x-display-key"].startswith("place-")
    assert headers["x-display-filter"] == "" and headers["x-display-curtain"] == "0"
    _post(client, "/mj/display/rideau", {"valeur": "1"})  # the curtain works over it
    assert _tv(client)[1]["x-display-curtain"] == "1"
    _post(client, f"/mj/scenes/{scene.id}/afficher")  # a scene ends it
    _html, headers = _tv(client)
    assert headers["x-display-key"] == f"scene-{scene.id}"
    assert db.get(SceneSettings, 1).display_place_id is None
    _post(client, "/mj/display/lieu", {"cle": "gate"})
    _post(client, "/mj/display/vider")  # Clear ends it
    assert _tv(client)[1]["x-display-key"] == "generic"
    _post(client, "/mj/display/lieu", {"cle": "gate"})
    si.set_reel(db, True)  # the journey ends it
    assert _tv(client)[1]["x-display-key"].startswith("reel-")
    _post(client, "/mj/display/lieu", {"cle": "gate"})
    db.expire_all()
    assert not db.get(SceneSettings, 1).display_reel
    db.execute(FicheSection.__table__.delete())
    db.delete(db.get(Place, gate.id))  # deleting the place falls back to idle / generic
    db.commit()
    db.expire_all()
    assert _tv(client)[1]["x-display-key"] == "generic"


def test_show_place_starts_a_clean_stage_over_the_reel(db: Session) -> None:
    _city, gate = _world(db)
    row = si._settings_row(db)
    row.display_reel = True
    row.display_curtain = True
    db.commit()
    si.show_place(db, gate)
    state = si.display_state(db)
    assert state.mode == "place" and state.place is not None
    assert state.place.title == "The Gate" and state.place.eyebrow == "The City"
    assert state.place.label == "The Gate · The City"
    row = db.get(SceneSettings, 1)
    assert not row.display_reel and not row.display_curtain
