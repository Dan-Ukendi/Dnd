"""Illustrated tier maps: a painted picture of one tier of a City Map, with app-drawn markers.

The City Map (`place_maps`) stays the schematic elevation. A tier listed in the map file's
`[[tier_maps]]` (see `map_import`) also gets TWO paintings made by the image model, one row each
in `tier_map_images` (migration 0053):
- `player`: its prompt is built ONLY from the player map's allow-list (`player = true`, never
  the secret layer); a hard guard refuses it when it holds an NPC name, a word of
  `map_import.FORBIDDEN_PUBLIC` or the label / text of ANY item that is not on the player map.
- `dm`: everything the DM map knows (secret layer, DM-only spots, the place descriptions and
  their DM sections), with every sentence naming a person or an organisation DROPPED.
Neither prompt ever holds a proper name: the model letters what it reads. The app draws every
name over the picture itself, from the map data (never from the picture). Each sentence of a
prompt is a module constant below.

Paid generation goes ONLY through `submit` (refused when not configured, a pending row is never
asked twice) and runs in the background: `run_tier_job` for one picture, `run_missing_job` for
several ONE AT A TIME, stopping at the first « spending cap » answer. A failed regeneration keeps
the previous picture. The DM nudges a marker onto its painted landmark (`nudges`, reset by a new
picture). No price is ever shown (DM decision).
"""

import hashlib
import io
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.models import (
    TIER_MAP_VERSIONS,
    FicheSection,
    Npc,
    Place,
    PlaceMap,
    PlaceVisual,
    SceneSettings,
    TierMapImage,
    utcnow,
)
from app.services import place_maps, tier_fabric
from app.services import scene_images as scenes
from app.services.map_import import FORBIDDEN_PUBLIC, NAME_RE
from app.services.scene_images import (
    GeminiImageClient,
    GeneratedImage,
    SceneGenerationError,
    ScenePrompt,
)
from app.services.structures import Viewer

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from app.services.imports import ImportLine

logger = logging.getLogger(__name__)

IMAGE_SIZE = "2K"
LONG_SIDE = 2400
THUMBNAIL_SIDE = 480
IMAGE_QUALITY = 82
THUMBNAIL_QUALITY = 70
INNER = 0.08  # margin of the frame inside the picture
OVERLAY_WIDTH = 1000  # the SVG overlay's user units across the picture
LABEL_RIGHT_LIMIT = 720  # overlay units: a label starting further right would leave the picture
LABEL_ROOM = 300  # overlay units a label needs on its side
LABEL_LINE = 30  # two markers closer than this vertically share a line
LABEL_CHAR = 7.6  # overlay units one letter of a marker name takes (15px semi-bold)
PLAN_LABEL_CHAR = 6.6  # the same on the Street Plan (13px)
LABEL_GAP = 24  # overlay units between a marker's centre and the far end of its name's gap


def _label_side(left: bool, x: float, label: str, total: float, char: float) -> bool:
    """Keep a marker's name inside the picture: `left` is the side the layout wants; a name
    too long for that side goes to the other one when it fits there (or has more room)."""
    need = len(label) * char + LABEL_GAP
    fits_left, fits_right = x - need >= 0, x + need <= total
    if left and not fits_left and (fits_right or total - x > x):
        return False
    if not left and not fits_right and (fits_left or x > total - x):
        return True
    return left


LabelBox = tuple[float, float, float, float]
LABEL_ASCENT = 12.0  # overlay units above the baseline of a 15px name
LABEL_DESCENT = 4.0
LABEL_STEP = 17.0  # one line: how far a name moves up or down to leave another one alone
LABEL_SHIFTS = (0.0, -LABEL_STEP, LABEL_STEP, -2 * LABEL_STEP, 2 * LABEL_STEP, -3 * LABEL_STEP)
LABEL_SHIFTS += (3 * LABEL_STEP,)
PLAN_NOTE_CHAR = 5.6  # one letter of a quarter / way / feature label of the Street Plan


@dataclass(frozen=True)
class LabelPlace:
    """Where a marker's name is written: `x`, `y` of the text and its `anchor`."""

    x: float
    y: float
    anchor: str


def _crosses(box: LabelBox, others: Iterable[LabelBox]) -> bool:
    return any(
        box[0] < other[2] and other[0] < box[2] and box[1] < other[3] and other[1] < box[3]
        for other in others
    )


def _name_box(x: float, y: float, anchor: str, label: str, char: float) -> LabelBox:
    width = len(label) * char
    left = x - width if anchor == "end" else x - width / 2 if anchor == "middle" else x
    return (left, y - LABEL_ASCENT, left + width, y + LABEL_DESCENT)


def place_labels(
    marks: list[tuple[str, float, float, str, bool, bool]],
    *,
    total: float,
    char: float,
    gap: float,
    fixed: Iterable[LabelBox] = (),
) -> dict[str, LabelPlace]:
    """One place per marker name, none printed over another.

    `marks` = (id, x, y, label, wants the left side, always shown), in drawing order. The names
    that are always on screen are placed first, each on the side the layout wants unless it
    would cross a name already placed, another marker or a `fixed` text; then it tries the other
    side, then centred under or over its marker, then one, two, three lines up or down. A name
    shown only on hover is placed the same way but reserves nothing. Whatever finds no free
    place keeps the wanted side."""
    discs = {mid: (x - 9, y - 9, x + 9, y + 9) for mid, x, y, _, _, _ in marks}
    taken: list[LabelBox] = list(fixed)
    places: dict[str, LabelPlace] = {}
    for shown_pass in (True, False):
        for mid, x, y, label, left, shown in marks:
            if shown != shown_pass:
                continue
            others = taken + [box for key, box in discs.items() if key != mid]
            first = LabelPlace(x - gap if left else x + gap, y + 5, "end" if left else "start")
            chosen = first
            # Beside the marker (wanted side, other side), then centred right under or over it
            # (still plainly its own name), and only then a line or more away.
            candidates = [
                LabelPlace(
                    x - gap if go_left else x + gap,
                    round(y + 5 + shift, 1),
                    "end" if go_left else "start",
                )
                for shift in LABEL_SHIFTS
                for go_left in (left, not left)
            ]
            half = len(label) * char / 2 + 2  # near an edge the centred name slides inside
            centre = round(max(half, min(total - half, x)), 1)
            candidates[2:2] = [
                LabelPlace(centre, round(y + gap + 8, 1), "middle"),
                LabelPlace(centre, round(y - gap + 2, 1), "middle"),
            ]
            for place in candidates:
                box = _name_box(place.x, place.y, place.anchor, label, char)
                if box[0] >= 0 and box[2] <= total and not _crosses(box, others):
                    chosen = place
                    break
            places[mid] = chosen
            if shown:
                taken.append(_name_box(chosen.x, chosen.y, chosen.anchor, label, char))
    return places


