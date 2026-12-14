"""Generated battle maps: formats, prompt, grid-exact crop, guards, job, routes, grid overlay.

Never calls Google: fake sources only (and `no_google` in conftest for the real client path).
"""

import io
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.models import Battle, BattleMap, BattleToken, Place, PlaceVisual, Role, utcnow
from app.services.battle import battle_maps as bm
from app.services.battle.battle_maps import MapOptions, MapRequest, build_map_prompt
from app.services.battle.battles import MAP_LONG_SIDE, create_battle, import_map, list_maps
from app.services.scenes import scene_images as si
from app.services.scenes.scene_images import (
    GeminiImageClient,
    GeneratedImage,
    SceneGenerationError,
    ScenePrompt,
)
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user
from tests.test_scene_images import SECRET, _world, png

NOTE = "Une barricade devant la porte, la grande table renversée."
FREE = "Une clairière au bord d'un torrent, un vieux pont de pierre."


class FakeMapSource:
    def __init__(self, data: bytes | None = None, error: Exception | None = None) -> None:
        self.data = data if data is not None else png(size=(1536, 1024))
        self.error = error
        self.calls: list[tuple[ScenePrompt, str]] = []

    def generate(
        self, prompt: ScenePrompt, *, aspect_ratio: str = "", image_size: str = ""
    ) -> GeneratedImage:
        self.calls.append((prompt, aspect_ratio))
        if self.error is not None:
            raise self.error
        return GeneratedImage(self.data, "image/png")


