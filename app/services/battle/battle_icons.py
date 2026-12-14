"""Token icons of the battle board: one generated picture per KIND of token (a played character, a
Monster Manual monster, an app stat block), made when the DM asks, stored and reused by every token
of that kind in every battle. Nothing is ever made or made again automatically.

`submit` is the only way a paid picture starts. `player_icons` is the owner of the pictures a
player gets. A token points to no icon: `subject_of` says which kind it is.

A picture is a FIGURE (the whole creature cut out, standing on its square) or a DISC (a round
portrait: the first pictures, and any picture whose background cannot be removed).

THE STYLE lives in three places only: the prompt constants below (« Style 1 of 3 »), `encode_icon`
(« Style 2 of 3 ») and the block « Token icon style (3 of 3) » of `battle.css`.
"""

import hashlib
import io
import logging
import re
from dataclasses import dataclass

from PIL import (
    Image,
    ImageChops,
    ImageColor,
    ImageFilter,
    ImageOps,
    ImageStat,
    UnidentifiedImageError,
)
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.models import (
    Battle,
    BattleToken,
    Character,
    CharacterVisual,
    Monster,
    MonsterInstance,
    Npc,
    NpcVisual,
    StatBlock,
    TokenIcon,
    User,
    utcnow,
)
from app.services.battle import battle_monsters
from app.services.battle.battles import player_sight, player_token, visible_tokens
from app.services.media_processing import (
    MAX_IMAGE_PIXELS,
    MAX_UPLOAD_BYTES,
    MediaError,
    detect_kind,
)
from app.services.scenes import scene_images as scenes
from app.services.scenes.scene_images import (
    GeminiImageClient,
    ReferenceImage,
    SceneGenerationError,
    SceneImageSource,
    ScenePrompt,
)

logger = logging.getLogger(__name__)

NOTE_LIMIT = 300
APPEARANCE_LIMIT = 1500
POSE_LIMIT = 600
UPLOAD_MODEL = "upload"
FILE_MODEL = "file"  # loaded by `load-token-icons`
PROCESSING_ERROR = "The image could not be processed."
REFUSED_WORDS = re.compile(r"prohibited|blocked|safety|policy|policies|guideline", re.IGNORECASE)
REFUSED = (
    "Google refuses what the text describes, not the app. Shorten or reword the text below, then "
    "Try Again: nothing is asked again by itself."
)

# --- Style 1 of 3: the prompt (tests compare with these constants) --------------------------------

