"""Generated battle maps: formats, prompt builder, guarded submit, job, grid-exact storage.

DM only. A map is generated WITHOUT any grid; the app owns the squares (`cols` x `rows` of the
chosen format). Whatever comes back is centre-cropped to the exact cols:rows ratio, never
stretched, so the squares stay square.

A map is the ground the token figures (`battle_icons`) stand on: same photorealism and light,
and a parallel view where the ground is an exact plan while standing things show their front.
The look is fixed here (`MAP_LOOK`), like the figures' own: the art direction of the scenes
(film lens, dim light, vignette) is not sent, it would make the ground dark and blurred.

The prompt reads ONLY the scene tables (place visuals of the place, style lines of its
ancestors, looks of its child places), names, and what the DM types for that
map. It never reads gm_notes, `mj` fiche sections, stat blocks, dossiers or a place's
description/WA excerpt. Every sentence is a module constant.
"""

import hashlib
import io
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, Self

from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from app import text as text_tools
from app.config import Settings, get_settings
from app.db import get_session_factory
from app.models import Battle, BattleMap, Place, PlaceVisual, utcnow
from app.services.battle.battles import (
    MAP_LONG_SIDE,
    MAP_QUALITY,
    NAME_LENGTH,
    THUMBNAIL_QUALITY,
    THUMBNAIL_SIZE,
    EncodedMap,
    _webp,
    unique_label,
)
from app.services.scenes import scene_images as scenes
from app.services.scenes.scene_images import (
    Choice,
    Control,
    GeminiImageClient,
    GeneratedImage,
    SceneGenerationError,
    ScenePrompt,
)

logger = logging.getLogger(__name__)

SQUARE_FEET = 5
SQUARE_METERS = 1.5
NOTE_LIMIT = 2000
TITLE_LIMIT = 80
PLACE_MAPS_LIMIT = 12
UNFINISHED_MAPS_LIMIT = 6
FIRST_MAPS = 4  # « Your Maps »: shown before « See all »
NEARBY_MAPS_LIMIT = 12
FREE_NAME = "Custom map"
# Kinds drawn as a floor plan when nothing says otherwise.
INDOOR_KINDS = frozenset({"batiment", "niveau", "piece"})


# --- Formats ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MapFormat:
    """A grid size whose cols:rows ratio is exactly an aspect ratio the image API accepts."""

    cols: int
    rows: int
    ratio: str
    label: str

    @property
    def key(self) -> str:
        return f"{self.cols}x{self.rows}"

    @property
    def feet(self) -> tuple[int, int]:
        return self.cols * SQUARE_FEET, self.rows * SQUARE_FEET

    @property
    def meters(self) -> tuple[str, str]:
        return f"{self.cols * SQUARE_METERS:g}", f"{self.rows * SQUARE_METERS:g}"

    @property
    def summary(self) -> str:
        """The line of the size select: label, squares, metres."""
        width, height = self.meters
        return f"{self.label}: {self.cols} × {self.rows} squares ({width} × {height} m)"


# Aspect ratios of `response_format.aspect_ratio` used here (documented for the Gemini image
# models; only 16:9 was exercised by Scene Images). The centre-crop makes a wrong answer safe.
SUPPORTED_RATIOS = ("1:1", "3:2", "4:3", "16:9")
FORMATS = (
    MapFormat(16, 9, "16:9", "Small, wide"),
    MapFormat(20, 15, "4:3", "Medium"),
    MapFormat(24, 16, "3:2", "Medium, wide"),
    MapFormat(20, 20, "1:1", "Square"),
    MapFormat(30, 20, "3:2", "Large"),
    MapFormat(32, 18, "16:9", "Large, wide"),
)
DEFAULT_FORMAT = "24x16"
FORMAT_BY_KEY = {fmt.key: fmt for fmt in FORMATS}


def format_of(key: str) -> MapFormat:
    """The format of that key; nothing typed = the default; unknown = refused."""
    found = FORMAT_BY_KEY.get(key or DEFAULT_FORMAT)
    if found is None:
        raise SceneGenerationError("bad_value")
    return found


