# ruff: noqa: F811 (fixtures imported from other test files)
"""Token icons and hidden tokens of the battle board: prompt, storage, guarded paid path, job, one
icon per kind, the DM's routes, what players receive. Every creature is INVENTED. Never calls
Google: fake sources, or the real client on a MockTransport."""

import io
import json
import re
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import (
    Image,
    ImageChops,
    ImageDraw,
    ImageFilter,
    ImageOps,
    ImageStat,
    PngImagePlugin,
)
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Battle,
    BattleToken,
    Character,
    CharacterVisual,
    Monster,
    Npc,
    NpcRole,
    NpcVisual,
    StatBlock,
    TokenIcon,
    utcnow,
)
from app.services.battle import battle_icons as bi
from app.services.battle import battle_monsters as enemies
from app.services.battle import movement
from app.services.battle.battle_icons import Subject, Wording
from app.services.battle.battles import create_battle
from app.services.battle.icon_import import IconImportError, load_icons
from app.services.battle.movement import MoveError
from app.services.media import attach_media
from app.services.media_processing import MediaError
from app.services.monsters import monsters
from app.services.scenes.scene_images import (
    GeminiImageClient,
    GeneratedImage,
    SceneGenerationError,
    ScenePrompt,
)
from tests.factories import bare_numbers, csrf_token, login, make_article
from tests.test_battle_monsters import block, dm, fight  # noqa: F401
from tests.test_battles import battle, battle_map, place, tokens  # noqa: F401
from tests.test_monsters import LURKER, _batch, library  # noqa: F401
from tests.test_polling_contract import _poll_url, _polls
from tests.test_scene_images import FakeSource, png

HTMX = {"HX-Request": "true"}
PANEL = {**HTMX, "HX-Target": "battle-panel"}
SECRET = "zz-secret-zz"
ICON_URL = re.compile(r'data-icon="([^"]+)"')


@pytest.fixture
def fake_icon_job(monkeypatch: pytest.MonkeyPatch) -> FakeSource:
    """The background job runs at once with a fake source instead of Google."""
    source = FakeSource()
    monkeypatch.setattr(
        "app.routes.battles.run_icon_job", lambda icon_id: bi.run_icon_job(icon_id, source)
    )
    return source