ICON_TASK = (
    "One square picture (1:1) of a single creature, whole, made to be cut out and stood as a "
    "playing piece on a top-down battle map, where it is shown very small."
)
SUBJECT_CHARACTER = "SUBJECT: a character of a fantasy world."
SUBJECT_MONSTER = (
    "SUBJECT: {name}, a creature of Dungeons & Dragons ({kind}), as it is usually depicted."
)
SUBJECT_BLOCK = "SUBJECT: {identity} ({kind})."
UNKNOWN_IDENTITY = "a character of a fantasy world"
PORTRAIT_REFERENCE = (
    "The attached picture is this character's portrait: keep exactly the same face, skin colour, "
    "eyes, hair, horns or ears, and the same clothing. Do not copy its background, its framing, "
    "its pose or its light."
)
WRITTEN_APPEARANCE = "Written appearance: {appearance}"  # beside a portrait
APPEARANCE = "Appearance: {appearance}"
NOTE_LINE = "The Game Master adds: {note}"
ICON_SCALE = {
    "tiny": (
        "Scale: tiny, no bigger than a cat: light and slight, small limbs, a head large for "
        "its body."
    ),
    "small": "Scale: small, the height of a child: short legs, compact body.",
    "medium": "Scale: the size of a grown human.",
    "large": (
        "Scale: large, twice the height of a man: broad, thick-limbed and heavy, a head small "
        "for its body."
    ),
    "huge": (
        "Scale: huge, as tall as a house: massive trunk and limbs, a small head far above the "
        "ground."
    ),
    "gargantuan": (
        "Scale: gargantuan, as big as a tower: colossal, its head tiny against its bulk. The "
        "camera is far enough to hold the whole body."
    ),
}
POSE_LINE = "POSE: {pose}"
# The text of the « Pose » field until the DM writes his own.
DEFAULT_POSE = (
    "Ready to fight, about to strike with its own weapon, claws, jaws or magic. A wide, braced "
    "stance, knees bent, weight forward, a fierce and concentrated face."
)
HELD_POSE = "In hand: {held}."
ICON_FRAMING = (
    "FRAMING: the whole creature from the top of its head to its feet, nothing cut off, with a "
    "band of empty background on all four sides. The camera is high above and in front of it, "
    "looking down at about 50 degrees: the head and shoulders are a little larger, the legs a "
    "little foreshortened, the feet seen from above. This camera angle is the same for every "
    "creature, whatever its size: never a view from the front at eye level, never a view from "
    "straight overhead. Natural proportions: not squat, not stretched. The body is turned a "
    "little towards the right side of the picture. The creature is centred and, with everything "
    "it holds, fills about three quarters of the picture: the whole weapon, tail, wings and magic "
    "are inside it, with empty background around them. The pose must be understood at once from "
    "the outline alone, even very small: limbs and weapons clearly separated from the body."
)
ICON_GAZE = (
    "GAZE: it looks straight ahead at an enemy outside the picture on the RIGHT, its head turned "
    "that way and its face seen in three-quarter view. It never looks at the camera."
)
ICON_GROUND = (
    "NOTHING UNDER IT: a living creature, not a statue, a miniature, a toy or a game piece. No "
    "base, no pedestal, no plinth, no display stand, no disc, no floor, no ground, no grass, no "
    "cast shadow and no reflection under or around it."
)
ICON_LIGHT = (
    "LOOK: photorealistic, like a big-budget live-action fantasy film: real skin, fur, scales, "
    "cloth and metal. Soft, even daylight from the upper left, neutral in colour, no coloured "
    "light and no rim light. Strong contrast, a clear silhouette, bold simple shapes: the "
    "creature must still be recognised when the picture is 30 pixels wide."
)
ICON_SOLID = (
    "SOLID SHAPE: everything that belongs to the creature is opaque, with a crisp, clean outline "
    "against the background. Magic, fire, mist, water, ghostly or see-through bodies, fur and "
    "hair are drawn as dense, solid, bright shapes that stay close around the hands and body. No "
    "glow, aura, haze, smoke, sparks, dust, drips or motion blur spreads into the background."
)
ICON_BACKGROUND = (
    "BACKGROUND: one perfectly flat, uniform, pure {name} ({code}) on every side of the creature "
    "and in every gap between its limbs, for cutting out. No gradient, no vignette, no texture, "
    "no scenery. No {name} light or reflection on the creature, and nothing on the creature is "
    "{name}."
)
ICON_RULES = (
    "RULES: one creature only. No frame, no ring, no border, no badge, no base. No text, "
    "letters, numbers or watermark. No drawing, no painting, no ink, no cartoon, no anime, no "
    "game-art rendering."
)
ICON_RATIO = "1:1"
KEY_COLORS = {"magenta": "#FF00FF", "green": "#00FF00"}
KEY_LINE = re.compile(r"uniform, pure (magenta|green) \(")
# Words that ask for the green background: these colours would be cut out of a magenta one.
PURPLE_WORDS = re.compile(
    r"purple|violet|pink|magenta|mauve|lilac|lavender|fuchsia|amethyst", re.IGNORECASE
)

# --- Style 2 of 3: the image processing -----------------------------------------------------------

ICON_EDGE = 384  # a disc
ICON_QUALITY = 86
# A figure is stored at ONE scale: `FIGURE_UNIT` pixels are one square of the map for a Medium
# creature, and its feet stand on the bottom middle, `FIGURE_FOOT` pixels above the edge. The CSS
# relies on these proportions (2.4 x 2.2 units, feet at 0.15).
FIGURE_UNIT = 280
FIGURE_SIZE = (672, 616)
FIGURE_FOOT = 42
# The BODY (without thin or distant things: a whip, a raised axe) fits in this many units, so a
# wide weapon does not make its bearer small and a slender creature stands as tall as a broad one.
BODY_HEIGHT, BODY_WIDTH = 1.6, 1.5

KEY_LOW, KEY_HIGH = 0.3, 0.72  # share of the background in a pixel: opaque below, transparent above
KEY_REACH = 70  # how far from the nominal key the border may be
BORDER_SHARE = 0.02
MIN_BORDER_CLEAR = 0.85
COVERAGE = (0.06, 0.80)
MAX_SOFT = 0.05  # haze taken out
MAX_BLEED = 0.03

NOTICES = {
    "background": (
        "The background could not be removed: this picture is shown as a round portrait."
    ),
    "soft": "The outline is soft (glow or smoke around the creature).",
    "bleed": "Some of the background colour is left on the creature.",
    "cropped": "The creature is cut off at the edge of the picture.",
}
AGAIN_NOTICE = "Make Again tries another background colour."


@dataclass(frozen=True)
class EncodedIcon:
    """A picture ready to be stored; `problem` = a key of `NOTICES`, empty when clean."""

    picture: bytes
    shape: str  # `models.ICON_SHAPES`
    problem: str = ""


