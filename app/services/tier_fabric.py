"""The drawn Street Plan of one tier of a City Map: anonymous urban fabric around the named places.

A `[[tier_maps]]` block of a map file may hold a `[tier_maps.fabric]` table (see `read`):
- `[[tier_maps.fabric.quarters]]`: a patch of generic fabric (housing, workshops, fields, forest,
  cave chambers...) with an optional DESCRIPTIVE label (« Tenement terraces »), never a name;
- `[[tier_maps.fabric.ways]]`: streets, stairs, alleys, bridges, the torrent, galleries;
- `[[tier_maps.fabric.features]]`: small generic things (well, ovoo, cistern, kiln, square);
- `[tier_maps.fabric.places]`: where each NAMED place of the tier sits in the plan
  (`"<place key or dm text>" = [u, v]`), so the named places are scattered across the fabric;
- `prompt`: what the painter is told about the fabric (`tier_maps._compose`).

Everything here is generic and public: every text is checked like a player text at import
(`map_import.public_texts`), and the fabric never depends on a hidden place: `build` clears room
only around the markers it is given (the ones the viewer may see). The buildings are generated,
not stored: a seeded generator fills each quarter, so the same file always draws the same city.

Coordinates: `u` 0..100 from the left edge, `v` 0..100 from the top edge of the plan (the same
frame as the tier's picture: north left, the mountain at the top, or higher at the top in a
cutaway). The SVG is 1000 units wide; its height follows the tier's `ratio`.
"""

import itertools
import math
import random
from dataclasses import dataclass, field
from typing import Any, Protocol

WIDTH = 1000.0
RATIO_HEIGHTS = {"1:1": 1000.0, "3:2": 666.7, "4:3": 750.0, "16:9": 562.5}
CLEARING = 17.0  # plan units kept free around a named place
LABEL_LIMIT = 60
PROMPT_LIMIT = 1200
QUARTER_LIMIT = 60
WAY_LIMIT = 80
FEATURE_LIMIT = 120

FABRIC_KEYS = frozenset({"seed", "prompt", "quarters", "ways", "features", "places"})
QUARTER_KEYS = frozenset({"kind", "label", "u", "v", "w", "h", "angle", "density"})
WAY_KEYS = frozenset({"kind", "label", "points"})
FEATURE_KEYS = frozenset({"kind", "label", "u", "v"})

# kind -> (shape, min width, max width, min depth, max depth, gap between buildings, gap between
# rows, default density, legend label). Shapes: block (buildings in rows), strip (field strips),
# tree, dot (pasture, scree), chamber (cave chambers).
QUARTER_KINDS: dict[str, tuple[str, float, float, float, float, float, float, float, str]] = {
    "housing": ("block", 7, 15, 7, 10, 1.4, 3.2, 0.93, "Housing"),
    "workshops": ("block", 10, 20, 8, 12, 1.8, 3.6, 0.88, "Workshops"),
    "market": ("block", 4, 8, 4, 6, 1.6, 4.0, 0.85, "Market stalls"),
    "warehouses": ("block", 16, 30, 10, 14, 2.4, 4.2, 0.85, "Warehouses and yards"),
    "yards": ("block", 20, 34, 13, 18, 4.0, 6.0, 0.9, "Caravan yards"),
    "hamlet": ("block", 6, 11, 6, 8, 7.0, 9.0, 0.5, "Hamlets and cabins"),
    "cloister": ("block", 9, 18, 8, 11, 2.2, 4.4, 0.8, "Lodgings and outbuildings"),
    "ruins": ("block", 8, 18, 7, 11, 5.0, 7.0, 0.55, "Old walls"),
    "fields": ("strip", 26, 60, 3.2, 4.6, 3.0, 2.2, 0.92, "Terraced fields"),
    "forest": ("tree", 0, 0, 0, 0, 9.0, 8.0, 0.8, "Forest"),
    "pasture": ("dot", 0, 0, 0, 0, 13.0, 11.0, 0.6, "Pasture and scree"),
    "caves": ("chamber", 6, 13, 4, 7, 5.0, 6.0, 0.8, "Cave chambers"),
    "quarry": ("strip", 14, 30, 2.6, 3.6, 2.0, 2.6, 0.85, "Quarry"),
}
BUILT_KINDS = tuple(k for k, v in QUARTER_KINDS.items() if v[0] == "block")
WAY_KINDS = {
    "street": "Street",
    "alley": "Alley",
    "stair": "Stairway",
    "bridge": "Bridge",
    "walkway": "Rope walkway",
    "torrent": "Torrent",
    "gallery": "Gallery",
    "path": "Path",
    "cable": "Cage-lift cables",
    "edge": "Terrace wall or cliff edge",
}
FEATURE_KINDS = {
    "well": "Well or fountain",
    "ovoo": "Small ovoo (cairn)",
    "cistern": "Cistern",
    "kiln": "Kiln or furnace",
    "square": "Small square",
    "cave": "Cave mouth",
}


