"""City maps: TOML import of the schematic map of a place (`place_maps`, migration 0050).

Content files live in `source/maps/*.toml` (git-ignored). One file = one map of one place:
`place`, `title`, `altitude = [low, high]`, `outline` (silhouette points), an optional
`[journey]` with `[[journey.legs]]`, `[[tiers]]`, `[[nodes]]`, `[[links]]`, `[[labels]]`.
Coordinates: `x` from 0 (left edge of the drawing) to 1000 (right edge), `y` = altitude in
metres. Every key is checked: unknown keys, wrong types and unknown place keys are ALL listed
in one error, and nothing is written (all or nothing). Re-importing the same file is
idempotent (created / updated / unchanged). The map is stored whole in `place_maps.data`.
"""

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Place, PlaceMap
from app.services.imports import ImportLine

DOCUMENT_KEYS = frozenset(
    {"place", "title", "altitude", "outline", "journey", "tiers", "nodes", "links", "labels"}
)
JOURNEY_KEYS = frozenset({"from", "to", "summary", "legs"})
LEG_KEYS = frozenset({"label", "days", "place", "note"})
TIER_KEYS = frozenset({"key", "name", "altitude", "order", "interior"})
NODE_KEYS = frozenset(
    {"key", "x", "y", "tier", "label", "layer", "stated", "note", "side", "layout", "children"}
)
LINK_KEYS = frozenset({"from", "to", "kind", "layer", "stated", "dashed", "note"})
LABEL_KEYS = frozenset({"text", "x", "y", "tier", "layer", "parent"})

LAYERS = ("", "secret")
LINK_KINDS = ("ladder", "cable", "ramp", "bridge", "walkway", "gallery", "path", "road")
SIDES = ("right", "left", "above", "below")
LAYOUTS = ("", "rings", "sequence")
X_RANGE = (0, 1000)
TITLE_LIMIT = 200
LABEL_LIMIT = 80
NOTE_LIMIT = 600


class MapFileError(Exception):
    pass


@dataclass
class MapDocument:
    source: str
    place: str
    title: str
    data: dict[str, Any] = field(default_factory=dict)


def map_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.is_file():
            files.append(path)
    return files


