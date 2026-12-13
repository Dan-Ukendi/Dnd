import colorsys
import hashlib
import io
import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, UnidentifiedImageError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Battle, BattleMap, BattleToken, Character, User, utcnow

PLAYER_WINDOW_SHARE = 0.5
PLAYER_WINDOW_MIN = 5
MAX_SOURCE_BYTES = 40 * 1024 * 1024
MAP_LONG_SIDE = 2400
MAP_QUALITY = 80
THUMBNAIL_SIZE = 480
THUMBNAIL_QUALITY = 70
MAX_ENEMIES_PER_COLOR = 12
LABEL_LENGTH = 60
NAME_LENGTH = 100
GRID_IN_NAME = re.compile(r"(?<!\d)(\d{1,3})\s*[x×]\s*(\d{1,3})(?!\d)")


@dataclass(frozen=True)
class TokenColor:
    key: str
    label: str
    color: str
    mark: str = ""


# One colour system for every token (2026-12-04). The four groups never share a colour, and a
# token never takes a colour already on the map of its battle (`_free_color`). Enemy types avoid
# red, orange, brown and gray (the players' side) and carry a letter, shown on the token, so
# they can be told apart without seeing colours.
ENEMY_COLORS = (
    TokenColor("noir", "Black", "#111111", "A"),
    TokenColor("bleu", "Blue", "#1864ab", "B"),
    TokenColor("jaune", "Yellow", "#ffe600", "C"),
    TokenColor("vert", "Green", "#2b8a3e", "D"),
    TokenColor("violet", "Purple", "#9c36b5", "E"),
    TokenColor("cyan", "Cyan", "#00e5ff", "F"),
)
ENEMY_COLOR_BY_KEY = {color.key: color for color in ENEMY_COLORS}
ENEMY_MARKS = {color.color: color.mark for color in ENEMY_COLORS}
# Enemy colours of battles created before 2026-12-04 keep a letter too.
ENEMY_MARKS |= {"#2f9e44": "D", "#7b2cbf": "E", "#e8590c": "G", "#1c7ed6": "B"}
ENEMY_SIZES = ("tiny", "small", "medium", "large", "huge", "gargantuan")

# Fixed colour of a played character, by lower-cased first name: nobody else ever gets it.
PARTY_COLORS = {"zilvra": "#9a9a9a", "khaetar": "#c0392b", "lilith": "#d0bfff"}
PLAYER_COLORS = ("#ffd8a8", "#96f2d7", "#748ffc", "#c0eb75")
GUEST_COLORS = ("#e64980", "#20c997", "#f8f9fa", "#ff922b")


@dataclass(frozen=True)
class LibraryEntry:
    title: str
    path: str
    grid: tuple[int, int] | None = None