# --- prompt constants (copied from the MAP3 v2 prompts; tests compare with them) ---------------
TASK = (
    "Paint one illustrated fantasy map of a single tier of a mountain city for a tabletop "
    "role-playing game: {view_phrase} A single {ratio} picture that the map fills from edge to "
    "edge."
)
VIEW_OBLIQUE = (
    "a bird's-eye view from high above the valley to the west, looking east and down at the "
    "mountainside at about forty-five degrees, like the illustrated city maps of an old atlas. "
    "North is on the LEFT edge, south on the RIGHT edge; the lower edge is the valley side (lower "
    "ground, closer to the viewer), the upper edge is the mountain side (higher ground, farther "
    "away)."
)
VIEW_CUTAWAY = (
    "a cutaway cross-section of the inside of a mountain, seen from the west as if the rock face "
    "had been sliced away, like an illustrated cave map in an old atlas. North is on the LEFT "
    "edge, south on the RIGHT edge; the top of the picture is higher in the mountain, the bottom "
    "is deeper. Solid rock is dark and textured; caverns and galleries are hollow spaces lit from "
    "inside."
)
NO_LETTERS = (
    "ABSOLUTE RULE: the finished picture contains no letters, words, names or numbers anywhere, "
    "in any alphabet. The game writes every name over the picture itself."
)
STYLE_LINE = (
    "STYLE (the same for every tier of this city): a hand-painted fantasy map, ink linework with "
    "watercolour and gouache washes, rich but muted colour, painted terrain texture (rock, snow, "
    "forest, scree, terraces). The landmarks listed below are drawn as small, detailed miniature "
    "vignettes, clearly larger and more finished than the ordinary houses and rocks around them, "
    "each one easy to find at a glance. Everything else (houses, paths, trees, rocks) is drawn "
    "smaller and simpler so the landmarks stand out. Light: clear afternoon sun from the lower "
    "left, soft shadows falling up and to the right, the same light on every tier."
)
TIER_HEADER = "THE TIER ({altitude})"
LOOK_LINE = "What it looks like: {text}"
STYLE_OF_TIER = "Materials and palette: {text}"
FEATURES_HEADER = "Terrain features to show (no labels):"
FEATURE_LINE = "- {where}: {text}."
FEATURE_WHERE = "In the {cell} (about {px}% from the left, {py}% from the top)"
ACROSS_HEADER = "Things that cross this tier:"
LADDER_LINE = (
    "- A single great stone staircase with switchbacks, no railing, small cairns at its landings, "
    "climbs from the lower edge to the upper edge {where}."
)
CABLE_LINE = (
    "- Thick cables carrying small hanging wooden cages climb straight up the slope {where}, "
    "beside the staircase."
)
ACROSS_WHERE = "through the {third} third of the picture, about {px}% from the left edge"
LANDMARKS_HEADER = (
    "LANDMARKS (paint each one as a miniature vignette at the stated place in the picture; the "
    "game draws its own markers and names over the picture, so the positions matter more than "
    "anything else; never write the names):"
)
LANDMARK_LINE = (
    "{n}. In the {cell} of the picture (about {px}% from the left edge and {py}% from the top "
    "edge): {look}"
)
DM_HEADER = (
    "HIDDEN PLACES (this picture is for the game master only: paint these too, discreetly, small "
    "and half in shadow, but at their stated place):"
)
# Hidden landmarks are a plain list: a numbered « H1. » came back painted on the picture.
HIDDEN_LANDMARK_LINE = (
    "- In the {cell} of the picture (about {px}% from the left edge and {py}% from the top "
    "edge): {look}"
)
HIDDEN_PLACE_LINE = (
    "- A small place in the {cell} (about {px}% from the left, {py}% from the top). {text}"
)
HIDDEN_TEXT_LINE = (
    "- {text}, small, in the {cell} (about {px}% from the left, {py}% from the top). {note}"
)
HIDDEN_GALLERY_LINE = (
    "- A narrow hidden gallery drawn as a thin dark tunnel from {start} to {end}. {note}"
)
GALLERY_END = "the {cell} (about {px}% from the left, {py}% from the top)"
GALLERY_EDGE = "the {edge} edge of the picture"
ART_HEADER = (
    "ART DIRECTION (use it for palette, materials and light only; ignore anything it says about "
    "camera, framing, people or composition: this is a map)"
)
RULES_HEADER = "RULES"
RULES = (
    "No writing of any kind: no names, labels, letters, numbers, runes that read as text, legend, "
    "compass rose, scale bar, title, cartouche, banner with words, signature or watermark. No "
    "signboards or plaques; carved or chalked signs are plain circles and strokes that cannot be "
    "read as letters. No compass letters (N, S, E, W) at the edges: the directions above are for "
    "you only.",
    "No border, no frame, no margin, no parchment edge, no torn paper, no vignette darkening: the "
    "map fills the whole picture so that positions can be measured on it.",
    "No people, no creatures, no animals large enough to see: the map shows places only.",
    "Keep the landmarks at the stated positions even if the composition would look better "
    "otherwise; do not add other landmarks of the same size.",
    "No modern objects. No photograph, no 3D render look, no cartoon, no anime.",
)
# The city fabric (`tier_fabric`): told to the painter so the tier reads as a lived-in city. A
# picture whose prompt holds FABRIC_HEADER was painted for the plan positions (`fabric.places`);
# an older picture keeps the positions it was painted for (`painted_for_plan`).
FABRIC_HEADER = (
    "THE WHOLE TIER, NOT ONLY ITS LANDMARKS (this fills the picture from edge to edge; the "
    "landmarks below are scattered INSIDE it, far apart):"
)
# A BUILT tier (a city, not a cave or a bare ledge) is painted as a whole city seen from far away:
# the size of the city comes FIRST, with its measures, then the anonymous fabric, and only then the
# landmarks, each told in one short sentence (a long description makes the painter zoom in on it).
CITY_TASK = (
    "Paint one panoramic illustrated map of an ENTIRE CITY TIER built on a mountainside, for a "
    "tabletop role-playing game: {view_phrase} A single {ratio} picture that the city fills from "
    "edge to edge. The subject is the size and density of the whole city; its notable places are "
    "small details inside it."
)
CITY_SIZE = (
    "THE SIZE OF THE CITY (the most important instruction; get this right before anything else)\n"
    "- Measures: the picture shows the whole tier, {altitude}: a rise of about {rise:,} m from its "
    "lower edge to its upper edge and about {width:,} m of mountainside from its left edge to its "
    "right edge.\n"
    "- An ordinary house is about 8 m wide. At this scale it is a tiny roof: more than {across} "
    "houses would fit side by side across the picture, and more than {up} rows of them stand one "
    "above the other up the slope.\n"
    "- So the picture is covered with at least three hundred tiny roofs, packed side by side, row "
    "behind row, from the left edge to the right edge and from the bottom to the top. No single "
    "building is wider than one twentieth of the picture (about {landmark} m), not even the "
    "notable places.\n"
    "- The great staircase is a thin pale line, lanes are hairlines, people cannot be seen at "
    "all.\n"
    "- Think of an old engraved bird's-eye map that shows an entire town on one sheet. It is "
    "never a close view, never a scene of a few large buildings: if fewer than a hundred roofs "
    "are visible, the view is far too close."
)
CITY_STYLE_LINE = (
    "STYLE (the same for every tier of this city): a hand-painted fantasy map, fine ink linework "
    "with watercolour and gouache washes, rich but muted colour, painted terrain texture (rock, "
    "snow, forest, scree, terraces). The mass of tiny roofs is the picture; the notable places "
    "listed below are painted at the SAME scale as the houses around them, only a little larger "
    "and a little sharper in colour, so that a careful eye finds them inside the city. Light: "
    "clear afternoon sun from the lower left, soft shadows falling up and to the right, the same "
    "light on every tier."
)
CITY_LANDMARKS_HEADER = (
    "NOTABLE PLACES INSIDE THE CITY (each one small, at the scale of the city, at the stated "
    "place in the picture; the game draws its own markers and names over the picture, so the "
    "positions matter more than anything else; never write the names):"
)
CITY_RULE = (
    "Do not zoom in: the whole tier with its hundreds of roofs stays in the picture, and no "
    "notable place is enlarged to show its details."
)
HOUSE_WIDTH = 8  # metres
FABRIC_SCALE = (
    "Scale: the whole tier is shown, so one house is tiny; draw hundreds of small roofs, yards, "
    "lanes and stairs rather than a few large buildings."
)
FABRIC_KIND_LINE = "- {phrase}: in the {cells}."
# What the painter is told for each kind of quarter. NEVER the quarter's label: a caption-like
# line (a terrain feature with its altitude) comes back painted as writing.
FABRIC_KIND_PHRASES = {
    "housing": "Tightly packed rows of small flat-roofed houses",
    "workshops": "Workshops and sheds with smoking chimneys and cluttered yards",
    "market": "Rows of tiny market stalls under cloth awnings",
    "warehouses": "Large plain storehouses",
    "yards": "Walled packed-earth courtyards with stables, wagons and wooden galleries",
    "hamlet": "Small hamlets of a few cabins round a woodpile",
    "cloister": "Rows of small stone cells, lodgings and outbuildings",
    "ruins": "Low clusters of worn old walls",
    "fields": "Narrow walled terraces of crops",
    "forest": "Dense forest",
    "pasture": "Open bare ground (short grass, scree or snow), nothing built",
    "caves": "Clusters of small side chambers, each glowing with its own furnace light",
    "quarry": "A pale quarry scar cut in steps",
}
GRID_COLS = ("left", "centre", "right")
GRID_ROWS = ("upper", "middle", "lower")
DM_SECTION_TITLES = ("Places Within", "The Place", "Description", "Secrets")

# Words that never reach a picture (besides every NPC name of the database).
PLAYER_FORBIDDEN = (*FORBIDDEN_PUBLIC, "spies", "vials")
EXTRA_PEOPLE = ("Delger", "Ownka", "Shönö", "Pürev", "Togooch", "Brewer", "Nameless Voice")
ORGANISATION_WORDS = ("Khar Togoo", "Way of the Will", "Black Cauldron")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z«\"])")
SOURCE_REF_RE = re.compile(r"\s*\((?:P3|ST|SC|NPC|l\.)[^)]*\)")

SPENDING_CAP = "Google refused: the monthly spending cap of the Google account is reached."
TIER_ERRORS = {
    "not_player_safe": "The player map's prompt names something the players must not see:",
    "not_people_safe": "The DM map's prompt still names a person:",
    "spending_cap": SPENDING_CAP,
    "unknown_tier": "This tier has no illustrated map.",
    "bad_version": "That version does not exist.",
}
VERSION_LABELS = {"dm": "DM Picture", "player": "Player Picture"}


class TierMapError(SceneGenerationError):
    """A tier picture could not be asked for; `message` is plain English."""

    @property
    def message(self) -> str:
        base = TIER_ERRORS.get(self.code)
        if base is None:
            return super().message
        if self.detail:
            return f"{base} {self.detail}."
        return base


class TierImageSource(Protocol):
    def generate(
        self, prompt: ScenePrompt, *, aspect_ratio: str = "", image_size: str = ""
    ) -> GeneratedImage: ...


# --- configuration -------------------------------------------------------------------------------


