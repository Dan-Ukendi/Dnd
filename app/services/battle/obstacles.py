"""Obstacles of a battle map (`battle_maps.obstacles`, 0059): blocked squares and thin walls.

One written form everywhere (files, database, editor): `grid` = one line per row, « . » free,
« # » blocked and tall (it stops feet and eyes), « o » blocked and low (it stops feet only);
`walls` = « v 5 2-6 » (the line between columns 4 and 5, rows 2 to 6) and « h 3 0-9 » (between
rows 2 and 3, columns 0 to 9), with « low » after it for a wall one sees over. Files:
`source/battle-obstacles/*.toml`, read by `import-map-obstacles`. A map the DM edited in the app
carries `edited`: no import replaces it unless told to. NULL, or a grid that is not the map's size,
= nothing is blocked.
"""

import hashlib
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BattleMap
from app.services.battle.battle_paths import Cell, Terrain, Wall
from app.services.battle.sight import Sight
from app.services.imports import ImportLine
from app.text import suggest

FREE, BLOCKED, LOW, UNSEEN = ".", "#", "o", "?"
FILE_KEYS = ("name", "source_sha256", "image_sha256", "cols", "rows", "grid", "walls", "notes")
WALL_RE = re.compile(r"([vh])\s+(\d{1,3})\s+(\d{1,3})(?:\s*-\s*(\d{1,3}))?(\s+low)?", re.ASCII)


class ObstacleError(ValueError):
    """Every problem found, one per line."""


@dataclass(frozen=True)
class ObstacleFile:
    source: str
    name: str
    source_sha256: str
    image_sha256: str
    terrain: Terrain
    notes: str


# --- The written form ---------------------------------------------------------------------------


def grid_lines(terrain: Terrain) -> list[str]:
    def square(cell: Cell) -> str:
        if cell in terrain.low:
            return LOW
        return BLOCKED if cell in terrain.blocked else FREE

    return [
        "".join(square((col, row)) for col in range(terrain.cols)) for row in range(terrain.rows)
    ]


def wall_lines(terrain: Terrain) -> list[str]:
    """The walls as the files write them, neighbours of the same height joined: « v 5 2-6 »."""
    runs: list[list[Any]] = []  # kind, line, low, first, last
    for wall in sorted(terrain.walls):
        kind, line, at = wall
        low = wall in terrain.low_walls
        if runs and runs[-1][:3] == [kind, line, low] and runs[-1][4] == at - 1:
            runs[-1][4] = at
        else:
            runs.append([kind, line, low, at, at])
    return [
        f"{kind} {line} {first}-{last}{' low' if low else ''}"
        for kind, line, low, first, last in runs
    ]


def parse(
    lines: Iterable[str], walls: Iterable[object], cols: int, rows: int
) -> tuple[Terrain, list[str]]:
    """The terrain, and every problem found in it."""
    problems: list[str] = []
    grid = [line.strip() for line in lines]
    if len(grid) != rows:
        problems.append(f"the grid has {len(grid)} lines, {rows} expected")
    for number, line in enumerate(grid, 1):
        if len(line) != cols:
            problems.append(f"grid line {number} has {len(line)} squares, {cols} expected")
        if set(line) - {FREE, BLOCKED, LOW}:
            problems.append(f"grid line {number} holds something else than '.', '#' and 'o'")
    segments: dict[bool, set[Wall]] = {False: set(), True: set()}  # low or not
    for wall in walls:
        match = WALL_RE.fullmatch(wall.strip()) if isinstance(wall, str) else None
        if match is None:
            problems.append(f"wall {wall!r} is not written like 'v 5 2-6' or 'h 3 0-9 low'")
            continue
        kind, line = match[1], int(match[2])
        first, last = int(match[3]), int(match[4] or match[3])
        width, length = (cols, rows) if kind == "v" else (rows, cols)
        if line > width or not first <= last < length:
            problems.append(f"wall {wall!r} is outside the map ({cols} x {rows}) or reversed")
        elif 0 < line < width:  # a wall on the map's edge changes nothing
            segments[match[5] is not None] |= {(kind, line, at) for at in range(first, last + 1)}
    marks = {(col, row): square for row, line in enumerate(grid) for col, square in enumerate(line)}
    terrain = Terrain(
        cols,
        rows,
        blocked=frozenset(cell for cell, square in marks.items() if square in (BLOCKED, LOW)),
        walls=frozenset(segments[False] | segments[True]),
        low=frozenset(cell for cell, square in marks.items() if square == LOW),
        low_walls=frozenset(segments[True] - segments[False]),
    )
    return terrain, problems


