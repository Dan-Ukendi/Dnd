"""« Linked From » (DM only): what points at a place, an NPC or an app organisation.

Invented names only.
"""

from typing import cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.models import (
    Artefact,
    BattleMap,
    CharacterRelation,
    Episode,
    EpisodeScene,
    EpisodeScenePerson,
    LoreStory,
    Npc,
    NpcRole,
    Organisation,
    PersonGroup,
    PersonGroupMember,
    Place,
    PlaceMap,
    PlaceOccupant,
    Position,
    Role,
    SceneImage,
)
from app.services.places.references import references_to
from app.services.places.structures import Viewer, _World
from app.worldanvil.bbcode import RenderContext
from tests.factories import login, make_character, make_user

FOLD = '<details class="place-card place-fold" id="references">'
DM_ONLY_LABELS = (
    "Linked From",
    'id="references"',
    "Quill Folk",
    "Ink Friends",
    "Order Folk",
    "Tale of Quills",
    "Quill Blade",
    "The Ink Road",
    "At the tower",
    "Tower Floor",
    "Members Without a Position",
    "Usually Present At",
    "Connected Characters",
)


def _seed(db: Session) -> dict[str, object]:
    make_user(db, "maitre", Role.DM)
    player = make_user(db, "zed")
    hero = make_character(db, "Zed Ashmark", player)
    city = Place(key="quill-city", name="Quill City", kind="ville", visibility="joueurs")
    db.add(city)
    keepers = Organisation(key="test-keepers", name="Keepers of Test", visibility="joueurs")
    db.add(keepers)
    db.flush()
    tower = Place(
        key="quill-tower",
        name="Quill Tower",
        kind="batiment",
        parent_id=city.id,
        app_owner_id=keepers.id,
        visibility="joueurs",
    )
    lonely = Place(key="empty-yard", name="Empty Yard", kind="lieu", parent_id=city.id)
    db.add_all([tower, lonely])
    db.flush()
    order = Organisation(
        key="test-order",
        name="Order of Quills",
        kind="Order",
        place_id=tower.id,
        visibility="joueurs",
    )
    db.add(order)
    keepers.place_id = tower.id  # owner AND seat: shown as owner only
    db.flush()
    ink = Npc(key="inkwarden", name="Warden Inkla", title="Keeper of Ink", place_id=tower.id)
    ink.visibility = "joueurs"
    porter = Npc(key="test-porter", name="Porter Bram", place_id=tower.id)
    steward = Npc(key="test-steward", name="Steward Holm", place_id=tower.id)
    scribe = Npc(key="quill-scribe", name="Scribe Nell", app_organisation_id=order.id)
    head = Npc(key="order-head", name="Abbess Vey", app_organisation_id=order.id)
    db.add_all([ink, porter, steward, scribe, head])
    novices = NpcRole(key="quill-novices", name="Novices of Quills", app_organisation_id=order.id)
    db.add(novices)
    db.flush()
    db.add_all(
        [
            Position(key="porter-here", place_id=tower.id, npc_id=porter.id, in_hierarchy=False),
            Position(key="order-head-pos", app_organisation_id=order.id, npc_id=head.id),
            PlaceOccupant(place_id=tower.id, position=1, npc_id=steward.id, spot="at the gate"),
            PlaceOccupant(place_id=lonely.id, position=1, npc_id=ink.id, spot="by the well"),
        ]
    )
    episode = Episode(number=7, title="The Ink Road", journal="We went.")
    episode.scenes = [EpisodeScene(position=1, title="At the tower", quote="We went.")]
    db.add(episode)
    db.flush()
    scene = episode.scenes[0]
    scene.place_id = tower.id
    db.add(EpisodeScenePerson(scene_id=scene.id, position=1, label="Inkla", npc_id=ink.id))
    related = [
        {"kind": "place", "key": "quill-tower"},
        {"kind": "npc", "key": "inkwarden"},
        {"kind": "organisation", "key": "test-order"},
    ]
    db.add(LoreStory(kind="legende", title="Tale of Quills", key="tale-of-quills", related=related))
    db.add(Artefact(key="quill-blade", name="Quill Blade", related=related[:1]))
    quill_folk = PersonGroup(key="quill-folk", name="Quill Folk", kind="place", place_id=tower.id)
    friends = PersonGroup(key="ink-friends", name="Ink Friends", kind="arc")
    gone = PersonGroup(key="ink-gone", name="Ink Gone", kind="arc")
    order_folk = PersonGroup(
        key="order-folk", name="Order Folk", kind="organisation", organisation_id=order.id
    )
    db.add_all([quill_folk, friends, gone, order_folk])
    db.flush()
    db.add(PersonGroupMember(group_id=friends.id, position=1, npc_id=ink.id, note="old friend"))
    db.add(PersonGroupMember(group_id=gone.id, position=1, npc_id=ink.id, excluded=True))
    db.add(
        PlaceMap(
            place_id=city.id,
            title="Map of Quill City",
            data={"tiers": [], "nodes": [{"key": "quill-tower", "children": []}], "spots": []},
        )
    )
    for name, status in (("Tower Floor", "done"), ("Tower Roof", "pending")):
        db.add(
            BattleMap(
                name=name,
                cols=24,
                rows=16,
                image=b"",
                image_type="image/webp",
                image_sha256="0" * 64,
                place_id=tower.id,
                generated=True,
                status=status,
            )
        )
    db.add(
        CharacterRelation(
            character_id=hero.id,
            position=1,
            category="amis",
            name="Warden Inkla",
            role="Mentor",
            npc_id=ink.id,
        )
    )
    shot = SceneImage(
        place_id=tower.id,
        place_name="Quill Tower",
        status="done",
        extras=[{"kind": "npc", "id": ink.id, "name": "Warden Inkla"}],
    )
    db.add(shot)
    db.commit()
    return {"hero": hero.id, "scene": scene.id, "shot": shot.id, "lonely": lonely.id}