def encode_icon(data: bytes) -> EncodedIcon:
    """The stored picture, WebP: a figure when the background can be removed (the picture has
    transparency of its own, or a flat magenta or green border), else a centre-cropped square. No
    metadata goes through: a file may carry the creature's name. `MediaError` when it is not a
    readable picture."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise MediaError("too_large")
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except Image.DecompressionBombError as exc:
        raise MediaError("too_large") from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise MediaError("unsupported") from exc
    if _is_cut_out(image):
        return EncodedIcon(_webp(_stand(image)), "figure")
    key = _border_key(image)
    if key is None:
        return EncodedIcon(_webp(_square(image)), "disc")
    figure, problem = _cut_out(image.convert("RGB"), *key)
    if figure is None:
        return EncodedIcon(_webp(_square(image)), "disc", problem)
    return EncodedIcon(_webp(_stand(figure)), "figure", problem)


def _webp(image: Image.Image) -> bytes:
    image.info.clear()
    output = io.BytesIO()
    image.save(output, "WEBP", quality=ICON_QUALITY, method=4)
    return output.getvalue()


def _square(image: Image.Image) -> Image.Image:
    return ImageOps.fit(image, (ICON_EDGE, ICON_EDGE), Image.Resampling.LANCZOS)


def _over(image: Image.Image, low: int, high: int = 255) -> Image.Image:
    """White where low <= value <= high."""
    return image.point([255 if low <= value <= high else 0 for value in range(256)])


def _share(mask: Image.Image) -> float:
    return 1 - mask.histogram()[0] / (mask.width * mask.height)


def _border(image: Image.Image) -> Image.Image:
    """The outer ring of the picture, laid out as one strip."""
    width, height = image.size
    thick = max(2, round(min(width, height) * BORDER_SHARE))
    sides = [
        image.crop((0, 0, width, thick)),
        image.crop((0, height - thick, width, height)),
        image.crop((0, 0, thick, height)).transpose(Image.Transpose.ROTATE_90),
        image.crop((width - thick, 0, width, height)).transpose(Image.Transpose.ROTATE_90),
    ]
    strip = Image.new(image.mode, (sum(side.width for side in sides), thick))
    left = 0
    for side in sides:
        strip.paste(side, (left, 0))
        left += side.width
    return strip


def _is_cut_out(image: Image.Image) -> bool:
    """A picture somebody already cut out. A round medallion on transparency is not one: it
    covers nearly four fifths of its square."""
    alpha = image.getchannel("A")
    covered = _share(_over(alpha, 128))
    return 0.02 <= covered <= 0.72 and _share(_over(_border(alpha), 0, 24)) >= 0.5


def _border_key(image: Image.Image) -> tuple[str, tuple[int, int, int]] | None:
    """The key colour behind the creature and how the picture really shows it (a model is never
    exact); None = scenery."""
    if _share(_over(image.getchannel("A"), 0, 128)) > 0.01:
        return None
    red, green, blue = (int(v) for v in ImageStat.Stat(_border(image.convert("RGB"))).median)
    for name, nominal in KEY_COLORS.items():
        wanted = ImageColor.getrgb(nominal)
        if max(abs(a - b) for a, b in zip((red, green, blue), wanted, strict=True)) <= KEY_REACH:
            return name, (red, green, blue)
    return None


def _cut_out(
    image: Image.Image, key: str, color: tuple[int, int, int]
) -> tuple[Image.Image | None, str]:
    """(the creature on transparency, problem); None = the background did not go."""
    red, green, blue = image.split()
    if key == "magenta":
        spill = ImageChops.subtract(ImageChops.darker(red, blue), green)
        pure = min(color[0], color[2]) - color[1]
        red, blue = ImageChops.subtract(red, spill), ImageChops.subtract(blue, spill)
        # On the very edge no pink is left either.
        edge, most = _over(spill, round(0.2 * pure)), green.point([v + 16 for v in range(256)])
        red = Image.composite(ImageChops.darker(red, most), red, edge)
        blue = Image.composite(ImageChops.darker(blue, most), blue, edge)
    else:
        spill = ImageChops.subtract(green, ImageChops.lighter(red, blue))
        pure = color[1] - max(color[0], color[2])
        green = ImageChops.subtract(green, spill)
    # How much of the background shows through each pixel: a twig thinner than a pixel survives,
    # with the tint taken out of it, and a faint haze goes.
    span = (KEY_HIGH - KEY_LOW) * pure
    ramp = [max(0, min(255, round(255 * (KEY_HIGH * pure - v) / span))) for v in range(256)]
    alpha = spill.point(ramp).filter(ImageFilter.GaussianBlur(0.5))
    # A glow or a haze is what stays half transparent away from anything solid: taken out.
    near = _over(alpha, 170).filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(1))
    hazy = _share(ImageChops.multiply(_over(alpha, 24, 249), _over(near, 0, 64)))
    alpha = ImageChops.multiply(alpha, near)
    opaque = _over(alpha, 250)
    solid = _share(opaque)
    clear = _share(_over(_border(alpha), 0, 24))
    if clear < MIN_BORDER_CLEAR or not COVERAGE[0] <= solid <= COVERAGE[1]:
        return None, "background"
    problem = ""
    left, top, right, bottom = _over(alpha, 128).getbbox() or (0, 0, 0, 0)
    if hazy / solid > MAX_SOFT:
        problem = "soft"
    elif _share(ImageChops.multiply(_over(spill, 49), opaque)) / solid > MAX_BLEED:
        problem = "bleed"
    elif min(left, top) <= 2 or right >= image.width - 2 or bottom >= image.height - 2:
        problem = "cropped"
    figure = Image.merge("RGBA", (red, green, blue, alpha))
    return figure, problem


def _opened(mask: Image.Image, share: float) -> Image.Image:
    """The mask without what is thinner than that share of its height."""
    size = max(3, round(mask.height * share) | 1)
    return mask.filter(ImageFilter.MinFilter(size)).filter(ImageFilter.MaxFilter(size))


def _spread(values: bytes, low: float, high: float) -> tuple[float, float, float]:
    """Of a profile: where `low` and `high` of its mass are reached, and its centre."""
    total = sum(values) or 1
    found, seen = [], 0
    for at, value in enumerate(values):
        seen += value
        while len(found) < 2 and seen >= total * (low, high)[len(found)] and value:
            found.append(at)
    centre = sum(at * value for at, value in enumerate(values)) / total
    start, end = (*found, len(values), len(values))[:2]
    return start, end + 1, centre


def _stand(cut: Image.Image) -> Image.Image:
    """The stored figure: scaled by its body, its feet at the same place on every picture."""
    matte = _over(cut.getchannel("A"), 128)
    box = matte.getbbox()
    if box is None:
        raise MediaError("unsupported")
    figure, matte = cut.crop(box), matte.crop(box)
    # Measured small: the filters are slow on a large mask.
    zoom = min(1.0, 320 / max(matte.size))
    small = matte.resize([max(1, round(side * zoom)) for side in matte.size]).point(
        [255 if value >= 128 else 0 for value in range(256)]
    )
    width, height = small.size
    body = _opened(small, 0.06)
    if body.getbbox() is None:  # all limbs (a skeleton, an insect)
        body = small
    columns = body.resize((width, 1), Image.Resampling.BOX).tobytes()
    left, right, centre = _spread(columns, 0.05, 0.95)
    # The feet: without a whip's end lying lower, but with the thin legs of an insect.
    feet = _opened(small, 0.025).getbbox()
    ground = feet[3] if feet and height - feet[3] <= height * 0.08 else height
    stance = _opened(small, 0.025).crop((0, round(ground - height * 0.2), width, ground)).getbbox()
    if stance is not None:
        centre = (centre + (stance[0] + stance[2]) / 2) / 2
    # The head: the top of the body near its middle, not a blade raised beside it.
    reach = 0.22 * height
    trunk = body.crop((round(centre - reach), 0, round(centre + reach), height)).getbbox()
    tall = ground - (trunk[1] if trunk else 0)
    unit_w, unit_h = FIGURE_SIZE[0] / FIGURE_UNIT, (FIGURE_SIZE[1] - FIGURE_FOOT) / FIGURE_UNIT
    scale = (
        zoom
        * FIGURE_UNIT
        * min(
            BODY_HEIGHT / max(tall, 1),
            BODY_WIDTH / max(right - left, 1),
            unit_h / ground,  # then all of it inside the picture
            unit_w / 2 / max(centre, width - centre, 1),
        )
    )
    size = [max(1, round(side * scale)) for side in figure.size]
    figure = figure.resize(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", FIGURE_SIZE)
    x = round(FIGURE_SIZE[0] / 2 - centre / zoom * scale)
    y = round(FIGURE_SIZE[1] - FIGURE_FOOT - ground / zoom * scale)
    canvas.paste(figure, (x, y))
    return canvas


# --- Subjects and lookups -------------------------------------------------------------------------


@dataclass(frozen=True)
class Subject:
    """What an icon is the picture of: exactly one of the three."""

    character: Character | None = None
    monster: Monster | None = None
    block: StatBlock | None = None

    @property
    def kind(self) -> str:
        if self.character is not None:
            return "character"
        return "monster" if self.monster is not None else "block"

    @property
    def columns(self) -> dict[str, int]:
        """The column of `token_icons` that names it."""
        if self.character is not None:
            return {"character_id": self.character.id}
        if self.monster is not None:
            return {"monster_id": self.monster.id}
        if self.block is not None:
            return {"stat_block_id": self.block.id}
        raise ValueError("empty subject")


@dataclass(frozen=True)
class IconRef:
    """What a page needs to draw a token's icon."""

    icon_id: int
    version: str  # start of the picture's hash
    shape: str


