import json
import re
from dataclasses import dataclass

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.models import Place, PlaceVisual, Role, SceneImage, User, WaArticle, WorldCategory
from app.services.places import world as service
from app.services.places.structures import Viewer
from app.services.sync import sync_world
from tests.factories import bare_numbers, login, make_article, make_character, make_user, post_form
from tests.test_sync import WORLD, FakeSource

COUNTRY_RAW = {"articleMetadata": '{ "variant": "country" }'}
SECRET_TEXT = "Le cellier secret du Khan"


@dataclass
class MondeWorld:
    dm: User
    alice: User
    nation: WaArticle
    city: WaArticle
    house: WaArticle
    hidden_shop: WaArticle
    guild: WaArticle
    empire: WaArticle


def _place(
    db: Session,
    key: str,
    kind: str,
    parent: Place | None,
    article: WaArticle | None,
    visibility: str = "joueurs",
) -> Place:
    place = Place(
        key=key,
        name=key,
        kind=kind,
        parent_id=parent.id if parent else None,
        wa_article_id=article.wa_id if article else None,
        visibility=visibility,
    )
    db.add(place)
    db.commit()
    return place


def _categorise(db: Session, article: WaArticle, category: str) -> None:
    db.add(WorldCategory(wa_id=article.wa_id, category=category))
    db.commit()


@pytest.fixture
def world(db: Session) -> MondeWorld:
    dm = make_user(db, "maitre", Role.DM)
    alice = make_user(db, "alice")
    nation = make_article(db, "Le Khaanat", template_type="organization", raw=COUNTRY_RAW)
    city = make_article(db, "La Vallée", template_type="settlement", content="[p]Une cité.[/p]")
    house = make_article(db, "La demeure", template_type="landmark")
    hidden_shop = make_article(
        db, "Le cellier", template_type="landmark", content=f"[p]{SECRET_TEXT}[/p]"
    )
    guild = make_article(db, "La Guilde", template_type="organization")
    empire = make_article(db, "L'Empire", template_type="organization", raw=COUNTRY_RAW)
    for article, category in (
        (nation, "pays"),
        (city, "ville"),
        (house, "batiment"),
        (hidden_shop, "batiment"),
    ):
        _categorise(db, article, category)
    root = _place(db, "khaanat", "territoire", None, nation)
    cite = _place(db, "vallee", "ville", root, city)
    district = _place(db, "quartier", "quartier", cite, None)
    _place(db, "demeure", "batiment", district, house)
    _place(db, "cellier", "batiment", cite, hidden_shop, visibility="mj")
    make_character(db, "Khaetar", alice, extras=[nation, city, house, guild])
    return MondeWorld(dm, alice, nation, city, house, hidden_shop, guild, empire)


def test_section_opens_on_four_tiles_with_counts(client: TestClient, world: MondeWorld) -> None:
    login(client, "maitre")
    page = client.get("/mj/articles?section=monde").text
    tiles = re.findall(r'class="world-tile world-tile--(\w+)', page)
    assert tiles == ["pays", "ville", "batiment", "lieux"]
    assert ">Countries</span>" in page and ">Cities</span>" in page and ">Buildings</span>" in page
    assert ">Places</span>" in page
    assert "1 entry<" in page and "2 entries<" in page and "5 places<" in page
    assert "La Guilde" not in page
    assert bare_numbers(page) == []


def test_category_list_has_bar_search_and_cards(client: TestClient, world: MondeWorld) -> None:
    login(client, "maitre")
    page = client.get("/mj/articles?section=monde&categorie=batiments").text
    assert 'aria-current="true">Buildings</a>' in page
    assert "categorie=pays" in page and "categorie=villes" in page
    assert "La demeure" in page and "Le cellier" in page and "La Vallée" not in page
    found = client.get("/mj/articles?section=monde&categorie=batiments&q=demeure").text
    assert "La demeure" in found and "Le cellier" not in found
    partial = client.get(
        "/mj/articles?section=monde&categorie=batiments&q=zzz",
        headers={"HX-Request": "true", "HX-Target": "monde-results"},
    ).text
    assert partial.lstrip().startswith("<section") and "No buildings" in partial
    assert client.get("/mj/articles?section=monde&categorie=regions").status_code == 404


