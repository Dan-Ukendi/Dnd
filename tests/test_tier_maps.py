"""Illustrated tier maps (MAP3, migration 0053): `[[tier_maps]]`, prompts and their guards, the
guarded submit, the job, the DM and player pages, markers, polling and the CLI.

Every name here is INVENTED (the Tower Town of `tests/test_place_map.py`). No test reaches
Google: jobs get a fake image source, and `no_google` answers every real client offline.
"""

import io
import re
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from app.models import FicheSection, Place, PlaceMap, PlaceVisual, TierMapImage
from app.services.maps import tier_maps
from app.services.maps.map_import import MapFileError, import_maps, load_map_file
from app.services.places.structures import Viewer
from app.services.scenes import scene_images
from app.services.scenes.scene_images import GeneratedImage, SceneGenerationError, ScenePrompt
from tests.factories import csrf_token, login
from tests.test_place_map import GM_SECRET, MAP_TOML, NPC_SECRET, _give, _world

DM_TEXT = "Salt cellar"
DM_TEXT_NOTE = "Kept dry under the gate stones."
SECRET_SECTION = "Under the third arch the stones lift out."
LOOK = "A squat stone gate over the river. Ropes hang from iron rings."
NAMED_LOOK = "Quillon Marsh rows the ferry across. A squat stone gate."

TIER_TOML = (
    MAP_TOML
    + """
[[spots]]
parent = "ferry-gate"
text = "Salt cellar"
u = 60
v = 40
note = "Kept dry under the gate stones."

[[tier_maps]]
tier = "low-ward"
view = "oblique"
ratio = "16:9"
frame = [0, 1000, 100, 600]
important = ["ferry-gate"]
minor = ["ferry-gate-tollbooth"]
dm_texts = ["Salt cellar"]

[[tier_maps]]
tier = "undercroft"
view = "cutaway"
ratio = "4:3"
frame = [0, 1000, 300, 700]
important = ["whisper-vault"]
"""
)

LOW = "/mj/lieux/tower-town/plan/low-ward"
PLAYER_LOW = "/joueur/lieux/tower-town/plan/low-ward"


def _png(size: tuple[int, int] = (320, 180), colour: str = "teal") -> bytes:
    output = io.BytesIO()
    Image.new("RGB", size, colour).save(output, "PNG")
    return output.getvalue()


class FakeSource:
    def __init__(self, data: bytes | None = None, error: Exception | None = None) -> None:
        self.data = data if data is not None else _png()
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def generate(
        self, prompt: ScenePrompt, *, aspect_ratio: str = "", image_size: str = ""
    ) -> GeneratedImage:
        self.calls.append((prompt.text, aspect_ratio))
        if self.error is not None:
            raise self.error
        return GeneratedImage(self.data, "image/png")


def _setup(db: Session, tmp_path: Path, toml: str = TIER_TOML) -> PlaceMap:
    _world(db)
    path = tmp_path / "tower-town.toml"
    path.write_text(toml, encoding="utf-8")
    import_maps(db, [load_map_file(path)])
    gate = db.scalar(select(Place).where(Place.key == "ferry-gate"))
    db.add(PlaceVisual(place_id=gate.id, exterior=LOOK))
    db.add(FicheSection(place_id=gate.id, title="Secrets", text=SECRET_SECTION, visibility="mj"))
    db.commit()
    return _row(db)


def _row(db: Session) -> PlaceMap:
    db.expire_all()
    town = db.scalar(select(Place).where(Place.key == "tower-town"))
    return db.scalar(select(PlaceMap).where(PlaceMap.place_id == town.id))


def _config(row: PlaceMap, tier: str = "low-ward") -> tier_maps.TierConfig:
    config = tier_maps.tier_config(row, tier)
    assert config is not None
    return config


def _painted(
    db: Session,
    row: PlaceMap,
    version: str,
    colour: str = "teal",
    prompt: str = "A painted test picture.",
) -> TierMapImage:
    picture = tier_maps.get_picture(db, row, "low-ward", version)
    if picture is None:
        picture = TierMapImage(map_id=row.id, tier_key="low-ward", version=version)
        db.add(picture)
    tier_maps.store_picture(picture, _png(colour=colour))
    picture.prompt = prompt
    db.commit()
    return picture