# --- Controls (fixed English phrases) -------------------------------------------------------------

MAP_INSIDE = (
    "Show the inside, with the roof and the ceiling taken off. The far wall, along the top of the "
    "picture, shows its front, about two squares high. The walls on the left and on the right are "
    "straight bands running straight down the picture, seen from their top. Inner walls and the "
    "wall nearest to the bottom edge are cut down to waist height, so they hide no floor."
)
MAP_OUTSIDE = (
    "Show the outside: the open ground around this place (street, square, yard or terrain). "
    "Buildings, cliffs and tall trees stand along the top edge, and along the left and right "
    "edges if the place needs them; buildings show their roof and the front below it. The bottom "
    "edge is open ground."
)
VIEW = Control(
    "view",
    "View",
    (Choice("inside", "Inside", MAP_INSIDE), Choice("outside", "Outside", MAP_OUTSIDE)),
)
HOUR = Control(
    "hour",
    "Time of day",
    (
        Choice("day", "Day", "Full daylight, soft and even, short soft shadows."),
        Choice(
            "dusk",
            "Dusk",
            "Dusk: the soft light from the upper left turns warm and golden, lamps and fires are "
            "lit; the ground stays well lit.",
        ),
        Choice(
            "night",
            "Night",
            "Night, as a film shows it: clear, soft, slightly blue moonlight from the upper left "
            "and small warm pools around lamps and fires. The ground keeps a middle brightness: "
            "every wall, door and obstacle is clearly readable.",
        ),
    ),
)
CONTROLS = (VIEW, HOUR)


@dataclass(frozen=True)
class MapOptions:
    view: str = ""
    hour: str = ""

    @classmethod
    def parse(cls, raw: Mapping[str, Any] | None) -> Self:
        raw = raw or {}
        values = {}
        for control in CONTROLS:
            value = raw.get(control.key, "")
            values[control.key] = value if isinstance(value, str) and control.get(value) else ""
        return cls(**values)

    def to_json(self) -> dict[str, Any]:
        return {key: value for key, value in (("view", self.view), ("hour", self.hour)) if value}

    def labels(self) -> list[tuple[str, str]]:
        return [
            (control.label, control.get(getattr(self, control.key)).label)  # type: ignore[union-attr]
            for control in CONTROLS
            if getattr(self, control.key)
        ]


# --- Prompt -------------------------------------------------------------------------------------

