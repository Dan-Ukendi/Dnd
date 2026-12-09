"""Episodes (release 1): import, adoption of recap pictures, DM pages, pictures, prefill, export.

Invented names only. Never calls Google: generation is refused or recorded (`jobs`), and the
autouse `no_google` fixture answers 503 to any real client.
"""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import (
    CharacterJournalEntry,
    Episode,
    EpisodeScene,
    EpisodeScenePerson,
    Role,
    SceneImage,
    utcnow,
)
from app.services import episode_import as ei
from app.services import episodes as episodes_service
from app.services import recaps
from app.services import scene_images as si
from app.services.recap_export import export_recaps
from app.services.recap_import import import_sessions, load_session_file
from tests.factories import csrf_token, login, make_article, make_character, make_user
from tests.test_scene_images import _monster, _world, png
from tests.test_scenes_pages import _done

JOURNAL = """Le matin, nous sommes entrées dans la salle d'essai. Le greffier tamponnait sans fin.

Une ombre a bougé derrière le comptoir. Personne n'a rien dit. Nous avons attendu.

Puis la cloche a sonné trois fois."""
SECRET = "SECRET-EPISODE-NOTE"


def _people(db: Session) -> dict:
    world = _world(db)  # land > town > hall > vault, NPC « clerk »
    make_user(db, "maitre", Role.DM)
    aster = make_character(db, "Aster Vale", make_user(db, "aster"))
    bram = make_character(db, "Bram Holt", make_user(db, "bram"))
    db.add(CharacterJournalEntry(character_id=aster.id, episode=1, title="Essai", text=JOURNAL))
    db.add(CharacterJournalEntry(character_id=bram.id, episode=1, title="Autre", text="Rien."))
    db.commit()
    lurker = _monster(db)
    return {**world, "aster": aster, "bram": bram, "lurker": lurker}


def _document(**changes: object) -> dict:
    data: dict = {
        "number": 1,
        "title": "L'essai de la salle",
        "days": "Jour 1",
        "journal": "Le groupe entre dans la salle d'essai.\n\nUne ombre bouge.",
        "gm_notes": f"• {SECRET}",
        "scenes": [
            {
                "title": "Le greffier",
                "quote": "Le greffier tamponnait sans fin.",
                "pov": "Aster Vale",
                "place_key": "hall",
                "people": [
                    {"character": "Aster Vale", "label": "Aster"},
                    {"character": "Bram Holt"},
                    {"npc": "clerk"},
                    {"monster": "test-lurker", "label": "L'ombre"},
                ],
                "recap_moment": 1,
            },
            {
                "title": "L'ombre",
                # Two passages joined: the sentences between them are skipped.
                "quote": (
                    "Une ombre a bougé derrière le comptoir. Puis la cloche a sonné trois fois."
                ),
                "pov": "Aster Vale",
                "place_key": "vault",
                "recap_moment": 2,
            },
        ],
    }
    data.update(changes)
    return data


def _import(db: Session, data: dict | None = None, **kwargs: bool) -> list:
    return ei.import_episodes(
        db, [ei.parse_episode(data or _document(), "episode-1.toml")], **kwargs
    )


def _statuses(lines: list) -> list[tuple[str, str]]:
    return [(line.status, line.label) for line in lines]


def _post(client: TestClient, path: str, data: dict | None = None, **kwargs: object):
    token = csrf_token(client, "/mj/aventure/episodes")
    return client.post(
        path, data={**(data or {}), "csrf_token": token}, follow_redirects=False, **kwargs
    )


# --- quotes and parsing ------------------------------------------------------------------------


