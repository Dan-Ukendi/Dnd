"""App organisations (0044): import, fiche pages, hierarchy, territory, visibility, listing.

Every name here is invented for the tests; no World Anvil article is needed anywhere except in
the tests of the optional legacy link.
"""

import copy
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import (
    FicheSection,
    Npc,
    NpcRole,
    Organisation,
    Place,
    Position,
    Role,
    WaArticle,
)
from app.services import organisations as service
from app.services.access import dm_render_context
from app.services.structure_import import import_structures
from app.services.structures import Viewer, _World, build_structure
from tests.factories import bare_numbers, login, make_article, make_user

DATA: dict[str, Any] = {
    "organisations": [
        {
            "key": "cour-test",
            "name": "Court of the Test",
            "kind": "Court",
            "tagline": "The ruler's household and officers.",
            "place": "palais-test",
            "description": "The Court rules the city.\n\nIt meets at dawn.",
            "gm_notes": "The Court is bankrupt.",
        },
        {
            "key": "garde-test",
            "name": "Guard of the Test",
            "kind": "Order",
            "parent": "cour-test",
            "sections": [
                {"title": "Customs", "text": "The Guard salutes with the left hand."},
                {"title": "Hooks", "text": "The captain takes bribes.", "visibility": "mj"},
                {"title": "Secrets", "text": "The armoury is empty."},
            ],
        },
    ],
    "places": [
        {"key": "ville-test", "name": "Testville", "kind": "ville"},
        {
            "key": "palais-test",
            "name": "The Test Palace",
            "kind": "batiment",
            "parent": "ville-test",
            "owner_key": "cour-test",
        },
        {
            "key": "caserne-test",
            "name": "The Test Barracks",
            "kind": "batiment",
            "parent": "ville-test",
            "owner_key": "garde-test",
        },
    ],
    "npcs": [
        {
            "key": "khan-test",
            "name": "Ruler Altan",
            "organisation_key": "cour-test",
            "place": "palais-test",
        },
        {"key": "chambellan-test", "name": "Chamberlain Bold", "organisation_key": "cour-test"},
        {"key": "capitaine-test", "name": "Captain Chuluun", "organisation_key": "garde-test"},
    ],
    "roles": [
        {"key": "gardes-test", "name": "Test Guards", "organisation_key": "garde-test"},
    ],
    "positions": [
        {
            "key": "cour-test-khan",
            "organisation_key": "cour-test",
            "npc": "khan-test",
            "title": "Ruler",
            "head": True,
            "site": "palais-test",
        },
        {
            "key": "cour-test-chambellan",
            "organisation_key": "cour-test",
            "npc": "chambellan-test",
            "title": "Chamberlain",
            "superior": "cour-test-khan",
            "site": "palais-test",
            "gm_notes": "Spies for the Guard.",
        },
        {
            "key": "cour-test-scribe",
            "organisation_key": "cour-test",
            "name": "Scribe Dorj",
            "title": "Scribe",
            "superior": "cour-test-chambellan",
        },
        {
            "key": "cour-test-cuisinier",
            "organisation_key": "cour-test",
            "name": "Cook Erdene",
            "title": "Cook",
            "staff": True,
        },
        {
            "key": "garde-test-capitaine",
            "organisation_key": "garde-test",
            "npc": "capitaine-test",
            "title": "Captain",
            "head": True,
            "site": "caserne-test",
        },
        {
            "key": "garde-test-soldats",
            "organisation_key": "garde-test",
            "npc_role": "gardes-test",
            "title": "Soldiers",
            "group": True,
            "superior": "garde-test-capitaine",
        },
    ],
}


def documents() -> list[tuple[str, dict[str, Any]]]:
    return [("orgs.toml", copy.deepcopy(DATA))]


def run_import(db: Session, docs: list[tuple[str, dict[str, Any]]] | None = None, **kwargs: Any):
    lines = import_structures(db, docs if docs is not None else documents(), **kwargs)
    db.expire_all()
    return lines


def statuses(lines: list[Any]) -> dict[str, str]:
    return {line.label: line.status for line in lines if line.status != "warning"}


def count(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model))


def failed(lines: list[Any], message: str) -> bool:
    return any(line.failed and message in line.detail for line in lines)


def reveal(db: Session, *models: type) -> None:
    for model in models or (Organisation, Place, Position, Npc):
        db.execute(update(model).values(visibility="joueurs"))
    db.commit()
    db.expire_all()


@pytest.fixture
def dm(db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "alice")


# --- import -------------------------------------------------------------------------------


