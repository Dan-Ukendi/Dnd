"""Shops: TOML import, which shop is open, the catalogue view, purses and purchases."""

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.models import (
    SHOP_RARITIES,
    SHOP_TYPES,
    Character,
    CharacterPurchase,
    Place,
    Role,
    Shop,
    ShopItem,
    ShopSection,
    User,
    utcnow,
)
from app.services.characters import play as play_rules
from app.services.imports import ImportLine
from app.text import suggest

KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SHOP_KEYS = frozenset({"key", "name", "description", "keeper", "place", "type", "sections"})
# Shop types in the order the DM's Shops tab lists them ("" = not filed, shown last as « Other »).
SHOP_TYPE_LABELS = {
    "general": "General Goods",
    "gear": "Adventuring Gear",
    "arms": "Weapons & Armor",
    "alchemist": "Potions & Alchemy",
    "magic": "Magic Items",
    "scrolls": "Scrolls & Books",
    "tools": "Tools & Crafts",
    "mounts": "Mounts & Vehicles",
    "food": "Food, Drink & Lodging",
    "services": "Services & Hirelings",
    "black-market": "Black Market",
    "": "Other",
}
SHOP_TYPE_ICONS = {
    "general": "pouch",
    "gear": "pack",
    "arms": "sword",
    "alchemist": "flask",
    "magic": "gem",
    "scrolls": "scroll",
    "tools": "hammer",
    "mounts": "horseshoe",
    "food": "hearth",
    "services": "users",
    "black-market": "mask",
    "": "pouch",
}
SECTION_KEYS = frozenset({"name", "description", "items"})
ITEM_KEYS = frozenset({"name", "price", "category", "rarity", "attunement", "stock", "text"})
MAX_STOCK = 100000


class ShopError(Exception):
    pass


@dataclass
class ShopData:
    key: str
    name: str
    description: str
    keeper: str
    sections: list[dict[str, Any]]
    place: str = ""
    shop_type: str = ""


def shop_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.is_file():
            files.append(path)
    return files