class _Reader(Protocol):
    def fail(self, where: str, message: str) -> None: ...

    def table(self, value: object, where: str, allowed: frozenset[str]) -> dict[str, Any]: ...

    def tables(self, value: object, where: str) -> list[Any]: ...

    def text(
        self, data: dict[str, Any], key: str, where: str, limit: int, *, required: bool = False
    ) -> str: ...

    def number(
        self,
        data: dict[str, Any],
        key: str,
        where: str,
        low: float,
        high: float,
        *,
        required: bool = True,
    ) -> float | None: ...


def _pair(r: _Reader, value: object, where: str, what: str) -> list[float] | None:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value)
        or not all(0 <= v <= 100 for v in value)
    ):
        r.fail(where, f"{what} must be [u, v], each between 0 and 100")
        return None
    return [float(value[0]), float(value[1])]


def read(r: _Reader, raw: object, where: str, listed: list[str]) -> dict[str, Any]:
    """Check `[tier_maps.fabric]` and return it as stored. `listed` = the keys and DM texts of
    the tier map (`important`, `minor`, `dm_texts`): only those may be placed."""
    where = f"{where}, fabric"
    data = r.table(raw, where, FABRIC_KEYS)
    seed = r.number(data, "seed", where, 0, 100000, required=False)
    quarters: list[dict[str, Any]] = []
    raw_quarters = r.tables(data.get("quarters"), f"{where}, 'quarters'")
    if len(raw_quarters) > QUARTER_LIMIT:
        r.fail(where, f"at most {QUARTER_LIMIT} quarters")
    for n, item in enumerate(raw_quarters, 1):
        q_where = f"{where}, quarter {n}"
        q = r.table(item, q_where, QUARTER_KEYS)
        kind = q.get("kind", "housing")
        if kind not in QUARTER_KINDS:
            r.fail(q_where, f"'kind' must be one of {sorted(QUARTER_KINDS)}")
            kind = "housing"
        u = r.number(q, "u", q_where, 0, 100)
        v = r.number(q, "v", q_where, 0, 100)
        w = r.number(q, "w", q_where, 1, 100)
        h = r.number(q, "h", q_where, 1, 100)
        angle = r.number(q, "angle", q_where, -45, 45, required=False)
        density = r.number(q, "density", q_where, 0.05, 1, required=False)
        quarters.append(
            {
                "kind": kind,
                "label": r.text(q, "label", q_where, LABEL_LIMIT),
                "u": float(u or 0),
                "v": float(v or 0),
                "w": float(w or 1),
                "h": float(h or 1),
                "angle": float(angle or 0),
                "density": float(density) if density is not None else None,
            }
        )
    ways: list[dict[str, Any]] = []
    raw_ways = r.tables(data.get("ways"), f"{where}, 'ways'")
    if len(raw_ways) > WAY_LIMIT:
        r.fail(where, f"at most {WAY_LIMIT} ways")
    for n, item in enumerate(raw_ways, 1):
        w_where = f"{where}, way {n}"
        way = r.table(item, w_where, WAY_KEYS)
        kind = way.get("kind", "street")
        if kind not in WAY_KINDS:
            r.fail(w_where, f"'kind' must be one of {sorted(WAY_KINDS)}")
            kind = "street"
        points_raw = way.get("points")
        points: list[list[float]] = []
        if not isinstance(points_raw, list) or len(points_raw) < 2:
            r.fail(w_where, "'points' must be a list of at least two [u, v] points")
        else:
            for point in points_raw:
                pair = _pair(r, point, w_where, "a point")
                if pair is not None:
                    points.append(pair)
        ways.append(
            {"kind": kind, "label": r.text(way, "label", w_where, LABEL_LIMIT), "points": points}
        )
    features: list[dict[str, Any]] = []
    raw_features = r.tables(data.get("features"), f"{where}, 'features'")
    if len(raw_features) > FEATURE_LIMIT:
        r.fail(where, f"at most {FEATURE_LIMIT} features")
    for n, item in enumerate(raw_features, 1):
        f_where = f"{where}, feature {n}"
        feature = r.table(item, f_where, FEATURE_KEYS)
        kind = feature.get("kind", "well")
        if kind not in FEATURE_KINDS:
            r.fail(f_where, f"'kind' must be one of {sorted(FEATURE_KINDS)}")
            kind = "well"
        u = r.number(feature, "u", f_where, 0, 100)
        v = r.number(feature, "v", f_where, 0, 100)
        features.append(
            {
                "kind": kind,
                "label": r.text(feature, "label", f_where, LABEL_LIMIT),
                "u": float(u or 0),
                "v": float(v or 0),
            }
        )
    places: dict[str, list[float]] = {}
    places_raw = data.get("places", {})
    if not isinstance(places_raw, dict):
        r.fail(where, "'places' must be a table of place key = [u, v]")
    else:
        for key, value in places_raw.items():
            if key not in listed:
                r.fail(where, f"'places': '{key}' is not listed in important, minor or dm_texts")
                continue
            pair = _pair(r, value, where, f"'places.{key}'")
            if pair is not None:
                places[key] = pair
    return {
        "seed": int(seed or 0),
        "prompt": r.text(data, "prompt", where, PROMPT_LIMIT),
        "quarters": quarters,
        "ways": ways,
        "features": features,
        "places": places,
    }


