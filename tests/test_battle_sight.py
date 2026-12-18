"""Line of sight on the battle map: the geometry, the picture, and what reaches a player.

Every map and creature is invented. The secrecy tests compare whole answers, byte for byte, with and
without the thing the player must not know."""

import io
import itertools
import os
import random
import re
import subprocess
import sys

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import Battle, BattleMap, BattleToken
from app.services.battle import movement, obstacles, sight, sight_picture
from app.services.battle.battle_paths import Cell, Terrain
from app.services.battle.sight import Sight, everything, posts_of, sees, sight_from
from tests.factories import login, post_form
from tests.test_battle_movement import (
    HTMX,
    UNSEEN,
    Phone,
    _board_token,
    _round,
    _sheet,
    _token,
    dm,
    fight,
)
from tests.test_battles import CELL, COLS, ROWS, battle, battle_map, place, tokens

__all__ = ["battle", "battle_map", "dm", "fight"]  # fixtures


def terrain(grid: str, *walls: str) -> Terrain:
    lines = grid.split()
    found, problems = obstacles.parse(lines, walls, len(lines[0]), len(lines))
    assert problems == []
    return found


def dark(view: Sight) -> set[Cell]:
    return set(everything(view.cols, view.rows).seen - view.seen)


def look(area: Terrain, *eyes: Cell) -> Sight:
    return sight_from(area, frozenset(eyes))


# --- Geometry -----------------------------------------------------------------------------------


def test_an_open_map_is_all_seen() -> None:
    assert look(Terrain(9, 7), (4, 3)) == everything(9, 7)
    low = terrain("..o..  .ooo.  ..o..", "v 1 0-2 low")  # nothing of it is tall
    assert look(low, (0, 1)) == everything(5, 3)


def test_a_wall_hides_what_is_behind_and_shows_its_front() -> None:
    area = terrain(" ".join(["....#######"] * 9))
    view = look(area, (1, 4))
    assert {(c, r) for c in range(4) for r in range(9)} <= view.seen
    assert {(4, r) for r in range(1, 8)} <= view.seen and not dark(view).isdisjoint({(5, 4)})
    # the front shows whole; the mass behind it only takes a light that fades
    assert view.lit == {(c, r) for c in range(5) for r in range(9)}
    mask = _light(view)
    assert _middle(mask, (4, 4)) == 255 > _middle(mask, (5, 4)) > _middle(mask, (6, 4)) > 0
    assert _brightest(mask, (8, 4)) == 0


def test_the_light_of_a_wall_stops_before_unseen_ground() -> None:
    room = terrain(" ".join(["...###..."] * 7))  # a wall three squares thick, then a room
    view = look(room, (0, 3))
    assert max(col for col, _ in view.seen) == 3 == max(col for col, _ in view.lit)
    mask = _light(view)
    assert all(_brightest(mask, (col, row)) == 0 for col in (6, 7, 8) for row in range(7))


@pytest.mark.parametrize("eye", [(1, 5), (5, 1), (2, 2), (3, 4), (9, 8), (5, 4)])
def test_a_lamp_post_hides_nothing(eye: Cell) -> None:
    area = Terrain(11, 11, frozenset({(5, 5)}))
    assert dark(look(area, eye)) == set()


def test_a_post_stands_alone() -> None:
    assert posts_of({(1, 1), (4, 4), (5, 5)}, set()) == {(1, 1)}  # two that touch by a corner
    assert posts_of({(1, 1)}, {("v", 2, 1)}) == set()  # against a wall
    beside_a_bench = terrain(".......  ..#o...  .......")
    assert dark(look(beside_a_bench, (0, 1))) == set()


def test_two_squares_side_by_side_throw_a_shadow() -> None:
    area = terrain(" ".join(["." * 9] * 4 + ["...##...."] + ["." * 9] * 4))
    hidden = dark(look(area, (3, 1)))
    assert {(3, 6), (3, 7), (3, 8), (4, 7)} <= hidden and (3, 4) not in hidden


def test_corners() -> None:
    tip = {(1, 0)}
    assert sees((0, 0), (1, 1), tip, set()) and sees((0, 0), (2, 2), tip, set())
    pair = {(1, 0), (0, 1)}
    assert not sees((0, 0), (1, 1), pair, set())
    # the tip of a thin wall lets the line through, a wall running through the corner does not
    assert sees((0, 0), (1, 1), set(), {("v", 1, 0)})
    assert not sees((0, 0), (1, 1), set(), {("v", 1, 0), ("v", 1, 1)})
    assert sees((0, 0), (1, 1), set(), {("v", 1, 0), ("h", 1, 0)}) is False  # an L closes both


def test_a_thin_wall_and_its_door() -> None:
    area = terrain(" ".join(["........"] * 7), "v 4 0-2", "v 4 4-6")
    view = look(area, (1, 3))
    assert {(c, 3) for c in range(8)} <= view.seen
    assert (4, 0) not in view.seen and (4, 6) not in view.seen
    through = look(area, (3, 3))
    assert len(through.seen) > len(view.seen)
    low = terrain(" ".join(["........"] * 7), "v 4 0-2 low", "v 4 4-6 low")
    assert look(low, (1, 3)) == everything(8, 7)


