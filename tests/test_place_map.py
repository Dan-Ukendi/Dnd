"""City maps (team 3, MAP): TOML import of `place_maps`, and the DM page `/mj/lieux/<key>/plan`.

Every name here is INVENTED. No World Anvil article is needed anywhere.
"""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Npc, Place, PlaceMap, Position, Role, WaArticle
from app.services import place_maps
from app.services.map_import import MapFileError, import_maps, load_map_file
from tests.factories import login, make_user

GM_SECRET = "The ferryman hides smuggled salt under the planks."
NPC_SECRET = "Quillon owes the Guild forty crowns."

MAP_TOML = """
place = "tower-town"
title = "City Map of Tower Town"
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

[[tiers]]
key = "high-ward"
name = "High Ward"
altitude = [600, 1100]
order = 1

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

[[nodes]]
key = "ferry-gate"
tier = "low-ward"
label = "Ferry Gate"
x = 480
y = 150

[[nodes]]
key = "bell-hall"
tier = "high-ward"
label = "Bell Hall"
x = 520
y = 950
stated = false
layout = "rings"
children = ["bell-hall-outer", "bell-hall-heart"]
note = "Drawn near the top."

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

[[links]]
from = "lantern-stair"
to = "bell-hall"
kind = "ladder"

[[links]]
from = "bell-hall"
to = "whisper-vault"
kind = "gallery"
layer = "secret"

[[labels]]
text = "Windy side"
x = 50
y = 1000

[[labels]]
text = "Hidden sluice"
x = 200
y = 400
layer = "secret"

[[labels]]
text = "Rope store"
parent = "ferry-gate"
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
    db.add_all([npc, keeper])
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


# ----------------------------------------------------------------------------- import


def test_import_creates_then_is_unchanged_and_needs_no_article(db: Session, tmp_path: Path) -> None:
    _world(db)
    assert db.scalar(select(func.count()).select_from(WaArticle)) == 0
    lines = _import(db, tmp_path)
    assert [(line.status, line.label) for line in lines] == [("created", "map tower-town")]
    row = db.scalar(select(PlaceMap))
    assert row.title == "City Map of Tower Town"
    assert row.source_file == "tower-town.toml"
    assert {n["key"] for n in row.data["nodes"]} >= {"ferry-gate", "whisper-vault"}
    assert [line.status for line in _import(db, tmp_path)] == ["unchanged"]
    changed = MAP_TOML.replace('title = "City Map of Tower Town"', 'title = "Tower Town Map"')
    assert [line.status for line in _import(db, tmp_path, changed)] == ["updated"]
    assert db.scalar(select(func.count()).select_from(PlaceMap)) == 1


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


def test_unknown_places_fail_all_or_nothing(db: Session, tmp_path: Path) -> None:
    _world(db)
    text = MAP_TOML.replace('key = "whisper-vault"', 'key = "ghost-cellar"').replace(
        '"whisper-vault"', '"ghost-cellar"'
    )
    text = text.replace('place = "salt-flats"', 'place = "lost-marsh"')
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


# ----------------------------------------------------------------------------- service


def test_build_map_hides_the_secret_layer_by_default(db: Session, tmp_path: Path) -> None:
    town = _world(db)
    _import(db, tmp_path)
    assert place_maps.has_map(db, town)
    plain = place_maps.build_map(db, town)
    assert "whisper-vault" not in {n.key for n in plain.nodes}
    assert all(not link.secret for link in plain.links)
    assert "Hidden sluice" not in {t.text for t in plain.texts}
    assert plain.has_secrets and not plain.secrets
    shown = place_maps.build_map(db, town, secrets=True)
    assert "whisper-vault" in {n.key for n in shown.nodes}
    assert any(link.secret for link in shown.links)
    hall = next(n for n in shown.nodes if n.key == "bell-hall")
    assert [r.child.key for r in hall.rings] == ["bell-hall-outer"]
    assert hall.centre.key == "bell-hall-heart"
    assert hall.people == ("Ossa Bellwright",)
    gate = next(n for n in plain.nodes if n.key == "ferry-gate")
    assert gate.texts == ["Rope store"]
    assert [c.key for c in gate.children] == ["ferry-gate-tollbooth"]
    assert "Quillon Marsh" in gate.tooltip
    assert place_maps.build_map(db, db.scalar(select(Place).where(Place.key == "low-ward"))) is None


# ----------------------------------------------------------------------------- page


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
    assert "Schematic, not to scale" in page
    assert "Show Secrets" in page
    assert 'role="img"' in page
    # Secret layer absent by default.
    assert "Whisper Vault" not in page
    assert "Hidden sluice" not in page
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
    assert "Hidden sluice" in page
    assert "Hide Secrets" in page
    assert GM_SECRET not in page


def test_refusals(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    _world(db)
    _import(db, tmp_path)
    visitor = client.get("/mj/lieux/tower-town/plan", follow_redirects=False)
    assert visitor.status_code == 303
    login(other_client, "zed")
    assert other_client.get("/mj/lieux/tower-town/plan").status_code == 404
    assert other_client.get("/joueur/lieux/tower-town/plan").status_code == 404
    login(client, "maitre")
    assert client.get("/mj/lieux/low-ward/plan").status_code == 404
    assert client.get("/mj/lieux/no-such-place/plan").status_code == 404


def test_city_map_link_on_the_dm_place_page_only(
    client: TestClient, other_client: TestClient, db: Session, tmp_path: Path
) -> None:
    town = _world(db)
    _import(db, tmp_path)
    login(client, "maitre")
    assert 'href="/mj/lieux/tower-town/plan"' in client.get("/mj/lieux/tower-town").text
    assert "/plan" not in client.get("/mj/lieux/low-ward").text
    town.visibility = "joueurs"
    db.commit()
    login(other_client, "zed")
    player = other_client.get("/joueur/lieux/tower-town")
    assert "/plan" not in player.text
    assert "City Map" not in player.text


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