@dataclass(frozen=True)
class PlayerIcon:
    """The same for a player's page: no icon id, it would tell which tokens share a kind."""

    version: str
    shape: str


def _version(sha: str) -> str:
    return sha[:12]


def subject_of(db: Session, token: BattleToken) -> Subject | None:
    """The kind of a token; None = a plain enemy (or the token of a deleted character)."""
    if token.character_id is not None:
        return Subject(character=token.character) if token.character is not None else None
    instance = battle_monsters.instance_of(db, token)
    if instance is None:
        return None
    return Subject(monster=instance.monster, block=instance.stat_block)


def _subject_of_icon(db: Session, icon: TokenIcon) -> Subject:
    return Subject(
        character=db.get(Character, icon.character_id) if icon.character_id else None,
        monster=db.get(Monster, icon.monster_id) if icon.monster_id else None,
        block=db.get(StatBlock, icon.stat_block_id) if icon.stat_block_id else None,
    )


def icon_of(db: Session, subject: Subject, *, lock: bool = False) -> TokenIcon | None:
    query = select(TokenIcon).filter_by(**subject.columns)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def icons_of(db: Session, battle: Battle) -> dict[int, IconRef]:
    """Token id -> picture, for EVERY token whose kind has one: the DM's pages only (a player goes
    through `player_icons`). The pictures themselves are not read."""
    found = select(BattleToken.id, TokenIcon.id, TokenIcon.image_sha256, TokenIcon.shape).where(
        BattleToken.battle_id == battle.id, TokenIcon.image_sha256 != ""
    )
    characters = found.join(TokenIcon, TokenIcon.character_id == BattleToken.character_id)
    creatures = (
        found.join(MonsterInstance, MonsterInstance.battle_token_id == BattleToken.id)
        .join(
            TokenIcon,
            or_(
                TokenIcon.monster_id == MonsterInstance.monster_id,
                TokenIcon.stat_block_id == MonsterInstance.stat_block_id,
            ),
        )
        .where(BattleToken.character_id.is_(None))
    )
    return {
        token_id: IconRef(icon_id, _version(sha), shape)
        for query in (characters, creatures)
        for token_id, icon_id, sha, shape in db.execute(query)
    }