def test_a_file_without_any_world_anvil_title_imports_on_an_empty_wa_cache(db: Session) -> None:
    assert count(db, WaArticle) == 0
    lines = run_import(db)
    assert not any(line.failed for line in lines), lines
    found = statuses(lines)
    assert found["organisation cour-test"] == "created"
    assert found["organisation garde-test"] == "created"
    assert found["place palais-test"] == "created"
    assert found["position cour-test-khan"] == "created"
    court = service.get_organisation(db, "cour-test")
    guard = service.get_organisation(db, "garde-test")
    palace = db.scalar(select(Place).where(Place.key == "palais-test"))
    assert (court.name, court.kind, court.visibility) == ("Court of the Test", "Court", "mj")
    assert court.place_id == palace.id and court.wa_article_id is None
    assert guard.parent_id == court.id
    assert palace.app_owner_id == court.id and palace.owner_id is None
    assert palace.source_article_id is None
    khan = db.scalar(select(Position).where(Position.key == "cour-test-khan"))
    assert khan.app_organisation_id == court.id
    assert khan.organisation_id is None and khan.place_id is None
    assert khan.site_id == palace.id
    npc = db.scalar(select(Npc).where(Npc.key == "capitaine-test"))
    assert npc.app_organisation_id == guard.id
    sections = db.scalars(
        select(FicheSection)
        .where(FicheSection.organisation_id == guard.id)
        .order_by(FicheSection.position)
    ).all()
    assert [(row.title, row.visibility) for row in sections] == [
        ("Customs", "joueurs"),
        ("Hooks", "mj"),
        ("Secrets", "mj"),
    ]


def test_import_is_idempotent_and_reports_updates(db: Session) -> None:
    run_import(db)
    again = statuses(run_import(db))
    assert set(again.values()) == {"unchanged"}, again
    docs = documents()
    docs[0][1]["organisations"][0]["tagline"] = "A new subtitle."
    docs[0][1]["organisations"][1]["sections"][0]["text"] = "A new custom."
    changed = statuses(run_import(db, docs))
    assert changed["organisation cour-test"] == "updated"
    assert changed["organisation garde-test"] == "updated"
    assert changed["place palais-test"] == "unchanged"
    assert service.get_organisation(db, "cour-test").tagline == "A new subtitle."
    assert count(db, Organisation) == 2


def test_dry_run_writes_nothing(db: Session) -> None:
    lines = run_import(db, dry_run=True)
    assert all("[dry run]" in line.detail for line in lines)
    assert not any(line.failed for line in lines)
    assert (count(db, Organisation), count(db, Place), count(db, Position)) == (0, 0, 0)


@pytest.mark.parametrize(
    ("section", "index", "change", "message"),
    [
        ("organisations", 0, {"colour": "red"}, "unknown fields"),
        ("organisations", 0, {"name": ""}, "'name' is required"),
        ("organisations", 0, {"kind": "x" * 41}, "longer than 40"),
        ("organisations", 0, {"visibility": "public"}, "visibility must be"),
        ("organisations", 1, {"parent": "nulle-part"}, "unknown key 'nulle-part'"),
        ("organisations", 0, {"parent": "garde-test"}, "cycle"),
        ("organisations", 0, {"parent": "cour-test"}, "itself"),
        ("organisations", 0, {"place": "nulle-part"}, "unknown place 'nulle-part'"),
        ("organisations", 0, {"article": "No Such Article"}, "not found"),
        ("positions", 0, {"organisation_key": "nulle-part"}, "unknown organisation"),
        ("positions", 0, {"organisation": "Some Title"}, "exactly one"),
        ("positions", 0, {"place": "palais-test"}, "exactly one"),
        ("positions", 4, {"superior": "cour-test-khan"}, "same organisation"),
        ("positions", 1, {"household": "owner"}, "only allowed on a position attached to a place"),
        ("npcs", 0, {"organisation": "Some Title"}, "only one of 'organisation'"),
        ("npcs", 0, {"organisation_key": "nulle-part"}, "unknown organisation"),
        ("roles", 0, {"organisation_id": "abc"}, "only one of 'organisation'"),
        ("places", 1, {"owner": "Some Title"}, "only one of 'owner'"),
        ("places", 1, {"owner_key": "nulle-part"}, "unknown organisation"),
        ("places", 0, {"anchor": "Somewhere"}, "'anchor' needs a 'source'"),
    ],
)
def test_invalid_files_are_rejected_as_a_whole(
    db: Session, section: str, index: int, change: dict[str, str], message: str
) -> None:
    docs = documents()
    docs[0][1][section][index].update(change)
    lines = run_import(db, docs)
    assert failed(lines, message), lines
    assert (count(db, Organisation), count(db, Place), count(db, Position)) == (0, 0, 0)


