"""App-only Lore (migration 0046): `import-lore` files, idempotence, pages, player secrecy."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import Artefact, LoreEntry, LoreGroup, LoreStory, Place, Role
from app.services import lore as service
from app.services.lore_import import LoreFileError, import_lore, load_lore_file
from tests.factories import login, make_article, make_character, make_user

LORE_FILE = """
[[stories]]
key = "histoire-de-test"
kind = "legende"
title = "L'histoire de la Ville d'Essai"
type = "Histoire"
group = "Essai"
related = [{ place = "ville-essai" }]

[[stories.parts]]
title = "La fondation"
start_year = 212
text = "Secret de fondation : la ville fut bâtie sur un ossuaire."

[[stories.parts]]
title = "Les temps oubliés"
era = "siecles-oublies"
text = "Des sorciers solitaires tenaient la montagne."

[[stories]]
key = "registre-de-test"
kind = "ouvrage"
title = "Le Registre d'Essai"
legend = "histoire-de-test"
artefact = "sceau-de-test"

[[stories.parts]]
title = "Le comptoir"
text = "Chaque os est noté."

[[artefacts]]
key = "sceau-de-test"
name = "Le Sceau d'Essai"
object_type = "Seal"
rarity = "Rare"
holder = "Un ancien"

[[artefacts.sections]]
title = "La porte"
text = "Le sceau ouvre la porte de bronze."

[[artefacts.sections]]
title = "Note du MJ"
placement = "dm_note"
text = "Note cachée du sceau : neuf anciens."
"""


def _write(tmp_path: Path, text: str = LORE_FILE, name: str = "essai.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _place(db: Session) -> None:
    db.add(Place(key="ville-essai", name="Ville d'Essai", kind="ville"))
    db.commit()


def _import(db: Session, path: Path, *, dry_run: bool = False) -> list[str]:
    return [line.status for line in import_lore(db, [load_lore_file(path)], dry_run=dry_run)]


def test_import_creates_then_is_unchanged(db: Session, tmp_path: Path) -> None:
    _place(db)
    path = _write(tmp_path)
    assert _import(db, path) == ["created", "created", "created"]
    story = db.scalar(select(LoreStory).where(LoreStory.key == "histoire-de-test"))
    assert story is not None
    assert story.wa_article_id is None and story.gm_only
    assert story.type is not None and story.type.label == "Histoire"
    assert story.group is not None and story.group.title == "Essai"
    assert story.related == [{"kind": "place", "key": "ville-essai"}]
    parts = service.story_parts(db, story, service.DM_SCOPE)
    assert [part.title for part in parts] == ["La fondation", "Les temps oubliés"]
    assert all(part.gm_only for part in parts)
    book = db.scalar(select(LoreStory).where(LoreStory.key == "registre-de-test"))
    artefact = db.scalar(select(Artefact).where(Artefact.key == "sceau-de-test"))
    assert book is not None and artefact is not None
    assert book.legend_id == story.id and book.artefact_id == artefact.id
    assert artefact.wa_article_id is None and artefact.gm_only
    sections = service.app_sections(artefact, service.DM_SCOPE)
    assert [entry.placement for entry in sections] == ["characteristic", "dm_note"]
    player_scope = service.Scope(dm=False)
    assert service.app_sections(artefact, player_scope) == []

    db.expire_all()
    ids = sorted(db.scalars(select(LoreEntry.id)).all())
    assert _import(db, path) == ["unchanged", "unchanged", "unchanged"]
    assert sorted(db.scalars(select(LoreEntry.id)).all()) == ids


def test_reimport_updates_and_keeps_part_rows(db: Session, tmp_path: Path) -> None:
    _place(db)
    _import(db, _write(tmp_path))
    first = db.scalar(select(LoreEntry).where(LoreEntry.title == "La fondation"))
    assert first is not None
    first_id = first.id
    changed = LORE_FILE.replace("bâtie sur un ossuaire", "bâtie sur la pierre").replace(
        """[[stories.parts]]