def _post(client: TestClient, path: str, data: dict[str, str]) -> httpx.Response:
    token = csrf_token(client, LOW)
    return client.post(path, data={**data, "csrf_token": token}, follow_redirects=False)


# ----------------------------------------------------------------------------- import


def test_import_stores_the_tier_maps(db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    configs = tier_maps.tier_configs(row)
    assert [c.tier for c in configs] == ["low-ward", "undercroft"]
    low = _config(row)
    assert low.important == ("ferry-gate",)
    assert low.dm_texts == (DM_TEXT,)
    assert _config(row, "undercroft").cutaway
    # One painted picture per tier, whoever looks at it.
    assert tier_maps.versions_of(row, "low-ward") == ("dm",)
    assert tier_maps.versions_of(row, "undercroft") == ("dm",)


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ('tier = "nowhere"\nimportant = ["ferry-gate"]', "unknown tier 'nowhere'"),
        ('tier = "low-ward"\nimportant = []', "'important' needs at least one place"),
        ('tier = "low-ward"\nimportant = ["bell-hall"]', "'bell-hall'"),
        (
            'tier = "low-ward"\nimportant = ["ferry-gate"]\ndm_texts = ["No such text"]',
            "is not a text spot of this map",
        ),
        ('tier = "low-ward"\nimportant = ["ferry-gate"]\nframe = [5, 1]', "'frame'"),
        ('tier = "low-ward"\nimportant = ["ferry-gate"]\ncolour = "red"', "colour"),
    ],
)
def test_bad_tier_map_blocks_are_refused(tmp_path: Path, block: str, message: str) -> None:
    path = tmp_path / "tower-town.toml"
    path.write_text(MAP_TOML + "\n[[tier_maps]]\n" + block + "\n", encoding="utf-8")
    with pytest.raises(MapFileError) as info:
        load_map_file(path)
    assert message in str(info.value)


def test_a_spot_label_side_is_checked(tmp_path: Path) -> None:
    path = tmp_path / "tower-town.toml"
    good = MAP_TOML.replace('text = "Rope store"', 'text = "Rope store"\nside = "left"')
    path.write_text(good, encoding="utf-8")
    load_map_file(path)
    path.write_text(good.replace('side = "left"', 'side = "sideways"'), encoding="utf-8")
    with pytest.raises(MapFileError):
        load_map_file(path)


# ----------------------------------------------------------------------------- prompts


