"""City maps (DM only): the schematic map of a place, drawn as inline SVG from `place_maps.data`.

The data comes from `source/maps/*.toml` through `map_import.import_maps`. The drawing is an
elevation: `x` 0..1000 left to right, `y` = altitude in metres. Nothing is read from
`gm_notes`: a hover shows the place's name, its stored `location` line, the names of the
people placed there (NPCs whose place it is, people holding a position there) and the map's own
note. The « secret » layer (nodes, links, labels) is left out unless `secrets=True`.
"""

import math
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Npc, Place, PlaceMap, Position
from app.services.structures import KIND_LABELS

WIDTH = 1400
HEIGHT = 830
PLOT_LEFT = 150
PLOT_RIGHT = 1100
PLOT_TOP = 50
PLOT_BOTTOM = 790
TIER_LABEL_X = 1125
MIN_BAND = 16
NODE_RADIUS = 6
LABEL_GAP = 10
ZIGZAG_STEP = 15
ZIGZAG_WIDTH = 7
SUGGESTED = "Position not stated in the lore"
ACROSS_KEY = "across"
ACROSS_NAME = "Across the Tiers"
LINK_LABELS = {
    "ladder": "Stairway (the Ladder)",
    "cable": "Cable of the cages",
    "ramp": "Mule or guarded ramp",
    "bridge": "Stone bridge",
    "walkway": "Rope walkway",
    "gallery": "Underground gallery",
    "path": "Path",
    "road": "Road",
}
RING_SIZE = 280


def place_href(key: str) -> str:
    return f"/mj/lieux/{key}"


def thousands(value: float) -> str:
    return f"{round(value):,}"


def altitude_label(band: list[float]) -> str:
    low, high = band
    if low == high:
        return f"{thousands(low)} m"
    return f"{thousands(low)} to {thousands(high)} m"


def count_label(count: int) -> str:
    return "1 place" if count == 1 else f"{count} places"


@dataclass(frozen=True)
class ChildView:
    key: str
    name: str
    href: str
    location: str
    people: tuple[str, ...]


@dataclass
class NodeView:
    key: str
    name: str
    label: str
    href: str
    kind_label: str
    location: str
    people: tuple[str, ...]
    note: str
    stated: bool
    secret: bool
    tier: str
    x: float
    y: float
    label_x: float
    label_y: float
    anchor: str
    tooltip: str
    layout: str
    children: list[ChildView] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    nested: list["NodeView"] = field(default_factory=list)
    rings: list["RingView"] = field(default_factory=list)
    centre: ChildView | None = None
    parent_key: str = ""


@dataclass(frozen=True)
class RingView:
    child: ChildView
    radius: float
    text_y: float


@dataclass(frozen=True)
class LinkView:
    kind: str
    kind_label: str
    d: str
    stated: bool
    dashed: bool
    secret: bool
    tooltip: str


@dataclass(frozen=True)
class TextView:
    text: str
    x: float
    y: float
    secret: bool
    tier: str = ""


@dataclass(frozen=True)
class TierView:
    key: str
    name: str
    href: str
    altitude: str
    interior: bool
    top: float
    height: float
    left: float
    width: float
    label_y: float
    odd: bool


@dataclass(frozen=True)
class TickView:
    y: float
    label: str


@dataclass
class PanelView:
    key: str
    name: str
    href: str
    altitude: str
    count: int
    nodes: list[NodeView]

    @property
    def count_label(self) -> str:
        return count_label(self.count)


@dataclass(frozen=True)
class LegView:
    label: str
    days_label: str
    note: str
    href: str
    place_name: str
    x: float
    width: float
    mid: float
    text_x: float = 0
    anchor: str = "middle"


@dataclass(frozen=True)
class JourneyView:
    start_name: str
    start_href: str
    end_name: str
    end_href: str
    summary: str
    total_label: str
    legs: list[LegView]
    stops: list[float]