LIBRARY = (
    LibraryEntry("Clairière en forêt", "il_1588xN.2796267092_aezx.webp"),
    LibraryEntry(
        "Mine abandonnée",
        "AbandonedMinePublic/Abandoned Mine Public/Abandoned-Mine-Gridded-26x39-MapPublic.jpg",
    ),
    LibraryEntry(
        "Village englouti",
        "FloodedAbandonedVillagePublic/Flooded Abandoned Village Public/"
        "Flooded-Abandoned-Village-Gridded-26x39-MapPublic.jpg",
    ),
    LibraryEntry(
        "Pont hanté",
        "HauntedBridgePublic/Haunted Bridge Public/Haunted-Bridge-Gridded-26x39-MapPublic.jpg",
    ),
    LibraryEntry(
        "Tombeau de la jungle",
        "JungleDungeonTombPublic/Jungle Dungeon Tomb Public/"
        "Jungle-Dungeon-Tomb-Gridded-26x39-MapPublic.jpg",
    ),
    LibraryEntry(
        "Cathédrale sacrée",
        "SacredCathedralPublic/Sacred Cathedral Public/"
        "Sacred-Cathedral-Gridded-46x66-MapPublic.jpg",
    ),
    LibraryEntry(
        "Site rituel du marais",
        "SwampRitualSitePublic/Swamp Ritual Site Public/"
        "Swamp-Ritual-Site-Gridded-26x39-MapPublic.jpg",
    ),
    LibraryEntry(
        "Repaire des loups-garous",
        "WerewolfDenPublic/Werewolf Den Public/Werewolf-Den-Gridded-26x39-MapPublic.jpg",
    ),
    LibraryEntry(
        "Sous la ville",
        "Isabella's Hidden Room Maps/Underneath the City (digital, grid, clutter).jpg",
    ),
    LibraryEntry(
        "Toundra arctique",
        "Battle Map Variety Pack #1 from Rune Foundry/Digital/Arctic Tundra (digital, grid).jpg",
    ),
    LibraryEntry(
        "Donjon classique",
        "Battle Map Variety Pack #1 from Rune Foundry/Digital/"
        "Classic Dungeon (digital, clutter).jpg",
    ),
    LibraryEntry(
        "Oasis du désert",
        "Battle Map Variety Pack #1 from Rune Foundry/Digital/Desert Oasis (digital, grid).jpg",
    ),
    LibraryEntry(
        "Campement forestier",
        "Battle Map Variety Pack #1 from Rune Foundry/Digital/"
        "Forest Encampment (digital, day, grid).jpg",
    ),
    LibraryEntry(
        "Carrefour de montagne",
        "Battle Map Variety Pack #1 from Rune Foundry/Digital/"
        "Mountain Crossroads (digital, grid).jpg",
    ),
    LibraryEntry(
        "Plage tropicale",
        "Battle Map Variety Pack #1 from Rune Foundry/Digital/Tropical Beach (digital, grid).jpg",
    ),
    LibraryEntry(
        "Taverne et auberge (rez-de-chaussée)",
        "Taverns and Inns Map Pack from Rune Foundry/Digital/"
        "Tavern and Inn Combo (main floor, digital).jpg",
        (23, 16),
    ),
    LibraryEntry(
        "Taverne et auberge (étage)",
        "Taverns and Inns Map Pack from Rune Foundry/Digital/"
        "Tavern and Inn Combo (upstairs, digital).jpg",
        (23, 16),
    ),
    LibraryEntry(
        "Taverne et auberge (sous-sol)",
        "Taverns and Inns Map Pack from Rune Foundry/Digital/"
        "Tavern and Inn Combo (downstairs, covered, digital).jpg",
        (23, 16),
    ),
    LibraryEntry(
        "L'auberge du coin",
        "Taverns and Inns Map Pack from Rune Foundry/Digital/The Local Inn (digital).jpg",
        (23, 16),
    ),
    LibraryEntry(
        "Taverne traditionnelle",
        "Taverns and Inns Map Pack from Rune Foundry/Digital/Traditional Tavern (digital).jpg",
        (23, 16),
    ),
)


class BattleError(ValueError):
    pass


@dataclass(frozen=True)
class Window:
    col: int
    row: int
    cols: int
    rows: int

    @property
    def key(self) -> str:
        return f"{self.col}-{self.row}-{self.cols}-{self.rows}"

    def contains(self, token: BattleToken) -> bool:
        return (
            token.col is not None
            and token.row is not None
            and self.col <= token.col < self.col + self.cols
            and self.row <= token.row < self.row + self.rows
        )


@dataclass(frozen=True)
class EncodedMap:
    image: bytes
    thumbnail: bytes
    cols: int
    rows: int


def _webp(image: Image.Image, quality: int) -> bytes:
    output = io.BytesIO()
    image.save(output, "WEBP", quality=quality, method=5)
    return output.getvalue()


def _edge_profile(gray: Image.Image, vertical: bool) -> list[int]:
    width, height = gray.size
    if vertical:
        diff = ImageChops.difference(
            gray.crop((1, 0, width, height)), gray.crop((0, 0, width - 1, height))
        )
        return list(diff.resize((width - 1, 1), Image.Resampling.BOX).tobytes())
    diff = ImageChops.difference(
        gray.crop((0, 1, width, height)), gray.crop((0, 0, width, height - 1))
    )
    return list(diff.resize((1, height - 1), Image.Resampling.BOX).tobytes())