def texts(fabric: dict[str, Any] | None) -> list[str]:
    """Every text of a fabric: all of them are public (checked at import, sent to the painter)."""
    if not fabric:
        return []
    found = [fabric.get("prompt", "")]
    for name in ("quarters", "ways", "features"):
        found += [item.get("label", "") for item in fabric.get(name, [])]
    return [text for text in found if text]


# --- drawing --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class QuarterView:
    kind: str
    label: str
    path: str  # every building / strip / tree / chamber of the quarter, one SVG path
    count: int
    x: float  # label anchor (centre of the quarter)
    y: float


@dataclass(frozen=True)
class WayView:
    kind: str
    label: str
    points: str
    x: float
    y: float


@dataclass(frozen=True)
class FeatureView:
    kind: str
    label: str
    x: float
    y: float


@dataclass
class FabricView:
    width: float
    height: float
    quarters: list[QuarterView] = field(default_factory=list)
    ways: list[WayView] = field(default_factory=list)
    features: list[FeatureView] = field(default_factory=list)
    legend: list[tuple[str, str, str]] = field(default_factory=list)  # (group, kind, label)
    buildings: int = 0


def height_of(ratio: str) -> float:
    return RATIO_HEIGHTS.get(ratio, RATIO_HEIGHTS["16:9"])


def _n(value: float) -> str:
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _segment_distance(
    px: float, py: float, a: tuple[float, float], b: tuple[float, float]
) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