def test_nations_leave_organisation_and_show_as_pays(client: TestClient, world: MondeWorld) -> None:
    login(client, "maitre")
    organisation = client.get("/mj/articles?section=organisation").text
    assert "La Guilde" in organisation and "Le Khaanat" not in organisation
    fiche = client.get(f"/mj/articles/{world.nation.wa_id}").text
    assert '<span class="pill">Country</span>' in fiche
    assert 'class="pill">Organizations<' not in fiche
    assert "<dd>Organizations</dd>" not in fiche and "<dd>Country</dd>" in fiche
    assert "La Vallée" in fiche and "Établissement" not in fiche


def test_relations_are_links_only_when_written(client: TestClient, world: MondeWorld) -> None:
    login(client, "maitre")
    house = client.get(f"/mj/articles/{world.house.wa_id}").text
    assert f'href="/mj/articles/{world.city.wa_id}"' in house
    assert f'href="/mj/articles/{world.nation.wa_id}"' in house
    city = client.get(f"/mj/articles/{world.city.wa_id}").text
    assert f'href="/mj/articles/{world.house.wa_id}"' in city
    assert f'href="/mj/articles/{world.nation.wa_id}"' in city


def test_city_without_attachment_shows_no_country(db: Session, world: MondeWorld) -> None:
    lonely = make_article(db, "Le hameau", template_type="settlement")
    _categorise(db, lonely, "ville")
    fiche = service.world_fiche(db, lonely, Viewer(dm=True))
    assert fiche.country is None and fiche.buildings == []
    assert fiche.children_empty == "No buildings"