def test_previous_keys_rename_an_organisation_in_place(db: Session) -> None:
    run_import(db)
    before = service.get_organisation(db, "cour-test").id
    docs = documents()
    text = repr(docs[0][1]).replace("'cour-test'", "'cour-renommee'")
    renamed = eval(text)  # noqa: S307 - the test's own literal data
    renamed["organisations"][0]["previous_keys"] = ["cour-test"]
    lines = run_import(db, [("orgs.toml", renamed)])
    assert not any(line.failed for line in lines), lines
    assert any("renamed from 'cour-test'" in line.detail for line in lines)
    assert service.get_organisation(db, "cour-test") is None
    assert service.get_organisation(db, "cour-renommee").id == before
    assert count(db, Organisation) == 2
    khan = db.scalar(select(Position).where(Position.key == "cour-test-khan"))
    assert khan.app_organisation_id == before


def test_references_resolve_against_the_database(db: Session) -> None:
    run_import(db)
    later = {
        "organisations": [{"key": "guilde-test", "name": "Test Guild", "parent": "cour-test"}],
        "positions": [
            {"key": "guilde-test-maitre", "organisation_key": "guilde-test", "name": "Master"}
        ],
        "npcs": [{"key": "apprenti-test", "name": "Apprentice", "organisation_key": "garde-test"}],
    }
    lines = run_import(db, [("later.toml", later)])
    assert not any(line.failed for line in lines), lines
    guild = service.get_organisation(db, "guilde-test")
    assert guild.parent_id == service.get_organisation(db, "cour-test").id
    assert count(db, Organisation) == 3


def test_prune_removes_the_organisations_missing_from_the_files(db: Session) -> None:
    run_import(db)
    docs = documents()
    data = docs[0][1]
    data["organisations"] = data["organisations"][:1]
    data["places"] = [row for row in data["places"] if row["key"] != "caserne-test"]
    data["npcs"] = [row for row in data["npcs"] if row["key"] != "capitaine-test"]
    data["roles"] = []
    data["positions"] = [row for row in data["positions"] if row["key"].startswith("cour")]
    kept = statuses(run_import(db, docs))
    assert "organisation garde-test" not in kept and count(db, Organisation) == 2
    lines = run_import(db, docs, prune=True)
    assert statuses(lines)["organisation garde-test"] == "removed"
    assert count(db, Organisation) == 1
    data["positions"][0]["organisation_key"] = "garde-test"
    refused = run_import(db, docs, prune=True)
    assert failed(refused, "unknown organisation") or failed(refused, "would be pruned")


def test_cli_imports_an_organisation_file(db: Session, tmp_path: Path) -> None:
    path = tmp_path / "orgs.toml"
    path.write_text(
        '[[organisations]]\nkey = "seule"\nname = "Lone Order"\nkind = "Order"\n\n'
        '[[organisations.sections]]\ntitle = "Customs"\ntext = "None."\n\n'
        '[[positions]]\nkey = "seule-chef"\norganisation_key = "seule"\nname = "The Head"\n'
        "head = true\n",
        encoding="utf-8",
    )
    assert cli_main(["import-structures", str(path), "--dry-run"]) == 0
    assert count(db, Organisation) == 0
    assert cli_main(["import-structures", str(path)]) == 0
    assert count(db, Organisation) == 1 and count(db, Position) == 1


def test_a_row_never_carries_both_owners(db: Session) -> None:
    run_import(db)
    article = make_article(db, "Legacy Order", template_type="organization")
    for model, column, legacy in (
        (Position, "app_organisation_id", "organisation_id"),
        (Npc, "app_organisation_id", "organisation_id"),
        (Place, "app_owner_id", "owner_id"),
    ):
        row = db.scalar(select(model).where(getattr(model, column).is_not(None)))
        with pytest.raises(IntegrityError):
            db.execute(
                update(model).where(model.id == row.id).values({legacy: article.wa_id}),
            )
        db.rollback()


# --- pages --------------------------------------------------------------------------------


def test_dm_page_has_the_article_territory_and_hierarchy(
    client: TestClient, db: Session, dm: None
) -> None:
    run_import(db)
    login(client, "maitre")
    response = client.get("/mj/organisations/cour-test")
    assert response.status_code == 200
    page = response.text
    assert ">Article</button>" in page
    assert ">Territory</button>" in page and ">Hierarchy</button>" in page
    assert 'id="structure-territoire"' in page and 'id="structure-hierarchie"' in page
    assert "Court of the Test" in page and "The ruler&#39;s household and officers." in page
    assert '<span class="pill">Court</span>' in page and "DM Only" in page
    assert "The Court rules the city." in page and "It meets at dawn." in page
    assert "The Court is bankrupt." in page
    # territory: the palace it owns, not the barracks of the Guard
    assert "The Test Palace" in page and "The Test Barracks" not in page
    # hierarchy: the whole chain down to the last post; staff apart, under « Staff »
    assert 'role="tree"' in page and "Top</h3>" in page
    assert "Ruler Altan" in page and "Chamberlain Bold" in page
    assert "Scribe Dorj" in page and "on the place page" not in page
    staff = page[page.index('id="hierarchie-personnel"') :]
    assert "Cook Erdene" in staff and "Scribe Dorj" not in staff
    assert 'href="/mj/pnj/khan-test"' in page
    assert 'href="/mj/lieux/palais-test"' in page
    # the organisations inside, and the seat
    assert 'href="/mj/organisations/garde-test"' in page and "Guard of the Test" in page
    assert "Seat" in page
    assert bare_numbers(page) == []
    guard = client.get("/mj/organisations/garde-test").text
    assert 'href="/mj/organisations/cour-test"' in guard and "Part of" in guard
    assert "The Guard salutes with the left hand." in guard
    assert "The captain takes bribes." in guard and "The armoury is empty." in guard
    assert "Captain Chuluun" in guard and "Test Guards" in guard
    assert "The Test Barracks" in guard and "The Test Palace" not in guard
    assert client.get("/mj/organisations/nulle-part").status_code == 404
    assert client.get("/mj/organisations/Bad_Key").status_code == 404