@pytest.fixture
def fake_job(monkeypatch: pytest.MonkeyPatch) -> FakeMapSource:
    """The background job runs at once with a fake source instead of Google."""
    source = FakeMapSource()
    monkeypatch.setattr(
        "app.routes.battles.run_map_job", lambda map_id: bm.run_map_job(map_id, source)
    )
    return source


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The background job is only recorded: maps stay pending."""
    started: list[int] = []
    monkeypatch.setattr("app.routes.battles.run_map_job", started.append)
    return started


def _dm(db: Session, client: TestClient) -> dict:
    world = _world(db)
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    return world


def _post(client: TestClient, path: str, data: dict | None = None):
    token = csrf_token(client, "/mj")
    return client.post(path, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


def _done(db: Session, place: Place | None, note: str = "", size: tuple[int, int] = (1536, 1024)):
    battle_map, created = bm.submit(db, MapRequest(place, note))
    assert created
    bm.run_map_job(battle_map.id, FakeMapSource(png(size=size)))
    db.refresh(battle_map)
    assert battle_map.status == "done"
    return battle_map


def _size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as image:
        return image.size


# --- formats ---


def test_every_format_has_whole_squares_and_an_exact_supported_ratio() -> None:
    assert bm.DEFAULT_FORMAT in bm.FORMAT_BY_KEY
    assert len({fmt.key for fmt in bm.FORMATS}) == len(bm.FORMATS)
    for fmt in bm.FORMATS:
        width, height = (int(part) for part in fmt.ratio.split(":"))
        assert fmt.ratio in bm.SUPPORTED_RATIOS
        assert fmt.cols * height == fmt.rows * width, fmt.key
        assert fmt.key == f"{fmt.cols}x{fmt.rows}"
        # stored at the long side of the library maps, with whole-pixel squares
        cell = MAP_LONG_SIDE // max(fmt.cols, fmt.rows)
        assert cell * max(fmt.cols, fmt.rows) == MAP_LONG_SIDE
    assert bm.format_of("").key == bm.DEFAULT_FORMAT
    assert bm.format_of("16x9").ratio == "16:9"
    with pytest.raises(SceneGenerationError) as refused:
        bm.format_of("24x14")
    assert refused.value.code == "bad_value"


# --- prompt ---


def test_prompt_is_made_of_the_constants_and_states_the_scale(db: Session) -> None:
    w = _world(db)
    fmt = bm.format_of("24x16")
    text = build_map_prompt(db, w["hall"], NOTE, fmt).text
    assert text.startswith(bm.MAP_TASK.format(ratio="3:2"))
    scale = bm.MAP_SCALE.format(
        cols=24, rows=16, width_ft=120, height_ft=80, width_m="36", height_m="24"
    )
    assert scale in text and "5 feet (1.5 m)" in scale
    for constant in (
        bm.MAP_SCALE_HEADER,
        bm.MAP_SCALE_CUES,
        bm.MAP_NO_GRID,
        bm.MAP_READING,
        bm.MAP_AREA,
        bm.MAP_INSIDE,
        bm.MAP_NOTE_HEADER,
        bm.MAP_ROOMS_HEADER,
        bm.MAP_SETTING_HEADER,
        bm.MAP_VIEWPOINT_GROUND,
        bm.MAP_VIEWPOINT_HEIGHT,
        bm.MAP_VIEWPOINT_LENS,
        bm.MAP_LOOK,
        bm.MAP_LOOK_LIGHT,
        bm.MAP_LOOK_GROUND,
        bm.MAP_ROOM_GROUND,
        bm.MAP_ROOM_OBSTACLES,
        bm.MAP_ROOM_TALL,
        bm.MAP_ROOM_PHONE,
        bm.MAP_RULE_EMPTY,
        bm.MAP_RULE_NO_WRITING,
        bm.MAP_RULE_FULL_FRAME,
        bm.MAP_RULE_PERIOD,
    ):
        assert constant in text, constant
    order = [
        text.index(part)
        for part in (
            "One photorealistic 3:2 picture",
            bm.MAP_VIEWPOINT_HEADER,
            f"{bm.MAP_SCALE_HEADER}\n",
            bm.MAP_LOOK_HEADER,
            f"{bm.MAP_ROOM_HEADER}\n",
            "LOCATION: Test Hall",
            bm.MAP_NOTE_HEADER,
            "VIEW\n",
            bm.MAP_SETTING_HEADER,
            "RULES\n",
        )
    ]
    assert order == sorted(order)
    # the place's stored look, its rooms, the ancestors nearest first, the note
    assert "What is there: A long room with a counter." in text
    assert "Light and mood: Smoke and murmurs." in text
    assert "- The Vault: A cold cellar." in text
    assert text.index("Town of Test: Black timber") < text.index("Land of Test: Salt flats")
    assert NOTE in text
    # the look is the figures' own: the scenes' art direction (film lens, dim light) is not sent
    assert "Painterly dark fantasy." not in text
    assert "A squat hall." not in text and bm.MAP_OUTSIDE not in text
    # a map is empty: nobody of the place is sent
    assert "Two porters" not in text and "Clerk Orm" not in text
    assert build_map_prompt(db, w["hall"], NOTE, fmt).images == []


def test_prompt_shares_the_figures_look_and_keeps_the_squares_true(db: Session) -> None:
    """The ground is a plan without perspective, lit like the figures, never strictly top-down."""
    w = _world(db)
    night = MapOptions.parse({"hour": "night"})
    for place, note in ((w["hall"], ""), (w["city"], ""), (None, FREE)):
        text = build_map_prompt(db, place, note, bm.format_of(""), night).text
        assert "exact plan" in text and "no vanishing point" in text
        assert "a little of its front" in text and "light from the upper left" in text
        # what the first maps said, and what contradicted the figures
        for old in ("directly above", "top-down", "Walls show their top only", "No photograph"):
            assert old not in text, old


def test_prompt_never_reads_secrets(db: Session) -> None:
    w = _world(db)
    w["hall"].gm_notes = f"notes {SECRET}"
    db.commit()
    for place in (w["hall"], w["room"], w["city"], w["country"]):
        for view in ("", "inside", "outside"):
            text = build_map_prompt(
                db, place, "", bm.format_of(""), MapOptions.parse({"view": view})
            ).text
            assert SECRET not in text


def test_view_and_hour_only_where_they_fit(db: Session) -> None:
    w = _world(db)
    fmt = bm.format_of("")
    hall = bm.choices_of(db, w["hall"])
    assert hall.described and hall.view and not hall.hour and not hall.outside
    outside = build_map_prompt(db, w["hall"], "", fmt, MapOptions.parse({"view": "outside"})).text
    assert bm.MAP_OUTSIDE in outside and bm.MAP_INSIDE not in outside
    assert "What is there: A squat hall." in outside
    # the rooms of a building do not show on the map of the street
    assert bm.MAP_ROOMS_HEADER not in outside and "The Vault" not in outside
    # a room has only an interior: the choice is not offered, an asked outside is ignored
    room = bm.choices_of(db, w["room"])
    assert not room.view and not room.outside
    forced = build_map_prompt(db, w["room"], "", fmt, MapOptions.parse({"view": "outside"})).text
    assert bm.MAP_INSIDE in forced and bm.MAP_OUTSIDE not in forced
    # a city is mapped from outside, with what stands around
    city = build_map_prompt(db, w["city"], "", fmt).text
    assert bm.MAP_OUTSIDE in city and bm.MAP_SURROUNDINGS_HEADER in city
    assert "Style: Black timber city." in city and "- Test Hall: Brass fittings." in city
    # the hour is sent only under the sky
    night = MapOptions.parse({"hour": "night"})
    phrase = bm.HOUR.get("night").phrase
    assert phrase not in build_map_prompt(db, w["hall"], "", fmt, night).text
    db.get(PlaceVisual, w["city"].id).open_air = True
    db.commit()
    assert bm.choices_of(db, w["city"]).hour
    assert phrase in build_map_prompt(db, w["city"], "", fmt, night).text
    assert MapOptions.parse({"view": "sideways", "hour": 3}) == MapOptions()
    assert night.labels() == [("Time of day", "Night")]


def test_free_mode_sends_only_what_the_dm_typed(db: Session) -> None:
    _world(db)
    text = build_map_prompt(db, None, FREE, bm.format_of("20x20")).text
    assert f"{bm.MAP_FREE_HEADER}\n{FREE}" in text
    assert bm.MAP_TASK.format(ratio="1:1") in text
    assert "exactly 20 squares across and 20 squares down" in text
    assert "(30 by 30 m)" in text
    assert bm.MAP_VIEWPOINT_GROUND in text and bm.MAP_LOOK in text
    assert bm.MAP_FREE_VIEW in text and "Painterly dark fantasy." not in text
    assert bm.MAP_AREA in text and bm.MAP_READING not in text
    assert "LOCATION: " not in text and bm.MAP_SETTING_HEADER not in text
    assert bm.MAP_NOTE_HEADER not in text and "Test Hall" not in text


# --- picture: exact ratio, square cells ---


@pytest.mark.parametrize(
    ("source", "key", "expected"),
    [
        ((1000, 1000), "16x9", (992, 558)),  # square answer for a wide map: top and bottom lost
        ((1920, 1080), "20x20", (1080, 1080)),  # wide answer for a square map: sides lost
        ((1536, 1024), "24x16", (1536, 1024)),  # already exact: untouched
        ((1400, 1000), "24x16", (1392, 928)),  # near miss: a few pixels trimmed
        ((2752, 1536), "32x18", (2400, 1350)),  # 2K answer: fitted to the long side
        ((3000, 3000), "30x20", (2400, 1600)),
    ],
)
def test_wrong_ratio_is_centre_cropped_to_whole_squares(
    source: tuple[int, int], key: str, expected: tuple[int, int]
) -> None:
    fmt = bm.format_of(key)
    encoded = bm.encode_generated(png(size=source), fmt.cols, fmt.rows)
    width, height = _size(encoded.image)
    assert (width, height) == expected
    assert (encoded.cols, encoded.rows) == (fmt.cols, fmt.rows)
    # squares are square, a whole number of pixels wide
    assert width % fmt.cols == 0 and height % fmt.rows == 0
    assert width // fmt.cols == height // fmt.rows
    assert max(_size(encoded.thumbnail)) <= 480 and encoded.image[:4] == b"RIFF"


def test_the_crop_keeps_the_centre_and_never_stretches() -> None:
    image = Image.new("RGB", (300, 100), (0, 0, 0))
    for x in range(100, 200):
        for y in range(100):
            image.putpixel((x, y), (255, 255, 255))
    cropped = bm.crop_to_grid(image, 10, 10)
    assert cropped.size == (100, 100)
    assert cropped.getpixel((0, 0)) == (255, 255, 255)
    assert cropped.getpixel((99, 99)) == (255, 255, 255)
    with pytest.raises(SceneGenerationError):
        bm.crop_to_grid(Image.new("RGB", (8, 8)), 16, 9)
    with pytest.raises(SceneGenerationError):
        bm.encode_generated(b"not an image", 16, 9)


# --- guards and job ---


def test_submit_creates_one_pending_row_and_guards_the_double_click(db: Session) -> None:
    w = _world(db)
    request = MapRequest(w["hall"], NOTE, "20x15", MapOptions.parse({"view": "outside"}))
    first, created = bm.submit(db, request)
    assert created and first.status == "pending" and first.generated and not first.grid_overlay
    assert (first.cols, first.rows, first.place_id) == (20, 15, w["hall"].id)
    assert first.name == "Test Hall" and first.note == NOTE
    assert first.options == {"view": "outside"}
    assert first.image == b"" and bm.MAP_OUTSIDE in first.prompt
    again, created_again = bm.submit(db, request)
    assert not created_again and again.id == first.id
    # another size, note or place is another map, with a unique name
    other, created_other = bm.submit(db, MapRequest(w["hall"], NOTE, "16x9"))
    assert created_other and other.name == "Test Hall 2"
    free, _ = bm.submit(db, MapRequest(None, FREE, title="  Le   pont "))
    assert free.place_id is None and free.name == "Le pont" and free.options == {}
    unnamed, _ = bm.submit(db, MapRequest(None, "Un marais."))
    assert unnamed.name == bm.FREE_NAME
    assert db.query(BattleMap).count() == 4
    # an old identical request is not a double click
    first.created_at = utcnow() - timedelta(minutes=2)
    db.commit()
    later, created_later = bm.submit(db, request)
    assert created_later and later.id != first.id


def test_refused_before_any_row(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    w = _world(db)
    for request, code in (
        (MapRequest(None, "   "), "description_missing"),
        (MapRequest(w["hall"], "", "24x14"), "bad_value"),
    ):
        with pytest.raises(SceneGenerationError) as refused:
            bm.submit(db, request)
        assert refused.value.code == code
    monkeypatch.setattr(si, "is_configured", lambda settings=None: False)
    with pytest.raises(SceneGenerationError) as refused:
        bm.submit(db, MapRequest(w["hall"]))
    assert refused.value.code == "not_configured"
    assert db.query(BattleMap).count() == 0


def test_job_success_crops_and_asks_the_format_ratio(db: Session) -> None:
    w = _world(db)
    battle_map, _ = bm.submit(db, MapRequest(w["hall"], NOTE, "16x9"))
    source = FakeMapSource(png(size=(1024, 1024)))
    bm.run_map_job(battle_map.id, source)
    db.refresh(battle_map)
    assert battle_map.status == "done" and battle_map.error == ""
    assert _size(battle_map.image) == (1024, 576)
    assert battle_map.image_type == "image/webp" and len(battle_map.image_sha256) == 64
    assert battle_map.thumbnail is not None
    prompt, ratio = source.calls[0]
    assert ratio == "16:9" and prompt.text == battle_map.prompt and prompt.images == []
    # a finished map is not generated twice
    bm.run_map_job(battle_map.id, source)
    assert len(source.calls) == 1


def test_job_failures_and_the_stale_rule(db: Session) -> None:
    w = _world(db)
    blocked, _ = bm.submit(db, MapRequest(w["hall"], "a"))
    bm.run_map_job(blocked.id, FakeMapSource(error=SceneGenerationError("blocked")))
    broken, _ = bm.submit(db, MapRequest(w["hall"], "b"))
    bm.run_map_job(broken.id, FakeMapSource(b"garbage"))
    crashed, _ = bm.submit(db, MapRequest(w["hall"], "c"))
    bm.run_map_job(crashed.id, FakeMapSource(error=RuntimeError("boom")))
    # the real client path is offline in tests: Google « refuses »
    offline, _ = bm.submit(db, MapRequest(w["hall"], "d"))
    bm.run_map_job(offline.id)
    db.expire_all()
    assert (blocked.status, blocked.error) == ("failed", si.ERROR_MESSAGES["blocked"])
    assert broken.status == "failed" and "not valid" in broken.error
    assert (crashed.status, crashed.error) == ("failed", "The image could not be processed.")
    assert offline.status == "failed" and offline.error.startswith(si.ERROR_MESSAGES["http_error"])
    assert not bm.is_ready(blocked)
    slow, _ = bm.submit(db, MapRequest(w["hall"], "e"))
    assert bm.effective_status(slow) == "pending"
    slow.created_at = utcnow() - si.STALE_AFTER - timedelta(seconds=5)
    db.commit()
    assert bm.is_stale(slow) and bm.effective_status(slow) == "failed"


def test_the_client_sends_the_ratio_of_the_request() -> None:
    client = GeminiImageClient("key", model="m", image_size="2K", aspect_ratio="16:9")
    try:
        prompt = ScenePrompt("a map")
        assert client.build_body(prompt)["response_format"]["aspect_ratio"] == "16:9"
        body = client.build_body(prompt, aspect_ratio="3:2")
        wanted = {"type": "image", "aspect_ratio": "3:2", "image_size": "2K"}
        assert body["response_format"] == wanted
    finally:
        client.close()


def test_regenerate_is_a_new_map_and_delete_spares_used_maps(db: Session) -> None:
    w = _world(db)
    make_user(db, "maitre", Role.DM)
    first = _done(db, w["hall"], NOTE)
    fresh, created = bm.regenerate(db, first)
    assert created and fresh.id != first.id and fresh.status == "pending"
    assert (fresh.place_id, fresh.note, fresh.cols, fresh.rows) == (
        first.place_id,
        NOTE,
        first.cols,
        first.rows,
    )
    assert db.get(BattleMap, first.id).status == "done"
    create_battle(db, first, "Combat 1", [])
    assert bm.battles_using(db, first) == 1
    with pytest.raises(SceneGenerationError) as refused:
        bm.delete_map(db, first)
    assert refused.value.code == "map_in_use"
    bm.delete_map(db, fresh)
    assert db.get(BattleMap, fresh.id) is None
    library, _ = import_map(db, "Forêt", png(size=(320, 240)), "foret-32x24.png")
    for action in (bm.delete_map, bm.regenerate):
        with pytest.raises(SceneGenerationError) as refused:
            action(db, library)
        assert refused.value.code == "map_missing"
    # the library lists the imported maps only
    assert [item.id for item in list_maps(db)] == [library.id]
    assert bm.map_counts(db) == {w["hall"].id: 1}


# --- routes: access ---


def _routes(map_id: int) -> list[tuple[str, str, dict]]:
    return [
        ("GET", "/mj/combat/nouveau", {}),
        ("GET", "/mj/combat/nouveau?q=hall", {}),
        ("GET", "/mj/combat/nouveau?lieu=hall", {}),
        ("GET", "/mj/combat/nouveau?bibliotheque=1", {}),
        ("POST", "/mj/combat/cartes", {"lieu": "hall", "note": NOTE}),
        ("POST", "/mj/combat/cartes", {"note": FREE}),
        ("GET", f"/mj/combat/cartes/{map_id}", {}),
        ("GET", f"/mj/combat/cartes/{map_id}/image", {}),
        ("GET", f"/mj/combat/cartes/{map_id}/apercu", {}),
        ("POST", f"/mj/combat/cartes/{map_id}/grille", {"valeur": "0"}),
        ("POST", f"/mj/combat/cartes/{map_id}/obstacles", {"grille": "."}),
        ("POST", f"/mj/combat/cartes/{map_id}/regenerer", {}),
        ("POST", f"/mj/combat/cartes/{map_id}/supprimer", {}),
    ]


def test_visitors_are_sent_to_the_login(db: Session, client: TestClient, jobs: list[int]) -> None:
    battle_map = _done(db, _world(db)["hall"])
    token = csrf_token(client, "/connexion/mj")
    for method, path, data in _routes(battle_map.id):
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 303, (method, path)
        assert response.headers["location"].startswith("/connexion"), (method, path)
    assert jobs == [] and db.query(BattleMap).count() == 1


def test_players_get_404_on_every_route(db: Session, client: TestClient, jobs: list[int]) -> None:
    battle_map = _done(db, _world(db)["hall"])
    make_user(db, "zilvra", Role.PLAYER)
    login(client, "zilvra")
    token = csrf_token(client, "/joueur/profil")
    for method, path, data in _routes(battle_map.id):
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 404, (method, path)
        assert "Test Hall" not in response.text and "Paint one battle map" not in response.text
    db.expire_all()
    kept = db.query(BattleMap).one()
    assert kept.id == battle_map.id and jobs == []


def test_dm_reaches_every_page(db: Session, client: TestClient, jobs: list[int]) -> None:
    w = _dm(db, client)
    battle_map = _done(db, w["hall"])
    for method, path, _ in _routes(battle_map.id):
        if method == "GET":
            assert client.get(path).status_code == 200, path
    assert client.get("/mj/combat/nouveau?lieu=nowhere").status_code == 404
    assert client.get("/mj/combat/cartes/999").status_code == 404
    library, _ = import_map(db, "Forêt", png(size=(320, 240)), "foret-32x24.png")
    assert client.get(f"/mj/combat/cartes/{library.id}").status_code == 200
    assert _post(client, f"/mj/combat/cartes/{library.id}/regenerer").status_code == 404
    assert _post(client, f"/mj/combat/cartes/{library.id}/supprimer").status_code == 404
    assert _post(client, "/mj/combat/cartes", {"lieu": "nowhere"}).status_code == 404


# --- routes: the wizard ---


def test_step_one_lists_the_places_like_the_scenes_home(db: Session, client: TestClient) -> None:
    w = _dm(db, client)
    _done(db, w["hall"])
    page = client.get("/mj/combat/nouveau").text
    assert "Step 1 of 2" in page and 'id="scene-places"' in page
    assert 'href="/mj/combat/nouveau?lieu=hall"' in page
    assert 'aria-label="Battle map: Test Hall' in page
    # the same dropdown tree as the scenes home, with the wizard's own action
    assert 'class="place-tree"' in page and 'aria-controls="place-tree"' in page
    assert 'href="/mj/combat/nouveau?lieu=vault" aria-label="Battle map: The Vault"' in page
    # every node starts closed, even the way to the party (DM rule 2026-12-05)
    assert 'data-place="town">' in page and 'data-place="hall">' in page
    assert 'data-place="town" open>' not in page
    deep = client.get("/mj/combat/nouveau?dans=hall").text
    assert "place-tree__node--selected" in deep.split('data-place="hall"')[0][-120:]
    assert "/mj/scenes/nouvelle" not in page and "/mj/scenes?" not in page
    assert '<span class="place-mark">1 map</span>' in page
    assert "No place found" not in page
    # the typed place and the library are one click away, nothing more
    assert 'action="/mj/combat/cartes"' in page and 'name="note"' in page and "required" in page
    assert 'href="/mj/combat/nouveau?bibliotheque=1"' in page and "Map library" in page
    assert f'value="{bm.DEFAULT_FORMAT}" selected' in page
    assert page.count("<form") == page.count("</form>")
    assert bare_numbers(page) == []
    # search: the same partial as the scenes home, with battle links
    found = client.get(
        "/mj/combat/nouveau?q=vault", headers={"HX-Request": "true", "HX-Target": "scene-places"}
    ).text
    assert found.startswith("<div") or 'id="scene-places"' in found
    assert "<html" not in found and 'href="/mj/combat/nouveau?lieu=vault"' in found
    assert "1 place found" in found and "Test Hall" in found  # the path of the room
    folded = client.get(
        "/mj/combat/nouveau?haut=1", headers={"HX-Request": "true", "HX-Target": "scene-places"}
    ).text
    assert "<html" not in folded and "Land of Test" in folded
    # the scenes home is unchanged
    scenes_home = client.get("/mj/scenes").text
    assert 'href="/mj/scenes/nouvelle?lieu=hall"' in scenes_home
    assert "/mj/combat/nouveau?lieu=" not in scenes_home and "1 map<" not in scenes_home


def _block(page: str) -> str:
    """« Your Maps » of step 1."""
    return page.split('id="your-maps"')[1].split("</section>")[0]


def test_step_one_opens_on_every_ready_map(
    db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _dm(db, client)
    hall = _done(db, w["hall"])
    free, _ = bm.submit(db, MapRequest(None, FREE, title="Le pont"))
    bm.run_map_job(free.id, FakeMapSource())
    library, _ = import_map(db, "Forêt", png(size=(320, 240)), "foret-32x24.png")
    waiting, _ = bm.submit(db, MapRequest(w["room"]))
    failed, _ = bm.submit(db, MapRequest(None, "un gouffre", title="Le gouffre"))
    bm.run_map_job(failed.id, FakeMapSource(error=SceneGenerationError("blocked")))
    db.expire_all()
    # the latest made first, then a map a battle has just used comes back to the front
    assert [item.map.id for item in bm.stock(db)] == [library.id, free.id, hall.id]
    for name in ("Combat 1", "Combat 2"):
        create_battle(db, hall, name, [])
    items = bm.stock(db)
    assert [item.map.id for item in items] == [hall.id, library.id, free.id]
    assert [item.used_label for item in items] == ["Used in 2 battles", "", ""]
    assert items[0].where == "Town of Test" and items[1].where == items[2].where == ""

    page = client.get("/mj/combat/nouveau").text
    block = _block(page)
    for item in items:
        assert f'href="/mj/combat/nouveau?carte={item.map.id}"' in block
        assert f'src="/mj/combat/cartes/{item.map.id}/apercu' in block and "/image" not in block
    assert "Used in 2 battles" in block and "24 × 16 squares" in block and "Forêt" in block
    assert page.index('id="your-maps"') < page.index('id="scene-places"')
    # a pending or failed map is never a choice; a typed one keeps a way to Retry
    for other in (waiting, failed):
        assert f"carte={other.id}" not in page
    assert "Maps not ready" in page and f'"/mj/combat/cartes/{failed.id}/regenerer"' in page
    assert "<details" not in block and bare_numbers(page) == []
    # more than a row: the rest behind a closed fold
    monkeypatch.setattr(bm, "FIRST_MAPS", 2)
    folded = _block(client.get("/mj/combat/nouveau").text)
    shown, rest = folded.split('<details class="map-stock-more" id="all-maps">')
    assert "1 more map" in rest and f"carte={free.id}" in rest and f"carte={free.id}" not in shown


def test_the_search_finds_maps_by_name_place_and_ancestor(db: Session, client: TestClient) -> None:
    w = _dm(db, client)
    hall = _done(db, w["hall"])
    free, _ = bm.submit(db, MapRequest(None, FREE, title="Le Pont brisé"))
    bm.run_map_job(free.id, FakeMapSource())
    db.expire_all()

    def found(query: str) -> list[int]:
        return [item.map.id for item in bm.stock(db, query)]

    assert found("BRISE pont") == [free.id]
    assert found("hall") == found("land of test") == [hall.id]  # the place, its ancestor
    assert found("zzz") == found("…") == []
    answer = client.get(
        "/mj/combat/nouveau?q=hall", headers={"HX-Request": "true", "HX-Target": "scene-places"}
    ).text
    assert "<html" not in answer and 'id="scene-places"' in answer
    assert 'id="your-maps"' in answer and 'hx-swap-oob="true"' in answer
    assert "1 map found" in answer and f"carte={hall.id}" in _block(answer)
    assert f"carte={free.id}" not in answer
    assert "No map found for" in _block(client.get("/mj/combat/nouveau?q=zzz").text)


def test_a_place_page_offers_the_maps_of_nearby_places(db: Session, client: TestClient) -> None:
    w = _dm(db, client)
    hall = _done(db, w["hall"])
    vault = client.get("/mj/combat/nouveau?lieu=vault").text
    nearby = vault.split("Maps of nearby places")[1].split("</section>")[0]
    assert f'href="/mj/combat/nouveau?carte={hall.id}"' in nearby
    assert vault.index("Maps of nearby places") < vault.index('id="place-generate"')
    assert "One of the maps below may fit." in vault and bare_numbers(vault) == []
    # never the place's own maps, nothing when there is none, nothing pending
    bm.submit(db, MapRequest(w["room"]))
    assert "Maps of nearby places" not in client.get("/mj/combat/nouveau?lieu=hall").text


def test_the_map_lists_read_no_picture_and_a_fixed_number_of_queries(db: Session) -> None:
    w = _world(db)
    _done(db, w["hall"])

    def statements(run) -> list[str]:
        seen: list[str] = []
        engine = db.get_bind()

        def note(*args) -> None:
            seen.append(args[2])

        db.expire_all()
        event.listen(engine, "before_cursor_execute", note)
        try:
            for item in run():
                assert item.map.name and item.where is not None
        finally:
            event.remove(engine, "before_cursor_execute", note)
        return seen

    few = statements(lambda: bm.stock(db))
    for index in range(3):
        import_map(db, f"Carte {index}", png(size=(320 + 32 * index, 240)), f"c{index}-32x24.png")
    many = statements(lambda: bm.stock(db))
    assert len(many) == len(few) == 2
    assert not [text for text in many if "battle_maps.image," in text or ".thumbnail" in text]


def test_a_player_never_reaches_the_wizard(db: Session, client: TestClient) -> None:
    make_user(db, "alice")
    login(client, "alice")
    for path in ("", "?q=hall", "?lieu=hall", "?bibliotheque=1"):
        assert client.get(f"/mj/combat/nouveau{path}").status_code == 404


def test_place_page_lists_its_maps_and_only_the_controls_that_fit(
    db: Session, client: TestClient
) -> None:
    w = _dm(db, client)
    done = _done(db, w["hall"])
    failed, _ = bm.submit(db, MapRequest(w["hall"], "x"))
    bm.run_map_job(failed.id, FakeMapSource(error=SceneGenerationError("blocked")))
    page = client.get("/mj/combat/nouveau?lieu=hall").text
    assert "Maps of this place" in page and "No map fits? Generate a new one" in page
    assert f'href="/mj/combat/nouveau?carte={done.id}"' in page and "Use This Map" in page
    assert f'src="/mj/combat/cartes/{done.id}/apercu' in page
    assert si.ERROR_MESSAGES["blocked"] in page
    assert f'action="/mj/combat/cartes/{failed.id}/regenerer"' in page and "Retry" in page
    assert 'name="lieu" value="hall"' in page
    assert 'name="vue"' in page and 'name="heure"' not in page
    assert "every 3s" not in page
    assert page.count("<form") == page.count("</form>")
    assert bare_numbers(page) == []
    room = client.get("/mj/combat/nouveau?lieu=vault").text
    assert 'name="vue"' not in room and "No map yet" in room
    bare = client.get("/mj/combat/nouveau?lieu=land").text
    assert 'name="vue"' not in bare
    # a pending map makes the list poll itself
    bm.submit(db, MapRequest(w["room"]))
    assert "every 3s" in client.get("/mj/combat/nouveau?lieu=vault").text


def test_flow_place_map_enemies_battle(
    db: Session, client: TestClient, fake_job: FakeMapSource
) -> None:
    _dm(db, client)
    make_character(db, "Zilvra", make_user(db, "alice"))
    response = _post(
        client,
        "/mj/combat/cartes",
        {"lieu": "hall", "note": NOTE, "format": "16x9", "vue": "outside", "heure": "night"},
    )
    assert response.status_code == 303 and response.headers["location"] == "/mj/combat/cartes/1"
    assert len(fake_job.calls) == 1 and fake_job.calls[0][1] == "16:9"
    assert NOTE in fake_job.calls[0][0].text and bm.MAP_OUTSIDE in fake_job.calls[0][0].text
    page = client.get("/mj/combat/cartes/1").text
    assert 'src="/mj/combat/cartes/1/image' in page and "Exact prompt sent" in page
    assert 'data-cols="16" data-rows="9" data-obstacle-grid' in page
    assert 'href="/mj/combat/nouveau?carte=1"' in page and "every 2s" not in page
    # the hour does not apply under a roof: not kept
    assert "View: Outside" in page and "Time of day" not in page
    assert bare_numbers(page) == []
    image = client.get("/mj/combat/cartes/1/image")
    assert image.headers["content-type"] == "image/webp" and _size(image.content) == (1536, 864)
    assert client.get("/mj/combat/cartes/1/apercu").status_code == 200
    step2 = client.get("/mj/combat/nouveau?carte=1").text
    assert "Step 2 of 2" in step2 and "Test Hall" in step2 and "16 × 9 squares" in step2
    created = _post(
        client,
        "/mj/combat",
        {"carte": "1", "type_ennemi": ["noir"], "nombre": ["2"], "nom_type": ["Troll"]},
    )
    assert created.status_code == 303
    battle = db.query(Battle).one()
    assert battle.map_id == 1 and (battle.cols, battle.rows) == (16, 9)
    board = client.get(created.headers["location"]).text
    assert 'data-cols="16" data-rows="9">' in board and "data-battle-target hidden" in board
    assert "Show the Grid" in board and 'action="/mj/combat/cartes/1/grille"' in board
    # used by a battle: no Delete, and deleting is refused
    assert "Used by 1 battle" in client.get("/mj/combat/cartes/1").text
    assert 'action="/mj/combat/cartes/1/supprimer"' not in client.get("/mj/combat/cartes/1").text
    assert _post(client, "/mj/combat/cartes/1/supprimer").status_code == 303
    assert db.get(BattleMap, 1) is not None


def test_free_mode_and_refusals(
    db: Session, client: TestClient, fake_job: FakeMapSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dm(db, client)
    response = _post(client, "/mj/combat/cartes", {"note": FREE, "titre": "Le pont"})
    assert response.headers["location"] == "/mj/combat/cartes/1"
    battle_map = db.get(BattleMap, 1)
    assert battle_map.status == "done" and battle_map.place_id is None
    assert (battle_map.name, battle_map.cols, battle_map.rows) == ("Le pont", 24, 16)
    assert f"{bm.MAP_FREE_HEADER}\n{FREE}" in fake_job.calls[0][0].text
    home = client.get("/mj/combat/nouveau").text
    assert "Your Maps" in home and 'href="/mj/combat/nouveau?carte=1"' in home
    page = client.get("/mj/combat/cartes/1").text
    assert "Description:" in page and "un vieux pont de pierre." in page
    # nothing typed, an unknown size, no key: refused with the reason, no row, no job
    for data in ({"note": "  "}, {"note": FREE, "format": "24x14"}):
        refused = _post(client, "/mj/combat/cartes", data)
        assert refused.status_code == 303 and refused.headers["location"] == "/mj/combat/nouveau"
    assert si.ERROR_MESSAGES["bad_value"] in client.get("/mj/combat/nouveau").text
    monkeypatch.setattr(si, "is_configured", lambda settings=None: False)
    refused = _post(client, "/mj/combat/cartes", {"lieu": "hall"})
    assert refused.headers["location"] == "/mj/combat/nouveau?lieu=hall"
    blocked = client.get("/mj/combat/nouveau?lieu=hall").text
    assert si.ERROR_MESSAGES["not_configured"] in blocked
    assert "Map generation is not configured" in blocked and "disabled" in blocked
    assert _post(client, "/mj/combat/cartes/1/regenerer").headers["location"].endswith("/1")
    assert db.query(BattleMap).count() == 1 and len(fake_job.calls) == 1


def test_pending_map_polls_then_moves_on_and_a_failed_one_offers_retry(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    w = _dm(db, client)
    response = _post(client, "/mj/combat/cartes", {"lieu": "hall"})
    assert jobs == [1]
    # a second click on Generate is the same map, no second job
    assert _post(client, "/mj/combat/cartes", {"lieu": "hall"}).headers["location"].endswith("/1")
    assert jobs == [1] and db.query(BattleMap).count() == 1
    page = client.get(response.headers["location"]).text
    assert 'hx-trigger="every 2s"' in page and "Generating the map" in page
    assert "Use This Map" not in page
    # not ready: no picture, and the wizard sends back to the map page
    assert client.get("/mj/combat/cartes/1/image").status_code == 404
    assert client.get("/mj/combat/cartes/1/apercu").status_code == 404
    early = client.get("/mj/combat/nouveau?carte=1", follow_redirects=False)
    assert early.status_code == 303 and early.headers["location"] == "/mj/combat/cartes/1"
    assert _post(client, "/mj/combat", {"carte": "1"}).status_code == 422
    assert db.query(Battle).count() == 0
    poll = {"HX-Request": "true", "HX-Target": "battle-map-status"}
    waiting = client.get("/mj/combat/cartes/1", headers=poll)
    assert "<html" not in waiting.text and "hx-redirect" not in waiting.headers
    bm.run_map_job(1, FakeMapSource())
    arrived = client.get("/mj/combat/cartes/1", headers=poll)
    assert arrived.headers["hx-redirect"] == "/mj/combat/nouveau?carte=1"
    # failure: the error, Retry = a new map, the failed one can be deleted
    failed, _ = bm.submit(db, MapRequest(w["room"]))
    bm.run_map_job(failed.id, FakeMapSource(error=SceneGenerationError("timeout")))
    page = client.get(f"/mj/combat/cartes/{failed.id}").text
    assert si.ERROR_MESSAGES["timeout"] in page and "Retry" in page and "every 2s" not in page
    retry = _post(client, f"/mj/combat/cartes/{failed.id}/regenerer")
    assert retry.headers["location"] == f"/mj/combat/cartes/{failed.id + 1}"
    assert jobs == [1, failed.id + 1]
    failed_id = failed.id
    deleted = _post(client, f"/mj/combat/cartes/{failed_id}/supprimer")
    assert deleted.headers["location"] == "/mj/combat/nouveau?lieu=vault"
    db.expire_all()
    assert db.get(BattleMap, failed_id) is None
    # too long: shown as failed
    slow = db.get(BattleMap, failed_id + 1)
    slow.created_at = utcnow() - si.STALE_AFTER - timedelta(seconds=5)
    db.commit()
    stale = client.get(f"/mj/combat/cartes/{slow.id}").text
    assert "This map took too long and was abandoned." in stale and "every 2s" not in stale


def test_library_is_still_reachable_and_has_no_second_grid(db: Session, client: TestClient) -> None:
    w = _dm(db, client)
    generated = _done(db, w["hall"])
    library, _ = import_map(db, "Forêt", png(size=(320, 240)), "foret-32x24.png")
    assert not library.generated and not library.grid_overlay and library.status == "done"
    page = client.get("/mj/combat/nouveau?bibliotheque=1").text
    assert f'href="/mj/combat/nouveau?carte={library.id}"' in page and "Forêt" in page
    assert f"carte={generated.id}" not in page
    battle = create_battle(db, library, "Combat 1", [("noir", "Troll")])
    board = client.get(f"/mj/combat/{battle.id}").text
    assert 'data-cols="32" data-rows="24">' in board and "data-grid-overlay" not in board
    assert "Show the Grid" in board
    # the DM can ask for the grid on any map, and take it away again
    shown = _post(
        client, f"/mj/combat/cartes/{library.id}/grille", {"valeur": "1", "retour": str(battle.id)}
    )
    assert shown.headers["location"] == f"/mj/combat/{battle.id}"
    board = client.get(f"/mj/combat/{battle.id}").text
    assert 'data-cols="32" data-rows="24" data-grid-overlay>' in board and "Hide the Grid" in board
    _post(client, f"/mj/combat/cartes/{library.id}/grille", {"valeur": "0"})
    db.expire_all()
    assert not db.get(BattleMap, library.id).grid_overlay


def test_player_map_has_no_grid_unless_the_dm_shows_it_and_no_dm_data(
    db: Session, client: TestClient, other_client: TestClient
) -> None:
    w = _world(db)
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zilvra", make_user(db, "zilvra"))
    battle_map = _done(db, w["hall"], NOTE)
    battle = create_battle(db, battle_map, "Combat 1", [("noir", "Troll")])
    token = db.scalar(select(BattleToken).where(BattleToken.label == "Zilvra"))
    token.col, token.row = 3, 4
    db.commit()
    login(client, "zilvra")
    for path in ("/joueur/combat", "/joueur/combat/vue"):
        view = client.get(path).text
        assert 'data-cols="24" data-rows="16">' in view, path
        assert NOTE not in view and "Paint one battle map" not in view
        assert "/mj/combat" not in view and "the Grid" not in view
    address = re.search(r'data-picture="([^"]+)"', view).group(1).replace("&amp;", "&")
    picture = client.get(address)
    assert picture.status_code == 200 and picture.headers["content-type"] == "image/jpeg"
    assert _size(picture.content) == (1536, 1024)  # the whole map, never enlarged
    # shown by the DM: the players see it too
    login(other_client, "maitre")
    _post(other_client, f"/mj/combat/cartes/{battle_map.id}/grille", {"valeur": "1"})
    assert "data-grid-overlay" in client.get("/joueur/combat/vue").text
    assert battle.id == 1
