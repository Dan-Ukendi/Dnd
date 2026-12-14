"""Obstacles of the battle maps: what they and the creatures do to a move, the import, the DM's
editor, what a player receives. Every map, file and creature is invented."""

import re
from collections.abc import Collection
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import Battle, BattleMap
from app.services.battle import movement, obstacles
from app.services.battle.battle_paths import Terrain
from tests.factories import bare_numbers, login
from tests.test_battle_movement import HTMX, Phone, _cell, _round, _sheet, _token, dm, fight
from tests.test_battles import COLS, ROWS, battle, battle_map, place, post_form, tokens

__all__ = ["battle", "battle_map", "dm", "fight"]  # fixtures

BLOCKED = "That square is blocked."
NO_WAY = "No way there from here, as far as you can see."
TAKEN = "That square is occupied."


def _block(
    db: Session,
    battle_map: BattleMap,
    *cells: tuple[int, int],
    low: Collection[tuple[int, int]] = (),
    walls: tuple[str, ...] = (),
) -> None:
    terrain, problems = obstacles.parse(["." * COLS] * ROWS, walls, COLS, ROWS)
    assert problems == []
    squares = Terrain(COLS, ROWS, blocked=frozenset((*cells, *low)), low=frozenset(low))
    battle_map.obstacles = {
        "grid": obstacles.grid_lines(squares),
        "walls": obstacles.wall_lines(terrain),
    }
    db.commit()


@pytest.fixture
def phone(client: TestClient, db: Session, fight: Battle) -> Phone:
    """Zilvra at (10, 10), 9 m of movement, round 1."""
    place(db, fight, {"Zilvra": (10, 10)})
    _round(db, fight)
    login(client, "alice")
    return Phone(client).open()


def _spent(db: Session, fight: Battle, label: str = "Zilvra") -> int:
    return movement.spent_ft(_token(db, fight, label))


# --- The player ---------------------------------------------------------------------------------


def test_no_diagonal(db: Session, fight: Battle, phone: Phone) -> None:
    assert "Too far" in phone.step(4, 3)
    assert phone.step(1, 1) == ""
    assert _spent(db, fight) == 10


