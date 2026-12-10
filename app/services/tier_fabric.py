"""The city fabric of one tier of a City Map: the anonymous city around the named places.

A `[[tier_maps]]` block of a map file may hold a `[tier_maps.fabric]` table (see `read`):
- `[[tier_maps.fabric.quarters]]`: a patch of generic fabric (housing, workshops, fields, forest,
  cave chambers...) with an optional DESCRIPTIVE label (« Tenement terraces »), never a name;
- `[[tier_maps.fabric.ways]]`: streets, stairs, alleys, bridges, the torrent, galleries;
- `[[tier_maps.fabric.features]]`: small generic things (well, ovoo, cistern, kiln, square);
- `[tier_maps.fabric.places]`: where each NAMED place of the tier sits in the painted picture
  (`"<place key or dm text>" = [u, v]`), so the named places are scattered across the city;
- `prompt`: what the painter is told about the fabric (`tier_maps._compose`).

The fabric is not drawn: it feeds the painter's prompt (the kinds of quarter and where they lie,
the staircase and the cables) and the marker positions of a picture painted with it. Every text
is checked like a player text at import (`map_import.public_texts`). `seed` is kept in the data
but no longer used.

Coordinates: `u` 0..100 from the left edge, `v` 0..100 from the top edge of the picture (north
left, the mountain at the top, or higher at the top in a cutaway).
"""

from typing import Any, Protocol

LABEL_LIMIT = 60
PROMPT_LIMIT = 1200
QUARTER_LIMIT = 60
WAY_LIMIT = 80
FEATURE_LIMIT = 120

FABRIC_KEYS = frozenset({"seed", "prompt", "quarters", "ways", "features", "places"})
QUARTER_KEYS = frozenset({"kind", "label", "u", "v", "w", "h", "angle", "density"})
WAY_KEYS = frozenset({"kind", "label", "points"})
FEATURE_KEYS = frozenset({"kind", "label", "u", "v"})

# Built kinds (rows of buildings): a tier with one of them is painted as a city.
BUILT_KINDS = (
    "housing",
    "workshops",
    "market",
    "warehouses",
    "yards",
    "hamlet",
    "cloister",
    "ruins",
)
QUARTER_KINDS = frozenset({*BUILT_KINDS, "fields", "forest", "pasture", "caves", "quarry"})
WAY_KINDS = frozenset(
    {"street", "alley", "stair", "bridge", "walkway", "torrent", "gallery", "path", "cable", "edge"}
)
FEATURE_KINDS = frozenset({"well", "ovoo", "cistern", "kiln", "square", "cave"})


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
