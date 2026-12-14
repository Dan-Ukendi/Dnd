"""Routes on a battle map: the shortest way from square to square, by the sides, never diagonal.

Pure geometry: no database, no token. `Terrain` is what the map blocks
(`services/battle/obstacles.py` reads and writes it), `flood` the cost of
every square a creature can get to. The page script holds the same algorithm (« Routes » in
`app/static/js/battle.js`): `tests/test_battle_paths.py` runs both on the same maps, so a change
here goes there too.
"""

import heapq
from dataclasses import dataclass, replace

Cell = tuple[int, int]  # column, row
Wall = tuple[str, int, int]  # ("v", line, row) or ("h", line, column), one square long

STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))


@dataclass(frozen=True)
class Terrain:
    """Blocked squares and thin walls. `("v", 5, 2)` stands between columns 4 and 5 on row 2;
    `("h", 3, 0)` between rows 2 and 3 on column 0. `low` and `low_walls` are the ones one sees
    over (`services/battle/sight.py`): they are in `blocked` and `walls` too, a move ignores the
    difference."""

    cols: int
    rows: int
    blocked: frozenset[Cell] = frozenset()
    walls: frozenset[Wall] = frozenset()
    low: frozenset[Cell] = frozenset()
    low_walls: frozenset[Wall] = frozenset()

    def closed_outside(self, seen: frozenset[Cell]) -> "Terrain":
        """The same terrain with every other square blocked: a player walks where he sees."""
        dark = {
            cell
            for col in range(self.cols)
            for row in range(self.rows)
            if (cell := (col, row)) not in seen
        }
        return replace(self, blocked=self.blocked | dark)


def squares_at(anchor: Cell, side: int) -> set[Cell]:
    """The squares of a creature `side` squares wide whose top-left square is `anchor`."""
    return {(anchor[0] + dc, anchor[1] + dr) for dc in range(side) for dr in range(side)}


def _walls_inside(anchor: Cell, side: int) -> set[Wall]:
    col, row = anchor
    return {
        wall
        for line in range(1, side)
        for at in range(side)
        for wall in (("v", col + line, row + at), ("h", row + line, col + at))
    }


def _walls_ahead(anchor: Cell, side: int, step: Cell) -> set[Wall]:
    """The thin walls a creature crosses when it goes one square that way."""
    (col, row), (dc, dr) = anchor, step
    if dc:
        line = col + side if dc > 0 else col
        return {("v", line, row + at) for at in range(side)}
    line = row + side if dr > 0 else row
    return {("h", line, col + at) for at in range(side)}


@dataclass(frozen=True)
class Flood:
    """`costs`: top-left square -> cost in squares, for every place the creature can get to. A
    place held by a creature that stops it has a cost too (the DM may drop a token there), but no
    route goes through it. `open`: every place where the whole creature fits the terrain."""

    costs: dict[Cell, int]
    open: frozenset[Cell]


def flood(
    terrain: Terrain,
    start: Cell,
    side: int = 1,
    *,
    held: frozenset[Cell] = frozenset(),
    slow: frozenset[Cell] = frozenset(),
    double: bool = False,
) -> Flood:
    """Shortest routes from `start`. `held` = squares of creatures that stop this one, `slow` =
    squares it crosses as Difficult Terrain (2 squares, never more), `double` = all of them. The
    squares and walls the creature already stands on never hold it back."""
    blocked = terrain.blocked - squares_at(start, side)
    walls = terrain.walls - _walls_inside(start, side)
    fits = frozenset(
        place
        for col in range(terrain.cols - side + 1)
        for row in range(terrain.rows - side + 1)
        if blocked.isdisjoint(squares_at(place := (col, row), side))
        and (side == 1 or walls.isdisjoint(_walls_inside(place, side)))
    )
    costs: dict[Cell, int] = {start: 0}
    queue: list[tuple[int, Cell]] = [(0, start)]
    while queue:
        cost, place = heapq.heappop(queue)
        if cost > costs[place]:
            continue
        if place != start and not held.isdisjoint(squares_at(place, side)):
            continue
        for step in STEPS:
            following = (place[0] + step[0], place[1] + step[1])
            if following not in fits or not walls.isdisjoint(_walls_ahead(place, side, step)):
                continue
            hard = double or not slow.isdisjoint(squares_at(following, side))
            total = cost + (2 if hard else 1)
            if following not in costs or total < costs[following]:
                costs[following] = total
                heapq.heappush(queue, (total, following))
    return Flood(costs, fits)