class _Mask:
    """Where nothing is built: around the named places shown, the features and along the ways."""

    def __init__(
        self,
        clearings: list[tuple[float, float, float]],
        lines: list[tuple[tuple[float, float], tuple[float, float], float]],
    ) -> None:
        self.clearings = clearings
        self.lines = lines

    def free(self, x: float, y: float, reach: float) -> bool:
        for cx, cy, radius in self.clearings:
            if math.hypot(x - cx, y - cy) < radius + reach:
                return False
        return all(_segment_distance(x, y, a, b) >= gap + reach for a, b, gap in self.lines)


def _quarter_path(
    quarter: dict[str, Any], height: float, mask: _Mask, rng: random.Random
) -> tuple[str, int]:
    shape, w_min, w_max, d_min, d_max, gap, lane, default_density, _ = QUARTER_KINDS[
        quarter["kind"]
    ]
    density = quarter.get("density") or default_density
    qw = quarter["w"] / 100 * WIDTH
    qh = quarter["h"] / 100 * height
    cx = quarter["u"] / 100 * WIDTH + qw / 2
    cy = quarter["v"] / 100 * height + qh / 2
    angle = math.radians(quarter.get("angle") or 0)
    cos, sin = math.cos(angle), math.sin(angle)

    # Rows are never ruler-straight: a slow wave bends them like streets that follow the ground.
    wave = 2.6 if shape == "block" else (1.2 if shape == "strip" else 0.0)
    period = rng.uniform(70, 120)
    phase = rng.uniform(0, math.tau)

    def world(lx: float, ly: float) -> tuple[float, float]:
        ly += wave * math.sin(lx / period * math.tau + phase)
        return cx + lx * cos - ly * sin, cy + lx * sin + ly * cos

    def inside(lx: float, ly: float) -> bool:
        # A rounded, slightly ragged outline instead of a hard rectangle.
        edge = (abs(lx) / (qw / 2)) ** 6 + (abs(ly) / (qh / 2)) ** 6
        return edge <= 0.9 + rng.random() * 0.5

    parts: list[str] = []
    count = 0
    y = -qh / 2
    while y < qh / 2:
        depth = rng.uniform(d_min, d_max) if shape in ("block", "strip", "chamber") else lane
        x = -qw / 2 + rng.uniform(0, gap + 2)
        while x < qw / 2:
            width = rng.uniform(w_min, w_max) if w_max else gap
            mx, my = x + width / 2, y + depth / 2
            wx, wy = world(mx, my)
            reach = {"block": max(width, depth) / 2, "chamber": width / 2}.get(shape, 2.0)
            keep = (
                rng.random() < density
                and inside(mx, my)
                and 0 < wx < WIDTH
                and 0 < wy < height
                and mask.free(wx, wy, reach)
            )
            if keep:
                count += 1
                if shape in ("block", "strip"):
                    d = depth * (rng.uniform(0.7, 1.0) if shape == "block" else 1.0)
                    corners = [world(x, y), world(x + width, y), world(x + width, y + d)]
                    corners.append(world(x, y + d))
                    parts.append("M" + "L".join(f"{_n(px)},{_n(py)}" for px, py in corners) + "Z")
                elif shape == "chamber":
                    rx, ry = width / 2, depth / 2
                    parts.append(
                        f"M{_n(wx - rx)},{_n(wy)}a{_n(rx)},{_n(ry)} 0 1,0 {_n(2 * rx)},0"
                        f"a{_n(rx)},{_n(ry)} 0 1,0 {_n(-2 * rx)},0Z"
                    )
                elif shape == "tree":
                    jx, jy = wx + rng.uniform(-3, 3), wy + rng.uniform(-3, 3)
                    parts.append(f"M{_n(jx)},{_n(jy - 4)}l2.6,6h-5.2Z")
                else:
                    jx, jy = wx + rng.uniform(-4, 4), wy + rng.uniform(-4, 4)
                    parts.append(f"M{_n(jx)},{_n(jy)}h1.6v1.6h-1.6Z")
            # Now and then a wider gap: an alley between two houses.
            x += width + (gap if rng.random() > 0.12 else gap + lane)
        y += depth + lane
    return "".join(parts), count


