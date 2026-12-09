"""App organisations (0044): organisations that live in the app, no World Anvil article needed.

The page is built with the same `Structure` (territory, hierarchy) as a World Anvil
organisation fiche; visibility goes through `structures._World` (`organisation_visible`).
"""

from dataclasses import dataclass, field
from typing import cast

from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Organisation, WaArticle
from app.presentation import natural_title_key
from app.services.fiches import FicheBuilder, SectionView
from app.services.references import RefGroup, references_to
from app.services.structures import Link, Structure, Viewer, _World, organisation_structure
from app.worldanvil.bbcode import RenderContext, render_text_blocks, to_plain_text

TAGLINE_LIMIT = 180
ORGANISATION_SECTION = "organisation"


@dataclass(frozen=True)
class OrganisationCard:
    """One organisation in a listing (Organisation section, search)."""

    key: str
    name: str
    kind: str
    tagline: str
    href: str
    parent: str
    members: int
    visibility: str
    # Landing view of the Organisation section: the territory the seat lies in (the
    # group heading), the seat's city, and the names from the top organisation down
    # (sort key: a parent comes right before its children).
    group: str = ""
    city: str = ""
    lineage: tuple[str, ...] = ()
    category: str = ""

    @property
    def initial(self) -> str:
        return (self.name.strip()[:1] or "?").upper()


@dataclass(frozen=True)
class OrganisationGroup:
    """Organisations whose seat lies in the same territory (« Other Organizations » last)."""

    label: str
    cards: list[OrganisationCard]


OTHER_GROUP = "Other Organizations"

# Menu categories (0047), in menu order; '' = « Other Organizations », always last.
CATEGORY_LABELS = {
    "government": "Governments and Courts",
    "noble": "Noble Houses and Clans",
    "religious": "Religious Orders",
    "military": "Military and Security",
    "trade": "Guilds and Trade",
    "scholarly": "Schools and Magic",
    "secret": "Secret Societies",
    "criminal": "Criminal Networks",
    "": OTHER_GROUP,
}

# World Anvil organization articles have no category column (the app never writes to WA):
# the menu reads this table; an article not listed here falls under « Other Organizations ».
ARTICLE_ORGANISATION_CATEGORIES = {
    "728e5961-427c-4c8f-b6d2-5bf866b17d33": "noble",  # Maison Akkadien
    "4823ad33-0958-4d53-9beb-8eaeb7e91a15": "noble",  # Maison Vhaelor
    "a504fbca-1143-49f2-b161-bf04ac846b75": "religious",  # Clergé d'Arès
    "894b5396-e358-408f-a7d3-b52baae6dc5e": "trade",  # La Guilde des Aventuriers
    "c08747b8-2c6d-4617-b44e-f55ffba196f2": "criminal",  # Shönö
}


@dataclass(frozen=True)
class CategoryGroup:
    """One menu category: its app cards and the World Anvil articles filed under it."""

    key: str
    label: str
    cards: list[OrganisationCard]
    article_ids: frozenset[str]
    # The « Other » group also takes every article not listed in the mapping.
    takes_unmapped: bool = False


@dataclass(frozen=True)
class OrganisationPage:
    key: str
    name: str
    kind: str
    tagline: str
    description: Markup
    parent: Link | None
    children: list[Link]
    seat: Link | None
    article: Link | None
    category: str
    sections: list[SectionView]
    gm_notes: Markup
    visibility: str
    structure: Structure
    crumbs: list[Link] = field(default_factory=list)
    # DM only: « Linked From », what points at this organisation (None for players).
    references: list[RefGroup] | None = None


def get_organisation(db: Session, key: str) -> Organisation | None:
    return db.scalar(select(Organisation).where(Organisation.key == key))


def _ordered(world: _World) -> list[Organisation]:
    return sorted(world.organisations.values(), key=lambda row: (row.position, row.id))


def organisation_href(viewer: Viewer, organisation: Organisation | None) -> str | None:
    """The fiche URL, or None when the viewer may not open it (players: revealed ones only)."""
    if organisation is None or not (viewer.dm or organisation.visibility == "joueurs"):
        return None
    return f"{viewer.root}/organisations/{organisation.key}"


def organisation_link(
    db: Session, viewer: Viewer, organisation: Organisation | None
) -> Link | None:
    href = organisation_href(viewer, organisation)
    if organisation is None or href is None:
        return None
    return Link(organisation.name, href, organisation.key)


