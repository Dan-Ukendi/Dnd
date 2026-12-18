import hashlib
import io
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Battle, BattleMap, BattleToken, Role
from app.services.battle.battles import (
    BattleError,
    LibraryEntry,
    create_battle,
    detect_grid,
    dim_sides,
    import_library,
    import_map,
    player_sight,
)
from app.services.battle.sight import Sight, everything
from tests.factories import csrf_token, login, make_character, make_user

CELL = 10
COLS, ROWS = 32, 24


def png(width: int, height: int, grid: int | None = None) -> bytes:
    image = Image.new("RGB", (width, height), (70, 110, 60))
    if grid:
        draw = ImageDraw.Draw(image)
        for x in range(grid, width, grid):
            draw.line([(x, 0), (x, height)], fill=(20, 20, 20), width=2)
        for y in range(grid, height, grid):
            draw.line([(0, y), (width, y)], fill=(20, 20, 20), width=2)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


@pytest.fixture
def battle_map(db: Session) -> BattleMap:
    battle_map, _ = import_map(db, "Forêt", png(COLS * CELL, ROWS * CELL), "foret-32x24.png")
    return battle_map


@pytest.fixture
def battle(db: Session, battle_map: BattleMap) -> Battle:
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zilvra", make_user(db, "alice"))
    make_character(db, "Khaetar Voss", make_user(db, "bob"))
    enemies = [("noir", "Troll"), ("vert", "Gobelin 1"), ("vert", "Gobelin 2")]
    return create_battle(db, battle_map, "Combat 1", enemies)


def tokens(db: Session, battle: Battle) -> dict[str, BattleToken]:
    return {
        token.label: token
        for token in db.query(BattleToken).filter(BattleToken.battle_id == battle.id)
    }


def place(db: Session, battle: Battle, cells: dict[str, tuple[int, int]]) -> None:
    found = tokens(db, battle)
    for label, (col, row) in cells.items():
        found[label].col, found[label].row = col, row
    db.commit()


def move(
    client: TestClient, battle: Battle, token: BattleToken, col: int, row: int, page: str = "/mj"
) -> int:
    token_value = csrf_token(client, page)
    return client.post(
        f"/mj/combat/{battle.id}/pions/{token.id}",
        data={"col": str(col), "row": str(row)},
        headers={"X-CSRF-Token": token_value},
    ).status_code


def post_form(client: TestClient, url: str, data: dict, page: str = "/mj/combat"):
    return client.post(
        url, data={**data, "csrf_token": csrf_token(client, page)}, follow_redirects=False
    )


def test_detect_grid_from_lines() -> None:
    with Image.open(io.BytesIO(png(12 * 40, 8 * 40, grid=40))) as image:
        assert detect_grid(image) == (12, 8)
    with Image.open(io.BytesIO(png(480, 320))) as image:
        assert detect_grid(image) is None