MAP_TASK = (
    "One photorealistic {ratio} picture of a real place, empty of life, seen from high above: the "
    "ground on which a tabletop role-playing battle is played. The place fills the picture from "
    "edge to edge. The game adds its own playing pieces and its own grid later; the picture shows "
    "only the place."
)
MAP_VIEWPOINT_HEADER = "VIEWPOINT (the most important instruction)"
MAP_VIEWPOINT_GROUND = (
    "The ground is an exact plan, undistorted: one step on the ground has the same length "
    "everywhere in the picture, across and down, at the top edge as at the bottom edge. A square "
    "courtyard is a true square, a round well a true circle, never an oval. Lines that are "
    "parallel in the place are parallel in the picture: left and right walls run straight down, "
    "they never lean or come closer together."
)
MAP_VIEWPOINT_HEIGHT = (
    "On that flat plan, everything that stands up (walls, furniture, rocks, trees) is seen from "
    "high above and in front: it shows its top and, just below it, a little of its front, the "
    "side turned towards the bottom edge of the picture. Upright lines go straight up the "
    "picture. Left and right sides are not seen. This is the same in the centre, at the edges "
    "and in the corners."
)
MAP_VIEWPOINT_LENS = (
    "It is a parallel projection, with no perspective: no vanishing point, no horizon, no sky, "
    "no wide-angle lens, nothing smaller because it is further away, no diagonal isometric "
    "layout. Everything is equally sharp."
)
MAP_SCALE_HEADER = "SCALE"
MAP_SCALE = (
    "The picture covers exactly {cols} squares across and {rows} squares down. Each square is "
    "5 feet (1.5 m) wide, so the whole picture shows an area of {width_ft} by {height_ft} feet "
    "({width_m} by {height_m} m), no more and no less."
)
MAP_SCALE_CUES = (
    "Sizes, measured in these squares: a door is one square wide and two high, a gate two or "
    "three wide; a chair or a barrel covers half a square and rises to half the height of a "
    "door; a table or a bed covers one square by two; a cart two by three; a tree trunk is half "
    "a square to one square thick. A grown human would cover one square and be a little lower "
    "than a door. Nothing is oversized."
)
MAP_NO_GRID = (
    "Do NOT draw the squares: no grid, no lines, no dots, no tick marks. Paving and floorboards "
    "are irregular, of mixed sizes, and never look like a grid of equal squares."
)
MAP_LOOK_HEADER = "LOOK (it decides the light and the brightness, whatever the location texts say)"
MAP_LOOK = (
    "Photorealistic, like a real film set of a big-budget live-action fantasy film: real stone, "
    "wood, earth, metal, cloth and leaves, worn and lived-in, natural colours."
)
MAP_LOOK_LIGHT = (
    "Soft, even, neutral light from the upper left over the whole picture, also indoors and "
    "underground. Short soft shadows fall to the lower right, with a soft dark contact shadow at "
    "the foot of every object. Lamps and fires add only small warm pools around them."
)
MAP_LOOK_GROUND = (
    "The ground is calm and of middle brightness, so that a dark figure and a pale figure both "
    "stand out on it: broad matte surfaces with fine, low-contrast texture. Black stone is shown "
    "as lit mid-grey stone, white stone as soft pale grey, a dark forest floor as clear brown "
    "and green. No large black area, no glare, no fog. The character of the place comes from its "
    "materials, its objects and its accents of colour."
)
MAP_ROOM_HEADER = "ROOM TO PLAY (move or lower what the location texts place otherwise)"
MAP_ROOM_GROUND = (
    "At least two thirds of the picture is clear, level ground to walk on, connected from side "
    "to side, with several open areas of four squares by four or more, for very large creatures. "
    "Streets, corridors and the ways between obstacles are at least two squares wide."
)
MAP_ROOM_OBSTACLES = (
    "A few well-chosen obstacles give cover. Each is one simple, solid shape that covers whole "
    "squares, stands apart from the others, and shows clearly where it meets the ground. Small "
    "things lie on furniture or against the walls, not scattered over the floor."
)
MAP_ROOM_TALL = (
    "Tall things (high walls, buildings, trees, pillars, statues, lamp posts) stand along the "
    "top edge and the side edges only. In the middle and the lower part of the picture nothing "
    "is higher than the chest of a man, so nothing there covers the ground behind it; pillars "
    "that must stand in the middle are cut off cleanly at waist height, like the inner walls. "
    "Nothing hangs over the floor: no chandelier, no hanging lamp, no banner, no awning, no tree "
    "crown. Lamps stand on furniture, at the foot of a wall or on the far wall; banners hang "
    "flat on the far wall."
)
MAP_ROOM_PHONE = (
    "Big, simple, distinct shapes: each wall, door and obstacle is recognised at once when the "
    "picture is the size of a phone screen."
)
MAP_READING = (
    "The lines below were written for eye-level illustrations of this place: take from them "
    "what the place contains (rooms, furniture, objects, materials, light sources) and lay it "
    "out on the ground as asked above; ignore what they say about the viewpoint, the framing, "
    "the darkness and the people."
)
MAP_AREA = (
    "Fit the place to the stated area: if the place is smaller than the area, show what lies "
    "right around it (adjoining rooms, corridors, street or open ground), never an empty black "
    "surround or a wide band of solid rock; if it is larger, show the part of it most useful for "
    "a fight."
)
MAP_FREE_VIEW = (
    "If the location is an interior: the roof and the ceiling are taken off, only the far wall, "
    "along the top of the picture, shows its front, and the inner walls and the wall nearest to "
    "the bottom edge are cut down to waist height."
)
MAP_FREE_HEADER = (
    "LOCATION (described by the game master, possibly in French; follow it for what the map "
    "shows; never write its words in the image)"
)
MAP_NOTE_HEADER = (
    "GAME MASTER'S NOTE (possibly in French; follow it for what the map must show; never write "
    "its words in the image)"
)
MAP_ROOMS_HEADER = (
    "Rooms and parts of this place to lay out on the map, as far as the area allows (walls and "
    "doors between them):"
)
MAP_SURROUNDINGS_HEADER = (
    "Places around it that may show along the top and side edges of the map, only if the area "
    "allows it:"
)
MAP_SETTING_HEADER = (
    "WIDER SETTING (context for materials and accent colours only; do not draw things from these "
    "lines that the location itself does not mention)"
)
MAP_RULE_EMPTY = (
    "No people, no creatures, no animals, no bodies, no playing pieces or figurines: the place "
    "is empty of life. Furniture, objects and terrain only."
)
MAP_RULE_NO_WRITING = (
    "No writing of any kind: no text, labels, room names, numbers, legend, compass rose, scale "
    "bar, title, signature or watermark."
)
MAP_RULE_FULL_FRAME = (
    "No border, no frame, no margin, no parchment edge, no vignette: the map fills the whole "
    "picture. Where the place allows it, the main walls run parallel to the picture edges."
)
MAP_RULE_PERIOD = (
    "No modern objects. No drawing, no painting, no ink, no outlines, no brushstrokes, no "
    "cartoon, no anime, no game-art rendering, no miniature or model set."
)


