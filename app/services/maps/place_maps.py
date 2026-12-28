"""City maps: the schematic map of a place, drawn as inline SVG from `place_maps.data`.

The data comes from `source/maps/*.toml` through `map_import.import_maps`. The main drawing is
an elevation: `x` 0..1000 left to right, `y` = altitude in metres. A node with a layout
(`plan`, `elevation`, `rings`, `sequence`) gets an inset of its sub-locations (`spots`).

Two versions, ONE builder (`build_map(db, place, viewer=, secrets=)`):
- the DM map: everything, the « secret » layer only with `secrets=True`. A hover shows the
  place's name, its stored `location` line, the people placed there, « Position not stated in
  the lore », « Why here: <basis> » for an invented position and the map's own note. Nothing is
  read from `gm_notes`.
- the PLAYER map (`viewer.dm` false; the DM previews it with `?vue=joueur`): an ALLOW-LIST, only
  the items with `player = true` and never the secret layer; labels are `public_label` or the
  label / place name, a hover is the label and `public_note`, nothing else (no people, no note,
  no basis, no location, no « not stated »). Links go to `/joueur/lieux/<key>` only for places
  `_World.place_reachable` allows; DB children are never listed.
The map reaches players only once the DM gave it (`visibility = joueurs`, `set_visibility`).
"""

import math
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import MAP_VISIBILITIES, Npc, Place, PlaceMap, Position, utcnow
from app.services.here import present
from app.services.places.structures import KIND_LABELS, Viewer, _World

if TYPE_CHECKING:
    from app.worldanvil.linking import RenderContext

WIDTH = 1400
HEIGHT = 830
PLOT_LEFT = 150
PLOT_RIGHT = 1100
PLOT_TOP = 50
PLOT_BOTTOM = 790
MIN_BAND = 16
NODE_RADIUS = 6
LABEL_GAP = 10
ZIGZAG_STEP = 15
ZIGZAG_WIDTH = 7
SUGGESTED = "Position not stated in the lore"
WHY_HERE = "Why here:"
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
INSET_WIDTH = 280
INSET_HEIGHT = 200
INSET_HINTS = {
    "plan": ("Toward the mountain", "Toward the void"),
    "elevation": ("Higher", "Lower"),
}
BEYOND_ARROW = 26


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
    """A place inside a node that the map file does not place (DM only: « Not on the map yet »)."""

    key: str
    name: str
    href: str
    location: str
    people: tuple[str, ...]


@dataclass
class SpotView:
    """A sub-location of a node, drawn in its inset (when positioned) and listed under it."""

    key: str
    label: str
    href: str | None
    tooltip: str
    x: float | None
    y: float | None
    stated: bool
    secret: bool
    is_text: bool
    people: tuple[str, ...] = ()
    inner: list[str] = field(default_factory=list)
    side: str = ""

    @property
    def drawn(self) -> bool:
        return self.x is not None and self.y is not None

    @property
    def anchor(self) -> str:
        """Labels of the right half read leftward, so they stay inside the inset; the map file's
        `side` (right, left, above, below) overrides it where two labels would overlap."""
        if self.side in ("above", "below"):
            return "middle"
        if self.side:
            return "end" if self.side == "left" else "start"
        return "end" if (self.x or 0) > INSET_WIDTH * 0.55 else "start"

    @property
    def text_x(self) -> float:
        if self.anchor == "middle":
            return self.x or 0
        return (self.x or 0) + (-7 if self.anchor == "end" else 7)

    @property
    def text_y(self) -> float:
        if self.side == "above":
            return (self.y or 0) - 9
        if self.side == "below":
            return (self.y or 0) + 16
        return (self.y or 0) + 4


@dataclass(frozen=True)
class InsetView:
    key: str
    view: str
    items: list[SpotView]
    hint: str
    top_hint: str = ""
    bottom_hint: str = ""
    width: int = INSET_WIDTH
    height: int = INSET_HEIGHT


@dataclass(frozen=True)
class RingView:
    child: SpotView
    radius: float
    text_y: float


@dataclass
class NodeView:
    key: str
    name: str
    label: str
    href: str | None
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
    public_note: str = ""
    basis: str = ""
    spots: list[SpotView] = field(default_factory=list)
    missing: list[ChildView] = field(default_factory=list)
    inset: InsetView | None = None
    nested: list["NodeView"] = field(default_factory=list)
    rings: list[RingView] = field(default_factory=list)
    centre: SpotView | None = None
    parent_key: str = ""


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
    tooltip: str = ""
    stated: bool = True