@dataclass
class CityMap:
    place: Place
    title: str
    crumbs: list[tuple[str, str]]
    width: int
    height: int
    outline: str
    tiers: list[TierView]
    ticks: list[TickView]
    nodes: list[NodeView]
    links: list[LinkView]
    texts: list[TextView]
    panels: list[PanelView]
    journey: JourneyView | None
    legend_links: list[tuple[str, str]]
    has_suggested: bool
    has_secrets: bool
    secrets: bool
    summary: str
    plot_left: int = PLOT_LEFT
    plot_right: int = PLOT_RIGHT
    plot_top: int = PLOT_TOP
    plot_bottom: int = PLOT_BOTTOM
    ring_size: int = RING_SIZE


def get_map(db: Session, place: Place) -> PlaceMap | None:
    return db.scalar(select(PlaceMap).where(PlaceMap.place_id == place.id))


def has_map(db: Session, place: Place) -> bool:
    """True when the place has a City Map (for the « City Map » link of the DM place page)."""
    return db.scalar(select(PlaceMap.id).where(PlaceMap.place_id == place.id)) is not None


def _people(db: Session, place_ids: set[int]) -> dict[int, tuple[str, ...]]:
    """Names of the people placed at each place: NPCs of the place, holders of a position there."""
    found: dict[int, set[str]] = {}
    if not place_ids:
        return {}
    for npc in db.scalars(select(Npc).where(Npc.place_id.in_(place_ids))).all():
        found.setdefault(npc.place_id or 0, set()).add(npc.name)
    rows = db.execute(
        select(Position.place_id, Position.site_id, Npc.name)
        .join(Npc, Npc.id == Position.npc_id)
        .where(or_(Position.place_id.in_(place_ids), Position.site_id.in_(place_ids)))
    ).all()
    for place_id, site_id, name in rows:
        for target in (place_id, site_id):
            if target in place_ids:
                found.setdefault(target, set()).add(name)
    return {key: tuple(sorted(names, key=str.casefold)) for key, names in found.items()}


def _tooltip(name: str, location: str, people: tuple[str, ...], stated: bool, note: str) -> str:
    parts = [f"{name}."]
    if location:
        parts.append(f"Where: {location}.")
    if people:
        parts.append(f"People: {', '.join(people)}.")
    if not stated:
        parts.append(f"{SUGGESTED}.")
    if note:
        parts.append(f"Map note: {note}")
    return " ".join(parts)