def test_symmetry() -> None:
    """« A sees B » = « B sees A », for every pair of squares of 200 random maps."""
    for seed in range(200):
        rng = random.Random(seed)  # noqa: S311
        cols, rows = rng.randint(3, 8), rng.randint(3, 8)
        cells = [(c, r) for c in range(cols) for r in range(rows)]
        opaque = {cell for cell in cells if rng.random() < 0.2}
        walls = {
            (kind, line, at)
            for kind, width, length in (("v", cols, rows), ("h", rows, cols))
            for line in range(1, width)
            for at in range(length)
            if rng.random() < 0.15
        }
        for a in cells:
            for b in cells:
                if a not in opaque and b not in opaque:
                    assert sees(a, b, opaque, walls) == sees(b, a, opaque, walls), (seed, a, b)


def test_a_big_creature_sees_from_each_of_its_squares() -> None:
    area = Terrain(11, 11, frozenset({(5, 5)}))
    footprint = [(3, 3), (4, 3), (3, 4), (4, 4)]
    assert dark(look(area, *footprint)) == set()
    wall = terrain(" ".join(["....#...."] * 4 + ["........."] + ["....#...."] * 4))
    small, large = look(wall, (3, 3)), look(wall, (2, 3), (3, 3), (2, 4), (3, 4))
    assert small.seen < large.seen


def test_a_lone_square_is_dropped_never_the_own_one() -> None:
    boxed = terrain(".....  .###.  .#.#.  .###.  .....")
    view = look(boxed, (2, 2))
    assert (2, 2) in view.seen and (0, 0) not in view.seen
    for seed in range(60):
        rng = random.Random(seed)  # noqa: S311
        cells = [(c, r) for c in range(12) for r in range(12)]
        area = Terrain(12, 12, frozenset(cell for cell in cells if rng.random() < 0.35))
        eye = rng.choice(cells)
        view = look(area, eye)
        assert eye in view.seen and view.seen <= view.lit
        for col, row in view.seen - {eye}:
            assert any((col + dc, row + dr) in view.seen for dc, dr in sight.NEAR)


def test_the_key_says_what_is_seen_and_nothing_else() -> None:
    area = terrain("...#...  ...#...  ...#...")
    other = terrain("...#.#.  ...#...  ...#.#.")
    assert look(area, (1, 1)).key == look(other, (1, 1)).key  # they differ behind the wall
    assert look(area, (1, 1)) == look(other, (1, 1))  # so the same picture, byte for byte
    wide, far = terrain("...#.... ...#.... ...#...."), terrain("...#...# ...#.... ...#....")
    assert look(wide, (0, 1)).key == look(far, (0, 1)).key
    assert look(area, (1, 1)).key != look(area, (5, 1)).key
    assert look(terrain("...#...  .......  ...#..."), (1, 1)).key != look(area, (1, 1)).key
    assert re.fullmatch(r"[0-9a-f]{16}", look(area, (1, 1)).key)


def test_the_marks_of_a_player() -> None:
    area = terrain("..o.#..  ....#..  ..#.#..", "v 1 0-2 low", "v 6 0-2")
    view = look(area, (0, 1))
    marks = obstacles.player_marks(area, view)
    rows = [marks.blocked[start : start + 7] for start in range(0, 21, 7)]
    assert rows[0].startswith("..#.#") and rows[1] == "....#??"
    assert set(marks.blocked) == {".", "#", "?"}  # low or tall is not said
    assert marks.walls == "v 1 0-2"
    everybody = obstacles.player_marks(Terrain(4, 3), everything(4, 3))
    assert (everybody.blocked, everybody.walls) == ("", "")


# --- The picture --------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_picture_kept() -> None:
    sight_picture.clear()


def _pixel(image: Image.Image, cell: Cell) -> tuple[int, int, int]:
    width, height = image.width / COLS, image.height / ROWS
    return image.getpixel((round((cell[0] + 0.5) * width), round((cell[1] + 0.5) * height)))


def _close(first: tuple[int, ...], second: tuple[int, ...], within: int) -> bool:
    return all(abs(a - b) <= within for a, b in zip(first, second, strict=True))


def test_the_dark_is_in_the_bytes(
    db: Session, battle: Battle, battle_map: BattleMap, monkeypatch: pytest.MonkeyPatch
) -> None:
    place(db, battle, {"Zilvra": (5, 10)})
    battle_map.obstacles = {"grid": ["." * 12 + "#" + "." * (COLS - 13)] * ROWS, "walls": []}
    db.commit()
    zilvra = tokens(db, battle)["Zilvra"]
    view = battles_sight(battle, zilvra)
    with Image.open(io.BytesIO(sight_picture.player_picture(battle, view))) as picture:
        assert picture.format == "JPEG" and picture.size == (COLS * CELL, ROWS * CELL)
        shown = picture.convert("RGB")
    with Image.open(io.BytesIO(battle_map.image)) as source:
        ground = _pixel(source.convert("RGB"), (3, 3))
    for cell in ((0, 0), (3, 3), (11, 23), (12, 4)):  # the edge of the map is no shadow
        assert _close(_pixel(shown, cell), ground, 14), cell
    for cell in ((14, 3), (20, 10), (31, 23)):
        assert _close(_pixel(shown, cell), sight_picture.DARK, 4), cell
    # kept in memory: neither decoded nor composed again
    monkeypatch.setattr(sight_picture, "_base", lambda battle_map: pytest.fail("made again"))
    assert sight_picture.player_picture(battle, view)