def _label_spot(
    quarter: dict[str, Any], height: float, clearings: list[tuple[float, float, float]]
) -> tuple[float, float]:
    """Where a quarter's label is written: the spot of the quarter farthest from the named
    places and features (a label is wide, so a horizontal distance counts for a third)."""
    best = (0.0, 0.0)
    best_score = -1.0
    for fy in (0.5, 0.25, 0.75):
        for fx in (0.5, 0.3, 0.7):
            x = (quarter["u"] + quarter["w"] * fx) / 100 * WIDTH
            y = (quarter["v"] + quarter["h"] * fy) / 100 * height
            score = min(
                (math.hypot((x - cx) / 3, y - cy) for cx, cy, _ in clearings), default=1000.0
            )
            if score > best_score + 0.01:
                best, best_score = (x, y), score
    return round(min(max(best[0], 60), WIDTH - 60), 1), round(best[1], 1)


def build(
    fabric: dict[str, Any] | None,
    ratio: str,
    clear: list[tuple[float, float]],
) -> FabricView | None:
    """The drawn fabric of a tier. `clear` = (x, y) in 0..1 of the named places the viewer sees:
    room is kept around those only, so a hidden place leaves no trace in the fabric."""
    if not fabric:
        return None
    height = height_of(ratio)
    view = FabricView(width=WIDTH, height=height)
    clearings = [(x * WIDTH, y * height, CLEARING) for x, y in clear]
    lines: list[tuple[tuple[float, float], tuple[float, float], float]] = []
    for way in fabric.get("ways", []):
        points = [(p[0] / 100 * WIDTH, p[1] / 100 * height) for p in way["points"]]
        gap = 1.2 if way["kind"] in ("alley", "path", "walkway") else 3.0
        if way["kind"] == "torrent":
            gap = 5.0
        if way["kind"] in ("cable", "edge"):
            gap = 0.0
        if gap:
            lines += [(a, b, gap) for a, b in itertools.pairwise(points)]
        middle = points[len(points) // 2] if points else (0.0, 0.0)
        view.ways.append(
            WayView(
                kind=way["kind"],
                label=way.get("label", ""),
                points=" ".join(f"{_n(x)},{_n(y)}" for x, y in points),
                x=round(middle[0], 1),
                y=round(middle[1], 1),
            )
        )
    for feature in fabric.get("features", []):
        x, y = feature["u"] / 100 * WIDTH, feature["v"] / 100 * height
        clearings.append((x, y, 13.0 if feature["kind"] == "square" else 6.0))
        view.features.append(
            FeatureView(feature["kind"], feature.get("label", ""), round(x, 1), round(y, 1))
        )
    mask = _Mask(clearings, lines)
    for index, quarter in enumerate(fabric.get("quarters", [])):
        rng = random.Random(int(fabric.get("seed", 0)) * 1000 + index)  # noqa: S311 (drawing)
        path, count = _quarter_path(quarter, height, mask, rng)
        if quarter["kind"] in BUILT_KINDS:
            view.buildings += count
        lx, ly = _label_spot(quarter, height, clearings)
        view.quarters.append(
            QuarterView(
                kind=quarter["kind"],
                label=quarter.get("label", ""),
                path=path,
                count=count,
                x=lx,
                y=ly,
            )
        )
    seen: set[tuple[str, str]] = set()
    for group, items, labels in (
        ("quarter", view.quarters, {k: v[8] for k, v in QUARTER_KINDS.items()}),
        ("way", view.ways, WAY_KINDS),
        ("feature", view.features, FEATURE_KINDS),
    ):
        for item in items:
            if (group, item.kind) not in seen:
                seen.add((group, item.kind))
                view.legend.append((group, item.kind, labels[item.kind]))
    return view
