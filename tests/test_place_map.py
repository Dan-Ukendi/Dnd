"""City maps: TOML import of `place_maps`, the DM map, the player map and giving it (0050, 0051).

Every name here is INVENTED. No World Anvil article is needed anywhere.
`MAP_TOML` is also imported by `tests/test_closed_by_default.py`: keep its place keys.
"""

import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Npc, Organisation, Place, PlaceMap, Position, Role, WaArticle
from app.services.maps import place_maps
from app.services.maps.map_import import MapFileError, import_maps, load_map_file
from app.services.places.structures import Viewer
from tests.factories import bare_numbers, csrf_token, login, make_user

GM_SECRET = "The ferryman hides smuggled salt under the planks."
NPC_SECRET = "Quillon owes the Guild forty crowns."
NODE_NOTE = "Drawn near the top of the ward."
NODE_BASIS = "No line gives the spot of the hall; drawn high because bells carry downhill."
SPOT_NOTE = "The tollbooth stands where the ferry ropes are tied."
SPOT_BASIS = "Placed on the river side of the landing, a choice of the drawing."
BEYOND_BASIS = "Drawn at the right edge, level with the high ward; a convention."
SECRET_BEYOND = "The drowned door"
SECRET_LABEL = "Hidden sluice"
DM_LABEL = "Rope makers alley"
DM_SPOT = "The back room of Ilvaine"

MAP_TOML = """
place = "tower-town"
title = "City Map of Tower Town"
player_title = "Map of Tower Town for Travellers"
altitude = [100, 1100]
outline = [[0, 100], [500, 1100], [1000, 100]]

[journey]
from = "far-harbour"
to = "tower-town"
summary = "A long road."
[[journey.legs]]
label = "The salt flats"
days = 4
place = "salt-flats"
[[journey.legs]]
label = "The last climb"
days = 2

[[tiers]]
key = "low-ward"
name = "Low Ward"
altitude = [100, 600]
order = 2
player = true
public_note = "Docks and ropewalks by the river."

[[tiers]]
key = "high-ward"
name = "High Ward"
altitude = [600, 1100]
order = 1
player = true

[[tiers]]
key = "undercroft"
name = "Undercroft"
altitude = [300, 700]
order = 3
interior = true

[[nodes]]
key = "lantern-stair"
label = "Lantern Stair"
x = 500
y = 500
player = true
public_note = "A stair lit by lanterns at every landing."

[[nodes]]
key = "ferry-gate"
tier = "low-ward"
label = "Ferry Gate"
x = 480
y = 150
layout = "plan"
player = true
public_label = "Ferry Landing"
public_note = "Where the river boats tie up."

[[nodes]]
key = "bell-hall"
tier = "high-ward"
label = "Bell Hall"
x = 520
y = 950
stated = false
basis = "No line gives the spot of the hall; drawn high because bells carry downhill."
layout = "rings"
children = ["bell-hall-outer", "bell-hall-heart"]
note = "Drawn near the top of the ward."
player = true
public_note = "A round hall of bells."

[[nodes]]
key = "whisper-vault"
tier = "undercroft"
label = "Whisper Vault"
x = 300
y = 500
layer = "secret"

[[links]]
from = "ferry-gate"
to = "lantern-stair"
kind = "ladder"
player = true

[[links]]
from = "lantern-stair"
to = "bell-hall"
kind = "ladder"
player = true

[[links]]
from = "bell-hall"
to = "whisper-vault"
kind = "gallery"
layer = "secret"

[[labels]]
text = "Windy side"
x = 50
y = 1000
player = true

[[labels]]
text = "Hidden sluice"
x = 200
y = 400
layer = "secret"

[[labels]]
text = "Rope makers alley"
x = 600
y = 300

[[spots]]
parent = "ferry-gate"
key = "ferry-gate-tollbooth"
u = 70
v = 20
stated = false
note = "The tollbooth stands where the ferry ropes are tied."
basis = "Placed on the river side of the landing, a choice of the drawing."
player = true
public_note = "Tolls are paid here."

[[spots]]
parent = "ferry-gate"
text = "Rope store"
u = 30
v = 60
player = true

[[spots]]
parent = "ferry-gate"
text = "The back room of Ilvaine"
u = 40
v = 80

[[spots]]
parent = "bell-hall"
key = "bell-hall-outer"
player = true

[[spots]]
parent = "bell-hall"
key = "bell-hall-heart"
player = true

[[beyond]]
text = "Toward the salt flats"
direction = "east"
place = "salt-flats"
x = 990
y = 800
basis = "Drawn at the right edge, level with the high ward; a convention."
player = true
public_note = "Four days of white ground."

[[beyond]]
text = "The drowned door"
x = 10
y = 300
layer = "secret"
basis = "Drawn at the left edge; nobody knows where it is."
"""


