"""The five sections of the site, the section of an article, and the counts shown in the menu.

`section_key` is imported by migration 0011: keep this path and its signature.
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.branding import PARTY_DESCRIPTION, PARTY_NAME
from app.models import Character, CharacterJournalEntry, Npc, User, WaArticle, WorldCategory


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    description: str


ADVENTURE_KEY = "aventure"
WORLD_KEY = "monde"

SECTIONS: tuple[Section, ...] = (
    Section(ADVENTURE_KEY, PARTY_NAME, PARTY_DESCRIPTION),
    Section(WORLD_KEY, "World", "The countries, cities and buildings of the world."),
    Section("personnage", "Characters", "The player characters and those who cross their path."),
    Section("lore", "Lore", "The history, myths, artifacts and legends of the world."),
    Section(
        "organisation",
        "Organizations",
        "Guilds, clergies, factions, orders and other groups of people.",
    ),
)
SECTIONS_BY_KEY = {section.key: section for section in SECTIONS}
DEFAULT_SECTION = "lore"

TEMPLATE_SECTIONS: dict[str, str] = {
    "settlement": WORLD_KEY,
    "landmark": WORLD_KEY,
    "location": WORLD_KEY,
    "person": "personnage",
    "organization": "organisation",
    "profession": "organisation",
    "rank": "organisation",
    "formation": "organisation",
    "report": ADVENTURE_KEY,
    "plot": ADVENTURE_KEY,
}

ARTICLE_SECTION_OVERRIDES: dict[str, str] = {
    "9a0ff719-7202-4be9-a52c-997e5af92751": "lore",
}


def section_key(wa_id: str, template_type: str | None, world_category: str | None = None) -> str:
    if world_category:
        return WORLD_KEY
    override = ARTICLE_SECTION_OVERRIDES.get(wa_id)
    if override in SECTIONS_BY_KEY:
        return override
    return TEMPLATE_SECTIONS.get((template_type or "").lower(), DEFAULT_SECTION)


def article_section_key(article: WaArticle) -> str:
    return section_key(article.wa_id, article.template_type, article.world_category)


def section_of(article: WaArticle) -> Section:
    return SECTIONS_BY_KEY[article_section_key(article)]


def _article_ids_by_section(db: Session, only: set[str] | None = None) -> dict[str, set[str]]:
    """Live World Anvil article ids per section (`only` = restrict to those ids)."""
    query = (
        select(WaArticle.wa_id, WaArticle.template_type, WorldCategory.category)
        .outerjoin(WorldCategory, WorldCategory.wa_id == WaArticle.wa_id)
        .where(WaArticle.removed_at.is_(None))
    )
    if only is not None:
        if not only:
            return {section.key: set() for section in SECTIONS}
        query = query.where(WaArticle.wa_id.in_(only))
    ids: dict[str, set[str]] = {section.key: set() for section in SECTIONS}
    for row in db.execute(query):
        ids[section_key(row.wa_id, row.template_type, row.category)].add(row.wa_id)
    return ids


def section_counts(db: Session, user: User | None = None) -> dict[str, int]:
    """What each section's page lists: World Anvil articles AND app data, each item once.

    `user` None or the DM = everything; a player = only what he may open (accessible articles,
    reachable places, revealed organisations, his own characters' links and journal).
    Imports are local: the services import this module.
    """
    from app.services.access import accessible_article_ids
    from app.services.places import organisations, world
    from app.services.places.structures import Viewer
    from app.services.scenes import episodes

    player = user if user is not None and not user.is_dm else None
    accessible = accessible_article_ids(db, player) if player is not None else None
    ids = _article_ids_by_section(db, accessible)
    viewer = (
        Viewer(dm=True)
        if player is None
        else Viewer(dm=False, accessible=frozenset(accessible or ()))
    )
    counts: dict[str, int] = {section.key: len(ids[section.key]) for section in SECTIONS}

    # World: articles with a World category + every reachable place not already one of them.
    world_articles = (
        world.dm_articles(db) if player is None else world.player_articles(db, accessible or set())
    )
    listed = {article.wa_id for article in world_articles}
    places = world.place_entries(db, viewer)
    counts[WORLD_KEY] = len(listed) + sum(1 for entry in places if entry.wa_id not in listed)

    # Organizations: articles minus those served by a listed app organisation, plus the cards.
    cards = organisations.section_entries(db, viewer)
    listed_keys = {card.key for card in cards}
    served = {
        wa_id
        for wa_id, key in organisations.article_organisation_keys(db).items()
        if key in listed_keys
    }
    counts["organisation"] = len(ids["organisation"] - served) + len(cards)

    counts["personnage"] = _person_count(db, player, ids["personnage"])
    counts["lore"] = _lore_count(db, player, accessible)

    # Adventure: reports and plots, the Episodes (DM only for now), journal entries.
    episode_total = episodes.episode_count(db) if player is None else 0
    journal = select(func.count()).select_from(CharacterJournalEntry)
    if player is not None:
        journal = journal.join(Character, Character.id == CharacterJournalEntry.character_id).where(
            Character.player_id == player.id
        )
    counts[ADVENTURE_KEY] = len(ids[ADVENTURE_KEY]) + episode_total + (db.scalar(journal) or 0)
    return counts


def _person_count(db: Session, player: User | None, article_ids: set[str]) -> int:
    from app.services.people import person_tags

    if player is not None:
        view = person_tags.player_view(db, player)
        keys = {
            entry.article.wa_id if entry.article is not None else f"{entry.href}|{entry.name}"
            for entry in [*view.characters, *(e for g in view.groups for e in g.entries)]
        }
        return len(keys)
    npcs = db.scalar(select(func.count()).select_from(Npc).where(Npc.wa_article_id.is_(None))) or 0
    return len(article_ids) + npcs + len(person_tags.app_character_entries(db))


def _lore_count(db: Session, player: User | None, accessible: set[str] | None) -> int:
    from app.services.lore import lore

    scope = lore.DM_SCOPE if player is None else lore.player_scope(db, accessible or set())
    stories = sum(
        1
        for kind in (lore.LEGEND, lore.BOOK)
        for story in lore.all_stories(db, kind)
        if lore.story_visible(story, scope)
    )
    return stories + len(lore.artefact_cards(db, scope))
