"""What a creature sees on a battle map, and the light of the picture its player gets.

No database, no token. Two answers from the same obstacles:

- `seen`, square by square: a square is seen when the line from the middle of one of the viewer's
  squares to its middle meets nothing tall. Rules: any direction, any distance; the front of a tall
  obstacle is seen, not what stands behind; a tall obstacle ALONE on one square (a lamp post, a
  pillar) hides nothing, like a low one (a bench, a pit); creatures never block sight. Tokens,
  moves and the marks of the page read `seen`.
- the picture: the exact ground in view of each eye (a polygon, by an angular sweep with whole
  numbers), the walls that bound it shown as rectangles, and two small layers of light, `shade` and
  `glow`, that soften its edge more and more with the distance and let the light spread through
  the free ground and the openings, never through a wall. `sight_picture` draws them on the map.

The page is told the result: there is no twin of this module in the browser.
"""

import hashlib
import math
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from functools import cached_property, lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from app.services.battle.battle_paths import Cell, Terrain, Wall

EYES = 64  # the sweeps kept: a big creature that moves a square keeps half of its eyes
CACHED = 32  # a poll reads the sight of its player again: five phones and the DM fit, a few MB
NEAR = tuple((dc, dr) for dc in (-1, 0, 1) for dr in (-1, 0, 1) if dc or dr)
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
LOOK = 4  # part of every key: raise it when the same sight must give other bytes

K = 8  # the sweep counts in eighths of a square: a grid line is a multiple, an eye never is
HALF = K // 2

# The walls shown behind a face in view, in squares. The maps are painted at an angle: the height
# of a wall stands north of its foot, a wall seen from the north shows its top only.
UP = 2  # squares of a block shown north of a face seen from the south
UP_MASS = 4  # ... as long as they lie deep in a mass (a building front, rock)
DOWN = 0.6  # of one square: a block south of a face seen from the north
DOWN_THIN = 0.2  # same for a wall one square thick: its top is in the square above
SIDE = 1  # squares, east or west of a face seen from the side
EDGE_RUN = 2  # a wall with only the end of the map behind it (at most this thick) shows whole
SLIVER = 0.15  # a face in view over less than this shows no wall
CAP = 0.25  # the top of a one-square-thick wall, painted into the square above
THIN = 0.08  # a rectangle thinner than this is not drawn: no hairline
GAP = 1  # dark squares of a wall between two shown ones, in line: shown
PATCH = 2  # dark squares of a wall with only shown squares around them: shown

# The light, in squares, on a small picture of `UNIT` pixels a square.
UNIT = 8
STEP = 0.375  # how far the light moves in one round (the radius of a box blur)
ROUNDS_NEAR = 3  # rounds right at the eye: the edge of a shadow is sharp there
ROUNDS_FAR = 36  # rounds from `FAR` squares on: a square and more of half-light
FAR = 7.0
SOFT = 0.5  # blur of the lit side of an edge, from `FAR` squares on
LINE = 0.72  # brightness on the true edge of what is seen, and of every seen square at least
GAMMA = 1.4  # how fast the light dies past the edge
FLOOR = 0.63  # the light asked for the middle of a seen ground square (0.58 measured at worst)
BOUNCE = 0.5  # share of the light a wall gives back to the ground beside it
FOOT = 0.25  # a wall takes the light of the ground this far from its foot
FOOT_GAIN = 2  # ... this many times: it shows whole along the ground that is lit or dim and fades
# out with it over about a square, never a lit wall standing over black ground
WALL_ROUNDS = 4  # the cut end of a wall in view fades over about half a square

RADIUS = round(STEP * UNIT)
assert 0 < RADIUS < UNIT - 1, "a square of wall must be wider than one step of the light"

Point = tuple[float, float]
Rect = tuple[float, float, float, float]
Segment = tuple[int, int, int, int]  # (line, from, to, block) in K units; block: see `_Scene`
Front = tuple[float, float, float, float, int, int]  # a face in view and the step into its block