@dataclass(frozen=True)
class TierConfig:
    tier: str
    view: str
    ratio: str
    frame: tuple[float, float, float, float]
    spot_radius: float
    important: tuple[str, ...]
    minor: tuple[str, ...]
    dm_texts: tuple[str, ...]
    sequence: dict[str, Any] | None
    fabric: dict[str, Any] | None = None

    @property
    def cutaway(self) -> bool:
        return self.view == "cutaway"

    def pos(self, x: float, altitude: float) -> tuple[float, float]:
        x0, x1, a0, a1 = self.frame
        px = INNER + (1 - 2 * INNER) * (x - x0) / (x1 - x0)
        py = INNER + (1 - 2 * INNER) * (1 - (altitude - a0) / (a1 - a0))
        return round(min(max(px, 0.02), 0.98), 3), round(min(max(py, 0.02), 0.98), 3)


def tier_configs(row: PlaceMap) -> list[TierConfig]:
    """The `[[tier_maps]]` of a map, in the City Map's tier order (top to bottom)."""
    data = row.data or {}
    order = {t["key"]: t.get("order", 0) for t in data.get("tiers", [])}
    configs = [
        TierConfig(
            tier=item["tier"],
            view=item.get("view", "oblique"),
            ratio=item.get("ratio", "16:9"),
            frame=tuple(item.get("frame") or (0, 1000, 0, 1)),  # type: ignore[arg-type]
            spot_radius=float(item.get("spot_radius", 0.06)),
            important=tuple(item.get("important", [])),
            minor=tuple(item.get("minor", [])),
            dm_texts=tuple(item.get("dm_texts", [])),
            sequence=item.get("sequence"),
            fabric=item.get("fabric"),
        )
        for item in data.get("tier_maps", [])
        if item.get("tier") in order
    ]
    return sorted(configs, key=lambda c: order.get(c.tier, 0))


def tier_config(row: PlaceMap, tier_key: str) -> TierConfig | None:
    return next((c for c in tier_configs(row) if c.tier == tier_key), None)


def tier_data(row: PlaceMap, tier_key: str) -> dict[str, Any]:
    return next((t for t in (row.data or {}).get("tiers", []) if t["key"] == tier_key), {})


def tier_is_public(row: PlaceMap, tier_key: str) -> bool:
    """The tier is on the player map, so it may have a player picture."""
    return bool(tier_data(row, tier_key).get("player"))


# --- text helpers --------------------------------------------------------------------------------


def _squash(text: str) -> str:
    return " ".join((text or "").split())


def first_sentences(text: str, count: int = 2, limit: int = 320) -> str:
    parts = SENTENCE_RE.split(_squash(text))
    out = " ".join(parts[:count])
    return out if len(out) <= limit else out[: limit - 1].rsplit(" ", 1)[0] + "…"


def cell(px: float, py: float) -> str:
    col = GRID_COLS[min(2, int(px * 3))]
    row = GRID_ROWS[min(2, int(py * 3))]
    if row == "middle" and col == "centre":
        return "very centre"
    return f"{row} {col} part"


def _pct(value: float) -> int:
    return round(value * 100)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def marker_id(key: str, text: str = "") -> str:
    return key or f"text:{_slug(text)}"


def _people_names(db: Session) -> set[str]:
    """NPC names as the map import reads them (full name, first word over 3 letters)."""
    names: set[str] = set(EXTRA_PEOPLE)
    for name in db.scalars(select(Npc.name)).all():
        full = NAME_RE.sub("", name).strip()
        if not full:
            continue
        names.add(full)
        first = full.split()[0]
        if len(first) > 3:
            names.add(first)
    return names


