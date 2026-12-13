"""Token icons of the battle board: one generated picture per KIND of token (a played character, a
Monster Manual monster, an app stat block), made when the DM asks, stored and reused by every token
of that kind in every battle. Nothing is ever made or made again automatically.

`submit` is the only way a paid picture starts. `player_icons` is the owner of the pictures a
player gets. A token points to no icon: `subject_of` says which kind it is.

THE STYLE of the pictures lives in three places only, so that it can change without touching
anything else: the prompt constants below (« Style 1 of 3 »), `encode_icon` (« Style 2 of 3 ») and
the block « Token icon style (3 of 3) » of `app.css`.
"""

import hashlib
import io
import logging
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError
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
from app.services import battle_monsters
from app.services import scene_images as scenes
from app.services.battles import player_token, player_window, visible_tokens
from app.services.media_processing import (
    MAX_IMAGE_PIXELS,
    MAX_UPLOAD_BYTES,
    MediaError,
    detect_kind,
)
from app.services.scene_images import (
    GeminiImageClient,
    ReferenceImage,
    SceneGenerationError,
    SceneImageSource,
    ScenePrompt,
)

logger = logging.getLogger(__name__)

NOTE_LIMIT = 300
UPLOAD_MODEL = "upload"
PROCESSING_ERROR = "The image could not be processed."

# --- Style 1 of 3: the prompt (tests compare with these constants) --------------------------------

ICON_TASK = (
    "One square picture (1:1) of a single creature, made to be shown very small inside a round "
    "game token on a top-down battle map."
)
SUBJECT_CHARACTER = "SUBJECT: a character of a fantasy world."
SUBJECT_MONSTER = (
    "SUBJECT: {name}, a creature of Dungeons & Dragons ({kind}), as it is usually depicted."
)
SUBJECT_BLOCK = "SUBJECT: {identity} ({kind})."
UNKNOWN_IDENTITY = "a character of a fantasy world"
PORTRAIT_REFERENCE = (
    "The attached picture is this character's portrait: keep exactly the same face, skin colour, "
    "eyes, hair, horns or ears, and the same clothing. Do not copy its background, its framing or "
    "its light."
)
WRITTEN_APPEARANCE = "Written appearance: {appearance}"  # beside a portrait
APPEARANCE = "Appearance: {appearance}"
NOTE_LINE = "The Game Master adds: {note}"
ICON_SCALE = {
    "tiny": "Scale: tiny, no bigger than a cat. Show the whole creature.",
    "small": "Scale: small, the height of a child.",
    "medium": "",
    "large": "Scale: large, twice the height of a man: broad and heavy in the frame.",
    "huge": "Scale: huge, as tall as a house: its head and shoulders fill the frame.",
    "gargantuan": (
        "Scale: gargantuan, as big as a tower: only its head and neck fit in the frame."
    ),
}
ICON_FRAMING = (
    "FRAMING: head and shoulders for a humanoid; head and upper body for a beast or a monster; "
    "the whole body when the creature is compact (a spider, an ooze, a swarm). The subject is "
    "centred, faces the viewer with the head turned slightly to one side, and is seen from "
    "slightly above. It fills about four fifths of the picture and stays whole inside a centred "
    "circle: the corners of the square will be cut off."
)
ICON_LIGHT = (
    "LOOK: photorealistic, like a close-up from a big-budget live-action fantasy film: real skin, "
    "fur, scales, cloth and metal. One soft key light from the upper left and a thin warm rim "
    "light along the right edge, so the outline stands out. Strong contrast, a clear silhouette, "
    "bold simple shapes: the creature must still be recognised when the picture is 30 pixels wide."
)
ICON_BACKGROUND = (
    "BACKGROUND: plain, very dark charcoal, a little lighter behind the head. Nothing else: no "
    "scenery, no floor, no objects."
)
ICON_RULES = (
    "RULES: one creature only. No frame, no ring, no border, no badge. No text, letters, numbers "
    "or watermark. No drawing, no painting, no ink, no cartoon, no anime, no game-art rendering."
)
ICON_RATIO = "1:1"

