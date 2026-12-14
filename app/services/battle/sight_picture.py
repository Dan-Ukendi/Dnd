"""The picture of the map one player gets: lit where he sees, fading into black elsewhere.

The dark is in the bytes: nothing has to be hidden by the page. Made with Pillow when first asked
for and kept in memory, in small numbers: the site runs on one small machine. Cache keys are content
hashes, so nothing ever has to be forgotten by hand.
"""

import io
from collections import OrderedDict
from collections.abc import Collection
from threading import Lock

from PIL import Image, ImageChops, ImageFilter, UnidentifiedImageError

from app.models import Battle, BattleMap
from app.services.battle.battle_paths import Cell
from app.services.battle.battles import BattleError
from app.services.battle.sight import Sight, everything

LONG_SIDE = 1600
QUALITY = 78
MEDIA_TYPE = "image/jpeg"
DARK = (14, 13, 12)  # `--ebony-0`: the dark melts into the page
BASES_KEPT = 2  # about 5 MB each
PICTURES_KEPT = 32  # about 0.1 MB each

# The fades: a mask of `CELL` pixels a square, blurred, then read through a table. `PAD` squares
# around it repeat the edge: the end of the map is no shadow.
CELL = 8
PAD = 2


def _table(dark: int, light: int) -> list[int]:
    return [min(max((value - dark) * 255 // (light - dark), 0), 255) for value in range(256)]


OPEN = (0.45 * CELL, _table(40, 190))  # the edge of a shadow on open ground, half over the dark
BLOCK = (0.45 * CELL, _table(128, 218))  # rock and buildings turn dark before their far side
WALL = (0.2 * CELL, _table(128, 190))  # up to the thin wall: not a strip of the room behind it

_lock = Lock()  # one picture at a time: five phones asking at once share the decoded map
_bases: OrderedDict[str, Image.Image] = OrderedDict()
_pictures: OrderedDict[tuple[str, str], bytes] = OrderedDict()


def clear() -> None:
    with _lock:
        _bases.clear()
        _pictures.clear()


def _keep[K, V](cache: OrderedDict[K, V], key: K, value: V, limit: int) -> V:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > limit:
        cache.popitem(last=False)
    return value


def _base(battle_map: BattleMap) -> Image.Image:
    found = _bases.get(battle_map.image_sha256)
    if found is None:
        try:
            with Image.open(io.BytesIO(battle_map.image)) as source:
                image = source.convert("RGB")
        except (UnidentifiedImageError, OSError) as exc:
            raise BattleError("unreadable image") from exc
        scale = min(LONG_SIDE / max(image.size), 1)
        size = (round(image.width * scale), round(image.height * scale))
        found = image.resize(size, Image.Resampling.BILINEAR)
    return _keep(_bases, battle_map.image_sha256, found, BASES_KEPT)


def _mask(sight: Sight, size: tuple[int, int]) -> Image.Image:
    """255 where the picture shows, 0 where it is dark."""
    cols, rows = sight.cols, sight.rows
    wide = (cols + 2 * PAD, rows + 2 * PAD)
    edge = PAD * CELL

    def squares(cells: Collection[Cell]) -> Image.Image:
        return Image.frombytes(
            "L",
            wide,
            bytes(
                255 if (min(max(col, 0), cols - 1), min(max(row, 0), rows - 1)) in cells else 0
                for row in range(-PAD, rows + PAD)
                for col in range(-PAD, cols + PAD)
            ),
        )

    def faded(plain: Image.Image, fade: tuple[float, list[int]]) -> Image.Image:
        blur, table = fade
        mask = plain.resize((wide[0] * CELL, wide[1] * CELL), Image.Resampling.NEAREST)
        mask = mask.filter(ImageFilter.GaussianBlur(blur)).point(table)
        mask = mask.crop((edge, edge, edge + cols * CELL, edge + rows * CELL))
        return mask.resize(size, Image.Resampling.BILINEAR)

    everywhere = everything(cols, rows).lit
    mask = faded(squares(sight.lit), OPEN)
    if sight.rim:
        mask = ImageChops.darker(mask, faded(squares(everywhere - sight.rim), BLOCK))
    if sight.walled:
        allowed = squares(everywhere - sight.walled)
        mask = ImageChops.darker(mask, faded(allowed, WALL))
        inside = allowed.crop((PAD, PAD, PAD + cols, PAD + rows))
        mask = ImageChops.darker(mask, inside.resize(size, Image.Resampling.NEAREST))
    return mask


def player_picture(battle: Battle, sight: Sight) -> bytes:
    """The whole map as JPEG, dark out of `sight`."""
    battle_map = battle.map
    if battle_map is None:
        raise BattleError("no map image")
    key = (battle_map.image_sha256, sight.key)
    with _lock:
        found = _pictures.get(key)
        if found is None:
            image = _base(battle_map)
            if len(sight.lit) < sight.cols * sight.rows:
                dark = Image.new("RGB", image.size, DARK)
                image = Image.composite(image, dark, _mask(sight, image.size))
            output = io.BytesIO()
            image.save(output, "JPEG", quality=QUALITY)
            found = output.getvalue()
        return _keep(_pictures, key, found, PICTURES_KEPT)