def test_visitors_are_sent_to_the_login_and_players_get_a_404_while_hidden(
    client: TestClient, db: Session, dm: None
) -> None:
    run_import(db)
    visitor = client.get("/mj/organisations/cour-test", follow_redirects=False)
    assert visitor.status_code == 303
    login(client, "alice")
    assert client.get("/mj/organisations/cour-test").status_code == 404
    assert client.get("/joueur/organisations/cour-test").status_code == 404
    assert client.get("/joueur/organisations/garde-test").status_code == 404


def test_a_revealed_organisation_shows_no_dm_text_to_a_player(
    client: TestClient, db: Session, dm: None
) -> None:
    run_import(db)
    db.execute(
        update(Organisation).where(Organisation.key == "garde-test").values(visibility="joueurs")
    )
    db.execute(
        update(Organisation)
        .where(Organisation.key == "garde-test")
        .values(gm_notes="The Guard plots a coup.")
    )
    db.commit()
    login(client, "alice")
    response = client.get("/joueur/organisations/garde-test")
    assert response.status_code == 200
    page = response.text
    assert "Guard of the Test" in page and "The Guard salutes with the left hand." in page
    assert "The captain takes bribes." not in page and "The armoury is empty." not in page
    assert "Hooks" not in page and "Secrets" not in page
    assert "The Guard plots a coup." not in page and "DM Only" not in page
    # the parent is still hidden: no link, no name
    assert "Court of the Test" not in page and "/organisations/cour-test" not in page
    # positions, NPCs and places are still `mj`: nothing of them shows
    assert "Captain Chuluun" not in page and "The Test Barracks" not in page
    assert "/mj/" not in page
    assert client.get("/joueur/organisations/cour-test").status_code == 404
    reveal(db)
    page = client.get("/joueur/organisations/garde-test").text
    assert "Captain Chuluun" in page and 'href="/joueur/pnj/capitaine-test"' in page
    assert "The Test Barracks" in page and 'href="/joueur/lieux/caserne-test"' in page
    assert 'href="/joueur/organisations/cour-test"' in page
    court = client.get("/joueur/organisations/cour-test").text
    assert "The Court is bankrupt." not in court and "Spies for the Guard." not in court
    assert "/mj/" not in court and "DM Only" not in court
    assert bare_numbers(court) == []


def test_people_and_places_link_to_their_organisation(
    client: TestClient, db: Session, dm: None
) -> None:
    run_import(db)
    login(client, "maitre")
    npc = client.get("/mj/pnj/capitaine-test").text
    assert 'href="/mj/organisations/garde-test"' in npc and "Organization" in npc
    role = client.get("/mj/roles/gardes-test").text
    assert 'href="/mj/organisations/garde-test"' in role
    palace = client.get("/mj/lieux/palais-test").text
    assert 'href="/mj/organisations/cour-test"' in palace and "Owner" in palace
    assert "Ruler Altan" in palace  # the Court's officers who sit in the palace
    city = client.get("/mj/lieux/ville-test").text
    assert "People by Organization" in city
    assert 'href="/mj/organisations/cour-test"' in city
    assert 'href="/mj/organisations/garde-test"' in city
    assert "Ruler Altan" in city and "Captain Chuluun" in city
    login(client, "alice")
    reveal(db, Place, Position, Npc)
    # the organisations are still hidden: their people are too, and nothing names them
    city = client.get("/joueur/lieux/ville-test")
    assert city.status_code == 404  # no accessible article nor revealed owner leads there
    reveal(db)
    city = client.get("/joueur/lieux/ville-test")
    assert city.status_code == 404  # the city itself has no owner and no article
    palace = client.get("/joueur/lieux/palais-test").text
    assert 'href="/joueur/organisations/cour-test"' in palace
    assert "/mj/" not in palace