@pytest.fixture
def icon_jobs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The background job is only recorded: icons stay pending."""
    started: list[int] = []
    monkeypatch.setattr("app.routes.battles.run_icon_job", started.append)
    return started


def _post(client: TestClient, url: str, files: dict | None = None, **data: str):
    headers = {**PANEL, "X-CSRF-Token": csrf_token(client, "/mj/combat")}
    return client.post(url, data=data, files=files, headers=headers)


def _add(
    db: Session, fight: Battle, monster: Monster, count: int = 1, hidden: bool = False
) -> list[BattleToken]:
    added = enemies.add_monsters(db, fight, enemies.Creature(monster), count, hidden=hidden)
    db.commit()
    return added.tokens


def flat(
    background: str = "#FF00FF",
    ink: str = "#3a7d44",
    box: tuple[int, int, int, int] = (150, 60, 250, 360),
    halo: int = 0,
) -> bytes:
    """An invented creature (a blob on two feet) on a flat background."""
    image = Image.new("RGB", (400, 400), background)
    if halo:
        glow = Image.new("L", image.size)
        left, top, right, bottom = box
        ImageDraw.Draw(glow).ellipse((left - halo, top, right + halo, bottom - halo), fill=110)
        glow = glow.filter(ImageFilter.GaussianBlur(6))
        image.paste(Image.new("RGB", image.size, "white"), mask=glow)
    ImageDraw.Draw(image).rectangle(box, fill=ink)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _opened(encoded: bi.EncodedIcon) -> Image.Image:
    return Image.open(io.BytesIO(encoded.picture)).convert("RGBA")


def _icon(db: Session, subject: Subject, color: tuple[int, int, int] = (9, 90, 200)) -> TokenIcon:
    icon = bi.upload(db, subject, png(color))
    db.commit()
    return icon


def _format(data: bytes) -> tuple[str | None, tuple[int, int]]:
    with Image.open(io.BytesIO(data)) as image:
        return image.format, image.size


def _character(db: Session, name: str) -> Character:
    return db.scalars(select(Character).where(Character.name == name)).one()


# --- The prompt ---------------------------------------------------------------------------------


def test_prompt_of_a_character(db: Session, fight: Battle) -> None:
    zilvra = _character(db, "Zilvra")
    db.add(CharacterVisual(character_id=zilvra.id, appearance="White hair,\n red eyes."))
    db.commit()
    plain = bi.build_prompt(db, Subject(character=zilvra), Wording(note="not for a character"))
    assert plain.images == []
    assert plain.text == "\n\n".join(
        (
            bi.ICON_TASK,
            f"{bi.SUBJECT_CHARACTER}\nAppearance: White hair, red eyes.\n{bi.ICON_SCALE['medium']}",
            bi.POSE_LINE.format(pose=bi.DEFAULT_POSE),
            bi.ICON_GAZE,
            bi.ICON_FRAMING,
            bi.ICON_GROUND,
            bi.ICON_LIGHT,
            bi.ICON_SOLID,
            bi.ICON_BACKGROUND.format(name="magenta", code="#FF00FF"),
            bi.ICON_RULES,
        )
    )
    attach_media(db, character=zilvra, role="portrait", data=png(), filename="p.png")
    db.expire(zilvra)
    drawn = bi.build_prompt(db, Subject(character=zilvra))
    assert [image.role for image in drawn.images] == ["character"]
    assert f"{bi.SUBJECT_CHARACTER} {bi.PORTRAIT_REFERENCE}\nWritten appearance: W" in drawn.text
    assert "Zilvra" not in drawn.text
    own = Wording(appearance="A tall\n elf.", pose="Casting a spell.")
    worded = bi.build_prompt(db, Subject(character=zilvra), own, "green").text
    assert "Written appearance: A tall elf.\n" in worded and "White hair" not in worded
    assert "POSE: Casting a spell.\n" in worded and bi.DEFAULT_POSE not in worded
    assert "pure green (#00FF00)" in worded and "{" not in worded
    db.get(CharacterVisual, zilvra.id).held_item = "a long spear."
    db.commit()
    held = bi.build_prompt(db, Subject(character=zilvra)).text
    assert f"POSE: {bi.DEFAULT_POSE} In hand: a long spear." in held


def test_prompt_of_a_monster(db: Session, library: dict) -> None:
    prompt = bi.build_prompt(
        db, Subject(monster=library["murkfen-lurker"]), Wording("  mossy\n scales ")
    )
    assert prompt.images == []
    assert "SUBJECT: Murkfen Lurker, a creature of Dungeons & Dragons (Large" in prompt.text
    assert ", as it is usually depicted.\nThe Game Master adds: mossy scales\n" in prompt.text
    assert bi.ICON_SCALE["large"] in prompt.text
    # Nothing else of the stat block.
    other = ("Barbed", "must not be imported", "Bog", "lurker")
    assert not [word for word in other if word in prompt.text]
    huge = bi.build_prompt(db, Subject(monster=library["glimmerwing-sovereign"])).text
    assert bi.ICON_SCALE["huge"] in huge and "Game Master adds" not in huge


def test_prompt_of_a_stat_block(db: Session, block: StatBlock) -> None:
    npc = db.scalars(select(Npc)).one()
    npc.race, npc.gender, npc.age = "Reedfolk", "female", "old"
    npc.title = npc.gm_notes = npc.description = SECRET
    db.add(NpcVisual(npc_id=npc.id, appearance="Green cloak."))
    db.commit()
    subject = Subject(block=block)
    prompt = bi.build_prompt(db, subject)
    head = "SUBJECT: Reedfolk, female, old (Medium Humanoid)."
    assert f"{head}\nAppearance: Green cloak." in prompt.text
    assert prompt.images == []
    article = make_article(db, "Oda")
    npc.wa_article_id = article.wa_id
    attach_media(db, article=article, role="portrait", data=png(), filename="p.png")
    db.commit()
    prompt = bi.build_prompt(db, subject)
    assert [image.role for image in prompt.images] == ["npc"]
    assert bi.PORTRAIT_REFERENCE in prompt.text
    assert SECRET not in prompt.text and "Oda" not in prompt.text
    npc.race = npc.gender = npc.age = ""
    db.commit()
    assert bi.UNKNOWN_IDENTITY in bi.build_prompt(db, subject).text  # never the block's name
    # Shared by two NPCs: the block speaks for itself.
    db.add(Npc(key="ulf", name="Ulf Fenn", stat_block_id=block.id))
    db.commit()
    prompt = bi.build_prompt(db, subject)
    assert "SUBJECT: Reed Warden (Medium Humanoid)." in prompt.text and prompt.images == []
    assert "Fenn" not in prompt.text and "Green cloak" not in prompt.text


def test_the_scale_table_covers_every_size() -> None:
    assert tuple(bi.ICON_SCALE) == enemies.ENEMY_SIZES


# --- The stored picture -------------------------------------------------------------------------


@pytest.mark.parametrize("size", [(900, 300), (300, 900), (20, 12), (1024, 1024)])
def test_a_picture_with_scenery_is_a_square_disc(size: tuple[int, int]) -> None:
    encoded = bi.encode_icon(png(size=size))
    assert (encoded.shape, encoded.problem) == ("disc", "")
    assert _format(encoded.picture) == ("WEBP", (bi.ICON_EDGE, bi.ICON_EDGE))


@pytest.mark.parametrize(
    ("background", "ink"), [("#FF00FF", "#3a7d44"), ("#f010e8", "#202020"), ("#00FF00", "#8030a0")]
)
def test_a_flat_background_is_cut_out(background: str, ink: str) -> None:
    encoded = bi.encode_icon(flat(background, ink))
    assert (encoded.shape, encoded.problem) == ("figure", "")
    figure = _opened(encoded)
    assert figure.size == bi.FIGURE_SIZE
    assert all(figure.getpixel(corner)[3] == 0 for corner in ((0, 0), (671, 0), (0, 615)))
    box = figure.getchannel("A").point([255 if v > 128 else 0 for v in range(256)]).getbbox()
    assert box is not None
    left, top, right, bottom = box
    feet = bi.FIGURE_SIZE[1] - bi.FIGURE_FOOT
    assert abs(bottom - feet) <= 4 and abs((left + right) / 2 - bi.FIGURE_SIZE[0] / 2) <= 4
    assert abs((bottom - top) - bi.BODY_HEIGHT * bi.FIGURE_UNIT) <= 8
    # No trace of the background, up to the edge.
    data = figure.tobytes()
    for red, green, blue, alpha in zip(*(data[at::4] for at in range(4)), strict=True):
        if alpha > 40:
            away = green - max(red, blue) if background == "#00FF00" else min(red, blue) - green
            assert away < 60 or ink == "#8030a0"


def test_a_wide_weapon_does_not_make_the_body_small() -> None:
    def height(data: bytes) -> int:
        """Of the blob, at its own column."""
        figure = _opened(bi.encode_icon(data))
        column = figure.getchannel("A").crop((336, 0, 337, figure.height))
        box = column.point([255 if v > 128 else 0 for v in range(256)]).getbbox()
        assert box is not None
        return box[3] - box[1]

    alone = height(flat())
    with Image.open(io.BytesIO(flat())) as image:
        ImageDraw.Draw(image).line(
            (200, 200, 60, 20), fill="#222222", width=6
        )  # a thin raised whip
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
    assert abs(height(buffer.getvalue()) - alone) <= alone * 0.05


def test_the_cut_out_says_what_is_wrong() -> None:
    cut = bi.encode_icon(flat(box=(150, 0, 250, 360)))
    assert (cut.shape, cut.problem) == ("figure", "cropped")
    glowing = bi.encode_icon(flat(halo=60))
    assert (glowing.shape, glowing.problem) == ("figure", "soft")
    gradient = Image.linear_gradient("L").resize((400, 400))
    image = Image.merge(
        "RGB", (gradient.point([150 + v // 3 for v in range(256)]), gradient, gradient)
    )
    magenta = Image.new("RGB", (400, 400), "#FF00FF")
    magenta.paste(image.crop((0, 0, 400, 150)), (0, 0))
    buffer = io.BytesIO()
    magenta.save(buffer, "PNG")
    failed = bi.encode_icon(buffer.getvalue())
    assert (failed.shape, failed.problem) == ("disc", "background")
    assert _format(failed.picture)[1] == (bi.ICON_EDGE, bi.ICON_EDGE)


def test_a_cut_out_of_the_dm_is_a_figure_and_the_metadata_goes() -> None:
    image = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    image.paste((200, 30, 30, 255), (70, 20, 130, 180))
    info = PngImagePlugin.PngInfo()
    info.add_text("Title", "Murkfen Lurker")
    info.add_itxt("XML:com.adobe.xmp", "<x>Murkfen Lurker</x>")
    buffer = io.BytesIO()
    image.save(buffer, "PNG", pnginfo=info)
    assert b"Murkfen" in buffer.getvalue()
    encoded = bi.encode_icon(buffer.getvalue())
    assert (encoded.shape, encoded.problem) == ("figure", "")
    assert b"Murkfen" not in encoded.picture
    figure = _opened(encoded)
    assert figure.getpixel((5, 5))[3] == 0 and figure.getpixel((336, 400))[0] > 180
    # A round medallion on transparency stays a disc.
    medal = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(medal).ellipse((0, 0, 199, 199), fill=(90, 90, 20, 255))
    buffer = io.BytesIO()
    medal.save(buffer, "PNG")
    kept = bi.encode_icon(buffer.getvalue())
    assert kept.shape == "disc" and _opened(kept).getpixel((3, 3))[3] == 0


def test_encode_icon_refuses_what_is_not_a_picture() -> None:
    for data in (b"", b"not a picture", png()[:60]):
        with pytest.raises(MediaError):
            bi.encode_icon(data)


def test_the_background_colour_fits_the_subject(db: Session, fight: Battle, library: dict) -> None:
    lurker = Subject(monster=library["murkfen-lurker"])
    assert bi.key_for(db, lurker, Wording()) == "magenta"
    for words in (Wording("a VIOLET crest"), Wording(pose="throwing pink fire")):
        assert bi.key_for(db, lurker, words) == "green"
    zilvra = _character(db, "Zilvra")
    for color, key in (((150, 20, 170), "green"), ((20, 160, 40), "magenta")):
        attach_media(db, character=zilvra, role="portrait", data=png(color), filename="p.png")
        db.expire(zilvra)
        assert bi.key_for(db, Subject(character=zilvra), Wording("purple")) == key
    # After a doubtful cut-out the other one, and the same one after a failure.
    icon, _ = bi.submit(db, lurker)
    for wanted in ("green", "magenta"):
        bi.run_icon_job(icon.id, FakeSource(flat(box=(150, 0, 250, 360))))
        db.expire_all()
        assert bi.NOTICES["cropped"] in icon.notice and icon.notice.endswith(bi.AGAIN_NOTICE)
        bi.submit(db, lurker, again=True)
        assert f"pure {wanted} (" in icon.prompt
        bi.run_icon_job(icon.id, FakeSource(error=SceneGenerationError("timeout")))
        db.expire_all()
        bi.submit(db, lurker, again=True)
        assert f"pure {wanted} (" in icon.prompt


# --- The guarded paid path ----------------------------------------------------------------------


def test_submit_never_pays_twice(db: Session, library: dict) -> None:
    subject = Subject(monster=library["murkfen-lurker"])
    off = get_settings().model_copy(update={"gemini_api_key": SecretStr("")})
    with pytest.raises(SceneGenerationError) as refused:
        bi.submit(db, subject, settings=off)
    assert refused.value.code == "not_configured"
    assert db.query(TokenIcon).count() == 0

    icon, created = bi.submit(db, subject, wording=Wording("mossy"))
    assert created and (icon.status, icon.note) == ("pending", "mossy")
    assert icon.prompt == bi.build_prompt(db, subject, Wording("mossy")).text
    assert bi.submit(db, subject, again=True) == (icon, False)  # on its way
    # Abandoned (the server restarted): never by itself, but the DM may ask again.
    icon.requested_at = utcnow() - timedelta(minutes=6)
    db.commit()
    assert bi.effective_status(icon) == "failed"
    assert bi.submit(db, subject)[1] is True

    bi.run_icon_job(icon.id, FakeSource())
    db.expire_all()
    assert icon.status == "done" and bi.has_picture(icon)
    assert bi.submit(db, subject) == (icon, False)
    assert bi.submit(db, subject, again=True)[1] is True
    assert bi.has_picture(icon)  # the old picture stays until the new one is there
    assert db.query(TokenIcon).count() == 1


def test_a_character_needs_something_to_look_like(db: Session, fight: Battle) -> None:
    zilvra = _character(db, "Zilvra")
    subject = Subject(character=zilvra)
    with pytest.raises(SceneGenerationError):
        bi.submit(db, subject)
    assert db.query(TokenIcon).count() == 0 and not bi.can_make(db, subject)
    db.add(CharacterVisual(character_id=zilvra.id, appearance="White hair."))
    db.commit()
    icon, created = bi.submit(db, subject, wording=Wording(appearance="White hair."))
    assert created and icon.appearance == icon.pose == ""  # his own words only
    assert bi.build_prompt(db, subject).text == icon.prompt


# --- The job ------------------------------------------------------------------------------------


def test_job_stores_the_picture_and_a_failure_keeps_it(db: Session, library: dict) -> None:
    subject = Subject(monster=library["murkfen-lurker"])
    icon, _ = bi.submit(db, subject)
    source = FakeSource()
    bi.run_icon_job(icon.id, source)
    bi.run_icon_job(icon.id, source)  # not pending any more: no second call
    assert len(source.prompts) == 1 and source.prompts[0].text == icon.prompt
    db.expire_all()
    assert (icon.status, icon.error, icon.model) == ("done", "", get_settings().token_icon_model)
    assert _format(icon.image) == ("WEBP", (bi.ICON_EDGE, bi.ICON_EDGE))
    assert (icon.shape, icon.notice) == ("disc", "")
    assert bi.submit(db, subject, again=True)[1]
    bi.run_icon_job(icon.id, FakeSource(flat()))
    db.expire_all()
    assert (icon.status, icon.shape, icon.notice) == ("done", "figure", "")
    sha = icon.image_sha256
    for failing, message in (
        (FakeSource(error=SceneGenerationError("blocked")), "Google refuses what"),
        (FakeSource(b"broken"), bi.PROCESSING_ERROR),
        (FakeSource(error=RuntimeError("boom")), bi.PROCESSING_ERROR),
        (None, "Google refused the request. HTTP 503"),  # `no_google`: the real client, offline
    ):
        assert bi.submit(db, subject, again=True)[1]
        bi.run_icon_job(icon.id, failing)
        db.expire_all()
        assert icon.status == "failed" and icon.error.startswith(message)
        assert icon.image_sha256 == sha and icon.image and icon.shape == "figure"


def test_a_refused_text_is_said_plainly_and_can_be_changed(
    db: Session, fight: Battle, dm: TestClient, fake_icon_job: FakeSource
) -> None:
    zilvra = tokens(db, fight)["Zilvra"]
    db.add(CharacterVisual(character_id=zilvra.character_id, appearance="White hair, red eyes."))
    db.commit()
    url = f"/mj/combat/{fight.id}/pions/{zilvra.id}"
    panel = dm.get(f"{url}/fiche", headers=PANEL).text
    assert (
        ">White hair, red eyes.</textarea>" in panel and f">{bi.DEFAULT_POSE}</textarea>" in panel
    )
    text_at = panel.index('id="battle-icon-text"')
    assert panel.count("<form", 0, text_at) == panel.count("</form>", 0, text_at)
    assert 'hx-include="#battle-icon-text"' in panel
    fake_icon_job.error = SceneGenerationError(
        "http_error", "HTTP 400 Request blocked due to prohibited content guidelines."
    )
    _post(dm, f"{url}/icone", apparence="White hair, red eyes.", pose="Holding a <lamp>.")
    panel = dm.get(f"{url}/fiche", headers=PANEL).text
    assert "Google refuses what the text describes, not the app." in panel
    assert "« Request blocked due to prohibited content guidelines. »" in panel
    assert "Try Again" in panel and "Holding a &lt;lamp&gt;." in panel
    assert len(fake_icon_job.prompts) == 1
    fake_icon_job.error = None
    _post(dm, f"{url}/icone", apparence="An elf.", pose="")
    assert len(fake_icon_job.prompts) == 2
    sent = fake_icon_job.prompts[1].text
    assert "Appearance: An elf.\n" in sent and bi.DEFAULT_POSE in sent and "red eyes" not in sent
    icon = db.scalars(select(TokenIcon)).one()
    assert (icon.appearance, icon.pose, icon.status) == ("An elf.", "", "done")


class SlowSource(FakeSource):
    """Something happens while the picture is being made."""

    def __init__(self, meanwhile: Callable[[], object]) -> None:
        super().__init__()
        self.meanwhile = meanwhile

    def generate(self, prompt: ScenePrompt) -> GeneratedImage:
        self.meanwhile()
        return super().generate(prompt)


def test_job_result_is_dropped_when_the_dm_did_something_else(db: Session, library: dict) -> None:
    subject = Subject(monster=library["murkfen-lurker"])

    def upload() -> None:
        bi.upload(db, subject, png((1, 2, 3)))
        db.commit()

    def remove() -> None:
        bi.remove(db, subject)
        db.commit()

    icon, _ = bi.submit(db, subject)
    bi.run_icon_job(icon.id, SlowSource(upload))
    db.expire_all()
    assert (icon.status, icon.model) == ("done", bi.UPLOAD_MODEL)
    bi.submit(db, subject, again=True)
    bi.run_icon_job(icon.id, SlowSource(remove))
    db.expire_all()
    assert db.query(TokenIcon).count() == 0


def test_job_request_uses_the_icon_model_and_a_square(
    db: Session, library: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    bodies: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(503)

    def offline(cls: type, settings: object) -> object:
        return cls(
            "key",
            model=settings.gemini_image_model,
            image_size=settings.scene_image_size,
            aspect_ratio=settings.scene_aspect_ratio,
            transport=httpx.MockTransport(answer),
        )

    monkeypatch.setattr(GeminiImageClient, "from_settings", classmethod(offline))
    icon, _ = bi.submit(db, Subject(monster=library["murkfen-lurker"]))
    bi.run_icon_job(icon.id)
    (body,) = bodies
    assert body["model"] == get_settings().token_icon_model != get_settings().gemini_image_model
    assert body["response_format"] == {"type": "image", "aspect_ratio": "1:1", "image_size": "1K"}


# --- One icon per kind --------------------------------------------------------------------------


def test_one_icon_for_every_copy_in_every_battle(
    db: Session, fight: Battle, library: dict, block: StatBlock, tmp_path: Path
) -> None:
    lurker = library["murkfen-lurker"]
    lurkers = _add(db, fight, lurker, 2)
    plain = enemies.add_plain(db, fight, 1).tokens[0]
    warden = enemies.add_monsters(db, fight, enemies.Creature(block, "Oda Fenn"), 1).tokens[0]
    db.commit()
    assert bi.icons_of(db, fight) == {}
    icon = _icon(db, Subject(monster=lurker))
    found = bi.icons_of(db, fight)
    assert set(found) == {token.id for token in lurkers}
    assert {ref.icon_id for ref in found.values()} == {icon.id}
    _icon(db, Subject(block=block), (5, 6, 7))
    _icon(db, Subject(character=_character(db, "Zilvra")), (8, 9, 7))
    zilvra = tokens(db, fight)["Zilvra"]
    assert set(bi.icons_of(db, fight)) == {lurkers[0].id, lurkers[1].id, warden.id, zilvra.id}

    assert bi.subject_of(db, plain) is None and bi.block_of(db, plain) is None
    enemies.attach(db, plain, enemies.Creature(lurker))
    db.commit()
    assert bi.icons_of(db, fight)[plain.id].icon_id == icon.id

    later = create_battle(db, fight.map, "Later", [])
    (copy,) = _add(db, later, lurker)
    assert bi.icons_of(db, later)[copy.id].icon_id == icon.id
    monsters.import_monsters(db, [_batch(tmp_path, "b02.json", {**LURKER, "size": "Huge"})])
    db.expire_all()
    assert lurker.size == "Huge"
    assert bi.icons_of(db, later)[copy.id].icon_id == icon.id


def test_an_npc_role_shares_its_block_icon(db: Session, fight: Battle, block: StatBlock) -> None:
    role = db.scalars(select(NpcRole)).one()
    creature = enemies.find_creature(db, role=role.key)
    assert creature is not None
    (token,) = enemies.add_monsters(db, fight, creature, 1).tokens
    db.commit()
    assert bi.subject_of(db, token) == Subject(block=block)


# --- The DM's routes ----------------------------------------------------------------------------


def test_make_an_icon_from_the_panel(
    db: Session, fight: Battle, dm: TestClient, library: dict, icon_jobs: list[int]
) -> None:
    first, second = _add(db, fight, library["murkfen-lurker"], 2)
    place(db, fight, {"Murkfen Lurker 1": (4, 4)})
    base = f"/mj/combat/{fight.id}"
    page = dm.get(f"{base}?pion={first.id}").text
    assert "Make Icon · about $0.07" in page
    assert "data-icon=" not in page.split('id="battle-sync"')[0]
    assert bare_numbers(page) == []
    # The text field belongs to no form: Enter in it can never pay.
    look = page.index('id="battle-icon-look"')
    assert page.rfind("<form", 0, look) < page.rfind("</form>", 0, look)

    url = f"{base}/pions/{first.id}/icone"
    asked = _post(dm, url, note="mossy")
    assert asked.status_code == 200 and "Icon requested." in asked.text
    assert "Generating the icon" in asked.text and "Make Icon" not in asked.text
    assert "already on its way" in _post(dm, url).text
    assert "already on its way" in _post(dm, f"{base}/pions/{second.id}/icone", encore="1").text
    icon = db.scalars(select(TokenIcon)).one()
    assert icon_jobs == [icon.id] and icon.note == "mossy"

    # Only the empty « pending » element polls, and it is swapped once.
    polls = _polls(asked.text)
    assert [poll["attrs"]["id"] for poll in polls] == ["battle-icon-pending"]
    assert polls[0]["inside"] == []
    poll = _poll_url(asked.text, "battle-icon-pending")
    sync = _poll_url(dm.get(base).text, "battle-sync")
    assert dm.get(poll, headers=HTMX).status_code == 204
    assert dm.get(sync, headers=HTMX).status_code == 204
    assert dm.get(f"/mj/combat/icones/{icon.id}").status_code == 404

    bi.run_icon_job(icon.id, FakeSource())
    ready = dm.get(poll, headers=HTMX)
    assert ready.status_code == 200 and ready.headers["HX-Trigger"] == "battle-sync"
    assert ready.text.count('id="battle-icon"') == 1 and "battle-panel__title" not in ready.text
    assert "Make Again · about $0.07" in ready.text and "every 3s" not in ready.text
    states = dm.get(sync, headers=HTMX)
    assert states.status_code == 200
    db.expire_all()
    address = f"/mj/combat/icones/{icon.id}?v={icon.image_sha256[:12]}"
    assert states.text.count(f'data-icon="{address}"') == 2
    board = dm.get(base).text  # one on the map, one in the strip, the roster's heading
    assert board.split('id="battle-sync"')[0].count(f'data-icon="{address}"') == 3

    picture = dm.get(address)
    assert picture.headers["content-type"] == "image/webp"
    assert picture.headers["cache-control"] == "private, max-age=31536000, immutable"
    again = dm.get(address, headers={"If-None-Match": picture.headers["etag"]})
    assert again.status_code == 304
    assert "already exists" in _post(dm, url).text and len(icon_jobs) == 1
    assert "Icon requested." in _post(dm, url, encore="1").text and len(icon_jobs) == 2


def test_a_failure_is_said_and_never_tried_again_alone(
    db: Session, fight: Battle, dm: TestClient, library: dict, fake_icon_job: FakeSource
) -> None:
    (token,) = _add(db, fight, library["murkfen-lurker"])
    url = f"/mj/combat/{fight.id}/pions/{token.id}"
    fake_icon_job.error = SceneGenerationError("blocked")
    _post(dm, f"{url}/icone")
    for _ in range(3):
        panel = dm.get(f"{url}/fiche", headers=PANEL).text
        assert "Google refuses what the text describes" in panel
        assert "Try Again · about $0.07" in panel
    assert len(fake_icon_job.prompts) == 1
    fake_icon_job.error = None
    _post(dm, f"{url}/icone")
    assert len(fake_icon_job.prompts) == 2
    assert "Make Again" in dm.get(f"{url}/fiche", headers=PANEL).text


def test_nothing_pays_without_the_button(
    db: Session, fight: Battle, dm: TestClient, library: dict, icon_jobs: list[int]
) -> None:
    base = f"/mj/combat/{fight.id}"
    _post(dm, f"{base}/ennemis", monstre="murkfen-lurker", nombre="2")
    _post(dm, f"{base}/ennemis", nombre="1", nom="Crate")
    crate = tokens(db, fight)["Crate"]
    assert 'id="battle-icon"' not in dm.get(f"{base}/pions/{crate.id}/fiche", headers=PANEL).text
    refused = _post(dm, f"{base}/pions/{crate.id}/icone")
    assert refused.status_code == 200 and "Attach a monster to this token first." in refused.text
    _post(dm, f"{base}/pions/{crate.id}/monstre", monstre="murkfen-lurker")
    zilvra = tokens(db, fight)["Zilvra"]
    panel = dm.get(f"{base}/pions/{zilvra.id}/fiche", headers=PANEL).text
    assert "Needs a portrait or an appearance text." in panel and "battle-icon-look" not in panel
    assert "Needs a portrait" in _post(dm, f"{base}/pions/{zilvra.id}/icone").text
    assert icon_jobs == [] and db.query(TokenIcon).count() == 0


def test_not_configured_still_offers_the_upload(
    db: Session,
    fight: Battle,
    dm: TestClient,
    library: dict,
    icon_jobs: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.scenes.scene_images.is_configured", lambda settings=None: False
    )
    (token,) = _add(db, fight, library["murkfen-lurker"])
    url = f"/mj/combat/{fight.id}/pions/{token.id}"
    panel = dm.get(f"{url}/fiche", headers=PANEL).text
    assert "Image generation is not configured." in panel and "Use my own picture" in panel
    assert re.search(r"disabled>Make Icon", panel)
    assert "not configured" in _post(dm, f"{url}/icone").text
    assert icon_jobs == [] and db.query(TokenIcon).count() == 0


def test_upload_and_remove(db: Session, fight: Battle, dm: TestClient, library: dict) -> None:
    (token,) = _add(db, fight, library["murkfen-lurker"])
    url = f"/mj/combat/{fight.id}/pions/{token.id}/icone"
    for data in (b"%PDF-1.4 no", b"", b"\x89PNG\r\n\x1a\nbroken"):
        refused = _post(dm, f"{url}/fichier", files={"fichier": ("x.png", data)})
        assert refused.status_code == 200 and "Use a JPEG, PNG or WebP picture." in refused.text
    assert "Use a JPEG" in _post(dm, f"{url}/fichier").text
    assert db.query(TokenIcon).count() == 0
    kept = _post(dm, f"{url}/fichier", files={"fichier": ("x.png", png(), "image/png")})
    assert "Your picture is the icon now." in kept.text
    assert db.scalars(select(TokenIcon)).one().model == "upload"
    assert "Icon removed" in _post(dm, f"{url}/supprimer").text
    db.expire_all()
    assert db.query(TokenIcon).count() == 0


def test_a_figure_on_the_board(
    db: Session, fight: Battle, dm: TestClient, client: TestClient, library: dict
) -> None:
    lurker = Subject(monster=library["murkfen-lurker"])
    (token, hidden) = _add(db, fight, library["murkfen-lurker"], 2)
    place(db, fight, {"Zilvra": (3, 3), token.label: (5, 5), hidden.label: (7, 5)})
    hidden.hidden = True
    db.commit()
    _icon(db, lurker)
    base = f"/mj/combat/{fight.id}"
    page = dm.get(f"{base}?pion={token.id}").text
    assert 'data-icon-shape="disc"' in page and 'data-icon-shape="figure"' not in page
    sync = _poll_url(page, "battle-sync")
    assert dm.get(sync, headers=HTMX).status_code == 204
    url = f"{base}/pions/{token.id}/icone/fichier"
    _post(dm, url, files={"fichier": ("x.png", flat(box=(150, 0, 250, 360)), "image/png")})
    states = dm.get(sync, headers=HTMX)
    assert states.status_code == 200 and states.text.count('data-icon-shape="figure"') == 2
    page = dm.get(f"{base}?pion={token.id}").text
    assert page.split('id="battle-sync"')[0].count('data-icon-shape="figure"') == 4
    assert 'class="battle-token__figure"' in page and bi.NOTICES["cropped"] in page
    assert "check the cut-out</summary>" in page and bi.AGAIN_NOTICE not in page  # an upload
    assert "<details open" not in page and bare_numbers(page) == []
    login(client, "alice")
    view = client.get("/joueur/combat/vue").text
    assert view.count('data-icon-shape="figure"') == 1  # the one she sees
    assert bi.NOTICES["cropped"] not in view and "Murkfen" not in view
    assert str(hidden.id) not in re.findall(r'data-battle-token="(\d+)"', view)


def test_the_dm_turns_and_mirrors_a_figure(
    db: Session, fight: Battle, dm: TestClient, other_client: TestClient, library: dict
) -> None:
    (token,) = _add(db, fight, library["murkfen-lurker"])
    place(db, fight, {"Zilvra": (3, 3), token.label: (5, 5)})
    url = f"/mj/combat/{fight.id}/pions/{token.id}"
    mirror = f"{url}/icone/miroir"
    no_figure = "There is no cut-out picture to mirror."
    assert no_figure in _post(dm, mirror).text
    icon = _icon(db, Subject(monster=library["murkfen-lurker"]))
    page = dm.get(f"{url}/fiche", headers=PANEL).text
    assert no_figure in _post(dm, mirror).text  # a disc has no side
    assert "data-token-turn" not in page and "Mirror the Picture" not in page

    picture = flat(box=(150, 60, 250, 360))
    _post(dm, f"{url}/icone/fichier", files={"fichier": ("x.png", picture, "image/png")})
    db.refresh(icon)
    before, old = icon.image_sha256, Image.open(io.BytesIO(icon.image)).convert("RGBA")
    token.size, token.trail = "huge", []
    movement.start_rounds(db, fight)
    icon.model = "file"
    db.commit()
    page = dm.get(f"{url}/fiche", headers=PANEL).text
    pressed = re.compile(r'data-turn="(\w+)"[^>]*aria-pressed="true"')
    assert ">Turn Left</button>" in page and "Mirror the Picture" in page
    assert pressed.findall(page) == ["auto"]
    login(other_client, "alice")
    phone = other_client.get("/joueur/combat").text
    poll = _poll_url(phone, "battle-view")
    assert other_client.get(poll, headers=HTMX).status_code == 204
    assert _post(dm, f"{url}/orientation", side="right").status_code == 204  # it faced Zilvra
    seen = other_client.get(poll, headers=HTMX)
    own = rf'data-battle-token="{token.id}"[^>]*data-side="(\w+)"'
    assert re.findall(own, phone) == ["left"] and re.findall(own, seen.text) == ["right"]
    assert "Turn" not in seen.text and "turned" not in seen.text and "miroir" not in seen.text
    # Turning belongs to the DM: the player's post is refused and nothing moves.
    headers = {"X-CSRF-Token": csrf_token(other_client, "/joueur")}
    refused = other_client.post(f"{url}/orientation", data={"side": "left"}, headers=headers)
    assert refused.status_code == 404
    db.refresh(token)
    assert token.turned == "right" and token.trail == []
    assert pressed.findall(dm.get(f"{url}/fiche", headers=PANEL).text) == ["right"]

    assert "Picture mirrored" in _post(dm, mirror).text
    db.refresh(icon)
    new = Image.open(io.BytesIO(icon.image)).convert("RGBA")
    assert icon.image_sha256 != before and (icon.shape, icon.status) == ("figure", "done")
    assert icon.model == "upload"  # a load from files keeps the DM's choice
    assert new.size == old.size
    apart = ImageChops.difference(ImageOps.mirror(old).getchannel("A"), new.getchannel("A"))
    assert ImageStat.Stat(apart).mean[0] < 2


def test_a_picture_carries_no_letter() -> None:
    """The letter is drawn by CSS: one rule takes it off every token that has a picture."""
    css = Path("app/static/css/battle.css").read_text(encoding="utf-8")
    rule = re.search(r"\.battle-token\[data-icon\]\[data-mark\]::before \{([^}]*)\}", css)
    assert rule and rule.group(1).split() == ["content:", "none;"]
    assert not re.search(r'data-icon-shape="figure"\][^,{]*::before \{[^}]*content: attr', css)


# --- Pictures from files -------------------------------------------------------------------------


def test_load_pictures_from_files(
    db: Session, fight: Battle, block: StatBlock, library: dict, tmp_path: Path
) -> None:
    (tmp_path / "a.png").write_bytes(flat())
    (tmp_path / "a.prompt.txt").write_text("the words\n", encoding="utf-8")
    (tmp_path / "b.png").write_bytes(png())
    (tmp_path / "icons.toml").write_text(
        f"""
        icon = [
          {{ file = "a.png", monster = "murkfen-lurker" }},
          {{ file = "a.png", character = "Zilvra" }},
          {{ file = "b.png", stat_block = "{block.key}" }},
          {{ file = "a.png", character = "Zilvrra" }},
          {{ file = "c.png", character = "Khaetar" }},
          {{ file = "../a.png", character = "Khaetar" }},
          {{ file = "a.png", character = "Khaetar", monster = "murkfen-lurker" }},
          {{ file = "a.png", npc = "x" }},
        ]
        """,
        encoding="utf-8",
    )

    def load(**options: bool) -> list[str]:
        return [line.status for line in load_icons(db, tmp_path, **options)]

    lines = load_icons(db, tmp_path)
    assert [line.status for line in lines] == ["created"] * 3 + ["failed"] * 5
    assert "did you mean 'Zilvra'" in lines[3].detail
    icon = bi.icon_of(db, Subject(monster=library["murkfen-lurker"]))
    assert icon is not None
    assert (icon.shape, icon.model, icon.prompt) == ("figure", "file", "the words")
    assert (icon.status, icon.notice) == ("done", "")
    assert load()[:3] == ["unchanged"] * 3
    # A newer file replaces it; a figure the DM made in the app since does not go by itself.
    (tmp_path / "a.png").write_bytes(flat(ink="#111111"))
    assert load()[:3] == ["updated", "updated", "unchanged"]
    bi.upload(db, Subject(monster=library["murkfen-lurker"]), flat(ink="#774411"))
    db.commit()
    assert load()[:3] == ["kept", "unchanged", "unchanged"]
    assert load(replace=True)[0] == "updated"
    for broken in ("icon = 3", "nonsense", "[[other]]"):
        (tmp_path / "icons.toml").write_text(broken, encoding="utf-8")
        with pytest.raises(IconImportError):
            load_icons(db, tmp_path)


def test_icon_routes_are_the_dms(
    db: Session,
    fight: Battle,
    client: TestClient,
    other_client: TestClient,
    library: dict,
    icon_jobs: list[int],
) -> None:
    (token,) = _add(db, fight, library["murkfen-lurker"])
    place(db, fight, {"Zilvra": (3, 3), "Murkfen Lurker 1": (5, 5)})
    icon = _icon(db, Subject(monster=library["murkfen-lurker"]))
    url = f"/mj/combat/{fight.id}/pions/{token.id}"
    login(client, "alice")
    headers = {"X-CSRF-Token": csrf_token(client, "/joueur")}
    outside = {"X-CSRF-Token": csrf_token(other_client, "/connexion/mj")}
    for path in (f"/mj/combat/icones/{icon.id}", f"{url}/icone"):
        assert client.get(path).status_code == 404
        assert other_client.get(path, follow_redirects=False).status_code == 303
    for path in (
        f"{url}/icone",
        f"{url}/icone/fichier",
        f"{url}/icone/supprimer",
        f"{url}/icone/miroir",
        f"{url}/cacher",
    ):
        data = {"valeur": "1", "encore": "1"}
        assert client.post(path, data=data, headers=headers).status_code == 404
        answer = other_client.post(path, data=data, headers=outside, follow_redirects=False)
        assert answer.status_code == 303
    player_url = f"/joueur/combat/icones/{token.id}"
    assert other_client.get(player_url, follow_redirects=False).status_code == 303
    db.expire_all()
    assert icon_jobs == [] and not token.hidden and db.query(TokenIcon).count() == 1


# --- What players receive -----------------------------------------------------------------------


def test_players_get_the_picture_never_the_name(
    db: Session, fight: Battle, client: TestClient, other_client: TestClient, library: dict
) -> None:
    lurker = library["murkfen-lurker"]
    near, far = _add(db, fight, lurker, 2)
    (mites,) = _add(db, fight, library["swarm-of-pebble-mites"])
    cells = {"Zilvra": (3, 3), "Khaetar": (30, 22), near.label: (5, 5), far.label: (29, 21)}
    place(db, fight, {**cells, mites.label: (6, 3)})
    assert fight.map is not None
    wall = f"v 16 0-{fight.map.rows - 1}"
    fight.map.obstacles = {"grid": ["." * fight.map.cols] * fight.map.rows, "walls": [wall]}
    elsewhere = create_battle(db, fight.map, "Elsewhere", [])
    (other,) = _add(db, elsewhere, lurker)
    elsewhere.ended_at = utcnow()
    db.commit()
    login(client, "alice")
    login(other_client, "bob")
    page = client.get("/joueur/combat").text
    assert "data-icon" not in page
    poll = _poll_url(page, "battle-view")
    assert client.get(poll, headers=HTMX).status_code == 204

    db.add(TokenIcon(id=777, monster_id=lurker.id))
    db.commit()
    assert client.get(poll, headers=HTMX).status_code == 204  # asked for: nothing to see yet
    assert client.get(f"/joueur/combat/icones/{near.id}").status_code == 404
    icon = _icon(db, Subject(monster=lurker))
    view = client.get(poll, headers=HTMX)
    assert view.status_code == 200
    address = f"/joueur/combat/icones/{near.id}?v={icon.image_sha256[:12]}"
    assert ICON_URL.findall(view.text) == [address]
    main = client.get("/joueur/combat").text.split("<main", 1)[1]
    secrets = ("Murkfen", "murkfen", "Pebble", "777", 'data-mark="A1"', "/mj/", "battle-icon")
    for body in (view.text, main):
        assert not [word for word in secrets if word in body]

    picture = client.get(address)
    assert picture.status_code == 200 and _format(picture.content)[0] == "WEBP"
    assert picture.headers["cache-control"].startswith("private")
    assert "content-disposition" not in picture.headers
    assert "urkfen" not in str(picture.headers) and b"urkfen" not in picture.content
    # Out of view, without picture, of another battle, unknown: the same 404.
    missing = [client.get(f"/joueur/combat/icones/{n}") for n in (far.id, mites.id, other.id, 9**7)]
    assert {answer.status_code for answer in missing} == {404}
    assert other_client.get(f"/joueur/combat/icones/{near.id}").status_code == 404
    assert other_client.get(f"/joueur/combat/icones/{far.id}").status_code == 200
    etag = {"If-None-Match": picture.headers["etag"]}
    assert client.get(address, headers=etag).status_code == 304
    assert client.get(f"/joueur/combat/icones/{far.id}", headers=etag).status_code == 404


def _step(client: TestClient, db: Session, fight: Battle, col: int) -> str:
    """Zilvra goes to that column of her row: the toast of the answer (empty = moved)."""
    view = client.get("/joueur/combat/vue").text
    vision = re.search(r'data-vision="([^"]+)"', view)
    assert vision is not None
    own = tokens(db, fight)["Zilvra"]
    db.refresh(own)
    answer = client.post(
        "/joueur/combat/deplacement",
        data={
            "col": str(col),
            "row": str(own.row),
            "de_col": str(own.col),
            "de_row": str(own.row),
            "vision": vision.group(1),
        },
        headers={"X-CSRF-Token": csrf_token(client, "/joueur")},
    )
    assert answer.status_code == 200
    return answer.headers.get("HX-Trigger", "")


def test_a_hidden_token_leaves_no_trace(
    db: Session, fight: Battle, client: TestClient, library: dict
) -> None:
    (seen,) = _add(db, fight, library["swarm-of-pebble-mites"])
    place(db, fight, {"Zilvra": (3, 3), seen.label: (6, 3)})
    icon = _icon(db, Subject(monster=library["murkfen-lurker"]))
    zilvra = tokens(db, fight)["Zilvra"]
    zilvra.speed_override = 30
    db.commit()
    login(client, "alice")
    before = client.get("/joueur/combat/vue").text
    (hidden,) = _add(db, fight, library["murkfen-lurker"], hidden=True)
    place(db, fight, {hidden.label: (4, 3)})
    assert hidden.hidden and hidden.placed
    assert client.get("/joueur/combat/vue").text == before  # poll key included
    assert client.get(_poll_url(before, "battle-view"), headers=HTMX).status_code == 204
    url = f"/joueur/combat/icones/{hidden.id}"
    assert client.get(url).status_code == 404
    etag = {"If-None-Match": f'"{icon.image_sha256}"'}
    assert client.get(url, headers=etag).status_code == 404

    assert "occupied" in _step(client, db, fight, 6)  # the one she sees
    assert _step(client, db, fight, 4) == ""  # the hidden one does not refuse
    db.expire_all()
    assert (zilvra.col, zilvra.row) == (4, 3)
    message = enemies.set_hidden(hidden, False)
    db.commit()
    assert message.endswith("It shares a square with Zilvra: move one of them.")
    after = client.get("/joueur/combat/vue").text
    assert f'data-battle-token="{hidden.id}"' in after and "Murkfen" not in after
    assert client.get(url).status_code == 200
    vision = re.search(r'data-vision="([^"]+)"', after)
    assert vision is not None
    with pytest.raises(MoveError) as refused:  # visible again: it blocks (two squares a side)
        movement.player_move(
            db,
            zilvra.character.player,
            col=5,
            row=4,
            vision=vision.group(1),
            from_col=4,
            from_row=3,
            double=False,
        )
    assert refused.value.code == "occupied"


# --- Hidden tokens on the DM's board ------------------------------------------------------------


def test_add_hidden_then_reveal(db: Session, fight: Battle, dm: TestClient, library: dict) -> None:
    base = f"/mj/combat/{fight.id}"
    picker = dm.get(base).text
    box = re.search(r'<input type="checkbox" id="battle-add-hidden"[^>]*>', picker)
    assert box is not None and 'name="cache"' in box.group(0) and "checked" not in box.group(0)
    results = {**HTMX, "HX-Target": "battle-adder-results"}
    for page in (picker, dm.get(f"{base}/ennemis?q=murk", headers=results).text):
        forms = [form for form in re.findall(r"<form[^>]*>", page) if f"{base}/ennemis" in form]
        assert forms and all('hx-include="#battle-add-hidden"' in form for form in forms)

    added = _post(dm, f"{base}/ennemis", monstre="murkfen-lurker", nombre="2", cache="1")
    assert "as type A (hidden)." in added.text
    assert "(hidden)" in _post(dm, f"{base}/ennemis", nombre="1", nom="Crate", cache="1").text
    prepared = monsters.create_encounter(db, "Ambush")
    monsters.add_monsters(db, prepared, library["swarm-of-pebble-mites"], 1)
    db.commit()
    said = _post(dm, f"{base}/ennemis/rencontre", rencontre=str(prepared.id), cache="1").text
    assert "enemies from Ambush (hidden)." in said
    plain = _post(dm, f"{base}/ennemis", nombre="1", nom="Barrel").text
    assert "Added 1 × Barrel as type D." in plain
    found = tokens(db, fight)
    names = {"Murkfen Lurker 1", "Murkfen Lurker 2", "Crate", "Swarm of Pebble Mites 1"}
    assert {label for label, token in found.items() if token.hidden} == names & set(found) | {
        label for label in found if label.startswith("Swarm")
    }

    page = dm.get(base).text
    sync = _poll_url(page, "battle-sync")
    roster = page.split('id="battle-roster"')[1].split("</section>")[0]
    assert roster.count("Hidden</span>") == 4
    strip = page.split('id="battle-strip"')[1].split("<img")[0]
    assert strip.count("data-hidden") == 4 and 'aria-label="Crate (hidden)"' in strip
    assert page.split('id="battle-sync"')[1].count("data-hidden") == 4

    token = found["Murkfen Lurker 1"]
    panel = dm.get(f"{base}/pions/{token.id}/fiche", headers=PANEL).text
    assert "Reveal to Players" in panel and "Hide from Players" not in panel
    shown = _post(dm, f"{base}/pions/{token.id}/cacher", valeur="0").text
    assert "Murkfen Lurker 1 is revealed to players." in shown and "Hide from Players" in shown
    assert dm.get(sync, headers=HTMX).status_code == 200
    back = _post(dm, f"{base}/pions/{token.id}/cacher", valeur="1").text
    assert "is hidden from players." in back
    db.expire_all()
    enemies.reset(db, fight)
    db.commit()
    assert token.hidden  # « Reset the Map » reveals nobody
    zilvra = found["Zilvra"]
    assert _post(dm, f"{base}/pions/{zilvra.id}/cacher", valeur="1").status_code == 404
    db.expire_all()
    assert not zilvra.hidden


# --- Migration ----------------------------------------------------------------------------------


def test_migration_keeps_old_tokens_visible(db: Session, fight: Battle) -> None:
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    count = len(fight.tokens)
    _icon(db, Subject(character=_character(db, "Zilvra")))
    db.execute(text("UPDATE battle_maps SET generated = true, grid_overlay = true"))
    db.commit()
    command.downgrade(config, "0059")  # 0060: the pictures made before are round portraits
    columns = "SELECT column_name FROM information_schema.columns WHERE table_name = 'token_icons'"
    old = set(db.scalars(text(columns)))
    db.rollback()
    command.upgrade(config, "head")
    assert not old & {"shape", "notice", "appearance", "pose"}
    row = db.execute(text("SELECT shape, notice, appearance, pose FROM token_icons")).one()
    assert tuple(row) == ("disc", "", "", "")
    assert list(db.scalars(text("SELECT grid_overlay FROM battle_maps"))) == [False]
    db.rollback()
    command.downgrade(config, "0057")
    try:
        assert db.scalar(text("SELECT to_regclass('token_icons')")) is None
        db.rollback()
    finally:
        command.upgrade(config, "head")
    rows = db.execute(text("SELECT hidden FROM battle_tokens")).scalars().all()
    assert list(rows) == [False] * count
    character = db.scalar(select(Character.id).limit(1))
    for values in ("(status) VALUES ('done')", f"(character_id, status) VALUES ({character}, 'x')"):
        with pytest.raises(IntegrityError, match="ck_token_icons"):
            db.execute(text(f"INSERT INTO token_icons {values}"))
        db.rollback()