@dataclass(frozen=True)
class BeyondView:
    text: str
    direction: str
    distance: str
    href: str | None
    tooltip: str
    x: float
    y: float
    stated: bool
    secret: bool
    arrow: str
    text_x: float
    anchor: str
    public_note: str = ""
    note: str = ""

    @property
    def line(self) -> str:
        """« Text · direction · distance » for the list under the drawing."""
        return " · ".join(part for part in (self.direction, self.distance) if part)


@dataclass(frozen=True)
class TierView:
    key: str
    name: str
    href: str | None
    altitude: str
    interior: bool
    top: float
    height: float
    left: float
    width: float
    label_y: float
    odd: bool
    public_note: str = ""


@dataclass(frozen=True)
class TickView:
    y: float
    label: str


@dataclass
class PanelView:
    key: str
    name: str
    href: str | None
    altitude: str
    count: int
    nodes: list[NodeView]
    note: str = ""

    @property
    def count_label(self) -> str:
        return count_label(self.count)


@dataclass(frozen=True)
class LegView:
    label: str
    days_label: str
    note: str
    href: str | None
    place_name: str
    x: float
    width: float
    mid: float
    text_x: float = 0
    anchor: str = "middle"


@dataclass(frozen=True)
class JourneyView:
    start_name: str
    start_href: str | None
    end_name: str
    end_href: str | None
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
    player: bool = False
    place_href: str | None = None
    back: tuple[str, str] = ("Home", "/mj")
    beyond: list[BeyondView] = field(default_factory=list)
    visibility: str = "mj"
    given_at: datetime | None = None
    plot_left: int = PLOT_LEFT
    plot_right: int = PLOT_RIGHT
    plot_top: int = PLOT_TOP
    plot_bottom: int = PLOT_BOTTOM
    ring_size: int = RING_SIZE
    # Here and Now (`present.map_marks`, over the nodes and spots shown): the party's place and
    # the places it visited.
    here_key: str = ""
    visited: frozenset[str] = frozenset()
    here_label: str = ""

    @property
    def given(self) -> bool:
        return self.visibility == "joueurs"

    def is_here(self, key: str) -> bool:
        return bool(key) and key == self.here_key

    def is_visited(self, key: str) -> bool:
        return bool(key) and key in self.visited and key != self.here_key

    @property
    def any_visited(self) -> bool:
        return any(key != self.here_key for key in self.visited)


# ----------------------------------------------------------------------------- rows


def get_map(db: Session, place: Place) -> PlaceMap | None:
    return db.scalar(select(PlaceMap).where(PlaceMap.place_id == place.id))


def has_map(db: Session, place: Place) -> bool:
    """True when the place has a City Map (for the « City Map » link of the DM place page)."""
    return db.scalar(select(PlaceMap.id).where(PlaceMap.place_id == place.id)) is not None


def dm_map_href(db: Session, place: Place) -> str:
    """Where the DM place page's « City Map » button leads, '' when no map draws the place.

    The place's own City Map; else the map of the nearest ancestor that has one, opened as
    close to the place as the map allows: the tier's own map (`/plan/<tier>`) for a tier, a
    place listed on a tier map (`?lieu=<key>` points at it) or anything under them (a room of
    a building: the building is pointed at); else the City Map at the tier's fold. DM only:
    the player button keeps its own rule (`has_given_map` on the mapped place itself)."""
    if has_map(db, place):
        return f"/mj/lieux/{place.key}/plan"
    chain: list[Place] = []
    seen: set[int] = set()
    current: Place | None = place
    row: PlaceMap | None = None
    while current is not None and current.id not in seen:
        seen.add(current.id)
        row = get_map(db, current)
        if row is not None:
            break
        chain.append(current)
        current = db.get(Place, current.parent_id) if current.parent_id else None
    if row is None or current is None:
        return ""
    data: dict[str, Any] = row.data or {}
    base = f"/mj/lieux/{current.key}/plan"
    tiers = {t["key"] for t in data.get("tiers", [])}
    nodes = {n["key"]: n for n in data.get("nodes", [])}
    spots = {s["key"]: s for s in data.get("spots", []) if s.get("key")}
    tier_maps = {t["tier"]: t for t in data.get("tier_maps", [])}

    def listed(tier: str, key: str) -> bool:
        block = tier_maps.get(tier) or {}
        return key in block.get("important", []) or key in block.get("minor", [])

    for item in chain:  # the place first, then its ancestors below the mapped place
        key = item.key
        if key in tiers:
            return f"{base}/{key}" if key in tier_maps else f"{base}#tier-{key}"
        spot = spots.get(key) or {}
        node = nodes.get(key) or nodes.get(spot.get("parent", ""))
        if node is None:
            continue
        own = node.get("tier") or ""
        # The place itself when a tier map lists it, else the node that holds it.
        for target in dict.fromkeys((key, node["key"])):
            tier = next((t for t in (own, *tier_maps) if t and listed(t, target)), "")
            if tier:
                item_data = nodes.get(target) or spots.get(target) or {}
                secret = "secret" in (item_data.get("layer"), node.get("layer"))
                query = f"lieu={target}" + ("&secrets=1" if secret else "")
                return f"{base}/{tier}?{query}#painted-picture"
        return f"{base}#tier-{own}" if own else base
    return base


