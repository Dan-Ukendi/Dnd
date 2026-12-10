"""City maps: TOML import of the schematic map of a place (`place_maps`, migrations 0050, 0051).

Content files live in `source/maps/*.toml` (git-ignored). One file = one map of one place:
`place`, `title`, `player_title`, `altitude = [low, high]`, `outline` (silhouette points), an
optional `[journey]` with `[[journey.legs]]`, `[[tiers]]`, `[[nodes]]`, `[[links]]`,
`[[labels]]`, `[[spots]]` (sub-locations drawn in a node's inset) and `[[beyond]]` (edge labels:
what lies outside the frame).
Coordinates: `x` from 0 (left edge of the drawing) to 1000 (right edge), `y` = altitude in
metres; a spot's `u` / `v` go from 0 to 100 inside its node's inset.

Visibility: `layer = "secret"` = DM map behind « Show Secrets »; `player = true` = also on the
player map (an ALLOW-LIST: anything without it is DM only), with `public_label` /
`public_note` as the only texts a player reads. `stated = false` = an invented position, which
REQUIRES a `basis` (why it was put there; DM hover only).

Every key is checked: unknown keys, wrong types, unknown place keys, NPC names in public texts
are ALL listed in one error, and nothing is written (all or nothing). Places under the map's
place that are on no tier, node or spot are only reported (`warning` lines). Re-importing the
same file is idempotent (created / updated / unchanged) and never touches `visibility` /
`given_at`. The map is stored whole in `place_maps.data`.
"""

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Npc, Place, PlaceMap
from app.services import tier_fabric
from app.services.imports import ImportLine

DOCUMENT_KEYS = frozenset(
    {
        "place",
        "title",
        "player_title",
        "altitude",
        "outline",
        "journey",
        "tiers",
        "nodes",
        "links",
        "labels",
        "spots",
        "beyond",
        "tier_maps",
    }
)
JOURNEY_KEYS = frozenset({"from", "to", "summary", "legs", "player"})
LEG_KEYS = frozenset({"label", "days", "place", "note"})
TIER_KEYS = frozenset({"key", "name", "altitude", "order", "interior", "player", "public_note"})
NODE_KEYS = frozenset(
    {
        "key",
        "x",
        "y",
        "tier",
        "label",
        "layer",
        "stated",
        "note",
        "side",
        "layout",
        "children",
        "player",
        "public_label",
        "public_note",
        "basis",
    }
)
LINK_KEYS = frozenset(
    {"from", "to", "kind", "layer", "stated", "dashed", "note", "player", "basis"}
)
LABEL_KEYS = frozenset(
    {"text", "x", "y", "tier", "layer", "parent", "stated", "note", "player", "basis"}
)
SPOT_KEYS = frozenset(
    {
        "parent",
        "key",
        "text",
        "u",
        "v",
        "within",
        "stated",
        "note",
        "layer",
        "player",
        "public_label",
        "public_note",
        "basis",
        "side",
    }
)
BEYOND_KEYS = frozenset(
    {
        "text",
        "x",
        "y",
        "direction",
        "distance",
        "place",
        "note",
        "layer",
        "player",
        "public_note",
        "stated",
        "basis",
    }
)

TIER_MAP_KEYS = frozenset(
    {
        "tier",
        "view",
        "ratio",
        "frame",
        "spot_radius",
        "important",
        "minor",
        "dm_texts",
        "sequence",
        "fabric",
    }
)
SEQUENCE_KEYS = frozenset({"start", "end", "at", "inside"})
TIER_VIEWS = ("oblique", "cutaway")
# The ratios the image model accepts (the same as `battle_maps.SUPPORTED_RATIOS`).
TIER_RATIOS = ("1:1", "3:2", "4:3", "16:9")
TIER_SPOT_RADIUS = (0.02, 0.3)
DEFAULT_SPOT_RADIUS = 0.06
IMPORTANT_LIMIT = 9