def test_a_cart_makes_the_way_longer(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    _block(db, battle_map, low=[(11, 9), (11, 10), (12, 9), (12, 10)])
    phone.open()
    assert phone.step(1, 0) == BLOCKED
    assert phone.step(3, 0) == ""
    assert _spent(db, fight) == 25  # three squares away, five to walk
    assert "Movement: 1.5 m left of 9 m" in phone.html


def test_a_thin_wall_and_its_door(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    _block(db, battle_map, walls=("v 11 0-11 low", f"v 11 13-{ROWS - 1} low"))
    phone.open()
    assert phone.step(1, 0) == ""  # 2 down to the door on row 12, through, 2 up
    assert _spent(db, fight) == 25
    _block(db, battle_map, walls=(f"v 12 0-{ROWS - 1} low",))
    phone.open()
    assert phone.step(1, 0) == NO_WAY
    movement.dm_give_back(db, _token(db, fight, "Zilvra"))
    db.commit()
    assert phone.step(1, 0) == NO_WAY


def test_enemies_stop_a_move_and_allies_do_not(db: Session, fight: Battle, phone: Phone) -> None:
    place(db, fight, {"Khaetar": (11, 10)})
    phone.open()
    assert phone.step(1, 0) == TAKEN
    assert phone.step(2, 0) == ""  # through the ally
    assert _spent(db, fight) == 10
    assert phone.post("deplacement/annuler") == ""
    place(db, fight, {"Khaetar": (20, 20), "Troll": (11, 10)})
    phone.open()
    assert phone.step(2, 0) == ""  # around the enemy
    assert _spent(db, fight) == 20


@pytest.mark.parametrize(
    ("size", "feet"),
    [("small", 20), ("large", 25), ("tiny", 10), ("huge", 25), ("gargantuan", 25)],
)
def test_size_exception(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone, size: str, feet: int
) -> None:
    """PHB 2024: a Tiny creature or one two sizes apart is crossed, the latter at double cost."""
    _token(db, fight, "Troll").size = size
    db.commit()
    side = movement.squares_of(size)
    place(db, fight, {"Troll": (11, 10)})
    if side > 2:  # a corridor: straight through is the only way
        rows = [
            (c, r) for c in range(11, 11 + side) for r in (*range(6, 10), *range(10 + side, 16))
        ]
        _block(db, battle_map, *rows)
        _sheet(db, _token(db, fight, "Zilvra").character_id, "60 ft.")
        db.commit()
        phone.open()
        assert phone.step(side + 1, 0) == ""
        assert _spent(db, fight) == (2 * side + 1) * 5
        return
    phone.open()
    assert phone.step(side + 1, 0) == ""
    assert _spent(db, fight) == feet


def test_crosses(db: Session, fight: Battle) -> None:
    found = tokens(db, fight)
    zilvra, troll, goblin = found["Zilvra"], found["Troll"], found["Gobelin 1"]
    assert movement.crosses(zilvra, found["Khaetar"]) == "free"
    assert movement.crosses(troll, goblin) == "free"
    expected = {"tiny": "free", "small": "held", "medium": "held", "large": "held", "huge": "slow"}
    for size, answer in expected.items():
        troll.size = size
        assert movement.crosses(zilvra, troll) == answer
    assert movement.crosses(troll, zilvra) == "slow"  # both ways


def test_hidden_or_unseen_creatures_change_nothing(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    """Same answer, same cost, same page as without them."""
    _block(db, battle_map, *[(11, row) for row in range(ROWS) if row != 10])
    phone.open()
    alone = phone.client.get("/joueur/combat/vue").text
    _token(db, fight, "Troll").hidden = True
    db.commit()
    place(db, fight, {"Troll": (11, 10), "Gobelin 1": (25, 2)})
    assert phone.client.get("/joueur/combat/vue").text == alone
    assert phone.step(2, 0) == ""  # through the only gap, where the hidden troll stands
    assert _spent(db, fight) == 10
    _token(db, fight, "Troll").hidden = False
    db.commit()
    phone.open()
    assert phone.step(-2, 0) == NO_WAY  # seen, it holds the gap


def test_the_dm_moving_a_character_past_a_hidden_enemy(db: Session, fight: Battle) -> None:
    """The player reads what was spent: a detour would tell that something is there."""
    _round(db, fight)
    _token(db, fight, "Troll").hidden = True
    db.commit()
    place(db, fight, {"Zilvra": (10, 10), "Troll": (11, 10)})
    movement.dm_move(db, _token(db, fight, "Zilvra"), 12, 10)
    db.commit()
    assert _spent(db, fight) == 10


def test_a_player_gets_the_squares_in_sight_only(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    """A wall from top to bottom right of column 13."""
    wall = f"v 14 0-{ROWS - 1}"
    _block(db, battle_map, (2, 4), walls=(wall, "h 20 0-9"))
    phone.open()
    blocked = re.search(r'data-blocked="([^"]*)"', phone.html).group(1)
    assert len(blocked) == COLS * ROWS and set(blocked) == {".", "#", "?"}
    assert blocked[4 * COLS + 2] == "#" and blocked[4 * COLS + 14] == "?"
    assert f'data-walls="h 20 0-9;v 14 0-{ROWS - 1}"' in phone.html
    poll = re.search(r'hx-get="(/joueur/combat/vue\?vue=[^"]+)"', phone.html).group(1)
    assert phone.client.get(poll, headers=HTMX).status_code == 204
    view = phone.client.get("/joueur/combat/vue").text
    # what lies in the dark: not sent, and not even a reason to swap
    _block(db, battle_map, (2, 4), (30, 2), (18, 10), walls=(wall, "h 20 0-9", "v 20 4-15"))
    assert phone.client.get(poll, headers=HTMX).status_code == 204
    assert phone.client.get("/joueur/combat/vue").text == view
    _block(db, battle_map, (3, 4), walls=(wall, "h 20 0-9"))
    assert phone.client.get(poll, headers=HTMX).status_code == 200


def test_a_way_through_the_dark_is_not_used(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    """She sees the other room over a low window; the way round to it is out of sight."""
    _sheet(db, _token(db, fight, "Zilvra").character_id, "400 ft.")
    side_wall = [(11, row) for row in range(ROWS) if row not in (10, 22)]
    _block(db, battle_map, *side_wall, low=[(11, 10)], walls=("h 20 1-10",))
    zilvra = _token(db, fight, "Zilvra")
    assert (12, 10) in movement.routes_of(fight, zilvra, []).costs
    phone.open()
    assert phone.step(2, 0) == NO_WAY


def test_a_big_character_needs_its_whole_footprint(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    _token(db, fight, "Zilvra").size = "large"
    db.commit()
    _block(db, battle_map, low=[(13, row) for row in range(ROWS) if row != 10])
    phone.open()
    assert phone.step(2, 0) == BLOCKED
    assert phone.step(4, 0) == NO_WAY  # a gap one square wide
    _block(db, battle_map, low=[(13, row) for row in range(ROWS) if row not in (10, 11)])
    phone.open()
    assert phone.step(4, 0) == "" and _spent(db, fight) == 20
    assert phone.step(COLS - 15, 0) == "Pick a square of the map."  # half of it off the map


def test_a_map_without_obstacles_or_of_another_size_is_open(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    assert "data-blocked" not in phone.html and "data-walls" not in phone.html
    battle_map.obstacles = {"grid": ["###", "###"], "walls": []}  # the map was re-imported
    db.commit()
    assert obstacles.terrain_of(battle_map) == Terrain(COLS, ROWS)
    assert phone.step(6, 0) == ""


# --- The DM -------------------------------------------------------------------------------------


def test_the_dm_is_never_refused(db: Session, fight: Battle, battle_map: BattleMap) -> None:
    _round(db, fight)
    place(db, fight, {"Zilvra": (10, 10), "Troll": (5, 5)})
    _block(db, battle_map, (11, 10), (20, 20), walls=(f"v 25 0-{ROWS - 1}",))

    def drop(label: str, col: int, row: int, **options: bool) -> int:
        before = _spent(db, fight, label)
        movement.dm_move(db, _token(db, fight, label), col, row, **options)
        db.commit()
        assert _cell(db, fight, label) == (col, row)
        return _spent(db, fight, label) - before

    assert drop("Zilvra", 12, 10) == 20  # around the blocked square
    assert drop("Zilvra", 20, 20) == 90  # onto a blocked one: straight count, 8 + 10
    assert drop("Zilvra", 21, 20) == 5  # and off it again
    assert drop("Zilvra", 28, 20) == 35  # behind a wall without door: straight count
    assert drop("Zilvra", 1, 1, free=True) == 0
    assert drop("Zilvra", 5, 5) == 40  # onto the troll: the way to its square
    assert drop("Troll", 6, 6) == 10  # they share a space: nobody holds the other


def test_board_markup(db: Session, fight: Battle, battle_map: BattleMap, dm: TestClient) -> None:
    place(db, fight, {"Zilvra": (10, 10), "Troll": (5, 5)})
    url = f"/mj/combat/{fight.id}"
    page = dm.get(url).text
    assert "Show Obstacles" not in page and "Add Obstacles" in page
    assert "data-battle-range" not in page and "data-battle-route" in page
    troll = re.search(rf'id="battle-token-{_token(db, fight, "Troll").id}"[^>]*>', page).group(0)
    assert 'data-size="medium" data-enemy' in troll
    poll = re.search(r'hx-get="(/mj/combat/\d+/etat\?vue=[^"]+)"', page).group(1)
    assert dm.get(poll, headers=HTMX).status_code == 204
    _block(db, battle_map, (3, 3))
    answer = dm.get(poll, headers=HTMX)  # an open board learns that the obstacles changed
    assert answer.status_code == 200
    assert re.search(r'data-obstacles="(\w+)"', answer.text).group(1) != re.search(
        r'data-obstacles="(\w+)"', page
    ).group(1)
    page = dm.get(url).text
    assert re.search(r'data-obstacles-toggle aria-pressed="false"[^>]*>Show Obstacles', page)
    assert re.search(r"data-obstacle-layer[^>]* hidden", page)
    assert f'href="/mj/combat/cartes/{battle_map.id}?obstacles=1"' in page


# --- The editor ---------------------------------------------------------------------------------


def _drawing(*cells: tuple[int, int]) -> str:
    return " ".join(obstacles.grid_lines(Terrain(COLS, ROWS, frozenset(cells))))


def test_the_editor_saves_what_is_drawn(db: Session, battle_map: BattleMap, dm: TestClient) -> None:
    url = f"/mj/combat/cartes/{battle_map.id}"
    page = dm.get(url).text
    assert "No obstacles recorded" in page and "Add Obstacles" in page
    assert "Regenerate" not in page and "Delete" not in page and "Exact prompt" not in page
    assert re.search(r"data-obstacle-bar [^>]*hidden>", page)
    assert bare_numbers(page) == []
    answer = post_form(
        dm, f"{url}/obstacles", {"grille": _drawing((1, 2), (3, 4)), "murs": "v 5 2;v 5 3;h 1 0"}
    )
    assert answer.status_code == 303 and answer.headers["location"] == url
    db.expire_all()
    assert battle_map.obstacles["edited"] is True
    terrain = obstacles.terrain_of(battle_map)
    assert terrain.blocked == {(1, 2), (3, 4)}
    assert battle_map.obstacles["walls"] == ["h 1 0-0", "v 5 2-3"]
    page = dm.get(url).text
    assert "Obstacles saved." in page and "Obstacles recorded · edited here" in page
    assert 'data-walls="h 1 0-0;v 5 2-3"' in page
    # Clear All is a drawing too
    assert post_form(dm, f"{url}/obstacles", {"grille": _drawing(), "murs": ""}).status_code == 303
    db.expire_all()
    assert battle_map.obstacles["edited"] and obstacles.terrain_of(battle_map).blocked == set()


@pytest.mark.parametrize(
    ("grille", "murs"),
    [("", ""), ("... ...", ""), ("ok", ""), ("OK", "v 99 1"), ("OK", "x"), ("OK", "v 5 9-2")],
)
def test_the_editor_refuses_what_does_not_fit(
    db: Session, battle_map: BattleMap, dm: TestClient, grille: str, murs: str
) -> None:
    _block(db, battle_map, (7, 7))
    url = f"/mj/combat/cartes/{battle_map.id}"
    data = {"grille": _drawing() if grille == "OK" else grille, "murs": murs}
    assert post_form(dm, f"{url}/obstacles", data).status_code == 303
    assert "nothing was saved" in dm.get(url).text
    db.expire_all()
    assert obstacles.terrain_of(battle_map).blocked == {(7, 7)}


def test_the_editor_is_the_dms(
    db: Session, battle_map: BattleMap, dm: TestClient, other_client: TestClient
) -> None:
    url = f"/mj/combat/cartes/{battle_map.id}/obstacles"
    assert dm.post(url, data={"grille": _drawing()}).status_code == 403
    assert post_form(dm, "/mj/combat/cartes/999/obstacles", {}).status_code == 404
    login(other_client, "alice")
    assert post_form(other_client, url, {"grille": _drawing()}, "/joueur").status_code == 404
    assert other_client.get(f"/mj/combat/cartes/{battle_map.id}").status_code == 404
    battle_map.generated, battle_map.status, battle_map.image = True, "pending", b""
    db.commit()
    assert post_form(dm, url, {"grille": _drawing()}).status_code == 404
    assert battle_map.obstacles is None


# --- The files ----------------------------------------------------------------------------------


def _file(tmp_path: Path, name: str, title: str = "Forêt", **changes: object) -> Path:
    values: dict[str, object] = {"cols": COLS, "rows": ROWS, "source": "", "image": ""}
    values |= changes
    grid = values.get("grid") or "\n".join(["#" + "." * (COLS - 1)] + ["." * COLS] * (ROWS - 1))
    path = tmp_path / "battle-obstacles" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        f'name = "{title}"\nsource_sha256 = "{values["source"]}"\n'
        f'image_sha256 = "{values["image"]}"\ncols = {values["cols"]}\nrows = {values["rows"]}\n'
        f'grid = """\n{grid}\n"""\nwalls = {values.get("walls", ["v 5 2-6"])}\n'
        + str(values.get("more", 'notes = "A cart."\n')),
        encoding="utf-8",
    )
    return path


def _import(tmp_path: Path, *flags: str) -> int:
    return cli_main(["import-map-obstacles", str(tmp_path / "battle-obstacles"), *flags])


def test_import_is_idempotent_and_keeps_the_dms_drawing(
    db: Session, battle_map: BattleMap, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _file(tmp_path, "a.toml")
    assert _import(tmp_path, "--dry-run") == 0
    assert "1 created" in capsys.readouterr().out
    db.expire_all()
    assert battle_map.obstacles is None
    for expected in ("1 created", "1 unchanged"):
        assert _import(tmp_path) == 0
        assert expected in capsys.readouterr().out
    db.expire_all()
    terrain = obstacles.terrain_of(battle_map)
    assert terrain.blocked == {(0, 0)} and len(terrain.walls) == 5
    assert battle_map.obstacles["notes"] == "A cart." and not obstacles.is_edited(battle_map)
    _file(tmp_path, "a.toml", walls=[])
    assert _import(tmp_path) == 0
    assert "1 updated" in capsys.readouterr().out

    db.expire_all()
    obstacles.save_edit(battle_map, _drawing((9, 9)), "")
    db.commit()
    assert _import(tmp_path) == 0
    assert "kept" in capsys.readouterr().out
    db.expire_all()
    assert obstacles.terrain_of(battle_map).blocked == {(9, 9)}
    assert battle_map.obstacles["notes"] == "A cart."
    assert _import(tmp_path, "--replace-edited") == 0
    db.expire_all()
    assert obstacles.terrain_of(battle_map).blocked == {(0, 0)}
    assert not obstacles.is_edited(battle_map)


def test_low_obstacles_are_written_and_read(
    db: Session,
    battle_map: BattleMap,
    dm: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """« o » and « low »: they stop feet, not eyes. From a file and from the editor."""
    low_wall = "v 5 2-3 low"
    grid = ["." * COLS for _ in range(ROWS)]
    grid[1] = "#o" + "." * (COLS - 2)
    terrain, problems = obstacles.parse(grid, ["h 4 0-2", low_wall, "h 4 1-1 low"], COLS, ROWS)
    assert problems == []
    assert terrain.blocked == {(0, 1), (1, 1)} and terrain.low == {(1, 1)}
    assert terrain.low_walls == {("v", 5, 2), ("v", 5, 3)}  # drawn twice: the tall one wins
    assert len(terrain.walls) == 5
    assert obstacles.grid_lines(terrain) == grid
    assert sorted(obstacles.wall_lines(terrain)) == ["h 4 0-2", low_wall]

    url = f"/mj/combat/cartes/{battle_map.id}"
    drawing = {"grille": "\n".join(grid), "murs": "h 4 0-2;v 5 2-3 low"}
    assert post_form(dm, f"{url}/obstacles", drawing).status_code == 303
    db.expire_all()
    assert obstacles.terrain_of(battle_map) == terrain
    page = dm.get(url).text
    assert "data-obstacle-low" in page and "Low (see over)" in page
    battle_map.obstacles = None
    db.commit()

    path = _file(tmp_path, "a.toml")
    assert _import(tmp_path) == 0
    text = path.read_text(encoding="utf-8")
    assert "#" in text
    path.write_text(text.replace("#", "o", 1), encoding="utf-8")
    capsys.readouterr()
    assert _import(tmp_path) == 0
    out = capsys.readouterr().out
    assert "1 updated" in out and "1 of them low" in out
    db.expire_all()
    assert obstacles.terrain_of(battle_map).low == {(0, 0)}


def test_the_map_of_a_file(db: Session, battle_map: BattleMap, tmp_path: Path) -> None:
    """Source picture first, then the stored picture, then the name; no map = only reported."""
    twin = BattleMap(
        name="Autre",
        cols=COLS,
        rows=ROWS,
        image=b"x",
        image_type="image/webp",
        image_sha256="b" * 64,
        source_sha256="c" * 64,
    )
    db.add(twin)
    db.commit()

    def target(**changes: object) -> str:
        document = obstacles.load_obstacle_file(_file(tmp_path, "a.toml", **changes))
        found = obstacles._map_for(document, [battle_map, twin])
        return found.name if found else ""

    assert target(source="c" * 64, image=battle_map.image_sha256) == "Autre"
    assert target(source="d" * 64, image="b" * 64) == "Autre"
    assert target(source="d" * 64, image="d" * 64) == "Forêt"
    assert target(title="Nowhere") == ""
    lines = obstacles.import_obstacles(
        db, [obstacles.load_obstacle_file(_file(tmp_path, "a.toml", title="Nowhere"))]
    )
    assert [line.status for line in lines] == ["missing"]


def test_a_wrong_file_stops_everything(
    db: Session, battle_map: BattleMap, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _file(tmp_path, "a.toml")
    _file(
        tmp_path,
        "b.toml",
        "Autre",
        grid="..x\n..",
        cols=3,
        rows=3,
        walls=["v 9 0-1", "diagonal", 4, "h 1 2-0"],
        more="wals = []\n",
    )
    assert _import(tmp_path) == 1
    for problem in (
        "b.toml: unknown key 'wals' (did you mean 'walls'?)",
        "the grid has 2 lines, 3 expected",
        "grid line 2 has 2 squares, 3 expected",
        "grid line 1 holds something else",
        "wall 'v 9 0-1' is outside the map",
        "wall 'diagonal' is not written",
        "wall 4 is not written",
        "wall 'h 1 2-0' is outside the map (3 x 3) or reversed",
    ):
        assert problem in caplog.text
    caplog.clear()
    _file(tmp_path, "b.toml")  # a second file for the same map
    assert _import(tmp_path) == 1 and "already in a.toml" in caplog.text
    caplog.clear()
    _file(tmp_path, "b.toml", grid="..\n..", cols=2, rows=2, walls=[])
    assert _import(tmp_path) == 1 and f"has {COLS} x {ROWS}" in caplog.text
    db.expire_all()
    assert battle_map.obstacles is None
    assert cli_main(["import-map-obstacles", str(tmp_path / "nothing")]) == 1


def test_import_all_has_the_step(
    db: Session, battle_map: BattleMap, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _file(tmp_path, "a.toml")
    run = ["import-all", "--source", str(tmp_path), "--only", "obstacles"]
    assert cli_main([*run, "--dry-run"]) == 0
    db.expire_all()
    assert battle_map.obstacles is None
    assert cli_main(run) == 0
    assert "== obstacles ==" in capsys.readouterr().out
    db.expire_all()
    assert obstacles.terrain_of(battle_map).blocked == {(0, 0)}
    _file(tmp_path, "a.toml", cols=2)
    assert cli_main(run) == 1
    assert "Failed at obstacles" in capsys.readouterr().out


def test_migration_0059(db: Session, battle_map: BattleMap) -> None:
    map_id = battle_map.id
    db.close()
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    command.downgrade(config, "0058")
    try:
        columns = "SELECT count(*) FROM information_schema.columns WHERE column_name = 'obstacles'"
        assert db.scalar(text(columns)) == 0
        db.rollback()
    finally:
        command.upgrade(config, "head")
    assert db.get(BattleMap, map_id).obstacles is None