title = "Les temps oubliés"
era = "siecles-oublies"
text = "Des sorciers solitaires tenaient la montagne."
""",
        "",
    )
    assert _import(db, _write(tmp_path, changed)) == ["unchanged", "updated", "unchanged"]
    db.expire_all()
    story = db.scalar(select(LoreStory).where(LoreStory.key == "histoire-de-test"))
    assert story is not None
    parts = service.story_parts(db, story, service.DM_SCOPE)
    assert [(part.id, part.text) for part in parts] == [
        (first_id, "Secret de fondation : la ville fut bâtie sur la pierre.")
    ]


def test_dry_run_writes_nothing(db: Session, tmp_path: Path) -> None:
    _place(db)
    groups = db.scalar(select(func.count()).select_from(LoreGroup))
    assert _import(db, _write(tmp_path), dry_run=True) == ["created", "created", "created"]
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(LoreStory)) == 0
    assert db.scalar(select(func.count()).select_from(Artefact)) == 0
    # lore_groups is not truncated between tests (tests/conftest.py): compare counts.
    assert db.scalar(select(func.count()).select_from(LoreGroup)) == groups


def test_unknown_references_fail_together(db: Session, tmp_path: Path) -> None:
    text = LORE_FILE.replace('legend = "histoire-de-test"', 'legend = "inconnue"')
    with pytest.raises(LoreFileError) as error:
        _import(db, _write(tmp_path, text))
    message = str(error.value)
    assert "unknown place « ville-essai »" in message
    assert "unknown legend « inconnue »" in message
    assert db.scalar(select(func.count()).select_from(LoreStory)) == 0


def test_unknown_key_and_missing_text_are_refused(tmp_path: Path) -> None:
    with pytest.raises(LoreFileError, match="unknown key"):
        load_lore_file(_write(tmp_path, LORE_FILE.replace('kind = "legende"', 'genre = "x"')))
    broken = '[[stories]]\nkey = "sans-texte"\ntitle = "T"\n[[stories.parts]]\ntitle = "P"\n'
    with pytest.raises(LoreFileError, match="text is required"):
        load_lore_file(_write(tmp_path, broken))


def test_wa_lore_rows_are_never_touched(db: Session, tmp_path: Path) -> None:
    _place(db)
    article = make_article(db, "Anneau d'essai", template_type="item")
    wa_story = LoreStory(kind="legende", title="Depuis World Anvil", wa_article_id=article.wa_id)
    wa_artefact = Artefact(wa_article_id=article.wa_id, rarity="Rare")
    db.add_all([wa_story, wa_artefact])
    db.commit()
    _import(db, _write(tmp_path))
    db.expire_all()
    assert db.get(LoreStory, wa_story.id).title == "Depuis World Anvil"
    assert db.get(Artefact, wa_artefact.id).key is None
    assert db.scalar(select(func.count()).select_from(LoreStory)) == 3
    cards = service.artefact_cards(db, service.DM_SCOPE)
    assert [card.title for card in cards] == ["Anneau d'essai", "Le Sceau d'Essai"]


def test_cli_dry_run_and_import(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _place(db)
    _write(tmp_path)
    assert cli_main(["import-lore", str(tmp_path), "--dry-run"]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert cli_main(["import-lore", str(tmp_path)]) == 0
    assert "3 created" in capsys.readouterr().out
    assert cli_main(["import-lore", str(tmp_path / "absent")]) == 1


def test_dm_views_list_app_lore(db: Session, client: TestClient, tmp_path: Path) -> None:
    _place(db)
    make_user(db, "maitre", role=Role.DM)
    _import(db, _write(tmp_path))
    login(client, "maitre")
    story = db.scalar(select(LoreStory).where(LoreStory.key == "histoire-de-test"))
    assert story is not None
    legends = client.get("/mj/articles?section=lore&vue=legendes").text
    assert "L&#39;histoire de la Ville d&#39;Essai" in legends
    assert "Le Registre d&#39;Essai" in client.get("/mj/articles?section=lore&vue=ouvrages").text
    artefacts = client.get("/mj/articles?section=lore&vue=artefacts").text
    assert "Le Sceau d&#39;Essai" in artefacts and "/mj/lore/artefacts/sceau-de-test" in artefacts
    assert "Ville d&#39;Essai" in client.get("/mj/articles?section=lore&vue=frise").text
    page = client.get(f"/mj/lore/recits/{story.id}")
    assert page.status_code == 200
    assert "Secret de fondation" in page.text and "/mj/lieux/ville-essai" in page.text
    sceau = client.get("/mj/lore/artefacts/sceau-de-test")
    assert sceau.status_code == 200
    assert "Note cachée du sceau" in sceau.text and "Le Registre d&#39;Essai" in sceau.text
    assert client.get("/mj/lore/artefacts/absent").status_code == 404


def test_players_see_nothing_of_app_lore(db: Session, client: TestClient, tmp_path: Path) -> None:
    _place(db)
    player = make_user(db, "zilvra")
    article = make_article(db, "Zilvra")
    make_character(db, "Zilvra", player, main=article)
    _import(db, _write(tmp_path))
    for row in db.scalars(select(LoreStory)):
        row.gm_only = False
    for row in db.scalars(select(Artefact)):
        row.gm_only = False
    db.commit()
    story = db.scalar(select(LoreStory).where(LoreStory.key == "histoire-de-test"))
    assert story is not None
    login(client, "zilvra")
    for view in ("legendes", "ouvrages", "artefacts", "frise", ""):
        html = client.get(f"/joueur/articles?section=lore&vue={view}").text
        assert "Essai" not in html
        assert "Secret de fondation" not in html
    assert client.get(f"/joueur/lore/recits/{story.id}").status_code == 404
    assert client.get("/mj/lore/artefacts/sceau-de-test").status_code == 404