def _grid_count(profile: list[int], length: int) -> tuple[int, float] | None:
    mean = sum(profile) / len(profile) or 1
    scores: list[tuple[int, float]] = []
    for count in range(4, 121):
        cell = length / count
        if cell < 20:
            break
        peaks = [
            max(profile[max(round(k * cell) - 2, 0) : round(k * cell) + 1]) for k in range(1, count)
        ]
        scores.append((count, sum(peaks) / len(peaks) / mean))
    best = max((score for _, score in scores), default=0)
    if best < 2:
        return None
    count = max(count for count, score in scores if score >= 0.8 * best)
    return count, length / count


def detect_grid(image: Image.Image) -> tuple[int, int] | None:
    gray = image.convert("L")
    width, height = gray.size
    cols = _grid_count(_edge_profile(gray, vertical=True), width)
    rows = _grid_count(_edge_profile(gray, vertical=False), height)
    if cols is None or rows is None or abs(cols[1] / rows[1] - 1) > 0.1:
        return None
    return cols[0], rows[0]


def grid_from_name(name: str, width: int, height: int) -> tuple[int, int] | None:
    match = GRID_IN_NAME.search(name)
    if match is None:
        return None
    first, second = int(match.group(1)), int(match.group(2))
    if first == 0 or second == 0:
        return None
    straight = abs((width / first) / (height / second) - 1)
    swapped = abs((width / second) / (height / first) - 1)
    return (first, second) if straight <= swapped else (second, first)


def encode_map(data: bytes, name: str, grid: tuple[int, int] | None = None) -> EncodedMap:
    if len(data) > MAX_SOURCE_BYTES:
        raise BattleError("image too large")
    try:
        with Image.open(io.BytesIO(data)) as source:
            source.draft("RGB", (MAP_LONG_SIDE, MAP_LONG_SIDE))
            image = source.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise BattleError("unreadable image") from exc
    image.thumbnail((MAP_LONG_SIDE, MAP_LONG_SIDE), Image.Resampling.LANCZOS)
    grid = grid or grid_from_name(name, *image.size) or detect_grid(image)
    if grid is None:
        raise BattleError("grid not found")
    thumbnail = image.copy()
    thumbnail.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.Resampling.LANCZOS)
    return EncodedMap(_webp(image, MAP_QUALITY), _webp(thumbnail, THUMBNAIL_QUALITY), *grid)


def import_map(
    db: Session, title: str, data: bytes, filename: str, grid: tuple[int, int] | None = None
) -> tuple[BattleMap, str]:
    source_sha = hashlib.sha256(data).hexdigest()
    battle_map = db.scalar(
        select(BattleMap).where(or_(BattleMap.source_sha256 == source_sha, BattleMap.name == title))
    )
    if (
        battle_map is not None
        and battle_map.source_sha256 == source_sha
        and battle_map.name == title
        and battle_map.thumbnail is not None
    ):
        return battle_map, "unchanged"
    known_grid = grid
    if battle_map is not None and battle_map.source_sha256 == source_sha:
        known_grid = (battle_map.cols, battle_map.rows)
    encoded = encode_map(data, filename, known_grid)
    status = "updated"
    if battle_map is None:
        battle_map = BattleMap()
        db.add(battle_map)
        status = "created"
    battle_map.name = title
    battle_map.cols = encoded.cols
    battle_map.rows = encoded.rows
    battle_map.image = encoded.image
    battle_map.image_type = "image/webp"
    battle_map.image_sha256 = hashlib.sha256(encoded.image).hexdigest()
    battle_map.thumbnail = encoded.thumbnail
    battle_map.source_sha256 = source_sha
    db.commit()
    return battle_map, status


def import_library(
    db: Session, root: Path, entries: tuple[LibraryEntry, ...] = LIBRARY
) -> list[tuple[LibraryEntry, BattleMap | None, str]]:
    results: list[tuple[LibraryEntry, BattleMap | None, str]] = []
    for entry in entries:
        path = root / entry.path
        if not path.is_file():
            results.append((entry, None, "missing"))
            continue
        try:
            battle_map, status = import_map(
                db, entry.title, path.read_bytes(), path.name, entry.grid
            )
        except BattleError as exc:
            db.rollback()
            results.append((entry, None, f"error: {exc}"))
            continue
        results.append((entry, battle_map, status))
    return results