def default_outside(place: Place, visual: PlaceVisual | None, view: str) -> bool:
    """Whether the map shows the outside of the place (same rule as the scenes)."""
    has_exterior = bool(visual and visual.exterior.strip())
    has_interior = bool(visual and visual.interior.strip())
    if view == "outside" and has_exterior:
        return True
    if view == "inside" and has_interior:
        return False
    if has_exterior != has_interior:
        return has_exterior
    return place.kind not in INDOOR_KINDS


def _scale_lines(fmt: MapFormat) -> list[str]:
    width_ft, height_ft = fmt.feet
    width_m, height_m = fmt.meters
    return [
        MAP_SCALE.format(
            cols=fmt.cols,
            rows=fmt.rows,
            width_ft=width_ft,
            height_ft=height_ft,
            width_m=width_m,
            height_m=height_m,
        ),
        MAP_SCALE_CUES,
    ]


def build_map_prompt(
    db: Session,
    place: Place | None,
    note: str,
    fmt: MapFormat,
    options: MapOptions | None = None,
) -> ScenePrompt:
    """The text sent for a map. `place` None = free mode: `note` is the whole description."""
    options = options or MapOptions()
    note = note.strip()
    location: str
    setting_lines: list[str] = []
    view_lines: list[str] = []
    note_section = ""
    if place is None:
        location = f"{MAP_FREE_HEADER}\n{note}"
        view_lines.append(MAP_FREE_VIEW)
    else:
        visual = scenes._visual(db, place)
        outside = default_outside(place, visual, options.view)
        lines: list[str] = []
        if visual is not None:
            seen = " ".join((visual.exterior if outside else visual.interior).split())
            if seen:
                lines.append(f"What is there: {seen}")
            elif visual.style.strip():
                lines.append(f"Style: {visual.style.strip()}")
            if visual.atmosphere.strip():
                lines.append(f"Light and mood: {' '.join(visual.atmosphere.split())}")
        # The rooms of a building do not show on a map of the street in front of it.
        if not (outside and place.kind in scenes.INSIDE_ONLY_KINDS):
            children = scenes._children(db, place)
            if children:
                indoor = place.kind in scenes.INSIDE_ONLY_KINDS
                lines.append(MAP_ROOMS_HEADER if indoor else MAP_SURROUNDINGS_HEADER)
                lines.extend(f"- {child.name}: {child.summary}" for child in children)
        if lines:
            lines.insert(0, MAP_READING)
        location = scenes._section(f"LOCATION: {place.name}", lines) or f"LOCATION: {place.name}"
        view_lines.append(MAP_OUTSIDE if outside else MAP_INSIDE)
        for ancestor in reversed(scenes.ancestors_of(db, place)):
            ancestor_visual = scenes._visual(db, ancestor)
            style = ancestor_visual.style.strip() if ancestor_visual else ""
            if style:
                setting_lines.append(f"- {ancestor.name}: {style}")
        if note:
            note_section = f"{MAP_NOTE_HEADER}\n{note}"
        open_air = bool(visual and visual.open_air)
        if options.hour and open_air:
            view_lines.append(HOUR.get(options.hour).phrase)  # type: ignore[union-attr]
    view_lines.append(MAP_AREA)
    rules = [
        MAP_NO_GRID,
        MAP_RULE_EMPTY,
        MAP_RULE_NO_WRITING,
        MAP_RULE_FULL_FRAME,
        MAP_RULE_PERIOD,
    ]
    sections = [
        MAP_TASK.format(ratio=fmt.ratio),
        scenes._section(
            MAP_VIEWPOINT_HEADER, [MAP_VIEWPOINT_GROUND, MAP_VIEWPOINT_HEIGHT, MAP_VIEWPOINT_LENS]
        ),
        scenes._section(MAP_SCALE_HEADER, _scale_lines(fmt)),
        scenes._section(MAP_LOOK_HEADER, [MAP_LOOK, MAP_LOOK_LIGHT, MAP_LOOK_GROUND]),
        scenes._section(
            MAP_ROOM_HEADER,
            [MAP_ROOM_GROUND, MAP_ROOM_OBSTACLES, MAP_ROOM_TALL, MAP_ROOM_PHONE],
        ),
        location,
        note_section,
        scenes._section("VIEW", view_lines),
        scenes._section(MAP_SETTING_HEADER, setting_lines),
        scenes._section("RULES", rules),
    ]
    return ScenePrompt("\n\n".join(section for section in sections if section))