def terrain_of(battle_map: BattleMap | None) -> Terrain:
    """What the map blocks; nothing when no obstacle is recorded for a grid of that size."""
    if battle_map is None:
        return Terrain(0, 0)
    stored = battle_map.obstacles
    if stored:
        terrain, problems = parse(
            stored.get("grid", []), stored.get("walls", []), battle_map.cols, battle_map.rows
        )
        if not problems:
            return terrain
    return Terrain(battle_map.cols, battle_map.rows)


@dataclass(frozen=True)
class ObstacleMarks:
    """What a page writes on its `[data-battle-grid]`: `data-blocked` and `data-walls`."""

    blocked: str  # the lines of the grid one after the other, "" = no blocked square
    walls: str  # "v 5 2-6;h 3 0-9"

    @property
    def key(self) -> str:
        return hashlib.sha256(f"{self.blocked}|{self.walls}".encode()).hexdigest()[:16]


def marks_of(terrain: Terrain) -> ObstacleMarks:
    blocked = "".join(grid_lines(terrain)) if terrain.blocked else ""
    return ObstacleMarks(blocked, ";".join(wall_lines(terrain)))


def player_marks(terrain: Terrain, sight: Sight) -> ObstacleMarks:
    """THE OWNER of what a player's page holds of the obstacles: one character per square of the
    map, « ? » for every square out of sight, and the thin walls beside a square he sees. Low or
    tall is not said. A map all seen without obstacle gives nothing, as `marks_of`."""

    def square(cell: Cell) -> str:
        if cell not in sight.lit:
            return UNSEEN
        return BLOCKED if cell in terrain.blocked else FREE

    squares = "".join(
        square((col, row)) for row in range(terrain.rows) for col in range(terrain.cols)
    )
    walls = frozenset(
        (kind, line, at)
        for kind, line, at in terrain.walls
        if not sight.seen.isdisjoint(
            ((line - 1, at), (line, at)) if kind == "v" else ((at, line - 1), (at, line))
        )
    )
    shown = Terrain(terrain.cols, terrain.rows, walls=walls)
    return ObstacleMarks(squares if squares.strip(FREE) else "", ";".join(wall_lines(shown)))


def is_edited(battle_map: BattleMap) -> bool:
    return bool(battle_map.obstacles and battle_map.obstacles.get("edited"))


def _store(battle_map: BattleMap, terrain: Terrain, *, notes: str, edited: bool) -> None:
    battle_map.obstacles = {
        "grid": grid_lines(terrain),
        "walls": wall_lines(terrain),
        "notes": notes,
        "edited": edited,
    }


def save_edit(battle_map: BattleMap, grid: str, walls: str) -> Terrain:
    """The DM's drawing: `grid` = the lines separated by spaces, `walls` by « ; ». The route
    commits."""
    terrain, problems = parse(
        grid.split(), [wall for wall in walls.split(";") if wall], battle_map.cols, battle_map.rows
    )
    if problems:
        raise ObstacleError("\n".join(problems))
    notes = (battle_map.obstacles or {}).get("notes", "")
    _store(battle_map, terrain, notes=notes, edited=True)
    return terrain


# --- The files ----------------------------------------------------------------------------------


def obstacle_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.is_file():
            files.append(path)
    return files


def _text(raw: dict[str, Any], key: str, problems: list[str]) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        problems.append(f"'{key}' must be a text")
        return ""
    return value.strip()