@dataclass(frozen=True)
class Sight:
    """`seen`: the squares whose CONTENT is seen, for tokens and moves. `lit`: the same with the
    tall squares the picture shows, for the obstacle marks. The rest is the picture: `floors`, the
    ground in view of each eye (polygons, in squares), `faces`, the walls shown (rectangles), and
    the two layers of light, `UNIT` pixels a square (`shade` dims the lit side of a far edge,
    `glow` is the light past the edge). Empty layers: the whole map shows."""

    cols: int
    rows: int
    seen: frozenset[Cell]
    lit: frozenset[Cell]
    floors: tuple[tuple[Point, ...], ...] = ()
    faces: tuple[Rect, ...] = ()
    shade: bytes = b""
    glow: bytes = b""

    @cached_property
    def key(self) -> str:
        """Says what the picture shows and nothing else: same key, same bytes."""
        text = f"{LOOK}|{self.cols}x{self.rows}|{sorted(self.seen)}|{sorted(self.lit)}"
        digest = hashlib.sha256(f"{text}|{self.floors}|{self.faces}".encode())
        digest.update(self.shade)
        digest.update(self.glow)
        return digest.hexdigest()[:16]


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


def _seen(
    eyes: frozenset[Cell], opaque: frozenset[Cell], walls: frozenset[Wall], cols: int, rows: int
) -> set[Cell]:
    seen = {
        (col, row)
        for col in range(cols)
        for row in range(rows)
        if any(sees(eye, (col, row), opaque, walls) for eye in eyes)
    }
    # A single square caught through two far gaps would only flicker.
    seen -= {
        (col, row) for col, row in seen if not any((col + dc, row + dr) in seen for dc, dr in NEAR)
    }
    return seen | eyes


# --- The ground in view: a polygon ----------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class _Scene:
    """The lines that stop the eye, in K units. `block` of a segment: 1 when the block lies on the
    side of the greater coordinate, -1 on the smaller one, 0 for a thin wall or a side of the map.
    """

    cols: int
    rows: int
    vertical: tuple[Segment, ...]  # (x, from y, to y, block)
    horizontal: tuple[Segment, ...]  # (y, from x, to x, block)
    opaque: frozenset[Cell]
    thin: frozenset[Cell]  # opaque squares one square thick from north to south
    deep: frozenset[Cell]  # opaque squares with an opaque square, or the end of the map, each side
    walls: frozenset[Wall]  # the tall thin walls
    sight: frozenset[Cell]  # what stops the line of `sees`: the tall squares that are no post


def _runs(units: dict[tuple[int, int], set[int]]) -> tuple[Segment, ...]:
    """The sides of squares {(line, block): {places}} joined into segments, in K units."""
    out: list[Segment] = []
    for (line, block), places in sorted(units.items()):
        ordered = sorted(places)
        start = previous = ordered[0]
        for place in ordered[1:]:
            if place != previous + 1:
                out.append((line * K, start * K, (previous + 1) * K, block))
                start = place
            previous = place
        out.append((line * K, start * K, (previous + 1) * K, block))
    return tuple(out)