def is_given(row: PlaceMap | None) -> bool:
    """True when the DM gave this map to the players."""
    return row is not None and row.visibility == "joueurs"


def has_given_map(db: Session, place: Place) -> bool:
    """True when the place has a map given to the players (the player place page's « Map »)."""
    return is_given(get_map(db, place))


def set_visibility(db: Session, row: PlaceMap, value: str) -> None:
    """Give the map to the players (`joueurs`) or take it back (`mj`)."""
    if value not in MAP_VISIBILITIES:
        raise ValueError(value)
    if row.visibility != value:
        row.visibility = value
        row.given_at = utcnow() if value == "joueurs" else None
    db.commit()


def player_title(row: PlaceMap, place: Place) -> str:
    return str((row.data or {}).get("player_title") or "") or f"Map of {place.name}"


def given_maps(db: Session) -> list[tuple[PlaceMap, Place]]:
    """Every map given to the players, with its place (the Profile « Maps » row)."""
    rows = db.execute(
        select(PlaceMap, Place)
        .join(Place, Place.id == PlaceMap.place_id)
        .where(PlaceMap.visibility == "joueurs")
        .order_by(Place.name)
    ).all()
    return [(row, place) for row, place in rows]


# ----------------------------------------------------------------------------- helpers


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


def _tooltip(
    name: str,
    location: str,
    people: tuple[str, ...],
    stated: bool,
    note: str,
    basis: str = "",
) -> str:
    """The DM hover."""
    parts = [f"{name}."]
    if location:
        parts.append(f"Where: {location}.")
    if people:
        parts.append(f"People: {', '.join(people)}.")
    if not stated:
        parts.append(f"{SUGGESTED}.")
        if basis:
            parts.append(f"{WHY_HERE} {basis}")
    if note:
        parts.append(f"Map note: {note}")
    return " ".join(parts)


def _player_tooltip(label: str, public_note: str) -> str:
    """The player hover: the label and the public note, nothing else."""
    text = label if label.endswith(".") else f"{label}."
    return f"{text} {public_note}" if public_note else text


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


# Text boxes of the drawing, in viewBox units: no browser measures them here, so widths are
# estimated from the character count (13px names, 12px italic notes; a little wide on purpose).
NAME_CHAR = 7.5
NOTE_CHAR = 6.9
TEXT_ASCENT = 10.0
TEXT_DESCENT = 3.0
NODE_RADIUS = 7.0
# How far a free annotation may move, nearest first (a line up or down costs less than a step
# sideways: the file chose the height on purpose).
NOTE_STEPS = tuple(
    sorted(
        ((dx, dy) for dx in range(-300, 301, 20) for dy in range(-56, 57, 14)),
        key=lambda step: (abs(step[0]) + abs(step[1]), step),
    )
)
NODE_SIDES = ("right", "left", "above", "below")
BIG_WAYS = ("ladder", "cable", "road")  # drawn bold: an annotation is not written across them

Box = tuple[float, float, float, float]


NARROW_LETTERS = frozenset(" .,:;'’!|ijlftrI()-·")
WIDE_LETTERS = frozenset("mwMW")