def _zigzag(x1: float, y1: float, x2: float, y2: float) -> str:
    length = math.hypot(x2 - x1, y2 - y1)
    if length < 1:
        return f"M{x1:.1f} {y1:.1f}"
    steps = max(2, int(length // ZIGZAG_STEP))
    nx, ny = -(y2 - y1) / length, (x2 - x1) / length
    points = [f"M{x1:.1f} {y1:.1f}"]
    for i in range(1, steps):
        t = i / steps
        side = ZIGZAG_WIDTH if i % 2 else -ZIGZAG_WIDTH
        points.append(f"L{x1 + (x2 - x1) * t + nx * side:.1f} {y1 + (y2 - y1) * t + ny * side:.1f}")
    points.append(f"L{x2:.1f} {y2:.1f}")
    return " ".join(points)


class _Frame:
    def __init__(self, low: float, high: float) -> None:
        self.low = low
        self.high = high

    def x(self, value: float) -> float:
        return round(PLOT_LEFT + value / 1000 * (PLOT_RIGHT - PLOT_LEFT), 1)

    def y(self, altitude: float) -> float:
        span = (self.high - self.low) or 1
        return round(PLOT_BOTTOM - (altitude - self.low) / span * (PLOT_BOTTOM - PLOT_TOP), 1)


def _label_position(x: float, y: float, side: str) -> tuple[float, float, str]:
    if side == "left":
        return x - LABEL_GAP, y + 4, "end"
    if side == "above":
        return x, y - LABEL_GAP - 2, "middle"
    if side == "below":
        return x, y + LABEL_GAP + 10, "middle"
    return x + LABEL_GAP, y + 4, "start"


def _crumbs(db: Session, place: Place) -> list[tuple[str, str]]:
    chain: list[Place] = []
    current: Place | None = place
    seen: set[int] = set()
    while current is not None and current.id not in seen:
        seen.add(current.id)
        chain.append(current)
        current = db.get(Place, current.parent_id) if current.parent_id else None
    crumbs = [("Home", "/mj")]
    crumbs += [(row.name, place_href(row.key)) for row in reversed(chain)]
    crumbs.append(("City Map", ""))
    return crumbs


def build_map(db: Session, place: Place, *, secrets: bool = False) -> CityMap | None:
    row = get_map(db, place)
    if row is None:
        return None
    data: dict[str, Any] = row.data or {}
    low, high = (data.get("altitude") or [0, 1])[:2]
    frame = _Frame(float(low), float(high))

    def visible(item: dict[str, Any]) -> bool:
        return secrets or item.get("layer", "") != "secret"

    has_secrets = any(
        item.get("layer") == "secret"
        for group in ("nodes", "links", "labels")
        for item in data.get(group, [])
    )
    node_data = [n for n in data.get("nodes", []) if visible(n)]
    tier_data = sorted(data.get("tiers", []), key=lambda t: t.get("order", 0))
    keys = {n["key"] for n in node_data} | {t["key"] for t in tier_data}
    journey_data = data.get("journey") or None
    if journey_data:
        keys |= {journey_data.get("from", ""), journey_data.get("to", "")}
        keys |= {leg.get("place", "") for leg in journey_data.get("legs", [])}
    places = {p.key: p for p in db.scalars(select(Place).where(Place.key.in_(keys))).all()}
    hidden_keys = {n["key"] for n in data.get("nodes", []) if not visible(n)}

    node_rows = [n for n in node_data if n["key"] in places]
    node_ids = {places[n["key"]].id for n in node_rows}
    children_rows: dict[int, list[Place]] = {}
    if node_ids:
        for child in db.scalars(
            select(Place).where(Place.parent_id.in_(node_ids)).order_by(Place.position, Place.name)
        ).all():
            children_rows.setdefault(child.parent_id or 0, []).append(child)
    all_ids = node_ids | {c.id for rows in children_rows.values() for c in rows}
    people = _people(db, all_ids)
    node_keys = {n["key"] for n in node_rows}

    def child_view(child: Place) -> ChildView:
        return ChildView(
            child.key, child.name, place_href(child.key), child.location, people.get(child.id, ())
        )

    texts_by_parent: dict[str, list[str]] = {}
    texts: list[TextView] = []
    for label in data.get("labels", []):
        if not visible(label):
            continue
        if label.get("parent"):
            texts_by_parent.setdefault(label["parent"], []).append(label["text"])
        elif label.get("x") is not None and label.get("y") is not None:
            texts.append(
                TextView(
                    label["text"],
                    frame.x(label["x"]),
                    frame.y(label["y"]),
                    label.get("layer") == "secret",
                    label.get("tier", ""),
                )
            )

    nodes: list[NodeView] = []
    by_key: dict[str, NodeView] = {}
    for item in node_rows:
        row_place = places[item["key"]]
        x, y = frame.x(item["x"]), frame.y(item["y"])
        label_x, label_y, anchor = _label_position(x, y, item.get("side", "right"))
        names = people.get(row_place.id, ())
        node = NodeView(
            key=row_place.key,
            name=row_place.name,
            label=item.get("label") or row_place.name,
            href=place_href(row_place.key),
            kind_label=KIND_LABELS.get(row_place.kind, row_place.kind),
            location=row_place.location,
            people=names,
            note=item.get("note", ""),
            stated=bool(item.get("stated", True)),
            secret=item.get("layer") == "secret",
            tier=item.get("tier", ""),
            x=x,
            y=y,
            label_x=label_x,
            label_y=label_y,
            anchor=anchor,
            tooltip=_tooltip(
                row_place.name,
                row_place.location,
                names,
                bool(item.get("stated", True)),
                item.get("note", ""),
            ),
            layout=item.get("layout", ""),
            texts=texts_by_parent.get(row_place.key, []),
        )
        ordered = {key: i for i, key in enumerate(item.get("children", []))}
        kids = [
            c
            for c in children_rows.get(row_place.id, [])
            if c.key not in node_keys and c.key not in hidden_keys
        ]
        kids.sort(key=lambda c: (ordered.get(c.key, len(ordered)), c.position, c.name))
        node.children = [child_view(c) for c in kids]
        if node.layout == "rings" and node.children:
            rings = node.children[:-1] if len(node.children) > 1 else node.children
            node.centre = node.children[-1] if len(node.children) > 1 else None
            outer = RING_SIZE / 2 - 8
            step = (outer - 34) / max(1, len(rings))
            node.rings = [
                RingView(
                    child,
                    round(outer - i * step, 1),
                    round(RING_SIZE / 2 - (outer - i * step) + 16, 1),
                )
                for i, child in enumerate(rings)
            ]
        parent = db.get(Place, row_place.parent_id) if row_place.parent_id else None
        node.parent_key = parent.key if parent is not None else ""
        nodes.append(node)
        by_key[node.key] = node

    links: list[LinkView] = []
    kinds_used: list[str] = []
    for item in data.get("links", []):
        if not visible(item):
            continue
        start, end = by_key.get(item["from"]), by_key.get(item["to"])
        if start is None or end is None:
            continue
        kind = item.get("kind", "path")
        if kind == "ladder":
            d = _zigzag(start.x, start.y, end.x, end.y)
        else:
            d = f"M{start.x:.1f} {start.y:.1f} L{end.x:.1f} {end.y:.1f}"
        tip = f"{LINK_LABELS.get(kind, kind)}: {start.name} to {end.name}."
        if not item.get("stated", True):
            tip += f" {SUGGESTED}."
        if item.get("note"):
            tip += f" {item['note']}"
        links.append(
            LinkView(
                kind=kind,
                kind_label=LINK_LABELS.get(kind, kind),
                d=d,
                stated=bool(item.get("stated", True)),
                dashed=bool(item.get("dashed", False)),
                secret=item.get("layer") == "secret",
                tooltip=tip,
            )
        )
        if kind not in kinds_used:
            kinds_used.append(kind)

    tiers: list[TierView] = []
    for n, item in enumerate(tier_data):
        band = item.get("altitude") or [low, low]
        top, bottom = frame.y(band[1]), frame.y(band[0])
        if bottom - top < MIN_BAND:
            middle = (top + bottom) / 2
            top, bottom = middle - MIN_BAND / 2, middle + MIN_BAND / 2
        left, width = PLOT_LEFT, PLOT_RIGHT - PLOT_LEFT
        interior = bool(item.get("interior", False))
        if interior:
            xs = [node.x for node in nodes if node.tier == item["key"]]
            xs += [t.x for t in texts if t.tier == item["key"]]
            if xs:
                left = max(PLOT_LEFT - 40, min(xs) - 70)
                width = min(PLOT_RIGHT, max(xs) + 90) - left
        tier_place = places.get(item["key"])
        tiers.append(
            TierView(
                key=item["key"],
                name=item.get("name") or (tier_place.name if tier_place else item["key"]),
                href=place_href(item["key"]) if tier_place else "",
                altitude=altitude_label(band),
                interior=interior,
                top=round(top, 1),
                height=round(bottom - top, 1),
                left=round(left, 1),
                width=round(width, 1),
                label_y=round((top + bottom) / 2, 1),
                odd=n % 2 == 1,
            )
        )

    ticks = [TickView(frame.y(low), f"{thousands(low)} m")]
    step_alt = 500
    value = math.ceil(low / step_alt) * step_alt
    while value < high:
        if value - low >= 150 and high - value >= 150:
            ticks.append(TickView(frame.y(value), f"{thousands(value)} m"))
        value += step_alt
    ticks.append(TickView(frame.y(high), f"{thousands(high)} m"))

    outline = " ".join(f"{frame.x(px)},{frame.y(py)}" for px, py in data.get("outline", []))

    panels = _panels(nodes, tiers)
    journey = _journey(journey_data, places) if journey_data else None
    return CityMap(
        place=place,
        title=row.title or f"City Map of {place.name}",
        crumbs=_crumbs(db, place),
        width=WIDTH,
        height=HEIGHT,
        outline=outline,
        tiers=tiers,
        ticks=ticks,
        nodes=nodes,
        links=links,
        texts=texts,
        panels=panels,
        journey=journey,
        legend_links=[(kind, LINK_LABELS.get(kind, kind)) for kind in kinds_used],
        has_suggested=any(not n.stated for n in nodes) or any(not link.stated for link in links),
        has_secrets=has_secrets,
        secrets=secrets,
        summary=(
            f"Elevation of {place.name}: {len(tiers)} tiers from {thousands(low)} m to "
            f"{thousands(high)} m, {len(nodes)} places. The same places are listed by tier below."
        ),
    )


def _panels(nodes: list[NodeView], tiers: list[TierView]) -> list[PanelView]:
    groups: list[tuple[str, str, str, str]] = [(ACROSS_KEY, ACROSS_NAME, "", "")]
    groups += [(t.key, t.name, t.href, t.altitude) for t in tiers]
    panels: list[PanelView] = []
    for key, name, href, altitude in groups:
        tier_key = "" if key == ACROSS_KEY else key
        members = [n for n in nodes if n.tier == tier_key]
        if not members:
            continue
        inside = {n.key for n in members}
        for node in members:
            node.nested = []
        top: list[NodeView] = []
        for node in sorted(members, key=lambda n: (n.x, -n.y)):
            if node.parent_key in inside:
                next(m for m in members if m.key == node.parent_key).nested.append(node)
            else:
                top.append(node)
        count = sum(1 + len(n.children) for n in members)
        panels.append(PanelView(key, name, href, altitude, count, top))
    return panels


def _journey(data: dict[str, Any], places: dict[str, Place]) -> JourneyView | None:
    legs_data = data.get("legs", [])
    total = sum(float(leg.get("days", 0)) for leg in legs_data) or 1
    left, width = 40.0, 920.0
    legs: list[LegView] = []
    stops = [left]
    cursor = left
    for n, leg in enumerate(legs_data):
        days = float(leg.get("days", 0))
        span = width * days / total
        place = places.get(leg.get("place", ""))
        legs.append(
            LegView(
                label=leg.get("label", ""),
                days_label=_days(days),
                note=leg.get("note", ""),
                href=place_href(place.key) if place else "",
                place_name=place.name if place else "",
                x=round(cursor, 1),
                width=round(span, 1),
                mid=round(cursor + span / 2, 1),
                text_x=round(
                    cursor
                    if n == 0
                    else cursor + span
                    if n == len(legs_data) - 1
                    else cursor + span / 2,
                    1,
                ),
                anchor="start" if n == 0 else "end" if n == len(legs_data) - 1 else "middle",
            )
        )
        cursor += span
        stops.append(round(cursor, 1))
    start, end = places.get(data.get("from", "")), places.get(data.get("to", ""))
    return JourneyView(
        start_name=start.name if start else data.get("from", ""),
        start_href=place_href(start.key) if start else "",
        end_name=end.name if end else data.get("to", ""),
        end_href=place_href(end.key) if end else "",
        summary=data.get("summary", ""),
        total_label=_days(sum(float(leg.get("days", 0)) for leg in legs_data)),
        legs=legs,
        stops=stops,
    )


def _days(days: float) -> str:
    whole = int(days) if float(days).is_integer() else days
    return "1 day on foot" if whole == 1 else f"{whole} days on foot"
