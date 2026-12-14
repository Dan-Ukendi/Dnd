"""What a creature sees on a battle map: straight lines from square to square, around obstacles.

Pure geometry: no database, no token. A square is seen when the line from the middle of one of the
viewer's squares to its middle meets nothing tall. Rules: any direction, any distance; the front of
a tall obstacle is seen, not what stands behind; a tall obstacle ALONE on one square (a lamp post)
hides only the square just behind it; a low one (a bench, a pit) hides nothing; creatures never
block sight. The page is told the result: there is no twin of this module in the browser.
"""

import hashlib
from collections.abc import Collection
from dataclasses import dataclass
from functools import cached_property, lru_cache

from app.services.battle.battle_paths import Cell, Terrain, Wall

DEPTH = 3  # how deep a block is lit behind the front that is seen
CACHED = 32  # a poll reads the sight of its player again: five phones and the DM fit, a few MB
NEAR = tuple((dc, dr) for dc in (-1, 0, 1) for dr in (-1, 0, 1) if dc or dr)


@dataclass(frozen=True)
class Sight:
    """`seen`: the squares whose CONTENT is seen, for tokens and moves. `lit`: the same with the
    depth of the blocks behind their fronts, for the picture and the obstacle marks only. The
    other two are dark squares beside a lit one, for the fade of the picture: `rim` touches lit
    blocks only, `walled` stands behind a thin wall; beside the others the ground is open."""

    cols: int
    rows: int
    seen: frozenset[Cell]
    lit: frozenset[Cell]
    rim: frozenset[Cell] = frozenset()
    walled: frozenset[Cell] = frozenset()

    @cached_property
    def key(self) -> str:
        parts = [sorted(cells) for cells in (self.seen, self.lit, self.rim, self.walled)]
        text = f"{self.cols}x{self.rows}|{parts}"
        return hashlib.sha256(text.encode()).hexdigest()[:16]


@lru_cache(maxsize=4)
def everything(cols: int, rows: int) -> Sight:
    cells = frozenset((col, row) for col in range(cols) for row in range(rows))
    return Sight(cols, rows, cells, cells)


def _wall(walls: Collection[Wall], a: Cell, b: Cell) -> bool:
    """A wall between two squares that share a side."""
    (a_col, a_row), (b_col, b_row) = a, b
    if a_row == b_row:
        return ("v", max(a_col, b_col), a_row) in walls
    return ("h", max(a_row, b_row), a_col) in walls


def _walled(walls: Collection[Wall], a: Cell, b: Cell) -> bool:
    """Same for any two neighbours: a diagonal is walled when both ways round are."""
    (a_col, a_row), (b_col, b_row) = a, b
    if a_col == b_col or a_row == b_row:
        return _wall(walls, a, b)
    sides = ((b_col, a_row), (a_col, b_row))
    return all(_wall(walls, a, side) or _wall(walls, side, b) for side in sides)


def posts_of(tall: Collection[Cell], walls: Collection[Wall]) -> set[Cell]:
    """The tall squares that touch no other one, even by a corner, and no tall wall."""
    return {
        (col, row)
        for col, row in tall
        if not any((col + dc, row + dr) in tall for dc, dr in NEAR)
        and not any(
            wall in walls
            for wall in (("v", col, row), ("v", col + 1, row), ("h", row, col), ("h", row + 1, col))
        )
    }


def sees(start: Cell, end: Cell, opaque: Collection[Cell], walls: Collection[Wall]) -> bool:
    """Does the line from the middle of `start` to the middle of `end` pass? Whole numbers only,
    and the same answer both ways. `start` is never tested, `end` is seen even when opaque. Through
    a corner the line needs one open way round it."""
    (col, row), (end_col, end_row) = start, end
    across, down = abs(end_col - col), abs(end_row - row)
    step_col, step_row = (1 if end_col > col else -1), (1 if end_row > row else -1)
    done_col = done_row = 0
    while done_col < across or done_row < down:
        to_col, to_row = (1 + 2 * done_col) * down, (1 + 2 * done_row) * across
        if to_col == to_row:  # through a corner
            here, there = (col, row), (col + step_col, row + step_row)
            if not any(
                side not in opaque
                and not _wall(walls, here, side)
                and not _wall(walls, side, there)
                for side in ((col + step_col, row), (col, row + step_row))
            ):
                return False
            col, row = there
            done_col, done_row = done_col + 1, done_row + 1
        elif to_col < to_row:
            if ("v", max(col, col + step_col), row) in walls:
                return False
            col, done_col = col + step_col, done_col + 1
        else:
            if ("h", max(row, row + step_row), col) in walls:
                return False
            row, done_row = row + step_row, done_row + 1
        if (col, row) == end:
            return True
        if (col, row) in opaque:
            return False
    return True