@lru_cache(maxsize=8)
def _scene(terrain: Terrain, standing: frozenset[Cell]) -> _Scene:
    """`standing`: the tall squares the viewer stands on: they hide nothing from him."""
    cols, rows = terrain.cols, terrain.rows
    tall = terrain.blocked - terrain.low
    walls = terrain.walls - terrain.low_walls
    sight = frozenset(tall - posts_of(tall, walls))
    opaque = sight - standing
    vertical: dict[tuple[int, int], set[int]] = {}
    horizontal: dict[tuple[int, int], set[int]] = {}
    for col, row in opaque:  # the sides of the map are added below, whole
        if col > 0 and (col - 1, row) not in opaque:
            vertical.setdefault((col, 1), set()).add(row)
        if col < cols - 1 and (col + 1, row) not in opaque:
            vertical.setdefault((col + 1, -1), set()).add(row)
        if row > 0 and (col, row - 1) not in opaque:
            horizontal.setdefault((row, 1), set()).add(col)
        if row < rows - 1 and (col, row + 1) not in opaque:
            horizontal.setdefault((row + 1, -1), set()).add(col)
    for kind, line, at in walls:
        (vertical if kind == "v" else horizontal).setdefault((line, 0), set()).add(at)
    for line in (0, cols):
        vertical.setdefault((line, 0), set()).update(range(rows))
    for line in (0, rows):
        horizontal.setdefault((line, 0), set()).update(range(cols))

    def solid(col: int, row: int) -> bool:
        return not (0 <= col < cols and 0 <= row < rows) or (col, row) in opaque

    thin = frozenset(
        (col, row)
        for col, row in opaque
        if row > 0 and (col, row - 1) not in tall and (col, row + 1) not in tall
    )
    deep = frozenset(
        (col, row) for col, row in opaque if all(solid(col + dc, row + dr) for dc, dr in SIDES)
    )
    return _Scene(
        cols, rows, _runs(vertical), _runs(horizontal), opaque, thin, deep, frozenset(walls), sight
    )