def test_a_post_shows_its_stat_block_and_headcount_to_the_dm_only(
    client: TestClient, db: Session, dm: None
) -> None:
    docs = documents()
    data = docs[0][1]
    data["statblocks"] = [{"key": "test-sentry", "n": "Test Sentry", "ac": 12, "hp": 9}]
    data["roles"][0] |= {"statblock": "test-sentry", "headcount": "about 30"}
    data["positions"].append(
        {
            "key": "garde-test-recrues",
            "organisation_key": "garde-test",
            "npc_role": "gardes-test",
            "name": "Test Recruits",
            "title": "Recruits",
            "group": True,
            "superior": "garde-test-soldats",
        }
    )
    run_import(db, docs)
    login(client, "maitre")
    page = client.get("/mj/organisations/garde-test").text
    # captain -> soldiers -> recruits: the whole chain, each generic post with its stat block
    assert page.index("Captain Chuluun") < page.index("Test Guards") < page.index("Test Recruits")
    assert page.count("Stat Block: Test Sentry") == 2
    assert page.count("Headcount: about 30") == 2
    assert 'href="/mj/roles/gardes-test"' in page
    assert 'aria-expanded="true"' not in page
    reveal(db, Organisation, Place, Position, Npc, NpcRole)
    login(client, "alice")
    player = client.get("/joueur/organisations/garde-test")
    assert player.status_code == 200
    assert "Test Guards" in player.text
    assert "Stat Block" not in player.text and "Test Sentry" not in player.text
    assert "Headcount" not in player.text


def test_hierarchy_tree_and_territory_of_the_service(db: Session, dm: None) -> None:
    run_import(db)
    page = service.build_page(db, "cour-test", Viewer(dm=True), dm_render_context(db))
    hierarchy = page.structure.hierarchy
    assert [node.member.name for node in hierarchy.heads] == ["Ruler Altan"]
    head = hierarchy.heads[0]
    assert [node.member.name for node in head.children] == ["Chamberlain Bold"]
    # the whole chain is built, down to the last post
    assert head.children[0].hidden == 0 and len(head.children[0].children) == 1
    assert head.site == "The Test Palace" and head.site_href == "/mj/lieux/palais-test"
    assert [node.member.name for node in hierarchy.staff] == ["Cook Erdene"]
    assert hierarchy.orphans == []
    territory = page.structure.territory
    assert [card.key for card in territory.cards] == ["palais-test"]
    assert territory.total == 1
    assert page.structure.title == "Court of the Test" and page.structure.article is None
    assert page.seat.href == "/mj/lieux/palais-test"
    assert [child.key for child in page.children] == ["garde-test"]
    player = service.build_page(db, "cour-test", Viewer(dm=False), dm_render_context(db))
    assert player is None
    # the palace page keeps the full local hierarchy, three levels deep
    assert service.build_page(db, "nulle-part", Viewer(dm=True), dm_render_context(db)) is None


def test_section_entries_list_and_search(db: Session, dm: None) -> None:
    run_import(db)
    cards = service.section_entries(db, Viewer(dm=True))
    assert [card.key for card in cards] == ["cour-test", "garde-test"]
    court, guard = cards
    assert court.href == "/mj/organisations/cour-test" and court.kind == "Court"
    assert court.tagline == "The ruler's household and officers."
    assert court.visibility == "mj" and court.members == 4
    assert guard.parent == "Court of the Test"
    assert [card.key for card in service.section_entries(db, Viewer(dm=True), "guard")] == [
        "garde-test"
    ]
    assert [card.key for card in service.section_entries(db, Viewer(dm=True), "COURT")] == [
        "cour-test",
        "garde-test",
    ][:1]
    assert service.section_entries(db, Viewer(dm=True), "zzz") == []
    assert service.section_entries(db, Viewer(dm=False)) == []
    db.execute(
        update(Organisation).where(Organisation.key == "garde-test").values(visibility="joueurs")
    )
    db.commit()
    shown = service.section_entries(db, Viewer(dm=False))
    assert [(card.key, card.href, card.visibility, card.parent) for card in shown] == [
        ("garde-test", "/joueur/organisations/garde-test", "", "")
    ]


# --- the optional legacy World Anvil link ---------------------------------------------------