def _summary(organisation: Organisation) -> str:
    if organisation.tagline:
        return organisation.tagline
    text = " ".join(to_plain_text(organisation.description).split())
    if len(text) > TAGLINE_LIMIT:
        text = text[: TAGLINE_LIMIT - 1].rstrip() + "…"
    return text


def section_entries(
    db: Session, viewer: Viewer, q: str = "", world: _World | None = None
) -> list[OrganisationCard]:
    """The organisations the viewer may open, for the Organisation section and its search."""
    if world is None:
        world = _World(db, viewer, cast("RenderContext", None))
    needle = q.strip().casefold()
    members: dict[int, int] = {}
    for position in world.ordered:
        owner = world.owner_of(position)
        if (
            owner is not None
            and owner.organisation_id is not None
            and position.in_hierarchy
            and world.position_visible(position)
        ):
            members[owner.organisation_id] = members.get(owner.organisation_id, 0) + 1
    cards = []
    for organisation in _ordered(world):
        if not world.organisation_visible(organisation):
            continue
        summary = _summary(organisation)
        text = " ".join((organisation.name, organisation.kind, summary)).casefold()
        if needle and needle not in text:
            continue
        parent = world.organisations.get(organisation.parent_id) if organisation.parent_id else None
        group, city = _whereabouts(world, organisation)
        cards.append(
            OrganisationCard(
                key=organisation.key,
                name=organisation.name,
                kind=organisation.kind,
                tagline=summary,
                href=f"{viewer.root}/organisations/{organisation.key}",
                parent=parent.name if parent and world.organisation_visible(parent) else "",
                members=members.get(organisation.id, 0),
                visibility=organisation.visibility if viewer.dm else "",
                group=group,
                city=city,
                lineage=_lineage(world, organisation),
                category=organisation.category if organisation.category in CATEGORY_LABELS else "",
            )
        )
    return sorted(cards, key=lambda card: card.name.casefold())


def _lineage(world: _World, organisation: Organisation) -> tuple[str, ...]:
    """Visible organisation names from the top down to this one (a cycle stops the walk)."""
    names: list[str] = []
    seen: set[int] = set()
    current: Organisation | None = organisation
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if world.organisation_visible(current):
            names.insert(0, current.name.casefold())
        current = world.organisations.get(current.parent_id) if current.parent_id else None
    return tuple(names)


def _whereabouts(world: _World, organisation: Organisation) -> tuple[str, str]:
    """(territory, city) of the seat the viewer may see; an organisation without a seat
    takes its parent's. The territory is the nearest place of kind `territoire` above the
    seat (an enclave is its own territory); the city the nearest `ville`."""
    seen: set[int] = set()
    current: Organisation | None = organisation
    while current is not None and current.id not in seen:
        seen.add(current.id)
        place = world.places.get(current.place_id) if current.place_id else None
        if place is not None and world.place_visible(place):
            territory = city = ""
            walked: set[int] = set()
            while place is not None and place.id not in walked:
                walked.add(place.id)
                if place.kind == "ville" and not city and not territory:
                    city = place.name
                if place.kind == "territoire" and not territory:
                    territory = place.name
                place = world.places.get(place.parent_id) if place.parent_id else None
            return territory, city
        current = world.organisations.get(current.parent_id) if current.parent_id else None
    return "", ""


def group_cards(cards: list[OrganisationCard]) -> list[OrganisationGroup]:
    """The landing view: one group per territory (natural order), « Other Organizations »
    last; inside a group by city, then parent before children."""
    groups: dict[str, list[OrganisationCard]] = {}
    for card in cards:
        groups.setdefault(card.group or OTHER_GROUP, []).append(card)
    ordered = sorted(
        groups.items(),
        key=lambda item: (item[0] == OTHER_GROUP, natural_title_key(item[0])),
    )
    return [
        OrganisationGroup(
            label,
            sorted(
                items,
                key=lambda card: (
                    natural_title_key(card.city) if card.city else [],
                    [natural_title_key(name) for name in card.lineage or (card.name,)],
                ),
            ),
        )
        for label, items in ordered
    ]


def _card_order(card: OrganisationCard) -> tuple:
    return (
        card.group == "",
        natural_title_key(card.group),
        natural_title_key(card.city) if card.city else [],
        [natural_title_key(name) for name in card.lineage or (card.name,)],
    )