@dataclass(frozen=True)
class MapChoices:
    """What the form of a place offers: only the controls that fit the place."""

    described: bool
    view: bool  # both texts exist: inside / outside can be chosen
    hour: bool  # under the sky
    outside: bool  # what the map shows when nothing is chosen


def choices_of(db: Session, place: Place) -> MapChoices:
    visual = scenes._visual(db, place)
    has_exterior = bool(visual and visual.exterior.strip())
    has_interior = bool(visual and visual.interior.strip())
    return MapChoices(
        described=scenes._described(visual),
        view=has_exterior and has_interior,
        hour=bool(visual and visual.open_air),
        outside=default_outside(place, visual, ""),
    )


# --- Picture: exact grid ratio ------------------------------------------------------------------


def crop_to_grid(image: Image.Image, cols: int, rows: int) -> Image.Image:
    """Centre-crop to exactly cols:rows with whole-pixel squares, then fit the long side.

    Never stretches: what does not fit the ratio is cut off equally on both sides, even if
    parts of the map are lost. The result is `cell * cols` by `cell * rows` pixels.
    """
    width, height = image.size
    cell = min(width // cols, height // rows)
    if cell < 1:
        raise SceneGenerationError("no_image", "The image is too small for the grid.")
    crop_width, crop_height = cell * cols, cell * rows
    left, top = (width - crop_width) // 2, (height - crop_height) // 2
    image = image.crop((left, top, left + crop_width, top + crop_height))
    fitted = MAP_LONG_SIDE // max(cols, rows)
    if cell > fitted >= 1:
        image = image.resize((fitted * cols, fitted * rows), Image.Resampling.LANCZOS)
    return image


def encode_generated(data: bytes, cols: int, rows: int) -> EncodedMap:
    try:
        with Image.open(io.BytesIO(data)) as source:
            source.load()
            image = source.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise SceneGenerationError("no_image", "The image data was not valid.") from exc
    image = crop_to_grid(image, cols, rows)
    thumbnail = image.copy()
    thumbnail.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.Resampling.LANCZOS)
    return EncodedMap(_webp(image, MAP_QUALITY), _webp(thumbnail, THUMBNAIL_QUALITY), cols, rows)