def library_size(db: Session) -> int:
    total = db.scalar(
        select(
            func.coalesce(
                func.sum(
                    func.length(BattleMap.image)
                    + func.coalesce(func.length(BattleMap.thumbnail), 0)
                ),
                0,
            )
        )
    )
    return int(total or 0)


def list_maps(db: Session) -> list[BattleMap]:
    """The map library: the imported maps (generated ones are listed with their place)."""
    return list(
        db.scalars(select(BattleMap).where(BattleMap.generated.is_(False)).order_by(BattleMap.name))
    )


def list_battles(db: Session) -> list[Battle]:
    return list(
        db.scalars(
            select(Battle)
            .options(selectinload(Battle.map))
            .order_by(Battle.started_at.desc(), Battle.id.desc())
        )
    )


def active_battle(db: Session) -> Battle | None:
    return db.scalar(
        select(Battle)
        .options(selectinload(Battle.tokens), selectinload(Battle.map))
        .where(Battle.ended_at.is_(None))
        .order_by(Battle.started_at.desc(), Battle.id.desc())
        .limit(1)
    )


def unique_label(wanted: str, taken: set[str], limit: int = LABEL_LENGTH) -> str:
    """`wanted`, or `wanted 2`, `wanted 3`… when it is taken (`taken`: folded labels, updated)."""
    candidate, number = wanted, 2
    while candidate.casefold() in taken:
        suffix = f" {number}"
        candidate = wanted[: limit - len(suffix)] + suffix
        number += 1
    taken.add(candidate.casefold())
    return candidate


def default_battle_name(db: Session) -> str:
    taken = {name.casefold() for name in db.scalars(select(Battle.name))}
    number = len(taken) + 1
    while f"combat {number}" in taken:
        number += 1
    return f"Combat {number}"


def party_characters(db: Session) -> list[Character]:
    """Every played character of an active player account, in creation order."""
    query = (
        select(Character)
        .join(User, User.id == Character.player_id)
        .options(selectinload(Character.player))
        .where(Character.is_guest.is_(False), User.is_active.is_(True))
        .order_by(Character.id)
    )
    return list(db.scalars(query))


def _first_name(character: Character) -> str:
    return (character.name.split() or ["?"])[0][:LABEL_LENGTH]


def party_color(db: Session, character: Character) -> str:
    known = PARTY_COLORS.get(_first_name(character).casefold())
    if known is not None:
        return known
    others = [
        member
        for member in party_characters(db)
        if _first_name(member).casefold() not in PARTY_COLORS
    ]
    index = next((i for i, member in enumerate(others) if member.id == character.id), len(others))
    return PLAYER_COLORS[index % len(PLAYER_COLORS)]


def _generated_color(number: int) -> str:
    """A spare colour when every listed one is on the map: light tints, golden-angle hues."""
    red, green, blue = colorsys.hls_to_rgb((number * 0.381966) % 1.0, 0.8, 0.9)
    return f"#{round(red * 255):02x}{round(green * 255):02x}{round(blue * 255):02x}"


def _free_color(battle: Battle, character: Character, preferred: str) -> str:
    """The character's colour, or the next one nobody holds: never one already in the battle,
    never an enemy colour, never the fixed colour of another played character."""
    own = PARTY_COLORS.get(_first_name(character).casefold()) if not character.is_guest else None
    blocked = {token.color.lower() for token in battle.tokens}
    blocked |= {color.color for color in ENEMY_COLORS}
    blocked |= {color for color in PARTY_COLORS.values() if color != own}
    for candidate in (preferred, *PLAYER_COLORS, *GUEST_COLORS):
        if candidate not in blocked:
            return candidate
    number = 0
    while _generated_color(number) in blocked:
        number += 1
    return _generated_color(number)