def category_groups(
    cards: list[OrganisationCard], articles: list[WaArticle] | None = None
) -> list[CategoryGroup]:
    """The landing menu: one group per category in menu order, « Other Organizations » last,
    empty groups left out. Inside a group the cards follow the territory, the city, then a
    parent right before its children."""
    articles = articles or []
    mapped = {
        article.wa_id: ARTICLE_ORGANISATION_CATEGORIES[article.wa_id]
        for article in articles
        if article.wa_id in ARTICLE_ORGANISATION_CATEGORIES
    }
    groups = []
    for key, label in CATEGORY_LABELS.items():
        own = sorted((card for card in cards if card.category == key), key=_card_order)
        ids = frozenset(wa_id for wa_id, category in mapped.items() if category == key)
        other = key == ""
        has_articles = bool(ids) or (
            other and any(article.wa_id not in mapped for article in articles)
        )
        if own or has_articles:
            groups.append(CategoryGroup(key, label, own, ids, other))
    return groups


def article_organisation_keys(db: Session) -> dict[str, str]:
    """`wa_article_id -> key` of the organisations that carry a legacy World Anvil link.

    A listing uses it to show such an organisation once, through its app fiche.
    """
    rows = db.execute(
        select(Organisation.wa_article_id, Organisation.key).where(
            Organisation.wa_article_id.is_not(None)
        )
    )
    return {wa_id: key for wa_id, key in rows}


def listing(
    db: Session, viewer: Viewer, section: str, q: str, articles: list[WaArticle]
) -> tuple[list[WaArticle], list[OrganisationCard]]:
    """What an archive listing shows: the articles and the organisation cards.

    Cards come in the Organisation section, and in a search of all the archives. An article
    that a listed organisation carries as its legacy link is dropped: it shows once, through
    its app fiche.
    """
    if section != ORGANISATION_SECTION and (section or not q.strip()):
        return articles, []
    world = _World(db, viewer, cast("RenderContext", None))
    cards = section_entries(db, viewer, q, world)
    listed = {card.key for card in cards}
    served = {
        row.wa_article_id
        for row in world.organisations.values()
        if row.wa_article_id and row.key in listed
    }
    if served:
        articles = [article for article in articles if article.wa_id not in served]
    return articles, cards


def build_page(
    db: Session, key: str, viewer: Viewer, context: RenderContext
) -> OrganisationPage | None:
    """The organisation fiche, or None (= 404) when it does not exist or is hidden."""
    builder = FicheBuilder(db, viewer, context)
    world = builder.world
    organisation = next((row for row in world.organisations.values() if row.key == key), None)
    if organisation is None or not world.organisation_visible(organisation):
        return None

    def link(row: Organisation | None) -> Link | None:
        if row is None or not world.organisation_visible(row):
            return None
        return Link(row.name, world.organisation_href(row), row.key)

    parent = world.organisations.get(organisation.parent_id) if organisation.parent_id else None
    chain: list[Link] = []
    seen = {organisation.id}
    current = parent
    while current is not None and current.id not in seen:
        seen.add(current.id)
        found = link(current)
        if found is not None:
            chain.insert(0, found)
        current = world.organisations.get(current.parent_id) if current.parent_id else None
    children = [
        found
        for row in _ordered(world)
        if row.parent_id == organisation.id and (found := link(row)) is not None
    ]
    seat = world.places.get(organisation.place_id) if organisation.place_id else None
    return OrganisationPage(
        key=organisation.key,
        name=organisation.name,
        kind=organisation.kind,
        tagline=organisation.tagline,
        description=render_text_blocks(organisation.description, context),
        parent=link(parent),
        children=children,
        seat=builder._place_link(seat),
        article=world.link(organisation.wa_article_id) if viewer.dm else None,
        category=(
            CATEGORY_LABELS[organisation.category]
            if organisation.category in CATEGORY_LABELS and organisation.category
            else ""
        ),
        sections=builder._sections("organisation_id", organisation.id),
        gm_notes=builder._gm(organisation.gm_notes),
        visibility=builder._visibility(organisation.visibility),
        structure=organisation_structure(world, organisation),
        crumbs=chain,
        references=references_to(db, world, organisation) if viewer.dm else None,
    )