# --- Style 2 of 3: the image processing -----------------------------------------------------------

ICON_EDGE = 384
ICON_QUALITY = 86


def encode_icon(data: bytes) -> bytes:
    """The stored picture: centre-cropped to a square, 384 x 384, WebP. The alpha channel is kept
    (a medallion has none to speak of, a cut-out figure needs it). No metadata goes through: a
    file may carry the creature's name. `MediaError` when it is not a readable picture."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise MediaError("too_large")
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except Image.DecompressionBombError as exc:
        raise MediaError("too_large") from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise MediaError("unsupported") from exc
    image = ImageOps.fit(image, (ICON_EDGE, ICON_EDGE), Image.Resampling.LANCZOS)
    image.info.clear()
    output = io.BytesIO()
    image.save(output, "WEBP", quality=ICON_QUALITY, method=6)
    return output.getvalue()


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
    found = select(BattleToken.id, TokenIcon.id, TokenIcon.image_sha256).where(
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
        token_id: IconRef(icon_id, _version(sha))
        for query in (characters, creatures)
        for token_id, icon_id, sha in db.execute(query)
    }


def player_icons(db: Session, battle: Battle, tokens: list[BattleToken]) -> dict[int, str]:
    """THE OWNER of the pictures a player gets: token id -> version, for the tokens passed (always
    `battles.visible_tokens`). Never an icon id: the player's URL is made from the token id."""
    icons = icons_of(db, battle)
    return {
        token.id: icons[token.id].version
        for token in tokens
        if token.id in icons and not token.hidden
    }


def player_icon_bytes(db: Session, player: User, token_id: int) -> tuple[bytes, str] | None:
    """The picture of a token this player sees now, and its hash. None for every other id: out of
    view, hidden, without picture, of another battle, or unknown look the same."""
    own = player_token(db, player)
    window = player_window(own.battle, own) if own is not None else None
    if own is None or window is None:
        return None
    seen = [token for token in visible_tokens(own.battle, window) if token.id == token_id]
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


def can_make(db: Session, subject: Subject) -> bool:
    """A character needs something to look like: a portrait or a written appearance."""
    if subject.character is None:
        return True
    return bool(_appearance(db, subject)) or _reference(db, subject) is not None


def price_label(settings: Settings | None = None) -> str:
    return f"about ${(settings or get_settings()).token_icon_price:.2f}"


@dataclass(frozen=True)
class IconBlock:
    """The « Icon » block of the DM's panel."""

    subject_kind: str
    status: str  # "none" | "pending" | "failed" | "done": the latest job
    error: str
    version: str  # "" = no picture
    can_make: bool
    configured: bool
    price: str
    note: str

    @property
    def key(self) -> str:
        """Digest for the status poll."""
        state = repr((self.status, self.version, self.error))
        return hashlib.sha256(state.encode("utf-8")).hexdigest()[:12]


def block_of(db: Session, token: BattleToken, settings: Settings | None = None) -> IconBlock | None:
    """None for a token that has no kind: it stays a plain disc."""
    subject = subject_of(db, token)
    if subject is None:
        return None
    icon = icon_of(db, subject)
    status = effective_status(icon) if icon is not None else "none"
    error = icon.error if icon is not None and status == "failed" else ""
    if status == "failed" and not error:
        error = "This took too long and was abandoned."
    return IconBlock(
        subject_kind=subject.kind,
        status=status,
        error=error,
        version=_version(icon.image_sha256) if icon is not None else "",
        can_make=can_make(db, subject),
        configured=scenes.is_configured(settings),
        price=price_label(settings),
        note=icon.note if icon is not None else "",
    )


# --- Prompt ---------------------------------------------------------------------------------------