def player_icons(db: Session, battle: Battle, tokens: list[BattleToken]) -> dict[int, PlayerIcon]:
    """THE OWNER of the pictures a player gets: token id -> picture, for the tokens passed (always
    `battles.visible_tokens`). Never an icon id: the player's URL is made from the token id."""
    icons = icons_of(db, battle)
    return {
        token.id: PlayerIcon(icons[token.id].version, icons[token.id].shape)
        for token in tokens
        if token.id in icons and not token.hidden
    }


def player_icon_bytes(db: Session, player: User, token_id: int) -> tuple[bytes, str] | None:
    """The picture of a token this player sees now, and its hash. None for every other id: out of
    sight, hidden, without picture, of another battle, or unknown look the same."""
    own = player_token(db, player)
    sight = player_sight(own.battle, own) if own is not None else None
    if own is None or sight is None:
        return None
    seen = [token for token in visible_tokens(own.battle, sight, own) if token.id == token_id]
    if token_id not in player_icons(db, own.battle, seen):
        return None
    subject = subject_of(db, seen[0])
    icon = icon_of(db, subject) if subject is not None else None
    return (icon.image, icon.image_sha256) if icon is not None else None


# --- State ----------------------------------------------------------------------------------------


def effective_status(icon: TokenIcon) -> str:
    """`failed` for a job pending for too long (the server restarted), else the stored status."""
    stale = utcnow() - icon.requested_at > scenes.STALE_AFTER
    return "failed" if icon.status == "pending" and stale else icon.status


def has_picture(icon: TokenIcon | None) -> bool:
    return icon is not None and icon.image_sha256 != ""


def _appearance(db: Session, subject: Subject) -> str:
    """The written appearance, from the scene tables only."""
    text = ""
    if subject.character is not None:
        visual = db.get(CharacterVisual, subject.character.id)
        text = visual.appearance if visual is not None else ""
    else:
        npc = _only_npc(db, subject)
        npc_visual = db.get(NpcVisual, npc.id) if npc is not None else None
        text = npc_visual.appearance if npc_visual is not None else ""
    return " ".join(text.split())