def test_an_organisation_with_a_legacy_article_is_served_by_the_app_path(
    client: TestClient, db: Session, dm: None
) -> None:
    article = make_article(db, "Legacy Order", template_type="organization")
    data = {
        "organisations": [
            {"key": "ordre-herite", "name": "Legacy Order", "article": "Legacy Order"}
        ],
        "places": [
            {
                "key": "fort-herite",
                "name": "Legacy Fort",
                "kind": "batiment",
                "owner": "Legacy Order",
            }
        ],
        "positions": [
            # the old spelling (WA title) and the new one (key) are the same organisation
            {
                "key": "herite-chef",
                "organisation": "Legacy Order",
                "name": "Old Head",
                "head": True,
            },
            {"key": "herite-second", "organisation_key": "ordre-herite", "name": "New Second"},
        ],
    }
    lines = run_import(db, [("legacy.toml", data)])
    assert not any(line.failed for line in lines), lines
    organisation = service.get_organisation(db, "ordre-herite")
    assert organisation.wa_article_id == article.wa_id
    world = _World(db, Viewer(dm=True), None)
    old = db.scalar(select(Position).where(Position.key == "herite-chef"))
    new = db.scalar(select(Position).where(Position.key == "herite-second"))
    assert old.organisation_id == article.wa_id and old.app_organisation_id is None
    assert world.owner_of(old) == world.owner_of(new) == world.owner(wa_id=article.wa_id)
    assert world.owner_of(old).organisation_id == organisation.id
    page = service.build_page(db, "ordre-herite", Viewer(dm=True), dm_render_context(db))
    names = {
        node.member.name
        for node in [*page.structure.hierarchy.heads, *page.structure.hierarchy.orphans]
    }
    assert names == {"Old Head", "New Second"}
    assert [card.key for card in page.structure.territory.cards] == ["fort-herite"]
    # the World Anvil fiche of that article goes through the same owner
    structure = build_structure(db, article, Viewer(dm=True), dm_render_context(db))
    assert structure.hierarchy.total == 2 and structure.territory.total == 1
    login(client, "maitre")
    fort = client.get("/mj/lieux/fort-herite").text
    assert 'href="/mj/organisations/ordre-herite"' in fort
    assert service.article_organisation_keys(db) == {article.wa_id: "ordre-herite"}
    # players: the app row decides, not the article's sharing
    assert service.build_page(db, "ordre-herite", Viewer(dm=False), dm_render_context(db)) is None


def test_two_organisations_cannot_claim_the_same_article(db: Session) -> None:
    make_article(db, "Legacy Order", template_type="organization")
    data = {
        "organisations": [
            {"key": "un", "name": "One", "article": "Legacy Order"},
            {"key": "deux", "name": "Two", "article": "Legacy Order"},
        ]
    }
    assert failed(run_import(db, [("legacy.toml", data)]), "article already used")


# --- migration ----------------------------------------------------------------------------


def test_migration_0044_downgrades_and_upgrades(db: Session) -> None:
    run_import(db)
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    db.rollback()
    db.close()
    bind = db.get_bind()
    command.downgrade(config, "0043")
    try:
        inspector = inspect(bind)
        assert "organisations" not in inspector.get_table_names()
        columns = {column["name"] for column in inspector.get_columns("positions")}
        assert "app_organisation_id" not in columns
        assert "app_owner_id" not in {c["name"] for c in inspector.get_columns("places")}
        assert "organisation_id" not in {c["name"] for c in inspector.get_columns("fiche_sections")}
        with bind.connect() as connection:
            left = connection.exec_driver_sql("SELECT count(*) FROM positions").scalar()
        assert left == 0  # positions of an app organisation cannot outlive it
    finally:
        command.upgrade(config, "head")
    inspector = inspect(bind)
    assert "organisations" in inspector.get_table_names()
    checks = {check["name"] for check in inspector.get_check_constraints("positions")}
    assert "ck_positions_attachment" in checks
    assert {check["name"] for check in inspector.get_check_constraints("places")} >= {
        "ck_places_owner"
    }


# --- the Organisation section ---------------------------------------------------------------