def _kind_line(source: Monster | StatBlock) -> str:
    return " ".join(part.strip() for part in (source.size, source.creature_type) if part.strip())


def _subject_lines(db: Session, subject: Subject, note: str, *, portrait: bool) -> list[str]:
    appearance = _appearance(db, subject)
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


def build_prompt(db: Session, subject: Subject, note: str = "") -> ScenePrompt:
    """Same secrecy as the scenes: visual sheets, race, gender and age, printed name, size and
    type, the DM's note and the portrait. Never notes, dossiers, descriptions, nor the name of a
    character or an NPC."""
    reference = _reference(db, subject)
    lines = _subject_lines(db, subject, _clean_note(note), portrait=reference is not None)
    sections = [
        ICON_TASK,
        "\n".join(line for line in lines if line),
        ICON_FRAMING,
        ICON_LIGHT,
        ICON_BACKGROUND,
        ICON_RULES,
    ]
    return ScenePrompt("\n\n".join(sections), [reference] if reference is not None else [])


def _clean_note(note: str) -> str:
    return " ".join(note.split())[:NOTE_LIMIT]


# --- Guarded submit and job -----------------------------------------------------------------------


def submit(
    db: Session,
    subject: Subject,
    *,
    note: str = "",
    again: bool = False,
    settings: Settings | None = None,
) -> tuple[TokenIcon, bool]:
    """THE ONLY WAY a paid icon starts. Returns (icon, created): only a created job needs
    `run_icon_job`. Refused before any row exists when nothing can be made; a kind that is being
    made, or that has a picture unless `again`, is given back as it is: a second tap never pays."""
    if not scenes.is_configured(settings):
        raise SceneGenerationError("not_configured")
    if not can_make(db, subject):
        raise SceneGenerationError("description_missing")
    icon = icon_of(db, subject, lock=True)
    if icon is not None:
        if effective_status(icon) == "pending" or (has_picture(icon) and not again):
            return icon, False
    else:
        icon = TokenIcon(**subject.columns)
        db.add(icon)
    icon.status = "pending"
    icon.error = ""
    icon.note = _clean_note(note)
    icon.prompt = build_prompt(db, subject, note).text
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
        picture, error = b"", ""
        client: GeminiImageClient | None = None
        try:
            reference = _reference(db, _subject_of_icon(db, icon))
            prompt = ScenePrompt(icon.prompt, [reference] if reference is not None else [])
            db.commit()  # no transaction stays open during the call
            if source is None:
                client = GeminiImageClient.from_settings(_icon_settings(settings))
                source = client
            picture = encode_icon(source.generate(prompt).data)
        except SceneGenerationError as exc:
            error = exc.message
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
            store_picture(icon, picture, model=settings.token_icon_model)
        db.commit()


def store_picture(icon: TokenIcon, picture: bytes, *, model: str) -> None:
    """Put a picture made by `encode_icon` on the row (the caller commits)."""
    icon.image = picture
    icon.image_sha256 = hashlib.sha256(picture).hexdigest()
    icon.model = model[:60]
    icon.status = "done"
    icon.error = ""


def upload(db: Session, subject: Subject, data: bytes) -> TokenIcon:
    """The DM's own picture for a kind: free, no Google call. The caller commits."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise MediaError("too_large")
    if detect_kind(data) != "raster":
        raise MediaError("unsupported")
    picture = encode_icon(data)
    icon = icon_of(db, subject, lock=True)
    if icon is None:
        icon = TokenIcon(**subject.columns)
        db.add(icon)
    store_picture(icon, picture, model=UPLOAD_MODEL)
    db.flush()
    return icon


def remove(db: Session, subject: Subject) -> None:
    """Back to the plain disc, for every token of that kind. The caller commits."""
    icon = icon_of(db, subject, lock=True)
    if icon is not None:
        db.delete(icon)
        db.flush()