@lru_cache(maxsize=EYES)
def _sweep(scene: _Scene, eye: tuple[int, int]) -> tuple[tuple[Point, ...], tuple[Front, ...]]:
    """The ground one eye sees (a polygon, in squares) and the faces of blocks on its edge. `eye`
    is in K units and no multiple of K: it lies on no line, so no ray runs along a wall. Every
    choice is made with whole numbers; a point takes one coordinate from the line it lies on."""
    ex, ey = eye
    east = [seg for seg in scene.vertical if seg[0] > ex]
    west = [seg for seg in scene.vertical if seg[0] < ex]
    south = [seg for seg in scene.horizontal if seg[0] > ey]
    north = [seg for seg in scene.horizontal if seg[0] < ey]
    directions: set[tuple[int, int]] = set()
    for x, y1, y2, _ in scene.vertical:
        for dy in (y1 - ey, y2 - ey):
            shared = math.gcd(x - ex, dy)
            directions.add(((x - ex) // shared, dy // shared))
    for y, x1, x2, _ in scene.horizontal:
        for dx in (x1 - ex, x2 - ex):
            shared = math.gcd(dx, y - ey)
            directions.add((dx // shared, (y - ey) // shared))
    inf = float("inf")
    floor: list[Point] = []
    stops: list[tuple[list[tuple[str, Segment]], list[tuple[str, Segment]], Point, Point]] = []
    for dx, dy in sorted(directions, key=lambda d: math.atan2(d[1], d[0])):
        before = after = inf  # the nearest stop of the rays just before / just after this one
        before_at: list[tuple[str, Segment]] = []
        after_at: list[tuple[str, Segment]] = []
        first = second = (0.0, 0.0)
        for kind, ahead, step, start, origin, other in (
            ("v", east if dx > 0 else west, dx, ey, ex, dy),
            ("h", south if dy > 0 else north, dy, ex, ey, dx),
        ):
            if not step:
                continue
            den = abs(step)
            sign = 1 if step > 0 else -1
            turn = sign if kind == "v" else -sign  # which end of a segment the earlier rays meet
            for seg in ahead:
                num = (seg[0] - origin) * sign
                at = start * den + num * other  # where the ray meets the line, times den
                low, high = seg[1] * den, seg[2] * den
                if at < low or at > high:
                    continue
                reach = num / den
                side = 0 if low < at < high else turn if at == low else -turn
                point = (seg[0], at / den) if kind == "v" else (at / den, seg[0])
                if side <= 0:
                    if reach < before:
                        before, before_at, first = reach, [(kind, seg)], point
                    elif reach == before:
                        before_at.append((kind, seg))
                if side >= 0:
                    if reach < after:
                        after, after_at, second = reach, [(kind, seg)], point
                    elif reach == after:
                        after_at.append((kind, seg))
        if before == inf:  # towards a corner of the map one side has no stop
            first, before_at = second, []
        if after == inf:
            second, after_at = first, []
        first = (first[0] / K, first[1] / K)
        second = (second[0] / K, second[1] / K)
        if not floor or floor[-1] != first:
            floor.append(first)
        if second != first:
            floor.append(second)
        stops.append((before_at, after_at, first, second))
    # Between the "after" of a direction and the "before" of the next the edge runs along ONE
    # segment, the one both points lie on: a face in view when it is the side of a block.
    fronts: list[Front] = []
    for index, (_, here, _, a) in enumerate(stops):
        there, _, b, _ = stops[(index + 1) % len(stops)]
        if a == b:
            continue
        for kind, seg in (*here, *there):
            axis = 0 if kind == "v" else 1
            line = seg[0] / K
            if a[axis] != line or b[axis] != line:
                continue
            if seg[3]:
                normal = (seg[3], 0) if kind == "v" else (0, seg[3])
                last = fronts[-1] if fronts else None
                if last and last[4:] == normal and last[2:4] == a and last[axis] == line:
                    fronts[-1] = (last[0], last[1], b[0], b[1], *normal)  # the same face goes on
                else:
                    fronts.append((a[0], a[1], b[0], b[1], *normal))
            break
    # The sweep starts at an angle that the corners out of sight choose: a face it cuts is one face.
    if len(fronts) > 1:
        first, last = fronts[0], fronts[-1]
        axis = 0 if first[4] else 1
        if last[4:] == first[4:] and last[2:4] == first[:2] and last[axis] == first[axis]:
            fronts[0] = (*last[:2], *first[2:])
            fronts.pop()
    return _tidy(floor), tuple(fronts)


def _tidy(floor: list[Point]) -> tuple[Point, ...]:
    """The same polygon whatever rays drew it: no point twice, none in the middle of a straight
    side of the grid, starting from its smallest point. A ray towards a corner out of sight adds
    such points; the key and the bytes must not know it."""
    points = [point for index, point in enumerate(floor) if point != floor[index - 1]]
    changed = True
    while changed and len(points) > 3:
        changed = False
        for index in range(len(points)):
            a, b, c = points[index - 2], points[index - 1], points[index]
            if a[0] == b[0] == c[0] or a[1] == b[1] == c[1]:
                del points[index - 1]
                changed = True
                break
    start = points.index(min(points))
    return tuple(points[start:] + points[:start])


# --- The walls shown ------------------------------------------------------------------------------


def _feet(scene: _Scene, ground: Iterable[Cell]) -> list[Front]:
    """A wall with seen ground against it is in view over that whole square, whatever post or
    corner stands in the way of the line to its face: a front shows along the ground seen."""
    fronts: list[Front] = []
    for col, row in sorted(ground):
        for dc, dr in SIDES:
            block = (col + dc, row + dr)
            if block not in scene.opaque or _wall(scene.walls, (col, row), block):
                continue
            x, y = col + (dc > 0), row + (dr > 0)
            fronts.append((x, y, x + (dc == 0), y + (dr == 0), dc, dr))
    return fronts


def _faces(scene: _Scene, fronts: Iterable[Front]) -> tuple[set[Rect], set[Cell]]:
    """The blocks behind the faces in view, as rectangles, and the squares shown whole."""
    opaque, thin, deep = scene.opaque, scene.thin, scene.deep
    out: set[Rect] = set()
    whole: set[Cell] = set()  # wall squares shown over their whole width
    cut: set[Cell] = set()  # shown in part: the end of what is seen crosses them
    for ax, ay, bx, by, nx, ny in fronts:
        if ny:  # a face seen from the south (ny = -1) or from the north
            x0, x1 = min(ax, bx), max(ax, bx)
            if x1 - x0 < SLIVER:
                continue
            line = int(ay)
            first = line - 1 if ny < 0 else line
            for col in range(math.floor(x0), math.ceil(x1)):
                left, right = max(x0, col), min(x1, col + 1)
                kind = whole if right - left == 1 else cut
                if ny > 0:
                    depth = DOWN_THIN if (col, first) in thin else DOWN
                    behind = range(first, scene.rows)
                    if len(behind) <= EDGE_RUN and all((col, row) in opaque for row in behind):
                        depth = len(behind)  # nothing but the end of the map behind it
                        kind.update((col, row) for row in behind)
                    out.add((left, line, right, line + depth))
                    continue
                run = 0
                while (col, first - run) in opaque and (
                    run < UP or (run < UP_MASS and (col, first - run) in deep)
                ):
                    kind.add((col, first - run))
                    run += 1
                cap = CAP if run == 1 and (col, first) in thin else 0
                out.add((left, line - run - cap, right, line))
        else:
            y0, y1 = min(ay, by), max(ay, by)
            if y1 - y0 < SLIVER:
                continue
            line = int(ax)
            first = line if nx > 0 else line - 1
            to_edge = scene.cols - first if nx > 0 else first + 1
            for row in range(math.floor(y0), math.ceil(y1)):
                top, bottom = max(y0, row), min(y1, row + 1)
                kind = whole if bottom - top == 1 else cut
                reach = SIDE
                behind = [(first + step * nx, row) for step in range(to_edge)]
                if to_edge <= EDGE_RUN and all(cell in opaque for cell in behind):
                    reach = to_edge
                for col, _ in behind[:reach]:
                    if (col, row) not in opaque:
                        break
                    kind.add((col, row))
                    lifted = top - CAP if (col, row) in thin and top == row else top
                    out.add((col, lifted, col + 1, bottom))
    out = {rect for rect in out if rect[2] - rect[0] >= THIN and rect[3] - rect[1] >= THIN}
    extra: set[Cell] = set()  # squares shown whole by the rules below
    # A wall in view shows its whole face: no dark square between two shown ones of a line, no
    # dark patch with nothing but shown wall (or the end of the map) around it.
    for col, row in sorted(whole):
        for dc, dr in ((1, 0), (0, 1)):
            gap = [(col + dc * step, row + dr * step) for step in range(1, GAP + 2)]
            for end in range(1, len(gap)):
                if gap[end - 1] not in opaque or gap[end - 1] in whole:
                    break
                if gap[end] in whole:
                    extra.update(gap[:end])
                    break
    whole |= extra
    inside = range(scene.cols), range(scene.rows)
    done: set[Cell] = set()
    for col, row in sorted(whole):
        for dc, dr in SIDES:
            start = (col + dc, row + dr)
            if start in done or start not in opaque or start in whole:
                continue
            patch, closed = [start], True
            for cell in patch:  # grows while it is walked
                for near in ((cell[0] + dc2, cell[1] + dr2) for dc2, dr2 in SIDES):
                    if near in whole or near in patch:
                        continue
                    if near[0] not in inside[0] or near[1] not in inside[1]:
                        continue
                    if near in opaque and len(patch) < PATCH:
                        patch.append(near)
                    else:
                        closed = False
            done.update(patch)
            if closed:
                extra.update(patch)
    out.update((col, row, col + 1, row + 1) for col, row in extra)
    return out, whole | extra


# --- The light ------------------------------------------------------------------------------------


def _line_table() -> list[int]:
    """`shade`: `LINE` on the edge (the middle of the blur) and outside, full light well inside."""
    low = round(255 * LINE)
    return [low + (255 - low) * max(value - 128, 0) // 127 for value in range(256)]


SHADE_TABLE = _line_table()
GLOW_TABLE = [round(255 * LINE * (value / 255) ** GAMMA) for value in range(256)]
FOOT_TABLE = [min(255, round(value * FOOT_GAIN)) for value in range(256)]
GAIN = [  # half of (1 + BOUNCE * (1 / the open share of the blur - 1)), at most 1
    min(255, round(127.5 * (1 + BOUNCE * (255 / max(value, 1) - 1)))) for value in range(256)
]
FULL = [min(255, 3 * value) for value in range(256)]
LIT = [255 if value >= 16 else 0 for value in range(256)]
ANY = [255 if value else 0 for value in range(256)]
NEXT = ImageFilter.BoxBlur(1)  # with `ANY`: a pixel and the eight around it (a rank filter is slow)
NEAR_MIX = [min(255, 2 * value) for value in range(256)]
FAR_MIX = [max(0, 2 * value - 255) for value in range(256)]


def _box(rect: Rect, scale: int) -> tuple[int, int, int, int] | None:
    x0, y0, x1, y1 = (round(value * scale) for value in rect)
    return (x0, y0, x1 - 1, y1 - 1) if x1 > x0 and y1 > y0 else None


@lru_cache(maxsize=4)
def _ground(scene: _Scene) -> tuple[Image.Image, ...]:
    """What the light of a map can cross, `UNIT` pixels a square: `air` (255 free, 0 where a block,
    a thin wall or the meeting corner of two blocks stops it; every stop is wider than one step
    of the light), `gain` (see below), `tall` (the blocks), `inner` (the blocks less a pixel all
    around), `mass` (the deep squares) and `stops` (every stop and the ground within half a
    square of it). Never drawn on by the callers."""
    size = (scene.cols * UNIT, scene.rows * UNIT)
    air, tall, mass = Image.new("L", size, 255), Image.new("L", size, 0), Image.new("L", size, 0)
    on_air, on_tall, on_mass = ImageDraw.Draw(air), ImageDraw.Draw(tall), ImageDraw.Draw(mass)
    for col, row in scene.opaque:
        box = (col * UNIT, row * UNIT, (col + 1) * UNIT - 1, (row + 1) * UNIT - 1)
        on_air.rectangle(box, fill=0)
        on_tall.rectangle(box, fill=255)
        if (col, row) in scene.deep:
            on_mass.rectangle(box, fill=255)
        for dc, dr in ((1, 1), (-1, 1)):  # two blocks that touch by a corner only: no way through
            if (col + dc, row + dr) in scene.opaque and not (
                (col + dc, row) in scene.opaque or (col, row + dr) in scene.opaque
            ):
                x, y = (col + (dc > 0)) * UNIT, (row + 1) * UNIT
                on_air.rectangle((x - RADIUS, y - RADIUS, x + RADIUS - 1, y + RADIUS - 1), fill=0)
    before, after = (RADIUS + 1) // 2, RADIUS // 2  # a band RADIUS + 1 pixels wide on the line
    for kind, line, at in scene.walls:
        x, y = (line, at) if kind == "v" else (at, line)
        x, y = x * UNIT, y * UNIT
        if kind == "v":
            on_air.rectangle((x - before, y - RADIUS, x + after, y + UNIT + RADIUS - 1), fill=0)
        else:
            on_air.rectangle((x - RADIUS, y - before, x + UNIT + RADIUS - 1, y + after), fill=0)
    # A blur loses light against a stop: `BOUNCE` of it is given back (at most twice the light),
    # or a wall would drink the light that runs along it.
    open_share = air.filter(ImageFilter.BoxBlur(RADIUS))
    gain = ImageChops.multiply(open_share.point(GAIN), air)
    stops = ImageChops.invert(air).filter(ImageFilter.MaxFilter(UNIT + 1))
    return air, gain, tall, tall.filter(ImageFilter.MinFilter(3)), mass, stops


def _shift(image: Image.Image, dx: int, dy: int) -> Image.Image:
    moved = Image.new("L", image.size, 0)
    moved.paste(image, (dx, dy))
    return moved


def _lean(light: Image.Image, air: Image.Image, dx: int, dy: int) -> Image.Image:
    """Each pixel of free ground also takes the light found up to `FOOT` behind it, the way
    (dx, dy), with no stop between: what a wall then finds at its foot."""
    for step in (1, 1, *([2] * ((round(FOOT * UNIT) - 2) // 2))):  # no step wider than a stop
        light = ImageChops.lighter(
            light, ImageChops.multiply(_shift(light, dx * step, dy * step), air)
        )
    return light


def _creep(light: Image.Image, into: Image.Image, dx: int, dy: int, reach: int) -> Image.Image:
    """The light of the pixel right at the foot of `into`, the way (dx, dy), carried on through
    `into` over `reach` pixels: a wall takes ONE brightness along that way, that of the ground
    touching it. The steps double, up to half a square: no jump over ground."""
    out = ImageChops.multiply(_shift(light, dx, dy), into)
    done, step = 1, 1
    while done < reach:
        step = min(step, reach - done)
        out = ImageChops.lighter(out, ImageChops.multiply(_shift(out, dx * step, dy * step), into))
        done += step
        step = min(step * 2, UNIT // 2)
    return out


def _light(
    scene: _Scene,
    floors: tuple[tuple[Point, ...], ...],
    faces: tuple[Rect, ...],
    ground: Iterable[Cell],
    eyes: frozenset[Cell],
) -> tuple[bytes, bytes]:
    """`shade` and `glow` (see `Sight`). Light spreads by small blurs put back to zero on every
    stop of `_ground` after each one, so it only goes where free ground leads; the walls take the
    light of the ground at their foot, through their own pixels only."""
    air, gain, tall, inner, mass, stops = _ground(scene)
    size = air.size
    floor = Image.new("L", (size[0] * 2, size[1] * 2), 0)  # drawn twice as large: a smooth edge
    pen = ImageDraw.Draw(floor)
    for points in floors:
        pen.polygon([(x * UNIT * 2, y * UNIT * 2) for x, y in points], fill=255)
    stone = Image.new("L", floor.size, 0)
    pen = ImageDraw.Draw(stone)
    for rect in faces:
        if box := _box(rect, UNIT * 2):
            pen.rectangle(box, fill=255)
    floor = floor.resize(size, Image.Resampling.BOX)
    stone = stone.resize(size, Image.Resampling.BOX)
    # How far from the eyes: 0 on them, 255 from FAR squares on.
    reach = round(FAR * UNIT)
    far = Image.new("L", size, 255)
    disc = Image.radial_gradient("L").resize((2 * reach, 2 * reach), Image.Resampling.BILINEAR)
    x = sum(col + 0.5 for col, _ in eyes) / len(eyes)
    y = sum(row + 0.5 for _, row in eyes) / len(eyes)
    far.paste(disc, (round(x * UNIT) - reach, round(y * UNIT) - reach))
    near_mix, far_mix = far.point(NEAR_MIX), far.point(FAR_MIX)
    # shade: the lit side of an edge, blurred more and more. Walls and the ground within half a
    # square of them count as lit: only an edge across free ground is softened, from its corner on.
    solid = ImageChops.lighter(ImageChops.lighter(floor, stone), stops)
    shade = Image.composite(
        solid.filter(ImageFilter.GaussianBlur(SOFT / 2 * UNIT)), solid, near_mix
    )
    shade = Image.composite(solid.filter(ImageFilter.GaussianBlur(SOFT * UNIT)), shade, far_mix)
    # Nothing is said of the stops out of view: away from what shows, `shade` is plain white.
    around = ImageChops.lighter(floor, stone).point(LIT).filter(NEXT).point(ANY)
    shade = ImageChops.lighter(shade.point(SHADE_TABLE), ImageChops.invert(around))
    # glow: the light past the edge.
    # (held at full light up to the line itself, where the smooth edge of `floor` is at half)
    source = ImageChops.multiply(floor.point(FULL), air)
    blur = ImageFilter.BoxBlur(RADIUS)
    light = close = source
    for done in range(1, ROUNDS_FAR + 1):
        moved = ImageChops.multiply(light.filter(blur), gain)  # zero on every stop
        light = ImageChops.lighter(source, ImageChops.add(moved, moved))  # `gain` holds half
        if done == ROUNDS_NEAR:
            close = light
    glow = Image.composite(light, close, far).point(GLOW_TABLE)
    # The middle of a seen square is never left darker than FLOOR: the two rules differ on a few
    # squares, and the edge may run right through a middle. Such a square gets a soft floor of
    # light, whole, so that a line of them joins up.
    spots, need = Image.new("L", size, 0), round(255 * FLOOR)
    pen, pixels = ImageDraw.Draw(spots), glow.load()
    for col, row in sorted(ground):
        x, y = col * UNIT + UNIT // 2, row * UNIT + UNIT // 2
        if sum(pixels[x + dx, y + dy] for dx in (-1, 0) for dy in (-1, 0)) < 4 * need:
            half = UNIT // 2
            pen.rectangle((x - half, y - half, x + half - 1, y + half - 1), fill=need)
    if spots.getbbox():
        spots = ImageChops.multiply(spots.filter(ImageFilter.BoxBlur(3)), air)
        glow = ImageChops.lighter(glow, spots)
    # The walls: the light of the ground at their foot, and the cut ends of the faces fading.
    foot = glow.point(FOOT_TABLE)
    up = _creep(_lean(foot, air, 0, -1), tall, 0, -1, UP * UNIT)
    up = ImageChops.lighter(up, _creep(up, mass, 0, -1, (UP_MASS - UP) * UNIT))
    down = _creep(_lean(foot, air, 0, 1), tall, 0, 1, round(DOWN_THIN * UNIT))
    walls = ImageChops.lighter(up, down)
    for way in (-1, 1):
        side = _creep(_lean(foot, air, way, 0), tall, way, 0, SIDE * UNIT)
        walls = ImageChops.lighter(walls, side)
    held = ImageChops.multiply(stone, tall)
    ends = held
    for _ in range(WALL_ROUNDS):
        ends = ImageChops.lighter(held, ImageChops.multiply(ends.filter(blur), tall))
    # Not on the last pixel of a wall, unless lit ground touches it: enlarged, the picture would
    # show a hair of what lies past the wall.
    beside = glow.point(LIT).filter(NEXT).point(ANY)
    walls = ImageChops.multiply(ImageChops.lighter(walls, ends), ImageChops.lighter(inner, beside))
    # Deep in a mass nothing borders a room: a roof, the rock around a cave take the light of the
    # walls shown beside them, fading.
    # (worked out on a picture of two pixels a square: one pixel further, then enlarged)
    roof = ImageChops.lighter(walls, held).reduce(UNIT // 2).filter(ImageFilter.MaxFilter(3))
    roof = ImageChops.multiply(roof.resize(size, Image.Resampling.BILINEAR), mass)
    walls = ImageChops.lighter(walls, roof)
    return shade.tobytes(), ImageChops.lighter(glow, walls).tobytes()


@lru_cache(maxsize=CACHED)
def sight_from(terrain: Terrain, eyes: frozenset[Cell]) -> Sight:
    """What a creature standing on the squares `eyes` sees: what one of them sees is seen."""
    cols, rows = terrain.cols, terrain.rows
    tall = terrain.blocked - terrain.low
    walls = terrain.walls - terrain.low_walls
    if not tall and not walls:
        return everything(cols, rows)
    scene = _scene(terrain, frozenset(eyes & tall))
    seen = _seen(eyes, scene.sight, scene.walls, cols, rows)
    ground = seen - scene.opaque
    floors: list[tuple[Point, ...]] = []
    fronts = _feet(scene, ground)
    for col, row in sorted(eyes):
        floor, more = _sweep(scene, (col * K + HALF, row * K + HALF))
        floors.append(floor)
        fronts += more
    faces, whole = _faces(scene, fronts)
    shown = tuple(floors), tuple(sorted(faces))
    shade, glow = _light(scene, *shown, ground, eyes)
    return Sight(cols, rows, frozenset(seen), frozenset(seen | whole), *shown, shade, glow)