def player_mark(token: BattleToken) -> str:
    """The letter a PLAYER reads on a token: the enemy type's letter (never the copy number, which
    would tell how many enemies exist), or the character's initial."""
    if token.character_id is None:
        return ENEMY_MARKS.get(token.color.lower(), "")
    return next((char.upper() for char in token.label if char.isalnum()), "")


def token_mark(token: BattleToken) -> str:
    """What the DM reads on a token: the same letter, with the copy number (`B3`) when the enemy
    type has several tokens in the battle."""
    mark = player_mark(token)
    if token.character_id is not None or token.number is None or token.battle is None:
        return mark
    several = any(
        other is not token
        and other.character_id is None
        and other.color.lower() == token.color.lower()
        for other in token.battle.tokens
    )
    return f"{mark}{token.number}" if several else mark


def next_number(battle: Battle, color: str) -> int:
    """The copy number of the next enemy token of that colour."""
    return 1 + max(
        (
            token.number or 0
            for token in battle.tokens
            if token.character_id is None and token.color.lower() == color.lower()
        ),
        default=0,
    )


def enemy_token(
    battle: Battle,
    color: str,
    label: str,
    taken: set[str],
    size: str = "medium",
    *,
    hidden: bool = False,
) -> BattleToken:
    """A new enemy token, off the map, with its copy number. `taken`: the folded labels used."""
    token = BattleToken(
        label=unique_label(label[:LABEL_LENGTH], taken),
        color=color,
        size=size,
        hidden=hidden,
        number=next_number(battle, color),
        position=max((other.position for other in battle.tokens), default=-1) + 1,
    )
    battle.tokens.append(token)
    return token


def token_ink(color: str) -> str:
    """`dark` when the letter must be dark to stay readable on the token colour."""
    try:
        red, green, blue = (int(color[index : index + 2], 16) for index in (1, 3, 5))
    except ValueError:
        return "light"
    return "dark" if 0.299 * red + 0.587 * green + 0.114 * blue > 140 else "light"


def enemies_of_types(types: list[tuple[str, int, str]]) -> list[tuple[str, str]]:
    """One name per enemy type: `Troll` alone, `Troll 1`, `Troll 2`… when the type has several."""
    enemies: list[tuple[str, str]] = []
    for color_key, count, name in types:
        color = ENEMY_COLOR_BY_KEY.get(color_key)
        if color is None:
            raise BattleError("unknown colour")
        if not 0 <= count <= MAX_ENEMIES_PER_COLOR:
            raise BattleError("too many enemies")
        base = " ".join(name.split())[: LABEL_LENGTH - 3].strip() or color.label
        enemies.extend(
            (color_key, base if count == 1 else f"{base} {number}")
            for number in range(1, count + 1)
        )
    return enemies


def _party_token(db: Session, battle: Battle, character: Character, taken: set[str]) -> BattleToken:
    token = BattleToken(
        label=unique_label(_first_name(character), taken),
        color=_free_color(battle, character, party_color(db, character)),
        size="medium",
        character_id=character.id,
        position=len(battle.tokens),
    )
    battle.tokens.append(token)
    return token


def missing_characters(db: Session, battle: Battle) -> list[Character]:
    present = {token.character_id for token in battle.tokens}
    return [
        character
        for character in party_characters(db) + guest_characters(db)
        if character.id not in present
    ]


def guest_characters(db: Session, *, active_only: bool = True) -> list[Character]:
    query = (
        select(Character)
        .join(User, User.id == Character.player_id)
        .options(selectinload(Character.player))
        .where(Character.is_guest.is_(True))
        .order_by(Character.id)
    )
    if active_only:
        query = query.where(User.is_active.is_(True))
    return list(db.scalars(query))


def guest_color(db: Session, character: Character) -> str:
    earlier = db.scalar(
        select(func.count(Character.id)).where(
            Character.is_guest.is_(True), Character.id < character.id
        )
    )
    return GUEST_COLORS[(earlier or 0) % len(GUEST_COLORS)]


