"""Scene Images, lot C: DM pages, image bytes, Display. Never calls Google (fake source)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Place, PlaceVisual, Role, SceneImage, SceneSettings, utcnow
from app.services import scene_images as si
from app.services.scene_images import SceneGenerationError
from tests.factories import bare_numbers, csrf_token, login, make_article, make_character, make_user
from tests.test_scene_images import FakeSource, _world, png

MESSAGE = "Vous êtes dans la grande salle, devant la réception."


@pytest.fixture
def fake_job(monkeypatch: pytest.MonkeyPatch) -> FakeSource:
    """The background job uses a fake source instead of Google."""
    source = FakeSource()
    monkeypatch.setattr(
        "app.routes.scenes.run_scene_job", lambda sid: si.run_scene_job(sid, source)
    )
    return source


def _dm(db: Session, client: TestClient) -> dict:
    world = _world(db)
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    return world


def _done(db: Session, place: Place, color: tuple[int, int, int] = (200, 30, 30)) -> SceneImage:
    scene = si.start_scene(db, place, MESSAGE, [], [])
    si.run_scene_job(scene.id, FakeSource(png(color, (640, 360))))
    db.refresh(scene)
    assert scene.status == "done"
    return scene


def _post(client: TestClient, path: str, data: dict | None = None, page: str = "/mj/scenes"):
    token = csrf_token(client, page)
    return client.post(path, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


# --- access ---


def _routes(scene_id: int) -> list[tuple[str, str, dict]]:
    return [
        ("GET", "/mj/scenes", {}),
        ("GET", "/mj/scenes/nouvelle?lieu=hall", {}),
        ("POST", "/mj/scenes", {"lieu": "hall", "message": MESSAGE}),
        ("GET", f"/mj/scenes/{scene_id}", {}),
        ("POST", f"/mj/scenes/{scene_id}/regenerer", {}),
        ("POST", f"/mj/scenes/{scene_id}/afficher", {}),
        ("POST", f"/mj/scenes/{scene_id}/epingler", {}),
        ("POST", f"/mj/scenes/{scene_id}/fond", {}),
        ("POST", f"/mj/scenes/{scene_id}/supprimer", {}),
        ("POST", "/mj/display/vider", {}),
        ("GET", f"/mj/scenes/{scene_id}/image", {}),
        ("GET", f"/mj/scenes/{scene_id}/vignette", {}),
        ("GET", "/mj/display", {}),
        ("GET", "/mj/display/etat", {}),
        # polish pass
        ("GET", "/mj/scenes?q=hall&dans=town&haut=1&lieu=hall&etat=echecs", {}),
        ("GET", "/mj/scenes/couverture", {}),
        ("GET", "/mj/scenes/couverture?sous=town", {}),
        ("GET", f"/mj/scenes/nouvelle?lieu=hall&depuis={scene_id}", {}),
        ("GET", f"/mj/scenes/nouvelle?lieu=hall&suite={scene_id}", {}),
        ("POST", "/mj/scenes/nettoyage", {"quoi": "echecs"}),
        ("POST", "/mj/scenes/nettoyage", {"quoi": "anciennes"}),
        ("POST", f"/mj/scenes/{scene_id}/desepingler", {}),
        ("POST", f"/mj/scenes/{scene_id}/fond-retirer", {}),
        ("POST", f"/mj/scenes/{scene_id}/etoile", {"valeur": "1"}),
        ("POST", f"/mj/scenes/{scene_id}/titre", {"titre": "1", "legende": "Later"}),
        ("GET", "/mj/display/maintenant", {}),
        ("GET", "/mj/display/telecommande", {}),
        ("POST", "/mj/display/rideau", {"valeur": "1"}),
        ("POST", "/mj/display/entree", {"valeur": "cut"}),
        ("POST", "/mj/display/filtre", {"valeur": "alarm"}),
        ("POST", "/mj/display/zoom", {"x": "30", "y": "40"}),
        ("POST", "/mj/display/zoom/retirer", {}),
        ("POST", "/mj/display/precedent", {}),
        ("POST", "/mj/display/suivant", {}),
        ("POST", "/mj/display/parcours", {"valeur": "1"}),
        # handling pass
        ("GET", "/mj/scenes/archives", {}),
        ("GET", "/mj/scenes/archives?lieu=hall&etat=echecs&avant=5", {}),
        ("GET", "/mj/scenes/ajout/pnj?q=clerk", {}),
        ("GET", "/mj/scenes/ajout/pnj/1", {}),
        ("GET", "/mj/scenes/ajout/monstre?q=gob", {}),
        ("GET", "/mj/scenes/ajout/monstre/1", {}),
        # a Session Recap played on the Display
        ("POST", "/mj/display/recap", {"numero": "1", "ecran": "1"}),
        ("POST", "/mj/display/recap/suivant", {}),
        ("POST", "/mj/display/recap/precedent", {}),
        ("POST", "/mj/display/recap/arreter", {}),
    ]


def test_visitors_are_sent_to_login_on_every_route(db: Session, client: TestClient) -> None:
    scene = _done(db, _world(db)["hall"])
    token = csrf_token(client, "/connexion/mj")
    for method, path, data in _routes(scene.id):
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 303, (method, path)
        assert response.headers["location"].startswith("/connexion"), (method, path)
    assert db.get(SceneImage, scene.id) is not None


def test_players_get_404_on_every_route(db: Session, client: TestClient) -> None:
    scene = _done(db, _world(db)["hall"])
    make_user(db, "zilvra", Role.PLAYER)
    login(client, "zilvra")
    token = csrf_token(client, "/joueur/profil")
    for method, path, data in _routes(scene.id):
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 404, (method, path)
    db.expire_all()
    assert db.scalar(select(SceneImage).where(SceneImage.id != scene.id)) is None
    kept = db.get(SceneImage, scene.id)
    assert kept is not None and not kept.on_display and not kept.idle_star and kept.caption == ""
    settings = db.get(SceneSettings, 1)
    assert not settings.display_curtain and settings.display_filter == ""
    assert settings.display_entrance == "fade" and settings.idle_image_id is None


def test_dm_gets_200_on_every_page(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    for path in (
        "/mj/scenes",
        "/mj/scenes?q=hall",
        "/mj/scenes/nouvelle?lieu=hall",
        "/mj/scenes/nouvelle?lieu=land",
        f"/mj/scenes/{scene.id}",
        f"/mj/scenes/{scene.id}/image",
        f"/mj/scenes/{scene.id}/vignette",
        "/mj/display",
        "/mj/display/etat",
        "/mj/scenes?haut=1",
        "/mj/scenes?dans=town",
        "/mj/scenes?lieu=hall&etat=utilisees",
        "/mj/scenes?etat=echecs",
        "/mj/scenes/couverture",
        "/mj/scenes/couverture?sous=town",
        f"/mj/scenes/nouvelle?lieu=hall&depuis={scene.id}",
        f"/mj/scenes/nouvelle?lieu=hall&suite={scene.id}",
        "/mj/display/maintenant",
        "/mj/display/telecommande",
        "/mj/scenes/archives",
        "/mj/scenes/archives?lieu=hall&etat=utilisees",
        "/mj/scenes/ajout/pnj?q=clerk",
        f"/mj/scenes/ajout/pnj/{world['npc'].id}",
        "/mj/scenes/ajout/monstre?q=zz",
    ):
        assert client.get(path).status_code == 200, path
    assert client.get("/mj/scenes/ajout/pnj/9999").status_code == 404
    assert client.get("/mj/scenes/ajout/monstre/9999").status_code == 404
    # Links made before the gallery moved: the home sends them to the Archives.
    moved = client.get("/mj/scenes?lieu=hall&etat=echecs", follow_redirects=False)
    assert moved.status_code == 303
    assert moved.headers["location"] == "/mj/scenes/archives?lieu=hall&etat=echecs"
    assert client.get("/mj/scenes/couverture?sous=nowhere").status_code == 404
    assert client.get("/mj/scenes/nouvelle?lieu=nowhere").status_code == 404
    assert client.get("/mj/scenes/999").status_code == 404
    assert client.get("/mj/scenes/nouvelle", follow_redirects=False).status_code == 303


def test_nav_links_for_the_dm(db: Session, client: TestClient) -> None:
    _dm(db, client)
    page = client.get("/mj").text
    assert 'href="/mj/scenes"' in page
    assert 'href="/mj/display"' not in page  # the Display left the main nav
    assert "scenes.css" in page
    scenes = client.get("/mj/scenes").text  # ... and is reached from the Scenes page
    assert 'href="/mj/display" target="_blank"' in scenes
    assert 'href="/mj/display/telecommande"' in scenes


# --- list and form ---


def test_home_is_the_places_and_the_gallery_is_elsewhere(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    db.add(Place(key="bare", name="Bare Yard", kind="lieu"))
    db.commit()
    _done(db, world["hall"])
    page = client.get("/mj/scenes").text
    # Two columns: the first level and the inside of the party's city; one click opens a desk.
    for key in ("land", "town", "hall", "bare"):
        assert f'href="/mj/scenes/nouvelle?lieu={key}"' in page, key
    inside = client.get("/mj/scenes?dans=hall").text
    assert 'href="/mj/scenes/nouvelle?lieu=vault"' in inside
    assert page.count("No description") == 1  # a fact about Bare Yard, not a work status
    assert "Has a look" not in page
    # The generated scenes left the home page: only a link to the Archives remains.
    assert 'href="/mj/scenes/archives"' in page and "1 image stored" in page
    for gone in ('id="scene-gallery"', "scene-card", "Clean Up", "/vignette"):
        assert gone not in page, gone
    found = client.get("/mj/scenes?q=vault").text
    assert "The Vault" in found
    assert "Test Hall · Town of Test · Land of Test" in found  # where it is, nearest first
    assert "Bare Yard" not in found
    nothing = client.get("/mj/scenes?q=zzzz").text
    assert "No place found" in nothing
    assert bare_numbers(page) == []
    assert bare_numbers(found) == []
    archives = client.get("/mj/scenes/archives").text
    assert 'id="scene-gallery"' in archives and "Clean Up" in archives
    assert 'id="scene-places"' not in archives


def test_form_lists_characters_occupants_and_preview(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    make_character(db, "Zilvra", make_user(db, "zilvra", Role.PLAYER))
    make_character(db, "Ghost", make_user(db, "ghost", Role.PLAYER, active=False))
    world["own"].present = False
    db.commit()
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    assert "Land of Test" in page and "Town of Test" in page  # ancestor chain
    assert "Zilvra" in page and "Ghost" not in page
    assert 'name="personnage" value=' in page and "checked" in page
    assert "Two porters" in page and "Clerk Orm" in page
    assert "Vous êtes dans la grande salle" in page  # placeholder
    assert "Stored descriptions that can be sent" in page
    assert "A long room with a counter." in page
    assert "A thin man with ink-stained cuffs." in page  # NPC fallback appearance
    assert "TOP-SECRET-GM-TEXT" not in page
    own_row = page.split("Two porters")[0].rsplit("<input", 1)[1]
    assert "checked" not in own_row  # present = false
    fallback_row = page.split("Clerk Orm")[0].rsplit("<input", 1)[1]
    assert "checked" in fallback_row
    assert bare_numbers(page) == []


def test_form_notices_not_configured_and_no_visual(
    db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dm(db, client)
    bare = Place(key="bare", name="Bare Yard", kind="lieu")
    db.add(bare)
    db.commit()
    monkeypatch.setattr(si, "is_configured", lambda settings=None: False)
    page = client.get("/mj/scenes/nouvelle?lieu=bare").text
    assert "Image generation is not configured: set GEMINI_API_KEY." in page
    assert "No stored description: the picture relies on the name" in page
    monkeypatch.setattr(si, "is_configured", lambda settings=None: True)
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    assert "not configured" not in page
    assert "no visual description" not in page


# --- create and scene page ---


def test_create_generates_and_serves_the_image(
    db: Session, client: TestClient, fake_job: FakeSource
) -> None:
    world = _dm(db, client)
    token = csrf_token(client, "/mj/scenes/nouvelle?lieu=hall")
    response = client.post(
        "/mj/scenes",
        data={
            "csrf_token": token,
            "lieu": "hall",
            "message": MESSAGE,
            "occupant": [str(world["own"].id)],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/mj/scenes/1"
    assert len(fake_job.prompts) == 1
    assert MESSAGE in fake_job.prompts[0].text and "Two porters" in fake_job.prompts[0].text
    page = client.get("/mj/scenes/1").text
    assert "Exact prompt sent" in page and MESSAGE in page and "Two porters" in page
    assert 'src="/mj/scenes/1/image"' in page
    assert "every 2s" not in page
    for name in ("image", "vignette"):
        image = client.get(f"/mj/scenes/1/{name}")
        assert image.headers["content-type"] == "image/webp"
        assert image.headers["cache-control"].startswith("private")
        etag = image.headers["etag"]
        assert image.content[:4] == b"RIFF"
        again = client.get(f"/mj/scenes/1/{name}", headers={"If-None-Match": etag})
        assert again.status_code == 304 and again.content == b""
    download = client.get("/mj/scenes/1/image?telecharger=1")
    assert "attachment" in download.headers["content-disposition"]
    listing = client.get("/mj/scenes/archives").text
    assert 'src="/mj/scenes/1/vignette"' in listing and "Test Hall" in listing
    assert bare_numbers(page) == []


def test_an_empty_message_is_a_plain_view_and_unknown_place_is_404(
    db: Session, client: TestClient, fake_job: FakeSource
) -> None:
    _dm(db, client)
    assert _post(client, "/mj/scenes", {"lieu": "nowhere", "message": "x"}).status_code == 404
    assert fake_job.prompts == []
    response = _post(client, "/mj/scenes", {"lieu": "hall", "message": "   "})
    assert response.status_code == 303
    assert response.headers["location"] == "/mj/scenes/1"
    assert si.EMPTY_MOMENT in fake_job.prompts[0].text
    page = client.get("/mj/scenes/1").text
    assert "None: a plain view of the place." in page
    assert "Plain view of the place" in client.get("/mj/scenes/archives").text


def test_not_configured_is_refused_before_any_row(
    db: Session, client: TestClient, fake_job: FakeSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    failed = si.start_scene(db, world["room"], MESSAGE, [], [])
    si.run_scene_job(failed.id, FakeSource(error=SceneGenerationError("blocked")))
    monkeypatch.setattr(si, "is_configured", lambda settings=None: False)

    # Refused: the same form comes back with the reason and what was typed, nothing is lost.
    response = _post(client, "/mj/scenes", {"lieu": "hall", "message": "Une autre"})
    assert response.status_code == 400
    form = response.text
    assert "Image generation is not configured (no Gemini API key)." in form
    assert "what you typed is still here" in form and ">Une autre</textarea>" in form
    assert "Not configured: no Gemini API key." in form  # next to the disabled button
    assert 'class="btn btn--primary btn--large" data-generate disabled' in form

    again = _post(client, f"/mj/scenes/{scene.id}/regenerer")
    assert again.headers["location"] == f"/mj/scenes/{scene.id}"
    page = client.get(f"/mj/scenes/{scene.id}").text
    assert "Image generation is not configured" in page
    assert "Send to Display" in page  # an image already made can still be shown
    broken = client.get(f"/mj/scenes/{failed.id}").text
    assert "Send to Display" not in broken and "Regenerate" in broken and "Delete" in broken
    assert client.get(f"/mj/scenes/{failed.id}/image").status_code == 404
    assert "set GEMINI_API_KEY" in client.get("/mj/scenes").text

    db.expire_all()
    assert len(db.scalars(select(SceneImage)).all()) == 2  # no failed row was created
    assert fake_job.prompts == []


def test_pending_scene_polls_and_stale_one_fails(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = si.start_scene(db, world["hall"], MESSAGE, [], [])
    page = client.get(f"/mj/scenes/{scene.id}").text
    assert "Generating the image" in page
    assert f'hx-get="/mj/scenes/{scene.id}"' in page and "every 2s" in page
    partial = client.get(
        f"/mj/scenes/{scene.id}", headers={"HX-Request": "true", "HX-Target": "scene-view"}
    ).text
    assert "<html" not in partial and "every 2s" in partial
    assert client.get(f"/mj/scenes/{scene.id}/image").status_code == 404
    assert client.get(f"/mj/scenes/{scene.id}/vignette").status_code == 404
    assert "Generating" in client.get("/mj/scenes/archives").text
    assert "Generating: Test Hall" in client.get("/mj/scenes").text  # the strip says it too
    assert _post(client, f"/mj/scenes/{scene.id}/afficher").status_code == 303
    refused = client.get(f"/mj/scenes/{scene.id}").text
    assert "Sent to the Display" not in refused
    assert "This scene has no finished image." in refused

    scene.created_at = utcnow() - si.STALE_AFTER * 2
    db.commit()
    stale = client.get(f"/mj/scenes/{scene.id}").text
    assert "The image could not be generated." in stale
    assert "took too long" in stale and "every 2s" not in stale


def test_failed_scene_shows_the_error(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = si.start_scene(db, world["hall"], MESSAGE, [], [])
    si.run_scene_job(scene.id, FakeSource(error=SceneGenerationError("blocked")))
    page = client.get(f"/mj/scenes/{scene.id}").text
    assert "Google blocked the image" in page
    assert "Failed" in client.get("/mj/scenes/archives").text


def test_regenerate_creates_a_new_scene(
    db: Session, client: TestClient, fake_job: FakeSource
) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    response = _post(client, f"/mj/scenes/{scene.id}/regenerer", page=f"/mj/scenes/{scene.id}")
    assert response.status_code == 303
    new_id = int(response.headers["location"].rsplit("/", 1)[1])
    assert new_id != scene.id
    fresh = db.get(SceneImage, new_id)
    db.refresh(fresh)
    assert fresh.status == "done" and fresh.message == scene.message
    assert db.get(SceneImage, scene.id) is not None


# --- display, pin, idle, delete ---


def test_display_set_clear_and_uniqueness(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    first, second = _done(db, world["hall"]), _done(db, world["room"], (10, 90, 200))
    assert _post(client, f"/mj/scenes/{first.id}/afficher").status_code == 303
    assert "Remove from Display" in client.get(f"/mj/scenes/{first.id}").text
    assert "On Display" in client.get("/mj/scenes/archives").text
    _post(client, f"/mj/scenes/{second.id}/afficher")
    db.expire_all()
    assert [
        s.id for s in db.scalars(select(SceneImage).where(SceneImage.on_display.is_(True)))
    ] == [second.id]
    assert "Send to Display" in client.get(f"/mj/scenes/{first.id}").text
    response = _post(client, "/mj/display/vider", {"retour": str(second.id)})
    assert response.headers["location"] == f"/mj/scenes/{second.id}"
    db.expire_all()
    assert si.displayed(db) is None
    assert _post(client, "/mj/display/vider").headers["location"] == "/mj/scenes"


def test_display_page_displayed_then_idle_then_generic(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    shown, idle = _done(db, world["hall"]), _done(db, world["room"], (10, 90, 200))

    generic = client.get("/mj/display")
    assert generic.status_code == 200
    assert "display__generic" in generic.text and "Valhar Molaris" in generic.text
    assert "<img" not in generic.text
    assert generic.headers["content-security-policy"]
    assert "<header" not in generic.text and "<nav" not in generic.text
    assert "<footer" not in generic.text and "csrf_token" not in generic.text
    assert "style=" not in generic.text and "<script>" not in generic.text
    assert 'data-display-key="generic"' in generic.text
    state = client.get("/mj/display/etat")
    assert state.headers["x-display-key"] == "generic" and "<html" not in state.text

    _post(client, f"/mj/scenes/{idle.id}/fond")
    page = client.get("/mj/display")
    assert f"/mj/scenes/{idle.id}/image" in page.text and "display__generic" not in page.text
    assert client.get("/mj/display/etat").headers["x-display-key"] == f"idle-{idle.id}"

    _post(client, f"/mj/scenes/{shown.id}/afficher")
    page = client.get("/mj/display")
    assert f"/mj/scenes/{shown.id}/image" in page.text
    assert f"/mj/scenes/{idle.id}/image" not in page.text
    assert client.get("/mj/display/etat").headers["x-display-key"] == f"scene-{shown.id}"

    _post(client, "/mj/display/vider")
    assert client.get("/mj/display/etat").headers["x-display-key"] == f"idle-{idle.id}"
    _post(client, f"/mj/scenes/{idle.id}/supprimer")
    assert client.get("/mj/display/etat").headers["x-display-key"] == "generic"


def test_pin_idle_and_delete(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    sid = scene.id
    _post(client, f"/mj/scenes/{sid}/epingler")
    _post(client, f"/mj/scenes/{sid}/fond")
    db.expire_all()
    assert db.get(PlaceVisual, world["hall"].id).reference_image_id == sid
    assert db.get(SceneSettings, 1).idle_image_id == sid
    page = client.get(f"/mj/scenes/{sid}").text
    assert "Idle Background" in page and "Place's Look" in page
    assert "Unpin from This Place" in page and "Stop Using as Idle Background" in page
    assert "Pin as This Place" not in page
    assert 'data-confirm="Delete this scene image?"' in page
    _post(client, f"/mj/scenes/{sid}/desepingler")
    _post(client, f"/mj/scenes/{sid}/fond-retirer")
    db.expire_all()
    assert db.get(PlaceVisual, world["hall"].id).reference_image_id is None
    assert db.get(SceneSettings, 1).idle_image_id is None
    page = client.get(f"/mj/scenes/{sid}").text
    assert "Pin as This Place's Look" in page and "Use as Idle Background" in page
    _post(client, f"/mj/scenes/{sid}/epingler")
    _post(client, f"/mj/scenes/{sid}/fond")
    response = _post(client, f"/mj/scenes/{sid}/supprimer")
    assert response.headers["location"] == "/mj/scenes/archives"
    db.expire_all()
    assert db.get(SceneImage, sid) is None
    assert db.get(PlaceVisual, world["hall"].id).reference_image_id is None
    assert db.get(SceneSettings, 1).idle_image_id is None
    assert client.get(f"/mj/scenes/{sid}").status_code == 404


def test_pending_scene_cannot_be_pinned_or_set_idle(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = si.start_scene(db, world["hall"], MESSAGE, [], [])
    for action in ("epingler", "fond"):
        assert _post(client, f"/mj/scenes/{scene.id}/{action}").status_code == 303
    db.expire_all()
    assert db.get(PlaceVisual, world["hall"].id).reference_image_id is None
    assert si.idle_image(db) is None


# --- place page link ---


def test_generate_scene_link_only_for_the_dm(
    db: Session, client: TestClient, other_client: TestClient
) -> None:
    world = _dm(db, client)
    article = make_article(db, "Hall Article", template_type="landmark")
    world["hall"].wa_article_id = article.wa_id
    for place in (world["country"], world["city"], world["hall"]):
        place.visibility = "joueurs"
    db.commit()
    dm_page = client.get("/mj/lieux/hall")
    assert dm_page.status_code == 200
    assert "/mj/scenes/nouvelle?lieu=hall" in dm_page.text and "Generate Scene" in dm_page.text

    player = make_user(db, "zilvra", Role.PLAYER)
    make_character(db, "Zilvra", player, extras=[article])
    login(other_client, "zilvra")
    player_page = other_client.get("/joueur/lieux/hall")
    assert player_page.status_code == 200
    assert "Test Hall" in player_page.text
    assert "Generate Scene" not in player_page.text and "/mj/scenes" not in player_page.text
    assert 'href="/mj/display"' not in player_page.text