@pytest.fixture
def seeded(db: Session) -> dict[str, object]:
    return _seed(db)


def _fold(html: str) -> str:
    assert html.count(FOLD) == 1
    return html.split(FOLD, 1)[1].split("</details>", 1)[0]


def test_place_lists_what_points_at_it(client: TestClient, seeded: dict) -> None:
    login(client, "maitre")
    fold = _fold(client.get("/mj/lieux/quill-tower").text)
    assert "DM Only" in fold
    assert "Seat of" in fold and 'href="/mj/organisations/test-order"' in fold
    assert "Keepers of Test" not in fold  # the owner: already a key fact
    assert "People Found Here" in fold and 'href="/mj/pnj/inkwarden"' in fold
    assert "Keeper of Ink" in fold
    assert "Porter Bram" not in fold  # listed in People Present
    assert "Steward Holm" not in fold  # listed in People Usually Present
    assert "Episode 7 · At the tower" in fold
    assert f'href="/mj/aventure/episodes/7#episode-scene-{seeded["scene"]}"' in fold
    assert "Tale of Quills" in fold and "Quill Blade" in fold
    assert 'href="/mj/lore/artefacts/quill-blade"' in fold
    assert "Quill Folk" in fold
    assert 'href="/mj/articles?section=personnage#groupe-quill-folk"' in fold
    assert "Map of Quill City" in fold and 'href="/mj/lieux/quill-city/plan"' in fold
    assert "Tower Floor" in fold and "24 x 16 squares" in fold
    assert "Tower Roof" not in fold  # not ready
    assert "8 links" in fold


def test_npc_lists_what_points_at_it(client: TestClient, seeded: dict) -> None:
    login(client, "maitre")
    fold = _fold(client.get("/mj/pnj/inkwarden").text)
    assert "Connected Characters" in fold and "Zed Ashmark" in fold and "Mentor" in fold
    assert f'href="/mj/personnages/{seeded["hero"]}"' in fold
    assert "Usually Present At" in fold and 'href="/mj/lieux/empty-yard"' in fold
    assert "by the well" in fold
    assert "Episode 7 · At the tower" in fold
    assert "Scenes" in fold and f'href="/mj/scenes/{seeded["shot"]}"' in fold
    assert "Ink Friends" in fold and "old friend" in fold
    assert "Ink Gone" not in fold  # excluded member row
    assert "Tale of Quills" in fold
    assert "Quill Blade" not in fold  # the artefact names only the place
    assert "6 links" in fold


def test_organisation_lists_what_points_at_it(client: TestClient, seeded: dict) -> None:
    login(client, "maitre")
    fold = _fold(client.get("/mj/organisations/test-order").text)
    assert "Members Without a Position" in fold
    assert 'href="/mj/pnj/quill-scribe"' in fold and "Novices of Quills" in fold
    assert "Abbess Vey" not in fold  # shown in the hierarchy
    assert "Order Folk" in fold and "Tale of Quills" in fold
    assert "4 links" in fold


def test_singular_count_and_no_fold_without_links(
    client: TestClient, db: Session, seeded: dict
) -> None:
    login(client, "maitre")
    keepers = client.get("/mj/organisations/test-keepers").text
    assert FOLD not in keepers and "Linked From" not in keepers
    keeper = db.scalars(select(Organisation).where(Organisation.key == "test-keepers")).one()
    db.add(
        PersonGroup(
            key="keeper-folk", name="Keeper Folk", kind="organisation", organisation_id=keeper.id
        )
    )
    db.commit()
    fold = _fold(client.get("/mj/organisations/test-keepers").text)
    assert "1 link<" in fold or "1 link " in fold


def test_players_never_get_linked_from(client: TestClient, db: Session, seeded: dict) -> None:
    login(client, "zed")
    for path in (
        "/joueur/lieux/quill-tower",
        "/joueur/pnj/inkwarden",
        "/joueur/organisations/test-order",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        for label in DM_ONLY_LABELS:
            assert label not in response.text, (path, label)


def test_references_are_empty_for_a_player_viewer(db: Session, seeded: dict) -> None:
    world = _World(db, Viewer(dm=False), cast("RenderContext", None))
    tower = next(row for row in world.places.values() if row.key == "quill-tower")
    assert references_to(db, world, tower) == []


def test_a_few_queries_per_page(db: Session, seeded: dict) -> None:
    world = _World(db, Viewer(dm=True), cast("RenderContext", None))
    tower = next(row for row in world.places.values() if row.key == "quill-tower")
    ink = next(row for row in world.npcs.values() if row.key == "inkwarden")
    order = next(row for row in world.organisations.values() if row.key == "test-order")
    for target, limit in ((tower, 10), (ink, 10), (order, 4)):
        statements: list[str] = []

        def count(*args: object, sink: list[str] = statements) -> None:
            sink.append(str(args[2]))

        engine = db.get_bind()
        event.listen(engine, "before_cursor_execute", count)
        try:
            assert references_to(db, world, target)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        assert len(statements) <= limit, statements