def _table(value: object, where: str, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ShopError(f"{where}: must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ShopError(f"{where}: unknown keys {unknown}")
    return value


def _text(data: dict[str, Any], key: str, where: str, limit: int, *, required: bool) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ShopError(f"{where}: '{key}' must be text")
    value = value.strip()
    if required and not value:
        raise ShopError(f"{where}: '{key}' is required")
    if limit and len(value) > limit:
        raise ShopError(f"{where}: '{key}' is longer than {limit} characters")
    return value


def _item(raw: object, where: str, position: int) -> dict[str, Any]:
    data = _table(raw, where, ITEM_KEYS)
    rarity = _text(data, "rarity", where, 20, required=False)
    if rarity not in SHOP_RARITIES:
        raise ShopError(f"{where}: 'rarity' must be one of {list(SHOP_RARITIES)}")
    attunement = data.get("attunement", False)
    if not isinstance(attunement, bool):
        raise ShopError(f"{where}: 'attunement' must be true or false")
    stock = data.get("stock", 0)
    if isinstance(stock, bool) or not isinstance(stock, int) or not 0 <= stock <= MAX_STOCK:
        raise ShopError(f"{where}: 'stock' must be a whole number from 0 to {MAX_STOCK}")
    return {
        "position": position,
        "name": _text(data, "name", where, 200, required=True),
        "price": _text(data, "price", where, 100, required=True),
        "category": _text(data, "category", where, 200, required=False),
        "rarity": rarity,
        "attunement": attunement,
        "stock": stock,
        "text": _text(data, "text", where, 5000, required=False),
    }


def _section(raw: object, where: str, position: int) -> dict[str, Any]:
    data = _table(raw, where, SECTION_KEYS)
    items = data.get("items", [])
    if not isinstance(items, list):
        raise ShopError(f"{where}: 'items' must be a list of tables")
    return {
        "position": position,
        "name": _text(data, "name", where, 200, required=True),
        "description": _text(data, "description", where, 2000, required=False),
        "items": [_item(item, f"{where}, item {n}", n) for n, item in enumerate(items, 1)],
    }


def _shop(raw: object, where: str) -> ShopData:
    data = _table(raw, where, SHOP_KEYS)
    key = _text(data, "key", where, 100, required=True)
    if not KEY_RE.match(key):
        raise ShopError(f"{where}: 'key' must be kebab-case (lowercase letters, digits, hyphens)")
    sections = data.get("sections", [])
    if not isinstance(sections, list):
        raise ShopError(f"{where}: 'sections' must be a list of tables")
    shop_type = _text(data, "type", where, 20, required=False)
    if shop_type not in SHOP_TYPES:
        known = [kind for kind in SHOP_TYPES if kind]
        raise ShopError(f"{where}: 'type' must be one of {known}{suggest(shop_type, known)}")
    place = _text(data, "place", where, 80, required=False)
    if place and not KEY_RE.match(place):
        raise ShopError(f"{where}: 'place' must be a place key (kebab-case)")
    return ShopData(
        key=key,
        name=_text(data, "name", where, 200, required=True),
        description=_text(data, "description", where, 5000, required=False),
        keeper=_text(data, "keeper", where, 200, required=False),
        sections=[_section(s, f"{where}, section {n}", n) for n, s in enumerate(sections, 1)],
        place=place,
        shop_type=shop_type,
    )


def load_shop_file(path: Path) -> list[ShopData]:
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ShopError(f"cannot read {path.name}: {exc}") from exc
    unknown = sorted(set(document) - {"shops"})
    if unknown:
        raise ShopError(f"{path.name}: unknown sections {unknown}")
    shops = document.get("shops", [])
    if not isinstance(shops, list):
        raise ShopError(f"{path.name}: 'shops' must be a list of tables")
    return [_shop(raw, f"{path.name}, shop {n}") for n, raw in enumerate(shops, 1)]


def _count_items(shop: ShopData) -> int:
    return sum(len(section["items"]) for section in shop.sections)


def _same_head(row: Shop, data: ShopData, place_id: int | None) -> bool:
    stored = (row.name, row.description, row.keeper, row.place_id, row.shop_type)
    return stored == (data.name, data.description, data.keeper, place_id, data.shop_type)


def _same_sections(row: Shop, data: ShopData) -> bool:
    """True when the stored sections and items equal the file (is_open is not compared)."""
    stored = [
        (
            section.position,
            section.name,
            section.description,
            [
                {key: getattr(item, key) for key in _ITEM_FIELDS}
                for item in sorted(section.items, key=lambda item: item.position)
            ],
        )
        for section in sorted(row.sections, key=lambda section: section.position)
    ]
    wanted = [
        (
            section["position"],
            section["name"],
            section["description"],
            [{key: item[key] for key in _ITEM_FIELDS} for item in section["items"]],
        )
        for section in data.sections
    ]
    return stored == wanted


_ITEM_FIELDS = ("position", "name", "price", "category", "rarity", "attunement", "stock", "text")


def _place_ids(db: Session, documents: list[ShopData]) -> dict[str, int]:
    """Place key -> id for every `place` of the run; every unknown key in ONE error."""
    wanted = sorted({data.place for data in documents if data.place})
    if not wanted:
        return {}
    rows = db.execute(select(Place.key, Place.id).where(Place.key.in_(wanted))).all()
    found = {key: place_id for key, place_id in rows}
    missing = [key for key in wanted if key not in found]
    if missing:
        known = list(db.scalars(select(Place.key)).all())
        details = "; ".join(
            f"shop '{data.key}': unknown place '{data.place}'{suggest(data.place, known)}"
            for data in documents
            if data.place in missing
        )
        raise ShopError(details)
    return found


def import_shops(
    db: Session, documents: list[ShopData], *, dry_run: bool = False
) -> list[ImportLine]:
    """Replace each shop's sections and items by key; keep is_open / opened_at. All or nothing."""
    seen: set[str] = set()
    for shop in documents:
        if shop.key in seen:
            raise ShopError(f"shop key '{shop.key}' appears twice in this run")
        seen.add(shop.key)
    places = _place_ids(db, documents)
    lines: list[ImportLine] = []
    for data in documents:
        place_id = places.get(data.place)
        row = db.scalar(select(Shop).where(Shop.key == data.key))
        status = "updated"
        same_sections = False
        if row is None:
            row = Shop(key=data.key, name=data.name)
            db.add(row)
            status = "created"
        elif (same_sections := _same_sections(row, data)) and _same_head(row, data, place_id):
            lines.append(
                ImportLine(
                    "unchanged",
                    data.key,
                    f"{len(data.sections)} sections, {_count_items(data)} items",
                )
            )
            continue
        row.name = data.name
        row.description = data.description
        row.keeper = data.keeper
        row.place_id = place_id
        row.shop_type = data.shop_type
        if not same_sections:  # else the item ids stay
            row.sections = [
                ShopSection(
                    position=section["position"],
                    name=section["name"],
                    description=section["description"],
                    items=[ShopItem(**item) for item in section["items"]],
                )
                for section in data.sections
            ]
        lines.append(
            ImportLine(
                status,
                data.key,
                f"{len(data.sections)} sections, {_count_items(data)} items",
            )
        )
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines


def list_shops(db: Session) -> list[tuple[Shop, int, int]]:
    """Every shop with its number of items and of sections holding at least one item."""
    shops = db.scalars(select(Shop).order_by(Shop.name)).all()
    rows = db.execute(
        select(
            ShopSection.shop_id,
            func.count(ShopItem.id),
            func.count(func.distinct(ShopSection.id)),
        )
        .join(ShopItem, ShopItem.section_id == ShopSection.id)
        .group_by(ShopSection.shop_id)
    ).all()
    counts = {shop_id: (items, sections) for shop_id, items, sections in rows}
    return [(shop, *counts.get(shop.id, (0, 0))) for shop in shops]


def get_shop(db: Session, shop_id: int) -> Shop | None:
    return db.scalar(
        select(Shop)
        .where(Shop.id == shop_id)
        .options(selectinload(Shop.sections).selectinload(ShopSection.items))
    )


def open_shop(db: Session) -> Shop | None:
    """The shop currently open for the players, with sections and items loaded."""
    return db.scalar(
        select(Shop)
        .where(Shop.is_open.is_(True))
        .order_by(Shop.opened_at.desc())
        .limit(1)
        .options(selectinload(Shop.sections).selectinload(ShopSection.items))
    )


def has_open_shop(db: Session) -> bool:
    return db.scalar(select(Shop.id).where(Shop.is_open.is_(True)).limit(1)) is not None


def set_open(db: Session, shop: Shop, *, is_open: bool) -> None:
    if is_open:
        db.execute(update(Shop).where(Shop.id != shop.id).values(is_open=False))
        shop.is_open = True
        shop.opened_at = utcnow()
    else:
        shop.is_open = False
    db.commit()


# --- Shops by location (the DM's Shops tab) ---

CITY_KIND = "ville"
TYPE_ORDER = tuple(SHOP_TYPE_LABELS)
VIEW_DISTRICT = "district"
VIEW_TYPE = "type"


@dataclass(frozen=True)
class PlaceRef:
    """A place as the Shops tab names it (DM pages only: places are `mj`)."""

    id: int
    key: str
    name: str
    kind: str
    position: int

    @property
    def href(self) -> str:
        return f"/mj/lieux/{self.key}"


@dataclass(frozen=True)
class ShopCard:
    shop: Shop
    items: int
    sections: int
    place: PlaceRef | None = None  # where the shop stands
    city: PlaceRef | None = None  # the location it is listed under
    district: PlaceRef | None = None  # the level or district of that city (None: the city itself)

    @property
    def type_label(self) -> str:
        return SHOP_TYPE_LABELS.get(self.shop.shop_type, SHOP_TYPE_LABELS[""])

    @property
    def icon(self) -> str:
        return SHOP_TYPE_ICONS.get(self.shop.shop_type, "pouch")

    @property
    def meta(self) -> str:
        items = "1 item" if self.items == 1 else f"{self.items} items"
        sections = "1 section" if self.sections == 1 else f"{self.sections} sections"
        return f"{items} · {sections}"


@dataclass(frozen=True)
class ShopLocation:
    """One city (or lone place) that has shops: a card of the Shops tab."""

    place: PlaceRef
    shops: int
    districts: int
    types: list[str]  # type labels, in TYPE_ORDER
    has_open: bool

    @property
    def href(self) -> str:
        return f"/mj/boutiques/lieux/{self.place.key}"

    @property
    def shops_label(self) -> str:
        return "1 shop" if self.shops == 1 else f"{self.shops} shops"


@dataclass(frozen=True)
class ShopSubgroup:
    label: str
    cards: list[ShopCard]
    href: str = ""  # DM link to the district's place page ("" for a type)


@dataclass(frozen=True)
class ShopGroup:
    """One closed fold of a location page: a district holding types, or a type holding districts."""

    anchor: str  # the fold's id, so a link can open it (`#district-<key>`, `#type-<key>`)
    label: str
    icon: str
    count: int
    subgroups: list[ShopSubgroup]
    href: str = ""
    has_open: bool = False

    @property
    def count_label(self) -> str:
        return "1 shop" if self.count == 1 else f"{self.count} shops"


@dataclass(frozen=True)
class LocationView:
    place: PlaceRef
    by: str  # VIEW_DISTRICT or VIEW_TYPE
    groups: list[ShopGroup]
    shops: int
    open_shop: Shop | None

    @property
    def shops_label(self) -> str:
        return "1 shop" if self.shops == 1 else f"{self.shops} shops"


def _place_refs(db: Session) -> tuple[dict[int, PlaceRef], dict[int, int | None]]:
    rows = db.execute(
        select(Place.id, Place.key, Place.name, Place.kind, Place.position, Place.parent_id)
    ).all()
    refs = {row.id: PlaceRef(row.id, row.key, row.name, row.kind, row.position) for row in rows}
    parents = {row.id: row.parent_id for row in rows}
    return refs, parents


def _chain(place_id: int, parents: dict[int, int | None]) -> list[int]:
    """The place then its ancestors, nearest first (a cycle stops the walk)."""
    chain: list[int] = []
    current: int | None = place_id
    while current is not None and current in parents and current not in chain:
        chain.append(current)
        current = parents[current]
    return chain


def _locate(
    place_id: int | None, refs: dict[int, PlaceRef], parents: dict[int, int | None]
) -> tuple[PlaceRef | None, PlaceRef | None, PlaceRef | None]:
    """(place, city, district) of a shop: the city is the nearest ancestor of kind `ville` (the
    place itself when it has none), the district the place just under that city on the way."""
    if place_id is None or place_id not in refs:
        return None, None, None
    chain = _chain(place_id, parents)
    for index, ancestor in enumerate(chain):
        if refs[ancestor].kind == CITY_KIND:
            district = refs[chain[index - 1]] if index else None
            return refs[place_id], refs[ancestor], district
    return refs[place_id], refs[place_id], None


def shop_cards(db: Session) -> list[ShopCard]:
    """Every shop with its counts and where it stands, by name."""
    refs, parents = _place_refs(db)
    cards = []
    for shop, items, sections in list_shops(db):
        place, city, district = _locate(shop.place_id, refs, parents)
        cards.append(ShopCard(shop, items, sections, place, city, district))
    return cards


def _type_labels(cards: Iterable[ShopCard]) -> list[str]:
    present = {card.shop.shop_type for card in cards}
    return [SHOP_TYPE_LABELS[key] for key in TYPE_ORDER if key in present]


def shop_locations(db: Session) -> tuple[list[ShopLocation], list[ShopCard]]:
    """The locations that have shops (most shops first), and the shops filed under no place."""
    by_city: dict[int, list[ShopCard]] = {}
    cities: dict[int, PlaceRef] = {}
    unplaced: list[ShopCard] = []
    for card in shop_cards(db):
        if card.city is None:
            unplaced.append(card)
            continue
        cities[card.city.id] = card.city
        by_city.setdefault(card.city.id, []).append(card)
    locations = [
        ShopLocation(
            place=cities[city_id],
            shops=len(cards),
            districts=len({card.district.id for card in cards if card.district}),
            types=_type_labels(cards),
            has_open=any(card.shop.is_open for card in cards),
        )
        for city_id, cards in by_city.items()
    ]
    locations.sort(key=lambda location: (-location.shops, location.place.name))
    return locations, unplaced


def _district_sort(card: ShopCard) -> tuple[int, int, str]:
    if card.district is None:
        return (0, 0, "")
    return (1, card.district.position, card.district.name)


def _district_label(card: ShopCard) -> str:
    return card.district.name if card.district else "City-wide"


def _groups_by_district(cards: list[ShopCard]) -> list[ShopGroup]:
    groups: list[ShopGroup] = []
    districts: dict[str, list[ShopCard]] = {}
    for card in sorted(cards, key=_district_sort):
        districts.setdefault(card.district.key if card.district else "", []).append(card)
    for key, members in districts.items():
        first = members[0]
        subgroups = [
            ShopSubgroup(
                SHOP_TYPE_LABELS[kind],
                [card for card in members if card.shop.shop_type == kind],
            )
            for kind in TYPE_ORDER
            if any(card.shop.shop_type == kind for card in members)
        ]
        groups.append(
            ShopGroup(
                anchor=f"district-{key or 'city'}",
                label=_district_label(first),
                icon="map",
                count=len(members),
                subgroups=subgroups,
                href=first.district.href if first.district else "",
                has_open=any(card.shop.is_open for card in members),
            )
        )
    return groups


def _groups_by_type(cards: list[ShopCard]) -> list[ShopGroup]:
    groups: list[ShopGroup] = []
    for kind in TYPE_ORDER:
        members = sorted(
            (card for card in cards if card.shop.shop_type == kind), key=_district_sort
        )
        if not members:
            continue
        districts: dict[str, list[ShopCard]] = {}
        for card in members:
            districts.setdefault(card.district.key if card.district else "", []).append(card)
        subgroups = [
            ShopSubgroup(
                _district_label(found[0]),
                found,
                found[0].district.href if found[0].district else "",
            )
            for found in districts.values()
        ]
        groups.append(
            ShopGroup(
                anchor=f"type-{kind or 'other'}",
                label=SHOP_TYPE_LABELS[kind],
                icon=SHOP_TYPE_ICONS[kind],
                count=len(members),
                subgroups=subgroups,
                has_open=any(card.shop.is_open for card in members),
            )
        )
    return groups


def location_view(db: Session, place_key: str, by: str = VIEW_DISTRICT) -> LocationView | None:
    """The shops of one location, as closed folds: by level / district (then type), or by type
    (then district). None when no shop is filed under that place."""
    cards = [card for card in shop_cards(db) if card.city and card.city.key == place_key]
    if not cards:
        return None
    by = VIEW_TYPE if by == VIEW_TYPE else VIEW_DISTRICT
    groups = _groups_by_type(cards) if by == VIEW_TYPE else _groups_by_district(cards)
    opened = next((card.shop for card in cards if card.shop.is_open), None)
    return LocationView(cards[0].city, by, groups, len(cards), opened)


@dataclass(frozen=True)
class PlaceShops:
    """DM only, for a place page: the shops standing in the place itself, and the link to the
    Shops tab when the place (or anything under it) has shops."""

    here: list[ShopCard]
    total: int
    href: str

    @property
    def total_label(self) -> str:
        return "1 shop" if self.total == 1 else f"{self.total} shops"


def place_shops(db: Session, place_id: int) -> PlaceShops | None:
    """The shops in a place and under it; None when there is none (one cheap query then)."""
    if db.scalar(select(Shop.id).where(Shop.place_id.is_not(None)).limit(1)) is None:
        return None
    refs, parents = _place_refs(db)
    inside = [
        card
        for card in shop_cards(db)
        if card.place is not None and place_id in _chain(card.place.id, parents)
    ]
    if not inside:
        return None
    _, city, district = _locate(place_id, refs, parents)
    first = inside[0]
    city = first.city or city
    href = f"/mj/boutiques/lieux/{city.key}" if city else "/mj/boutiques"
    if city is not None and city.id != place_id:
        anchor = district or first.district
        if anchor is not None:
            href += f"#district-{anchor.key}"
    here = [card for card in inside if card.place is not None and card.place.id == place_id]
    return PlaceShops(here, len(inside), href)


def shop_card(db: Session, shop: Shop) -> ShopCard:
    """One shop with where it stands (its DM page: breadcrumb and facts)."""
    refs, parents = _place_refs(db)
    place, city, district = _locate(shop.place_id, refs, parents)
    return ShopCard(shop, 0, 0, place, city, district)


# --- Coins and purses ---

COIN_VALUES = {"CP": 1, "SP": 10, "EP": 50, "GP": 100, "PP": 1000}
COIN_ORDER = ("PP", "GP", "EP", "SP", "CP")
COIN_NAMES = {
    "copper": "CP",
    "silver": "SP",
    "electrum": "EP",
    "gold": "GP",
    "platinum": "PP",
}
COIN_ITEMS = (("GP", "Gold Pieces"), ("SP", "Silver Pieces"), ("CP", "Copper Pieces"))
PRICE_RE = re.compile(r"^\s*(\d[\d,]*(?:\.\d+)?)\s*(CP|SP|EP|GP|PP)\b", re.IGNORECASE)
COIN_ITEM_RE = re.compile(
    r"^\s*(?:(copper|silver|electrum|gold|platinum)\s+(?:pieces?|coins?)|(cp|sp|ep|gp|pp))\s*$",
    re.IGNORECASE,
)
MAX_QUANTITY = 99
UNDO_WINDOW = timedelta(minutes=10)


def price_copper(price: str) -> int | None:
    """Value in Copper Pieces of a printed price (« 1,500 GP », « 5 SP »); None when unreadable."""
    match = PRICE_RE.match(price or "")
    if match is None:
        return None
    amount = float(match.group(1).replace(",", ""))
    return round(amount * COIN_VALUES[match.group(2).upper()])


def coin_counts(copper: int) -> list[tuple[str, int]]:
    """An amount of Copper Pieces as Gold, Silver and Copper (change is given in those three)."""
    counts: list[tuple[str, int]] = []
    for coin in ("GP", "SP", "CP"):
        count, copper = divmod(max(copper, 0), COIN_VALUES[coin])
        counts.append((coin, count))
    return counts


def coins_label(copper: int) -> str:
    """« 12 GP, 5 SP » for an amount of Copper Pieces."""
    parts = [f"{count:,} {coin}" for coin, count in coin_counts(copper) if count]
    return ", ".join(parts) or "0 GP"


def is_coin_item(name: str | None) -> bool:
    return COIN_ITEM_RE.match(name or "") is not None


@dataclass(frozen=True)
class Purse:
    """Coins a character can spend: the dossier's coins minus what the purchases cost."""

    character_id: int
    character: str
    copper: int
    label: str
    spent: int = 0


def _dossier_coins(character: Character) -> dict[str, int] | None:
    coins: dict[str, int] = {}
    for item in character.items:
        match = COIN_ITEM_RE.match(item.name or "")
        if match is None:
            continue
        coin = COIN_NAMES[match.group(1).lower()] if match.group(1) else match.group(2).upper()
        coins[coin] = coins.get(coin, 0) + item.quantity
    return coins or None


def purse_of(character: Character) -> Purse | None:
    """None when the dossier inventory lists no coins at all (nothing can be bought then)."""
    coins = _dossier_coins(character)
    if coins is None:
        return None
    spent = sum(purchase.cost_copper for purchase in character.purchases)
    total = sum(count * COIN_VALUES[coin] for coin, count in coins.items())
    copper = max(total - spent, 0)
    if spent:
        label = coins_label(copper)
    else:
        label = ", ".join(f"{coins[c]:,} {c}" for c in COIN_ORDER if coins.get(c)) or "0 GP"
    return Purse(character.id, character.name, copper, label, spent)


def player_character(db: Session, player: User) -> Character | None:
    """The player's character (the first one by name, like the Session pages)."""
    return db.scalar(
        select(Character)
        .where(Character.player_id == player.id)
        .order_by(Character.name)
        .limit(1)
        .options(selectinload(Character.items), selectinload(Character.purchases))
    )


def party_characters(db: Session) -> list[Character]:
    return list(
        db.scalars(
            select(Character)
            .join(User, User.id == Character.player_id)
            .where(User.is_active.is_(True), User.role == Role.PLAYER)
            .order_by(Character.name)
            .options(selectinload(Character.items), selectinload(Character.purchases))
        ).all()
    )


# --- Inventory overlay (dossier pages merge it with the imported inventory) ---


@dataclass(frozen=True)
class BoughtItem:
    name: str
    quantity: int
    category: str
    text: str


@dataclass(frozen=True)
class InventoryOverlay:
    """What purchases change in an inventory: items bought, and the coins left once some were
    spent (None = nothing spent, the dossier's coin lines stay as they are)."""

    bought: list[BoughtItem]
    coins: list[tuple[str, int]] | None


def inventory_overlay(character: Character) -> InventoryOverlay:
    bought: dict[str, BoughtItem] = {}
    for purchase in character.purchases:
        if purchase.pool_key:  # counted in the consumable pool of the play state
            continue
        key = purchase.item_name.casefold()
        known = bought.get(key)
        bought[key] = BoughtItem(
            purchase.item_name,
            purchase.quantity + (known.quantity if known else 0),
            purchase.category,
            purchase.text,
        )
    purse = purse_of(character)
    coins = None
    if purse is not None and purse.spent:
        names = dict(COIN_ITEMS)
        coins = [
            (names[coin], count)
            for coin, count in coin_counts(purse.copper)
            if count or coin == "GP"
        ]
    return InventoryOverlay(list(bought.values()), coins)


# --- Catalogue view ---

MAGIC_RARITIES = tuple(rarity for rarity in SHOP_RARITIES if rarity)
SHOWCASE_RARITIES = frozenset({"Rare", "Very Rare", "Legendary"})
SHOWCASE_LIMIT = 12
# First matching word of the section name decides its tile: (words, icon, tone).
SECTION_STYLES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("scroll",), "scroll", "gold"),
    (("potion", "consumable", "elixir", "alchem"), "flask", "bronze"),
    (("wondrous", "ring", "wand", "staff", "curio"), "gem", "gold"),
    (("magic", "enchant"), "spark", "gold"),
    (("ammunition", "arrow", "bolt"), "arrow", "crimson"),
    (("weapon", "arms", "blade"), "sword", "crimson"),
    (("armor", "shield"), "shield", "teal"),
    (("focus", "holy", "druidic"), "sigil", "indigo"),
    (("tool", "kit", "instrument"), "hammer", "indigo"),
    (("mount", "tack", "stable", "vehicle"), "horseshoe", "teal"),
    (("pack", "bundle"), "pack", "bronze"),
    (("gear", "supplies", "goods", "provision"), "compass", "bronze"),
)
DEFAULT_SECTION_STYLE = ("pouch", "gold")


def _rarity_key(rarity: str) -> str:
    return rarity.lower().replace(" ", "-")


@dataclass
class ItemView:
    id: int
    position: int
    name: str
    price: str
    copper: int | None
    category: str
    rarity: str
    attunement: bool
    stock: int  # printed stock, 0 = unlimited
    left: int | None  # None = unlimited
    text: str
    section_id: int
    section_name: str
    affordable: bool | None = None  # None = unknown (no purse, or unreadable price)

    @property
    def rarity_key(self) -> str:
        return _rarity_key(self.rarity)

    @property
    def search(self) -> str:
        return f"{self.name} {self.category} {self.rarity}".lower()

    @property
    def magic(self) -> bool:
        return bool(self.rarity)

    @property
    def showcase(self) -> bool:
        return self.rarity in SHOWCASE_RARITIES

    @property
    def sold_out(self) -> bool:
        return self.left == 0

    @property
    def stock_label(self) -> str:
        if self.left is None:
            return ""
        if self.left == 0:
            return "Sold out"
        return "Only 1 left" if self.left == 1 else f"{self.left} in stock"

    @property
    def max_quantity(self) -> int:
        return MAX_QUANTITY if self.left is None else min(self.left, MAX_QUANTITY)


@dataclass
class SectionView:
    id: int
    name: str
    description: str
    icon: str
    tone: str
    items: list[ItemView] = field(default_factory=list)

    @property
    def count_label(self) -> str:
        return "1 item" if len(self.items) == 1 else f"{len(self.items)} items"

    @property
    def price_range(self) -> str:
        priced = [item for item in self.items if item.copper is not None]
        if not priced:
            return ""
        low = min(priced, key=lambda item: item.copper or 0)
        high = max(priced, key=lambda item: item.copper or 0)
        return low.price if low.copper == high.copper else f"{low.price} to {high.price}"


@dataclass
class ShopView:
    shop: Shop
    sections: list[SectionView]
    showcase: list[ItemView]
    rarities: list[tuple[str, str, int]]  # (rarity, css key, number of items)
    purse: Purse | None
    buyer_id: int | None = None  # character who can buy here (None: read-only catalogue)

    @property
    def total(self) -> int:
        return sum(len(section.items) for section in self.sections)

    @property
    def total_label(self) -> str:
        return "1 item" if self.total == 1 else f"{self.total} items"

    @property
    def sections_label(self) -> str:
        return "1 section" if len(self.sections) == 1 else f"{len(self.sections)} sections"

    @property
    def magic_count(self) -> int:
        return sum(count for _, _, count in self.rarities)


def section_style(name: str) -> tuple[str, str]:
    lowered = name.lower()
    for words, icon, tone in SECTION_STYLES:
        if any(re.search(rf"\b{word}", lowered) for word in words):
            return icon, tone
    return DEFAULT_SECTION_STYLE


def sold_counts(db: Session, shop_id: int) -> dict[str, int]:
    """Units sold per item name (case-insensitive) in this shop: it survives a shop re-import."""
    rows = db.execute(
        select(func.lower(CharacterPurchase.item_name), func.sum(CharacterPurchase.quantity))
        .where(CharacterPurchase.shop_id == shop_id)
        .group_by(func.lower(CharacterPurchase.item_name))
    ).all()
    return {name: int(count) for name, count in rows}


def _left(item: ShopItem, sold: dict[str, int]) -> int | None:
    if item.stock <= 0:
        return None
    return max(item.stock - sold.get(item.name.lower(), 0), 0)


def _item_view(
    item: ShopItem, section: ShopSection, position: int, sold: dict[str, int], purse: Purse | None
) -> ItemView:
    copper = price_copper(item.price)
    return ItemView(
        id=item.id,
        position=position,
        name=item.name,
        price=item.price,
        copper=copper,
        category=item.category,
        rarity=item.rarity,
        attunement=item.attunement,
        stock=item.stock,
        left=_left(item, sold),
        text=item.text,
        section_id=section.id,
        section_name=section.name,
        affordable=None if purse is None or copper is None else copper <= purse.copper,
    )


def build_shop_view(db: Session, shop: Shop, character: Character | None = None) -> ShopView:
    """What the catalogue shows: sections with their tile style, items with price value, stock
    left and affordability against the buyer's purse, and the showcase (Rare items and above)."""
    purse = purse_of(character) if character is not None else None
    sold = sold_counts(db, shop.id)
    sections: list[SectionView] = []
    counts = dict.fromkeys(MAGIC_RARITIES, 0)
    for section in shop.sections:
        if not section.items:
            continue
        icon, tone = section_style(section.name)
        view = SectionView(section.id, section.name, section.description, icon, tone)
        for position, item in enumerate(section.items, 1):
            view.items.append(_item_view(item, section, position, sold, purse))
            if item.rarity:
                counts[item.rarity] += 1
        sections.append(view)
    showcase = [item for section in sections for item in section.items if item.showcase]
    showcase.sort(
        key=lambda item: (-MAGIC_RARITIES.index(item.rarity), -(item.copper or 0), item.name)
    )
    rarities = [(rarity, _rarity_key(rarity), count) for rarity, count in counts.items() if count]
    return ShopView(
        shop,
        sections,
        showcase[:SHOWCASE_LIMIT],
        rarities,
        purse,
        character.id if character is not None else None,
    )


def item_view(db: Session, item: ShopItem, character: Character | None) -> ItemView:
    """One item as the catalogue shows it (fragment re-rendered after a purchase)."""
    section = item.section
    purse = purse_of(character) if character is not None else None
    position = next((n for n, row in enumerate(section.items, 1) if row.id == item.id), 1)
    return _item_view(item, section, position, sold_counts(db, section.shop_id), purse)


# --- Purchases ---


class PurchaseError(Exception):
    """Refused purchase or refund; the message is shown to the player or the DM."""


@dataclass(frozen=True)
class PurchaseResult:
    purchase: CharacterPurchase
    message: str


def _consumable_pool(character: Character, name: str) -> play_rules.Pool | None:
    """The character's tracked consumable with exactly this name (« Potion of Healing »)."""
    wanted = play_rules.slug(name)
    for pool in play_rules.sheet_of(character).resources:
        if pool.consumable and play_rules.slug(pool.name) == wanted:
            return pool
    return None


def buy(db: Session, character: Character, item_id: int, quantity: int = 1) -> PurchaseResult:
    """Pay for an item of the open shop and add it to the character's belongings.

    Checks, in this order: the item exists in the shop currently open, the quantity, the stock
    left, the purse. The shop row is locked so two players cannot both take the last one.
    """
    item = db.get(ShopItem, item_id)
    shop = item.section.shop if item is not None else None
    if item is None or shop is None:
        raise PurchaseError("This item is no longer for sale.")
    db.execute(select(Shop.id).where(Shop.id == shop.id).with_for_update())
    db.refresh(shop)
    if not shop.is_open:
        raise PurchaseError("The shop is closed.")
    if not 1 <= quantity <= MAX_QUANTITY:
        raise PurchaseError(f"Choose a quantity from 1 to {MAX_QUANTITY}.")
    left = _left(item, sold_counts(db, shop.id))
    if left is not None and left < quantity:
        if left == 0:
            raise PurchaseError(f"{item.name} is sold out.")
        raise PurchaseError(f"Only {left} {item.name} left in stock.")
    unit = price_copper(item.price)
    if unit is None:
        raise PurchaseError("This price cannot be paid in the app: ask your DM.")
    purse = purse_of(character)
    if purse is None:
        raise PurchaseError("No coins are listed in your inventory: ask your DM.")
    cost = unit * quantity
    if cost > purse.copper:
        short = coins_label(cost - purse.copper)
        raise PurchaseError(f"Not enough coins: you have {purse.label}, you are {short} short.")
    pool = _consumable_pool(character, item.name)
    if pool is not None:
        try:
            play_rules.restore(character, pool.key, quantity)
        except play_rules.PlayError:
            pool = None  # the count cannot grow any further: keep it as a plain inventory entry
    purchase = CharacterPurchase(
        shop_id=shop.id,
        shop_name=shop.name,
        item_name=item.name,
        category=item.category,
        rarity=item.rarity,
        attunement=item.attunement,
        text=item.text,
        price=item.price,
        quantity=quantity,
        cost_copper=cost,
        pool_key=pool.key if pool is not None else "",
    )
    character.purchases.append(purchase)
    db.flush()
    after = coins_label(purse.copper - cost)
    count = f"{quantity} × " if quantity > 1 else ""
    return PurchaseResult(
        purchase, f"Bought {count}{item.name} for {coins_label(cost)}. Purse: {after}."
    )


def refund(db: Session, purchase: CharacterPurchase, *, strict: bool) -> str:
    """Cancel a purchase: coins back, stock back, item removed.

    `strict` (a player's Undo) refuses when the consumables bought were already used; the DM's
    refund takes back whatever is left of them.
    """
    character = purchase.character
    if purchase.pool_key:
        pool = play_rules.sheet_of(character).pool(purchase.pool_key)
        if pool is not None:
            used = play_rules.play_view(character)
            left = next((p.left for p in used.resources if p.key == pool.key), 0)
            if left < purchase.quantity and strict:
                raise PurchaseError(
                    f"{purchase.item_name} was already used: ask your DM for a refund."
                )
            if min(left, purchase.quantity):
                play_rules.spend(character, pool.key, min(left, purchase.quantity))
    name, cost = purchase.item_name, purchase.cost_copper
    character.purchases.remove(purchase)
    db.flush()
    purse = purse_of(character)
    after = f" Purse: {purse.label}." if purse is not None else ""
    return f"{name} returned, {coins_label(cost)} refunded.{after}"


def undo_purchase(db: Session, character: Character, purchase_id: int) -> str:
    """A player's Undo: only the character's latest purchase, shortly after it was made."""
    purchase = db.get(CharacterPurchase, purchase_id)
    if purchase is None or purchase.character_id != character.id:
        raise PurchaseError("This purchase was already cancelled.")
    latest = character.purchases[-1] if character.purchases else None
    if latest is None or latest.id != purchase.id or utcnow() - purchase.created_at > UNDO_WINDOW:
        raise PurchaseError("Too late to undo this purchase: ask your DM for a refund.")
    return refund(db, purchase, strict=True)