def _only_npc(db: Session, subject: Subject) -> Npc | None:
    """The NPC of a stat block, when exactly one uses it."""
    if subject.block is None:
        return None
    npcs = db.scalars(select(Npc).where(Npc.stat_block_id == subject.block.id).limit(2)).all()
    return npcs[0] if len(npcs) == 1 else None


def _reference(db: Session, subject: Subject) -> ReferenceImage | None:
    """The portrait sent with the prompt: a character's, or that of a block's only NPC."""
    if subject.character is not None:
        portrait, role = scenes.character_portrait(db, subject.character), "character"
    else:
        portrait, role = scenes.npc_portrait(db, _only_npc(db, subject)), "npc"
    if portrait is None:
        return None
    data, mime_type = portrait
    return ReferenceImage(data, mime_type, role, "")


def can_make(db: Session, subject: Subject, appearance: str = "") -> bool:
    """A character needs something to look like: a portrait or a written appearance."""
    if subject.character is None or appearance:
        return True
    return bool(_appearance(db, subject)) or _reference(db, subject) is not None


def _default_pose(db: Session, subject: Subject) -> str:
    visual = db.get(CharacterVisual, subject.character.id) if subject.character else None
    held = " ".join(visual.held_item.split()).rstrip(".") if visual is not None else ""
    return f"{DEFAULT_POSE} {HELD_POSE.format(held=held)}" if held else DEFAULT_POSE


@dataclass(frozen=True)
class Wording:
    """The texts of a request the DM can change before he pays. `appearance` and `pose` replace the
    app's own when they are not empty; `note` is added (never for a character)."""

    note: str = ""
    appearance: str = ""
    pose: str = ""

    def cleaned(self) -> "Wording":
        return Wording(
            _clean(self.note, NOTE_LIMIT),
            _clean(self.appearance, APPEARANCE_LIMIT),
            _clean(self.pose, POSE_LIMIT),
        )