def test_import_library_is_idempotent(db: Session, tmp_path: Path) -> None:
    (tmp_path / "pack").mkdir()
    (tmp_path / "pack" / "Big-Gridded-30x20-Map.png").write_bytes(png(3000, 2000))
    (tmp_path / "lines.png").write_bytes(png(10 * 50, 6 * 50, grid=50))
    (tmp_path / "plain.png").write_bytes(png(400, 300))
    legacy = png(160, 120)
    (tmp_path / "legacy-16x12.png").write_bytes(legacy)
    sha = hashlib.sha256(legacy).hexdigest()
    db.add(
        BattleMap(
            name="Combat 1",
            cols=16,
            rows=12,
            image=legacy,
            image_type="image/png",
            image_sha256=sha,
            source_sha256=sha,
        )
    )
    db.commit()
    entries = (
        LibraryEntry("Grande carte", "pack/Big-Gridded-30x20-Map.png"),
        LibraryEntry("Quadrillage", "lines.png"),
        LibraryEntry("Sans grille", "plain.png"),
        LibraryEntry("Clairière", "legacy-16x12.png"),
        LibraryEntry("Absente", "missing.png"),
    )
    first = {entry.title: status for entry, _, status in import_library(db, tmp_path, entries)}
    assert first == {
        "Grande carte": "created",
        "Quadrillage": "created",
        "Sans grille": "error: grid not found",
        "Clairière": "updated",
        "Absente": "missing",
    }
    maps = {item.name: item for item in db.query(BattleMap)}
    assert set(maps) == {"Grande carte", "Quadrillage", "Clairière"}
    assert (maps["Grande carte"].cols, maps["Grande carte"].rows) == (30, 20)
    assert (maps["Quadrillage"].cols, maps["Quadrillage"].rows) == (10, 6)
    assert maps["Clairière"].image_type == "image/webp"
    with Image.open(io.BytesIO(maps["Grande carte"].image)) as image:
        assert image.format == "WEBP" and image.size == (2400, 1600)
    with Image.open(io.BytesIO(maps["Grande carte"].thumbnail)) as image:
        assert max(image.size) == 480
    second = {entry.title: status for entry, _, status in import_library(db, tmp_path, entries)}
    assert second["Grande carte"] == second["Quadrillage"] == second["Clairière"] == "unchanged"
    assert db.query(BattleMap).count() == 3