def _place(
    db: Session, key: str, name: str, kind: str = "lieu", parent: Place | None = None
) -> Place:
    row = Place(
        key=key,
        name=name,
        kind=kind,
        parent_id=parent.id if parent else None,
        location=f"Location of {name}",
        gm_notes=GM_SECRET,
    )
    db.add(row)
    db.flush()
    return row


def _world(db: Session) -> Place:
    make_user(db, "maitre", Role.DM)
    make_user(db, "zed")
    make_user(db, "yara")
    _place(db, "far-harbour", "Far Harbour", "ville")
    _place(db, "salt-flats", "The Salt Flats", "region")
    town = _place(db, "tower-town", "Tower Town", "ville")
    low = _place(db, "low-ward", "Low Ward", "quartier", town)
    high = _place(db, "high-ward", "High Ward", "quartier", town)
    under = _place(db, "undercroft", "Undercroft", "quartier", town)
    _place(db, "lantern-stair", "The Lantern Stair", "lieu", town)
    gate = _place(db, "ferry-gate", "The Ferry Gate", "lieu", low)
    _place(db, "ferry-gate-tollbooth", "The Tollbooth", "batiment", gate)
    hall = _place(db, "bell-hall", "The Bell Hall", "batiment", high)
    _place(db, "bell-hall-heart", "The Heart Bell", "piece", hall)
    _place(db, "bell-hall-outer", "The Outer Gallery", "piece", hall)
    _place(db, "whisper-vault", "The Whisper Vault", "lieu", under)
    npc = Npc(key="quillon", name="Quillon Marsh", place_id=gate.id, gm_notes=NPC_SECRET)
    keeper = Npc(key="ossa", name="Ossa Bellwright")
    ilvaine = Npc(key="ilvaine", name="Ilvaine Corrow", place_id=gate.id)
    db.add_all([npc, keeper, ilvaine])
    db.flush()
    db.add(
        Position(
            key="bell-keeper", place_id=hall.id, site_id=hall.id, npc_id=keeper.id, title="Keeper"
        )
    )
    db.commit()
    return town