def test_the_organisation_section_lists_app_organisations(
    client: TestClient, db: Session, dm: None
) -> None:
    article = make_article(db, "Legacy Order", template_type="organization")
    other = make_article(db, "Plain Guild", template_type="organization")
    run_import(db)
    run_import(
        db,
        [
            (
                "legacy.toml",
                {
                    "organisations": [
                        {"key": "ordre-herite", "name": "Legacy Order", "article": "Legacy Order"}
                    ]
                },
            )
        ],
    )
    login(client, "maitre")
    page = client.get("/mj/articles?section=organisation").text
    assert 'data-app-organisation="cour-test"' in page
    assert 'href="/mj/organisations/garde-test"' in page
    assert "The ruler&#39;s household and officers." in page
    # the World Anvil organisations stay; the one served by an app fiche shows once
    assert f"/mj/articles/{other.wa_id}" in page
    assert f"/mj/articles/{article.wa_id}" not in page
    assert page.count("Legacy Order</h3>") == 1 and 'data-app-organisation="ordre-herite"' in page
    assert bare_numbers(page) == []
    found = client.get("/mj/articles?section=organisation&q=guard").text
    assert 'data-app-organisation="garde-test"' in found
    assert 'data-app-organisation="cour-test"' not in found
    partial = client.get(
        "/mj/articles?section=organisation&q=guard",
        headers={"HX-Request": "true", "HX-Target": "article-results"},
    ).text
    # the Organisation section keeps its cards inside the results block (no out-of-band part)
    assert 'id="article-results"' in partial and 'hx-swap-oob="true"' not in partial
    assert 'data-app-organisation="garde-test"' in partial and "<html" not in partial
    everything = client.get("/mj/articles?q=court").text
    assert 'data-app-organisation="cour-test"' in everything
    archive_partial = client.get(
        "/mj/articles?q=court", headers={"HX-Request": "true", "HX-Target": "article-results"}
    ).text
    assert 'hx-swap-oob="true"' in archive_partial
    assert 'data-app-organisation="cour-test"' in archive_partial
    assert "data-app-organisation" not in client.get("/mj/articles").text
    assert "data-app-organisation" not in client.get("/mj/articles?section=lore").text
    # players: nothing while hidden, then only the revealed one
    login(client, "alice")
    hidden = client.get("/joueur/articles?section=organisation").text
    assert "data-app-organisation" not in hidden and "Court of the Test" not in hidden
    db.execute(
        update(Organisation).where(Organisation.key == "garde-test").values(visibility="joueurs")
    )
    db.commit()
    shown = client.get("/joueur/articles?section=organisation").text
    assert 'href="/joueur/organisations/garde-test"' in shown
    assert "cour-test" not in shown and "Court of the Test" not in shown
    assert "DM Only" not in shown and "/mj/" not in shown


def test_an_npc_card_names_its_organisation(client: TestClient, db: Session, dm: None) -> None:
    article = make_article(db, "Plain Guild", template_type="organization")
    docs = documents()
    docs[0][1]["npcs"].append({"key": "ancien-test", "name": "Elder Gan", "title": "Elder"})
    docs[0][1]["npcs"][-1]["organisation_id"] = article.wa_id
    docs[0][1]["npcs"][2]["title"] = "Captain"
    run_import(db, docs)
    login(client, "maitre")
    page = client.get("/mj/articles?section=personnage&tag=lore").text
    assert "Captain · Guard of the Test" in page  # an app organisation
    assert "Elder · Plain Guild" in page  # a World Anvil one, the same way
    assert '<p class="card__subtitle">Court of the Test</p>' in page  # no title: the name alone


# --- the landing view of the Organisation section: groups by territory ----------------------


LANDING: dict[str, Any] = {
    "places": [
        {"key": "pays-test", "name": "Le Pays du Test", "kind": "territoire"},
        {"key": "ville-a", "name": "Alphaville", "kind": "ville", "parent": "pays-test"},
        {"key": "fort-a", "name": "Fort A", "kind": "batiment", "parent": "ville-a"},
        {
            "key": "enclave-test",
            "name": "Enclave du Test",
            "kind": "territoire",
            "parent": "pays-test",
            "enclave": True,
        },
        {"key": "autre-pays", "name": "Another Land", "kind": "territoire"},
    ],
    "organisations": [
        {
            "key": "zz-ordre",
            "name": "Zeta Order",
            "kind": "Order",
            "place": "fort-a",
            "category": "military",
        },
        {"key": "aa-bras", "name": "Alpha Arm", "parent": "zz-ordre", "category": "military"},
        {
            "key": "mm-clan",
            "name": "Mid Clan",
            "kind": "Clan",
            "place": "enclave-test",
            "category": "noble",
        },
        {
            "key": "nn-faction",
            "name": "North Faction",
            "place": "autre-pays",
            "category": "secret",
        },
        {"key": "ss-sans-lieu", "name": "Seatless Society"},
    ],
    "positions": [
        {"key": "zz-chef", "organisation_key": "zz-ordre", "name": "Head Ana", "head": True},
        {
            "key": "zz-second",
            "organisation_key": "zz-ordre",
            "name": "Second Bo",
            "superior": "zz-chef",
        },
    ],
}