def _text_width(text: str, char: float) -> float:
    """Estimated width of a text: `char` is an ordinary lower-case letter of its font."""
    units = 0.0
    for letter in text:
        if letter in WIDE_LETTERS:
            units += 1.5
        elif letter in NARROW_LETTERS:
            units += 0.55
        elif letter.isupper():
            units += 1.25
        else:
            units += 1.0
    return units * char


def _text_box(x: float, y: float, anchor: str, text: str, char: float) -> Box:
    width = _text_width(text, char)
    left = x - width if anchor == "end" else x - width / 2 if anchor == "middle" else x
    return (left, y - TEXT_ASCENT, left + width, y + TEXT_DESCENT)


def _hits(box: Box, others: list[Box]) -> bool:
    return any(
        box[0] < other[2] and other[0] < box[2] and box[1] < other[3] and other[1] < box[3]
        for other in others
    )


def _way_boxes(x1: float, y1: float, x2: float, y2: float, half: float) -> list[Box]:
    """The line from one dot to another as a row of small boxes (what an annotation avoids)."""
    count = max(1, int(math.hypot(x2 - x1, y2 - y1) // 8))
    return [
        (
            x1 + (x2 - x1) * n / count - half,
            y1 + (y2 - y1) * n / count - half,
            x1 + (x2 - x1) * n / count + half,
            y1 + (y2 - y1) * n / count + half,
        )
        for n in range(count + 1)
    ]


def _declutter(
    nodes: list[NodeView],
    texts: list[TextView],
    fixed: list[Box],
    ways: list[Box] | None = None,
    lines: list[Box] | None = None,
) -> list[TextView]:
    """No text of the drawing printed over another one.

    The map file places things by hand, and names changed length since. Names first, in file
    order: a name keeps the side the file gives it unless it would cross a name already placed,
    another dot or the line of a big way (`lines`); then it takes the first side that crosses
    nothing (the big ways count only while a side avoids them). Then the free annotations
    (they are secondary): each one moves by a line or by a short step until it crosses nothing,
    the big ways (`ways`: the Ladder, the cable, the road) included when it can, and keeps a
    letter's width from the next text. Whatever finds no free place stays where the file put it."""
    dots = {
        node.key: (
            node.x - NODE_RADIUS,
            node.y - NODE_RADIUS,
            node.x + NODE_RADIUS,
            node.y + NODE_RADIUS,
        )
        for node in nodes
    }
    placed = list(fixed)
    for node in nodes:
        others = placed + [box for key, box in dots.items() if key != node.key]
        candidates = [(node.label_x, node.label_y, node.anchor)]
        candidates += [_label_position(node.x, node.y, side) for side in NODE_SIDES]
        for avoid in (others + (lines or []), others):
            found = False
            for label_x, label_y, anchor in candidates:
                box = _text_box(label_x, label_y, anchor, node.label, NAME_CHAR)
                if box[0] >= 4 and box[2] <= WIDTH - 4 and not _hits(box, avoid):
                    node.label_x, node.label_y, node.anchor = label_x, label_y, anchor
                    found = True
                    break
            if found:
                break
        placed.append(_text_box(node.label_x, node.label_y, node.anchor, node.label, NAME_CHAR))
    obstacles = placed + list(dots.values())
    moved: list[TextView] = []
    for text in texts:
        chosen = text
        for avoid in (obstacles + (ways or []), obstacles):
            found = False
            for dx, dy in NOTE_STEPS:
                box = _text_box(text.x + dx, text.y + dy, "start", text.text, NOTE_CHAR)
                wide = (box[0] - NOTE_CHAR, box[1], box[2] + NOTE_CHAR, box[3])
                inside = box[3] <= PLOT_BOTTOM - 2 or (dx, dy) == (0, 0) or text.y > PLOT_BOTTOM
                if box[0] >= 4 and box[2] <= WIDTH - 4 and inside and not _hits(wide, avoid):
                    chosen = replace(text, x=round(text.x + dx, 1), y=round(text.y + dy, 1))
                    found = True
                    break
            if found:
                break
        moved.append(chosen)
        obstacles.append(_text_box(chosen.x, chosen.y, "start", chosen.text, NOTE_CHAR))
    return moved


def _inset_xy(u: float | None, v: float | None) -> tuple[float | None, float | None]:
    if u is None or v is None:
        return None, None
    return round(20 + float(u) * 2.4, 1), round(180 - float(v) * 1.6, 1)


class _Links:
    """Where a place links to: the DM page, or the player page when that place is reachable."""

    def __init__(self, db: Session, viewer: Viewer) -> None:
        self.dm = viewer.dm
        self.world = None if viewer.dm else _World(db, viewer, cast("RenderContext", None))

    def href(self, place: Place | None) -> str | None:
        if place is None:
            return None
        if self.world is None:
            return place_href(place.key)
        return self.world.place_href(place)

    def reachable(self, place: Place) -> bool:
        return self.world is None or self.world.place_reachable(place)


def _crumbs(db: Session, place: Place, links: _Links) -> list[tuple[str, str]]:
    chain: list[Place] = []
    current: Place | None = place
    seen: set[int] = set()
    while current is not None and current.id not in seen:
        seen.add(current.id)
        chain.append(current)
        current = db.get(Place, current.parent_id) if current.parent_id else None
    if links.dm:
        crumbs = [("Home", "/mj")]
        crumbs += [(row.name, place_href(row.key)) for row in reversed(chain)]
        crumbs.append(("City Map", ""))
        return crumbs
    crumbs = [("Profile", "/joueur/profil")]
    for row in reversed(chain):
        href = links.href(row)
        if href:
            crumbs.append((row.name, href))
    crumbs.append(("Map", ""))
    return crumbs


# ----------------------------------------------------------------------------- builder


def build_map(
    db: Session, place: Place, *, viewer: Viewer | None = None, secrets: bool = False
) -> CityMap | None:
    row = get_map(db, place)
    if row is None:
        return None
    viewer = viewer or Viewer(dm=True)
    player = not viewer.dm
    secrets = secrets and not player
    links_of = _Links(db, viewer)
    data: dict[str, Any] = row.data or {}
    low, high = (data.get("altitude") or [0, 1])[:2]
    frame = _Frame(float(low), float(high))

    def visible(item: dict[str, Any]) -> bool:
        if player:
            return bool(item.get("player")) and item.get("layer", "") != "secret"
        return secrets or item.get("layer", "") != "secret"

    def is_secret(item: dict[str, Any]) -> bool:
        return item.get("layer") == "secret"

    has_secrets = not player and any(
        is_secret(item)
        for group in ("nodes", "links", "labels", "spots", "beyond")
        for item in data.get(group, [])
    )
    node_data = [n for n in data.get("nodes", []) if visible(n)]
    tier_data = sorted(
        (t for t in data.get("tiers", []) if not player or t.get("player")),
        key=lambda t: t.get("order", 0),
    )
    spot_data = [s for s in data.get("spots", []) if visible(s)]
    beyond_data = [b for b in data.get("beyond", []) if visible(b)]
    journey_data = data.get("journey") or None
    if journey_data and player and not journey_data.get("player"):
        journey_data = None
    keys = {n["key"] for n in node_data} | {t["key"] for t in tier_data}
    keys |= {s["key"] for s in spot_data if s.get("key")}
    keys |= {b.get("place", "") for b in beyond_data}
    if journey_data:
        keys |= {journey_data.get("from", ""), journey_data.get("to", "")}
        keys |= {leg.get("place", "") for leg in journey_data.get("legs", [])}
    keys.discard("")
    places = {p.key: p for p in db.scalars(select(Place).where(Place.key.in_(keys))).all()}

    node_rows = [n for n in node_data if n["key"] in places]
    node_ids = {places[n["key"]].id for n in node_rows}
    placed_keys = (
        {t["key"] for t in data.get("tiers", [])}
        | {n["key"] for n in data.get("nodes", [])}
        | {s["key"] for s in data.get("spots", []) if s.get("key")}
    )
    missing_rows: dict[int, list[Place]] = {}
    if node_ids and not player:
        for child in db.scalars(
            select(Place).where(Place.parent_id.in_(node_ids)).order_by(Place.position, Place.name)
        ).all():
            if child.key not in placed_keys:
                missing_rows.setdefault(child.parent_id or 0, []).append(child)
    people: dict[int, tuple[str, ...]] = {}
    if not player:
        all_ids = node_ids | {c.id for rows in missing_rows.values() for c in rows}
        all_ids |= {places[s["key"]].id for s in spot_data if s.get("key") in places}
        people = _people(db, all_ids)

    texts: list[TextView] = []
    for label in data.get("labels", []):
        if not visible(label) or label.get("x") is None or label.get("y") is None:
            continue
        stated = bool(label.get("stated", True))
        tip = (
            ""
            if player
            else _tooltip(
                label["text"], "", (), stated, label.get("note", ""), label.get("basis", "")
            )
        )
        texts.append(
            TextView(
                label["text"],
                frame.x(label["x"]),
                frame.y(label["y"]),
                is_secret(label),
                label.get("tier", ""),
                tip,
                stated or player,
            )
        )

    def spot_view(item: dict[str, Any]) -> SpotView:
        x, y = _inset_xy(item.get("u"), item.get("v"))
        stated = bool(item.get("stated", True))
        row_place = places.get(item.get("key") or "")
        if row_place is not None:
            name = row_place.name
            label = (item.get("public_label") or name) if player else name
            names = people.get(row_place.id, ())
            href = links_of.href(row_place)
            location = row_place.location
        else:
            name = label = item.get("text", "")
            names, href, location = (), None, ""
        if player:
            tip = _player_tooltip(label, item.get("public_note", ""))
        else:
            tip = _tooltip(
                name, location, names, stated, item.get("note", ""), item.get("basis", "")
            )
        return SpotView(
            key=item.get("key") or "",
            label=label,
            href=href,
            tooltip=tip,
            x=x,
            y=y,
            stated=stated or player,
            secret=is_secret(item),
            is_text=row_place is None,
            people=names,
            side=item.get("side", ""),
        )

    spots_by_node: dict[str, list[SpotView]] = {}
    for parent_key in {s["parent"] for s in spot_data}:
        items = [s for s in spot_data if s["parent"] == parent_key]
        views = {id(s): spot_view(s) for s in items}
        top: list[SpotView] = []
        by_key = {s["key"]: views[id(s)] for s in items if s.get("key")}
        for item in items:
            view = views[id(item)]
            target = by_key.get(item.get("within") or "")
            if target is not None:
                target.inner.append(view.label)
            else:
                top.append(view)
        spots_by_node[parent_key] = top

    nodes: list[NodeView] = []
    by_key: dict[str, NodeView] = {}
    for item in node_rows:
        row_place = places[item["key"]]
        x, y = frame.x(item["x"]), frame.y(item["y"])
        label_x, label_y, anchor = _label_position(x, y, item.get("side", "right"))
        names = people.get(row_place.id, ())
        stated = bool(item.get("stated", True))
        label = item.get("label") or row_place.name
        if player:
            label = item.get("public_label") or label
            tip = _player_tooltip(label, item.get("public_note", ""))
        else:
            tip = _tooltip(
                row_place.name,
                row_place.location,
                names,
                stated,
                item.get("note", ""),
                item.get("basis", ""),
            )
        node = NodeView(
            key=row_place.key,
            name=label if player else row_place.name,
            label=label,
            href=links_of.href(row_place),
            kind_label=KIND_LABELS.get(row_place.kind, row_place.kind),
            location="" if player else row_place.location,
            people=names,
            note="" if player else item.get("note", ""),
            stated=stated or player,
            secret=is_secret(item),
            tier=item.get("tier", ""),
            x=x,
            y=y,
            label_x=label_x,
            label_y=label_y,
            anchor=anchor,
            tooltip=tip,
            layout=item.get("layout", ""),
            public_note=item.get("public_note", "") if player else "",
            basis="" if player else item.get("basis", ""),
        )
        ordered = {key: i for i, key in enumerate(item.get("children", []))}
        spots = list(spots_by_node.get(row_place.key, []))
        spots.sort(key=lambda s: ordered.get(s.key, len(ordered)))
        node.spots = spots
        node.missing = [
            ChildView(c.key, c.name, place_href(c.key), c.location, people.get(c.id, ()))
            for c in missing_rows.get(row_place.id, [])
        ]
        if node.layout == "rings" and spots:
            rings = spots[:-1] if len(spots) > 1 else spots
            node.centre = spots[-1] if len(spots) > 1 else None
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
        elif node.layout in INSET_HINTS and spots:
            top_hint, bottom_hint = INSET_HINTS[node.layout]
            node.inset = InsetView(
                key=node.key,
                view=node.layout,
                items=[s for s in spots if s.drawn],
                hint=(
                    "Seen from above: north on the left, the mountain at the top."
                    if node.layout == "plan"
                    else "Seen from the west: north on the left, higher at the top."
                ),
                top_hint=top_hint,
                bottom_hint=bottom_hint,
            )
        parent = db.get(Place, row_place.parent_id) if row_place.parent_id else None
        node.parent_key = parent.key if parent is not None else ""
        nodes.append(node)
        by_key[node.key] = node

    links: list[LinkView] = []
    ways: list[Box] = []
    lines: list[Box] = []
    kinds_used: list[str] = []
    for item in data.get("links", []):
        if not visible(item):
            continue
        start, end = by_key.get(item["from"]), by_key.get(item["to"])
        if start is None or end is None:
            continue
        kind = item.get("kind", "path")
        if kind in BIG_WAYS:
            half = ZIGZAG_WIDTH + 2 if kind == "ladder" else 3
            ways += _way_boxes(start.x, start.y, end.x, end.y, half)
            lines += _way_boxes(start.x, start.y, end.x, end.y, 1.5)
        if kind == "ladder":
            d = _zigzag(start.x, start.y, end.x, end.y)
        else:
            d = f"M{start.x:.1f} {start.y:.1f} L{end.x:.1f} {end.y:.1f}"
        stated = bool(item.get("stated", True))
        tip = f"{LINK_LABELS.get(kind, kind)}: {start.label if player else start.name} to "
        tip += f"{end.label if player else end.name}."
        if not player:
            if not stated:
                tip += f" {SUGGESTED}."
                if item.get("basis"):
                    tip += f" {WHY_HERE} {item['basis']}"
            if item.get("note"):
                tip += f" {item['note']}"
        links.append(
            LinkView(
                kind=kind,
                kind_label=LINK_LABELS.get(kind, kind),
                d=d,
                stated=stated or player,
                dashed=bool(item.get("dashed", False)),
                secret=is_secret(item),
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
                href=links_of.href(tier_place),
                altitude=altitude_label(band),
                interior=interior,
                top=round(top, 1),
                height=round(bottom - top, 1),
                left=round(left, 1),
                width=round(width, 1),
                label_y=round((top + bottom) / 2, 1),
                odd=n % 2 == 1,
                public_note=item.get("public_note", "") if player else "",
            )
        )

    beyond: list[BeyondView] = []
    edge_taken: list[Box] = []
    for item in beyond_data:
        x, y = frame.x(item["x"]), frame.y(item["y"])
        right = item["x"] >= 500
        # An edge text is not written across a dot, a big way or another edge text: it moves a
        # line down or up with its arrow.
        edge_x, edge_anchor = (
            (x - BEYOND_ARROW - 5, "end") if right else (x + BEYOND_ARROW + 5, "start")
        )
        busy = (
            edge_taken
            + ways
            + [
                (n.x - NODE_RADIUS, n.y - NODE_RADIUS, n.x + NODE_RADIUS, n.y + NODE_RADIUS)
                for n in nodes
            ]
        )
        for shift in (0, 14, -14, 28, -28):
            box = _text_box(edge_x, y + shift + 4, edge_anchor, item["text"], NAME_CHAR)
            if box[3] <= HEIGHT - 2 and not _hits(box, busy):
                y = round(y + shift, 1)
                break
        edge_taken.append(_text_box(edge_x, y + 4, edge_anchor, item["text"], NAME_CHAR))
        if right:
            arrow = f"M{x - BEYOND_ARROW:.1f} {y:.1f} L{x:.1f} {y:.1f} M{x - 6:.1f} {y - 5:.1f} "
            arrow += f"L{x:.1f} {y:.1f} L{x - 6:.1f} {y + 5:.1f}"
            text_x, anchor = x - BEYOND_ARROW - 5, "end"
        else:
            arrow = f"M{x + BEYOND_ARROW:.1f} {y:.1f} L{x:.1f} {y:.1f} M{x + 6:.1f} {y - 5:.1f} "
            arrow += f"L{x:.1f} {y:.1f} L{x + 6:.1f} {y + 5:.1f}"
            text_x, anchor = x + BEYOND_ARROW + 5, "start"
        stated = bool(item.get("stated", False))
        target = places.get(item.get("place", ""))
        where = " · ".join(p for p in (item.get("direction", ""), item.get("distance", "")) if p)
        if player:
            tip = _player_tooltip(item["text"], item.get("public_note", ""))
        else:
            name = f"{item['text']} ({where})" if where else item["text"]
            tip = _tooltip(name, "", (), stated, item.get("note", ""), item.get("basis", ""))
        beyond.append(
            BeyondView(
                text=item["text"],
                direction=item.get("direction", ""),
                distance=item.get("distance", ""),
                href=links_of.href(target),
                tooltip=tip,
                x=x,
                y=y,
                stated=stated or player,
                secret=is_secret(item),
                arrow=arrow,
                text_x=round(text_x, 1),
                anchor=anchor,
                public_note=item.get("public_note", "") if player else "",
                note="" if player else item.get("note", ""),
            )
        )

    fixed = [_text_box(b.text_x, b.y + 4, b.anchor, b.text, NAME_CHAR) for b in beyond]
    fixed += [
        _text_box(t.left + 12, t.top + 18, "start", f"{t.name} · {t.altitude}", NAME_CHAR + 0.5)
        for t in tiers
        if t.interior
    ]
    for t in tiers:
        if t.interior:  # the dashed frame of what lies inside the mountain
            right, bottom = t.left + t.width, t.top + t.height
            for x1, y1, x2, y2 in (
                (t.left, t.top, right, t.top),
                (t.left, bottom, right, bottom),
                (t.left, t.top, t.left, bottom),
                (right, t.top, right, bottom),
            ):
                ways += _way_boxes(x1, y1, x2, y2, 3)
    texts = _declutter(nodes, texts, fixed, ways, lines)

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
    journey = _journey(journey_data, places, links_of) if journey_data else None
    title = player_title(row, place) if player else row.title or f"City Map of {place.name}"
    count = len(nodes) + sum(len(n.spots) for n in nodes)
    shown = {n.key for n in nodes} | {s.key for n in nodes for s in n.spots if s.key}
    marks = present.map_marks(db, shown, dm=not player)
    return CityMap(
        here_key=marks.here_key,
        visited=marks.visited,
        here_label="You are here" if player else "The party is here",
        place=place,
        title=title,
        crumbs=_crumbs(db, place, links_of),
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
        has_suggested=not player
        and (
            any(not n.stated for n in nodes)
            or any(not link.stated for link in links)
            or any(not s.stated for n in nodes for s in n.spots)
            or any(not t.stated for t in texts)
        ),
        has_secrets=has_secrets,
        secrets=secrets,
        summary=(
            f"Elevation of {place.name}: {len(tiers)} tiers from {thousands(low)} m to "
            f"{thousands(high)} m, {count_label(count)}. The same places are listed by tier "
            "below."
        ),
        player=player,
        place_href=links_of.href(place),
        back=("Home", "/mj") if not player else ("Profile", "/joueur/profil"),
        beyond=beyond,
        visibility=row.visibility,
        given_at=row.given_at,
    )


def _panels(nodes: list[NodeView], tiers: list[TierView]) -> list[PanelView]:
    groups: list[tuple[str, str, str | None, str, str]] = [(ACROSS_KEY, ACROSS_NAME, None, "", "")]
    groups += [(t.key, t.name, t.href, t.altitude, t.public_note) for t in tiers]
    panels: list[PanelView] = []
    for key, name, href, altitude, note in groups:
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
        count = sum(1 + len(n.spots) + len(n.missing) for n in members)
        panels.append(PanelView(key, name, href, altitude, count, top, note))
    return panels


def _journey(data: dict[str, Any], places: dict[str, Place], links: _Links) -> JourneyView | None:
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
        href = links.href(place)
        legs.append(
            LegView(
                label=leg.get("label", ""),
                days_label=_days(days),
                note="" if not links.dm else leg.get("note", ""),
                href=href,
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
        start_href=links.href(start),
        end_name=end.name if end else data.get("to", ""),
        end_href=links.href(end),
        summary=data.get("summary", ""),
        total_label=_days(sum(float(leg.get("days", 0)) for leg in legs_data)),
        legs=legs,
        stops=stops,
    )


def _days(days: float) -> str:
    whole = int(days) if float(days).is_integer() else days
    return "1 day on foot" if whole == 1 else f"{whole} days on foot"