def _write(tmp_path: Path, text: str = MAP_TOML, name: str = "tower-town.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _import(db: Session, tmp_path: Path, text: str = MAP_TOML, *, dry_run: bool = False) -> list:
    return import_maps(db, [load_map_file(_write(tmp_path, text))], dry_run=dry_run)


def _give(client: TestClient, value: str = "joueurs") -> int:
    token = csrf_token(client, "/mj/lieux/tower-town/plan")
    response = client.post(
        "/mj/lieux/tower-town/plan/visibilite",
        data={"valeur": value, "csrf_token": token},
        follow_redirects=False,
    )
    return response.status_code


# ----------------------------------------------------------------------------- import


def test_import_creates_then_is_unchanged_and_needs_no_article(db: Session, tmp_path: Path) -> None:
    _world(db)
    assert db.scalar(select(func.count()).select_from(WaArticle)) == 0
    lines = _import(db, tmp_path)
    assert [(line.status, line.label) for line in lines] == [("created", "map tower-town")]
    row = db.scalar(select(PlaceMap))
    assert row.title == "City Map of Tower Town"
    assert row.source_file == "tower-town.toml"
    assert row.visibility == "mj"
    assert row.given_at is None
    assert {n["key"] for n in row.data["nodes"]} >= {"ferry-gate", "whisper-vault"}
    assert row.data["player_title"] == "Map of Tower Town for Travellers"
    assert {s["key"] or s["text"] for s in row.data["spots"]} >= {"ferry-gate-tollbooth", DM_SPOT}
    assert [line.status for line in _import(db, tmp_path)] == ["unchanged"]
    changed = MAP_TOML.replace('title = "City Map of Tower Town"', 'title = "Tower Town Map"')
    assert [line.status for line in _import(db, tmp_path, changed)] == ["updated"]
    assert db.scalar(select(func.count()).select_from(PlaceMap)) == 1


def test_reimport_keeps_the_dm_choice(db: Session, tmp_path: Path) -> None:
    town = _world(db)
    _import(db, tmp_path)
    row = place_maps.get_map(db, town)
    place_maps.set_visibility(db, row, "joueurs")
    given_at = row.given_at
    assert given_at is not None
    changed = MAP_TOML.replace('label = "Lantern Stair"', 'label = "Lantern Steps"')
    assert [line.status for line in _import(db, tmp_path, changed)] == ["updated"]
    db.expire_all()
    row = place_maps.get_map(db, town)
    assert (row.visibility, row.given_at) == ("joueurs", given_at)
    place_maps.set_visibility(db, row, "mj")
    assert row.given_at is None


def test_dry_run_writes_nothing(db: Session, tmp_path: Path) -> None:
    _world(db)
    assert [line.status for line in _import(db, tmp_path, dry_run=True)] == ["created"]
    assert db.scalar(select(func.count()).select_from(PlaceMap)) == 0


def test_unknown_keys_are_all_listed_in_one_error(tmp_path: Path) -> None:
    text = MAP_TOML.replace('label = "Ferry Gate"', 'label = "Ferry Gate"\ncolour = "red"')
    text = text.replace('kind = "gallery"', 'kind = "tunnel"\nwidth = 3')
    text = 'banner = "x"\n' + text
    with pytest.raises(MapFileError) as caught:
        load_map_file(_write(tmp_path, text))
    message = str(caught.value)
    assert "unknown keys ['banner']" in message
    assert "unknown keys ['colour']" in message
    assert "unknown keys ['width']" in message
    assert "'kind' must be one of" in message


def test_bad_values_are_refused(tmp_path: Path) -> None:
    text = MAP_TOML.replace("x = 480", "x = 4800").replace(
        'from = "ferry-gate"', 'from = "nowhere"'
    )
    text = text.replace('tier = "high-ward"', 'tier = "attic"')
    with pytest.raises(MapFileError) as caught:
        load_map_file(_write(tmp_path, text))
    message = str(caught.value)
    assert "'x' must be between 0 and 1000" in message
    assert "'nowhere' is not a node of this map" in message
    assert "unknown tier 'attic'" in message


def test_player_and_visibility_rules_are_refused(tmp_path: Path) -> None:
    # Secret item on the player map.
    text = MAP_TOML.replace('y = 400\nlayer = "secret"', 'y = 400\nlayer = "secret"\nplayer = true')
    # A player spot under a DM-only node, a player link to a DM-only node.
    text += '\n[[spots]]\nparent = "whisper-vault"\ntext = "Echo"\nplayer = true\n'
    text += '\n[[links]]\nfrom = "lantern-stair"\nto = "whisper-vault"\nplayer = true\nlayer = ""\n'
    # `stated = false` without basis, basis on a stated item.
    text += '\n[[labels]]\ntext = "Guess"\nx = 10\ny = 200\nstated = false\n'
    text += '\n[[labels]]\ntext = "Known"\nx = 10\ny = 220\nbasis = "why"\n'
    # A `within` outside the parent; a place used twice.
    text += '\n[[spots]]\nparent = "ferry-gate"\ntext = "Shelf"\nu = 1\nv = 1\n'
    text += 'within = "bell-hall-heart"\n'
    text += '\n[[spots]]\nparent = "bell-hall"\nkey = "ferry-gate"\n'
    with pytest.raises(MapFileError) as caught:
        load_map_file(_write(tmp_path, text))
    message = str(caught.value)
    assert "secret layer cannot be on the player map" in message
    assert "a player spot needs its node on the player map" in message
    assert "a player link needs both of its nodes on the player map" in message
    assert "'stated = false' needs a 'basis'" in message
    assert "'basis' is only for an invented position" in message
    assert "is not a place spot of the same node" in message
    assert "place 'ferry-gate' is used more than once" in message


def test_a_positioned_spot_needs_u_and_v(tmp_path: Path) -> None:
    text = MAP_TOML.replace('text = "Rope store"\nu = 30\nv = 60', 'text = "Rope store"')
    with pytest.raises(MapFileError, match=r"'u' is required"):
        load_map_file(_write(tmp_path, text))


def test_public_texts_with_an_npc_name_or_the_network_are_refused(
    db: Session, tmp_path: Path
) -> None:
    _world(db)
    text = MAP_TOML.replace(
        'public_note = "Tolls are paid here."', 'public_note = "Ilvaine collects the tolls."'
    )
    text = text.replace('text = "Windy side"', 'text = "Smugglers\' secret stair"')
    with pytest.raises(MapFileError) as caught:
        _import(db, tmp_path, text)
    message = str(caught.value)
    assert "'Ilvaine'" in message
    assert "'secret'" in message
    assert db.scalar(select(func.count()).select_from(PlaceMap)) == 0


def test_a_place_not_on_the_map_is_reported_not_refused(db: Session, tmp_path: Path) -> None:
    town = _world(db)
    low = db.scalar(select(Place).where(Place.key == "low-ward"))
    _place(db, "net-loft", "The Net Loft", "batiment", low)
    db.commit()
    lines = _import(db, tmp_path)
    assert ("warning", "not on the map: net-loft") in [(x.status, x.detail) for x in lines]
    assert place_maps.has_map(db, town)
    view = place_maps.build_map(db, town)
    assert [c.key for n in view.nodes for c in n.missing] == []


def test_a_spot_outside_its_node_is_refused(db: Session, tmp_path: Path) -> None:
    _world(db)
    text = MAP_TOML + '\n[[spots]]\nparent = "bell-hall"\nkey = "far-harbour"\n'
    with pytest.raises(MapFileError, match=r"spot far-harbour: not inside 'bell-hall'"):
        _import(db, tmp_path, text)


def test_unknown_places_fail_all_or_nothing(db: Session, tmp_path: Path) -> None:
    _world(db)
    text = MAP_TOML.replace('key = "whisper-vault"', 'key = "ghost-cellar"').replace(
        '"whisper-vault"', '"ghost-cellar"'
    )
    text = text.replace('place = "salt-flats"\n[[journey', 'place = "lost-marsh"\n[[journey')
    text = text.replace('"bell-hall-heart"]', '"ferry-gate-tollbooth"]')
    with pytest.raises(MapFileError) as caught:
        _import(db, tmp_path, text)
    message = str(caught.value)
    assert "unknown place key 'ghost-cellar'" in message
    assert "unknown place key 'lost-marsh'" in message
    assert "'ferry-gate-tollbooth' is not inside it" in message
    assert db.scalar(select(func.count()).select_from(PlaceMap)) == 0


def test_two_files_for_one_place_are_refused(db: Session, tmp_path: Path) -> None:
    _world(db)
    docs = [
        load_map_file(_write(tmp_path, name="a.toml")),
        load_map_file(_write(tmp_path, name="b.toml")),
    ]
    with pytest.raises(MapFileError, match=r"already in a.toml"):
        import_maps(db, docs)


def test_old_parented_label_becomes_a_text_spot(db: Session, tmp_path: Path) -> None:
    town = _world(db)
    text = MAP_TOML + '\n[[labels]]\ntext = "Old crane"\nparent = "lantern-stair"\n'
    _import(db, tmp_path, text)
    view = place_maps.build_map(db, town)
    stair = next(n for n in view.nodes if n.key == "lantern-stair")
    assert [s.label for s in stair.spots] == ["Old crane"]
    assert not stair.spots[0].drawn


# ----------------------------------------------------------------------------- migration


def test_visibility_check_and_migration_0051(db: Session) -> None:
    town = _world(db)
    db.add(PlaceMap(place_id=town.id, data={}))
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE place_maps SET visibility = 'tous'"))
        db.flush()
    db.rollback()
    db.execute(text("DELETE FROM place_maps"))
    db.commit()
    db.close()
    bind = db.get_bind()
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    command.downgrade(config, "0050")
    try:
        columns = {c["name"] for c in inspect(bind).get_columns("place_maps")}
        assert not {"visibility", "given_at"} & columns
    finally:
        command.upgrade(config, "head")
    columns = {c["name"] for c in inspect(bind).get_columns("place_maps")}
    assert {"visibility", "given_at"} <= columns
    checks = {c["name"] for c in inspect(bind).get_check_constraints("place_maps")}
    assert "ck_place_maps_visibility" in checks


# ----------------------------------------------------------------------------- service


def test_build_map_hides_the_secret_layer_by_default(db: Session, tmp_path: Path) -> None:
    town = _world(db)
    _import(db, tmp_path)
    assert place_maps.has_map(db, town)
    plain = place_maps.build_map(db, town)
    assert "whisper-vault" not in {n.key for n in plain.nodes}
    assert all(not link.secret for link in plain.links)
    assert SECRET_LABEL not in {t.text for t in plain.texts}
    assert SECRET_BEYOND not in {b.text for b in plain.beyond}
    assert plain.has_secrets and not plain.secrets
    shown = place_maps.build_map(db, town, secrets=True)
    assert "whisper-vault" in {n.key for n in shown.nodes}
    assert any(link.secret for link in shown.links)
    assert SECRET_BEYOND in {b.text for b in shown.beyond}
    hall = next(n for n in shown.nodes if n.key == "bell-hall")
    assert [r.child.key for r in hall.rings] == ["bell-hall-outer"]
    assert hall.centre.key == "bell-hall-heart"
    assert hall.people == ("Ossa Bellwright",)
    assert f"Why here: {NODE_BASIS}" in hall.tooltip
    gate = next(n for n in plain.nodes if n.key == "ferry-gate")
    assert [s.label for s in gate.spots] == ["The Tollbooth", "Rope store", DM_SPOT]
    assert gate.inset is not None and len(gate.inset.items) == 3
    toll = gate.spots[0]
    assert (toll.x, toll.y) == (20 + 70 * 2.4, 180 - 20 * 1.6)
    assert f"Why here: {SPOT_BASIS}" in toll.tooltip
    assert "Quillon Marsh" in gate.tooltip
    assert place_maps.build_map(db, db.scalar(select(Place).where(Place.key == "low-ward"))) is None


def test_player_view_is_an_allow_list(db: Session, tmp_path: Path) -> None:
    town = _world(db)
    _import(db, tmp_path)
    view = place_maps.build_map(db, town, viewer=Viewer(dm=False), secrets=True)
    assert view.player and not view.secrets and not view.has_secrets and not view.has_suggested
    assert view.title == "Map of Tower Town for Travellers"
    assert {n.key for n in view.nodes} == {"lantern-stair", "ferry-gate", "bell-hall"}
    assert {t.key for t in view.tiers} == {"low-ward", "high-ward"}
    assert [t.text for t in view.texts] == ["Windy side"]
    assert [b.text for b in view.beyond] == ["Toward the salt flats"]
    assert view.journey is None
    gate = next(n for n in view.nodes if n.key == "ferry-gate")
    assert gate.label == "Ferry Landing"
    assert gate.tooltip == "Ferry Landing. Where the river boats tie up."
    assert [s.label for s in gate.spots] == ["The Tollbooth", "Rope store"]
    assert gate.missing == []
    assert all(n.href is None for n in view.nodes)
    assert all(not n.people and not n.location and not n.note for n in view.nodes)


# ----------------------------------------------------------------------------- DM page


def test_dm_page(client: TestClient, db: Session, tmp_path: Path) -> None:
    _world(db)
    _import(db, tmp_path)
    login(client, "maitre")
    response = client.get("/mj/lieux/tower-town/plan")
    assert response.status_code == 200
    page = response.text
    assert "City Map of Tower Town" in page
    assert 'href="/mj/lieux/ferry-gate"' in page
    assert 'href="/mj/lieux/ferry-gate-tollbooth"' in page
    assert "Quillon Marsh" in page
    assert "Position not stated in the lore" in page
    assert f"Why here: {NODE_BASIS}" in page
    assert "Schematic, not to scale" in page
    assert "Show Secrets" in page
    assert "Give the Map to the Players" in page
    assert "DM Only" in page
    assert 'class="citymap-inset"' in page
    for name in ("Rope store", DM_SPOT, DM_LABEL, "Toward the salt flats", "Beyond the Map"):
        assert name in page
    assert 'role="img"' in page
    # Secret layer absent by default.
    assert "Whisper Vault" not in page
    assert SECRET_LABEL not in page
    assert SECRET_BEYOND not in page
    # Never the GM notes of a place or an NPC.
    assert GM_SECRET not in page
    assert NPC_SECRET not in page
    # CSP: no inline style or script; every fold starts closed.
    assert "style=" not in page
    assert not re.search(r"<script(?![^>]*\bsrc=)", page)
    assert re.findall(r"<details[^>]*\bopen\b", page) == []
    assert page.count('<details class="citymap-tier"') >= 3


def test_dm_page_with_secrets(client: TestClient, db: Session, tmp_path: Path) -> None:
    _world(db)
    _import(db, tmp_path)
    login(client, "maitre")
    page = client.get("/mj/lieux/tower-town/plan?secrets=1").text
    assert "The Whisper Vault" in page
    assert SECRET_LABEL in page
    assert SECRET_BEYOND in page
    assert "Hide Secrets" in page
    assert GM_SECRET not in page


def _assert_player_html(page: str) -> None:
    for wanted in (
        "Map of Tower Town for Travellers",
        "Ferry Landing",
        "Where the river boats tie up.",
        "Tolls are paid here.",
        "Rope store",
        "Windy side",
        "Toward the salt flats",
        "Four days of white ground.",
        "Docks and ropewalks by the river.",
        "Lantern Stair",
    ):
        assert wanted in page, wanted
    for banned in (
        "Ilvaine",
        "Quillon",
        "Ossa",
        NODE_NOTE,
        NODE_BASIS,
        SPOT_NOTE,
        SPOT_BASIS,
        BEYOND_BASIS,
        "Why here",
        "Location of",
        GM_SECRET,
        NPC_SECRET,
        "Whisper Vault",
        SECRET_LABEL,
        SECRET_BEYOND,
        DM_LABEL,
        DM_SPOT,
        "Position not stated",
        "Show Secrets",
        "Map note",
        "People:",
        'href="/mj/',
        "City Map",
        "Not on the map yet",
        "Give the Map",
        "A long road.",
    ):
        assert banned not in page, banned
    assert "style=" not in page
    assert re.findall(r"<details[^>]*\bopen\b", page) == []


def test_dm_preview_of_the_player_version(client: TestClient, db: Session, tmp_path: Path) -> None:
    _world(db)
    _import(db, tmp_path)
    login(client, "maitre")
    page = client.get("/mj/lieux/tower-town/plan?vue=joueur&secrets=1").text
    assert "Player preview" in page
    main = page.split("Player preview", 1)[1].split("Back to the complete map", 1)[1]
    main = main.split("</main>", 1)[0]
    _assert_player_html(main)


# ----------------------------------------------------------------------------- player page


def test_player_map_only_once_given(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    _world(db)
    _import(db, tmp_path)
    assert client.get("/joueur/lieux/tower-town/plan", follow_redirects=False).status_code == 303
    login(other_client, "zed")
    assert other_client.get("/joueur/lieux/tower-town/plan").status_code == 404
    assert "/plan" not in other_client.get("/joueur/profil").text
    login(client, "maitre")
    assert _give(client) == 303
    response = other_client.get("/joueur/lieux/tower-town/plan")
    assert response.status_code == 200
    main = response.text.split("<main", 1)[1].split("</main>", 1)[0]
    _assert_player_html(main)
    assert bare_numbers(response.text) == []
    assert "Given to the Players" in client.get("/mj/lieux/tower-town/plan").text
    # The Profile hub lists it.
    profile = other_client.get("/joueur/profil").text
    assert 'href="/joueur/lieux/tower-town/plan"' in profile
    # Another player sees it too; an unknown place or a place without map stays 404.
    login(other_client, "yara")
    assert other_client.get("/joueur/lieux/tower-town/plan").status_code == 200
    assert other_client.get("/joueur/lieux/low-ward/plan").status_code == 404
    assert other_client.get("/joueur/lieux/Bad_Key/plan").status_code == 404
    # Taken back: 404 again.
    assert _give(client, "mj") == 303
    assert other_client.get("/joueur/lieux/tower-town/plan").status_code == 404


def test_inactive_player_gets_nothing(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    town = _world(db)
    _import(db, tmp_path)
    place_maps.set_visibility(db, place_maps.get_map(db, town), "joueurs")
    login(other_client, "zed")
    assert other_client.get("/joueur/lieux/tower-town/plan").status_code == 200
    from app.models import User

    db.scalar(select(User).where(User.login == "zed")).is_active = False
    db.commit()
    response = other_client.get("/joueur/lieux/tower-town/plan", follow_redirects=False)
    assert response.status_code in (303, 404)


def test_player_links_follow_place_reachable(
    other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    town = _world(db)
    _import(db, tmp_path)
    place_maps.set_visibility(db, place_maps.get_map(db, town), "joueurs")
    login(other_client, "zed")
    page = other_client.get("/joueur/lieux/tower-town/plan").text
    assert 'href="/joueur/lieux/' not in page
    # Reveal the town and the stair, reachable through a revealed app organisation.
    guild = Organisation(key="lantern-guild", name="Lantern Guild", visibility="joueurs")
    db.add(guild)
    db.flush()
    town.visibility = "joueurs"
    town.app_owner_id = guild.id
    stair = db.scalar(select(Place).where(Place.key == "lantern-stair"))
    stair.visibility = "joueurs"
    db.commit()
    page = other_client.get("/joueur/lieux/tower-town/plan").text
    links = set(re.findall(r'href="(/joueur/lieux/[^"]+)"', page))
    assert links == {"/joueur/lieux/tower-town", "/joueur/lieux/lantern-stair"}


def test_visibility_post_refusals(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    _world(db)
    _import(db, tmp_path)
    visitor = client.post("/mj/lieux/tower-town/plan/visibilite", data={"valeur": "joueurs"})
    assert visitor.status_code in (303, 403)
    login(other_client, "zed")
    token = csrf_token(other_client, "/joueur/profil")
    refused = other_client.post(
        "/mj/lieux/tower-town/plan/visibilite",
        data={"valeur": "joueurs", "csrf_token": token},
        follow_redirects=False,
    )
    assert refused.status_code == 404
    login(client, "maitre")
    assert _give(client, "tous") == 400
    assert db.scalar(select(PlaceMap.visibility)) == "mj"


def test_refusals(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    _world(db)
    _import(db, tmp_path)
    for path in (
        "/mj/lieux/tower-town/plan",
        "/mj/lieux/tower-town/plan?secrets=1",
        "/mj/lieux/tower-town/plan?vue=joueur",
    ):
        assert client.get(path, follow_redirects=False).status_code == 303
    login(other_client, "zed")
    assert other_client.get("/mj/lieux/tower-town/plan").status_code == 404
    assert other_client.get("/mj/lieux/tower-town/plan?vue=joueur").status_code == 404
    assert other_client.get("/joueur/lieux/tower-town/plan").status_code == 404
    login(client, "maitre")
    assert client.get("/mj/lieux/low-ward/plan").status_code == 404
    assert client.get("/mj/lieux/no-such-place/plan").status_code == 404
    for path in ("/mj/lieux/tower-town/plan?secrets=1", "/mj/lieux/tower-town/plan?vue=joueur"):
        assert client.get(path).status_code == 200


def test_city_map_link_on_the_place_page(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    town = _world(db)
    _import(db, tmp_path)
    login(client, "maitre")
    assert 'href="/mj/lieux/tower-town/plan"' in client.get("/mj/lieux/tower-town").text
    # A tier of the map has the button too: it opens the City Map at its own fold (this map
    # has no tier maps); a place drawn on a tier opens the map at that tier.
    low_ward = client.get("/mj/lieux/low-ward").text
    assert 'href="/mj/lieux/tower-town/plan#tier-low-ward">City Map</a>' in low_ward
    for key in ("ferry-gate", "ferry-gate-tollbooth"):
        page = client.get(f"/mj/lieux/{key}").text
        assert 'href="/mj/lieux/tower-town/plan#tier-low-ward">City Map</a>' in page
    assert client.get("/mj/lieux/tower-town/plan").status_code == 200
    town.visibility = "joueurs"
    db.commit()
    login(other_client, "zed")
    player = other_client.get("/joueur/lieux/tower-town")
    assert "/plan" not in player.text
    assert "City Map" not in player.text
    # Once given, the player place page links the player map (never the DM one). The town is
    # made reachable through a revealed app organisation, as in the test above.
    guild = Organisation(key="lantern-guild", name="Lantern Guild", visibility="joueurs")
    db.add(guild)
    db.flush()
    town.app_owner_id = guild.id
    db.commit()
    hidden = other_client.get("/joueur/lieux/tower-town")
    assert hidden.status_code == 200
    assert "/plan" not in hidden.text
    assert _give(client) == 303
    player = other_client.get("/joueur/lieux/tower-town").text
    assert 'href="/joueur/lieux/tower-town/plan"' in player
    assert "/mj/lieux/tower-town/plan" not in player
    assert "City Map" not in player


def test_cli_import_maps(db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from app.cli import main as cli_main

    _world(db)
    path = _write(tmp_path)
    assert cli_main(["import-maps", str(path), "--dry-run"]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert db.scalar(select(func.count()).select_from(PlaceMap)) == 0
    assert cli_main(["import-maps", str(path)]) == 0
    assert "created" in capsys.readouterr().out
    assert cli_main(["import-maps", str(tmp_path / "absent")]) == 1


def _node(key: str, label: str, x: float, y: float, side: str = "right") -> place_maps.NodeView:
    label_x, label_y, anchor = place_maps._label_position(x, y, side)
    return place_maps.NodeView(
        key=key,
        name=label,
        label=label,
        href=None,
        kind_label="",
        location="",
        people=(),
        note="",
        stated=True,
        secret=False,
        tier="",
        x=x,
        y=y,
        label_x=label_x,
        label_y=label_y,
        anchor=anchor,
        tooltip="",
        layout="",
    )


def _boxes(nodes: list[place_maps.NodeView], texts: list[place_maps.TextView]) -> list:
    boxes = [
        place_maps._text_box(n.label_x, n.label_y, n.anchor, n.label, place_maps.NAME_CHAR)
        for n in nodes
    ]
    boxes += [place_maps._text_box(t.x, t.y, "start", t.text, place_maps.NOTE_CHAR) for t in texts]
    return boxes


def test_no_text_of_the_drawing_is_printed_over_another() -> None:
    # Two dots a few units apart with their names on the same side, and an annotation written
    # right across the first name: as placed by the file, everything collides.
    nodes = [
        _node("lantern-stair", "Lantern Stair", 400, 300),
        _node("bell-hall", "Bell Hall of the Ferrymen", 404, 306),
    ]
    texts = [place_maps.TextView("Fog most mornings", 410, 304, False)]
    before = _boxes(nodes, texts)
    assert any(place_maps._hits(box, before[:n] + before[n + 1 :]) for n, box in enumerate(before))
    moved = place_maps._declutter(nodes, texts, [])
    after = _boxes(nodes, moved)
    assert not any(place_maps._hits(box, after[:n] + after[n + 1 :]) for n, box in enumerate(after))
    # Names and the annotation moved; the dots did not.
    assert [(node.x, node.y) for node in nodes] == [(400, 300), (404, 306)]
    assert (moved[0].x, moved[0].y) != (410, 304)


def test_a_text_that_crosses_nothing_stays_where_the_file_put_it() -> None:
    nodes = [_node("far-harbour", "Far Harbour", 200, 200, "left")]
    texts = [place_maps.TextView("Salt wind", 600, 500, False)]
    moved = place_maps._declutter(nodes, texts, [])
    assert moved == texts
    assert nodes[0].anchor == "end"


def test_an_annotation_is_not_written_across_a_big_way() -> None:
    # A stairway runs down the middle of the annotation: the annotation moves off it.
    way = place_maps._way_boxes(460, 200, 460, 400, 9)
    texts = [place_maps.TextView("Old walls of the upper town", 410, 304, False)]
    assert place_maps._hits(_boxes([], texts)[0], way)
    moved = place_maps._declutter([], texts, [], way, [])
    assert not place_maps._hits(_boxes([], moved)[0], way)