def store_picture(battle_map: BattleMap, data: bytes) -> None:
    """Put a picture on a generated map row, cropped to its grid (the caller commits)."""
    encoded = encode_generated(data, battle_map.cols, battle_map.rows)
    battle_map.image = encoded.image
    battle_map.image_type = "image/webp"
    battle_map.image_sha256 = hashlib.sha256(encoded.image).hexdigest()
    battle_map.thumbnail = encoded.thumbnail
    battle_map.status = "done"
    battle_map.error = ""


# --- Guarded submit and job ---------------------------------------------------------------------


class MapImageSource(Protocol):
    def generate(
        self, prompt: ScenePrompt, *, aspect_ratio: str = "", image_size: str = ""
    ) -> GeneratedImage: ...


@dataclass(frozen=True)
class MapRequest:
    place: Place | None  # None = free mode
    note: str = ""
    format: str = ""
    options: MapOptions = MapOptions()
    title: str = ""


def _fitting(db: Session, place: Place | None, options: MapOptions) -> MapOptions:
    """The choices that apply to this place: none for a typed place, no hour under a roof,
    no view unless the place has both texts."""
    if place is None:
        return MapOptions()
    choices = choices_of(db, place)
    return MapOptions(
        view=options.view if choices.view else "", hour=options.hour if choices.hour else ""
    )


def _map_name(db: Session, wanted: str) -> str:
    taken = {name.casefold() for name in db.scalars(select(BattleMap.name))}
    return unique_label(" ".join(wanted.split())[:NAME_LENGTH] or FREE_NAME, taken, NAME_LENGTH)


def submit(
    db: Session, request: MapRequest, *, settings: Settings | None = None
) -> tuple[BattleMap, bool]:
    """Create the pending map, or give back the identical one submitted a moment ago.

    Returns (map, created). Only a created map needs `run_map_job`: a second click never buys
    a second image. Refused before any row exists when no API key is configured. This is the
    ONLY way a paid map generation starts.
    """
    settings = settings or get_settings()
    if not scenes.is_configured(settings):
        raise SceneGenerationError("not_configured")
    fmt = format_of(request.format)
    place = request.place
    note = request.note.strip()[:NOTE_LIMIT]
    if place is None and not note:
        raise SceneGenerationError("description_missing")
    options = _fitting(db, place, request.options)
    options_json = options.to_json()
    place_id = place.id if place is not None else None

    recent = db.scalars(
        select(BattleMap)
        .where(
            BattleMap.generated.is_(True),
            BattleMap.status == "pending",
            BattleMap.note == note,
            BattleMap.cols == fmt.cols,
            BattleMap.rows == fmt.rows,
            BattleMap.created_at >= utcnow() - scenes.DUPLICATE_WINDOW,
        )
        .order_by(BattleMap.id.desc())
    )
    for row in recent:
        if row.place_id == place_id and row.options == options_json:
            return row, False

    prompt = build_map_prompt(db, place, note, fmt, options)
    title = " ".join(request.title.split())[:TITLE_LIMIT]
    battle_map = BattleMap(
        name=_map_name(db, title or (place.name if place is not None else FREE_NAME)),
        cols=fmt.cols,
        rows=fmt.rows,
        image=b"",
        image_type="",
        image_sha256="",
        place_id=place_id,
        generated=True,
        status="pending",
        prompt=prompt.text,
        note=note,
        options=options_json,
    )
    db.add(battle_map)
    db.commit()
    return battle_map, True


def regenerate(
    db: Session, battle_map: BattleMap, *, settings: Settings | None = None
) -> tuple[BattleMap, bool]:
    """A NEW map with the same place, note, format and options (the old one stays)."""
    if not battle_map.generated:
        raise SceneGenerationError("map_missing")
    place = db.get(Place, battle_map.place_id) if battle_map.place_id is not None else None
    if place is None and not battle_map.note.strip():
        raise SceneGenerationError("place_missing")
    request = MapRequest(
        place,
        battle_map.note,
        f"{battle_map.cols}x{battle_map.rows}",
        MapOptions.parse(battle_map.options),
        battle_map.name if place is None else "",
    )
    return submit(db, request, settings=settings)


