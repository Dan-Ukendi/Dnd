import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import (
    BUILDING_TYPES,
    WORLD_CATEGORIES,
    BuildingType,
    Place,
    PlaceVisual,
    SceneImage,
    WaArticle,
    WorldCategory,
)
from app.presentation import article_image, natural_order, natural_title_key
from app.sections import WORLD_KEY, section_key
from app.services.artefact_split import fold
from app.services.structures import BUILDING_TYPE_LABELS, KIND_LABELS, Viewer, _World
from app.worldanvil.bbcode import RenderContext

COUNTRY, CITY, BUILDING = WORLD_CATEGORIES
PLACES = "lieux"  # fourth tile: every app place as a dropdown tree (no World category behind it)
CATEGORY_LABELS = {COUNTRY: "Country", CITY: "City", BUILDING: "Building"}
TILE_LABELS = {COUNTRY: "Countries", CITY: "Cities", BUILDING: "Buildings", PLACES: "Places"}
SLUGS = {COUNTRY: "pays", CITY: "villes", BUILDING: "batiments", PLACES: "lieux"}
CATEGORY_BY_SLUG = {slug: category for category, slug in SLUGS.items()}
TILE_ORDER = (*WORLD_CATEGORIES, PLACES)
DESCRIPTIONS = {
    COUNTRY: "The nations and states of the world.",
    CITY: "The cities, towns and settlements.",
    BUILDING: "The temples, taverns, homes and other buildings.",
    PLACES: "Every territory, city, district, building, floor, room and place, as a tree.",
}
EMPTY_LABELS = {
    COUNTRY: "No countries",
    CITY: "No cities",
    BUILDING: "No buildings",
    PLACES: "No places",
}
# The kind of app place (`places.kind`) listed in each tile, next to the World Anvil articles.
TILE_KINDS = {COUNTRY: "territoire", CITY: "ville", BUILDING: "batiment"}
ELIGIBLE_SECTIONS = frozenset({WORLD_KEY, "organisation"})
TEMPLATE_DEFAULTS = {"settlement": CITY, "landmark": BUILDING}
COUNTRY_TEMPLATE = "organization"
COUNTRY_VARIANT = "country"
MAX_PREVIEWS = 4
LEADING_ARTICLE_RE = re.compile(r"^(?:le|la|les|l|un|une) ")


class WorldCategoryError(Exception):
    pass


def category_label(category: str | None) -> str | None:
    return CATEGORY_LABELS.get(category or "")


def static_section(article: WaArticle) -> str:
    return section_key(article.wa_id, article.template_type)


def is_eligible(article: WaArticle) -> bool:
    return article.world_category_row is not None or static_section(article) in ELIGIBLE_SECTIONS