def test_quote_matches_whole_or_in_ordered_passages() -> None:
    assert ei.quote_in_journal("Le greffier  tamponnait\nsans fin.", JOURNAL)
    assert ei.quote_in_journal(
        "Une ombre a bougé derrière le comptoir. Puis la cloche a sonné trois fois.", JOURNAL
    )
    assert not ei.quote_in_journal(
        "Puis la cloche a sonné trois fois. Une ombre a bougé derrière le comptoir.", JOURNAL
    )
    assert not ei.quote_in_journal("Le greffier tamponnait sans fin !", JOURNAL)
    assert not ei.quote_in_journal("", JOURNAL)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"colour": "red"}, r"unknown key\(s\) colour"),
        ({"title": ""}, "'title' is required"),
        ({"scenes": [{"title": "x", "quote": "y", "pov": "z"}] * 6}, "at most 5"),
        (
            {"scenes": [{"title": "a", "quote": "b", "pov": "c", "position": 2}] * 2},
            "position is used twice",
        ),
        ({"scenes": [{"title": "a", "quote": "", "pov": "c"}]}, "'quote' is required"),
        ({"scenes": [{"title": "a", "quote": "b", "pov": "c", "people": [{}]}]}, "exactly one"),
    ],
)
def test_file_problems_are_refused(changes: dict, message: str) -> None:
    with pytest.raises(ei.EpisodeFileError, match=message):
        ei.parse_episode(_document(**changes), "episode-1.toml")


# --- import ------------------------------------------------------------------------------------


def test_import_creates_then_is_unchanged_then_updates_keeping_pictures(db: Session) -> None:
    w = _people(db)
    assert _statuses(_import(db)) == [("created", "episode 1")]
    episode = db.scalars(select(Episode)).one()
    assert episode.visibility == "mj" and len(episode.scenes) == 2
    first = episode.scenes[0]
    assert first.pov_character_id == w["aster"].id and first.place_id == w["hall"].id
    assert [p.name for p in first.people] == ["Aster", "Bram Holt", "Clerk Orm", "L'ombre"]
    picture = _done(db, w["hall"])
    first.scene_image_id = picture.id
    db.commit()

    assert _statuses(_import(db)) == [("unchanged", "episode 1")]
    data = _document(title="Nouveau titre")
    data["scenes"] = data["scenes"][:1]
    assert _statuses(_import(db, data)) == [("updated", "episode 1")]
    db.expire_all()
    episode = db.scalars(select(Episode)).one()
    assert episode.title == "Nouveau titre"
    assert [s.position for s in episode.scenes] == [1]
    assert episode.scenes[0].scene_image_id == picture.id  # the picture stays
    assert db.get(SceneImage, picture.id) is not None


def test_dry_run_writes_nothing(db: Session) -> None:
    _people(db)
    assert _statuses(_import(db, dry_run=True)) == [("created", "episode 1")]
    assert db.scalar(select(func.count()).select_from(Episode)) == 0


def test_every_unknown_reference_is_listed_in_one_error(db: Session) -> None:
    _people(db)
    data = _document()
    data["scenes"] = [
        {
            "title": "x",
            "quote": "Une phrase absente du journal.",
            "pov": "Aster Vale",
            "place_key": "nowhere",
            "people": [{"npc": "ghost"}, {"monster": "no-such-beast"}, {"character": "Nobody"}],
        },
        {"title": "y", "quote": "Rien.", "pov": "Carl Unknown"},
        {"title": "z", "quote": "Rien.", "pov": "Bram Holt", "people": []},
    ]
    with pytest.raises(ei.EpisodeFileError) as caught:
        _import(db, data)
    text = str(caught.value)
    for part in (
        "the quote is not in the journal",
        'place "nowhere" not found',
        'NPC "ghost" not found',
        'monster "no-such-beast" not found',
        'character "Nobody" not found',
        'character "Carl Unknown" not found',
    ):
        assert part in text
    assert "scene 3" not in text  # « Rien. » is in Bram's journal
    assert db.scalar(select(func.count()).select_from(Episode)) == 0


def test_a_pov_without_journal_for_that_episode_is_refused(db: Session) -> None:
    _people(db)
    with pytest.raises(ei.EpisodeFileError, match="has no journal for episode 2"):
        _import(db, _document(number=2))