def _guest_token(db: Session, battle: Battle, character: Character, taken: set[str]) -> BattleToken:
    token = BattleToken(
        label=unique_label(" ".join(character.name.split())[:LABEL_LENGTH], taken),
        color=_free_color(battle, character, guest_color(db, character)),
        size="medium",
        character_id=character.id,
        position=len(battle.tokens),
    )
    battle.tokens.append(token)
    return token


def add_guest(db: Session, battle: Battle, character: Character) -> BattleToken:
    if not character.player.is_active:
        raise BattleError("not an active character")
    if any(token.character_id == character.id for token in battle.tokens):
        raise BattleError("already in the battle")
    taken = {token.label.casefold() for token in battle.tokens}
    if character.is_guest:
        return _guest_token(db, battle, character, taken)
    return _party_token(db, battle, character, taken)


def create_battle(
    db: Session, battle_map: BattleMap, name: str, enemies: list[tuple[str, str]]
) -> Battle:
    if len(enemies) > MAX_ENEMIES_PER_COLOR * len(ENEMY_COLORS):
        raise BattleError("too many enemies")
    name = " ".join(name.split())[:NAME_LENGTH] or default_battle_name(db)
    if db.scalar(select(Battle.id).where(func.lower(Battle.name) == name.casefold())):
        names = {value.casefold() for value in db.scalars(select(Battle.name))}
        name = unique_label(name, names, NAME_LENGTH)
    battle = Battle(name=name, map_id=battle_map.id)
    db.add(battle)
    taken: set[str] = set()
    for character in party_characters(db):
        _party_token(db, battle, character, taken)
    for guest in guest_characters(db):
        _guest_token(db, battle, guest, taken)
    for color_key, label in enemies:
        color = ENEMY_COLOR_BY_KEY.get(color_key)
        if color is None:
            raise BattleError("unknown colour")
        label = " ".join(label.split())[:LABEL_LENGTH] or color.label
        enemy_token(battle, color.color, label, taken)
    db.commit()
    return battle


def end_battle(battle: Battle) -> None:
    battle.ended_at = utcnow()


def resume_battle(battle: Battle) -> None:
    battle.ended_at = None
    battle.started_at = utcnow()


def player_token(db: Session, player: User) -> BattleToken | None:
    battle = active_battle(db)
    if battle is None:
        return None
    return db.scalar(
        select(BattleToken)
        .join(Character, Character.id == BattleToken.character_id)
        .where(BattleToken.battle_id == battle.id, Character.player_id == player.id)
        .order_by(BattleToken.position)
        .limit(1)
    )


def _window_side(cells: int) -> int:
    return min(cells, max(PLAYER_WINDOW_MIN, round(cells * PLAYER_WINDOW_SHARE)))


def window_at(battle: Battle, at_col: int, at_row: int) -> Window:
    """What a player whose token stands on that square sees of the map."""
    cols = _window_side(battle.cols)
    rows = _window_side(battle.rows)
    col = min(max(at_col - cols // 2, 0), battle.cols - cols)
    row = min(max(at_row - rows // 2, 0), battle.rows - rows)
    return Window(col, row, cols, rows)


def player_window(battle: Battle, token: BattleToken) -> Window | None:
    if token.col is None or token.row is None or battle.map is None:
        return None
    return window_at(battle, token.col, token.row)


def visible_tokens(battle: Battle, window: Window) -> list[BattleToken]:
    """THE OWNER of what a player sees of the tokens, hence of what blocks them: their window,
    without the tokens the DM hides. The view, its poll key, the occupied squares of a move and
    the icons players get all come from here."""
    return [token for token in battle.tokens if window.contains(token) and not token.hidden]


def crop_image(battle: Battle, window: Window) -> bytes:
    if battle.map is None:
        raise BattleError("no map image")
    with Image.open(io.BytesIO(battle.map.image)) as image:
        width, height = image.size
        box = (
            round(window.col * width / battle.cols),
            round(window.row * height / battle.rows),
            round((window.col + window.cols) * width / battle.cols),
            round((window.row + window.rows) * height / battle.rows),
        )
        return _webp(image.convert("RGB").crop(box), 82)