def load_obstacle_file(path: Path) -> ObstacleFile:
    """One file, checked whole: every problem is in the error."""
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ObstacleError(f"cannot read {path.name}: {exc}") from exc
    problems = [
        f"unknown key '{key}'{suggest(key, FILE_KEYS)}" for key in raw if key not in FILE_KEYS
    ]
    name, source_sha, image_sha, grid, notes = (
        _text(raw, key, problems)
        for key in ("name", "source_sha256", "image_sha256", "grid", "notes")
    )
    if not name:
        problems.append("'name' is missing")
    cols, rows, walls = raw.get("cols"), raw.get("rows"), raw.get("walls", [])
    if not isinstance(walls, list):
        problems.append("'walls' must be a list")
        walls = []
    terrain = Terrain(0, 0)
    if type(cols) is int and type(rows) is int and cols > 0 and rows > 0:
        terrain, wrong = parse(grid.splitlines(), walls, cols, rows)
        problems += wrong
    else:
        problems.append("'cols' and 'rows' must be whole numbers above 0")
    if problems:
        raise ObstacleError("\n".join(f"{path.name}: {problem}" for problem in problems))
    return ObstacleFile(path.name, name, source_sha, image_sha, terrain, notes)


def load_obstacle_files(paths: Iterable[Path]) -> list[ObstacleFile]:
    """Every file, or one error with the problems of all of them."""
    found: list[ObstacleFile] = []
    problems: list[str] = []
    for path in paths:
        try:
            found.append(load_obstacle_file(path))
        except ObstacleError as exc:
            problems.append(str(exc))
    if problems:
        raise ObstacleError("\n".join(problems))
    return found


def _map_for(document: ObstacleFile, maps: list[BattleMap]) -> BattleMap | None:
    """The map of a file: same source picture, else same stored picture, else same name."""
    for field, wanted in (
        ("source_sha256", document.source_sha256),
        ("image_sha256", document.image_sha256),
        ("name", document.name),
    ):
        match = next((row for row in maps if wanted and getattr(row, field) == wanted), None)
        if match is not None:
            return match
    return None


def import_obstacles(
    db: Session,
    documents: list[ObstacleFile],
    *,
    dry_run: bool = False,
    replace_edited: bool = False,
) -> list[ImportLine]:
    """Write the obstacles of every map that has a file; commits unless `dry_run`.

    Nothing at all is written when a file does not fit its map. A file without map in this
    database is only reported (« missing »: a map generated on one site does not exist on the
    other). A map the DM edited in the app is « kept »."""
    maps = list(db.scalars(select(BattleMap).order_by(BattleMap.id)))
    pairs = [(document, _map_for(document, maps)) for document in documents]
    problems: list[str] = []
    taken: dict[int, str] = {}
    for document, battle_map in pairs:
        if battle_map is None:
            continue
        cols, rows = document.terrain.cols, document.terrain.rows
        if (cols, rows) != (battle_map.cols, battle_map.rows):
            problems.append(
                f"{document.source}: {cols} x {rows} squares, but the map « {battle_map.name} » "
                f"has {battle_map.cols} x {battle_map.rows}"
            )
        if battle_map.id in taken:
            problems.append(
                f"{document.source}: « {battle_map.name} » is already in {taken[battle_map.id]}"
            )
        taken[battle_map.id] = document.source
    if problems:
        raise ObstacleError("\n".join(problems))

    lines: list[ImportLine] = []
    for document, battle_map in pairs:
        label = f"obstacles {document.name}"
        if battle_map is None:
            lines.append(ImportLine("missing", label, f"({document.source}: no such map here)"))
            continue
        terrain, before = document.terrain, battle_map.obstacles or {}
        same = bool(before) and terrain_of(battle_map) == terrain
        detail = (
            f"({len(terrain.blocked)} blocked squares, {len(terrain.low)} of them low, "
            f"{len(wall_lines(terrain))} walls)"
        )
        if is_edited(battle_map) and not replace_edited:
            status = "unchanged" if same else "kept"
            if not same:
                detail = "(edited in the app; --replace-edited takes the file instead)"
        elif same and not is_edited(battle_map) and before.get("notes", "") == document.notes:
            status = "unchanged"
        else:
            status = "updated" if before else "created"
            if not dry_run:
                _store(battle_map, terrain, notes=document.notes, edited=False)
        lines.append(ImportLine(status, label, detail))
    if not dry_run:
        db.commit()
    return lines
