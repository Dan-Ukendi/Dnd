"""Routes on a battle map: shortest, side by side, around what blocks; the same in Python and in
the browser (`app/static/js/battle.js`, « Routes »)."""

import json
import random
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from app.services.battle.battle_paths import Cell, Terrain, flood, squares_at
from app.services.battle.obstacles import marks_of, parse

APP_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "battle.js"


def terrain(grid: str, *walls: str) -> Terrain:
    lines = grid.split()
    found, problems = parse(lines, walls, len(lines[0]), len(lines))
    assert problems == []
    return found


def cost(area: Terrain, start: Cell, end: Cell, side: int = 1, **creatures: object) -> int | None:
    return flood(area, start, side, **creatures).costs.get(end)


def test_a_diagonal_is_counted_side_by_side() -> None:
    area = Terrain(8, 8)
    assert cost(area, (1, 1), (4, 1)) == 3
    assert cost(area, (1, 1), (2, 2)) == 2
    assert cost(area, (1, 1), (4, 5)) == 7
    assert cost(area, (1, 1), (1, 1)) == 0


def test_the_route_goes_around_a_cart() -> None:
    area = terrain(".....  .....  .##..  .##..  .....")
    assert cost(area, (0, 2), (3, 2)) == 5  # 3 squares away, 1 up and 1 down
    assert (1, 2) not in flood(area, (0, 2)).costs
    assert (1, 2) not in flood(area, (0, 2)).open


def test_two_blocked_corners_leave_no_gap() -> None:
    area = terrain(".#  #.")
    assert cost(area, (0, 0), (1, 1)) is None


def test_thin_wall_and_door() -> None:
    wall = terrain("....  ....  ....", "v 2 0-2")
    assert cost(wall, (1, 1), (2, 1)) is None
    door = terrain("....  ....  ....", "v 2 0-1")
    assert cost(door, (1, 0), (2, 0)) == 5  # down to the gap on the last row and back
    assert cost(door, (2, 0), (1, 0)) == 5
    floor = terrain("...  ...", "h 1 0-1")
    assert cost(floor, (0, 0), (0, 1)) == 5
    assert cost(floor, (2, 0), (2, 1)) == 1


def test_a_big_creature_needs_room_all_the_way() -> None:
    gap = terrain("......  ......  ..#...  ......  ......")
    assert cost(gap, (0, 2), (4, 2)) == 4 + 2
    assert cost(gap, (0, 2), (4, 2), side=2) == 4 + 2  # up one row: rows 0 and 1 are free
    narrow = terrain("......  ..#...  ......  ..#...  ......")
    assert cost(narrow, (0, 2), (4, 2)) == 4
    assert cost(narrow, (0, 2), (4, 2), side=2) is None
    doorway = terrain("......  ......  ......", "v 3 0-0", "v 3 2-2")
    assert cost(doorway, (0, 1), (4, 1)) == 4
    assert cost(doorway, (0, 1), (4, 1), side=2) is None
    beam = terrain("....  ....  ....", "h 1 2-2")  # a wall across the space it would stand on
    assert (2, 0) not in flood(beam, (0, 0), 2).open
    assert (2, 1) in flood(beam, (0, 0), 2).open


def test_creatures_that_stop_or_slow() -> None:
    corridor = Terrain(5, 1)
    assert cost(corridor, (0, 0), (4, 0), held=frozenset({(2, 0)})) is None
    # its own square has a cost (the DM may drop a token there), nothing beyond it
    assert cost(corridor, (0, 0), (2, 0), held=frozenset({(2, 0)})) == 2
    assert cost(corridor, (0, 0), (4, 0), slow=frozenset({(2, 0)})) == 5
    assert cost(corridor, (0, 0), (4, 0), double=True) == 8
    assert cost(corridor, (0, 0), (4, 0), slow=frozenset({(2, 0)}), double=True) == 8
    # around when that is cheaper than through
    assert cost(Terrain(5, 3), (0, 1), (4, 1), slow=frozenset({(1, 1), (2, 1), (3, 1)})) == 6


def test_what_it_stands_on_never_holds_it() -> None:
    area = terrain("#..  ...  ...", "v 1 0-0", "v 1 1-1")
    assert cost(area, (0, 0), (0, 1)) == 1
    assert cost(area, (0, 0), (1, 0)) is not None and cost(area, (0, 0), (1, 0)) > 1
    assert cost(area, (0, 0), (1, 1), side=2) == 2  # the wall under it
    assert cost(area, (1, 0), (0, 0)) is None


def test_closed_outside_what_is_seen() -> None:
    area = terrain("#....  .#...  ....#", "v 1 0-2")
    seen = frozenset({(0, 0), (1, 0), (2, 0), (2, 1)})
    closed = area.closed_outside(seen)
    assert closed.walls == area.walls
    free = {(c, r) for c in range(5) for r in range(3)} - closed.blocked
    assert free == {(1, 0), (2, 0), (2, 1)}
    assert cost(area, (1, 0), (4, 0)) == 3 and cost(closed, (1, 0), (4, 0)) is None