def test_group_cards_by_territory_with_the_parent_before_its_children(db: Session) -> None:
    lines = run_import(db, [("landing.toml", copy.deepcopy(LANDING))])
    assert not any(line.failed for line in lines), lines
    cards = service.section_entries(db, Viewer(dm=True))
    by_key = {card.key: card for card in cards}
    assert (by_key["zz-ordre"].group, by_key["zz-ordre"].city) == ("Le Pays du Test", "Alphaville")
    # no seat: the parent's; an enclave is its own territory; nothing at all: no group
    assert (by_key["aa-bras"].group, by_key["aa-bras"].city) == ("Le Pays du Test", "Alphaville")
    assert (by_key["mm-clan"].group, by_key["mm-clan"].city) == ("Enclave du Test", "")
    assert by_key["ss-sans-lieu"].group == ""
    assert by_key["zz-ordre"].members == 2
    groups = service.group_cards(cards)
    assert [(group.label, [card.key for card in group.cards]) for group in groups] == [
        ("Another Land", ["nn-faction"]),
        ("Enclave du Test", ["mm-clan"]),
        ("Le Pays du Test", ["zz-ordre", "aa-bras"]),  # parent first, whatever the names
        (service.OTHER_GROUP, ["ss-sans-lieu"]),
    ]
    # a player sees no seat that is hidden: the revealed organisation lands in « Other »
    db.execute(update(Organisation).values(visibility="joueurs"))
    db.commit()
    db.expire_all()
    shown = service.group_cards(service.section_entries(db, Viewer(dm=False)))
    assert [group.label for group in shown] == [service.OTHER_GROUP]


def test_the_section_landing_is_a_menu_of_closed_categories(
    client: TestClient, db: Session, dm: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = make_article(db, "Plain Guild", template_type="organization")
    noble = make_article(db, "Mapped House", template_type="organization")
    monkeypatch.setitem(service.ARTICLE_ORGANISATION_CATEGORIES, noble.wa_id, "noble")
    run_import(db, [("landing.toml", copy.deepcopy(LANDING))])
    login(client, "maitre")
    page = client.get("/mj/articles?section=organisation").text
    assert "5 organizations · 2 articles" in page
    labels = [
        "Noble Houses and Clans",
        "Military and Security",
        "Secret Societies",
        "Other Organizations",
    ]
    positions = [
        page.find(f'<span class="orga-category__label">{label}</span>') for label in labels
    ]
    assert -1 not in positions and positions == sorted(positions)
    # empty categories are left out, every fold starts closed
    assert "Governments and Courts" not in page and "Criminal Networks" not in page
    assert page.count('<details class="orga-category"') == 4 and "<details open" not in page
    assert 'class="orga-category" id="organisations-military"' in page
    # counts: military 2 cards, noble 1 card + the mapped article, other 1 card + 1 article
    assert page.count("2 organizations</span>") == 3 and page.count("1 organization</span>") == 1
    # inside a group: parent before its child; the mapped article sits in its category,
    # the unmapped one in « Other », and each shows once
    assert page.find('data-app-organisation="zz-ordre"') < page.find(
        'data-app-organisation="aa-bras"'
    )
    assert page.find("Mapped House</h3>") < page.find("Military and Security")
    assert page.find("Other Organizations") < page.find("Plain Guild</h3>")
    assert page.count("Plain Guild</h3>") == 1 and page.count("Mapped House</h3>") == 1
    assert page.find("Seatless Society") > page.find("Other Organizations")
    assert 'id="organisation-results"' not in page and "World Anvil Articles" not in page
    assert "Part of Zeta Order" in page and "Alphaville" in page and "2 members" in page
    assert page.count('data-app-organisation="zz-ordre"') == 1
    assert 'data-disclosure-all="open"' in page
    assert bare_numbers(page) == []
    assert plain.title in page


def test_a_search_in_the_section_is_flat(client: TestClient, db: Session, dm: None) -> None:
    run_import(db, [("landing.toml", copy.deepcopy(LANDING))])
    login(client, "maitre")
    found = client.get(
        "/mj/articles?section=organisation&q=alpha",
        headers={"HX-Request": "true", "HX-Target": "article-results"},
    ).text
    assert 'data-app-organisation="aa-bras"' in found
    assert 'data-app-organisation="zz-ordre"' not in found
    assert "<details" not in found and "orga-category" not in found


def test_the_fiche_states_its_category(client: TestClient, db: Session, dm: None) -> None:
    run_import(db, [("landing.toml", copy.deepcopy(LANDING))])
    login(client, "maitre")
    page = client.get("/mj/organisations/mm-clan").text
    assert "Category" in page and "Noble Houses and Clans" in page
    assert "Category" not in client.get("/mj/organisations/ss-sans-lieu").text


def test_players_see_the_categories_of_revealed_organisations_only(
    client: TestClient, db: Session, dm: None
) -> None:
    run_import(db, [("landing.toml", copy.deepcopy(LANDING))])
    db.execute(
        update(Organisation).where(Organisation.key == "mm-clan").values(visibility="joueurs")
    )
    db.commit()
    login(client, "alice")
    page = client.get("/joueur/articles?section=organisation").text
    assert 'href="/joueur/organisations/mm-clan"' in page
    assert "Noble Houses and Clans" in page
    for hidden in ("Military and Security", "Secret Societies", "zz-ordre", "Zeta Order"):
        assert hidden not in page
    assert "<details open" not in page and "DM Only" not in page
    assert "1 organization</span>" in page and "5 organizations" not in page