def behind(post: Cell, eye: Cell) -> Cell:
    """The one square a lone tall obstacle hides from that eye: the next one, straight on."""
    across, down = post[0] - eye[0], post[1] - eye[1]
    most = max(abs(across), abs(down))

    def step(value: int) -> int:
        if 2 * abs(value) <= most:
            return 0
        return 1 if value > 0 else -1

    return post[0] + step(across), post[1] + step(down)


def _lit(
    seen: set[Cell], tall: Collection[Cell], walls: Collection[Wall], cols: int, rows: int
) -> set[Cell]:
    """`seen`, and the blocks lit behind their seen fronts. From the second square on, never one
    that touches an open square out of sight: it would draw the edge of an unseen room."""

    def edges_unseen_ground(cell: Cell) -> bool:
        return any(
            0 <= col < cols
            and 0 <= row < rows
            and (col, row) not in tall
            and (col, row) not in seen
            for col, row in ((cell[0] + dc, cell[1] + dr) for dc, dr in NEAR)
        )

    lit, edge = set(seen), set(seen)
    for depth in range(DEPTH):
        added: set[Cell] = set()
        for cell in edge:
            for dc, dr in NEAR:
                near = (cell[0] + dc, cell[1] + dr)
                if near not in tall or near in lit or near in added or _walled(walls, cell, near):
                    continue
                if depth == 0 or not edges_unseen_ground(near):
                    added.add(near)
        lit |= added
        edge = added
    return lit


def _beside(
    lit: set[Cell], tall: Collection[Cell], walls: Collection[Wall], cols: int, rows: int
) -> tuple[frozenset[Cell], frozenset[Cell]]:
    """`rim` and `walled`. Only what is in sight decides, never what stands on the dark square."""
    in_the_open, rim, walled = set(), set(), set()
    for cell in lit:
        for near in ((cell[0] + dc, cell[1] + dr) for dc, dr in NEAR):
            if not (0 <= near[0] < cols and 0 <= near[1] < rows) or near in lit:
                continue
            if _walled(walls, cell, near):
                walled.add(near)
            else:
                (rim if cell in tall else in_the_open).add(near)
    return frozenset(rim - in_the_open), frozenset(walled - rim - in_the_open)


@lru_cache(maxsize=CACHED)
def sight_from(terrain: Terrain, eyes: frozenset[Cell]) -> Sight:
    """What a creature standing on the squares `eyes` sees: what one of them sees is seen."""
    cols, rows = terrain.cols, terrain.rows
    tall = terrain.blocked - terrain.low
    walls = terrain.walls - terrain.low_walls
    if not tall and not walls:
        return everything(cols, rows)
    posts = posts_of(tall, walls)
    opaque = tall - posts
    seen: set[Cell] = set()
    for eye in eyes:
        own = {
            (col, row)
            for col in range(cols)
            for row in range(rows)
            if sees(eye, (col, row), opaque, walls)
        }
        seen |= own - {behind(post, eye) for post in posts & own if post != eye}
    # A single square caught through two far gaps would only flicker.
    seen -= {
        (col, row) for col, row in seen if not any((col + dc, row + dr) in seen for dc, dr in NEAR)
    }
    seen |= eyes
    lit = _lit(seen, tall, walls, cols, rows)
    rim, walled = _beside(lit, tall, walls, cols, rows)
    return Sight(cols, rows, frozenset(seen), frozenset(lit), rim, walled)