def test_dm_creates_a_battle_in_two_steps(
    client: TestClient, db: Session, battle_map: BattleMap
) -> None:
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zilvra", make_user(db, "alice"))
    make_character(db, "Khaetar Voss", make_user(db, "bob"))
    login(client, "maitre")
    empty = client.get("/mj/combat").text
    assert 'href="/mj/combat/nouveau"' in empty
    # Step 1 opens on every ready map (imported ones too), then the places; the library page stays.
    step1 = client.get("/mj/combat/nouveau").text
    assert 'href="/mj/combat/nouveau?bibliotheque=1"' in step1
    assert f'href="/mj/combat/nouveau?carte={battle_map.id}"' in step1 and "Forêt" in step1
    library = client.get("/mj/combat/nouveau?bibliotheque=1").text
    assert f"/mj/combat/nouveau?carte={battle_map.id}" in library and "Forêt" in library
    thumbnail = client.get(f"/mj/combat/cartes/{battle_map.id}/apercu")
    assert thumbnail.status_code == 200 and thumbnail.headers["content-type"] == "image/webp"
    step2 = client.get("/mj/combat/nouveau", params={"carte": battle_map.id}).text
    assert "Step 2 of 2" in step2 and 'name="nom_combat"' in step2
    assert 'type="number"' not in step2 and "added on the board" in step2  # no enemy counts
    response = client.post(
        "/mj/combat",
        data={
            "csrf_token": csrf_token(client, "/mj/combat"),
            "carte": str(battle_map.id),
            "nom_combat": "Embuscade",
            "type_ennemi": ["noir", "bleu", "vert"],
            "nombre": ["2", "1", "1"],
            "nom_type": ["Troll", "Dragon", "  "],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    battle = db.query(Battle).one()
    assert response.headers["location"] == f"/mj/combat/{battle.id}"
    assert battle.name == "Embuscade" and battle.map_id == battle_map.id
    found = [(token.label, token.color, token.size) for token in battle.tokens]
    assert found == [
        ("Zilvra", "#9a9a9a", "medium"),
        ("Khaetar", "#c0392b", "medium"),
        ("Troll 1", "#111111", "medium"),
        ("Troll 2", "#111111", "medium"),
        ("Dragon", "#1864ab", "medium"),
        ("Green", "#2b8a3e", "medium"),
    ]
    party = tokens(db, battle)
    assert party["Zilvra"].character.name == "Zilvra"
    assert party["Khaetar"].character.name == "Khaetar Voss"
    page = client.get(f"/mj/combat/{battle.id}").text
    assert "data-battle-dm" in page and "Embuscade" in page
    for mark, ink in (("Z", "dark"), ("K", "light"), ("A1", "light"), ("B", "light")):
        assert f'data-mark="{mark}" data-ink="{ink}"' in page


def test_names_of_battles_and_enemies_are_unique(db: Session, battle_map: BattleMap) -> None:
    battle = create_battle(db, battle_map, "", [("vert", "Gobelin"), ("vert", "Gobelin")])
    assert battle.name == "Combat 1"
    assert [token.label for token in battle.tokens] == ["Gobelin", "Gobelin 2"]
    assert all(token.character_id is None for token in battle.tokens)
    again = create_battle(db, battle_map, "Combat 1", [])
    assert again.name == "Combat 1 2"
    with pytest.raises(BattleError):
        create_battle(db, battle_map, "X", [("rose", "Troll")])


def test_create_battle_requires_dm_and_csrf(
    client: TestClient, db: Session, battle: Battle, battle_map: BattleMap
) -> None:
    data = {"carte": str(battle_map.id), "couleur": "noir", "nom": "Troll"}
    login(client, "maitre")
    assert client.post("/mj/combat", data=data).status_code == 403
    for url in (f"/mj/combat/{battle.id}/terminer", f"/mj/combat/{battle.id}/reprendre"):
        assert client.post(url).status_code == 403
    client.cookies.clear()
    login(client, "alice")
    assert post_form(client, "/mj/combat", data, page="/joueur").status_code == 404
    assert post_form(client, f"/mj/combat/{battle.id}/terminer", {}, "/joueur").status_code == 404
    assert client.get("/mj/combat/nouveau").status_code == 404
    assert client.get(f"/mj/combat/cartes/{battle_map.id}/apercu").status_code == 404
    db.expire_all()
    assert db.query(Battle).count() == 1 and battle.ended_at is None


def test_players_see_the_newest_active_battle(
    client: TestClient,
    other_client: TestClient,
    db: Session,
    battle: Battle,
    battle_map: BattleMap,
) -> None:
    newer = create_battle(db, battle_map, "Combat 2", [("cyan", "Dragon")])
    place(db, battle, {"Zilvra": (3, 3)})
    place(db, newer, {"Zilvra": (20, 20), "Dragon": (21, 21)})
    login(client, "alice")
    page = client.get("/joueur/combat").text
    assert "Combat 2" in page and 'data-self-col="20"' in page and "Enemy" in page
    dm = other_client
    login(dm, "maitre")
    assert post_form(dm, f"/mj/combat/{newer.id}/terminer", {}).status_code == 303
    assert "Visible to Players" in dm.get(f"/mj/combat/{battle.id}").text
    page = client.get("/joueur/combat").text
    assert "Combat 1" in page and 'data-self-col="3"' in page
    assert post_form(dm, f"/mj/combat/{newer.id}/reprendre", {}).status_code == 303
    assert "Combat 2" in client.get("/joueur/combat").text
    post_form(dm, f"/mj/combat/{newer.id}/terminer", {})
    post_form(dm, f"/mj/combat/{battle.id}/terminer", {})
    assert "No Battle" in client.get("/joueur/combat").text
    assert "No Battle Running" in dm.get("/mj/combat").text


def test_dm_places_and_moves_a_token(client: TestClient, db: Session, battle: Battle) -> None:
    login(client, "maitre")
    page = client.get("/mj/combat")
    assert page.status_code == 200
    assert "data-battle-dm" in page.text
    assert 'href="/mj/combat"' in client.get("/mj").text
    troll = tokens(db, battle)["Troll"]
    assert move(client, battle, troll, 4, 5) == 204
    db.expire_all()
    assert (troll.col, troll.row) == (4, 5)
    assert move(client, battle, troll, COLS, 0) == 422
    assert move(client, battle, troll, -1, 0) == 422
    db.expire_all()
    assert (troll.col, troll.row) == (4, 5)
    assert f'data-battle-token="{troll.id}"' in client.get("/mj/combat").text
    full = client.get(f"/mj/combat/{battle.id}/carte")
    assert full.status_code == 200 and full.headers["content-type"] == "image/webp"


def test_dm_turns_a_token(client: TestClient, db: Session, battle: Battle) -> None:
    login(client, "maitre")
    troll = tokens(db, battle)["Troll"]
    move(client, battle, troll, 4, 5)
    url = f"/mj/combat/{battle.id}/pions/{troll.id}/orientation"
    headers = {"X-CSRF-Token": csrf_token(client, "/mj/combat")}
    assert client.post(url, data={"side": "left"}, headers=headers).status_code == 204
    assert client.post(url, data={"side": "up"}, headers=headers).status_code == 422
    db.expire_all()
    assert troll.turned == "left"
    page = client.get("/mj/combat").text
    assert 'data-side="left"' in page and "look the other way" not in page


def test_dm_kills_an_enemy(client: TestClient, db: Session, battle: Battle) -> None:
    login(client, "maitre")
    troll = tokens(db, battle)["Troll"]
    move(client, battle, troll, 4, 5)
    url = f"/mj/combat/{battle.id}/pions/{troll.id}/tuer"
    data = {"csrf_token": csrf_token(client, "/mj/combat")}
    assert client.post(url, data=data, follow_redirects=False).status_code == 303
    db.expire_all()
    assert troll.defeated and troll.col is None
    assert move(client, battle, troll, 1, 1) == 404
    pc = next(token for token in tokens(db, battle).values() if token.character_id is not None)
    pc_url = f"/mj/combat/{battle.id}/pions/{pc.id}/tuer"
    assert client.post(pc_url, data=data, follow_redirects=False).status_code == 404


def test_dm_resets_the_map(client: TestClient, db: Session, battle: Battle) -> None:
    login(client, "maitre")
    troll = tokens(db, battle)["Troll"]
    move(client, battle, troll, 4, 5)
    response = post_form(client, f"/mj/combat/{battle.id}/reinitialiser", {})
    assert response.status_code == 303
    assert response.headers["location"] == f"/mj/combat/{battle.id}"
    db.expire_all()
    assert all(token.col is None and token.row is None for token in tokens(db, battle).values())


def test_move_requires_csrf(client: TestClient, db: Session, battle: Battle) -> None:
    login(client, "maitre")
    troll = tokens(db, battle)["Troll"]
    response = client.post(f"/mj/combat/{battle.id}/pions/{troll.id}", data={"col": 1, "row": 1})
    assert response.status_code == 403
    db.expire_all()
    assert troll.col is None


def test_players_cannot_reach_the_dm_battle(
    client: TestClient, db: Session, battle: Battle
) -> None:
    login(client, "alice")
    troll = tokens(db, battle)["Troll"]
    assert client.get("/mj/combat").status_code == 404
    assert client.get(f"/mj/combat/{battle.id}").status_code == 404
    assert client.get(f"/mj/combat/{battle.id}/carte").status_code == 404
    assert move(client, battle, troll, 1, 1, page="/joueur") == 404
    db.expire_all()
    assert troll.col is None


def test_a_map_without_obstacles_shows_everything(
    client: TestClient, db: Session, battle: Battle
) -> None:
    place(
        db,
        battle,
        {"Zilvra": (10, 10), "Troll": (12, 13), "Gobelin 1": (31, 23), "Khaetar": (0, 0)},
    )
    found = tokens(db, battle)
    login(client, "alice")
    assert 'href="/joueur/combat"' in client.get("/joueur").text
    page = client.get("/joueur/combat")
    assert page.status_code == 200
    assert 'hx-trigger="every 3s, stage-free"' in page.text
    shown = set(map(int, re.findall(r'data-battle-token="(\d+)"', page.text)))
    assert shown == {found[label].id for label in ("Zilvra", "Troll", "Gobelin 1", "Khaetar")}
    assert 'data-col="12" data-row="13"' in page.text
    assert "Troll" not in page.text and "Forêt" not in page.text
    view = client.get("/joueur/combat/vue")
    assert view.status_code == 200 and "<html" not in view.text
    address = re.search(r'data-picture="([^"]+)"', view.text).group(1).replace("&amp;", "&")
    image = client.get(address)
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    assert image.headers["cache-control"] == "private, max-age=3600"
    with Image.open(io.BytesIO(image.content)) as picture:
        assert picture.size == (COLS * CELL, ROWS * CELL)  # smaller than the limit: as stored
    again = client.get(address, headers={"If-None-Match": image.headers["etag"]})
    assert again.status_code == 304 and again.content == b""
    for wrong in ("", "?vue=" + "0" * 16, "?fenetre=0-0-16-12"):
        assert client.get(f"/joueur/combat/carte{wrong}").status_code == 404


def test_unplaced_player_and_player_without_battle(
    client: TestClient, other_client: TestClient, db: Session, battle: Battle
) -> None:
    login(client, "alice")
    page = client.get("/joueur/combat").text
    assert "not on the map yet" in page and "data-battle-token" not in page
    assert client.get("/joueur/combat/carte").status_code == 404
    make_user(db, "carl")
    login(other_client, "carl")
    assert "No Battle" in other_client.get("/joueur/combat").text


def test_player_view_works_in_passwordless_mode(
    client: TestClient, db: Session, battle: Battle, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "passwordless_login", True)
    place(db, battle, {"Zilvra": (3, 3)})
    client.post(
        "/connexion",
        data={
            "mode": "joueur",
            "login": "alice",
            "csrf_token": csrf_token(client, "/connexion/mj"),
        },
    )
    assert 'data-self-col="3"' in client.get("/joueur/combat").text
    assert client.get("/mj/combat").status_code == 404


def test_migration_moves_the_first_battle_map_into_the_library(db: Session) -> None:
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    image = png(COLS * CELL, ROWS * CELL)
    sha = hashlib.sha256(image).hexdigest()
    db.rollback()
    command.downgrade(config, "0026")
    try:
        db.execute(
            text(
                "INSERT INTO battles (name, cols, rows, image, image_type, image_sha256) "
                "VALUES ('Combat 1', 32, 24, :image, 'image/png', :sha)"
            ),
            {"image": image, "sha": sha},
        )
        db.execute(
            text(
                "INSERT INTO battle_tokens (battle_id, label, color) VALUES (1, 'Troll', '#111111')"
            )
        )
        db.commit()
        command.upgrade(config, "head")
        battle = db.query(Battle).one()
        assert battle.map is not None and battle.ended_at is None
        assert (battle.map.name, battle.cols, battle.rows) == ("Combat 1", 32, 24)
        assert battle.map.source_sha256 == sha and battle.map.image == image
        assert [token.label for token in battle.tokens] == ["Troll"]
        renamed, status = import_map(db, "Clairière en forêt", image, "il_1588xN.webp")
        assert status == "updated" and renamed.id == battle.map.id
        assert (renamed.cols, renamed.rows) == (32, 24) and renamed.image_type == "image/webp"
    finally:
        db.rollback()
        command.upgrade(config, "head")


def test_every_played_character_joins_new_battles(db: Session, battle_map: BattleMap) -> None:
    from app.services.battle.battles import PARTY_COLORS, create_battle

    make_character(db, "Zilvra", make_user(db, "alice"))
    make_character(db, "Khaetar Voss", make_user(db, "bob"))
    lilith = make_character(db, "Lilith Akkadien", make_user(db, "carol"))
    make_character(db, "Absent", make_user(db, "dave", active=False))
    battle = create_battle(db, battle_map, "Combat", [])
    found = [(token.label, token.color, token.character_id) for token in battle.tokens]
    assert found[0][:2] == ("Zilvra", "#9a9a9a")
    assert found[1][:2] == ("Khaetar", "#c0392b")
    assert found[2] == ("Lilith", PARTY_COLORS["lilith"], lilith.id)
    assert len(found) == 3


def test_dm_adds_a_missing_played_character(
    client: TestClient, db: Session, battle_map: BattleMap
) -> None:
    from app.services.battle.battles import create_battle

    make_user(db, "maitre", Role.DM)
    make_character(db, "Zilvra", make_user(db, "alice"))
    battle = create_battle(db, battle_map, "Combat", [])
    lilith = make_character(db, "Lilith Akkadien", make_user(db, "carol"))
    db.commit()
    login(client, "maitre")
    page = client.get(f"/mj/combat/{battle.id}").text
    assert "Add Lilith Akkadien to the Battle" in page
    response = client.post(
        f"/mj/combat/{battle.id}/invites/{lilith.id}",
        data={"csrf_token": csrf_token(client)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    assert [token.label for token in battle.tokens] == ["Zilvra", "Lilith"]


def _distance(first: str, second: str) -> float:
    one, two = (
        [int(color[index : index + 2], 16) for index in (1, 3, 5)] for color in (first, second)
    )
    return sum((a - b) ** 2 for a, b in zip(one, two, strict=True)) ** 0.5


def test_the_palettes_never_share_a_colour_and_stay_apart() -> None:
    from itertools import combinations

    from app.services.battle.battles import ENEMY_COLORS, GUEST_COLORS, PARTY_COLORS, PLAYER_COLORS

    enemies = [color.color for color in ENEMY_COLORS]
    every = [*PARTY_COLORS.values(), *PLAYER_COLORS, *GUEST_COLORS, *enemies]
    assert len(set(every)) == len(every)
    assert all(_distance(a, b) >= 60 for a, b in combinations(every, 2))
    assert [color.mark for color in ENEMY_COLORS] == ["A", "B", "C", "D", "E", "F"]
    players = [*PARTY_COLORS.values(), *PLAYER_COLORS, *GUEST_COLORS]
    assert all(_distance(enemy, player) >= 90 for enemy in enemies for player in players)


def test_no_two_characters_ever_share_a_colour(db: Session, battle_map: BattleMap) -> None:
    from app.services.battle.battles import ENEMY_COLORS, PARTY_COLORS, add_guest

    make_character(db, "Zilvra", make_user(db, "alice"))
    make_character(db, "Khaetar Voss", make_user(db, "bob"))
    for number in range(12):
        make_character(db, f"Hero{number} Test", make_user(db, f"hero{number}"))
    for number in range(9):
        guest = make_character(db, f"Guest{number} Test", make_user(db, f"guest{number}"))
        guest.is_guest = True
    db.commit()
    enemies = [(color.key, f"{color.label} {n}") for color in ENEMY_COLORS for n in (1, 2)]
    battle = create_battle(db, battle_map, "Foule", enemies)
    late = make_character(db, "Lilith Akkadien", make_user(db, "carol"))
    late_guest = make_character(db, "Late Guest", make_user(db, "lateguest"))
    late_guest.is_guest = True
    db.commit()
    add_guest(db, battle, late)
    add_guest(db, battle, late_guest)
    db.commit()
    characters = [token for token in battle.tokens if token.character_id is not None]
    colours = [token.color for token in characters]
    assert len(characters) == 25 and len(set(colours)) == 25
    assert not set(colours) & {color.color for color in ENEMY_COLORS}
    by_label = {token.label: token.color for token in characters}
    assert by_label["Zilvra"] == PARTY_COLORS["zilvra"]
    assert by_label["Khaetar"] == PARTY_COLORS["khaetar"]
    assert by_label["Lilith"] == PARTY_COLORS["lilith"]
    assert all(re.fullmatch(r"#[0-9a-f]{6}", colour) for colour in colours)


def test_a_fixed_colour_is_never_given_to_someone_else(db: Session, battle_map: BattleMap) -> None:
    from app.services.battle.battles import PARTY_COLORS

    for number in range(8):
        make_character(db, f"Other{number} Test", make_user(db, f"other{number}"))
    db.commit()
    battle = create_battle(db, battle_map, "Sans eux", [])
    assert not {token.color for token in battle.tokens} & set(PARTY_COLORS.values())


def test_players_see_the_enemy_letter_but_not_its_name(
    client: TestClient, db: Session, battle_map: BattleMap
) -> None:
    make_character(db, "Zilvra", make_user(db, "alice"))
    battle = create_battle(db, battle_map, "Combat", [("jaune", "Troll secret")])
    place(db, battle, {"Zilvra": (3, 3), "Troll secret": (4, 4)})
    login(client, "alice")
    page = client.get("/joueur/combat/vue").text
    assert 'data-mark="C" data-ink="dark"' in page and 'data-mark="Z"' in page
    assert "Troll secret" not in page


def test_dim_sides_reads_only_the_dark_of_the_sight() -> None:
    """A figure the dark touches is told so, from the squares of the sight alone."""
    lit = frozenset((col, row) for col in range(6) for row in range(2, 6))
    sight = Sight(8, 8, lit, lit)

    def token(number: int, col: int | None, row: int | None, size: str = "medium") -> BattleToken:
        return BattleToken(
            id=number, label=f"T{number}", color="#123456", size=size, col=col, row=row
        )

    found = dim_sides(
        sight,
        [
            token(1, 3, 4),  # light all around
            token(2, 3, 2),  # the square over its head is dark
            token(3, 5, 3, "large"),  # its right column is dark, and a square over it
            token(4, 4, 5, "large"),  # its lower row is dark
            token(5, 5, 5, "large"),  # one square in the light, at its top left
            token(6, None, None),  # off the map
        ],
    )
    assert found == {2: "head", 3: "head right", 4: "low", 5: "head right low"}
    # the first row has nothing over it; a map seen whole dims nobody
    assert dim_sides(Sight(8, 8, lit, lit | {(3, 0)}), [token(7, 3, 0)]) == {}
    assert dim_sides(everything(8, 8), [token(8, 0, 0, "huge"), token(9, 7, 7)]) == {}


def test_the_player_page_marks_a_figure_the_dark_touches(
    client: TestClient, db: Session, battle: Battle, battle_map: BattleMap
) -> None:
    grid = ["." * COLS] * ROWS
    for row in (9, 10):  # a block two squares high, east of Zilvra: it throws a shadow
        grid[row] = "." * 12 + "#" + "." * (COLS - 13)
    battle_map.obstacles = {"grid": grid, "walls": []}
    place(db, battle, {"Zilvra": (10, 10)})
    found = tokens(db, battle)
    sight = player_sight(battle, found["Zilvra"])
    assert sight is not None and len(sight.lit) < COLS * ROWS
    under_the_dark = [
        (col, row)
        for col, row in sorted(sight.seen)
        if row > 0 and (col, row - 1) not in sight.lit and (col, row) != (10, 10)
    ]
    in_the_light = [
        (col, row)
        for col, row in sorted(sight.seen)
        if row > 0 and (col, row - 1) in sight.lit and (col, row) not in ((10, 10), (12, 9))
    ]
    place(db, battle, {"Troll": under_the_dark[0], "Gobelin 1": in_the_light[0]})
    login(client, "alice")
    page = client.get("/joueur/combat").text

    def tag(label: str) -> str:
        return re.search(
            rf'<span class="battle-token [^>]*data-battle-token="{found[label].id}"[^>]*>', page
        ).group(0)

    assert ' data-dim="head"' in tag("Troll")
    assert "data-dim" not in tag("Gobelin 1") and "data-dim" not in tag("Zilvra")
    # the whole map (DM switch): nothing is dark, nobody is marked
    battle.sight = "all"
    db.commit()
    assert "data-dim" not in client.get("/joueur/combat").text