def test_cli_imports_a_folder(db: Session, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    _people(db)
    (tmp_path / "episode-1.toml").write_text(
        'number = 1\ntitle = "Essai"\njournal = "Texte."\n\n[[scenes]]\ntitle = "Greffier"\n'
        'quote = "Le greffier tamponnait sans fin."\npov = "Aster Vale"\nplace_key = "hall"\n'
        'people = [{ npc = "clerk" }]\n',
        encoding="utf-8",
    )
    assert cli_main(["import-episodes", str(tmp_path), "--dry-run"]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert cli_main(["import-episodes", str(tmp_path)]) == 0
    assert db.scalars(select(Episode)).one().scenes[0].title == "Greffier"
    (tmp_path / "episode-1.toml").write_text('number = 1\ntitle = "x"\nbad = 1\n', encoding="utf-8")
    assert cli_main(["import-episodes", str(tmp_path)]) == 1


# --- adoption of the recap pictures ------------------------------------------------------------


def _recap_with_pictures(db: Session, w: dict) -> tuple[SceneImage, int]:
    recap = recaps.create_recap(db, 1, "Recap")
    first = recaps.add_moment(db, recap, "With a Scene Image")
    second = recaps.add_moment(db, recap, "Bytes only")
    picture = _done(db, w["hall"])
    recaps.attach_scene_image(db, first, picture.id)
    recaps.attach_image(db, second, png((10, 200, 10), (320, 180)))
    db.refresh(second)
    second.scene_image_id = None
    db.commit()
    return picture, second.id


def test_adopt_recap_images_takes_the_scene_image_or_the_bytes_once(db: Session) -> None:
    w = _people(db)
    picture, _ = _recap_with_pictures(db, w)
    lines = _import(db, adopt_recap_images=True)
    assert [line.status for line in lines] == ["created", "adopted", "adopted"]
    episode = db.scalars(select(Episode)).one()
    first, second = episode.scenes
    assert first.scene_image_id == picture.id
    stored = db.get(SceneImage, second.scene_image_id)
    assert stored.model == "upload" and stored.status == "done" and stored.place_id == w["room"].id
    assert stored.caption == "L'ombre" and stored.thumbnail
    # Already linked: untouched on the next run.
    again = _import(db, adopt_recap_images=True)
    assert [line.status for line in again] == ["unchanged"]
    assert db.scalar(select(func.count()).select_from(SceneImage)) == 2


# --- DM pages and access -----------------------------------------------------------------------


def _routes(scene_id: int, picture_id: int) -> list[tuple[str, str, dict]]:
    base = f"/mj/aventure/episodes/1/scenes/{scene_id}"
    return [
        ("GET", "/mj/aventure/episodes", {}),
        ("GET", "/mj/aventure/episodes/1", {}),
        ("GET", f"{base}/carte", {}),
        ("POST", f"{base}/afficher", {}),
        ("POST", f"{base}/image", {}),
        ("POST", f"{base}/lier", {"scene": str(picture_id)}),
        ("POST", f"{base}/retirer", {}),
        ("GET", f"/mj/scenes/nouvelle?lieu=hall&episode={scene_id}", {}),
    ]


def _seeded(db: Session) -> tuple[dict, EpisodeScene, SceneImage]:
    w = _people(db)
    _import(db)
    scene = db.scalars(select(EpisodeScene).order_by(EpisodeScene.position)).first()
    picture = _done(db, w["hall"])
    return w, scene, picture


def test_visitors_are_sent_to_login(db: Session, client: TestClient) -> None:
    _, scene, picture = _seeded(db)
    token = csrf_token(client, "/connexion/mj")
    for method, path, data in _routes(scene.id, picture.id):
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 303, (method, path)
        assert response.headers["location"].startswith("/connexion"), path


def test_players_get_404_and_nothing_changes(db: Session, client: TestClient) -> None:
    _, scene, picture = _seeded(db)
    login(client, "aster")
    token = csrf_token(client, "/joueur/profil")
    for method, path, data in _routes(scene.id, picture.id):
        response = client.request(
            method, path, data={**data, "csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 404, (method, path)
    db.expire_all()
    assert db.get(EpisodeScene, scene.id).scene_image_id is None
    assert not db.get(SceneImage, picture.id).on_display
    page = client.get("/joueur/articles?section=aventure").text
    assert "/mj/aventure" not in page and SECRET not in page and "Session Recaps" not in page


def test_dm_pages_show_the_journal_and_closed_folds(db: Session, client: TestClient) -> None:
    _, scene, picture = _seeded(db)
    scene.scene_image_id = picture.id
    db.commit()
    login(client, "maitre")
    for method, path, _ in _routes(scene.id, picture.id):
        if method == "GET":
            assert client.get(path).status_code == 200, path
    page = client.get("/mj/aventure/episodes/1").text
    assert "Session Journal" in page and "Le groupe entre dans la salle" in page
    assert SECRET in page and "DM Notes" in page
    assert "<details open" not in page and " open>" not in page
    assert 'class="episode-scenes" id="episode-scenes"' in page and "Scenes (2)" in page
    assert '<details class="episode-scenes"' not in page
    assert f'src="/mj/scenes/{picture.id}/vignette"' in page and 'width="480" height="270"' in page
    assert "Show on the Display" in page and "Generate picture" in page
    assert f"/mj/scenes/nouvelle?lieu=hall&amp;episode={scene.id}" in page
    # The character journals are not on the episode page.
    assert "tamponnait" in page  # only through the quote of the scene card
    assert "Puis la cloche" in page and "Nous avons attendu" not in page
    shelf = client.get("/mj/articles?section=aventure").text
    assert "/mj/aventure/episodes/1" in shelf and "All Episodes" in shelf
    assert "/mj/aventure/sessions" not in shelf


def test_people_chips_link_to_their_dm_pages(db: Session, client: TestClient) -> None:
    w, scene, _ = _seeded(db)
    main = make_article(db, "Cass Lore", template_type="person")
    cass = make_character(db, "Cass Lore", make_user(db, "cass"), main=main)
    wa = make_article(db, "Wanderer Page", template_type="person")
    gone = make_article(db, "Gone Page", template_type="person", removed=True)
    scene = db.scalars(
        select(EpisodeScene).order_by(EpisodeScene.position.desc())
    ).first()  # the second scene has no people yet
    for position, values in enumerate(
        [
            {"character_id": cass.id},
            {"npc_id": w["npc"].id},
            {"wa_article_id": wa.wa_id},
            {"monster_id": w["lurker"].id},
            {"wa_article_id": gone.wa_id},
            {"label": "Plain Voice"},
        ]
    ):
        db.add(EpisodeScenePerson(scene_id=scene.id, position=position, **values))
    db.commit()
    login(client, "maitre")
    page = client.get("/mj/aventure/episodes/1").text
    card = page.split(f'id="episode-scene-{scene.id}"')[1].split("</article>")[0]
    line = card.split('class="episode-scene__people">')[1].split("</p>")[0]
    assert line.count("<a ") == 4
    assert f'<a href="/mj/articles/{main.wa_id}"' in line and ">Cass Lore</a>" in line
    assert f'<a href="/mj/pnj/{w["npc"].key}"' in line
    assert f'<a href="/mj/articles/{wa.wa_id}"' in line and ">Wanderer Page</a>" in line
    assert f'<a href="/mj/monstres/{w["lurker"].key}"' in line
    assert "/mj/articles/" + gone.wa_id not in line and "Gone Page" in line
    assert "Plain Voice" in line and ">Plain Voice</a>" not in line
    assert line.index("Cass Lore") < line.index("Wanderer Page") < line.index("Plain Voice")
    # A character without a main article opens its DM character page (first scene).
    first = page.split('class="episode-scene__people">')[1].split("</p>")[0]
    assert f'<a href="/mj/articles/{w["aster"].id}"' not in first
    assert f'<a href="/mj/personnages/{w["aster"].id}"' in first and ">Aster</a>" in first
    # The poll still answers 204 while unchanged and the scene form still gets plain names.
    key = service_key(db, scene.id)
    carte = f"/mj/aventure/episodes/1/scenes/{scene.id}/carte"
    assert client.get(f"{carte}?vue={key}").status_code == 204
    assert client.get(f"/mj/scenes/nouvelle?lieu=hall&episode={scene.id}").status_code == 200


def service_key(db: Session, scene_id: int) -> str:
    db.expire_all()
    scene = db.get(EpisodeScene, scene_id)
    return episodes_service.scene_view(db, scene, si.displayed(db)).key


def test_unknown_episode_and_scene_are_404(db: Session, client: TestClient) -> None:
    _seeded(db)
    login(client, "maitre")
    assert client.get("/mj/aventure/episodes/9").status_code == 404
    assert client.get("/mj/aventure/episodes/1/scenes/999/carte").status_code == 404
    assert client.get("/mj/scenes/nouvelle?lieu=hall&episode=999").status_code == 404


# --- pictures ----------------------------------------------------------------------------------


def test_show_on_the_display_uses_the_scene_title_as_caption(
    db: Session, client: TestClient
) -> None:
    _, scene, picture = _seeded(db)
    login(client, "maitre")
    url = f"/mj/aventure/episodes/1/scenes/{scene.id}/afficher"
    refused = _post(client, url)
    assert refused.status_code == 303
    db.expire_all()
    assert si.displayed(db) is None
    scene = db.get(EpisodeScene, scene.id)
    scene.scene_image_id = picture.id
    db.commit()
    assert _post(client, url).status_code == 303
    db.expire_all()
    shown = si.displayed(db)
    assert shown.id == picture.id and shown.caption == "Le greffier" and shown.show_title
    assert "On the Display" in client.get("/mj/aventure/episodes/1").text


def test_upload_makes_a_done_scene_image_without_google(db: Session, client: TestClient) -> None:
    w, scene, _ = _seeded(db)
    login(client, "maitre")
    url = f"/mj/aventure/episodes/1/scenes/{scene.id}/image"
    files = {"image": ("p.png", png((5, 5, 200), (800, 450)), "image/png")}
    assert _post(client, url, files=files).status_code == 303
    db.expire_all()
    stored = db.get(SceneImage, db.get(EpisodeScene, scene.id).scene_image_id)
    assert stored.model == "upload" and stored.status == "done" and stored.prompt == ""
    assert (
        stored.place_id == w["hall"].id and stored.width == 800 and stored.caption == "Le greffier"
    )
    assert client.get(f"/mj/scenes/{stored.id}/vignette").status_code == 200
    count = db.scalar(select(func.count()).select_from(SceneImage))
    bad = {"image": ("p.png", b"not a picture", "image/png")}
    assert _post(client, url, files=bad).status_code == 303
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(SceneImage)) == count


def test_link_and_unlink_keep_the_scene_image(db: Session, client: TestClient) -> None:
    _, scene, picture = _seeded(db)
    login(client, "maitre")
    base = f"/mj/aventure/episodes/1/scenes/{scene.id}"
    assert _post(client, f"{base}/lier", {"scene": str(picture.id)}).status_code == 303
    db.expire_all()
    assert db.get(EpisodeScene, scene.id).scene_image_id == picture.id
    assert _post(client, f"{base}/retirer").status_code == 303
    db.expire_all()
    assert db.get(EpisodeScene, scene.id).scene_image_id is None
    assert db.get(SceneImage, picture.id) is not None
    assert _post(client, f"{base}/lier", {"scene": "99999"}).status_code == 303
    db.expire_all()
    assert db.get(EpisodeScene, scene.id).scene_image_id is None


def test_cleanup_keeps_episode_pictures(db: Session) -> None:
    _, scene, picture = _seeded(db)
    picture.created_at = utcnow() - timedelta(days=60)
    scene.scene_image_id = picture.id
    db.commit()
    assert si.cleanup_preview(db).old == 0
    assert si.roles(db).protects(picture)


# --- « Generate picture »: prefill and link ----------------------------------------------------


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    started: list[int] = []
    monkeypatch.setattr("app.routes.scenes.run_scene_job", started.append)
    return started


def test_generate_opens_the_form_prefilled(db: Session, client: TestClient) -> None:
    w, scene, _ = _seeded(db)
    login(client, "maitre")
    page = client.get(f"/mj/scenes/nouvelle?lieu=hall&episode={scene.id}").text
    assert f'name="episode_scene" value="{scene.id}"' in page
    assert ">Le greffier tamponnait sans fin.</textarea>" in page
    assert f'name="personnage" value="{w["aster"].id}" checked' in page
    assert f'name="personnage" value="{w["bram"].id}" checked' in page
    assert f'id="scene-extra-npc-{w["npc"].id}"' in page
    assert f'id="scene-extra-monster-{w["lurker"].id}"' in page
    assert 'value="Le greffier"' in page  # caption


def test_generate_links_the_new_row_and_the_duplicate(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    w, scene, _ = _seeded(db)
    login(client, "maitre")
    form = {
        "lieu": "hall",
        "message": scene.quote,
        "personnage": [str(w["aster"].id)],
        "episode_scene": str(scene.id),
    }
    first = _post(client, "/mj/scenes", form)
    assert first.status_code == 303
    assert first.headers["location"] == f"/mj/aventure/episodes/1#episode-scene-{scene.id}"
    second = _post(client, "/mj/scenes", form)
    assert second.status_code == 303
    db.expire_all()
    pending = db.scalars(select(SceneImage)).all()
    assert len(jobs) == 1  # one click = at most one paid image
    linked = db.get(EpisodeScene, scene.id).scene_image_id
    assert linked == jobs[0] and len([p for p in pending if p.status == "pending"]) == 1
    # The card polls alone: 204 while pending, then the card once the picture is done.
    page = client.get("/mj/aventure/episodes/1").text
    poll = page.split(f'id="episode-scene-pending-{scene.id}"')[1].split('hx-get="')[1]
    url = poll.split('"')[0].replace("&amp;", "&")
    hx = {"HX-Request": "true"}
    assert client.get(url, headers=hx).status_code == 204
    from tests.test_scene_images import FakeSource

    si.run_scene_job(linked, FakeSource(png((9, 9, 9), (640, 360))))
    answer = client.get(url, headers=hx)
    assert (
        answer.status_code == 200 and answer.headers["HX-Retarget"] == f"#episode-scene-{scene.id}"
    )
    assert "every 3s" not in answer.text and "Show on the Display" in answer.text


def test_generate_refused_when_not_configured(
    db: Session, client: TestClient, jobs: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, scene, _ = _seeded(db)
    login(client, "maitre")
    monkeypatch.setattr(si, "is_configured", lambda settings=None: False)
    page = client.get("/mj/aventure/episodes/1").text
    assert "Image generation is not configured" in page
    before = db.scalar(select(func.count()).select_from(SceneImage))
    response = _post(
        client, "/mj/scenes", {"lieu": "hall", "message": "x", "episode_scene": str(scene.id)}
    )
    assert response.status_code == 400
    assert f'name="episode_scene" value="{scene.id}"' in response.text
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(SceneImage)) == before
    assert db.get(EpisodeScene, scene.id).scene_image_id is None and jobs == []


# --- export of the recaps ----------------------------------------------------------------------


def test_export_recaps_writes_toml_pictures_and_manifest(db: Session, tmp_path: Path) -> None:
    w = _people(db)
    _recap_with_pictures(db, w)
    recap = recaps.load_recap(db, 1)
    recap.gm_notes = SECRET
    recaps.add_line(db, recap, "thread", "Un fil ouvert", gm_only=True)
    db.commit()
    result = export_recaps(db, tmp_path / "out")
    assert (result.recaps, result.moments, result.images) == (1, 2, 2)
    text = (tmp_path / "out" / "session-1.toml").read_text(encoding="utf-8")
    assert SECRET in text and "gm_only = true" in text and "# visibility = mj" in text
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text(encoding="utf-8"))
    files = [m["file"] for m in manifest["recaps"][0]["moments"]]
    assert files == ["moment-1-1.webp", "moment-1-2.webp"]
    assert (tmp_path / "out" / "moment-1-2.webp").read_bytes()[:4] == b"RIFF"
    document = load_session_file(tmp_path / "out" / "session-1.toml")
    lines = import_sessions(db, [document], dry_run=True, replace=True)
    assert lines[0].status == "updated"


def test_migration_0052_downgrade_drops_the_tables(db: Session) -> None:
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    db.rollback()
    command.downgrade(config, "0051")
    try:
        names = set(inspect(db.get_bind()).get_table_names())
        assert not {"episodes", "episode_scenes", "episode_scene_people"} & names
    finally:
        db.rollback()
        command.upgrade(config, "head")
    assert {"episodes", "episode_scenes"} <= set(inspect(db.get_bind()).get_table_names())