def test_the_player_prompt_is_an_allow_list(db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    player = tier_maps.build_prompt(db, row, _config(row), "player").text
    assert LOOK.split(".")[0] in player
    for word in (
        "Quillon",
        "Ossa",
        "Ilvaine",
        DM_TEXT,
        DM_TEXT_NOTE,
        "Whisper Vault",
        "Hidden sluice",
        "Rope makers alley",
        SECRET_SECTION,
        GM_SECRET,
        NPC_SECRET,
    ):
        assert word not in player
    dm = tier_maps.build_prompt(db, row, _config(row), "dm").text
    assert DM_TEXT in dm
    assert SECRET_SECTION in dm
    for word in ("Quillon", "Ilvaine", GM_SECRET, NPC_SECRET):
        assert word not in dm


def test_a_player_prompt_naming_a_person_is_refused_before_any_row(
    db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path)
    visual = db.scalar(select(PlaceVisual))
    visual.exterior = NAMED_LOOK
    db.commit()
    with pytest.raises(tier_maps.TierMapError) as info:
        tier_maps.build_prompt(db, row, _config(row), "player")
    assert info.value.code == "not_player_safe"
    assert "Quillon" in info.value.message
    assert db.scalar(select(func.count()).select_from(TierMapImage)) == 0
    # The DM prompt drops the sentence that names him and goes through.
    picture, created = tier_maps.submit(db, row, "low-ward", "dm")
    assert created
    assert "Quillon" not in picture.prompt


# ----------------------------------------------------------------------------- submit and job


def test_not_configured_is_refused_before_any_row(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _setup(db, tmp_path)
    monkeypatch.setattr(scene_images, "is_configured", lambda settings=None: False)
    with pytest.raises(SceneGenerationError) as info:
        tier_maps.submit(db, row, "low-ward", "dm")
    assert info.value.code == "not_configured"
    assert db.scalar(select(func.count()).select_from(TierMapImage)) == 0


def test_guards_on_version_and_tier(db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    with pytest.raises(tier_maps.TierMapError):
        tier_maps.submit(db, row, "undercroft", "player")  # not on the player map
    with pytest.raises(tier_maps.TierMapError):
        tier_maps.submit(db, row, "low-ward", "player")  # one picture: players see the DM's
    with pytest.raises(tier_maps.TierMapError):
        tier_maps.submit(db, row, "high-ward", "dm")  # no [[tier_maps]] block
    with pytest.raises(tier_maps.TierMapError):
        tier_maps.submit(db, row, "low-ward", "sepia")


def test_duplicate_guard_and_one_picture(db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    first, created = tier_maps.submit(db, row, "low-ward", "dm")
    assert created and first.status == "pending" and first.ratio == "16:9"
    again, created = tier_maps.submit(db, row, "low-ward", "dm")
    assert again.id == first.id and not created
    source = FakeSource()
    tier_maps.run_tier_job(first.id, source=source)
    db.expire_all()
    assert tier_maps.get_picture(db, row, "low-ward", "dm").status == "done"
    assert tier_maps.get_picture(db, row, "low-ward", "player") is None
    assert source.calls == [(first.prompt, "16:9")]
    assert db.scalar(select(func.count()).select_from(TierMapImage)) == 1


def test_job_success_stores_a_webp(db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    picture, _ = tier_maps.submit(db, row, "low-ward", "dm")
    tier_maps.run_tier_job(picture.id, source=FakeSource(_png((3200, 1800))))
    db.expire_all()
    picture = db.get(TierMapImage, picture.id)
    assert picture.status == "done"
    assert (picture.width, picture.height) == (2400, 1350)
    assert picture.image[:4] == b"RIFF"
    assert picture.thumbnail and picture.generated_at is not None


def test_spending_cap_answer_is_a_failed_status_with_its_message(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _setup(db, tmp_path)
    old = _painted(db, row, "dm")
    sha = old.image_sha256

    def capped(cls: type, settings: object) -> object:
        return cls(
            "KEY",
            model="m",
            image_size="2K",
            aspect_ratio="16:9",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    429, json={"error": {"code": 429, "message": "Spending cap reached"}}
                )
            ),
        )

    monkeypatch.setattr(scene_images.GeminiImageClient, "from_settings", classmethod(capped))
    picture, created = tier_maps.submit(db, row, "low-ward", "dm")
    assert created
    tier_maps.run_tier_job(picture.id)
    db.expire_all()
    picture = db.get(TierMapImage, picture.id)
    assert picture.status == "failed"
    assert picture.error == tier_maps.SPENDING_CAP
    assert "spending cap" in picture.error
    # The previous picture stays.
    assert picture.image_sha256 == sha and picture.image


def test_a_failure_keeps_the_previous_picture(db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    sha = _painted(db, row, "dm").image_sha256
    picture, _ = tier_maps.submit(db, row, "low-ward", "dm")
    tier_maps.run_tier_job(picture.id, source=FakeSource(error=SceneGenerationError("timeout")))
    db.expire_all()
    picture = db.get(TierMapImage, picture.id)
    assert picture.status == "failed"
    assert picture.image_sha256 == sha
    assert tier_maps.has_picture(picture)


def test_a_failed_regeneration_keeps_the_prompt_of_the_picture_it_keeps(
    db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path)
    _painted(db, row, "dm")
    picture, created = tier_maps.submit(db, row, "low-ward", "dm")
    assert created and picture.status == "pending"
    # Asking again does not rewrite what the picture on the row was painted with.
    assert picture.prompt == "A painted test picture."
    tier_maps.run_tier_job(picture.id, source=FakeSource(error=SceneGenerationError("timeout")))
    db.expire_all()
    picture = db.get(TierMapImage, picture.id)
    assert picture.status == "failed"
    assert picture.prompt == "A painted test picture."


def test_a_regeneration_that_succeeds_stores_the_prompt_it_sent(
    db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path)
    sha = _painted(db, row, "dm", colour="red").image_sha256
    picture, _ = tier_maps.submit(db, row, "low-ward", "dm")
    source = FakeSource()
    tier_maps.run_tier_job(picture.id, source=source)
    db.expire_all()
    picture = db.get(TierMapImage, picture.id)
    assert picture.status == "done" and picture.image_sha256 != sha
    assert len(source.calls) == 1
    assert picture.prompt == source.calls[0][0] != "A painted test picture."


def test_missing_job_stops_at_the_spending_cap(db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    ids = [
        tier_maps.submit(db, row, tier, version)[0].id
        for tier, version in tier_maps.missing(db, row)
    ]
    assert len(ids) == 2  # one picture per tier
    error = SceneGenerationError("http_error", "HTTP 429 from Google")
    tier_maps.run_missing_job(ids, source=FakeSource(error=error))
    db.expire_all()
    first = db.get(TierMapImage, ids[0])
    assert first.status == "failed" and first.error == tier_maps.SPENDING_CAP
    # The others were never started: back to « not generated yet ».
    assert all(db.get(TierMapImage, i) is None for i in ids[1:])


# ----------------------------------------------------------------------------- pages and access


def test_dm_page_and_versions(client: TestClient, db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    _painted(db, row, "dm")
    login(client, "maitre")
    page = client.get(LOW)
    assert page.status_code == 200
    assert 'data-tiermap-marker="text:salt-cellar"' in page.text
    assert "Painted Picture" in page.text and "Player Picture" not in page.text
    assert "<details open" not in page.text and " open>" not in page.text
    assert "style=" not in page.text
    city = client.get("/mj/lieux/tower-town/plan").text
    assert f'href="{LOW}"' in city
    assert "Open the Illustrated Map" in city
    # The player preview: the SAME picture with only the player items.
    preview = client.get(LOW + "?vue=joueur").text
    assert 'data-tiermap-marker="ferry-gate"' in preview
    assert "text:salt-cellar" not in preview
    assert "image?version=dm" in preview and "Move Markers" not in preview
    assert client.get(LOW + "/image?version=dm").status_code == 200
    assert client.get(LOW + "/image?version=dm&taille=vignette").status_code == 200
    assert client.get(LOW + "/image?version=player").status_code == 404
    assert client.get("/mj/lieux/tower-town/plan/high-ward").status_code == 404


def test_no_price_anywhere(client: TestClient, db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    _painted(db, row, "dm")
    login(client, "maitre")
    for path in (
        LOW,
        LOW + "?vue=joueur",
        LOW + "?secrets=1&deplacer=1",
        "/mj/lieux/tower-town/plan",
    ):
        page = client.get(path).text
        assert "$" not in page
        assert "cost" not in page.casefold()
    assert "Generate All Missing Tier Maps" in client.get("/mj/lieux/tower-town/plan").text


def test_player_gets_the_same_picture_with_player_markers_only_once_given(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path)
    login(client, "maitre")
    login(other_client, "zed")
    # The DM routes answer 404 to a player, whatever the version.
    for path in (LOW, LOW + "/image?version=dm", LOW + "/image?version=player"):
        assert other_client.get(path).status_code == 404
    # Not given: 404.
    assert other_client.get(PLAYER_LOW).status_code == 404
    assert _give(client) == 303
    assert other_client.get(PLAYER_LOW).status_code == 404  # given, but nothing painted yet
    assert other_client.get(PLAYER_LOW + "/image").status_code == 404
    painted = _painted(db, row, "dm", "red")
    page = other_client.get(PLAYER_LOW)
    assert page.status_code == 200
    assert 'data-tiermap-marker="ferry-gate"' in page.text
    assert "text:salt-cellar" not in page.text
    for word in (DM_TEXT, "Quillon", "Ilvaine", "Painted Picture", "Generate", SECRET_SECTION):
        assert word not in page.text
    image = other_client.get(PLAYER_LOW + "/image?version=player")
    assert image.status_code == 200
    # The very picture the DM sees.
    assert image.headers["etag"].strip('"').startswith(painted.image_sha256[:32])
    assert other_client.get(PLAYER_LOW + "/image?taille=vignette").status_code == 200
    # The interior tier is not on the player map: never open to players.
    assert other_client.get("/joueur/lieux/tower-town/plan/undercroft").status_code == 404
    city = other_client.get("/joueur/lieux/tower-town/plan").text
    assert f'href="{PLAYER_LOW}"' in city
    assert "/mj/lieux/tower-town/plan/" not in city
    # Taken back: 404 again.
    assert _give(client, "mj") == 303
    assert other_client.get(PLAYER_LOW).status_code == 404
    assert other_client.get(PLAYER_LOW + "/image").status_code == 404


def test_visitors_are_sent_to_the_login(client: TestClient, db: Session, tmp_path: Path) -> None:
    _setup(db, tmp_path)
    for path in (LOW, LOW + "/image", PLAYER_LOW, PLAYER_LOW + "/image"):
        assert client.get(path, follow_redirects=False).status_code == 303


def test_generate_routes(
    client: TestClient, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.routes.place_maps as routes

    _setup(db, tmp_path)
    single: list[int] = []
    many: list[list[int]] = []
    monkeypatch.setattr(routes, "run_tier_job", lambda picture_id: single.append(picture_id))
    monkeypatch.setattr(routes, "run_missing_job", lambda ids: many.append(list(ids)))
    login(client, "maitre")
    answer = _post(client, LOW + "/generer", {"version": "dm"})
    assert answer.status_code == 303 and answer.headers["location"] == LOW
    assert len(single) == 1
    assert _post(client, LOW + "/generer", {"version": "dm"}).status_code == 303
    assert len(single) == 1  # the same picture is already being painted
    assert _post(client, LOW + "/generer", {"version": "sepia"}).status_code == 400
    answer = _post(client, "/mj/lieux/tower-town/plan/generer-tout", {"retour": "low-ward"})
    assert answer.status_code == 303 and answer.headers["location"] == LOW
    assert len(many) == 1 and len(many[0]) == 1  # undercroft (low-ward is being painted)
    assert db.scalar(select(func.count()).select_from(TierMapImage)) == 2
    assert _post(client, LOW + "/generer", {"version": "player"}).status_code == 303
    assert db.scalar(select(func.count()).select_from(TierMapImage)) == 2  # refused


def test_generate_refused_when_not_configured(
    client: TestClient, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(db, tmp_path)
    monkeypatch.setattr(scene_images, "is_configured", lambda settings=None: False)
    login(client, "maitre")
    page = client.get(LOW).text
    assert "not configured" in page
    _post(client, LOW + "/generer", {"version": "dm"})
    assert db.scalar(select(func.count()).select_from(TierMapImage)) == 0
    shown = client.get(LOW).text
    assert scene_images.ERROR_MESSAGES["not_configured"] in shown


def test_failed_picture_shows_the_spending_cap_message(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path)
    picture, _ = tier_maps.submit(db, row, "low-ward", "dm")
    picture.status = "failed"
    picture.error = tier_maps.SPENDING_CAP
    db.commit()
    login(client, "maitre")
    page = client.get(LOW).text
    assert tier_maps.SPENDING_CAP in page
    assert "Regenerate" in page


def test_pending_poll_answers_204_then_the_block(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path)
    picture, _ = tier_maps.submit(db, row, "low-ward", "dm")
    login(client, "maitre")
    page = client.get(LOW).text
    match = re.search(r'id="tier-map-pending-dm"[^>]*hx-get="([^"]+)"', page)
    assert match is not None
    url = match.group(1).replace("&amp;", "&")
    assert "statut=dm" in url and "cle=" in url
    headers = {"HX-Request": "true", "HX-Target": "tier-map-pending-dm"}
    assert client.get(url, headers=headers).status_code == 204
    tier_maps.store_picture(db.get(TierMapImage, picture.id), _png())
    db.commit()
    answer = client.get(url, headers=headers)
    assert answer.status_code == 200
    assert answer.headers["HX-Retarget"] == "#tier-map"
    assert answer.headers["HX-Reswap"] == "outerHTML"
    assert 'id="tier-map"' in answer.text
    assert "every 3s" not in answer.text


def test_move_a_marker_and_put_it_back(client: TestClient, db: Session, tmp_path: Path) -> None:
    row = _setup(db, tmp_path)
    picture = _painted(db, row, "dm")
    login(client, "maitre")
    picked = client.get(LOW + "?deplacer=ferry-gate").text
    assert "data-spotlight" in picked and "data-spotlight-x" in picked
    answer = _post(
        client,
        LOW + "/marqueurs",
        {"version": "dm", "marqueur": "ferry-gate", "x": "10", "y": "20"},
    )
    assert answer.status_code == 303 and "deplacer=1" in answer.headers["location"]
    db.expire_all()
    assert db.get(TierMapImage, picture.id).nudges == {"ferry-gate": [0.1, 0.2]}
    assert "tiermap__mark--moved" in client.get(LOW).text
    assert (
        _post(
            client, LOW + "/marqueurs", {"version": "dm", "marqueur": "nowhere", "x": "1", "y": "1"}
        ).status_code
        == 400
    )
    # There is no player picture to move markers on.
    assert (
        _post(
            client, LOW + "/marqueurs", {"version": "player", "marqueur": "ferry-gate"}
        ).status_code
        == 400
    )
    _post(
        client,
        LOW + "/marqueurs",
        {"version": "dm", "marqueur": "text:salt-cellar", "x": "50", "y": "50"},
    )
    answer = _post(client, LOW + "/marqueurs/retirer", {"version": "dm", "marqueur": "ferry-gate"})
    assert answer.status_code == 303
    db.expire_all()
    assert set(db.get(TierMapImage, picture.id).nudges) == {"text:salt-cellar"}
    _post(client, LOW + "/marqueurs/retirer", {"version": "dm", "marqueur": ""})
    db.expire_all()
    assert db.get(TierMapImage, picture.id).nudges == {}


# ----------------------------------------------------------------------------- CLI and migration


def test_cli_load_tier_images(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.cli import main

    _setup(db, tmp_path)
    folder = tmp_path / "pictures"
    folder.mkdir()
    (folder / "low-ward-dm.png").write_bytes(_png())
    (folder / "low-ward-dm.prompt.txt").write_text("A test prompt.", encoding="utf-8")
    (folder / "undercroft-dm.png").write_bytes(_png())  # no prompt file
    # An old player picture is skipped (players see the dm picture), or refused when named.
    (folder / "low-ward-player.png").write_bytes(_png(colour="blue"))
    (folder / "low-ward-player.prompt.txt").write_text("Old.", encoding="utf-8")
    args = ["load-tier-images", str(folder), "--map", "tower-town"]
    assert main([*args, "--dry-run"]) == 1
    assert db.scalar(select(func.count()).select_from(TierMapImage)) == 0
    assert main([*args, "--only", "low-ward-player"]) == 1
    assert main([*args, "--only", "low-ward-dm"]) == 0
    db.expire_all()
    picture = tier_maps.get_picture(db, _row(db), "low-ward", "dm")
    assert picture is not None and picture.prompt == "A test prompt."
    assert tier_maps.get_picture(db, _row(db), "low-ward", "player") is None
    assert main([*args, "--only", "low-ward-dm"]) == 0
    assert "unchanged" in capsys.readouterr().out
    assert main([*args, "--map", "nowhere"]) == 1


# ----------------------------------------------------------------------------- city fabric

FABRIC = """
[tier_maps.fabric]
seed = 3
prompt = "A crowded river ward of small houses and boat sheds."

[[tier_maps.fabric.quarters]]
kind = "housing"
label = "Boatmen rows"
u = 5
v = 10
w = 60
h = 60

[[tier_maps.fabric.ways]]
kind = "street"
points = [[0, 80], [100, 80]]

[[tier_maps.fabric.features]]
kind = "well"
u = 80
v = 30

[tier_maps.fabric.places]
"ferry-gate" = [20, 30]
"ferry-gate-tollbooth" = [70, 60]
"Salt cellar" = [40, 40]
"""
FABRIC_TOML = TIER_TOML.replace(
    'dm_texts = ["Salt cellar"]\n', 'dm_texts = ["Salt cellar"]\n' + FABRIC, 1
)


def test_fabric_is_imported_and_the_painted_picture_is_the_page(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path, FABRIC_TOML)
    config = _config(row)
    assert config.fabric is not None and config.fabric["places"]["ferry-gate"] == [20.0, 30.0]
    assert _config(row, "undercroft").fabric is None
    ctx = tier_maps._load(db, row)
    plan = {e.id: (e.x, e.y) for e in tier_maps._entries(ctx, config, "dm")}
    old = {e.id: (e.x, e.y) for e in tier_maps._entries(ctx, config, "dm", plan=False)}
    assert plan["ferry-gate"] == (0.2, 0.3) and old["ferry-gate"] != plan["ferry-gate"]
    assert plan[tier_maps.marker_id("", DM_TEXT)] == (0.4, 0.4)
    # The prompt tells the painter about the city, the same in both versions.
    for version in ("dm", "player"):
        prompt = tier_maps.build_prompt(db, row, config, version).text
        assert tier_maps.FABRIC_HEADER in prompt and "A crowded river ward" in prompt
        assert "oatmen rows" not in prompt  # never a label: captions come back as writing
        assert "Tightly packed rows of small flat-roofed houses: in the" in prompt
        assert tier_maps.ART_HEADER not in prompt and tier_maps.painted_for_plan(prompt)
        assert "20% from the left edge and 30% from the top" in prompt
    # The page shows the PAINTED picture only: no schematic Street Plan is drawn any more.
    _painted(db, row, "dm", prompt=tier_maps.build_prompt(db, row, config, "dm").text)
    login(client, "maitre")
    page = client.get(LOW).text
    assert 'id="painted-picture"' in page and "tiermap__svg" in page
    assert "street-plan" not in page and "tierplan" not in page and "Street Plan" not in page
    assert "Boatmen rows" not in page  # fabric labels are for the painter, never drawn
    assert not re.search(r"<details[^>]* open", page) and "style=" not in page
    # The picture comes first: before the list of places and the version cards.
    assert page.index('id="painted-picture"') < page.index("Places on This Map")
    assert page.index('id="painted-picture"') < page.index("tiermap-versions")
    # A place page under the tier opens the tier map pointed at the place on the picture.
    gate = client.get("/mj/lieux/ferry-gate").text
    assert 'href="/mj/lieux/tower-town/plan/low-ward?lieu=ferry-gate#painted-picture"' in gate
    assert (
        'href="/mj/lieux/tower-town/plan/low-ward">City Map</a>'
        in client.get("/mj/lieux/low-ward").text
    )
    focused = client.get(LOW + "?lieu=ferry-gate").text
    assert "tiermap__mark--focus" in focused and "is ringed in white on the picture" in focused
    # The pointed place is drawn last (on top) and its name is written.
    marks = re.findall(r'data-tiermap-marker="([^"]+)"', focused)
    assert marks[-1] == "ferry-gate"
    unfocused = client.get(LOW + "?lieu=nowhere").text
    assert "tiermap__mark--focus" not in unfocused and "is ringed" not in unfocused
    # Without a focus every marker is still drawn (text spots have no key).
    assert sorted(re.findall(r'data-tiermap-marker="([^"]+)"', unfocused)) == sorted(marks)


def test_fabric_never_shows_a_hidden_place(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path, FABRIC_TOML)
    config = _config(row)
    _painted(db, row, "dm", "blue")
    login(client, "maitre")
    assert _give(client) == 303
    login(other_client, "zed")
    page = other_client.get(PLAYER_LOW)
    assert page.status_code == 200 and 'id="painted-picture"' in page.text
    assert "street-plan" not in page.text and "Boatmen rows" not in page.text
    for word in (DM_TEXT, "Quillon", "/mj/", "Prompt"):
        assert word not in page.text
    viewer = Viewer(dm=False)
    marks = tier_maps.markers(db, row, config, "player", viewer=viewer)
    assert all(m.label != DM_TEXT for m in marks)


def test_an_older_picture_keeps_its_markers(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    row = _setup(db, tmp_path, FABRIC_TOML)
    config = _config(row)
    _painted(db, row, "dm")  # its prompt does not hold the fabric header
    page = tier_maps.tier_page(db, row.place, row, "low-ward", viewer=Viewer(dm=True))
    assert page is not None
    old = {
        e.id: (e.x, e.y)
        for e in tier_maps._entries(tier_maps._load(db, row), config, "dm", plan=False)
    }
    assert {m.id: (m.x, m.y) for m in page.markers} == old
    card = next(c for c in page.cards if c.version == "dm")
    assert card.outdated and tier_maps.FABRIC_HEADER in card.next_prompt
    login(client, "maitre")
    assert "Painted before this tier had its city fabric" in client.get(LOW).text


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('kind = "housing"', 'kind = "castle"', "'kind' must be one of"),
        ('"ferry-gate" = [20, 30]', '"bell-hall" = [20, 30]', "is not listed in important"),
        ('"ferry-gate" = [20, 30]', '"ferry-gate" = [20, 130]', "must be [u, v]"),
        ("seed = 3", "seed = 3\ncolour = 1", "unknown keys"),
        ('label = "Boatmen rows"', 'label = "Quillon rows"', "holds 'Quillon'"),
    ],
)
def test_bad_fabric_is_refused(
    db: Session, tmp_path: Path, old: str, new: str, message: str
) -> None:
    _world(db)
    path = tmp_path / "tower-town.toml"
    assert old in FABRIC_TOML
    path.write_text(FABRIC_TOML.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(MapFileError) as error:
        import_maps(db, [load_map_file(path)], dry_run=True)
    assert message in str(error.value)


def test_migration_0053_downgrade_and_upgrade(db: Session) -> None:
    db.execute(text("DELETE FROM tier_map_images"))
    db.commit()
    db.close()
    bind = db.get_bind()
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    command.downgrade(config, "0052")
    try:
        assert "tier_map_images" not in inspect(bind).get_table_names()
    finally:
        command.upgrade(config, "head")
    assert "tier_map_images" in inspect(bind).get_table_names()
    checks = {c["name"] for c in inspect(bind).get_check_constraints("tier_map_images")}
    assert {"ck_tier_map_images_version", "ck_tier_map_images_status"} <= checks
    uniques = {c["name"] for c in inspect(bind).get_unique_constraints("tier_map_images")}
    assert "uq_tier_map_images_map_id" in uniques


def test_marker_names_are_never_printed_over_one_another() -> None:
    """Names of markers that sit close together move to the other side or a line away."""
    marks = [
        ("a", 500.0, 300.0, "The Drying Shed", False, True),
        ("b", 520.0, 304.0, "The Cold Furnace", False, True),
        ("c", 510.0, 310.0, "The Dry Vat", False, True),
        ("d", 100.0, 100.0, "Alone", False, True),
    ]
    places = tier_maps.place_labels(marks, total=1600, char=8.0, gap=18)
    boxes = [
        tier_maps._name_box(places[mid].x, places[mid].y, places[mid].anchor, label, 8.0)
        for mid, _, _, label, _, _ in marks
    ]
    for index, box in enumerate(boxes):
        assert not tier_maps._crosses(box, boxes[:index] + boxes[index + 1 :])
    # a name with nothing around it stays where the layout wants it
    assert places["d"] == tier_maps.LabelPlace(118.0, 105.0, "start")


def test_a_crowded_marker_name_sits_under_its_own_marker() -> None:
    """Near the left edge with a neighbour on its right, the name goes centred under its marker
    (slid inside the picture), not a line away beside the neighbour."""
    marks = [
        ("road", 48.0, 600.0, "The Cairn Road", False, True),
        ("ovoo", 110.0, 596.0, "First Ovoo", False, True),
    ]
    places = tier_maps.place_labels(marks, total=1000, char=7.6, gap=18)
    assert places["road"].anchor == "middle"
    assert places["road"].y == 626.0
    box = tier_maps._name_box(places["road"].x, places["road"].y, "middle", "The Cairn Road", 7.6)
    assert box[0] >= 0