def battles_sight(battle: Battle, token: BattleToken) -> Sight:
    found = movement.player_sight(battle, token)
    assert found is not None
    return found


def test_the_memory_is_bounded(db: Session, battle: Battle) -> None:
    for number in range(sight_picture.PICTURES_KEPT + 5):
        cells = frozenset({(number % COLS, number // COLS), (1, 1)})
        sight_picture.player_picture(battle, Sight(COLS, ROWS, cells, cells))
    assert len(sight_picture._pictures) == sight_picture.PICTURES_KEPT
    assert len(sight_picture._bases) == 1
    assert sight_from.cache_info().maxsize == sight.CACHED


def test_the_picture_stops_at_the_wall(db: Session, battle: Battle, battle_map: BattleMap) -> None:
    """Behind a wall or a block not a strip of what is there."""
    place(db, battle, {"Zilvra": (5, 10)})
    ground = Image.new("RGB", (COLS * 40, ROWS * 40), (200, 190, 120))
    output = io.BytesIO()
    ground.save(output, "PNG")
    battle_map.image, battle_map.image_sha256 = output.getvalue(), "f" * 64
    side = ["." * 6 + "#" + "." * (COLS - 7)] * 8 + ["." * COLS] * (ROWS - 8)
    battle_map.obstacles = {"grid": side, "walls": [f"v 14 8-{ROWS - 1}"]}
    db.commit()
    view = battles_sight(battle, tokens(db, battle)["Zilvra"])
    assert (14, 10) not in view.lit and (13, 10) in view.seen
    assert (7, 0) not in view.lit and (6, 0) in view.lit
    with Image.open(io.BytesIO(sight_picture.player_picture(battle, view))) as picture:
        shown = picture.convert("L")
    size = shown.width / COLS
    for col, row in ((14.02, 10.5), (14.3, 20.5), (7.02, 0.5)):
        assert shown.getpixel((int(col * size) + 1, int(row * size))) < 24, (col, row)
    assert shown.getpixel((int(13.7 * size), int(10.5 * size))) > 170


# --- The light of the picture ---------------------------------------------------------------------

PX = 24  # pixels a square in these tests


def _light(view: Sight) -> Image.Image:
    return sight_picture._mask(view, (view.cols * PX, view.rows * PX))


def _middle(mask: Image.Image, cell: Cell) -> int:
    return mask.getpixel((cell[0] * PX + PX // 2, cell[1] * PX + PX // 2))


def _brightest(mask: Image.Image, cell: Cell, inset: float = 0.25) -> int:
    """Of the square less `inset` of a square all around."""
    low, high = round(inset * PX), PX - round(inset * PX)
    box = (cell[0] * PX + low, cell[1] * PX + low, cell[0] * PX + high, cell[1] * PX + high)
    return mask.crop(box).getextrema()[1]


def _free(area: Terrain) -> list[Cell]:
    return [
        (col, row)
        for col in range(area.cols)
        for row in range(area.rows)
        if (col, row) not in area.blocked
    ]


CLOSED = {
    "blocks": (
        terrain(
            "............ ............ ...#####.... ...#...#.... ...#...#.... ...#####.... "
            "............"
        ),
        {(col, row) for col in (4, 5, 6) for row in (3, 4)},
    ),
    "thin walls": (
        terrain(" ".join(["............"] * 7), "v 4 2-4", "v 8 2-4", "h 2 4-7", "h 5 4-7"),
        {(col, row) for col in (4, 5, 6, 7) for row in (2, 3, 4)},
    ),
    "blocks that touch by their corners": (
        terrain("....#... ...#.... ..#..... .#...... #....... ........ ........"),
        {(0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (1, 1), (2, 1), (0, 2), (1, 2), (0, 3)},
    ),
    "a block and a thin wall": (
        terrain("....#... ....#... ....#... ........ ........ ........", "h 3 0-3"),
        {(col, row) for col in range(4) for row in range(3)},
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", CLOSED)
def test_no_light_enters_a_closed_room(name: str) -> None:
    """Whatever stands outside: a quarter of a square inside the room everything is dark, and no
    square of it is said."""
    area, room = CLOSED[name]
    for eye in _free(area):
        if eye in room:
            continue
        view = look(area, eye)
        assert view.lit.isdisjoint(room), (name, eye)
        mask = _light(view)
        for cell in room:
            assert _brightest(mask, cell) <= 24, (name, eye, cell)
    inside = look(area, min(room))  # and from the inside the room is seen
    assert room <= inside.seen


def test_every_stop_of_the_light_is_wider_than_its_step() -> None:
    assert 0 < sight.RADIUS < sight.UNIT - 1
    area = terrain("....#... ...#.... ........", "v 2 0-1")
    air = sight._ground(sight._scene(area, frozenset()))[0]
    unit, radius = sight.UNIT, sight.RADIUS
    # the corner where the two blocks meet, and the thin wall: nothing free within a step across
    assert air.crop(
        (4 * unit - radius, unit - radius, 4 * unit + radius, unit + radius)
    ).getextrema() == (0, 0)
    band = air.crop((2 * unit - 3, 0, 2 * unit + 3, 2 * unit))
    assert sum(1 for x in range(6) if band.getpixel((x, unit)) == 0) >= radius + 1


def test_a_seen_square_is_never_black() -> None:
    """The middle of every seen ground square shows at 60 % at least, wherever the eye stands."""
    areas = (
        terrain(
            "............ ............ ...##.##.... ...#...#.... ...#...#.... ...#####.... "
            "............"
        ),
        terrain(" ".join(["........"] * 6), "v 4 1-4", "h 3 1-6"),
        terrain("........ ..#..... ...#.... ....#... .....#.. ........ ........"),
    )  # fmt: skip
    for area in areas:
        for eye in _free(area):
            view = look(area, eye)
            mask = _light(view)
            for cell in view.seen - area.blocked:
                assert _middle(mask, cell) >= 153, (eye, cell)


def test_the_light_dies_out_past_the_edge() -> None:
    """Past the true edge of what is seen, on open ground: 55 % at most a quarter of a square
    out, 25 % one square out, 5 % two and three squares out; then flat dark."""
    area = terrain(" ".join(["...................."] * 14), "h 5 0-7")
    eye, corner = (2.5, 2.5), (8.0, 5.0)
    view = look(area, (2, 2))
    mask = _light(view)
    length = ((corner[0] - eye[0]) ** 2 + (corner[1] - eye[1]) ** 2) ** 0.5
    worst = {0.25: 0, 1.0: 0, 2.0: 0, 5.0: 0}
    for x in range(2, 20 * PX, 4):
        for y in range(5 * PX + PX // 2, 14 * PX, 4):  # under the wall, half a square off it
            px, py = x / PX, y / PX
            cross = (corner[0] - eye[0]) * (py - eye[1]) - (corner[1] - eye[1]) * (px - eye[0])
            away = cross / length  # squares into the shadow
            for limit in worst:
                if away >= limit:
                    worst[limit] = max(worst[limit], mask.getpixel((x, y)))
    assert worst[0.25] <= 0.55 * 255 and worst[1.0] <= 0.25 * 255 and worst[2.0] <= 0.05 * 255
    assert worst[5.0] == 0
    assert _middle(mask, (10, 3)) == 255  # and what is plainly seen is not dimmed


def test_the_edge_widens_with_the_distance() -> None:
    """Two squares past a door: a sharp edge for who stands at the door, a wide half-light for
    who looks from far away, and no step on the line."""
    area = terrain(" ".join(["." * 40] * 9), "v 20 0-3", "v 20 5-8")

    def column(eye: Cell) -> list[int]:
        mask = _light(look(area, eye))
        return [mask.getpixel((22 * PX + PX // 2, y)) for y in range(4 * PX + PX // 2)]

    def band(values: list[int]) -> int:
        return sum(1 for value in values if 20 < value < 235)

    near, far = column((18, 4)), column((2, 4))
    assert band(near) < 1.5 * PX < 2 * PX < band(far)
    assert max(abs(a - b) for a, b in itertools.pairwise(far)) <= 20


FINE = 64  # pixels a square, as on a real picture (53 to 70): one pixel is a small step there
SHADOW = Terrain(30, 16, frozenset({(6, 6), (7, 6), (6, 7), (7, 7)}))  # a pillar two by two


def _fine(view: Sight, points: list[tuple[int, int]]) -> list[int]:
    mask = sight_picture._mask(view, (view.cols * FINE, view.rows * FINE))
    return [mask.getpixel(point) for point in points]


def _across(y: float) -> list[tuple[int, int]]:
    return [(x, int(y * FINE)) for x in range(4 * FINE, 26 * FINE)]


def test_no_line_where_the_light_ends() -> None:
    """Across the edge of what is seen the light fades: no pixel is more than 3 % brighter than
    its neighbour on open ground (the hard cut was up to 38 %), 5 % right past a door frame."""
    for y in (10.5, 13.5):  # across the two rays of the pillar's shadow, 4 and 7 squares away
        values = _fine(look(SHADOW, (2, 3)), _across(y))
        assert max(abs(a - b) for a, b in itertools.pairwise(values)) <= 8, y
    door = terrain(" ".join(["." * 40] * 9), "v 20 0-3", "v 20 5-8")
    points = [(22 * FINE + FINE // 2, y) for y in range(int(4.5 * FINE))]
    for eye, most in (((2, 4), 8), ((18, 4), 13)):
        values = _fine(look(door, eye), points)
        assert max(abs(a - b) for a, b in itertools.pairwise(values)) <= most, eye


def test_the_fade_is_one_smooth_slope() -> None:
    """Across the shadow of the pillar the light only goes down into the shadow and up out of it,
    and the slope never turns abruptly (no crease on the line)."""
    for y in (10.5, 13.5):
        values = _fine(look(SHADOW, (2, 3)), _across(y))
        darkest = values.index(min(values))
        assert min(values[0], values[-1]) >= 230 and values[darkest] <= 24, y
        assert all(b <= a + 1 for a, b in itertools.pairwise(values[: darkest + 1])), y
        assert all(b >= a - 1 for a, b in itertools.pairwise(values[darkest:])), y
        smooth = [sum(values[i - 2 : i + 3]) / 5 for i in range(2, len(values) - 2)]
        crease = max(
            abs(smooth[i + 3] - 2 * smooth[i] + smooth[i - 3]) / 3
            for i in range(3, len(smooth) - 3)
        )
        assert crease <= 1.5, (y, crease)


def test_columns_never_darken_the_wall_behind_them() -> None:
    """A gallery: a wall, a walk, a row of columns. From anywhere the wall shows whole."""
    area = terrain(
        "############# ############# ............. .#..#..#..#.. ............. ............."
    )
    assert posts_of(area.blocked, area.walls) == {(1, 3), (4, 3), (7, 3), (10, 3)}
    for eye in _free(area):
        view = look(area, eye)
        mask = _light(view)
        for col in range(13):
            assert (col, 1) in view.lit and (col, 0) in view.lit, (eye, col)
            assert _brightest(mask, (col, 1), 0.1) == 255 == _middle(mask, (col, 0)), (eye, col)
            assert mask.crop((col * PX, PX, col * PX + PX, 2 * PX)).getextrema()[0] >= 150, (
                eye,
                col,
            )


def test_a_wall_shows_along_the_ground_in_view_and_fades_beyond() -> None:
    """From a niche in a front only the near ground is seen: the front shows whole along that
    ground, then fades out with the light at its foot, never a lit bar standing in the dark and
    never the whole run. Past the wall that meets it lies another room: dark."""
    area = terrain(
        "################ ######....###### ######....###### ............#... "
        "............#... ............#..."
    )
    view = look(area, (6, 1))
    assert (10, 3) in view.seen and (11, 3) not in view.seen and (13, 3) not in view.seen
    mask = _light(view)
    assert {(10, 2), (10, 1)} <= view.lit and _middle(mask, (10, 2)) == 255
    assert (11, 2) not in view.lit and 255 > _middle(mask, (11, 2)) > _middle(mask, (13, 2))
    assert 0 < _middle(mask, (11, 3)) < 255  # the ground at the foot of the fading wall is dim
    row = [mask.getpixel((x, 2 * PX + PX // 2)) for x in range(10 * PX, 16 * PX)]
    assert max(abs(a - b) for a, b in itertools.pairwise(row)) <= 40  # no sharp end
    for col in (13, 14, 15):  # behind the wall that meets the front: another room
        assert (col, 2) not in view.lit and _brightest(mask, (col, 4)) <= 24, col
    assert _brightest(mask, (14, 2)) <= 24 and _brightest(mask, (15, 2)) == 0


def test_a_wall_shows_no_hairline_and_no_hole() -> None:
    area = terrain("........ ..###... ..#.#... ..###... ........ ........")
    for eye in _free(area):
        view = look(area, eye)
        for x0, y0, x1, y1 in view.faces:
            assert x1 - x0 >= sight.THIN and y1 - y0 >= sight.THIN
    wall = terrain("..#..... ..#..... ..#..... ..#..... ..#.....")
    view = look(wall, (0, 2))
    assert {(2, row) for row in range(5)} <= view.lit  # no dark square between two shown ones


def test_only_walls_show_beyond_what_is_seen() -> None:
    """`lit` adds wall squares to `seen`, never ground: a niche or a door between two shown wall
    squares stays « ? » for the page until it is seen."""
    niches = terrain("######### #.#.#.#.# ......... ......... ..##.##.. .........")
    areas = [niches]
    for seed in range(40):
        rng = random.Random(seed)  # noqa: S311
        cells = [(c, r) for c in range(10) for r in range(8)]
        areas.append(Terrain(10, 8, frozenset(cell for cell in cells if rng.random() < 0.3)))
    for area in areas:
        for eye in _free(area):
            view = look(area, eye)
            if not view.glow:
                continue
            assert view.lit - view.seen <= area.blocked, (area, eye)
            marks = obstacles.player_marks(area, view).blocked
            for col, row in _free(area):
                unseen = marks[row * area.cols + col] == "?"
                assert unseen == ((col, row) not in view.seen), (area, eye, (col, row))


def test_what_stands_deep_in_a_closed_room_changes_nothing() -> None:
    """A block or a thin wall in the middle of a closed room: from anywhere outside the same
    sight, key and layers, also right beside the room's wall."""
    rows = ["." * 13, ".###########.", *[".#.........#."] * 9, ".###########.", "." * 13]
    empty = terrain(" ".join(rows))
    block = terrain(" ".join([*rows[:6], ".#...##....#.", *rows[7:]]))
    wall = terrain(" ".join(rows), "v 6 6-6")
    for eye in _free(empty):
        if 1 <= eye[0] <= 11 and 1 <= eye[1] <= 11:
            continue
        view = look(empty, eye)
        assert view == look(block, eye) and view.key == look(block, eye).key, eye
        assert view == look(wall, eye) and view.key == look(wall, eye).key, eye


def test_the_same_place_gives_the_same_bytes_whatever_the_hash_seed() -> None:
    code = (
        "from app.services.battle import obstacles, sight\n"
        "grid = '..#..... ..#.o... ..#..##. ........ .#...... .....#..'.split()\n"
        "area, _ = obstacles.parse(grid, ('v 6 3-5', 'h 4 0-1'), 8, 6)\n"
        "view = sight.sight_from(area, frozenset({(4, 3), (5, 3)}))\n"
        "print(view.key, len(view.glow), view.floors, view.faces)\n"
    )
    answers = set()
    for seed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        )
        answers.add(done.stdout)
    assert len(answers) == 1 and len(answers.pop()) > 40


def test_nothing_of_a_closed_room_reaches_the_player(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    """An enemy and an ally behind the wall: not in the page, not in the marks, not in the picture,
    and nothing moves on the phone when they move."""
    place(db, fight, {"Troll": (20, 10), "Khaetar": (22, 12)})
    phone.open()
    assert phone.html.count("data-battle-token") == 1
    assert "Khaetar" not in phone.html and "Troll" not in phone.html
    blocked = re.search(r'data-blocked="([^"]*)"', phone.html).group(1)
    assert all(blocked[row * COLS + col] == "?" for row in range(ROWS) for col in range(14, COLS))
    assert all(blocked[row * COLS + col] == "." for row in range(ROWS) for col in range(14))
    with Image.open(io.BytesIO(phone.client.get(_picture(phone)).content)) as picture:
        shown = picture.convert("L")
    size = shown.width / COLS
    room = shown.crop((round(14.25 * size), 0, shown.width, shown.height))
    assert room.getextrema()[1] <= 24
    assert shown.getpixel((round(10.5 * size), round(10.5 * size))) > 60
    poll = _poll(phone)
    movement.dm_move(db, _token(db, fight, "Troll"), 25, 3)
    db.commit()
    assert phone.client.get(poll, headers=HTMX).status_code == 204
    there = sight_from(obstacles.terrain_of(battle_map), frozenset({(20, 10)})).key
    assert phone.client.get(f"/joueur/combat/carte?vue={there}").status_code == 404


# --- What a player receives ---------------------------------------------------------------------


def _hall(db: Session, battle_map: BattleMap, *extra: str) -> None:
    """A tall wall right of column 13, from top to bottom."""
    battle_map.obstacles = {
        "grid": ["." * COLS] * ROWS,
        "walls": [f"v 14 0-{ROWS - 1}", *extra],
    }
    db.commit()


@pytest.fixture
def phone(client: TestClient, db: Session, fight: Battle, battle_map: BattleMap) -> Phone:
    """Zilvra at (10, 10), round 1; everything from column 14 on is dark."""
    _hall(db, battle_map)
    place(db, fight, {"Zilvra": (10, 10)})
    _round(db, fight)
    login(client, "alice")
    return Phone(client).open()


def _picture(phone: Phone) -> str:
    return (phone.data("picture") or "").replace("&amp;", "&")


def _poll(phone: Phone) -> str:
    found = re.search(r'hx-get="(/joueur/combat/vue\?vue=[^"]+)"', phone.html)
    assert found is not None
    return found.group(1)


@pytest.mark.parametrize("enemy", [True, False], ids=["enemy", "ally"])
def test_nobody_in_the_dark_leaves_a_trace(
    db: Session, fight: Battle, phone: Phone, enemy: bool
) -> None:
    """Coming, moving, growing, leaving in the dark: the same page, byte for byte. Friends too."""
    place(db, fight, {"Troll": (12, 12)})
    phone.open()
    paths = ("/joueur/combat", "/joueur/combat/vue", _picture(phone))
    before = [phone.client.get(path).content for path in paths]
    stranger = _board_token(db, fight, (14, 10), enemy=enemy)

    def same() -> None:
        assert [phone.client.get(path).content for path in paths] == before
        assert phone.client.get(_poll(phone), headers=HTMX).status_code == 204
        assert phone.client.get(f"/joueur/combat/icones/{stranger.id}").status_code == 404

    same()
    movement.dm_move(db, stranger, 25, 3)
    db.commit()
    same()
    stranger.size = "huge"
    stranger.label = "Grown"
    movement.turn(db, stranger, "left")
    db.commit()
    same()
    fight.tokens.remove(stranger)
    db.commit()
    assert [phone.client.get(path).content for path in paths] == before


def test_who_steps_into_the_light_is_shown(db: Session, fight: Battle, phone: Phone) -> None:
    ally = _token(db, fight, "Khaetar")
    place(db, fight, {"Troll": (16, 10), "Khaetar": (20, 10)})
    phone.open()
    poll = _poll(phone)
    assert phone.html.count("data-battle-token") == 1 and "Khaetar" not in phone.html
    place(db, fight, {"Troll": (13, 10)})
    answer = phone.client.get(poll, headers=HTMX)
    assert answer.status_code == 200 and answer.text.count("data-battle-token") == 2
    place(db, fight, {"Khaetar": (2, 2)})
    assert f'data-battle-token="{ally.id}"' in phone.open().html and "Khaetar" in phone.html
    _token(db, fight, "Troll").hidden = True  # in plain sight, and hidden by the DM
    db.commit()
    assert phone.open().html.count("data-battle-token") == 2


def test_every_dark_square_answers_the_same(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    _sheet(db, _token(db, fight, "Zilvra").character_id, "200 ft.")
    grid = ["." * COLS] * ROWS
    grid[10] = "." * 18 + "#" + "." * (COLS - 19)
    battle_map.obstacles = {"grid": grid, "walls": [f"v 14 0-{ROWS - 1}"]}
    db.commit()
    place(db, fight, {"Troll": (16, 10), "Khaetar": (17, 10)})
    phone.open()
    assert "Khaetar" not in phone.html
    answers = set()
    for col in (14, 16, 17, 18, 31):  # beside the wall, an enemy, an ally, a blocked square, far
        assert phone.step(col - 10, 0) == UNSEEN
        answers.add(phone.html)
    assert len(answers) == 1
    for word in ("data-blocked", "?"):
        assert word in phone.html
    _token(db, fight, "Zilvra").size = "large"
    db.commit()
    phone.open()
    assert phone.step(3, 0) == UNSEEN  # half of her would stand in the dark


def test_a_cost_never_counts_the_dark(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    """The short way round a wall is out of sight: the long one in sight is what it costs; an enemy
    or an ally in the dark changes neither."""
    _sheet(db, _token(db, fight, "Zilvra").character_id, "200 ft.")
    db.commit()
    place(db, fight, {"Troll": (14, 10)})
    phone.open()
    assert phone.step(3, 0) == ""
    assert movement.spent_ft(_token(db, fight, "Zilvra")) == 15
    # the DM carries her past the wall's end: an enemy nobody saw adds nothing to what she reads
    walls = [f"v 14 1-{ROWS - 1}", "h 2 14-31"]
    battle_map.obstacles = {"grid": ["." * COLS] * ROWS, "walls": walls}
    movement.next_round(db, fight)
    db.commit()
    place(db, fight, {"Zilvra": (13, 3), "Troll": (14, 1)})
    zilvra = _token(db, fight, "Zilvra")
    assert movement._dm_squares(fight, zilvra, 15, 1) == 3 + 1 + 1 + 1
    place(db, fight, {"Troll": (14, 0)})  # she sees this one: it holds the way
    assert battles_sight(fight, zilvra).seen >= {(13, 0)}


def test_going_back_into_the_dark_never_tells_who_is_there(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    walls = [f"v 14 0-{ROWS - 2}"]
    battle_map.obstacles = {"grid": ["." * COLS] * ROWS, "walls": walls}
    db.commit()
    place(db, fight, {"Zilvra": (13, 22)})
    phone.open()
    assert phone.step(0, 1) == "" and phone.step(1, 0) == "" and phone.step(1, -2) == ""
    assert "?" in (re.search(r'data-blocked="([^"]*)"', phone.html) or [""])[0]
    place(db, fight, {"Troll": (14, 23)})
    phone.open()
    assert phone.post("deplacement/annuler") == "That square is occupied."  # she sees it
    _token(db, fight, "Zilvra").trail = [{"c": 2, "r": 2, "f": None, "t": "", "ft": 5, "by": "p"}]
    place(db, fight, {"Troll": (2, 2)})
    phone.open()
    assert phone.post("deplacement/annuler") == ""


def test_a_side_never_points_into_the_dark(db: Session, fight: Battle, phone: Phone) -> None:
    """Her figure and her ally's look at who SHE sees; an enemy never at an unseen ally."""

    def side(token: BattleToken) -> str:
        found = re.search(
            rf'data-battle-token="{token.id}"[^>]* data-side="(\w+)"', phone.open().html
        )
        assert found is not None
        return found.group(1)

    zilvra, khaetar = _token(db, fight, "Zilvra"), _token(db, fight, "Khaetar")
    place(db, fight, {"Zilvra": (12, 10), "Khaetar": (12, 5), "Troll": (4, 5)})
    assert (side(zilvra), side(khaetar)) == ("left", "left")
    place(db, fight, {"Gobelin 1": (14, 5), "Gobelin 2": (14, 10)})  # nearer, behind the wall
    assert (side(zilvra), side(khaetar)) == ("left", "left")
    db.expire_all()
    assert movement.sides_of(fight)[zilvra.id] == "right"  # the DM's board knows
    # nobody in sight any more: the stored side could tell, so it is not used
    place(db, fight, {"Troll": (25, 5)})
    movement.remember_sides(fight)
    zilvra.facing = movement.FACINGS["left"]
    db.commit()
    assert side(zilvra) == "right"
    # an enemy between her and an ally she does not see looks at her
    place(db, fight, {"Troll": (13, 10), "Khaetar": (14, 10), "Zilvra": (3, 10)})
    assert "Khaetar" not in phone.open().html
    assert side(_token(db, fight, "Troll")) == "left"


def test_the_last_move_gives_the_side_when_nobody_is_there(
    db: Session, fight: Battle, phone: Phone
) -> None:
    place(db, fight, {"Khaetar": (12, 12)})
    for step, expected in (((-2, 0), "left"), ((0, 1), "left"), ((1, 0), "right")):
        assert phone.step(*step) == ""
        assert re.search(rf'data-self [^>]*data-side="{expected}"', phone.html)
    ally = _token(db, fight, "Khaetar")
    ally.trail = [{"c": 20, "r": 12, "f": None, "t": "", "ft": 5, "by": "d"}]
    db.commit()  # he came from the dark on the right: not a word of it
    assert re.search(rf'data-battle-token="{ally.id}"[^>]*data-side="right"', phone.open().html)


def test_the_picture_of_another_place_is_never_given(
    db: Session, fight: Battle, phone: Phone, other_client: TestClient
) -> None:
    here = _picture(phone)
    answer = phone.client.get(here)
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/jpeg"
    etag = {"If-None-Match": answer.headers["etag"]}
    assert phone.client.get(here, headers=etag).status_code == 304
    place(db, fight, {"Khaetar": (20, 10)})
    login(other_client, "bob")
    there = _picture(Phone(other_client).open())
    assert other_client.get(there).status_code == 200
    assert there != here
    assert phone.client.get(there).status_code == 404  # an address read over a shoulder
    place(db, fight, {"Zilvra": (20, 12)})
    assert phone.client.get(here).status_code == 404  # where she stood a minute ago
    assert phone.client.get(here, headers=etag).status_code == 404
    everywhere = f"/joueur/combat/carte?vue={everything(COLS, ROWS).key}"
    assert phone.client.get(everywhere).status_code == 404


def test_an_old_sight_is_refused(
    db: Session, fight: Battle, battle_map: BattleMap, phone: Phone
) -> None:
    _hall(db, battle_map, "h 5 0-9")  # the DM drew something she sees
    assert phone.step(1, 0) == "The map changed. Look again and retry."
    assert phone.step(1, 0) == ""


# --- The DM -------------------------------------------------------------------------------------


def test_the_dm_shows_the_whole_map(
    db: Session, fight: Battle, phone: Phone, other_client: TestClient
) -> None:
    place(db, fight, {"Troll": (20, 10), "Khaetar": (21, 11), "Gobelin 1": (22, 12)})
    _token(db, fight, "Gobelin 1").hidden = True
    db.commit()
    login(other_client, "maitre")
    base = f"/mj/combat/{fight.id}"
    page = other_client.get(base).text
    assert re.search(r'value="line" aria-pressed="true"', page)
    assert re.search(r'value="all" aria-pressed="false"', page)
    sync = re.search(r'hx-get="(/mj/combat/\d+/etat\?vue=[^"]+)"', page).group(1)
    assert phone.open().html.count("data-battle-token") == 1
    assert post_form(other_client, f"{base}/vision", {"valeur": "all"}, base).status_code == 303
    assert other_client.get(sync, headers=HTMX).status_code == 200  # another open board learns it
    assert phone.client.get(_poll(phone), headers=HTMX).status_code == 200
    phone.open()
    assert phone.html.count("data-battle-token") == 3  # never the hidden one
    assert "data-blocked" not in phone.html and "data-walls" in phone.html
    with Image.open(io.BytesIO(phone.client.get(_picture(phone)).content)) as picture:
        assert not _close(_pixel(picture.convert("RGB"), (31, 23)), sight_picture.DARK, 30)
    assert "No way there" in phone.step(5, 0)
    assert post_form(other_client, f"{base}/vision", {"valeur": "line"}, base).status_code == 303
    assert phone.open().html.count("data-battle-token") == 1
    assert post_form(other_client, f"{base}/vision", {"valeur": "x"}, base).status_code == 422


def test_see_as_is_what_the_player_gets(
    db: Session, fight: Battle, phone: Phone, other_client: TestClient
) -> None:
    place(db, fight, {"Troll": (12, 12), "Gobelin 1": (20, 10)})
    phone.open()
    login(other_client, "maitre")
    found = tokens(db, fight)
    zilvra, goblin = found["Zilvra"], found["Gobelin 1"]
    url = f"/mj/combat/{fight.id}/pions/{zilvra.id}/vue"
    assert f'href="{url}"' in other_client.get(f"/mj/combat/{fight.id}?pion={zilvra.id}").text
    page = other_client.get(url).text

    def layer(html: str) -> list[str]:
        return re.findall(r"<span class=\"battle-token [^>]*>", html)

    assert layer(page) == layer(phone.html) and len(layer(page)) == 2
    for name in ("vision", "ground", "self-col"):
        assert f'data-{name}="{phone.data(name)}"' in page
    assert (
        "every 3s" not in page
        and "data-move-toggle" not in page
        and "<form" not in page.split("data-battle-stage", 1)[1].split("</main>", 1)[0]
    )
    assert str(goblin.id) not in re.findall(r'data-battle-token="(\d+)"', page)
    picture = re.search(r'data-picture="([^"]+)"', page).group(1).replace("&amp;", "&")
    assert picture.startswith(f"{url}/carte?vue=")
    assert other_client.get(picture).content == phone.client.get(_picture(phone)).content
    # an enemy has no player; a character off the map sees nothing
    assert other_client.get(url.replace(str(zilvra.id), str(goblin.id))).status_code == 404
    off = f"/mj/combat/{fight.id}/pions/{found['Khaetar'].id}/vue"
    assert other_client.get(off, follow_redirects=False).status_code == 303
    assert "Khaetar is not on the map yet." in other_client.get(off).text
    assert other_client.get(f"{off}/carte").status_code == 404


def test_the_dm_s_pages_are_closed_to_the_others(
    db: Session, fight: Battle, phone: Phone, other_client: TestClient
) -> None:
    zilvra = _token(db, fight, "Zilvra")
    base = f"/mj/combat/{fight.id}"
    for url in (f"{base}/pions/{zilvra.id}/vue", f"{base}/pions/{zilvra.id}/vue/carte"):
        assert phone.client.get(url).status_code == 404
        assert other_client.get(url, follow_redirects=False).status_code == 303
    answer = post_form(phone.client, f"{base}/vision", {"valeur": "all"}, "/joueur")
    assert answer.status_code == 404
    db.expire_all()
    assert fight.sight == "line"


def test_migration_0062(db: Session, battle: Battle) -> None:
    db.close()
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    command.downgrade(config, "0061")
    try:
        columns = (
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'battles' AND column_name = 'sight'"
        )
        assert db.scalar(text(columns)) == 0
        db.rollback()
    finally:
        command.upgrade(config, "head")
    assert db.scalars(text("SELECT sight FROM battles")).all() == ["line"]