class _Reader:
    """Reads one file, collecting every problem instead of stopping at the first one."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.problems: list[str] = []

    def fail(self, where: str, message: str) -> None:
        self.problems.append(f"{self.name}, {where}: {message}")

    def table(self, value: object, where: str, allowed: frozenset[str]) -> dict[str, Any]:
        if not isinstance(value, dict):
            self.fail(where, "must be a table")
            return {}
        unknown = sorted(set(value) - allowed)
        if unknown:
            self.fail(where, f"unknown keys {unknown}")
        return value

    def tables(self, value: object, where: str) -> list[Any]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.fail(where, "must be a list of tables")
            return []
        return value

    def text(
        self, data: dict[str, Any], key: str, where: str, limit: int, *, required: bool = False
    ) -> str:
        value = data.get(key, "")
        if not isinstance(value, str):
            self.fail(where, f"'{key}' must be text")
            return ""
        value = value.strip()
        if required and not value:
            self.fail(where, f"'{key}' is required")
        if len(value) > limit:
            self.fail(where, f"'{key}' is longer than {limit} characters")
        return value

    def flag(self, data: dict[str, Any], key: str, where: str, default: bool) -> bool:
        value = data.get(key, default)
        if not isinstance(value, bool):
            self.fail(where, f"'{key}' must be true or false")
            return default
        return value

    def number(
        self,
        data: dict[str, Any],
        key: str,
        where: str,
        low: float,
        high: float,
        *,
        required: bool = True,
    ) -> float | None:
        if key not in data:
            if required:
                self.fail(where, f"'{key}' is required")
            return None
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self.fail(where, f"'{key}' must be a number")
            return None
        if not low <= value <= high:
            self.fail(where, f"'{key}' must be between {low:g} and {high:g}")
            return None
        return value

    def choice(
        self, data: dict[str, Any], key: str, where: str, allowed: tuple[str, ...], default: str
    ) -> str:
        value = data.get(key, default)
        if value not in allowed:
            self.fail(where, f"'{key}' must be one of {list(allowed)}")
            return default
        return value

    def pair(self, value: object, where: str, key: str) -> tuple[float, float] | None:
        if (
            not isinstance(value, list)
            or len(value) != 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value)
        ):
            self.fail(where, f"'{key}' must be a list of two numbers")
            return None
        return float(value[0]), float(value[1])


def _num(value: float | None) -> float:
    return float(value) if value is not None else 0.0


def load_map_file(path: Path) -> MapDocument:
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise MapFileError(f"cannot read {path.name}: {exc}") from exc
    r = _Reader(path.name)
    doc = r.table(raw, "file", DOCUMENT_KEYS)
    place = r.text(doc, "place", "file", 80, required=True)
    title = r.text(doc, "title", "file", TITLE_LIMIT)

    altitude = r.pair(doc.get("altitude"), "file", "altitude") or (0.0, 1.0)
    low, high = altitude
    if low >= high:
        r.fail("file", "'altitude' must go from low to high")
        high = low + 1

    outline: list[list[float]] = []
    points = doc.get("outline", [])
    if not isinstance(points, list) or len(points) < 3:
        r.fail("file", "'outline' must list at least three [x, altitude] points")
    else:
        for n, point in enumerate(points, 1):
            pair = r.pair(point, f"outline point {n}", "point")
            if pair is None:
                continue
            if not X_RANGE[0] <= pair[0] <= X_RANGE[1] or not low <= pair[1] <= high:
                r.fail(f"outline point {n}", "is outside the drawing")
                continue
            outline.append([pair[0], pair[1]])

    journey: dict[str, Any] | None = None
    if "journey" in doc:
        where = "[journey]"
        data = r.table(doc["journey"], where, JOURNEY_KEYS)
        legs = []
        for n, leg_raw in enumerate(r.tables(data.get("legs"), f"{where} 'legs'"), 1):
            leg_where = f"journey leg {n}"
            leg = r.table(leg_raw, leg_where, LEG_KEYS)
            legs.append(
                {
                    "label": r.text(leg, "label", leg_where, LABEL_LIMIT, required=True),
                    "days": _num(r.number(leg, "days", leg_where, 0.5, 365)),
                    "place": r.text(leg, "place", leg_where, 80),
                    "note": r.text(leg, "note", leg_where, NOTE_LIMIT),
                }
            )
        if not legs:
            r.fail(where, "needs at least one [[journey.legs]]")
        journey = {
            "from": r.text(data, "from", where, 80, required=True),
            "to": r.text(data, "to", where, 80, required=True),
            "summary": r.text(data, "summary", where, NOTE_LIMIT),
            "legs": legs,
        }

    tiers: list[dict[str, Any]] = []
    for n, tier_raw in enumerate(r.tables(doc.get("tiers"), "'tiers'"), 1):
        where = f"tier {n}"
        data = r.table(tier_raw, where, TIER_KEYS)
        band = r.pair(data.get("altitude"), where, "altitude") or (low, low)
        if band[0] > band[1] or band[0] < low or band[1] > high:
            r.fail(where, "'altitude' must go from low to high inside the map's altitude")
        order = data.get("order", n)
        if isinstance(order, bool) or not isinstance(order, int):
            r.fail(where, "'order' must be a whole number")
            order = n
        tiers.append(
            {
                "key": r.text(data, "key", where, 80, required=True),
                "name": r.text(data, "name", where, LABEL_LIMIT, required=True),
                "altitude": [band[0], band[1]],
                "order": order,
                "interior": r.flag(data, "interior", where, False),
            }
        )
    tier_keys = [t["key"] for t in tiers]
    for key in {k for k in tier_keys if tier_keys.count(k) > 1}:
        r.fail("tiers", f"tier '{key}' is listed more than once")

    nodes: list[dict[str, Any]] = []
    for n, node_raw in enumerate(r.tables(doc.get("nodes"), "'nodes'"), 1):
        where = f"node {n}"
        data = r.table(node_raw, where, NODE_KEYS)
        key = r.text(data, "key", where, 80, required=True)
        where = f"node {n} ({key})" if key else where
        tier = r.text(data, "tier", where, 80)
        if tier and tier not in tier_keys:
            r.fail(where, f"unknown tier '{tier}'")
        children = data.get("children", [])
        if not isinstance(children, list) or not all(isinstance(c, str) for c in children):
            r.fail(where, "'children' must be a list of place keys")
            children = []
        nodes.append(
            {
                "key": key,
                "x": _num(r.number(data, "x", where, *X_RANGE)),
                "y": _num(r.number(data, "y", where, low, high)),
                "tier": tier,
                "label": r.text(data, "label", where, LABEL_LIMIT, required=True),
                "layer": r.choice(data, "layer", where, LAYERS, ""),
                "stated": r.flag(data, "stated", where, True),
                "note": r.text(data, "note", where, NOTE_LIMIT),
                "side": r.choice(data, "side", where, SIDES, "right"),
                "layout": r.choice(data, "layout", where, LAYOUTS, ""),
                "children": [c.strip() for c in children],
            }
        )
    node_keys = [node["key"] for node in nodes]
    for key in {k for k in node_keys if node_keys.count(k) > 1}:
        r.fail("nodes", f"node '{key}' is listed more than once")

    links: list[dict[str, Any]] = []
    for n, link_raw in enumerate(r.tables(doc.get("links"), "'links'"), 1):
        where = f"link {n}"
        data = r.table(link_raw, where, LINK_KEYS)
        start = r.text(data, "from", where, 80, required=True)
        end = r.text(data, "to", where, 80, required=True)
        for end_key in (start, end):
            if end_key and end_key not in node_keys:
                r.fail(where, f"'{end_key}' is not a node of this map")
        if start and start == end:
            r.fail(where, "a link needs two different nodes")
        links.append(
            {
                "from": start,
                "to": end,
                "kind": r.choice(data, "kind", where, LINK_KINDS, "path"),
                "layer": r.choice(data, "layer", where, LAYERS, ""),
                "stated": r.flag(data, "stated", where, True),
                "dashed": r.flag(data, "dashed", where, False),
                "note": r.text(data, "note", where, NOTE_LIMIT),
            }
        )

    labels: list[dict[str, Any]] = []
    for n, label_raw in enumerate(r.tables(doc.get("labels"), "'labels'"), 1):
        where = f"label {n}"
        data = r.table(label_raw, where, LABEL_KEYS)
        parent = r.text(data, "parent", where, 80)
        if parent and parent not in node_keys:
            r.fail(where, f"'{parent}' is not a node of this map")
        tier = r.text(data, "tier", where, 80)
        if tier and tier not in tier_keys:
            r.fail(where, f"unknown tier '{tier}'")
        x = r.number(data, "x", where, *X_RANGE, required=not parent)
        y = r.number(data, "y", where, low, high, required=not parent)
        labels.append(
            {
                "text": r.text(data, "text", where, LABEL_LIMIT, required=True),
                "x": x,
                "y": y,
                "tier": tier,
                "layer": r.choice(data, "layer", where, LAYERS, ""),
                "parent": parent,
            }
        )

    if r.problems:
        raise MapFileError("\n".join(r.problems))
    return MapDocument(
        source=path.name,
        place=place,
        title=title,
        data={
            "altitude": [low, high],
            "outline": outline,
            "journey": journey,
            "tiers": tiers,
            "nodes": nodes,
            "links": links,
            "labels": labels,
        },
    )


def referenced_places(document: MapDocument) -> list[tuple[str, str]]:
    """Every place key the file names, with where it is named."""
    data = document.data
    found: list[tuple[str, str]] = [(document.place, "place")]
    found += [(t["key"], f"tier {t['key']}") for t in data["tiers"]]
    found += [(n["key"], f"node {n['key']}") for n in data["nodes"]]
    for node in data["nodes"]:
        found += [(c, f"node {node['key']}, children") for c in node["children"]]
    journey = data.get("journey")
    if journey:
        found += [(journey["from"], "[journey] from"), (journey["to"], "[journey] to")]
        found += [(leg["place"], f"journey leg {leg['label']}") for leg in journey["legs"]]
    return [(key, where) for key, where in found if key]


def import_maps(
    db: Session, documents: list[MapDocument], *, dry_run: bool = False
) -> list[ImportLine]:
    """Write one `place_maps` row per file. All or nothing: every problem in one error."""
    problems: list[str] = []
    seen: dict[str, str] = {}
    for document in documents:
        if document.place in seen:
            problems.append(
                f"{document.source}: a map of '{document.place}' is already in "
                f"{seen[document.place]}"
            )
        seen[document.place] = document.source
    keys = {key for document in documents for key, _ in referenced_places(document)}
    rows = (
        {row.key: row for row in db.scalars(select(Place).where(Place.key.in_(keys))).all()}
        if keys
        else {}
    )
    for document in documents:
        for key, where in referenced_places(document):
            if key not in rows:
                problems.append(f"{document.source}, {where}: unknown place key '{key}'")
        for node in document.data["nodes"]:
            parent = rows.get(node["key"])
            for child in node["children"]:
                row = rows.get(child)
                if row is not None and parent is not None and row.parent_id != parent.id:
                    problems.append(
                        f"{document.source}, node {node['key']}: '{child}' is not inside it"
                    )
    if problems:
        raise MapFileError("\n".join(problems))

    lines: list[ImportLine] = []
    for document in documents:
        place = rows[document.place]
        row = db.scalar(select(PlaceMap).where(PlaceMap.place_id == place.id))
        detail = f"{len(document.data['nodes'])} places, {len(document.data['links'])} links"
        if row is None:
            db.add(
                PlaceMap(
                    place_id=place.id,
                    title=document.title,
                    data=document.data,
                    source_file=document.source,
                )
            )
            lines.append(ImportLine("created", f"map {document.place}", detail))
            continue
        same = (row.title, row.data, row.source_file) == (
            document.title,
            document.data,
            document.source,
        )
        row.title = document.title
        row.data = document.data
        row.source_file = document.source
        lines.append(
            ImportLine("unchanged" if same else "updated", f"map {document.place}", detail)
        )
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines
