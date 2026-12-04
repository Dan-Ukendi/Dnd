import json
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
from app.services.structures import BUILDING_TYPE_LABELS, Viewer, _World
from app.worldanvil.bbcode import RenderContext

COUNTRY, CITY, BUILDING = WORLD_CATEGORIES
CATEGORY_LABELS = {COUNTRY: "Country", CITY: "City", BUILDING: "Building"}
TILE_LABELS = {COUNTRY: "Countries", CITY: "Cities", BUILDING: "Buildings"}
SLUGS = {COUNTRY: "pays", CITY: "villes", BUILDING: "batiments"}
CATEGORY_BY_SLUG = {slug: category for category, slug in SLUGS.items()}
DESCRIPTIONS = {
    COUNTRY: "The nations and states of the world.",
    CITY: "The cities, towns and settlements.",
    BUILDING: "The temples, taverns, homes and other buildings.",
}
EMPTY_LABELS = {COUNTRY: "No countries", CITY: "No cities", BUILDING: "No buildings"}
ELIGIBLE_SECTIONS = frozenset({WORLD_KEY, "organisation"})
TEMPLATE_DEFAULTS = {"settlement": CITY, "landmark": BUILDING}
COUNTRY_TEMPLATE = "organization"
COUNTRY_VARIANT = "country"
MAX_PREVIEWS = 4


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


@dataclass(frozen=True)
class PlaceCity:
    """A city kept only as an app place (kind `ville`, no World Anvil article)."""

    key: str
    name: str
    description: str
    href: str
    country: str
    country_id: str | None
    image: str | None


@dataclass(frozen=True)
class Relation:
    article: WaArticle | None
    href: str | None
    place: PlaceCity | None = None

    @property
    def title(self) -> str:
        if self.article is not None:
            return self.article.title
        return self.place.name if self.place is not None else ""


def merged(articles: list[Relation], places: Iterable[PlaceCity]) -> list[Relation]:
    entries = [*articles, *(Relation(None, place.href, place) for place in places)]
    return sorted(entries, key=lambda entry: natural_title_key(entry.title))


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
    if category in (CITY, BUILDING):
        fiche.country = graph.relation(graph.ancestor(article.wa_id, COUNTRY))
    if category == BUILDING:
        fiche.city = graph.relation(graph.ancestor(article.wa_id, CITY))
    if category == COUNTRY:
        fiche.cities = merged(
            graph.children(article.wa_id, CITY, COUNTRY),
            (city for city in place_cities(db, viewer) if city.country_id == article.wa_id),
        )
        fiche.enclaves = graph.enclaves(article.wa_id)
    if category == CITY:
        fiche.buildings = graph.children(article.wa_id, BUILDING, CITY)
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


def place_cities(db: Session, viewer: Viewer) -> list[PlaceCity]:
    """Cities kept only as app places, as the viewer may reach them (never opens anything)."""
    context = RenderContext(
        lambda _title: None, lambda _title: None, lambda _id: None, player_mode=not viewer.dm
    )
    world = _World(db, viewer, context)
    candidates = [
        place
        for place in world.places.values()
        if place.kind == CITY and place.wa_article_id is None and world.place_reachable(place)
    ]
    if not candidates:
        return []
    countries = {
        article.wa_id: article for article in dm_articles(db) if article.world_category == COUNTRY
    }
    images = _pinned_looks(db, [place.id for place in candidates]) if viewer.dm else {}
    found = []
    for place in candidates:
        href = world.place_href(place)
        if href is None:
            continue
        country, country_id = _country_of(world, place, countries)
        found.append(
            PlaceCity(
                place.key,
                place.name,
                place.description,
                href,
                country,
                country_id,
                images.get(place.id),
            )
        )
    return sorted(found, key=lambda city: natural_title_key(city.name))


def tiles(
    articles: list[WaArticle],
    base: str,
    *,
    player_mode: bool,
    cities: Iterable[PlaceCity] = (),
) -> list[Tile]:
    cities = list(cities)
    result = []
    for category in WORLD_CATEGORIES:
        members = categorised(articles, category)
        images = [
            image for image in (article_image(article, player_mode) for article in members) if image
        ]
        count = len(members)
        if category == CITY:
            images += [city.image for city in cities if city.image]
            count += len(cities)
        result.append(
            Tile(
                category,
                TILE_LABELS[category],
                DESCRIPTIONS[category],
                count,
                images[:MAX_PREVIEWS],
                f"{base}/articles?section={WORLD_KEY}&categorie={SLUGS[category]}",
                EMPTY_LABELS[category],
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