def _variant(raw: dict | None) -> str:
    metadata = (raw or {}).get("articleMetadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return ""
    if isinstance(metadata, dict) and isinstance(metadata.get("variant"), str):
        return metadata["variant"].strip().lower()
    return ""


def default_category(article: WaArticle) -> str | None:
    if static_section(article) not in ELIGIBLE_SECTIONS:
        return None
    template = (article.template_type or "").lower()
    if template in TEMPLATE_DEFAULTS:
        return TEMPLATE_DEFAULTS[template]
    if template == COUNTRY_TEMPLATE and _variant(article.raw) == COUNTRY_VARIANT:
        return COUNTRY
    return None


def ensure_categories(db: Session) -> int:
    known = set(db.scalars(select(WorldCategory.wa_id)))
    values = []
    for article in db.scalars(select(WaArticle).where(WaArticle.wa_id.not_in(known or {""}))):
        category = default_category(article)
        if category is not None:
            values.append({"wa_id": article.wa_id, "category": category})
    if not values:
        return 0
    result = db.execute(
        insert(WorldCategory).values(values).on_conflict_do_nothing(index_elements=["wa_id"])
    )
    return max(result.rowcount or 0, 0)


def set_category(db: Session, article: WaArticle, category: str) -> None:
    if not is_eligible(article):
        raise WorldCategoryError("article")
    if category and category not in WORLD_CATEGORIES:
        raise WorldCategoryError("category")
    row = db.get(WorldCategory, article.wa_id)
    if row is None:
        db.add(WorldCategory(wa_id=article.wa_id, category=category or None))
    else:
        row.category = category or None
    db.commit()
    db.expire(article, ["world_category_row"])


def building_type_label(building_type: str | None) -> str | None:
    return BUILDING_TYPE_LABELS.get(building_type or "")


def set_building_type(db: Session, article: WaArticle, building_type: str) -> None:
    if article.world_category != BUILDING:
        raise WorldCategoryError("building")
    if building_type and building_type not in BUILDING_TYPES:
        raise WorldCategoryError("building_type")
    row = db.get(BuildingType, article.wa_id)
    if not building_type:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(BuildingType(wa_id=article.wa_id, building_type=building_type))
    else:
        row.building_type = building_type
    db.commit()
    db.expire(article, ["building_type_row"])


@dataclass(frozen=True)
class Tile:
    key: str
    label: str
    description: str
    count: int
    images: list[str]
    href: str
    empty_label: str

    @property
    def count_label(self) -> str:
        if self.key == PLACES:
            return f"{self.count} place{'' if self.count == 1 else 's'}"
        return f"{self.count} entr{'y' if self.count == 1 else 'ies'}"


@dataclass(frozen=True)
class PlaceEntry:
    """One app place (`places` row) as the viewer may reach it, whatever its kind.

    `href` is always the place page (`/mj|joueur/lieux/<key>`); `wa_id` is the place's own World
    Anvil article (None for most), used only so a place is never listed twice next to it.
    """

    key: str
    name: str
    description: str
    href: str
    country: str
    country_id: str | None
    image: str | None
    kind: str = CITY
    kind_label: str = "City"
    path: str = ""  # « Parent · Grand-parent » (nearest first)
    wa_id: str | None = None
    city_id: str | None = None  # nearest ancestor whose World Anvil article is a city
    depth: int = 0
    ancestor_keys: tuple[str, ...] = ()  # nearest first
    position: int = 0


PlaceCity = PlaceEntry  # the former name (app-only cities), kept for callers


@dataclass(frozen=True)
class Relation:
    article: WaArticle | None
    href: str | None
    place: PlaceEntry | None = None

    @property
    def title(self) -> str:
        if self.article is not None:
            return self.article.title
        return self.place.name if self.place is not None else ""


def merged(articles: list[Relation], places: Iterable[PlaceEntry]) -> list[Relation]:
    entries = [*articles, *(Relation(None, place.href, place) for place in places)]
    return sorted(entries, key=lambda entry: natural_title_key(entry.title))


@dataclass(frozen=True)
class PlaceTreeNode:
    """One place of the Places tile's dropdown tree, with what it holds."""

    entry: PlaceEntry
    children: list["PlaceTreeNode"]

    @property
    def count_label(self) -> str:
        count = len(self.children)
        return f"{count} place{'' if count == 1 else 's'}"


@dataclass(frozen=True)
class EnclaveLink:
    name: str
    href: str | None
    location: str


@dataclass
class WorldFiche:
    category: str
    label: str
    country: Relation | None = None
    city: Relation | None = None
    cities: list[Relation] = field(default_factory=list)
    buildings: list[Relation] = field(default_factory=list)
    enclaves: list[EnclaveLink] = field(default_factory=list)
    place: PlaceEntry | None = None  # the article's own app place: « Place Page » link

    @property
    def tile_label(self) -> str:
        return TILE_LABELS[self.category]

    @property
    def slug(self) -> str:
        return SLUGS[self.category]

    @property
    def children(self) -> list[Relation]:
        return self.cities if self.category == COUNTRY else self.buildings

    @property
    def children_label(self) -> str:
        return TILE_LABELS[CITY] if self.category == COUNTRY else TILE_LABELS[BUILDING]

    @property
    def children_empty(self) -> str:
        return EMPTY_LABELS[CITY] if self.category == COUNTRY else EMPTY_LABELS[BUILDING]

    @property
    def has_children(self) -> bool:
        return self.category in (COUNTRY, CITY)


class _Graph:
    def __init__(self, db: Session, viewer: Viewer) -> None:
        self.viewer = viewer
        self.articles = {
            article.wa_id: article
            for article in db.scalars(
                select(WaArticle)
                .join(WorldCategory, WorldCategory.wa_id == WaArticle.wa_id)
                .where(WorldCategory.category.is_not(None), WaArticle.removed_at.is_(None))
            )
        }
        self.places = {place.id: place for place in db.scalars(select(Place))}
        self.place_of = {
            place.wa_article_id: place for place in self.places.values() if place.wa_article_id
        }
        self.parents = {wa_id: self._parent(article) for wa_id, article in self.articles.items()}

    def _place_visible(self, place: Place) -> bool:
        seen: set[int] = set()
        current: Place | None = place
        while current is not None and current.id not in seen:
            if current.visibility != "joueurs":
                return False
            seen.add(current.id)
            current = self.places.get(current.parent_id) if current.parent_id else None
        return True

    def _parent(self, article: WaArticle) -> tuple[str, bool] | None:
        parent = (article.raw or {}).get("parent")
        if isinstance(parent, dict) and str(parent.get("id")) in self.articles:
            return str(parent["id"]), True
        place = self.place_of.get(article.wa_id)
        seen: set[int] = set()
        current = self.places.get(place.parent_id) if place and place.parent_id else None
        while current is not None and current.id not in seen:
            seen.add(current.id)
            if current.wa_article_id in self.articles and current.wa_article_id != article.wa_id:
                return current.wa_article_id, self._place_visible(place)
            current = self.places.get(current.parent_id) if current.parent_id else None
        return None

    def readable(self, wa_id: str) -> bool:
        return self.viewer.can_read(self.articles.get(wa_id))

    def ancestor(self, wa_id: str, category: str) -> str | None:
        seen = {wa_id}
        current = self.parents.get(wa_id)
        while current is not None:
            parent_id, visible = current
            if parent_id in seen or not (self.viewer.dm or visible):
                return None
            if self.articles[parent_id].world_category == category:
                return parent_id if self.readable(parent_id) else None
            seen.add(parent_id)
            current = self.parents.get(parent_id)
        return None

    def relation(self, wa_id: str | None) -> Relation | None:
        if wa_id is None:
            return None
        article = self.articles[wa_id]
        return Relation(article, self.viewer.href(article))

    def enclaves(self, wa_id: str) -> list[EnclaveLink]:
        host = self.place_of.get(wa_id)
        if host is None:
            return []
        found = []
        for place in self.places.values():
            if not place.is_enclave or not (self.viewer.dm or self._place_visible(place)):
                continue
            seen: set[int] = set()
            current = self.places.get(place.parent_id) if place.parent_id else None
            while current is not None and current.id not in seen:
                if current.id == host.id:
                    href = f"{self.viewer.root}/lieux/{place.key}"
                    found.append(EnclaveLink(place.name, href, place.location))
                    break
                seen.add(current.id)
                current = self.places.get(current.parent_id) if current.parent_id else None
        return sorted(found, key=lambda enclave: fold(enclave.name))

    def children(self, wa_id: str, category: str, link: str) -> list[Relation]:
        found = [
            article
            for child_id, article in self.articles.items()
            if article.world_category == category
            and self.readable(child_id)
            and self.ancestor(child_id, link) == wa_id
        ]
        return [Relation(article, self.viewer.href(article)) for article in natural_order(found)]


def world_fiche(db: Session, article: WaArticle, viewer: Viewer) -> WorldFiche | None:
    category = article.world_category
    if category is None or article.removed_at is not None:
        return None
    graph = _Graph(db, viewer)
    fiche = WorldFiche(category, CATEGORY_LABELS[category])
    entries = place_entries(db, viewer)
    fiche.place = next((entry for entry in entries if entry.wa_id == article.wa_id), None)
    if category in (CITY, BUILDING):
        fiche.country = graph.relation(graph.ancestor(article.wa_id, COUNTRY))
    if category == BUILDING:
        fiche.city = graph.relation(graph.ancestor(article.wa_id, CITY))
    if category == COUNTRY:
        cities = graph.children(article.wa_id, CITY, COUNTRY)
        listed = {relation.article.wa_id for relation in cities if relation.article}
        fiche.cities = merged(
            cities,
            (
                entry
                for entry in entries
                if entry.kind == TILE_KINDS[CITY]
                and entry.country_id == article.wa_id
                and entry.wa_id not in listed
                and entry.wa_id != article.wa_id
            ),
        )
        fiche.enclaves = graph.enclaves(article.wa_id)
    if category == CITY:
        buildings = graph.children(article.wa_id, BUILDING, CITY)
        listed = {relation.article.wa_id for relation in buildings if relation.article}
        fiche.buildings = merged(
            buildings,
            (
                entry
                for entry in entries
                if entry.kind == TILE_KINDS[BUILDING]
                and entry.city_id == article.wa_id
                and entry.wa_id not in listed
                and entry.wa_id != article.wa_id
            ),
        )
    return fiche


def categorised(articles: Iterable[WaArticle], category: str) -> list[WaArticle]:
    return natural_order(
        article
        for article in articles
        if article.removed_at is None and article.world_category == category
    )


def matches_name(article: WaArticle | Relation, query: str) -> bool:
    return not query or fold(query) in fold(article.title)


def _country_of(
    world: _World, place: Place, countries: dict[str, WaArticle]
) -> tuple[str, str | None]:
    """Nearest ancestor holding a country article, else the territory root.

    An enclave on the way stops the walk: its cities are not the host country's cities.
    """
    seen = {place.id}
    current = world.places.get(place.parent_id) if place.parent_id else None
    root: Place | None = None
    while current is not None and current.id not in seen:
        seen.add(current.id)
        country = countries.get(current.wa_article_id or "")
        if country is not None:
            return country.title, country.wa_id
        if current.is_enclave:
            return current.name, None
        root = current
        current = world.places.get(current.parent_id) if current.parent_id else None
    return (root.name, None) if root is not None else ("", None)


def _pinned_looks(db: Session, place_ids: list[int]) -> dict[int, str]:
    if not place_ids:
        return {}
    rows = db.execute(
        select(PlaceVisual.place_id, SceneImage.id)
        .join(SceneImage, SceneImage.id == PlaceVisual.reference_image_id)
        .where(PlaceVisual.place_id.in_(place_ids), SceneImage.status == "done")
    )
    return {place_id: f"/mj/scenes/{scene_id}/vignette" for place_id, scene_id in rows}


def _render_context(viewer: Viewer) -> RenderContext:
    return RenderContext(
        lambda _title: None, lambda _title: None, lambda _id: None, player_mode=not viewer.dm
    )


def _ancestors(world: _World, place: Place) -> list[Place]:
    """Nearest first."""
    chain: list[Place] = []
    seen = {place.id}
    current = world.places.get(place.parent_id) if place.parent_id else None
    while current is not None and current.id not in seen:
        seen.add(current.id)
        chain.append(current)
        current = world.places.get(current.parent_id) if current.parent_id else None
    return chain


def place_entries(db: Session, viewer: Viewer) -> list[PlaceEntry]:
    """Every app place the viewer may reach (`_World.place_reachable`), any kind, any source.

    Built from the `places` rows alone: no World Anvil article, World category or Sync is needed
    for a place to be listed. Never opens anything: a player gets only the places his shared
    articles already let him open. Sorted in natural title order.
    """
    world = _World(db, viewer, _render_context(viewer))
    candidates = [place for place in world.places.values() if world.place_reachable(place)]
    if not candidates:
        return []
    articles = [article for article in dm_articles(db) if article.world_category in (COUNTRY, CITY)]
    categories = {article.wa_id: article.world_category for article in articles}
    countries = {
        article.wa_id: article for article in articles if categories[article.wa_id] == COUNTRY
    }
    images = _pinned_looks(db, [place.id for place in candidates]) if viewer.dm else {}
    found = []
    for place in candidates:
        href = world.place_href(place)
        if href is None:
            continue
        ancestors = _ancestors(world, place)
        country, country_id = _country_of(world, place, countries)
        city_id = next(
            (
                row.wa_article_id
                for row in ancestors
                if row.wa_article_id and categories.get(row.wa_article_id) == CITY
            ),
            None,
        )
        found.append(
            PlaceEntry(
                key=place.key,
                name=place.name,
                description=place.description,
                href=href,
                country=country,
                country_id=country_id,
                image=images.get(place.id),
                kind=place.kind,
                kind_label=KIND_LABELS.get(place.kind, place.kind),
                path=" · ".join(row.name for row in ancestors),
                wa_id=place.wa_article_id,
                city_id=city_id,
                depth=len(ancestors),
                ancestor_keys=tuple(row.key for row in ancestors),
                position=place.position,
            )
        )
    return sorted(found, key=lambda entry: natural_title_key(entry.name))


def place_cities(db: Session, viewer: Viewer) -> list[PlaceEntry]:
    """Cities kept only as app places (kind `ville`, no World Anvil article of their own)."""
    return [
        entry
        for entry in place_entries(db, viewer)
        if entry.kind == TILE_KINDS[CITY] and entry.wa_id is None
    ]


def tile_places(
    entries: Iterable[PlaceEntry], category: str, articles: Iterable[WaArticle]
) -> list[PlaceEntry]:
    """The app places of a tile's kind that the tile does not already list as an article."""
    kind = TILE_KINDS.get(category)
    if kind is None:
        return []
    listed = {article.wa_id for article in categorised(articles, category)}
    return [entry for entry in entries if entry.kind == kind and entry.wa_id not in listed]


def _sort_key(entry: PlaceEntry) -> tuple[int, str]:
    return entry.position, LEADING_ARTICLE_RE.sub("", fold_words(entry.name))


def place_tree(entries: Iterable[PlaceEntry]) -> list[PlaceTreeNode]:
    """The places as a nested tree: a place hangs under its nearest listed ancestor.

    `entries` are already filtered for the viewer, so a player's tree holds only the places he
    may reach; one whose parent he cannot reach hangs under the nearest one he can, else at the
    top.
    """
    entries = list(entries)
    by_key = {entry.key: entry for entry in entries}
    children: dict[str | None, list[PlaceEntry]] = {}
    for entry in entries:
        parent = next((key for key in entry.ancestor_keys if key in by_key), None)
        children.setdefault(parent, []).append(entry)
    for rows in children.values():
        rows.sort(key=_sort_key)

    def node(entry: PlaceEntry, seen: frozenset[str]) -> PlaceTreeNode:
        inside = [child for child in children.get(entry.key, []) if child.key not in seen]
        return PlaceTreeNode(entry, [node(child, seen | {child.key}) for child in inside])

    return [node(entry, frozenset({entry.key})) for entry in children.get(None, [])]


def fold_words(text: str) -> str:
    """Lower case, no accents, punctuation as spaces (as the Scenes search)."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", stripped.casefold()).strip()


def search_place_entries(entries: Iterable[PlaceEntry], query: str) -> list[PlaceEntry]:
    """Places whose name, key or ancestors' names hold every word of `query`.

    Accents, capitals and punctuation do not matter; places whose own name matches come first,
    then the nearest to the top, then natural title order.
    """
    tokens = fold_words(query).split()
    if not tokens:
        return []
    found = []
    for entry in entries:
        own = f"{fold_words(entry.name)} {fold_words(entry.key)}"
        if all(token in f"{own} {fold_words(entry.path)}" for token in tokens):
            found.append((not all(token in own for token in tokens), entry.depth, entry))
    found.sort(key=lambda row: (row[0], row[1], natural_title_key(row[2].name)))
    return [entry for _own, _depth, entry in found]


def tiles(
    articles: list[WaArticle],
    base: str,
    *,
    player_mode: bool,
    cities: Iterable[PlaceEntry] = (),
    places: Iterable[PlaceEntry] | None = None,
) -> list[Tile]:
    """The four tiles. `places` = every app place the viewer may reach (`place_entries`);
    without it only `cities` (the former app-only cities) are counted, and no Places tile."""
    places = list(places) if places is not None else None
    result = []
    for category in WORLD_CATEGORIES:
        members = categorised(articles, category)
        images = [
            image for image in (article_image(article, player_mode) for article in members) if image
        ]
        if places is not None:
            extra = tile_places(places, category, articles)
        else:
            extra = list(cities) if category == CITY else []
        images += [entry.image for entry in extra if entry.image]
        result.append(
            Tile(
                category,
                TILE_LABELS[category],
                DESCRIPTIONS[category],
                len(members) + len(extra),
                images[:MAX_PREVIEWS],
                f"{base}/articles?section={WORLD_KEY}&categorie={SLUGS[category]}",
                EMPTY_LABELS[category],
            )
        )
    if places is not None:
        result.append(
            Tile(
                PLACES,
                TILE_LABELS[PLACES],
                DESCRIPTIONS[PLACES],
                len(places),
                [entry.image for entry in places if entry.image][:MAX_PREVIEWS],
                f"{base}/articles?section={WORLD_KEY}&categorie={SLUGS[PLACES]}",
                EMPTY_LABELS[PLACES],
            )
        )
    return result


def dm_articles(db: Session) -> list[WaArticle]:
    return list(
        db.scalars(
            select(WaArticle)
            .join(WorldCategory, WorldCategory.wa_id == WaArticle.wa_id)
            .where(WorldCategory.category.is_not(None), WaArticle.removed_at.is_(None))
        ).all()
    )


def player_articles(db: Session, accessible: set[str]) -> list[WaArticle]:
    if not accessible:
        return []
    return [article for article in dm_articles(db) if article.wa_id in accessible]