def _fail(db: Session, battle_map: BattleMap, error: str) -> None:
    battle_map.status = "failed"
    battle_map.error = error[:2000]
    db.commit()


def run_map_job(map_id: int, source: MapImageSource | None = None) -> None:
    """Generate the picture of a pending map (background task, own session)."""
    with get_session_factory()() as db:
        battle_map = db.get(BattleMap, map_id)
        if battle_map is None or battle_map.status != "pending" or not battle_map.generated:
            return
        client: GeminiImageClient | None = None
        try:
            fmt = format_of(f"{battle_map.cols}x{battle_map.rows}")
            if source is None:
                client = GeminiImageClient.from_settings(get_settings())
                source = client
            generated = source.generate(ScenePrompt(battle_map.prompt), aspect_ratio=fmt.ratio)
            store_picture(battle_map, generated.data)
        except SceneGenerationError as exc:
            db.rollback()
            _fail(db, db.get(BattleMap, map_id) or battle_map, exc.message)
            return
        except Exception:
            logger.exception("Battle map %s failed", map_id)
            db.rollback()
            _fail(db, db.get(BattleMap, map_id) or battle_map, "The image could not be processed.")
            return
        finally:
            if client is not None:
                client.close()
        db.commit()


def is_stale(battle_map: BattleMap) -> bool:
    return battle_map.status == "pending" and utcnow() - battle_map.created_at > scenes.STALE_AFTER


def effective_status(battle_map: BattleMap) -> str:
    """`failed` for a map pending for too long, else the stored status."""
    return "failed" if is_stale(battle_map) else battle_map.status


def is_ready(battle_map: BattleMap | None) -> bool:
    """Whether a battle can be played on that map."""
    return battle_map is not None and battle_map.status == "done"


# --- Lists and upkeep ---------------------------------------------------------------------------


def place_maps(db: Session, place: Place, limit: int = PLACE_MAPS_LIMIT) -> list[BattleMap]:
    """The maps generated for that place, newest first (pending and failed ones included)."""
    return list(
        db.scalars(
            select(BattleMap)
            .where(BattleMap.generated.is_(True), BattleMap.place_id == place.id)
            .order_by(BattleMap.id.desc())
            .limit(limit)
        )
    )


def unfinished_free_maps(db: Session, limit: int = UNFINISHED_MAPS_LIMIT) -> list[BattleMap]:
    """Maps of a place typed by the DM that are still generating or failed: no place page lists
    them, so the wizard keeps a way to them (the finished ones are in `stock`)."""
    return list(
        db.scalars(
            select(BattleMap)
            .where(
                BattleMap.generated.is_(True),
                BattleMap.place_id.is_(None),
                BattleMap.status != "done",
            )
            .order_by(BattleMap.id.desc())
            .limit(limit)
        )
    )


@dataclass(frozen=True)
class StockMap:
    """One ready map of « Your Maps »."""

    map: BattleMap
    where: str  # « La grande salle · Guilde · Khüchniin Khöndii », '' without a place
    used: int  # battles played on it
    search: str  # folded words: map, place, ancestors

    @property
    def used_label(self) -> str:
        if not self.used:
            return ""
        return f"Used in {self.used} battle{'' if self.used == 1 else 's'}"