LAYERS = ("", "secret")
LINK_KINDS = ("ladder", "cable", "ramp", "bridge", "walkway", "gallery", "path", "road")
SIDES = ("right", "left", "above", "below")
# Where an inset label sits next to its spot; "" = automatic (left half right, right half left).
SPOT_SIDES = ("", *SIDES)
LAYOUTS = ("", "rings", "sequence", "plan", "elevation")
POSITIONED_LAYOUTS = ("plan", "elevation")
X_RANGE = (0, 1000)
UV_RANGE = (0, 100)
TITLE_LIMIT = 200
LABEL_LIMIT = 80
SPOT_TEXT_LIMIT = 120
PUBLIC_NOTE_LIMIT = 300
LABEL_NOTE_LIMIT = 400
NOTE_LIMIT = 600
BASIS_LIMIT = 1000
# Words a player-facing text may never hold (besides every NPC name in the database).
FORBIDDEN_PUBLIC = (
    "Khar Togoo",
    "Togooch",
    "Brewer",
    "Shönö",
    "Nameless",
    "secret",
    "smuggl",
    "traffick",
    "dalhich",
)
NAME_RE = re.compile(r"\s*[(,].*$")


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

    def visibility(
        self, data: dict[str, Any], where: str, *, stated_default: bool = True
    ) -> dict[str, Any]:
        """`layer`, `stated`, `player`, `basis` with rules 1 and 5 of the format."""
        layer = self.choice(data, "layer", where, LAYERS, "")
        stated = self.flag(data, "stated", where, stated_default)
        player = self.flag(data, "player", where, False)
        basis = self.text(data, "basis", where, BASIS_LIMIT)
        if player and layer == "secret":
            self.fail(where, "an item of the secret layer cannot be on the player map")
        if not stated and not basis:
            self.fail(where, "'stated = false' needs a 'basis' (why it was put there)")
        if stated and basis:
            self.fail(where, "'basis' is only for an invented position ('stated = false')")
        return {"layer": layer, "stated": stated, "player": player, "basis": basis}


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
    player_title = r.text(doc, "player_title", "file", TITLE_LIMIT)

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
            "player": r.flag(data, "player", where, False),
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
                "player": r.flag(data, "player", where, False),
                "public_note": r.text(data, "public_note", where, PUBLIC_NOTE_LIMIT),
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
                "note": r.text(data, "note", where, NOTE_LIMIT),
                "side": r.choice(data, "side", where, SIDES, "right"),
                "layout": r.choice(data, "layout", where, LAYOUTS, ""),
                "children": [c.strip() for c in children],
                "public_label": r.text(data, "public_label", where, LABEL_LIMIT),
                "public_note": r.text(data, "public_note", where, PUBLIC_NOTE_LIMIT),
                **r.visibility(data, where),
            }
        )
    node_keys = [node["key"] for node in nodes]
    node_by_key = {node["key"]: node for node in nodes}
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
        link = {
            "from": start,
            "to": end,
            "kind": r.choice(data, "kind", where, LINK_KINDS, "path"),
            "dashed": r.flag(data, "dashed", where, False),
            "note": r.text(data, "note", where, NOTE_LIMIT),
            **r.visibility(data, where),
        }
        if link["player"] and any(
            key in node_by_key and not node_by_key[key]["player"] for key in (start, end)
        ):
            r.fail(where, "a player link needs both of its nodes on the player map")
        links.append(link)

    spots: list[dict[str, Any]] = []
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
        item = {
            "text": r.text(data, "text", where, LABEL_LIMIT, required=True),
            "note": r.text(data, "note", where, LABEL_NOTE_LIMIT),
            **r.visibility(data, where),
        }
        if parent:
            # The old form: a label with `parent` is a text spot of that node, without position.
            spots.append(
                {
                    "parent": parent,
                    "key": "",
                    "text": item["text"],
                    "u": None,
                    "v": None,
                    "within": "",
                    "public_label": "",
                    "public_note": "",
                    **{k: item[k] for k in ("note", "layer", "stated", "player", "basis")},
                }
            )
            continue
        labels.append({**item, "x": x, "y": y, "tier": tier})

    for n, spot_raw in enumerate(r.tables(doc.get("spots"), "'spots'"), 1):
        where = f"spot {n}"
        data = r.table(spot_raw, where, SPOT_KEYS)
        parent = r.text(data, "parent", where, 80, required=True)
        key = r.text(data, "key", where, 80)
        text = r.text(data, "text", where, SPOT_TEXT_LIMIT)
        where = f"spot {n} ({key or text or '?'})"
        if bool(key) == bool(text):
            r.fail(where, "needs exactly one of 'key' (a place) or 'text'")
        parent_node = node_by_key.get(parent)
        if parent and parent_node is None:
            r.fail(where, f"'{parent}' is not a node of this map")
        positioned = parent_node is not None and parent_node["layout"] in POSITIONED_LAYOUTS
        u = r.number(data, "u", where, *UV_RANGE, required=positioned)
        v = r.number(data, "v", where, *UV_RANGE, required=positioned)
        within = r.text(data, "within", where, 80)
        if within and key:
            r.fail(where, "'within' is only for a text spot")
        spot = {
            "parent": parent,
            "key": key,
            "text": text,
            "u": u if positioned else None,
            "v": v if positioned else None,
            "within": within,
            "side": r.choice(data, "side", where, SPOT_SIDES, ""),
            "note": r.text(data, "note", where, LABEL_NOTE_LIMIT),
            "public_label": r.text(data, "public_label", where, LABEL_LIMIT),
            "public_note": r.text(data, "public_note", where, PUBLIC_NOTE_LIMIT),
            **r.visibility(data, where),
        }
        if spot["player"] and parent_node is not None and not parent_node["player"]:
            r.fail(where, "a player spot needs its node on the player map")
        spots.append(spot)
    for spot in spots:
        if not spot["within"]:
            continue
        where = f"spot ({spot['text']})"
        target = next(
            (s for s in spots if s["key"] == spot["within"] and s["parent"] == spot["parent"]),
            None,
        )
        if target is None:
            r.fail(where, f"'within' {spot['within']!r} is not a place spot of the same node")
        elif spot["player"] and not target["player"]:
            r.fail(where, "a player spot cannot sit within a spot that is not on the player map")

    beyond: list[dict[str, Any]] = []
    for n, item_raw in enumerate(r.tables(doc.get("beyond"), "'beyond'"), 1):
        where = f"beyond {n}"
        data = r.table(item_raw, where, BEYOND_KEYS)
        beyond.append(
            {
                "text": r.text(data, "text", where, SPOT_TEXT_LIMIT, required=True),
                "x": _num(r.number(data, "x", where, *X_RANGE)),
                "y": _num(r.number(data, "y", where, low, high)),
                "direction": r.text(data, "direction", where, LABEL_LIMIT),
                "distance": r.text(data, "distance", where, LABEL_LIMIT),
                "place": r.text(data, "place", where, 80),
                "note": r.text(data, "note", where, NOTE_LIMIT),
                "public_note": r.text(data, "public_note", where, PUBLIC_NOTE_LIMIT),
                **r.visibility(data, where, stated_default=False),
            }
        )

    tier_maps = _tier_maps(r, doc, tier_keys, nodes, spots)

    used = (
        [(k, "tier") for k in tier_keys]
        + [(k, "node") for k in node_keys]
        + [(s["key"], "spot") for s in spots if s["key"]]
    )
    uses: dict[str, list[str]] = {}
    for key, kind in used:
        if key:
            uses.setdefault(key, []).append(kind)
    for key, kinds in uses.items():
        if len(kinds) > 1:
            r.fail("places", f"place '{key}' is used more than once ({', '.join(kinds)})")

    if r.problems:
        raise MapFileError("\n".join(r.problems))
    return MapDocument(
        source=path.name,
        place=place,
        title=title,
        data={
            "player_title": player_title,
            "altitude": [low, high],
            "outline": outline,
            "journey": journey,
            "tiers": tiers,
            "nodes": nodes,
            "links": links,
            "labels": labels,
            "spots": spots,
            "beyond": beyond,
            "tier_maps": tier_maps,
        },
    )