def test_low_obstacles_stop_a_move_like_tall_ones() -> None:
    tall = terrain(".....  .#...  .....", "v 3 0-2")
    low = terrain(".....  .o...  .....", "v 3 0-2 low")
    assert low.low == {(1, 1)} and len(low.low_walls) == 3
    assert flood(tall, (0, 1)) == flood(low, (0, 1))


def _random_case(rng: random.Random) -> dict[str, object]:
    cols, rows, side = rng.randint(4, 11), rng.randint(4, 11), rng.choice((1, 1, 2, 3))
    cells = [(col, row) for col in range(cols) for row in range(rows)]
    area = Terrain(
        cols,
        rows,
        frozenset(cell for cell in cells if rng.random() < 0.15),
        frozenset(
            (kind, line, at)
            for kind, width, length in (("v", cols, rows), ("h", rows, cols))
            for line in range(1, width)
            for at in range(length)
            if rng.random() < 0.12
        ),
    )
    start = (rng.randint(0, cols - side), rng.randint(0, rows - side))
    free = [cell for cell in cells if cell not in squares_at(start, side)]
    held = frozenset(cell for cell in free if rng.random() < 0.06)
    slow = frozenset(cell for cell in free if rng.random() < 0.06 and cell not in held)
    double = rng.random() < 0.2
    # Low or tall, and a few squares out of the player's sight: the same for a route.
    area = replace(
        area,
        low=frozenset(cell for cell in area.blocked if rng.random() < 0.4),
        low_walls=frozenset(wall for wall in area.walls if rng.random() < 0.4),
    )
    dark = [row * cols + col for col, row in free if rng.random() < 0.05]
    marks = marks_of(area)
    squares = marks.blocked or "." * (cols * rows)
    squares = "".join("?" if index in dark else square for index, square in enumerate(squares))
    seen = frozenset(cell for cell in cells if cell[1] * cols + cell[0] not in dark)
    found = flood(area.closed_outside(seen), start, side, held=held, slow=slow, double=double)
    return {
        "cols": cols,
        "rows": rows,
        "blocked": squares,
        "unseen": dark,
        "walls": marks.walls,
        "start": start,
        "side": side,
        "held": [row * cols + col for col, row in held],
        "slow": [row * cols + col for col, row in slow],
        "double": double,
        "costs": [found.costs.get((i % cols, i // cols)) for i in range(cols * rows)],
        "open": [(i % cols, i // cols) in found.open for i in range(cols * rows)],
    }


CHECK_JS = """
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
const mask = (size, list) => Uint8Array.from({ length: size }, (_, i) => Number(list.includes(i)));
cases.forEach((c, n) => {
  const size = c.cols * c.rows;
  const terrain = parseTerrain(c.cols, c.rows, c.blocked, c.walls);
  const start = { col: c.start[0], row: c.start[1] };
  const creatures = { held: mask(size, c.held), slow: mask(size, c.slow), double: c.double };
  if (c.unseen.some((i) => terrain.blocked[i] !== UNSEEN)) throw new Error(`case ${n}: dark`);
  const routes = findRoutes(terrain, start, c.side, creatures);
  for (let i = 0; i < size; i += 1) {
    const cell = { col: i % c.cols, row: Math.floor(i / c.cols) };
    const cost = routes.cost(cell);
    if (cost !== c.costs[i]) throw new Error(`case ${n} cell ${i}: ${cost} != ${c.costs[i]}`);
    if (routes.fits(cell) !== c.open[i]) throw new Error(`case ${n} cell ${i}: fits`);
    const path = routes.path(cell);
    if ((path === null) !== (cost === null)) throw new Error(`case ${n} cell ${i}: path`);
    if (!path) continue;
    if (path[0].col !== start.col || path[0].row !== start.row) throw new Error("start");
    path.slice(1).forEach((step, k) => {
      const far = Math.abs(step.col - path[k].col) + Math.abs(step.row - path[k].row);
      if (far !== 1) throw new Error(`case ${n} cell ${i}: a step of ${far}`);
    });
    if (path.length - 1 > cost) throw new Error("longer than its cost");
  }
});
console.log(cases.length);
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_the_browser_finds_the_same_routes(tmp_path: Path) -> None:
    """The player's preview and the DM's label must agree with what the server will charge."""
    source = APP_JS.read_text(encoding="utf-8")
    routes = source.split("// --- Routes: the twin", 1)[1].split("// --- End of the routes", 1)[0]
    script = tmp_path / "routes.js"
    script.write_text("// " + routes + CHECK_JS, encoding="utf-8")
    cases = [_random_case(random.Random(seed)) for seed in range(300)]  # noqa: S311
    command = [shutil.which("node"), str(script)]
    ran = subprocess.run(  # noqa: S603
        command, input=json.dumps(cases), capture_output=True, text=True, check=False
    )
    assert (ran.returncode, ran.stdout.strip()) == (0, "300"), ran.stderr[-600:]