def set_price_paid(purchase: CharacterPurchase, price: str) -> str:
    """DM: the total actually paid for a purchase (haggling, a gift at 0 GP)."""
    copper = price_copper(price)
    if copper is None:
        raise PurchaseError("Write the price paid as a number and a coin, for example 12 GP.")
    purchase.cost_copper = copper
    return f"{purchase.item_name}: price paid set to {coins_label(copper)}."


def clear_purchases(character: Character) -> int:
    """DM: forget the purchase log once the dossier file holds the items and coins itself.

    Nothing is refunded; tracked consumable counts live in the play state and stay.
    """
    count = len(character.purchases)
    character.purchases.clear()
    return count


@dataclass
class PurchaseLine:
    id: int
    item: str
    quantity: int
    price: str
    paid: str
    shop: str
    when: object
    pooled: bool


@dataclass
class CharacterLog:
    character_id: int
    character: str
    purse: str
    spent: str
    lines: list[PurchaseLine]


def purchase_log(db: Session, shop_id: int | None = None) -> list[CharacterLog]:
    """DM: purchases per party character (of one shop, or all), latest first, with the purse."""
    logs: list[CharacterLog] = []
    for character in party_characters(db):
        purchases = [p for p in character.purchases if shop_id is None or p.shop_id == shop_id]
        purse = purse_of(character)
        if not purchases and purse is None:
            continue
        logs.append(
            CharacterLog(
                character.id,
                character.name,
                purse.label if purse is not None else "",
                coins_label(sum(p.cost_copper for p in purchases)) if purchases else "",
                [
                    PurchaseLine(
                        p.id,
                        p.item_name,
                        p.quantity,
                        p.price,
                        coins_label(p.cost_copper),
                        p.shop_name,
                        p.created_at,
                        bool(p.pool_key),
                    )
                    for p in reversed(purchases)
                ],
            )
        )
    return logs