def _word(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")


# --- the data of one map, loaded once ------------------------------------------------------------


@dataclass
class _Data:
    row: PlaceMap
    data: dict[str, Any]
    nodes: dict[str, dict[str, Any]]
    spots: dict[str, dict[str, Any]]
    text_spots: list[dict[str, Any]]
    places: dict[str, Place]
    visuals: dict[int, PlaceVisual]
    sections: dict[int, list[FicheSection]]
    people: list[tuple[str, re.Pattern[str]]]
    place_names: list[str]

    def item(self, key: str) -> dict[str, Any]:
        return self.nodes.get(key) or self.spots.get(key) or {}

    def name_of(self, key: str) -> str:
        place = self.places.get(key)
        if place is not None:
            return place.name
        return str(self.nodes.get(key, {}).get("label", key))

    def visual(self, key: str) -> PlaceVisual | None:
        place = self.places.get(key)
        return self.visuals.get(place.id) if place is not None else None


def _load(db: Session, row: PlaceMap) -> _Data:
    data: dict[str, Any] = row.data or {}
    nodes = {n["key"]: n for n in data.get("nodes", [])}
    spots = {s["key"]: s for s in data.get("spots", []) if s.get("key")}
    keys = set(nodes) | set(spots) | {t["key"] for t in data.get("tiers", [])}
    keys.add(row.place.key if row.place is not None else "")
    places = {p.key: p for p in db.scalars(select(Place).where(Place.key.in_(keys))).all()}
    ids = [p.id for p in places.values()]
    visuals = {
        v.place_id: v
        for v in db.scalars(select(PlaceVisual).where(PlaceVisual.place_id.in_(ids))).all()
    }
    sections: dict[int, list[FicheSection]] = {}
    for section in db.scalars(
        select(FicheSection)
        .where(FicheSection.place_id.in_(ids))
        .order_by(FicheSection.position, FicheSection.id)
    ).all():
        sections.setdefault(section.place_id or 0, []).append(section)
    people = [(name, _word(name)) for name in sorted(_people_names(db))]
    people += [(word, re.compile(re.escape(word))) for word in ORGANISATION_WORDS]
    place_names = sorted({p.name for p in places.values() if p.name}, key=len, reverse=True)
    return _Data(
        row=row,
        data=data,
        nodes=nodes,
        spots=spots,
        text_spots=[s for s in data.get("spots", []) if not s.get("key")],
        places=places,
        visuals=visuals,
        sections=sections,
        people=people,
        place_names=place_names,
    )


def _names_a_person(ctx: _Data, sentence: str) -> str:
    """The person or organisation a sentence names ('' = none). Place names do not count."""
    probe = sentence
    for name in ctx.place_names:
        probe = probe.replace(name, "")
    return next((name for name, pattern in ctx.people if pattern.search(probe)), "")


def strip_people(ctx: _Data, text: str) -> str:
    """Drop every sentence that names a person or an organisation (DM version rule)."""
    kept = []
    for sentence in SENTENCE_RE.split(_squash(text)):
        if not sentence or _names_a_person(ctx, sentence):
            continue
        if sentence.startswith(("None", "Nameless roles")):
            continue
        kept.append(sentence)
    return " ".join(kept)


def _clean_note(ctx: _Data, text: str) -> str:
    return SOURCE_REF_RE.sub("", strip_people(ctx, text))


# --- positions ------------------------------------------------------------------------------------


def _node_xy(ctx: _Data, config: TierConfig, key: str) -> tuple[float, float]:
    node = ctx.nodes[key]
    return config.pos(float(node["x"]), float(node["y"]))


def _spot_xy(ctx: _Data, config: TierConfig, spot: dict[str, Any]) -> tuple[float, float]:
    parent = spot["parent"]
    seq = config.sequence or {}
    key = spot.get("key") or ""
    if key and key in seq.get("at", {}):
        sx, sy = _node_xy(ctx, config, seq["start"])
        ex, ey = _node_xy(ctx, config, seq["end"])
        t = seq["at"][key]
        return round(sx + (ex - sx) * t, 3), round(sy + (ey - sy) * t, 3)
    px, py = _node_xy(ctx, config, parent)
    if key and key in seq.get("inside", []):
        i = seq["inside"].index(key)
        return round(px - 0.05 + 0.05 * i, 3), round(py - 0.07, 3)
    if spot.get("u") is None or spot.get("v") is None:
        return round(px + 0.03, 3), round(py - 0.05, 3)
    radius = config.spot_radius
    dx = (float(spot["u"]) - 50) / 50 * radius
    dy = -(float(spot["v"]) - 50) / 50 * radius
    return round(min(max(px + dx, 0.02), 0.98), 3), round(min(max(py + dy, 0.02), 0.98), 3)


def _item_xy(ctx: _Data, config: TierConfig, key: str) -> tuple[float, float]:
    if key in ctx.nodes:
        return _node_xy(ctx, config, key)
    return _spot_xy(ctx, config, ctx.spots[key])


def _on_player_map(item: dict[str, Any]) -> bool:
    return bool(item.get("player")) and item.get("layer", "") != "secret"


@dataclass(frozen=True)
class _Entry:
    """One item of a tier picture, before nudges."""

    id: str
    key: str
    text: str
    rank: str
    x: float
    y: float
    player: bool
    secret: bool


def painted_for_plan(prompt: str) -> bool:
    """A picture painted from a prompt that describes the city fabric: its landmarks sit at
    the plan positions. Older pictures keep the positions computed from the City Map."""
    return FABRIC_HEADER in (prompt or "")


def _plan_xy(config: TierConfig, marker: str, x: float, y: float) -> tuple[float, float]:
    place = ((config.fabric or {}).get("places") or {}).get(marker)
    if place is None:
        return x, y
    return round(place[0] / 100, 3), round(place[1] / 100, 3)


def _entries(ctx: _Data, config: TierConfig, version: str, *, plan: bool = True) -> list[_Entry]:
    """The items of a tier map. `plan` (default): at their Street Plan position when the
    fabric gives one; False = where the City Map data alone puts them (older pictures)."""
    found = _legacy_entries(ctx, config, version)
    if not plan or not config.fabric:
        return found
    out: list[_Entry] = []
    for entry in found:
        x, y = _plan_xy(config, entry.key or entry.text, entry.x, entry.y)
        out.append(replace(entry, x=x, y=y))
    return out


def _legacy_entries(ctx: _Data, config: TierConfig, version: str) -> list[_Entry]:
    dm = version == "dm"
    out: list[_Entry] = []
    for rank, keys in (("important", config.important), ("minor", config.minor)):
        for key in keys:
            item = ctx.item(key)
            if not item or (not dm and not _on_player_map(item)):
                continue
            if key in ctx.spots and ctx.spots[key]["parent"] not in ctx.nodes:
                continue
            x, y = _item_xy(ctx, config, key)
            out.append(
                _Entry(
                    key,
                    key,
                    "",
                    rank,
                    x,
                    y,
                    _on_player_map(item),
                    item.get("layer") == "secret",
                )
            )
    if dm:
        for text in config.dm_texts:
            spot = next((s for s in ctx.text_spots if s.get("text") == text), None)
            if spot is None or spot["parent"] not in ctx.nodes:
                continue
            x, y = _spot_xy(ctx, config, spot)
            out.append(
                _Entry(
                    marker_id("", text),
                    "",
                    text,
                    "minor",
                    x,
                    y,
                    False,
                    spot.get("layer") == "secret",
                )
            )
    return out


# --- prompts --------------------------------------------------------------------------------------


def _look(ctx: _Data, config: TierConfig, key: str, dm: bool, *, brief: bool = False) -> str:
    """PLAYER: the first two sentences of the place's Scene Images look (interior on a cutaway),
    else the map's public note. DM: the same, then the description and the DM sections that say
    what the place looks like, without any sentence naming a person."""
    visual = ctx.visual(key)
    text = ""
    if visual is not None:
        text = (visual.interior if config.cutaway else visual.exterior) or visual.exterior
    item = ctx.item(key)
    if brief and (dm or _on_player_map(item)):
        # A city seen from far away: what the place looks like in ONE sentence, nothing else.
        place = ctx.places.get(key)
        source = text or (place.description if dm and place is not None else "")
        short = first_sentences(strip_people(ctx, source) if dm else source, 1, 200)
        return short or str(item.get("public_note", ""))
    if dm:
        base = first_sentences(text) if text else ""
        place = ctx.places.get(key)
        extra: list[str] = []
        if place is not None:
            if place.description and place.description not in base:
                extra.append(place.description)
            for section in ctx.sections.get(place.id, []):
                if section.visibility == "mj" and section.title in DM_SECTION_TITLES:
                    extra.append(section.text)
        out = " ".join(x for x in [base, *extra] if x)
        return strip_people(ctx, out) or str(item.get("public_note", ""))
    if not _on_player_map(item):
        return ""
    if text:
        return first_sentences(text)
    return str(item.get("public_note", ""))


def _altitude(ctx: _Data, tier_key: str) -> str:
    band = next(t for t in ctx.data.get("tiers", []) if t["key"] == tier_key).get("altitude")
    low, high = (round(float(v)) for v in (band or [0, 0]))
    return f"{low:,} m" if low == high else f"from {low:,} m to {high:,} m"


def _across(ctx: _Data, config: TierConfig) -> list[str]:
    """The staircase and the cables: the across-the-tiers nodes at the ends of ladder / cable
    links whose altitude lies in the frame (never on a cutaway)."""
    if config.cutaway:
        return []
    lines: list[str] = []
    ways = (config.fabric or {}).get("ways", [])
    if ways:
        # A tier with a Street Plan: the staircase and the cables are where the plan draws them.
        for kind, line in (("stair", LADDER_LINE), ("cable", CABLE_LINE)):
            points = [p for way in ways if way["kind"] == kind for p in way["points"]]
            if points:
                px = sum(p[0] for p in points) / len(points) / 100
                third = GRID_COLS[min(2, int(px * 3))]
                lines.append(line.format(where=ACROSS_WHERE.format(third=third, px=_pct(px))))
        return lines
    low, high = config.frame[2], config.frame[3]
    for kind, line in (("ladder", LADDER_LINE), ("cable", CABLE_LINE)):
        ends: set[str] = set()
        for link in ctx.data.get("links", []):
            if link.get("kind") == kind and link.get("layer", "") != "secret":
                ends |= {link["from"], link["to"]}
        nodes = [
            ctx.nodes[k]
            for k in sorted(ends)
            if k in ctx.nodes
            and not ctx.nodes[k].get("tier")
            and ctx.nodes[k].get("layer", "") != "secret"
            and low <= ctx.nodes[k]["y"] <= high
        ]
        if not nodes:
            continue
        x = sum(n["x"] for n in nodes) / len(nodes)
        px = config.pos(x, low)[0]
        third = GRID_COLS[min(2, int(px * 3))]
        lines.append(line.format(where=ACROSS_WHERE.format(third=third, px=_pct(px))))
    return lines


def _features(ctx: _Data, config: TierConfig, dm: bool) -> list[str]:
    out: list[str] = []
    for label in ctx.data.get("labels", []):
        if label.get("tier") != config.tier or label.get("x") is None:
            continue
        if not dm and not _on_player_map(label):
            continue
        text = _squash(label["text"])
        if dm and (_names_a_person(ctx, text) or "spies" in text.casefold()):
            continue  # a label about people is not a thing to paint
        px, py = config.pos(float(label["x"]), float(label["y"]))
        where = FEATURE_WHERE.format(cell=cell(px, py), px=_pct(px), py=_pct(py))
        out.append(FEATURE_LINE.format(where=where, text=text[0].lower() + text[1:]))
    return out


def _hidden_lines(
    ctx: _Data, config: TierConfig, entries: list[_Entry], *, brief: bool = False
) -> list[str]:
    lines: list[str] = []
    for entry in (e for e in entries if e.rank == "important" and not e.player):
        look = _look(ctx, config, entry.key, True, brief=brief)
        line = HIDDEN_LANDMARK_LINE.format(
            cell=cell(entry.x, entry.y), px=_pct(entry.x), py=_pct(entry.y), look=look
        )
        lines.append(line.strip())
    for entry in entries:
        if entry.rank != "minor" or entry.player or not entry.key:
            continue
        place = ctx.places.get(entry.key)
        text = strip_people(ctx, place.description) if place is not None else ""
        if brief:
            text = first_sentences(text, 1, 160)
        line = HIDDEN_PLACE_LINE.format(
            cell=cell(entry.x, entry.y), px=_pct(entry.x), py=_pct(entry.y), text=text
        )
        lines.append(line.strip())
    for text in config.dm_texts:
        entry = next((e for e in entries if e.id == marker_id("", text)), None)
        spot = next((s for s in ctx.text_spots if s.get("text") == text), None)
        if entry is None or spot is None:
            continue
        note = _clean_note(ctx, spot.get("note", ""))
        line = HIDDEN_TEXT_LINE.format(
            text=text[0].upper() + text[1:],
            cell=cell(entry.x, entry.y),
            px=_pct(entry.x),
            py=_pct(entry.y),
            note=first_sentences(note, 1, 160) if brief else note,
        )
        lines.append(line.strip())
    for link in ctx.data.get("links", []):
        if link.get("layer") != "secret":
            continue
        ends = [link["from"], link["to"]]
        if not any(ctx.nodes.get(e, {}).get("tier") == config.tier for e in ends):
            continue
        spots: list[str] = []
        for end in ends:
            node = ctx.nodes.get(end, {})
            if node.get("tier") == config.tier:
                ex, ey = _plan_xy(config, end, *_node_xy(ctx, config, end))
                spots.append(GALLERY_END.format(cell=cell(ex, ey), px=_pct(ex), py=_pct(ey)))
            else:
                edge = "top" if float(node.get("y", 0)) > config.frame[3] else "bottom"
                spots.append(GALLERY_EDGE.format(edge=edge))
        line = HIDDEN_GALLERY_LINE.format(
            start=spots[0], end=spots[1], note=_clean_note(ctx, link.get("note", ""))
        )
        lines.append(line.strip())
    return lines


def _city_size(ctx: _Data, config: TierConfig) -> str:
    """The measures of a built tier: its rise is the tier's altitude band, its width follows
    from the rise (a slope seen at forty-five degrees in a wide picture: about twice the rise)."""
    band = next(t for t in ctx.data.get("tiers", []) if t["key"] == config.tier).get("altitude")
    low, high = (float(v) for v in (band or [0, 0]))
    rise = max(200, round((high - low) / 50) * 50)
    width = max(400, round(rise * 2 / 100) * 100)
    return CITY_SIZE.format(
        altitude=_altitude(ctx, config.tier),
        rise=rise,
        width=width,
        across=width // HOUSE_WIDTH // 10 * 10,
        up=max(10, rise // 20 // 5 * 5),
        landmark=width // 20,
    )


def _fabric_lines(config: TierConfig, *, city: bool = False) -> list[str]:
    """What the painter is told about the anonymous city around the landmarks: the fabric's
    own sentence, the scale, then one line per KIND of quarter with the parts it fills. Generic
    and public (checked at import), the same in the DM and the player prompt."""
    fabric = config.fabric or {}
    if not fabric.get("prompt") and not fabric.get("quarters"):
        return []
    built = any(q["kind"] in tier_fabric.BUILT_KINDS for q in fabric.get("quarters", []))
    scale = FABRIC_SCALE if built and not city else ""
    lines = [text for text in (fabric.get("prompt", ""), scale) if text]
    cells: dict[str, list[str]] = {}
    for quarter in fabric.get("quarters", []):
        px = (quarter["u"] + quarter["w"] / 2) / 100
        py = (quarter["v"] + quarter["h"] / 2) / 100
        found = cells.setdefault(quarter["kind"], [])
        where = cell(px, py)
        if where not in found:
            found.append(where)
    for kind, where in cells.items():
        phrase = FABRIC_KIND_PHRASES.get(kind)
        if phrase:
            lines.append(FABRIC_KIND_LINE.format(phrase=phrase, cells=", the ".join(where)))
    return lines


def _art_direction(db: Session) -> str:
    settings = db.get(SceneSettings, 1)
    return _squash(settings.art_direction) if settings is not None else ""


def compose(db: Session, row: PlaceMap, config: TierConfig, version: str) -> str:
    """The prompt text, WITHOUT the guards (see `build_prompt`)."""
    ctx = _load(db, row)
    return _compose(db, ctx, config, version)


def _compose(db: Session, ctx: _Data, config: TierConfig, version: str) -> str:
    dm = version == "dm"
    tier_visual = ctx.visual(config.tier)
    tier_text = ""
    if tier_visual is not None:
        tier_text = tier_visual.interior if config.cutaway else tier_visual.exterior
    tier_lines: list[str] = []
    if tier_text:
        tier_lines.append(LOOK_LINE.format(text=_squash(tier_text)))
    style = tier_visual.style if tier_visual is not None else ""
    if not style and ctx.row.place is not None:
        city = ctx.visuals.get(ctx.row.place.id)
        style = city.style if city is not None else ""
    if style:
        tier_lines.append(STYLE_OF_TIER.format(text=style))
    public_note = tier_data(ctx.row, config.tier).get("public_note", "")
    if public_note:
        tier_lines.append(public_note)
    view = VIEW_CUTAWAY if config.cutaway else VIEW_OBLIQUE
    built = any(
        q["kind"] in tier_fabric.BUILT_KINDS for q in (config.fabric or {}).get("quarters", [])
    )
    # A built tier seen from outside is painted as a whole city: size first, then the fabric,
    # then the notable places in one sentence each.
    # Only a tier with rows of houses: hamlets scattered in a forest are not « 300 roofs ».
    dense = any(q["kind"] == "housing" for q in (config.fabric or {}).get("quarters", []))
    city = built and dense and not config.cutaway
    across = _across(ctx, config)
    # The free labels sit at City Map positions and read as captions (they came back painted
    # as writing): a tier with a city fabric describes its ground in the fabric section instead.
    features = [] if config.fabric else _features(ctx, config, dm)
    fabric = _fabric_lines(config, city=city)
    tier_block = "\n".join([TIER_HEADER.format(altitude=_altitude(ctx, config.tier)), *tier_lines])
    if city:
        sections = [
            CITY_TASK.format(view_phrase=view, ratio=config.ratio),
            _city_size(ctx, config),
            "\n".join([FABRIC_HEADER, *fabric]),
            NO_LETTERS,
            CITY_STYLE_LINE,
            tier_block,
        ]
        if across:
            sections.append("\n".join([ACROSS_HEADER, *across]))
    else:
        sections = [TASK.format(view_phrase=view, ratio=config.ratio), NO_LETTERS, STYLE_LINE]
        sections.append(tier_block)
        if across:
            sections.append("\n".join([ACROSS_HEADER, *across]))
        if features:
            sections.append("\n".join([FEATURES_HEADER, *features]))
        if fabric:
            sections.append("\n".join([FABRIC_HEADER, *fabric]))
    entries = _entries(ctx, config, version)
    landmarks = [
        LANDMARK_LINE.format(
            n=n,
            cell=cell(e.x, e.y),
            px=_pct(e.x),
            py=_pct(e.y),
            look=_look(ctx, config, e.key, dm, brief=city),
        ).strip()
        for n, e in enumerate((e for e in entries if e.rank == "important" and e.player), 1)
    ]
    header = CITY_LANDMARKS_HEADER if city else LANDMARKS_HEADER
    sections.append("\n".join([header, *landmarks]))
    if dm:
        hidden = _hidden_lines(ctx, config, entries, brief=city)
        if hidden:
            sections.append("\n".join([DM_HEADER, *hidden]))
    # The Scene Images art direction is a photorealistic film look (« no line work »): it fights
    # the painted-map style, so a tier with a city fabric leaves it out.
    art = "" if config.fabric else _art_direction(db)
    if art:
        sections.append(f"{ART_HEADER}\n{art}")
    rules = (CITY_RULE, *RULES) if city else RULES
    sections.append("\n".join([RULES_HEADER, *rules]))
    return "\n\n".join(sections)


def non_player_texts(data: dict[str, Any], places: dict[str, Place]) -> list[str]:
    """The label / text of every item NOT on the player map: never in a player prompt."""
    out: list[str] = []
    for node in data.get("nodes", []):
        if not _on_player_map(node):
            out.append(node.get("label") or node["key"])
    for spot in data.get("spots", []):
        if not _on_player_map(spot):
            place = places.get(spot.get("key") or "")
            out.append(spot.get("text") or (place.name if place else spot.get("key", "")))
    for label in data.get("labels", []):
        if not _on_player_map(label):
            out.append(label["text"])
    return [text for text in out if text]


def player_leaks(db: Session, ctx: _Data, text: str) -> list[str]:
    """What a player prompt must never hold: NPC names, forbidden words, non-player items."""
    hits = [word for word in PLAYER_FORBIDDEN if word.casefold() in text.casefold()]
    hits += [name for name, pattern in ctx.people if pattern.search(text)]
    hits += [item for item in non_player_texts(ctx.data, ctx.places) if item in text]
    return list(dict.fromkeys(hits))


def build_prompt(db: Session, row: PlaceMap, config: TierConfig, version: str) -> ScenePrompt:
    """The prompt of one picture, after its guard (raises `TierMapError`)."""
    if version not in TIER_MAP_VERSIONS:
        raise TierMapError("bad_version")
    ctx = _load(db, row)
    text = _compose(db, ctx, config, version)
    if version == "player":
        leaks = player_leaks(db, ctx, text)
        if leaks:
            raise TierMapError("not_player_safe", ", ".join(leaks))
    else:
        named = [
            name for sentence in SENTENCE_RE.split(text) if (name := _names_a_person(ctx, sentence))
        ]
        if named:
            raise TierMapError("not_people_safe", ", ".join(dict.fromkeys(named)))
    return ScenePrompt(text)


# --- rows, guarded submit and jobs ----------------------------------------------------------------


def get_picture(db: Session, row: PlaceMap, tier_key: str, version: str) -> TierMapImage | None:
    return db.scalar(
        select(TierMapImage).where(
            TierMapImage.map_id == row.id,
            TierMapImage.tier_key == tier_key,
            TierMapImage.version == version,
        )
    )


def pictures(db: Session, row: PlaceMap) -> dict[tuple[str, str], TierMapImage]:
    rows = db.scalars(select(TierMapImage).where(TierMapImage.map_id == row.id)).all()
    return {(p.tier_key, p.version): p for p in rows}


def has_picture(picture: TierMapImage | None) -> bool:
    return picture is not None and bool(picture.image_sha256)


def is_stale(picture: TierMapImage) -> bool:
    started = picture.requested_at or picture.created_at
    return picture.status == "pending" and utcnow() - started > scenes.STALE_AFTER


def effective_status(picture: TierMapImage | None) -> str:
    """`none` (never asked), `pending`, `done` or `failed` (a pending job that never ended)."""
    if picture is None:
        return "none"
    return "failed" if is_stale(picture) else picture.status


def poll_key(picture: TierMapImage | None) -> str:
    if picture is None:
        return "none"
    return f"{picture.id}-{effective_status(picture)}-{picture.image_sha256[:8]}"


def versions_of(row: PlaceMap, tier_key: str) -> tuple[str, ...]:
    """A tier that is not on the player map has no player picture."""
    return ("dm", "player") if tier_is_public(row, tier_key) else ("dm",)


def missing(db: Session, row: PlaceMap) -> list[tuple[str, str]]:
    """(tier, version) of every picture without a picture that is not being made now."""
    found = pictures(db, row)
    out: list[tuple[str, str]] = []
    for config in tier_configs(row):
        for version in versions_of(row, config.tier):
            picture = found.get((config.tier, version))
            if has_picture(picture) or effective_status(picture) == "pending":
                continue
            out.append((config.tier, version))
    return out


def submit(
    db: Session,
    row: PlaceMap,
    tier_key: str,
    version: str,
    *,
    settings: Settings | None = None,
) -> tuple[TierMapImage, bool]:
    """Ask for one picture. Returns (row, created): only a created request needs a job.

    The ONLY way a paid tier picture starts: refused before anything when no API key is set,
    when the prompt fails its guard, or for an unknown tier / version; a picture already being
    made is returned with `created = False`. The other version is never touched.
    """
    settings = settings or get_settings()
    if not scenes.is_configured(settings):
        raise TierMapError("not_configured")
    if version not in TIER_MAP_VERSIONS or version not in versions_of(row, tier_key):
        raise TierMapError("bad_version")
    config = tier_config(row, tier_key)
    if config is None:
        raise TierMapError("unknown_tier")
    picture = get_picture(db, row, tier_key, version)
    if picture is not None and picture.status == "pending" and not is_stale(picture):
        return picture, False
    prompt = build_prompt(db, row, config, version)
    if picture is None:
        picture = TierMapImage(map_id=row.id, tier_key=tier_key, version=version)
        db.add(picture)
    picture.status = "pending"
    picture.error = ""
    if not has_picture(picture):
        # A row that already holds a picture keeps the prompt, ratio and model that picture was
        # painted with until the new one is stored (`_run`): a failed regeneration must leave
        # the old picture with ITS prompt, or the page would place its markers for the new one.
        picture.prompt = prompt.text
        picture.ratio = config.ratio
        picture.model = settings.gemini_image_model[:80]
    picture.requested_at = utcnow()
    db.commit()
    return picture, True


def _webp(image: Image.Image, quality: int) -> bytes:
    output = io.BytesIO()
    image.save(output, "WEBP", quality=quality, method=5)
    return output.getvalue()


def store_picture(picture: TierMapImage, data: bytes) -> None:
    """Put a picture on a row (no crop: positions are fractions of the whole picture). Long side
    `LONG_SIDE`, a thumbnail, `done`, and NO nudges: the landmarks of a new picture moved."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            source.load()
            image = source.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise SceneGenerationError("no_image", "The image data was not valid.") from exc
    if max(image.size) > LONG_SIDE:
        image.thumbnail((LONG_SIDE, LONG_SIDE), Image.Resampling.LANCZOS)
    thumbnail = image.copy()
    thumbnail.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE), Image.Resampling.LANCZOS)
    encoded = _webp(image, IMAGE_QUALITY)
    picture.image = encoded
    picture.thumbnail = _webp(thumbnail, THUMBNAIL_QUALITY)
    picture.width, picture.height = image.size
    picture.image_sha256 = hashlib.sha256(encoded).hexdigest()
    picture.status = "done"
    picture.error = ""
    picture.nudges = {}
    picture.generated_at = utcnow()


def _error_of(exc: SceneGenerationError) -> tuple[str, bool]:
    """(message, spending cap reached)."""
    if exc.code == "http_error" and exc.detail.startswith("HTTP 429"):
        return SPENDING_CAP, True
    return exc.message, False


def _regeneration_request(db: Session, picture: TierMapImage) -> tuple[str, str, str]:
    """(prompt, ratio, model) of a regeneration: built when the job runs, because the row keeps
    what its current picture was painted with until the new picture is stored."""
    row = db.get(PlaceMap, picture.map_id)
    config = tier_config(row, picture.tier_key) if row is not None else None
    if row is None or config is None:
        raise SceneGenerationError("no_image", "This tier is no longer on the map.")
    prompt = build_prompt(db, row, config, picture.version).text
    return prompt, config.ratio, get_settings().gemini_image_model[:80]


def _run(db: Session, picture_id: int, source: TierImageSource | None) -> bool:
    """Generate one pending picture. Returns False when Google said the spending cap is reached."""
    picture = db.get(TierMapImage, picture_id)
    if picture is None or picture.status != "pending":
        return True
    client: GeminiImageClient | None = None
    try:
        prompt, ratio, model = picture.prompt, picture.ratio, picture.model
        if has_picture(picture):
            prompt, ratio, model = _regeneration_request(db, picture)
        if source is None:
            client = GeminiImageClient.from_settings(get_settings())
            source = client
        generated = source.generate(ScenePrompt(prompt), aspect_ratio=ratio, image_size=IMAGE_SIZE)
        store_picture(picture, generated.data)
        picture.prompt, picture.ratio, picture.model = prompt, ratio, model
    except SceneGenerationError as exc:
        db.rollback()
        message, capped = _error_of(exc)
        _fail(db, picture_id, message)
        return not capped
    except Exception:
        logger.exception("Tier map picture %s failed", picture_id)
        db.rollback()
        _fail(db, picture_id, "The image could not be processed.")
        return True
    finally:
        if client is not None:
            client.close()
    db.commit()
    return True


def _fail(db: Session, picture_id: int, error: str) -> None:
    """The job failed: the error is kept, and so is the previous picture."""
    picture = db.get(TierMapImage, picture_id)
    if picture is None:
        return
    picture.status = "failed"
    picture.error = error[:2000]
    db.commit()


def run_tier_job(picture_id: int, source: TierImageSource | None = None) -> None:
    """Background task: generate one picture (own session)."""
    with get_session_factory()() as db:
        _run(db, picture_id, source)


def run_missing_job(picture_ids: Iterable[int], source: TierImageSource | None = None) -> None:
    """Background task: several pictures ONE AT A TIME. At the first « spending cap » answer
    the pictures not started yet are given up: a row without picture is deleted (back to « not
    generated yet »), so the DM does not see a wall of failures."""
    ids = list(picture_ids)
    with get_session_factory()() as db:
        for n, picture_id in enumerate(ids):
            if _run(db, picture_id, source):
                continue
            for rest in ids[n + 1 :]:
                picture = db.get(TierMapImage, rest)
                if picture is None or picture.status != "pending":
                    continue
                if has_picture(picture):
                    picture.status = "done"
                else:
                    db.delete(picture)
            db.commit()
            return


def load_picture(
    db: Session, row: PlaceMap, tier_key: str, version: str, data: bytes, prompt: str
) -> tuple[TierMapImage, str]:
    """Put a picture made elsewhere on a row (the `load-tier-images` CLI; no Google call).
    Returns (row, outcome) with outcome created / updated / unchanged (by picture sha256)."""
    config = tier_config(row, tier_key)
    if config is None:
        raise TierMapError("unknown_tier")
    if version not in versions_of(row, tier_key):
        raise TierMapError("bad_version")
    picture = get_picture(db, row, tier_key, version)
    outcome = "updated"
    if picture is None:
        picture = TierMapImage(map_id=row.id, tier_key=tier_key, version=version)
        db.add(picture)
        outcome = "created"
    probe = TierMapImage()
    store_picture(probe, data)
    if picture.image_sha256 == probe.image_sha256 and picture.prompt == prompt:
        return picture, "unchanged"
    store_picture(picture, data)
    picture.prompt = prompt
    picture.ratio = config.ratio
    picture.requested_at = picture.requested_at or utcnow()
    return picture, outcome


# --- markers and nudges ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MarkerView:
    id: str
    key: str
    label: str
    href: str | None
    tooltip: str
    x: float  # 0..1 of the picture
    y: float
    rank: str
    dm_only: bool
    secret: bool
    moved: bool

    @property
    def important(self) -> bool:
        return self.rank == "important"

    def at(self, width: float, height: float) -> tuple[float, float]:
        return round(self.x * width, 1), round(self.y * height, 1)


def markers(
    db: Session,
    row: PlaceMap,
    config: TierConfig,
    version: str,
    *,
    viewer: Viewer | None = None,
    secrets: bool = False,
    nudges: dict[str, Any] | None = None,
    plan: bool = True,
) -> list[MarkerView]:
    """The markers of a picture, vignettes first. DM: every item of that version, the secret
    layer only with `secrets`; player (`viewer.dm` false): only player items, their public
    label and note, links only to reachable places."""
    viewer = viewer or Viewer(dm=True)
    player = not viewer.dm
    if player:
        version = "player"
    ctx = _load(db, row)
    links = place_maps._Links(db, viewer)
    entries = _entries(ctx, config, version, plan=plan)
    people: dict[int, tuple[str, ...]] = {}
    if not player:
        ids = {ctx.places[e.key].id for e in entries if e.key in ctx.places}
        people = place_maps._people(db, ids)
    out: list[MarkerView] = []
    for entry in entries:
        if entry.secret and (player or not secrets):
            continue
        if player and not entry.player:
            continue
        item = ctx.item(entry.key) if entry.key else {}
        place = ctx.places.get(entry.key)
        if entry.key:
            name = ctx.name_of(entry.key)
            label = (item.get("public_label") or item.get("label") or name) if player else name
        else:
            spot = next((s for s in ctx.text_spots if s.get("text") == entry.text), {})
            item = spot
            name = label = entry.text
        if player:
            tip = place_maps._player_tooltip(label, item.get("public_note", ""))
        else:
            tip = place_maps._tooltip(
                name,
                place.location if place is not None else "",
                people.get(place.id, ()) if place is not None else (),
                bool(item.get("stated", True)),
                item.get("note", ""),
                item.get("basis", ""),
            )
        x, y = entry.x, entry.y
        moved = False
        nudge = (nudges or {}).get(entry.id)
        if isinstance(nudge, list) and len(nudge) == 2:
            x, y, moved = float(nudge[0]), float(nudge[1]), True
        out.append(
            MarkerView(
                id=entry.id,
                key=entry.key,
                label=label,
                href=links.href(place) if place is not None else None,
                tooltip=tip,
                x=x,
                y=y,
                rank=entry.rank,
                dm_only=not entry.player,
                secret=entry.secret,
                moved=moved,
            )
        )
    out.sort(key=lambda m: (not m.important,))
    return out


def marker_ids(db: Session, row: PlaceMap, config: TierConfig, version: str) -> set[str]:
    return {e.id for e in _entries(_load(db, row), config, version)}


def set_nudge(db: Session, picture: TierMapImage, marker: str, x: float, y: float) -> None:
    """The DM put a marker on its painted landmark: x, y in 0..100 of the picture."""
    nudges = dict(picture.nudges or {})
    nudges[marker] = [round(min(max(x, 0), 100) / 100, 3), round(min(max(y, 0), 100) / 100, 3)]
    picture.nudges = nudges
    db.commit()


def clear_nudge(db: Session, picture: TierMapImage, marker: str = "") -> None:
    """Put one marker back where the map data puts it, or every marker (`marker` empty)."""
    if marker:
        nudges = dict(picture.nudges or {})
        nudges.pop(marker, None)
        picture.nudges = nudges
    else:
        picture.nudges = {}
    db.commit()


# --- links from the City Map and the page ---------------------------------------------------------


def dm_href(place: Place, tier_key: str) -> str:
    return f"/mj/lieux/{place.key}/plan/{tier_key}"


def player_href(place: Place, tier_key: str) -> str:
    return f"/joueur/lieux/{place.key}/plan/{tier_key}"


def player_can_open(db: Session, row: PlaceMap, tier_key: str) -> bool:
    """A player opens a tier map once the City Map is given, the tier is on the player map and
    its PLAYER picture exists."""
    if not place_maps.is_given(row) or tier_config(row, tier_key) is None:
        return False
    if not tier_is_public(row, tier_key):
        return False
    return has_picture(get_picture(db, row, tier_key, "player"))


def tier_links(
    db: Session, row: PlaceMap, place: Place, *, player: bool, preview: bool = False
) -> dict[str, str]:
    """tier key -> its illustrated map, for the City Map page. DM: every tier map; player (or
    the DM's player preview, pointing at `?vue=joueur`): the public tiers whose PLAYER picture
    exists, and only once the map is given (the preview shows them before)."""
    if not player and not preview:
        return {c.tier: dm_href(place, c.tier) for c in tier_configs(row)}
    if player and not place_maps.is_given(row):
        return {}
    found = pictures(db, row)
    return {
        c.tier: (player_href(place, c.tier) if player else dm_href(place, c.tier) + "?vue=joueur")
        for c in tier_configs(row)
        if tier_is_public(row, c.tier) and has_picture(found.get((c.tier, "player")))
    }


@dataclass
class VersionCard:
    version: str
    label: str
    status: str  # none | pending | done | failed
    error: str
    generated_at: "datetime | None"
    prompt: str
    prompt_problem: str
    poll_key: str
    has_picture: bool
    # The picture was painted before the tier had a city fabric: `next_prompt` is what a
    # regeneration would send (never sent by itself).
    outdated: bool = False
    next_prompt: str = ""


@dataclass
class TierPage:
    place: Place
    row: PlaceMap
    config: TierConfig
    name: str
    altitude: str
    version: str
    player: bool
    picture: TierMapImage | None
    image_url: str
    width: int
    height: int
    markers: list[MarkerView]
    overlay_height: float
    secrets: bool
    has_secrets: bool
    names: bool
    move: str
    crumbs: list[tuple[str, str]]
    previous: tuple[str, str] | None
    following: tuple[str, str] | None
    cards: list[VersionCard] = field(default_factory=list)
    missing_count: int = 0
    configured: bool = True
    dm_missing: bool = False
    # The drawn Street Plan (None when the tier has no fabric) and its own markers, at the
    # plan positions; `focus` = the place key a place page asked to point at.
    plan: tier_fabric.FabricView | None = None
    plan_markers: list[MarkerView] = field(default_factory=list)
    focus: str = ""
    _places: dict[str, dict[str, LabelPlace]] = field(default_factory=dict, repr=False)

    def label_place(self, marker: MarkerView) -> LabelPlace:
        """Where the name of a marker of the painted picture is written (no two names of
        the picture overlap; `place_labels`)."""
        if "picture" not in self._places:
            ordered = self.vignettes + self.dots
            self._places["picture"] = place_labels(
                [
                    (
                        m.id,
                        self.mark_x(m),
                        self.mark_y(m),
                        m.label,
                        self.label_left(m),
                        m.important or self.names,
                    )
                    for m in ordered
                ],
                total=OVERLAY_WIDTH,
                char=LABEL_CHAR,
                gap=18,
            )
        return self._places["picture"][marker.id]

    def plan_label_place(self, marker: MarkerView) -> LabelPlace:
        """The same on the Street Plan, whose own labels (quarters, ways, features) are kept
        clear too."""
        if "plan" not in self._places:
            fixed: list[LabelBox] = []
            if self.plan is not None:
                texts = [(q.x, q.y, q.label) for q in self.plan.quarters if q.label]
                texts += [(w.x, w.y - 5, w.label) for w in self.plan.ways if w.label]
                texts += [(f.x, f.y - 7, f.label) for f in self.plan.features if f.label]
                fixed = [_name_box(x, y, "middle", label, PLAN_NOTE_CHAR) for x, y, label in texts]
            ordered = self.plan_vignettes + self.plan_dots
            self._places["plan"] = place_labels(
                [
                    (
                        m.id,
                        self.plan_x(m),
                        self.plan_y(m),
                        m.label,
                        self.plan_label_left(m),
                        m.important or self.names or m.key == self.focus,
                    )
                    for m in ordered
                ],
                total=tier_fabric.WIDTH,
                char=PLAN_LABEL_CHAR,
                gap=14,
                fixed=fixed,
            )
        return self._places["plan"][marker.id]

    @property
    def plan_dots(self) -> list[MarkerView]:
        return [m for m in self.plan_markers if not m.important and m.key != self.focus]

    @property
    def plan_vignettes(self) -> list[MarkerView]:
        return [m for m in self.plan_markers if m.important or m.key == self.focus]

    def plan_x(self, marker: MarkerView) -> float:
        return round(marker.x * tier_fabric.WIDTH, 1)

    def plan_y(self, marker: MarkerView) -> float:
        return round(marker.y * (self.plan.height if self.plan else 0), 1)

    def plan_label_left(self, marker: MarkerView) -> bool:
        x = self.plan_x(marker)
        return _label_side(
            x >= LABEL_RIGHT_LIMIT, x, marker.label, tier_fabric.WIDTH, PLAN_LABEL_CHAR
        )

    @property
    def vignettes(self) -> list[MarkerView]:
        return [m for m in self.markers if m.important]

    @property
    def dots(self) -> list[MarkerView]:
        return [m for m in self.markers if not m.important]

    @property
    def base(self) -> str:
        if self.player:
            return player_href(self.place, self.config.tier)
        return dm_href(self.place, self.config.tier)

    def url(self, **changes: str) -> str:
        """This page with some query values changed ('' removes one)."""
        values = {
            "vue": "joueur" if self.version == "player" and not self.player else "",
            "secrets": "1" if self.secrets else "",
            "noms": "1" if self.names else "",
            "deplacer": self.move,
        }
        values.update(changes)
        query = "&".join(f"{k}={v}" for k, v in values.items() if v)
        return f"{self.base}?{query}" if query else self.base

    def mark_x(self, marker: MarkerView) -> float:
        return round(marker.x * OVERLAY_WIDTH, 1)

    def mark_y(self, marker: MarkerView) -> float:
        return round(marker.y * self.overlay_height, 1)

    def label_left(self, marker: MarkerView) -> bool:
        """Write the label on the left of its marker: near the right edge, when another
        landmark sits just right of it on the same line (its label would run over it), or
        when the name is too long to stay inside the picture on the right."""
        x, y = self.mark_x(marker), self.mark_y(marker)
        if x >= LABEL_RIGHT_LIMIT:
            left = True
        elif x < LABEL_ROOM:
            left = False
        else:
            left = any(
                0 < self.mark_x(other) - x < LABEL_ROOM and abs(self.mark_y(other) - y) < LABEL_LINE
                for other in self.vignettes
                if other.id != marker.id
            )
        return _label_side(left, x, marker.label, OVERLAY_WIDTH, LABEL_CHAR)


def tier_page(
    db: Session,
    place: Place,
    row: PlaceMap,
    tier_key: str,
    *,
    viewer: Viewer,
    version: str = "dm",
    secrets: bool = False,
    names: bool = False,
    move: str = "",
    focus: str = "",
) -> TierPage | None:
    """The page of one tier map; None = 404 (no such tier map)."""
    config = tier_config(row, tier_key)
    if config is None:
        return None
    player = not viewer.dm
    if player or version not in versions_of(row, tier_key):
        version = "player" if player else "dm"
    secrets = secrets and not player and version == "dm"
    picture = get_picture(db, row, tier_key, version)
    shown = picture if has_picture(picture) else None
    width = shown.width if shown is not None else 1600
    height = shown.height if shown is not None else 900
    nudges = shown.nudges if shown is not None else {}
    marker_viewer = viewer if player or version == "dm" else Viewer(dm=False)
    marks = markers(
        db,
        row,
        config,
        version,
        viewer=marker_viewer,
        secrets=secrets,
        nudges=nudges,
        plan=shown is None or painted_for_plan(shown.prompt),
    )
    plan_marks: list[MarkerView] = []
    plan = None
    if config.fabric:
        plan_marks = markers(db, row, config, version, viewer=marker_viewer, secrets=secrets)
        plan = tier_fabric.build(config.fabric, config.ratio, [(m.x, m.y) for m in plan_marks])
    tier = tier_data(row, tier_key)
    tier_place = db.scalar(select(Place).where(Place.key == tier_key))
    name = str(tier.get("name") or (tier_place.name if tier_place else tier_key))
    if player:
        url = f"{player_href(place, tier_key)}/image"
    else:
        url = f"{dm_href(place, tier_key)}/image?version={version}"
    if shown is not None:
        url += ("&" if "?" in url else "?") + f"v={shown.image_sha256[:12]}"
    configs = tier_configs(row)
    if player:
        configs = [c for c in configs if player_can_open(db, row, c.tier)]
    index = next((i for i, c in enumerate(configs) if c.tier == tier_key), None)
    tiers = {t["key"]: t for t in (row.data or {}).get("tiers", [])}
    href = player_href if player else dm_href

    def neighbour(i: int) -> tuple[str, str] | None:
        if index is None or not 0 <= i < len(configs):
            return None
        other = configs[i].tier
        return str(tiers.get(other, {}).get("name", other)), href(place, other)

    root = "/joueur" if player else "/mj"
    city_map = f"{root}/lieux/{place.key}/plan"
    crumbs = [("Profile", "/joueur/profil")] if player else [("Home", "/mj")]
    crumbs += [(place.name, place_maps.place_href(place.key))] if not player else []
    crumbs += [("City Map" if not player else "Map", city_map), (name, "")]
    page = TierPage(
        place=place,
        row=row,
        config=config,
        name=name,
        altitude=place_maps.altitude_label(tier.get("altitude") or [0, 0]),
        version=version,
        player=player,
        picture=shown,
        image_url=url,
        width=width,
        height=height,
        markers=marks,
        overlay_height=round(OVERLAY_WIDTH * height / max(width, 1), 1),
        secrets=secrets,
        has_secrets=not player
        and version == "dm"
        and any(e.secret for e in _entries(_load(db, row), config, "dm")),
        names=names,
        move=move if not player and shown is not None else "",
        crumbs=crumbs,
        previous=neighbour((index or 0) - 1) if index is not None else None,
        following=neighbour((index or 0) + 1) if index is not None else None,
        plan=plan,
        plan_markers=plan_marks,
        focus=focus if any(m.key == focus for m in plan_marks + marks) else "",
    )
    if not player:
        page.cards = version_cards(db, row, config)
        page.missing_count = len(missing(db, row))
        page.configured = scenes.is_configured()
        page.dm_missing = not has_picture(get_picture(db, row, tier_key, "dm"))
    return page


def version_cards(db: Session, row: PlaceMap, config: TierConfig) -> list[VersionCard]:
    cards: list[VersionCard] = []
    for version in versions_of(row, config.tier):
        picture = get_picture(db, row, config.tier, version)
        prompt, problem, next_prompt = "", "", ""
        outdated = bool(
            config.fabric
            and picture is not None
            and picture.prompt
            and not painted_for_plan(picture.prompt)
        )
        if picture is not None and picture.prompt:
            prompt = picture.prompt
        if not prompt or outdated:
            try:
                fresh = build_prompt(db, row, config, version).text
            except TierMapError as exc:
                problem = exc.message
            else:
                prompt, next_prompt = (prompt, fresh) if outdated else (fresh, "")
        cards.append(
            VersionCard(
                version=version,
                label=VERSION_LABELS[version],
                status=effective_status(picture),
                error=(picture.error if picture is not None else "")
                or (
                    "The picture took too long and was given up."
                    if picture and is_stale(picture)
                    else ""
                ),
                generated_at=picture.generated_at if picture is not None else None,
                prompt=prompt,
                prompt_problem=problem,
                poll_key=poll_key(picture),
                has_picture=has_picture(picture),
                outdated=outdated and has_picture(picture),
                next_prompt=next_prompt,
            )
        )
    return cards


# --- loading pictures made elsewhere (CLI `load-tier-images`) -------------------------------------

PICTURE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")


def nudges_from(
    db: Session,
    row: PlaceMap,
    config: TierConfig,
    version: str,
    positions: dict[str, tuple[float, float]],
    *,
    plan: bool = True,
) -> dict[str, list[float]]:
    """Nudges that put each marker where the picture's own prompt placed it, when the map data
    moved it since (`positions`: marker id -> (x, y) in 0..1, from the prompt's marker list)."""
    out: dict[str, list[float]] = {}
    for entry in _entries(_load(db, row), config, version, plan=plan):
        where = positions.get(entry.id)
        if where is None:
            continue
        x, y = float(where[0]), float(where[1])
        if abs(x - entry.x) > 0.002 or abs(y - entry.y) > 0.002:
            out[entry.id] = [round(x, 3), round(y, 3)]
    return out


def load_folder(
    db: Session,
    row: PlaceMap,
    folder: "Path",
    *,
    only: Iterable[str] = (),
    positions: dict[str, dict[str, dict[str, tuple[float, float]]]] | None = None,
    dry_run: bool = False,
) -> list["ImportLine"]:
    """Load `<tier key>-<dm|player>.<jpg|png|webp>` + `<same name>.prompt.txt` pictures.

    `only` = the picture names to load (`<tier key>-<version>`; empty = every picture found).
    `positions` = {tier: {version: {marker id: (x, y)}}}: the marker positions each picture was
    painted for; a marker the map data has moved since gets a nudge back onto its landmark.
    Idempotent (unchanged by picture sha256 and prompt). Nothing is written with `dry_run`.
    """
    from app.services.imports import ImportLine

    wanted = {name.strip() for name in only if name.strip()}
    lines: list[ImportLine] = []
    found: dict[str, Path] = {}
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in PICTURE_SUFFIXES and path.stem not in found:
            found[path.stem] = path
    for name in sorted(wanted - set(found)):
        lines.append(ImportLine("failed", f"picture {name}", "no picture file with that name"))
    for name, path in found.items():
        if wanted and name not in wanted:
            continue
        tier_key, _, version = name.rpartition("-")
        label = f"picture {name}"
        if version not in TIER_MAP_VERSIONS or tier_config(row, tier_key) is None:
            if wanted:
                lines.append(ImportLine("failed", label, "not <tier key>-<dm|player> of this map"))
            continue
        prompt_file = path.with_name(f"{name}.prompt.txt")
        if not prompt_file.is_file():
            lines.append(ImportLine("failed", label, f"{prompt_file.name} is missing"))
            continue
        try:
            picture, outcome = load_picture(
                db,
                row,
                tier_key,
                version,
                path.read_bytes(),
                prompt_file.read_text(encoding="utf-8").strip(),
            )
        except SceneGenerationError as exc:
            lines.append(ImportLine("failed", label, exc.message))
            continue
        detail = f"{picture.width} x {picture.height}"
        config = tier_config(row, tier_key)
        wanted_positions = ((positions or {}).get(tier_key) or {}).get(version) or {}
        if config is not None and wanted_positions:
            nudges = nudges_from(
                db,
                row,
                config,
                version,
                wanted_positions,
                plan=painted_for_plan(picture.prompt),
            )
            if outcome != "unchanged" or picture.nudges != nudges:
                picture.nudges = nudges
                outcome = "updated" if outcome == "unchanged" else outcome
            if nudges:
                count = len(nudges)
                detail += (
                    f", {count} marker{'' if count == 1 else 's'} set back on the painted landmark"
                )
        lines.append(ImportLine(outcome, label, detail))
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines


def positions_of(
    markers_json: dict[str, Any],
) -> dict[str, dict[str, dict[str, tuple[float, float]]]]:
    """Read a phase-A `markers.json` ({tier: {player: [...], dm: [...]}}) into `positions`."""
    out: dict[str, dict[str, dict[str, tuple[float, float]]]] = {}
    for tier_key, block in markers_json.items():
        if not isinstance(block, dict):
            continue
        for version in TIER_MAP_VERSIONS:
            items = block.get(version) or []
            out.setdefault(tier_key, {})[version] = {
                marker_id(item.get("key", ""), item.get("text", "")): (
                    float(item["x"]),
                    float(item["y"]),
                )
                for item in items
                if isinstance(item, dict) and "x" in item and "y" in item
            }
    return out