class _PlaceNames:
    """The names, kinds and parents of every place, read in one light query."""

    def __init__(self, db: Session) -> None:
        self.rows = {
            row.id: row
            for row in db.execute(
                select(Place.id, Place.key, Place.name, Place.kind, Place.parent_id)
            )
        }

    def chain(self, place_id: int | None) -> list[Any]:
        """The place, then its ancestors, nearest first (a cycle stops the walk)."""
        found: list[Any] = []
        while place_id in self.rows and all(row.id != place_id for row in found):
            found.append(self.rows[place_id])
            place_id = found[-1].parent_id
        return found

    def where(self, place_id: int | None, map_name: str = "") -> str:
        """The place, its building and its city; the place is left out when the map's own name
        already says it (« La réception 2 »)."""
        chain = self.chain(place_id)
        if not chain:
            return ""
        above = [
            next((row.name for row in chain[1:] if row.kind == kind), "")
            for kind in ("batiment", "ville")
        ]
        shown = [name for name in above if name]
        if not shown or not map_name.startswith(chain[0].name):
            shown.insert(0, chain[0].name)
        return " · ".join(text_tools.split_gloss(name)[0] for name in shown)

    def nearby(self, place: Place) -> set[int]:
        """The places of the same building, the parent place and what it holds directly."""
        building = next(
            (row.id for row in self.chain(place.id) if row.kind == "batiment"), place.id
        )
        near = {
            row.id
            for row in self.rows.values()
            if any(above.id == building for above in self.chain(row.id))
        }
        if place.parent_id is not None:
            near.add(place.parent_id)
            near |= {row.id for row in self.rows.values() if row.parent_id == place.parent_id}
        return near - {place.id}


def _stock(db: Session, names: _PlaceNames, place_ids: set[int] | None = None) -> list[StockMap]:
    uses = (
        select(
            Battle.map_id.label("map_id"),
            func.count().label("used"),
            func.max(Battle.started_at).label("last"),
        )
        .group_by(Battle.map_id)
        .subquery()
    )
    latest = func.greatest(BattleMap.created_at, uses.c.last)  # NULL is ignored: never used
    query = (
        select(BattleMap, func.coalesce(uses.c.used, 0))
        .outerjoin(uses, uses.c.map_id == BattleMap.id)
        .where(BattleMap.status == "done")
        .order_by(latest.desc(), BattleMap.id.desc())
        .options(defer(BattleMap.prompt), defer(BattleMap.note))
    )
    if place_ids is not None:
        query = query.where(BattleMap.place_id.in_(place_ids))
    return [
        StockMap(
            battle_map,
            names.where(battle_map.place_id, battle_map.name),
            int(used),
            text_tools.words(
                " ".join(
                    [
                        battle_map.name,
                        *(f"{row.name} {row.key}" for row in names.chain(battle_map.place_id)),
                    ]
                )
            ),
        )
        for battle_map, used in db.execute(query)
    ]


def stock(db: Session, query: str = "") -> list[StockMap]:
    """« Your Maps »: every ready map, generated or imported, the most recently used or made
    first. `query` keeps those whose name, place or place's ancestors hold all its words. The
    pictures are never read here (deferred columns): the cards show the thumbnail URL."""
    tokens = text_tools.words(query).split()
    if query and not tokens:
        return []
    return [
        item for item in _stock(db, _PlaceNames(db)) if text_tools.matches_all(tokens, item.search)
    ]


def nearby_maps(db: Session, place: Place, limit: int = NEARBY_MAPS_LIMIT) -> list[StockMap]:
    """Ready maps of the same building or of the parent place, the place itself left out."""
    names = _PlaceNames(db)
    near = names.nearby(place)
    return _stock(db, names, near)[:limit] if near else []


def map_counts(db: Session) -> dict[int, int]:
    """Per place, how many finished maps it has."""
    rows = db.execute(
        select(BattleMap.place_id, func.count())
        .where(
            BattleMap.generated.is_(True),
            BattleMap.status == "done",
            BattleMap.place_id.is_not(None),
        )
        .group_by(BattleMap.place_id)
    )
    return {place_id: int(count) for place_id, count in rows}


def battles_using(db: Session, battle_map: BattleMap) -> int:
    return int(db.scalar(select(func.count(Battle.id)).where(Battle.map_id == battle_map.id)) or 0)


def delete_map(db: Session, battle_map: BattleMap) -> None:
    """Delete a generated map no battle uses (library maps are never deleted here)."""
    if not battle_map.generated:
        raise SceneGenerationError("map_missing")
    if battles_using(db, battle_map):
        raise SceneGenerationError("map_in_use")
    db.delete(battle_map)
    db.commit()


def set_grid_overlay(db: Session, battle_map: BattleMap, on: bool) -> None:
    battle_map.grid_overlay = on
    db.commit()
