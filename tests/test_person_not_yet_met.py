"""The person tag « Not Yet Met » (`inconnu`, migration 0045) and the people search of the
Characters section: app NPCs listed and searched with World Anvil persons, never for players."""

from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import ArticleCategory, Npc, Role, WaArticle
from app.services.places.structure_import import import_structures
from tests.factories import login, make_article, make_character, make_user, post_form


def _documents() -> list[tuple[str, dict[str, Any]]]:
    return [
        (
            "ville.toml",
            {
                "places": [
                    {
                        "key": "halte",
                        "name": "La Halte Poussiéreuse",
                        "kind": "batiment",
                        "source": "Le Monde",
                    }
                ]
            },
        ),
        (
            "gens.toml",
            {
                "npcs": [
                    {
                        "key": "aubergiste",
                        "name": "Mönkhzul",
                        "title": "Aubergiste",
                        "place": "halte",
                        "tag": "inconnu",
                        "description": "Elle sert le thé aux muletiers.",
                    },
                    {"key": "sage", "name": "Pürev", "title": "Grand sage", "tag": "lore"},
                ]
            },
        ),
    ]


@pytest.fixture
def people(db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    alice = make_user(db, "alice")
    make_character(db, "Alice", alice, make_article(db, "Alice la voleuse"))
    make_article(db, "Gérard", content="[p]Le barman de la demeure.[/p]")
    make_article(db, "Le Monde", template_type="location")
    lines = import_structures(db, _documents())
    assert not [line for line in lines if line.status == "failed"]
    db.expire_all()


def test_import_accepts_the_new_tag_and_refuses_unknown_ones(db: Session, people: None) -> None:
    assert db.scalar(select(Npc.category).where(Npc.key == "aubergiste")) == "inconnu"
    bad = [("x.toml", {"npcs": [{"key": "x", "name": "X", "tag": "rencontre"}]})]
    lines = import_structures(db, bad, dry_run=True)
    assert any("inconnu" in line.detail for line in lines if line.status == "failed")


def test_database_checks_accept_the_new_tag(db: Session, people: None) -> None:
    article = make_article(db, "Octave")
    db.add(ArticleCategory(wa_id=article.wa_id, category="inconnu"))
    db.commit()
    assert db.get(ArticleCategory, article.wa_id).category == "inconnu"


def test_dm_home_has_a_not_yet_met_tile_and_a_people_search(
    client: TestClient, people: None
) -> None:
    login(client, "maitre")
    page = client.get("/mj/articles?section=personnage").text
    titles = [part.split("</span>")[0] for part in page.split('<span class="tag-tile__title">')[1:]]
    assert titles[-1] == "Not Yet Met"
    assert 'href="/mj/articles?section=personnage&amp;tag=inconnu"' in page
    assert 'id="recherche-personne"' in page

    found = client.get("/mj/articles?section=personnage&q=monkhzul").text
    assert 'href="/mj/pnj/aubergiste"' in found
    assert "Aubergiste · La Halte Poussiéreuse" in found
    assert '<span class="pill pill--inconnu">Not Yet Met</span>' in found
    assert "1 person for" in found
    by_place = client.get("/mj/articles?section=personnage&q=halte poussiereuse").text
    assert 'href="/mj/pnj/aubergiste"' in by_place
    mixed = client.get("/mj/articles?section=personnage&q=a").text
    assert mixed.index("Gérard") < mixed.index("Mönkhzul") < mixed.index("Pürev")


def test_archive_wide_search_finds_app_npcs(client: TestClient, people: None) -> None:
    login(client, "maitre")
    page = client.get("/mj/articles?q=monkhzul").text
    assert 'href="/mj/pnj/aubergiste"' in page
    assert client.get("/mj/articles?q=purev").text.count('href="/mj/pnj/sage"') == 1
    assert 'href="/mj/pnj/aubergiste"' not in client.get("/mj/articles").text


def test_dm_tag_list_mixes_and_filters_people(client: TestClient, people: None) -> None:
    login(client, "maitre")
    page = client.get("/mj/articles?section=personnage&tag=inconnu").text
    assert 'aria-current="true">Not Yet Met</a>' in page
    assert 'href="/mj/pnj/aubergiste"' in page and 'href="/mj/pnj/sage"' not in page
    assert "1 person" in page
    assert '<input type="hidden" name="tag" value="inconnu">' in page
    nothing = client.get("/mj/articles?section=personnage&tag=inconnu&q=dragon").text
    assert "Nobody Found" in nothing


def test_dm_can_tag_a_world_anvil_person_not_yet_met(
    client: TestClient, db: Session, people: None
) -> None:
    article = db.scalar(select(WaArticle).where(WaArticle.title == "Gérard"))
    login(client, "maitre")
    page = client.get(f"/mj/articles/{article.wa_id}").text
    assert ">Not Yet Met</option>" in page
    post_form(
        client,
        f"/mj/articles/{article.wa_id}/tags",
        {"category": "inconnu"},
        f"/mj/articles/{article.wa_id}",
    )
    db.expire_all()
    assert db.get(ArticleCategory, article.wa_id).category == "inconnu"
    listed = client.get("/mj/articles?section=personnage&tag=inconnu").text
    assert "Gérard" in listed


def test_players_never_see_the_new_tag(client: TestClient, people: None) -> None:
    login(client, "alice")
    page = client.get("/joueur/articles?section=personnage").text
    assert "Not Yet Met" not in page and "Mönkhzul" not in page
    assert client.get("/joueur/articles?section=personnage&tag=inconnu").status_code == 404
    assert client.get("/joueur/pnj/aubergiste").status_code == 404


def test_downgrade_files_the_new_tag_under_lore(db: Session, people: None) -> None:
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    db.rollback()
    command.downgrade(config, "0044")
    try:
        category = db.execute(text("SELECT category FROM npcs WHERE key = 'aubergiste'")).scalar()
        assert category == "lore"
    finally:
        db.rollback()
        command.upgrade(config, "head")
