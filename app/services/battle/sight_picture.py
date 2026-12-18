"""The picture of the map one player gets: lit where he sees, fading into black around it.

The dark is in the bytes: nothing has to be hidden by the page. Made with Pillow when first asked
for and kept in memory, in small numbers: the site runs on one small machine. Cache keys are content
hashes, so nothing ever has to be forgotten by hand.
"""

import io
from collections import OrderedDict
from threading import Lock

from PIL import Image, ImageChops, ImageDraw, UnidentifiedImageError

from app.models import Battle, BattleMap
from app.services.battle.battles import BattleError
from app.services.battle.sight import UNIT, Sight

LONG_SIDE = 1600
QUALITY = 78
MEDIA_TYPE = "image/jpeg"
DARK = (14, 13, 12)  # `--ebony-0`: the dark melts into the page
BASES_KEPT = 2  # about 5 MB each
PICTURES_KEPT = 32  # 0.1 to 0.2 MB each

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
    """255 where the picture shows, 0 where it is dark: the ground is the `glow`, one smooth fade
    on both sides of the edge (no cut on the line); the walls in view (`faces`, white in `shade`)
    show whole up to their exact edge. Nothing but `sight` is read: the same sight gives the same
    bytes."""
    width, height = size[0] / sight.cols, size[1] / sight.rows
    core = Image.new("L", size, 0)
    pen = ImageDraw.Draw(core)
    for floor in sight.floors:
        pen.polygon([(x * width, y * height) for x, y in floor], fill=255)
    for x0, y0, x1, y1 in sight.faces:
        box = (round(x0 * width), round(y0 * height), round(x1 * width) - 1, round(y1 * height) - 1)
        if box[2] >= box[0] and box[3] >= box[1]:
            pen.rectangle(box, fill=255)
    small = (sight.cols * UNIT, sight.rows * UNIT)
    shade, glow = (
        Image.frombytes("L", small, layer).resize(size, Image.Resampling.BILINEAR)
        for layer in (sight.shade, sight.glow)
    )
    return ImageChops.lighter(ImageChops.multiply(core, shade), glow)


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
            if sight.glow:
                dark = Image.new("RGB", image.size, DARK)
                image = Image.composite(image, dark, _mask(sight, image.size))
            output = io.BytesIO()
            image.save(output, "JPEG", quality=QUALITY)
            found = output.getvalue()
        return _keep(_pictures, key, found, PICTURES_KEPT)