def _clean(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def price_label(settings: Settings | None = None) -> str:
    return f"about ${(settings or get_settings()).token_icon_price:.2f}"


@dataclass(frozen=True)
class IconBlock:
    """The « Icon » block of the DM's panel."""

    subject_kind: str
    status: str  # "none" | "pending" | "failed" | "done": the latest job
    error: str
    version: str  # "" = no picture
    shape: str
    notice: str  # what is wrong with the cut-out, "" = clean
    can_make: bool
    configured: bool
    price: str
    note: str
    appearance: str | None  # None = nothing written about this kind
    pose: str

    @property
    def key(self) -> str:
        """Digest for the status poll."""
        state = repr((self.status, self.version, self.shape, self.notice, self.error))
        return hashlib.sha256(state.encode("utf-8")).hexdigest()[:12]


def block_of(db: Session, token: BattleToken, settings: Settings | None = None) -> IconBlock | None:
    """None for a token that has no kind: it stays a plain disc."""
    subject = subject_of(db, token)
    if subject is None:
        return None
    icon = icon_of(db, subject)
    status = effective_status(icon) if icon is not None else "none"
    own = Wording(icon.note, icon.appearance, icon.pose) if icon is not None else Wording()
    written = own.appearance or _appearance(db, subject)
    error = icon.error if icon is not None and status == "failed" else ""
    if status == "failed" and not error:
        error = "This took too long and was abandoned."
    return IconBlock(
        subject_kind=subject.kind,
        status=status,
        error=error,
        version=_version(icon.image_sha256) if icon is not None else "",
        shape=icon.shape if icon is not None else "",
        notice=icon.notice if icon is not None else "",
        can_make=can_make(db, subject, own.appearance),
        configured=scenes.is_configured(settings),
        price=price_label(settings),
        note=own.note,
        appearance=written if written or subject.character is not None else None,
        pose=own.pose or _default_pose(db, subject),
    )


# --- Prompt ---------------------------------------------------------------------------------------


def _kind_line(source: Monster | StatBlock) -> str:
    return " ".join(part.strip() for part in (source.size, source.creature_type) if part.strip())


def key_for(db: Session, subject: Subject, wording: Wording, icon: TokenIcon | None = None) -> str:
    """The background colour to ask for: green when the subject is purple or pink, else magenta.
    After a doubtful cut-out, the other one than the last time."""
    if icon is not None:
        last = KEY_LINE.search(icon.prompt or "")
        if last is not None and icon.model != UPLOAD_MODEL:
            if icon.status == "failed":
                return last.group(1)
            if icon.notice:
                return "green" if last.group(1) == "magenta" else "magenta"
    reference = _reference(db, subject)
    purple, green = _hues(reference.data) if reference is not None else (0.0, 0.0)
    if max(purple, green) > 0.04:
        return "green" if purple > green else "magenta"
    kind = subject.monster or subject.block
    texts = [kind.name, kind.creature_type] if kind is not None else []
    texts += [wording.appearance or _appearance(db, subject), wording.note, wording.pose]
    return "green" if PURPLE_WORDS.search(" ".join(texts)) else "magenta"


def _hues(data: bytes) -> tuple[float, float]:
    """The shares of a picture that are strongly purple or pink, and strongly green."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            source.thumbnail((96, 96))
            hue, saturation, value = source.convert("RGB").convert("HSV").split()
    except (OSError, SyntaxError, ValueError):
        return 0.0, 0.0
    strong = ImageChops.multiply(_over(saturation, 90), _over(value, 70))
    purple, green = _over(hue, 190, 245), _over(hue, 50, 120)
    return _share(ImageChops.multiply(strong, purple)), _share(ImageChops.multiply(strong, green))


def _subject_lines(db: Session, subject: Subject, wording: Wording, *, portrait: bool) -> list[str]:
    appearance, note = wording.appearance or _appearance(db, subject), wording.note
    size = "medium"
    if subject.character is not None:
        head, note = SUBJECT_CHARACTER, ""
    elif subject.monster is not None:
        monster = subject.monster
        size = battle_monsters.size_of(monster.size)
        head = SUBJECT_MONSTER.format(name=monster.name, kind=_kind_line(monster))
    elif subject.block is not None:
        block = subject.block
        size = battle_monsters.size_of(block.size)
        npc = _only_npc(db, subject)
        # Never an NPC's name: what cannot be painted is not sent.
        identity = (scenes.npc_identity(npc) or UNKNOWN_IDENTITY) if npc is not None else block.name
        head = SUBJECT_BLOCK.format(identity=identity, kind=_kind_line(block))
        head = head.replace(" ()", "")
    else:
        raise ValueError("empty subject")
    written = WRITTEN_APPEARANCE if portrait else APPEARANCE
    return [
        f"{head} {PORTRAIT_REFERENCE}" if portrait else head,
        written.format(appearance=appearance) if appearance else "",
        NOTE_LINE.format(note=note) if note else "",
        ICON_SCALE[size],
    ]


def build_prompt(
    db: Session, subject: Subject, wording: Wording | None = None, key: str = "magenta"
) -> ScenePrompt:
    """Same secrecy as the scenes: visual sheets, race, gender and age, printed name, size and
    type, the DM's own words and the portrait. Never notes, dossiers, descriptions, nor the name of
    a character or an NPC."""
    wording = (wording or Wording()).cleaned()
    reference = _reference(db, subject)
    lines = _subject_lines(db, subject, wording, portrait=reference is not None)
    sections = [
        ICON_TASK,
        "\n".join(line for line in lines if line),
        POSE_LINE.format(pose=wording.pose or _default_pose(db, subject)),
        ICON_GAZE,
        ICON_FRAMING,
        ICON_GROUND,
        ICON_LIGHT,
        ICON_SOLID,
        ICON_BACKGROUND.format(name=key, code=KEY_COLORS[key]),
        ICON_RULES,
    ]
    return ScenePrompt("\n\n".join(sections), [reference] if reference is not None else [])


# --- Guarded submit and job -----------------------------------------------------------------------


def submit(
    db: Session,
    subject: Subject,
    *,
    wording: Wording | None = None,
    again: bool = False,
    settings: Settings | None = None,
) -> tuple[TokenIcon, bool]:
    """THE ONLY WAY a paid icon starts. Returns (icon, created): only a created job needs
    `run_icon_job`. Refused before any row exists when nothing can be made; a kind that is being
    made, or that has a picture unless `again`, is given back as it is: a second tap never pays."""
    if not scenes.is_configured(settings):
        raise SceneGenerationError("not_configured")
    wording = (wording or Wording()).cleaned()
    if not can_make(db, subject, wording.appearance):
        raise SceneGenerationError("description_missing")
    icon = icon_of(db, subject, lock=True)
    if icon is not None:
        if effective_status(icon) == "pending" or (has_picture(icon) and not again):
            return icon, False
    else:
        icon = TokenIcon(**subject.columns)
        db.add(icon)
    key = key_for(db, subject, wording, icon)
    icon.status = "pending"
    icon.error = ""
    # Only his own words are kept: a text the app wrote may change later.
    icon.note = wording.note
    icon.appearance = "" if wording.appearance == _appearance(db, subject) else wording.appearance
    icon.pose = "" if wording.pose == _default_pose(db, subject) else wording.pose
    icon.prompt = build_prompt(db, subject, wording, key).text
    icon.requested_at = utcnow()
    try:
        db.commit()
    except IntegrityError:  # two first taps at the same time: the other one made the row
        db.rollback()
        other = icon_of(db, subject)
        if other is None:
            raise
        return other, False
    return icon, True


def _icon_settings(settings: Settings) -> Settings:
    """The app's Google client, with the icons' own model, size and ratio."""
    return settings.model_copy(
        update={
            "gemini_image_model": settings.token_icon_model,
            "scene_image_size": settings.token_icon_size,
            "scene_aspect_ratio": ICON_RATIO,
        }
    )


def run_icon_job(icon_id: int, source: SceneImageSource | None = None) -> None:
    """Make the picture of a pending icon (background task, own session). A failure keeps the
    previous picture. The result is dropped when the row was removed, filled by an upload or asked
    for again in the meantime."""
    settings = get_settings()
    with get_session_factory()() as db:
        icon = db.get(TokenIcon, icon_id)
        if icon is None or icon.status != "pending":
            return
        asked_at = icon.requested_at
        encoded, error = EncodedIcon(b"", "disc"), ""
        client: GeminiImageClient | None = None
        try:
            reference = _reference(db, _subject_of_icon(db, icon))
            prompt = ScenePrompt(icon.prompt, [reference] if reference is not None else [])
            db.commit()  # no transaction stays open during the call
            if source is None:
                client = GeminiImageClient.from_settings(_icon_settings(settings))
                source = client
            encoded = encode_icon(source.generate(prompt).data)
        except SceneGenerationError as exc:
            error = _failure(exc)
        except Exception:
            logger.exception("Token icon %s failed", icon_id)
            error = PROCESSING_ERROR
        finally:
            if client is not None:
                client.close()
        db.rollback()
        icon = db.scalar(
            select(TokenIcon)
            .where(TokenIcon.id == icon_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if icon is None or icon.status != "pending" or icon.requested_at != asked_at:
            return
        if error:
            icon.status = "failed"
            icon.error = error[:2000]
        else:
            store_picture(icon, encoded, model=settings.token_icon_model)
        db.commit()


def _failure(exc: SceneGenerationError) -> str:
    """What the panel says. Google refuses harmless texts now and then: a shorter one passes."""
    words = exc.detail.removeprefix("HTTP 400").strip()
    if exc.code != "blocked" and not REFUSED_WORDS.search(words):
        return exc.message
    said = f" Its answer: « {words} »" if words else ""
    return f"{REFUSED}{said}"


def store_picture(icon: TokenIcon, encoded: EncodedIcon, *, model: str) -> None:
    """Put a picture made by `encode_icon` on the row (the caller commits)."""
    icon.image = encoded.picture
    icon.image_sha256 = hashlib.sha256(encoded.picture).hexdigest()
    icon.shape = encoded.shape
    notice = NOTICES.get(encoded.problem, "")
    made = notice and model not in (UPLOAD_MODEL, FILE_MODEL)
    icon.notice = f"{notice} {AGAIN_NOTICE}" if made else notice
    icon.model = model[:60]
    icon.status = "done"
    icon.error = ""


def upload(db: Session, subject: Subject, data: bytes) -> TokenIcon:
    """The DM's own picture for a kind: free, no Google call. The caller commits."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise MediaError("too_large")
    if detect_kind(data) != "raster":
        raise MediaError("unsupported")
    encoded = encode_icon(data)
    icon = icon_of(db, subject, lock=True)
    if icon is None:
        icon = TokenIcon(**subject.columns)
        db.add(icon)
    store_picture(icon, encoded, model=UPLOAD_MODEL)
    db.flush()
    return icon


def mirror(db: Session, subject: Subject) -> None:
    """Turn the stored figure round for good: the boards expect a picture that looks right. Free.
    The caller commits."""
    icon = icon_of(db, subject, lock=True)
    if icon is None or not has_picture(icon) or icon.shape != "figure":
        raise MediaError("no_figure")
    with Image.open(io.BytesIO(icon.image)) as stored:
        turned = _webp(ImageOps.mirror(stored.convert("RGBA")))
    icon.image = turned
    icon.image_sha256 = hashlib.sha256(turned).hexdigest()
    if icon.model == FILE_MODEL:
        icon.model = UPLOAD_MODEL  # the DM's choice now: `load-token-icons` keeps it
    db.flush()


def remove(db: Session, subject: Subject) -> None:
    """Back to the plain disc, for every token of that kind. The caller commits."""
    icon = icon_of(db, subject, lock=True)
    if icon is not None:
        db.delete(icon)
        db.flush()