def test_player_sees_only_shared_fiches_and_visible_relations(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    login(client, "alice")
    home = client.get("/joueur/articles?section=monde").text
    assert "Le cellier" not in home
    batiments = client.get("/joueur/articles?section=monde&categorie=batiments").text
    assert "La demeure" in batiments and "Le cellier" not in batiments
    city = client.get(f"/joueur/articles/{world.city.wa_id}").text
    assert f'href="/joueur/articles/{world.house.wa_id}"' in city
    assert "Le cellier" not in city and SECRET_TEXT not in city
    assert "categorie-monde" not in city and "World Category" not in city
    assert client.get(f"/joueur/articles/{world.hidden_shop.wa_id}").status_code == 404
    assert post_form(
        client,
        f"/mj/articles/{world.city.wa_id}/categorie-monde",
        {"category": "pays"},
        "/joueur",
    ).status_code in (303, 403, 404)
    db.expire_all()
    assert db.get(WaArticle, world.city.wa_id).world_category == "ville"


def test_player_relation_hidden_when_place_is_dm_only(db: Session, world: MondeWorld) -> None:
    place = db.scalar(select(Place).where(Place.key == "demeure"))
    place.visibility = "mj"
    db.commit()
    viewer = Viewer(dm=False, accessible=frozenset({world.city.wa_id, world.house.wa_id}))
    fiche = service.world_fiche(db, world.house, viewer)
    assert fiche.city is None and fiche.country is None
    assert service.world_fiche(db, world.city, viewer).buildings == []


def test_dm_changes_the_category_and_sync_never_overwrites_it(db: Session) -> None:
    source = FakeSource()
    nation = "bbbbbbbb-0000-0000-0000-00000000000a"
    city = "bbbbbbbb-0000-0000-0000-00000000000b"
    guild = "bbbbbbbb-0000-0000-0000-00000000000c"
    source.put(
        nation,
        "Le Khaanat",
        "[p]Un pays.[/p]",
        "2026-11-22 13:45:47",
        templateType="organization",
        entityClass="Organization",
        articleMetadata='{ "variant": "country" }',
    )
    source.put(
        city,
        "Une cité",
        "[p]Une ville.[/p]",
        "2026-11-22 13:45:47",
        templateType="settlement",
        entityClass="Settlement",
    )
    source.put(
        guild,
        "La Guilde",
        "[p]Une guilde.[/p]",
        "2026-11-22 13:45:47",
        templateType="organization",
        entityClass="Organization",
    )
    sync_world(db, source, WORLD, full=False, trigger="cli")
    categories = {row.wa_id: row.category for row in db.scalars(select(WorldCategory))}
    assert categories == {nation: "pays", city: "ville"}

    service.set_category(db, db.get(WaArticle, city), "batiment")
    service.set_category(db, db.get(WaArticle, nation), "")
    source.put(
        city,
        "Une cité",
        "[p]Une grande ville.[/p]",
        "2026-11-23 10:00:00",
        templateType="settlement",
        entityClass="Settlement",
    )
    sync_world(db, source, WORLD, full=True, trigger="cli")
    db.expire_all()
    categories = {row.wa_id: row.category for row in db.scalars(select(WorldCategory))}
    assert categories == {nation: None, city: "batiment"}
    assert db.get(WaArticle, nation).world_category is None
    with pytest.raises(service.WorldCategoryError):
        service.set_category(db, db.get(WaArticle, city), "region")


def test_dm_form_sets_the_category(client: TestClient, db: Session, world: MondeWorld) -> None:
    login(client, "maitre")
    fiche = client.get(f"/mj/articles/{world.empire.wa_id}").text
    assert "World Category" in fiche
    response = post_form(
        client, f"/mj/articles/{world.empire.wa_id}/categorie-monde", {"category": "pays"}, "/mj"
    )
    assert response.status_code == 303
    db.expire_all()
    assert db.get(WaArticle, world.empire.wa_id).world_category == "pays"
    page = client.get("/mj/articles?section=monde&categorie=pays").text
    assert "L&#39;Empire" in page or "L'Empire" in page
    person = make_article(db, "Octave")
    post_form(client, f"/mj/articles/{person.wa_id}/categorie-monde", {"category": "ville"}, "/mj")
    assert db.get(WorldCategory, person.wa_id) is None


def test_migration_classifies_fiches_and_removes_status_texts(db: Session) -> None:
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    db.rollback()
    command.downgrade(config, "0016")
    try:
        connection = db.connection()
        articles = [
            ("cccccccc-0000-0000-0000-00000000000a", "Le Khaanat", "organization", COUNTRY_RAW),
            ("9a0ff719-7202-4be9-a52c-997e5af92751", "Speculum", "organization", COUNTRY_RAW),
            ("cccccccc-0000-0000-0000-00000000000b", "La Vallée", "settlement", {}),
            ("cccccccc-0000-0000-0000-00000000000c", "La Guilde", "organization", {}),
        ]
        for wa_id, title, template, raw in articles:
            connection.execute(
                text(
                    "INSERT INTO wa_articles (wa_id, title, template_type, raw, synced_at) "
                    "VALUES (:wa_id, :title, :template, CAST(:raw AS jsonb), now())"
                ),
                {"wa_id": wa_id, "title": title, "template": template, "raw": json.dumps(raw)},
            )
        connection.execute(
            text(
                "INSERT INTO places (key, name, kind, gm_notes, status) VALUES "
                "('vallee', 'La Vallée', 'ville', 'Incohérence : deux noms.', 'a_valider')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO timeline_events (code, title, start_year, importance, origin, status) "
                "VALUES ('A1', 'Forge', 1, 'majeur', 'canon', 'a_valider')"
            )
        )
        db.commit()
        command.upgrade(config, "head")
        rows = dict(db.execute(text("SELECT wa_id, category FROM world_categories")).all())
        assert rows == {
            "cccccccc-0000-0000-0000-00000000000a": "pays",
            "cccccccc-0000-0000-0000-00000000000b": "ville",
        }
        assert db.execute(text("SELECT gm_notes FROM places")).scalar() == ""
        inspector = inspect(db.get_bind())
        for table in ("places", "positions", "timeline_events"):
            assert "status" not in {column["name"] for column in inspector.get_columns(table)}
        for table in ("artefacts", "lore_stories", "lore_entries"):
            columns = {column["name"] for column in inspector.get_columns(table)}
            assert "review_note" not in columns
        db.rollback()
        command.downgrade(config, "0016")
        inspector = inspect(db.get_bind())
        assert "world_categories" not in inspector.get_table_names()
        assert db.execute(text("SELECT status FROM places")).scalar() == "etabli"
    finally:
        db.rollback()
        command.upgrade(config, "head")


def _app_cities(db: Session, visibility: str = "mj") -> tuple[Place, Place]:
    root = db.scalar(select(Place).where(Place.key == "khaanat"))
    boo = _place(db, "boo-uul", "ville", root, None, visibility=visibility)
    boo.name = "Boo Uul"
    boo.description = "Une ville de yourtes au bord du lac."
    enclave = _place(db, "royaume", "territoire", root, None, visibility=visibility)
    enclave.name = "Le Royaume"
    enclave.is_enclave = True
    aeloria = _place(db, "aeloria", "ville", enclave, None, visibility=visibility)
    aeloria.name = "Aeloria"
    db.commit()
    return boo, aeloria


def test_dm_sees_app_cities_in_the_tile_list_and_country(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_cities(db)
    login(client, "maitre")
    home = client.get("/mj/articles?section=monde").text
    assert "3 entries<" in home
    cities = client.get("/mj/articles?section=monde&categorie=villes").text
    assert 'href="/mj/lieux/boo-uul"' in cities and 'href="/mj/lieux/aeloria"' in cities
    assert "Boo Uul" in cities and "Une ville de yourtes au bord du lac." in cities
    assert cities.count(f'href="/mj/articles/{world.city.wa_id}"') == 1
    assert 'data-place-city="vallee"' not in cities
    assert ">Le Khaanat</span>" in cities and ">Le Royaume</span>" in cities
    assert bare_numbers(cities) == []
    found = client.get("/mj/articles?section=monde&categorie=villes&q=boo").text
    assert "Boo Uul" in found and "La Vallée" not in found and "Aeloria" not in found
    fiche = client.get(f"/mj/articles/{world.nation.wa_id}").text
    assert 'href="/mj/lieux/boo-uul"' in fiche and "La Vallée" in fiche
    # A city of an enclave belongs to the enclave, not to the host country's cities.
    assert 'href="/mj/lieux/aeloria"' not in fiche
    order = [entry.title for entry in service.world_fiche(db, world.nation, Viewer(dm=True)).cities]
    assert order == ["Boo Uul", "La Vallée"]


def test_player_sees_no_app_city_while_dm_only(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_cities(db)
    login(client, "alice")
    home = client.get("/joueur/articles?section=monde").text
    assert "1 entry<" in home and "Boo Uul" not in home
    cities = client.get("/joueur/articles?section=monde&categorie=villes").text
    assert "data-place-city" not in cities and "Boo Uul" not in cities
    fiche = client.get(f"/joueur/articles/{world.nation.wa_id}").text
    assert "Boo Uul" not in fiche and "/lieux/boo-uul" not in fiche
    assert client.get("/joueur/lieux/boo-uul").status_code == 404


def test_player_sees_a_revealed_reachable_app_city_without_scene_image(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    boo, _aeloria = _app_cities(db, visibility="joueurs")
    scene = SceneImage(place_id=boo.id, place_name="Boo Uul", status="done")
    db.add(scene)
    db.commit()
    db.add(PlaceVisual(place_id=boo.id, reference_image_id=scene.id))
    db.commit()
    login(client, "alice")
    cities = client.get("/joueur/articles?section=monde&categorie=villes").text
    assert 'href="/joueur/lieux/boo-uul"' in cities and "/mj/" not in cities
    assert "/scenes/" not in cities
    fiche = client.get(f"/joueur/articles/{world.nation.wa_id}").text
    assert 'href="/joueur/lieux/boo-uul"' in fiche
    assert client.get("/joueur/lieux/boo-uul").status_code == 200
    dm = service.place_entries(db, Viewer(dm=True))
    assert [city.image for city in dm if city.key == "boo-uul"] == [
        f"/mj/scenes/{scene.id}/vignette"
    ]


def test_app_city_hidden_when_no_article_of_its_tree_is_shared(
    db: Session, world: MondeWorld
) -> None:
    _app_cities(db, visibility="joueurs")
    viewer = Viewer(dm=False, accessible=frozenset({world.city.wa_id}))
    assert [
        entry
        for entry in service.place_entries(db, viewer)
        if entry.kind == "ville" and not entry.wa_id
    ] == []


def _app_places(db: Session, visibility: str = "mj") -> dict[str, Place]:
    """A city without any World Anvil article, World category or Sync, and what it holds."""
    root = db.scalar(select(Place).where(Place.key == "khaanat"))
    rows: dict[str, Place] = {}
    for key, name, kind, parent in (
        ("khara-suld", "Khara Suld", "ville", root),
        ("tertre-rouge", "Le Tertre Rouge", "batiment", "khara-suld"),
        ("tertre-terrasses", "Les terrasses", "lieu", "tertre-rouge"),
        ("tertre-etage", "L'étage haut", "niveau", "tertre-rouge"),
        ("tertre-salle", "La salle des Échos", "piece", "tertre-etage"),
        ("steppe", "La steppe grise", "region", root),
        ("champs", "Les champs", "terre", "steppe"),
    ):
        parent_row = rows[parent] if isinstance(parent, str) else parent
        rows[key] = _place(db, key, kind, parent_row, None, visibility=visibility)
        rows[key].name = name
    db.commit()
    return rows


def test_dm_finds_every_kind_of_place_in_the_places_tile(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_places(db)
    login(client, "maitre")
    home = client.get("/mj/articles?section=monde").text
    assert "12 places<" in home
    page = client.get("/mj/articles?section=monde&categorie=lieux").text
    assert 'aria-current="true">Places</a>' in page
    for key in (
        "khaanat",
        "vallee",
        "quartier",
        "demeure",
        "cellier",
        "khara-suld",
        "tertre-rouge",
        "tertre-terrasses",
        "tertre-etage",
        "tertre-salle",
        "steppe",
        "champs",
    ):
        assert f'data-world-place="{key}"' in page
        assert f'href="/mj/lieux/{key}"' in page
    for label in (
        "Territory",
        "Region",
        "City",
        "District",
        "Building",
        "Land",
        "Floor",
        "Room",
        "Place",
    ):
        assert f'class="place-card__meta">{label}<' in page
    assert 'data-disclosure-all="open" aria-controls="world-place-tree"' in page
    assert bare_numbers(page) == []
    for key in ("tertre-rouge", "tertre-salle", "champs"):
        assert client.get(f"/mj/lieux/{key}").status_code == 200


def test_places_tree_nests_each_place_under_its_parent(db: Session, world: MondeWorld) -> None:
    _app_places(db)
    tree = service.place_tree(service.place_entries(db, Viewer(dm=True)))
    assert [node.entry.key for node in tree] == ["khaanat"]

    def find(nodes: list[service.PlaceTreeNode], key: str) -> service.PlaceTreeNode:
        for node in nodes:
            if node.entry.key == key:
                return node
            found = find(node.children, key) if node.children else None
            if found is not None:
                return found
        return None

    tertre = find(tree, "tertre-rouge")
    assert sorted(child.entry.key for child in tertre.children) == [
        "tertre-etage",
        "tertre-terrasses",
    ]
    assert [child.entry.key for child in find(tree, "tertre-etage").children] == ["tertre-salle"]
    assert find(tree, "khaanat").count_label == "3 places"
    salle = find(tree, "tertre-salle").entry
    assert salle.kind_label == "Room"
    assert salle.path == "L'étage haut · Le Tertre Rouge · Khara Suld · khaanat"


def test_app_buildings_join_the_buildings_tile_and_the_city(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_places(db)
    vallee = db.scalar(select(Place).where(Place.key == "vallee"))
    forge = _place(db, "forge", "batiment", vallee, None, visibility="mj")
    forge.name = "La forge"
    db.commit()
    login(client, "maitre")
    page = client.get("/mj/articles?section=monde&categorie=batiments").text
    assert 'href="/mj/lieux/tertre-rouge"' in page and "La demeure" in page
    assert 'data-app-place="demeure"' not in page and 'data-app-place="cellier"' not in page
    assert page.count(f'href="/mj/articles/{world.house.wa_id}"') == 1
    titles = re.findall(r'class="card__title">([^<]+)<', page)
    assert titles == ["Le cellier", "La demeure", "La forge", "Le Tertre Rouge"]
    city = client.get(f"/mj/articles/{world.city.wa_id}").text
    assert 'href="/mj/lieux/forge"' in city and 'href="/mj/lieux/tertre-rouge"' not in city
    assert 'href="/mj/lieux/vallee"' in city  # the article fiche links to its place page


def test_monde_search_finds_places_with_or_without_accents(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_places(db)
    login(client, "maitre")
    for query in ("tertre", "TERTRE rouge", "echos", "Échos", "khara terrasses"):
        page = client.get(f"/mj/articles?section=monde&q={query}").text
        assert "world-tile--" not in page
        assert "data-app-place" in page, query
    page = client.get("/mj/articles?section=monde&q=tertre").text
    assert 'href="/mj/lieux/tertre-rouge"' in page and 'href="/mj/lieux/tertre-salle"' in page
    assert 'href="/mj/lieux/steppe"' not in page
    assert bare_numbers(page) == []
    echoes = client.get("/mj/articles?section=monde&q=echos").text
    assert 'href="/mj/lieux/tertre-salle"' in echoes and "Le Tertre Rouge" in echoes
    # A WA-backed place is listed once: as its article card.
    valley = client.get("/mj/articles?section=monde&q=vallee").text
    assert valley.count(f'href="/mj/articles/{world.city.wa_id}"') == 1
    assert 'data-app-place="vallee"' not in valley
    nothing = client.get("/mj/articles?section=monde&q=zzz").text
    assert "Nothing Found" in nothing
    partial = client.get(
        "/mj/articles?section=monde&q=tertre",
        headers={"HX-Request": "true", "HX-Target": "monde-results"},
    ).text
    assert partial.lstrip().startswith("<section") and "data-app-place" in partial
    tile = client.get("/mj/articles?section=monde&categorie=lieux&q=echos").text
    assert 'href="/mj/lieux/tertre-salle"' in tile and "place-tree__body" not in tile


def test_archive_search_lists_matching_places(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_places(db)
    login(client, "maitre")
    page = client.get("/mj/articles?q=Tértre").text
    assert 'href="/mj/lieux/tertre-rouge"' in page and 'href="/mj/lieux/tertre-terrasses"' in page
    assert bare_numbers(page) == []
    partial = client.get(
        "/mj/articles?q=tertre", headers={"HX-Request": "true", "HX-Target": "article-results"}
    ).text
    assert 'href="/mj/lieux/tertre-rouge"' in partial
    demeure = client.get("/mj/articles?q=demeure").text
    assert f'href="/mj/articles/{world.house.wa_id}"' in demeure
    assert 'data-app-place="demeure"' not in demeure
    assert "data-app-place" not in client.get("/mj/articles").text


def test_player_never_gets_a_dm_only_place(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_places(db)
    login(client, "alice")
    assert client.get("/joueur/lieux/tertre-rouge").status_code == 404
    home = client.get("/joueur/articles?section=monde").text
    assert "4 places<" in home
    tree = client.get("/joueur/articles?section=monde&categorie=lieux").text
    assert "tertre" not in tree.lower() and 'data-world-place="cellier"' not in tree
    assert 'href="/joueur/lieux/quartier"' in tree and "/mj/" not in tree
    for url in (
        "/joueur/articles?section=monde&q=tertre",
        "/joueur/articles?section=monde&categorie=lieux&q=tertre",
        "/joueur/articles?q=tertre",
        "/joueur/articles?section=monde&categorie=batiments",
    ):
        page = client.get(url).text
        assert "Tertre" not in page and "/lieux/tertre" not in page, url
    found = client.get("/joueur/articles?q=quartier").text
    assert 'href="/joueur/lieux/quartier"' in found
    assert bare_numbers(found) == []


def test_player_sees_a_revealed_reachable_app_place(
    client: TestClient, db: Session, world: MondeWorld
) -> None:
    _app_places(db, visibility="joueurs")
    login(client, "alice")
    assert client.get("/joueur/lieux/tertre-salle").status_code == 200
    tree = client.get("/joueur/articles?section=monde&categorie=lieux").text
    assert 'href="/joueur/lieux/tertre-salle"' in tree
    found = client.get("/joueur/articles?section=monde&q=echos").text
    assert 'href="/joueur/lieux/tertre-salle"' in found and "/mj/" not in found
    # Nothing of its tree shared: nothing listed.
    viewer = Viewer(dm=False, accessible=frozenset({world.guild.wa_id}))
    assert service.place_entries(db, viewer) == []


def test_place_without_article_or_category_is_listed_found_and_opens(
    client: TestClient, db: Session
) -> None:
    make_user(db, "maitre", Role.DM)
    alone = _place(db, "ile-perdue", "territoire", None, None, visibility="mj")
    alone.name = "L'Île perdue"
    hut = _place(db, "hutte", "batiment", alone, None, visibility="mj")
    hut.name = "La hutte"
    db.commit()
    assert db.scalar(select(WorldCategory)) is None and db.scalar(select(WaArticle)) is None
    login(client, "maitre")
    home = client.get("/mj/articles?section=monde").text
    assert "1 entry<" in home and "2 places<" in home  # the territory counts as a country
    countries = client.get("/mj/articles?section=monde&categorie=pays").text
    assert 'href="/mj/lieux/ile-perdue"' in countries
    buildings = client.get("/mj/articles?section=monde&categorie=batiments").text
    assert 'href="/mj/lieux/hutte"' in buildings
    assert 'href="/mj/lieux/hutte"' in client.get("/mj/articles?section=monde&q=ile hutte").text
    assert 'href="/mj/lieux/hutte"' in client.get("/mj/articles?q=hutte").text
    tree = client.get("/mj/articles?section=monde&categorie=lieux").text
    assert 'data-world-place="ile-perdue"' in tree and 'data-world-place="hutte"' in tree
    assert client.get("/mj/lieux/hutte").status_code == 200
    assert client.get("/mj/lieux/ile-perdue").status_code == 200