def _keys(r: _Reader, value: object, where: str, key: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        r.fail(where, f"'{key}' must be a list of texts")
        return []
    return [v.strip() for v in value]


def _tier_maps(
    r: _Reader,
    doc: dict[str, Any],
    tier_keys: list[str],
    nodes: list[dict[str, Any]],
    spots: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """`[[tier_maps]]`: what the illustrated picture of a tier shows (`app/services/tier_maps.py`).

    A listed key is a node or a place spot of that tier, or a node drawn inside the `frame`
    (an across-the-tiers station, the cave mouth of a building above). Whether an item is on
    the player picture comes from its own `player` / `layer`, never from this block.
    """
    node_by_key = {n["key"]: n for n in nodes}
    spot_by_key = {s["key"]: s for s in spots if s["key"]}
    found: list[dict[str, Any]] = []
    for n, raw in enumerate(r.tables(doc.get("tier_maps"), "'tier_maps'"), 1):
        where = f"tier map {n}"
        data = r.table(raw, where, TIER_MAP_KEYS)
        tier = r.text(data, "tier", where, 80, required=True)
        where = f"tier map {n} ({tier})" if tier else where
        if tier and tier not in tier_keys:
            r.fail(where, f"unknown tier '{tier}'")
        if tier and any(t["tier"] == tier for t in found):
            r.fail(where, f"tier '{tier}' has more than one [[tier_maps]] block")
        frame_raw = data.get("frame")
        frame: list[float] = []
        if (
            not isinstance(frame_raw, list)
            or len(frame_raw) != 4
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in frame_raw)
        ):
            r.fail(where, "'frame' must be [x_min, x_max, altitude_min, altitude_max]")
        else:
            frame = [float(v) for v in frame_raw]
            if frame[0] >= frame[1] or frame[2] >= frame[3]:
                r.fail(where, "'frame' must go from low to high")
        radius = r.number(data, "spot_radius", where, *TIER_SPOT_RADIUS, required=False)
        important = _keys(r, data.get("important"), where, "important")
        minor = _keys(r, data.get("minor"), where, "minor")
        dm_texts = _keys(r, data.get("dm_texts"), where, "dm_texts")
        if not important:
            r.fail(where, "'important' needs at least one place")
        if len(important) > IMPORTANT_LIMIT:
            r.fail(where, f"'important' holds at most {IMPORTANT_LIMIT} places")
        listed = important + minor
        for key in {k for k in listed if listed.count(k) > 1}:
            r.fail(where, f"'{key}' is listed more than once")

        def inside(node: dict[str, Any] | None, frame: list[float] = frame) -> bool:
            if node is None or len(frame) != 4:
                return False
            return frame[0] <= node["x"] <= frame[1] and frame[2] <= node["y"] <= frame[3]

        def of_tier(node: dict[str, Any] | None, tier: str = tier) -> bool:
            return node is not None and (node["tier"] == tier or inside(node))

        for key in listed:
            if key in node_by_key:
                if not of_tier(node_by_key[key]):
                    r.fail(where, f"'{key}' is neither on this tier nor inside its frame")
            elif key in spot_by_key:
                if not of_tier(node_by_key.get(spot_by_key[key]["parent"])):
                    r.fail(where, f"'{key}' is a spot of another tier")
            else:
                r.fail(where, f"'{key}' is not a node or a place spot of this map")
        for text in dm_texts:
            spot = next((s for s in spots if not s["key"] and s["text"] == text), None)
            if spot is None:
                r.fail(where, f"'dm_texts': {text!r} is not a text spot of this map")
            elif not of_tier(node_by_key.get(spot["parent"])):
                r.fail(where, f"'dm_texts': {text!r} is a spot of another tier")
        sequence: dict[str, Any] | None = None
        if "sequence" in data:
            seq_where = f"{where}, sequence"
            seq = r.table(data["sequence"], seq_where, SEQUENCE_KEYS)
            start = r.text(seq, "start", seq_where, 80, required=True)
            end = r.text(seq, "end", seq_where, 80, required=True)
            for key in (start, end):
                if key and key not in node_by_key:
                    r.fail(seq_where, f"'{key}' is not a node of this map")
            at_raw = seq.get("at", {})
            at: dict[str, float] = {}
            if not isinstance(at_raw, dict):
                r.fail(seq_where, "'at' must be a table of place = fraction")
            else:
                for key, value in at_raw.items():
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        r.fail(seq_where, f"'at.{key}' must be a number")
                    elif not 0 <= value <= 1:
                        r.fail(seq_where, f"'at.{key}' must be between 0 and 1")
                    else:
                        at[key] = float(value)
            seq_inside = _keys(r, seq.get("inside"), seq_where, "inside")
            for key in [*at, *seq_inside]:
                if key not in listed:
                    r.fail(seq_where, f"'{key}' is not listed in important or minor")
            sequence = {"start": start, "end": end, "at": at, "inside": seq_inside}
        fabric: dict[str, Any] | None = None
        if "fabric" in data:
            fabric = tier_fabric.read(r, data["fabric"], where, [*listed, *dm_texts])
        found.append(
            {
                "tier": tier,
                "view": r.choice(data, "view", where, TIER_VIEWS, "oblique"),
                "ratio": r.choice(data, "ratio", where, TIER_RATIOS, "16:9"),
                "frame": frame,
                "spot_radius": float(radius) if radius is not None else DEFAULT_SPOT_RADIUS,
                "important": important,
                "minor": minor,
                "dm_texts": dm_texts,
                "sequence": sequence,
                "fabric": fabric,
            }
        )
    return found


def referenced_places(document: MapDocument) -> list[tuple[str, str]]:
    """Every place key the file names, with where it is named."""
    data = document.data
    found: list[tuple[str, str]] = [(document.place, "place")]
    found += [(t["key"], f"tier {t['key']}") for t in data["tiers"]]
    found += [(n["key"], f"node {n['key']}") for n in data["nodes"]]
    for node in data["nodes"]:
        found += [(c, f"node {node['key']}, children") for c in node["children"]]
    found += [(s["key"], f"spot of {s['parent']}") for s in data.get("spots", []) if s["key"]]
    found += [(b["place"], f"beyond {b['text']}") for b in data.get("beyond", []) if b["place"]]
    journey = data.get("journey")
    if journey:
        found += [(journey["from"], "[journey] from"), (journey["to"], "[journey] to")]
        found += [(leg["place"], f"journey leg {leg['label']}") for leg in journey["legs"]]
    return [(key, where) for key, where in found if key]


def public_texts(data: dict[str, Any]) -> list[tuple[str, str]]:
    """Every text a player may read on this map, with where it is: (where, text)."""
    found: list[tuple[str, str]] = []
    if data.get("player_title"):
        found.append(("player_title", data["player_title"]))
    for tier in data.get("tiers", []):
        if tier.get("player"):
            found += [(f"tier {tier['key']}", tier.get("public_note", ""))]
    for node in data.get("nodes", []):
        if node.get("player"):
            where = f"node {node['key']}"
            found += [(where, node.get("public_label", "")), (where, node.get("public_note", ""))]
    for label in data.get("labels", []):
        if label.get("player"):
            found.append((f"label {label['text']}", label["text"]))
    for spot in data.get("spots", []):
        if spot.get("player"):
            where = f"spot {spot['key'] or spot['text']}"
            found += [
                (where, spot.get("text", "")),
                (where, spot.get("public_label", "")),
                (where, spot.get("public_note", "")),
            ]
    for item in data.get("beyond", []):
        if item.get("player"):
            where = f"beyond {item['text']}"
            found += [(where, item["text"]), (where, item.get("public_note", ""))]
    # The drawn fabric of a tier is generic and shown to everyone who opens the tier.
    for item in data.get("tier_maps", []):
        where = f"tier map {item['tier']}, fabric"
        found += [(where, text) for text in tier_fabric.texts(item.get("fabric"))]
    return [(where, text) for where, text in found if text]


def forbidden_words(db: Session) -> list[tuple[str, re.Pattern[str]]]:
    """NPC names (full name, and its first word when longer than 3 letters) and fixed words."""
    words: list[tuple[str, re.Pattern[str]]] = []
    names: set[str] = set()
    for name in db.scalars(select(Npc.name)).all():
        full = NAME_RE.sub("", name).strip()
        if not full:
            continue
        names.add(full)
        first = full.split()[0]
        if len(first) > 3:
            names.add(first)
    for name in sorted(names):
        words.append((name, re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")))
    for word in FORBIDDEN_PUBLIC:
        words.append((word, re.compile(re.escape(word), re.IGNORECASE)))
    return words


def _descendants(db: Session, root: Place) -> list[Place]:
    rows = db.scalars(select(Place)).all()
    children: dict[int | None, list[Place]] = {}
    for row in rows:
        children.setdefault(row.parent_id, []).append(row)
    found: list[Place] = []
    frontier = [root.id]
    seen = {root.id}
    while frontier:
        current = frontier.pop()
        for child in children.get(current, []):
            if child.id not in seen:
                seen.add(child.id)
                found.append(child)
                frontier.append(child.id)
    return found


def _is_inside(row: Place, ancestor: Place, by_id: dict[int, Place]) -> bool:
    seen: set[int] = set()
    current = by_id.get(row.parent_id) if row.parent_id else None
    while current is not None and current.id not in seen:
        if current.id == ancestor.id:
            return True
        seen.add(current.id)
        current = by_id.get(current.parent_id) if current.parent_id else None
    return False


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
    by_id = {row.id: row for row in db.scalars(select(Place)).all()}
    words = forbidden_words(db)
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
        for spot in document.data.get("spots", []):
            parent, row = rows.get(spot["parent"]), rows.get(spot["key"])
            if (
                spot["key"]
                and row is not None
                and parent is not None
                and not _is_inside(row, parent, by_id)
            ):
                problems.append(
                    f"{document.source}, spot {spot['key']}: not inside '{spot['parent']}'"
                )
        for where, text in public_texts(document.data):
            for word, pattern in words:
                if pattern.search(text):
                    problems.append(
                        f"{document.source}, {where}: the player text {text!r} holds "
                        f"{word!r} (no NPC name, nothing of the secret network)"
                    )
    if problems:
        raise MapFileError("\n".join(problems))

    lines: list[ImportLine] = []
    for document in documents:
        place = rows[document.place]
        row = db.scalar(select(PlaceMap).where(PlaceMap.place_id == place.id))
        data = document.data
        detail = (
            f"{len(data['nodes'])} places drawn, {len(data.get('spots', []))} in insets, "
            f"{len(data['links'])} links"
        )
        if row is None:
            db.add(
                PlaceMap(
                    place_id=place.id,
                    title=document.title,
                    data=data,
                    source_file=document.source,
                )
            )
            lines.append(ImportLine("created", f"map {document.place}", detail))
        else:
            same = (row.title, row.data, row.source_file) == (
                document.title,
                data,
                document.source,
            )
            row.title = document.title
            row.data = data
            row.source_file = document.source
            lines.append(
                ImportLine("unchanged" if same else "updated", f"map {document.place}", detail)
            )
        placed = (
            {t["key"] for t in data["tiers"]}
            | {n["key"] for n in data["nodes"]}
            | {s["key"] for s in data.get("spots", []) if s["key"]}
        )
        for child in _descendants(db, place):
            if child.key not in placed:
                lines.append(
                    ImportLine("warning", f"map {document.place}", f"not on the map: {child.key}")
                )
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines
