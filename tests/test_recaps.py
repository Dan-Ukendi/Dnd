"""Session Recaps: import, access, leaks, links, portraits, presentation, DM edits, images.

Invented texts only (no DM secret is copied here)."""

import io
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import (
    Character,
    CharacterRelation,
    MediaRole,
    Npc,
    Place,
    RecapLine,
    RecapMoment,
    Role,
    SceneImage,
    SceneSettings,
    SessionRecap,
    User,
    WaArticle,
)
from app.services import recaps
from app.services import scene_images as si
from app.services.media import attach_media
from app.services.recap_import import (
    SessionFileError,
    import_sessions,
    load_session_file,
)
from tests.factories import bare_numbers, csrf_token, login, make_article, make_character, make_user

GM_SUMMARY = "Hidden-summary-note-alpha"
GM_MOMENT = "Hidden-moment-note-beta"
GM_LINE = "Hidden-loot-line-gamma"
GM_THREAD = "Hidden-thread-delta"

SESSION = f"""
number = 7
title = "Session 7 : the test road"
report = "Session 7 report"
places = "The Tavern"
summary = "The party walks the test road."
gm_notes = "{GM_SUMMARY}"

[[participants]]
character = "Zed Test"
label = "Zed"

[[participants]]
character = "Kai Test"

[[moments]]
title = "At the tavern"
place = "The Tavern"
place_key = "tavern"
text = "A quiet evening."
people = [
  {{ character = "Zed Test", label = "Zed" }},
  {{ character = "Kai Test" }},
  {{ npc = "linked-npc" }},
  {{ npc = "hidden-npc" }},
  {{ article = "Shared Person" }},
  {{ article = "Secret Person" }},
  {{ name = "A stranger" }},
]

[[moments]]
title = "In the cellar"
place = "The Cellar"
place_key = "cellar"
text = "Dust and barrels."
gm_note = "{GM_MOMENT}"
people = [{{ character = "Kai Test" }}]

[[loot]]
text = "Ten silver coins."

[[loot]]
text = "{GM_LINE}"
gm_only = true

[[threads]]
text = "The road is blocked."
resolved = true
resolved_note = "Session 8"

[[threads]]
text = "Who sent the stranger?"

[[threads]]
text = "{GM_THREAD}"
gm_only = true

[[encounters]]
text = "A stranger at the bar."
"""


@dataclass
class World:
    dm: User
    zed_player: User
    kai_player: User
    outsider: User
    zed: Character
    kai: Character
    shared: WaArticle
    secret: WaArticle
    report: WaArticle
    linked: Npc
    hidden: Npc


def png(size: tuple[int, int] = (64, 48), color: tuple[int, int, int] = (90, 20, 20)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def world(db: Session) -> World:
    dm = make_user(db, "maitre", Role.DM)
    zed_player = make_user(db, "zed")
    kai_player = make_user(db, "kai")
    outsider = make_user(db, "outsider")
    shared = make_article(db, "Shared Person")
    secret = make_article(db, "Secret Person")
    report = make_article(db, "Session 7 report", template_type="report")
    zed_main = make_article(db, "Zed Article")
    zed = make_character(db, "Zed Test", zed_player, zed_main, extras=[shared, report])
    kai = make_character(db, "Kai Test", kai_player)
    make_character(db, "Out Test", outsider)
    db.add(
        Place(
            key="tavern",
            name="The Tavern",
            kind="lieu",
            visibility="joueurs",
            wa_article_id=shared.wa_id,
        )
    )
    db.add(Place(key="cellar", name="The Cellar", kind="piece", visibility="mj"))
    linked = Npc(key="linked-npc", name="Linked Npc", visibility="mj")
    hidden = Npc(key="hidden-npc", name="Hidden Npc", visibility="mj")
    db.add_all([linked, hidden])
    db.flush()
    db.add(
        CharacterRelation(
            character_id=zed.id, category="allies", name="Linked Npc", npc_id=linked.id, position=1
        )
    )
    db.commit()
    attach_media(db, character=zed, role=MediaRole.PORTRAIT, data=png(), filename="zed.png")
    attach_media(db, character=kai, role=MediaRole.PORTRAIT, data=png(), filename="kai.png")
    attach_media(db, article=secret, role=MediaRole.PORTRAIT, data=png(), filename="s.png")
    attach_media(db, article=shared, role=MediaRole.PORTRAIT, data=png(), filename="p.png")
    return World(
        dm, zed_player, kai_player, outsider, zed, kai, shared, secret, report, linked, hidden
    )


def _file(tmp_path: Path, text: str = SESSION, name: str = "session-7.toml") -> Path:
    folder = tmp_path / "sessions"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


def _import(db: Session, tmp_path: Path, text: str = SESSION, **kwargs: bool) -> list:
    return import_sessions(db, [load_session_file(_file(tmp_path, text))], **kwargs)


def _recap(db: Session) -> SessionRecap:
    db.expire_all()
    return db.scalar(select(SessionRecap).where(SessionRecap.number == 7))


def _reveal(db: Session) -> None:
    recap = _recap(db)
    recap.visibility = "joueurs"
    db.commit()


def _post(client: TestClient, path: str, data: dict | None = None, files: dict | None = None):
    token = csrf_token(client, "/mj/aventure/sessions")
    return client.post(
        path, data={**(data or {}), "csrf_token": token}, files=files, follow_redirects=False
    )


# --- 1. Import ---------------------------------------------------------------------------------


def test_import_creates_then_is_unchanged_and_dry_run_writes_nothing(
    db: Session, world: World, tmp_path: Path
) -> None:
    lines = _import(db, tmp_path, dry_run=True)
    assert [line.status for line in lines] == ["created"]
    assert db.scalar(select(func.count(SessionRecap.id))) == 0
    assert [line.status for line in _import(db, tmp_path)] == ["created"]
    recap = _recap(db)
    assert recap.visibility == "mj" and recap.wa_article_id == world.report.wa_id
    assert [moment.title for moment in recap.moments] == ["At the tavern", "In the cellar"]
    assert len(recap.moments[0].people) == 7
    assert [line.status for line in _import(db, tmp_path)] == ["unchanged"]


def test_unknown_references_are_listed_in_one_error_and_nothing_is_written(
    db: Session, world: World, tmp_path: Path
) -> None:
    text = (
        SESSION.replace('place_key = "tavern"', 'place_key = "nowhere"')
        .replace('npc = "hidden-npc"', 'npc = "nobody"')
        .replace('{ character = "Kai Test" }', '{ character = "Ghost" }')
        .replace('article = "Secret Person"', 'article = "No Such Page"')
    )
    document = load_session_file(_file(tmp_path, text))
    with pytest.raises(SessionFileError) as error:
        import_sessions(db, [document])
    message = str(error.value)
    for name in ("nowhere", "nobody", "Ghost", "No Such Page"):
        assert name in message
    assert db.scalar(select(func.count(SessionRecap.id))) == 0


def test_unknown_key_fails(tmp_path: Path) -> None:
    with pytest.raises(SessionFileError, match="unknown key"):
        load_session_file(_file(tmp_path, SESSION + '\nmood = "dark"\n'))


def test_reimport_keeps_visibility_and_images_and_skips_an_edited_recap(
    db: Session, world: World, tmp_path: Path
) -> None:
    _import(db, tmp_path)
    recap = _recap(db)
    recap.visibility = "joueurs"
    recaps.attach_image(db, recap.moments[0], png((300, 200)))
    db.expire_all()
    recap = _recap(db)
    recap.edited_at = None
    db.commit()
    changed = SESSION.replace("A quiet evening.", "A loud evening.")
    assert [line.status for line in _import(db, tmp_path, changed)] == ["updated"]
    recap = _recap(db)
    assert recap.visibility == "joueurs"
    assert recap.moments[0].text == "A loud evening." and recap.moments[0].has_image
    recaps.update_line(db, recap.lines[0], text="Edited", gm_only=False, resolved=False, note="")
    assert [line.status for line in _import(db, tmp_path)] == ["skipped"]
    assert _recap(db).moments[0].text == "A loud evening."
    assert [line.status for line in _import(db, tmp_path, replace=True)] == ["updated"]
    assert _recap(db).moments[0].text == "A quiet evening."


def test_cli_exit_codes(db: Session, world: World, tmp_path: Path) -> None:
    path = _file(tmp_path)
    assert cli_main(["import-sessions", str(path.parent), "--dry-run"]) == 0
    assert cli_main(["import-sessions", str(path.parent)]) == 0
    assert cli_main(["import-sessions", str(path.parent)]) == 0
    _file(tmp_path, SESSION.replace('npc = "linked-npc"', 'npc = "nobody"'))
    assert cli_main(["import-sessions", str(path.parent)]) == 1
    assert cli_main(["import-sessions", str(tmp_path / "empty")]) == 1


# --- 2. Every route: visitors and players refused -----------------------------------------------


def _routes(moment_id: int, line_id: int) -> list[tuple[str, str, dict]]:
    base = "/mj/aventure/sessions/7"
    return [
        ("GET", "/mj/aventure/sessions", {}),
        ("POST", "/mj/aventure/sessions", {"numero": "9", "titre": "Nine"}),
        ("GET", base, {}),
        ("POST", base, {"titre": "Changed"}),
        ("POST", f"{base}/visibilite", {"valeur": "joueurs"}),
        ("GET", f"{base}/display", {}),
        ("POST", f"{base}/moments", {}),
        ("GET", f"{base}/moments/{moment_id}", {}),
        ("POST", f"{base}/moments/{moment_id}", {"titre": "Changed"}),
        ("POST", f"{base}/moments/{moment_id}/deplacer", {"sens": "bas"}),
        ("POST", f"{base}/moments/{moment_id}/image", {"scene": "1"}),
        ("POST", f"{base}/moments/{moment_id}/image/supprimer", {}),
        ("GET", f"{base}/moments/{moment_id}/image", {}),
        ("GET", f"{base}/moments/{moment_id}/vignette", {}),
        ("POST", f"{base}/lignes", {"genre": "loot", "texte": "More"}),
        ("POST", f"{base}/lignes/{line_id}", {"texte": "Changed"}),
        ("POST", f"{base}/lignes/{line_id}/supprimer", {}),
        # The recap played on the TV Display (Scene Images' /mj/display)
        ("POST", "/mj/display/recap", {"numero": "7", "ecran": "2"}),
        ("POST", "/mj/display/recap/suivant", {}),
        ("POST", "/mj/display/recap/precedent", {}),
        ("POST", "/mj/display/recap/arreter", {}),
        ("POST", f"{base}/moments/{moment_id}/supprimer", {}),
        ("POST", f"{base}/supprimer", {}),
    ]


def test_visitors_and_players_are_refused_on_every_dm_route(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    recap = _recap(db)
    recaps.attach_image(db, recap.moments[0], png())
    recap = _recap(db)
    edited = recap.edited_at
    routes = _routes(recap.moments[0].id, recap.lines[0].id)
    token = csrf_token(client, "/connexion/mj")
    for method, path, data in routes:
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 303, (method, path)
        assert response.headers["location"].startswith("/connexion"), (method, path)
    login(client, "zed")
    token = csrf_token(client, "/joueur/profil")
    for method, path, data in routes:
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 404, (method, path)
    recap = _recap(db)
    assert recap is not None and recap.visibility == "mj" and recap.edited_at == edited
    assert len(recap.moments) == 2 and recap.moments[0].has_image and len(recap.lines) == 6
    assert db.scalar(select(func.count(SessionRecap.id))) == 1
    settings = db.get(SceneSettings, 1)
    assert settings is None or settings.display_recap_id is None


def test_dm_gets_every_page(db: Session, world: World, tmp_path: Path, client: TestClient) -> None:
    _import(db, tmp_path)
    recap = _recap(db)
    recaps.attach_image(db, recap.moments[0], png())
    recap = _recap(db)
    moment = recap.moments[0]
    login(client, "maitre")
    base = "/mj/aventure/sessions/7"
    for path in (
        "/mj/aventure/sessions",
        base,
        f"{base}/display",
        f"{base}/moments/{moment.id}",
        f"{base}/moments/{moment.id}/image",
        f"{base}/moments/{moment.id}/vignette",
        "/mj/articles?section=aventure",
        f"/mj/articles/{world.report.wa_id}",
    ):
        assert client.get(path).status_code == 200, path
    assert client.get(f"{base}/moments/{recap.moments[1].id}/image").status_code == 404
    assert client.get("/mj/aventure/sessions/99").status_code == 404
    assert client.get(f"{base}/moments/99999").status_code == 404
    bad = _post(client, f"{base}/visibilite", {"valeur": "everyone"})
    assert bad.status_code == 400
    assert _post(client, f"{base}/lignes", {"genre": "gossip", "texte": "x"}).status_code == 400


# --- 3. Visibility ------------------------------------------------------------------------------


PLAYER_URLS = ("", "/display")


def test_a_hidden_recap_is_404_for_every_player(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    recap = _recap(db)
    recaps.attach_image(db, recap.moments[0], png())
    moment_id = _recap(db).moments[0].id
    login(client, "zed")
    for suffix in (*PLAYER_URLS, f"/moments/{moment_id}/image", f"/moments/{moment_id}/vignette"):
        assert client.get(f"/joueur/aventure/sessions/7{suffix}").status_code == 404, suffix
    shelf = client.get("/joueur/articles?section=aventure").text
    assert "/joueur/aventure/sessions/7" not in shelf


def test_a_revealed_recap_opens_for_the_present_characters_players_only(
    db: Session, world: World, tmp_path: Path, client: TestClient, other_client: TestClient
) -> None:
    _import(db, tmp_path)
    recap = _recap(db)
    recaps.attach_image(db, recap.moments[0], png())
    _reveal(db)
    moment_id = _recap(db).moments[0].id
    login(client, "zed")
    for suffix in (*PLAYER_URLS, f"/moments/{moment_id}/image", f"/moments/{moment_id}/vignette"):
        assert client.get(f"/joueur/aventure/sessions/7{suffix}").status_code == 200, suffix
    # Episodes release 1: the recap pages still answer, but the shelf no longer links them.
    assert "/joueur/aventure/sessions/7" not in client.get("/joueur/articles?section=aventure").text
    login(other_client, "outsider")
    for suffix in (*PLAYER_URLS, f"/moments/{moment_id}/image"):
        assert other_client.get(f"/joueur/aventure/sessions/7{suffix}").status_code == 404
    assert (
        "/joueur/aventure/sessions/7"
        not in other_client.get("/joueur/articles?section=aventure").text
    )
    world.kai_player.is_active = False
    db.commit()
    assert not recaps.can_open(_recap(db), db.get(User, world.kai_player.id))


def test_an_image_of_another_recap_is_404(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    _reveal(db)
    other = recaps.create_recap(db, 8, "Other")
    moment = recaps.add_moment(db, other)
    recaps.attach_image(db, moment, png())
    login(client, "zed")
    assert client.get(f"/joueur/aventure/sessions/7/moments/{moment.id}/image").status_code == 404


# --- 4. Leaks -----------------------------------------------------------------------------------


def test_dm_notes_never_reach_a_player(
    db: Session, world: World, tmp_path: Path, client: TestClient, other_client: TestClient
) -> None:
    _import(db, tmp_path)
    _reveal(db)
    login(client, "zed")
    pages = "".join(
        client.get(f"/joueur/aventure/sessions/7{suffix}").text for suffix in PLAYER_URLS
    )
    for secret in (GM_SUMMARY, GM_MOMENT, GM_LINE, GM_THREAD):
        assert secret not in pages
    for marker in ("DM Note", "data-recap-note", "DM Only", "/mj/"):
        assert marker not in pages, marker
    login(other_client, "maitre")
    dm_pages = "".join(
        other_client.get(f"/mj/aventure/sessions/7{suffix}").text for suffix in PLAYER_URLS
    )
    for secret in (GM_SUMMARY, GM_MOMENT, GM_LINE, GM_THREAD, "data-recap-note", "DM Note"):
        assert secret in dm_pages


def test_the_view_drops_dm_texts_for_a_player(db: Session, world: World, tmp_path: Path) -> None:
    _import(db, tmp_path)
    view = recaps.build_recap(db, _recap(db), world.zed_player)
    assert str(view.gm_notes) == "" and view.gm_notes_raw == "" and view.summary_raw == ""
    assert all(str(moment.gm_note) == "" for moment in view.moments)
    assert not any(line.gm_only for line in view.loot + view.threads)
    assert all(line.raw == "" for line in view.loot + view.threads + view.encounters)


# --- 5 and 6. Links and portraits ---------------------------------------------------------------


def _slide(page: str, title: str) -> str:
    start = page.rindex("<section", 0, page.index(title))
    return page[start : page.index("</section>", start)]


def test_links_follow_what_the_player_may_read(
    db: Session, world: World, tmp_path: Path, client: TestClient, other_client: TestClient
) -> None:
    _import(db, tmp_path)
    _reveal(db)
    login(client, "zed")
    page = client.get("/joueur/aventure/sessions/7/display").text
    first = _slide(page, "At the tavern")
    assert 'href="/joueur/lieux/tavern"' in first
    assert 'href="/joueur/pnj/linked-npc"' in first
    assert f'href="/joueur/articles/{world.shared.wa_id}"' in first
    assert 'href="/joueur/profil"' in first
    assert "/joueur/pnj/hidden-npc" not in page
    assert world.secret.wa_id not in page
    assert "Hidden Npc" in first and "Secret Person" in first and "A stranger" in first
    second = _slide(page, "In the cellar")
    assert "The Cellar" in second and "/lieux/cellar" not in second
    login(other_client, "maitre")
    dm_page = other_client.get("/mj/aventure/sessions/7/display").text
    for href in (
        "/mj/lieux/tavern",
        "/mj/lieux/cellar",
        "/mj/pnj/hidden-npc",
        f"/mj/articles/{world.secret.wa_id}",
        f"/mj/personnages/{world.kai.id}",
    ):
        assert f'href="{href}"' in dm_page, href


def test_a_player_only_gets_portraits_he_may_load(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    _reveal(db)
    login(client, "zed")
    page = client.get("/joueur/aventure/sessions/7/display").text
    portraits = set(re.findall(r'src="(/media/[^"]+)"', page))
    assert len(portraits) == 2  # his own character and the shared person
    for url in portraits:
        assert client.get(url).status_code == 200, url
    db.expire_all()
    secret_asset = db.get(WaArticle, world.secret.wa_id).media[0].id
    kai_asset = db.get(Character, world.kai.id).portrait.id
    assert f"/media/{secret_asset}/" not in page and f"/media/{kai_asset}/" not in page
    assert "recap-person__initial" in page


# --- 7 and 11. Presentation markup --------------------------------------------------------------


def test_presentation_markup(db: Session, world: World, tmp_path: Path, client: TestClient) -> None:
    _import(db, tmp_path)
    recap = _recap(db)
    recaps.attach_image(db, recap.moments[1], png((320, 200)))
    login(client, "maitre")
    page = client.get("/mj/aventure/sessions/7/display").text
    assert page.count("data-recap-slide") == 3
    assert page.count("data-recap-slide aria-label") == 3
    assert len(re.findall(r"data-recap-slide[^>]*hidden", page)) == 2
    assert 'max="3"' in page
    assert "<figure" not in _slide(page, "At the tavern")
    second = _slide(page, "In the cellar")
    assert "<figure" in second and 'data-src="' in second
    end = page[page.index("recap-slide--end") :]
    assert "Ten silver coins." in end and "Who sent the stranger?" in end
    assert "Resolved · Session 8" in end
    assert "style=" not in page
    assert not re.search(r"<script(?![^>]*src=)", page)
    assert bare_numbers(page) == []
    assert bare_numbers(client.get("/mj/aventure/sessions/7").text) == []


def test_a_recap_without_scenes_shows_the_end(
    db: Session, world: World, client: TestClient
) -> None:
    recaps.create_recap(db, 3, "Short")
    login(client, "maitre")
    page = client.get("/mj/aventure/sessions/3/display").text
    assert "The End" in page and page.count("data-recap-slide") == 1
    assert "/mj/aventure/sessions/3/display" not in client.get("/mj/aventure/sessions/3").text


# --- 8. DM edits --------------------------------------------------------------------------------


def test_dm_edits(db: Session, world: World, tmp_path: Path, client: TestClient) -> None:
    login(client, "maitre")
    response = _post(client, "/mj/aventure/sessions", {"numero": "7", "titre": "Seven"})
    assert response.headers["location"] == "/mj/aventure/sessions/7"
    assert _post(client, "/mj/aventure/sessions", {"numero": "7"}).headers["location"] == (
        "/mj/aventure/sessions"
    )
    base = "/mj/aventure/sessions/7"
    response = _post(
        client,
        base,
        {"titre": "Seven", "resume": "Sum", "notes": "Note", "rapport": "Session 7 report"},
    )
    assert response.status_code == 303
    recap = _recap(db)
    assert recap.wa_article_id == world.report.wa_id and recap.edited_at is not None
    for _ in range(3):
        _post(client, f"{base}/moments")
    moments = _recap(db).moments
    assert [moment.position for moment in moments] == [1, 2, 3]
    first, second, third = (moment.id for moment in moments)
    _post(
        client,
        f"{base}/moments/{first}",
        {
            "titre": "Edited",
            "lieu": "The Tavern",
            "lieu_cle": "tavern",
            "texte": "Text",
            "note": "Note",
            "personne": ["Zed", "", "Someone", ""],
            "lien": [f"c:{world.zed.id}", f"n:{world.linked.id}", "", f"a:{world.shared.wa_id}"],
        },
    )
    moment = db.get(RecapMoment, first)
    db.refresh(moment)
    assert moment.title == "Edited" and moment.place.key == "tavern"
    assert [(p.label, p.character_id, p.npc_id, p.wa_article_id) for p in moment.people] == [
        ("Zed", world.zed.id, None, None),
        ("", None, world.linked.id, None),
        ("Someone", None, None, None),
        ("", None, None, world.shared.wa_id),
    ]
    _post(client, f"{base}/moments/{first}/deplacer", {"sens": "bas"})
    assert [m.id for m in _recap(db).moments] == [second, first, third]
    _post(client, f"{base}/moments/{second}/supprimer")
    assert [(m.id, m.position) for m in _recap(db).moments] == [(first, 1), (third, 2)]
    _post(client, f"{base}/lignes", {"genre": "thread", "texte": "A thread", "mj": "1"})
    line = _recap(db).lines[0]
    assert line.gm_only
    _post(client, f"{base}/lignes/{line.id}", {"texte": "A thread", "resolu": "1", "note": "S8"})
    line = db.get(RecapLine, line.id)
    db.refresh(line)
    assert line.resolved and line.resolved_note == "S8" and not line.gm_only
    _post(client, f"{base}/lignes/{line.id}/supprimer")
    assert _recap(db).lines == []
    _post(client, f"{base}/visibilite", {"valeur": "joueurs"})
    assert _recap(db).visibility == "joueurs"
    _post(client, f"{base}/visibilite", {"valeur": "mj"})
    assert _recap(db).visibility == "mj"
    _post(client, f"{base}/supprimer")
    assert _recap(db) is None


# --- 9. Images ----------------------------------------------------------------------------------


def test_images_upload_copy_and_remove(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    moment_id = _recap(db).moments[0].id
    base = f"/mj/aventure/sessions/7/moments/{moment_id}"
    login(client, "maitre")
    _post(client, f"{base}/image", files={"image": ("a.png", png((800, 600)), "image/png")})
    moment = _recap(db).moments[0]
    assert moment.has_image and moment.image[:4] == b"RIFF" and moment.thumbnail
    full = client.get(f"{base}/image")
    assert full.headers["content-type"] == "image/webp"
    etag = full.headers["etag"]
    assert client.get(f"{base}/image", headers={"If-None-Match": etag}).status_code == 304
    _post(client, f"{base}/image", files={"image": ("a.txt", b"not an image", "text/plain")})
    assert _recap(db).moments[0].image_etag == moment.image_etag
    pending = SceneImage(place_name="X", status="pending")
    done = SceneImage(
        place_name="X",
        status="done",
        image=png((10, 10)),
        thumbnail=png((5, 5)),
        width=10,
        height=10,
    )
    db.add_all([pending, done])
    db.commit()
    _post(client, f"{base}/image", {"scene": str(pending.id)})
    assert _recap(db).moments[0].scene_image_id is None
    _post(client, f"{base}/image", {"scene": str(done.id)})
    assert _recap(db).moments[0].scene_image_id == done.id
    _post(client, f"{base}/image/supprimer")
    moment = _recap(db).moments[0]
    assert not moment.has_image and moment.image is None
    assert client.get(f"{base}/image").status_code == 404


# --- 10. The World Anvil report page ------------------------------------------------------------


def test_the_report_page_no_longer_links_the_recap(
    db: Session, world: World, tmp_path: Path, client: TestClient, other_client: TestClient
) -> None:
    # Episodes release 1: the recap entry points are hidden (the routes still answer).
    _import(db, tmp_path)
    _reveal(db)
    login(client, "zed")
    report = f"/joueur/articles/{world.report.wa_id}"
    assert "/joueur/aventure/sessions/7" not in client.get(report).text
    login(other_client, "maitre")
    page = other_client.get(f"/mj/articles/{world.report.wa_id}").text
    assert "/mj/aventure/sessions/7" not in page
    unrelated = make_article(db, "Unrelated report", template_type="report")
    assert "/aventure/sessions/" not in other_client.get(f"/mj/articles/{unrelated.wa_id}").text


# --- 12. Played on the TV Display ----------------------------------------------------------------

STRIP = {"HX-Request": "true", "HX-Target": "scene-now"}
REMOTE = {"HX-Request": "true", "HX-Target": "display-remote"}
SYNC = {"X-Recap-Sync": "1"}


def _tv(client: TestClient) -> tuple[str, dict]:
    response = client.get("/mj/display/etat")
    assert response.status_code == 200
    return response.text, response.headers


def _play(client: TestClient, screen: int | None = None, headers: dict | None = None):
    data = {"numero": "7"} if screen is None else {"numero": "7", "ecran": str(screen)}
    token = csrf_token(client, "/mj/aventure/sessions")
    return client.post(
        "/mj/display/recap",
        data={**data, "csrf_token": token},
        headers=headers or {},
        follow_redirects=False,
    )


def _done_scene(db: Session) -> SceneImage:
    scene = SceneImage(
        place_name="The Tavern", status="done", image=png((640, 360)), thumbnail=png()
    )
    db.add(scene)
    db.commit()
    return scene


def test_play_next_back_jump_stop_on_the_display(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    login(client, "maitre")
    response = _play(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/mj/display/telecommande"
    page, headers = _tv(client)
    assert headers["x-display-recap"] == "7:1"
    assert headers["x-display-key"].startswith(f"recap-{_recap(db).id}-0-")
    assert 'data-mode="recap"' in page and "At the tavern" in page and "1 / 3" in page
    first = headers["x-display-key"]
    assert _tv(client)[1]["x-display-key"] == first  # unchanged screen, unchanged key
    _post(client, "/mj/display/recap/suivant")
    assert _tv(client)[1]["x-display-recap"] == "7:2"
    _post(client, "/mj/display/recap/suivant")
    page, headers = _tv(client)
    assert headers["x-display-recap"] == "7:3" and "Loot and Open Threads" in page
    response = _post(client, "/mj/display/recap/suivant")
    assert response.status_code == 303
    assert _tv(client)[1]["x-display-recap"] == "7:3"
    _post(client, "/mj/display/recap/precedent")
    assert _tv(client)[1]["x-display-recap"] == "7:2"
    _play(client, 1)
    assert _tv(client)[1]["x-display-key"] == first
    _play(client, 99)  # clamped to the end screen
    assert _tv(client)[1]["x-display-recap"] == "7:3"
    response = _post(client, "/mj/display/recap/arreter", {"retour": "/mj/aventure/sessions/7"})
    assert response.headers["location"] == "/mj/aventure/sessions/7"
    page, headers = _tv(client)
    assert headers["x-display-recap"] == "" and headers["x-display-key"] == "generic"
    response = _post(client, "/mj/display/recap/suivant")
    assert response.status_code == 303
    assert client.get("/mj/display/telecommande").status_code == 200
    assert _play(client).status_code == 303
    token = csrf_token(client, "/mj/aventure/sessions")
    unknown = client.post(
        "/mj/display/recap",
        data={"numero": "8", "csrf_token": token},
        follow_redirects=False,
    )
    assert unknown.status_code == 404


def test_the_tv_shows_player_text_and_never_a_dm_note(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)  # the recap stays hidden (mj): the DM may still project it
    login(client, "maitre")
    hidden = (GM_SUMMARY, GM_MOMENT, GM_LINE, GM_THREAD)
    for screen in (1, 2, 3):
        _play(client, screen)
        stage, _headers = _tv(client)
        whole = client.get("/mj/display").text
        for text in hidden:
            assert text not in stage and text not in whole, (screen, text)
        assert "<a " not in stage and "data-recap-note" not in stage
        assert "style=" not in whole and bare_numbers(stage) == []
        if screen == 2:
            assert "Dust and barrels." in stage and "In the cellar" in stage
            assert "The Cellar" in stage
    end, _headers = _tv(client)
    assert "Ten silver coins." in end and "Who sent the stranger?" in end
    assert "Resolved · Session 8" in end and "A stranger at the bar." not in end
    _play(client, 1)
    stage, _headers = _tv(client)
    assert "A quiet evening." in stage and "A stranger" in stage
    assert stage.count("display-recap__portrait") >= 2  # the DM chose to project them


def test_moments_with_and_without_a_picture(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    recap = _recap(db)
    login(client, "maitre")
    _play(client, 1)
    stage, before = _tv(client)
    assert "display-recap--plain" in stage and "display__image" not in stage
    assert "data-preload" not in stage
    recaps.attach_image(db, _recap(db).moments[1], png((320, 200)))
    stage, _headers = _tv(client)
    moment = _recap(db).moments[1]
    assert f'data-preload="/mj/aventure/sessions/7/moments/{moment.id}/image?v=' in stage
    recaps.attach_image(db, _recap(db).moments[0], png((320, 200), (20, 90, 20)))
    stage, after = _tv(client)
    first = _recap(db).moments[0]
    assert "display-recap--image" in stage and "display__image" in stage
    assert f'src="/mj/aventure/sessions/7/moments/{first.id}/image?v=' in stage
    assert after["x-display-key"] != before["x-display-key"]  # the edit reaches the TV
    assert client.get(f"/mj/aventure/sessions/7/moments/{first.id}/image").status_code == 200
    assert recap.id == _recap(db).id


def test_priority_with_scene_images_clear_curtain_and_filters(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    scene = _done_scene(db)
    login(client, "maitre")
    si.set_display(db, scene)
    si.set_filter(db, "alarm")
    _play(client)  # the recap takes over: no scene, filter or curtain left
    db.expire_all()
    assert not db.get(SceneImage, scene.id).on_display
    _page, headers = _tv(client)
    assert headers["x-display-key"].startswith("recap-")
    assert headers["x-display-filter"] == "" and headers["x-display-curtain"] == "0"
    _post(client, "/mj/display/rideau", {"valeur": "1"})  # the curtain works over a recap
    _post(client, "/mj/display/recap/suivant")  # moving keeps it down
    _page, headers = _tv(client)
    assert headers["x-display-curtain"] == "1" and headers["x-display-recap"] == "7:2"
    _post(client, "/mj/display/filtre", {"valeur": "dream"})  # no filter on a recap
    assert _tv(client)[1]["x-display-filter"] == ""
    _post(client, f"/mj/scenes/{scene.id}/afficher")  # a scene ends it
    _page, headers = _tv(client)
    assert headers["x-display-key"] == f"scene-{scene.id}" and headers["x-display-recap"] == ""
    assert headers["x-display-curtain"] == "0"
    _play(client, 2)
    db.expire_all()
    assert not db.get(SceneImage, scene.id).on_display
    _post(client, "/mj/display/vider")  # Clear ends it too
    _page, headers = _tv(client)
    assert headers["x-display-recap"] == "" and headers["x-display-key"] == "generic"
    _play(client)
    si.set_reel(db, True)  # tonight's journey also takes over
    assert _tv(client)[1]["x-display-key"].startswith("reel-")
    si.set_idle(db, scene)
    _play(client)
    si.stop_recap(db)
    assert _tv(client)[1]["x-display-key"] == f"idle-{scene.id}"


def test_deleting_a_moment_or_the_recap_while_it_plays(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    login(client, "maitre")
    _play(client, 3)  # the end screen
    recaps.delete_moment(db, _recap(db).moments[0])
    page, headers = _tv(client)
    assert headers["x-display-recap"] == "7:2" and "Loot and Open Threads" in page
    _play(client, 1)
    recaps.delete_moment(db, _recap(db).moments[0])
    page, headers = _tv(client)
    assert headers["x-display-recap"] == "7:1" and "Loot and Open Threads" in page
    db.get(SceneSettings, 1).display_recap_index = 40  # stored beyond the end: clamped
    db.commit()
    assert _tv(client)[1]["x-display-recap"] == "7:1"
    _post(client, "/mj/display/recap/precedent")
    assert _tv(client)[1]["x-display-recap"] == "7:1"
    recaps.delete_recap(db, _recap(db))
    page, headers = _tv(client)
    assert headers["x-display-key"] == "generic" and headers["x-display-recap"] == ""
    assert client.get("/mj/display").status_code == 200
    assert client.get("/mj/display/telecommande").status_code == 200


def test_strip_remote_and_presentation_drive_the_display(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    login(client, "maitre")
    remote = client.get("/mj/display/telecommande").text
    assert "Play Session 7 on the Display" not in remote  # Episodes release 1: no entry point
    _play(client)
    token = csrf_token(client, "/mj/aventure/sessions")
    strip = client.post("/mj/display/recap/suivant", data={"csrf_token": token}, headers=STRIP).text
    assert 'id="scene-now"' in strip and "Session 7 · 2 / 3 · In the cellar" in strip
    assert 'action="/mj/display/recap/arreter"' in strip and bare_numbers(strip) == []
    part = client.post("/mj/display/recap/suivant", data={"csrf_token": token}, headers=REMOTE).text
    assert 'id="display-remote"' in part and "Session 7 · 3 / 3 · Loot and Open Threads" in part
    assert "Stop the Recap" in part
    refused = client.post(
        "/mj/display/recap/suivant", data={"csrf_token": token}, headers=REMOTE
    ).text
    assert "This is the last screen of the session." in refused
    synced = client.post(
        "/mj/display/recap",
        data={"numero": "7", "ecran": "1", "csrf_token": token},
        headers=SYNC,
    )
    assert synced.status_code == 204 and synced.headers["x-display-recap"] == "7:1"
    page = client.get("/mj/aventure/sessions/7").text
    assert 'id="scene-now"' in page and "On the Display · 1 / 3" in page
    assert page.count("Show on the Display") == 1  # the other scene; the first is showing
    assert "Show the End Screen on the Display" in page and bare_numbers(page) == []
    show = client.get("/mj/aventure/sessions/7/display").text
    assert "data-recap-tv-form" in show and 'data-recap-tv-screen="1"' in show
    _post(client, "/mj/display/recap/arreter")
    page = client.get("/mj/aventure/sessions/7").text
    assert "Play on the Display" in page and page.count("Show on the Display") == 2
    assert 'data-recap-tv-screen="' not in client.get("/mj/aventure/sessions/7/display").text


def test_players_never_get_the_display_controls(
    db: Session, world: World, tmp_path: Path, client: TestClient
) -> None:
    _import(db, tmp_path)
    _reveal(db)
    login(client, "zed")
    for path in ("/joueur/aventure/sessions/7", "/joueur/aventure/sessions/7/display"):
        page = client.get(path).text
        assert "/mj/display" not in page and "data-recap-tv" not in page
        assert "scene-now" not in page
