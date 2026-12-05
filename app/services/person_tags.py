import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from app.models import (
    PERSON_CATEGORIES,
    ArticleCategory,
    Character,
    CharacterRelation,
    Npc,
    Organisation,
    Place,
    User,
    WaArticle,
)
from app.presentation import article_image, media_url, natural_order
from app.sections import article_section_key, section_key
from app.services.access import accessible_article_ids
from app.services.articles import search_articles
from app.services.characters import characters_of
from app.services.dossiers import mark_relations_edited

PERSON_SECTION = "personnage"
DEFAULT_CATEGORY = "encounter"
CHARACTER_CATEGORY = "character"
LINKS_TAG = "liens"
LINK_CATEGORY = "autres"
NOT_MET_CATEGORY = "inconnu"
CATEGORY_LABELS = {
    "lore": "Lore",
    "character": "Character",
    "encounter": "Campaign Encounter",
    NOT_MET_CATEGORY: "Not Yet Met",
}
TAG_ORDER = ("lore", "character", LINKS_TAG, "encounter", NOT_MET_CATEGORY)
TAG_LABELS = {**CATEGORY_LABELS, LINKS_TAG: "Connections"}
PLAYER_TAGS = ("character", LINKS_TAG)
DM_DESCRIPTIONS = {
    "lore": "The figures of the world's history and very well-known people.",
    "character": "The articles of the party's player characters.",
    LINKS_TAG: "The people tied to a player character's backstory.",
    "encounter": "The characters met during the campaign.",
    NOT_MET_CATEGORY: "People the party has not met yet, too minor for Lore.",
}
PLAYER_DESCRIPTIONS = {
    "character": "Your character's article.",
    LINKS_TAG: "The people tied to your character's story.",
}
MAX_PREVIEWS = 4


class PersonTagError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Badge:
    label: str
    kind: str


@dataclass(frozen=True)
class Preview:
    image: str | None
    initial: str


@dataclass(frozen=True)
class PersonEntry:
    name: str
    article: WaArticle | None
    href: str | None
    role: str | None
    badges: list[Badge]
    image: str | None


@dataclass(frozen=True)
class Tile:
    key: str
    label: str
    description: str
    count: int
    previews: list[Preview]
    href: str


@dataclass(frozen=True)
class LinkGroup:
    character: Character
    entries: list[PersonEntry]
    previews: list[Preview]
    href: str


@dataclass(frozen=True)
class LinkChoice:
    character: Character
    checked: bool
    locked: bool


@dataclass(frozen=True)
class FicheTags:
    category: str
    choices: list[LinkChoice]
    options: list[tuple[str, str]]

    @property
    def links_enabled(self) -> bool:
        return self.category != CHARACTER_CATEGORY


def is_person(article: WaArticle) -> bool:
    return article_section_key(article) == PERSON_SECTION


def category_badge(category: str) -> Badge:
    return Badge(CATEGORY_LABELS[category], category)


def link_badge(character: Character) -> Badge:
    return Badge(f"Linked to {character.name}", "lien")


def category_map(db: Session) -> dict[str, str]:
    return {row.wa_id: row.category for row in db.scalars(select(ArticleCategory))}


def category_of(categories: dict[str, str], wa_id: str) -> str:
    return categories.get(wa_id, DEFAULT_CATEGORY)


def person_articles(db: Session) -> list[WaArticle]:
    articles = db.scalars(select(WaArticle).where(WaArticle.removed_at.is_(None))).all()
    return natural_order(article for article in articles if is_person(article))


def ensure_categories(db: Session) -> int:
    rows = db.execute(select(WaArticle.wa_id, WaArticle.template_type)).all()
    values = [
        {"wa_id": row.wa_id, "category": DEFAULT_CATEGORY}
        for row in rows
        if section_key(row.wa_id, row.template_type) == PERSON_SECTION
    ]
    if not values:
        return 0
    result = db.execute(
        insert(ArticleCategory).values(values).on_conflict_do_nothing(index_elements=["wa_id"])
    )
    return result.rowcount or 0


def _all_characters(db: Session) -> list[Character]:
    return list(
        db.scalars(
            select(Character).options(selectinload(Character.main_article)).order_by(Character.name)
        ).all()
    )


def _links(
    db: Session, characters: Iterable[Character], categories: dict[str, str]
) -> dict[int, list[tuple[WaArticle, list[CharacterRelation]]]]:
    by_id = {character.id: character for character in characters}
    links: dict[int, dict[str, tuple[WaArticle, list[CharacterRelation]]]] = {
        character_id: {} for character_id in by_id
    }
    if not by_id:
        return {}
    rows = db.execute(
        select(CharacterRelation, WaArticle)
        .join(WaArticle, WaArticle.wa_id == CharacterRelation.wa_article_id)
        .where(CharacterRelation.character_id.in_(by_id), WaArticle.removed_at.is_(None))
        .order_by(CharacterRelation.character_id, CharacterRelation.position)
    ).all()
    for relation, article in rows:
        if not is_person(article) or category_of(categories, article.wa_id) == CHARACTER_CATEGORY:
            continue
        found = links[relation.character_id].setdefault(article.wa_id, (article, []))
        found[1].append(relation)
    return {
        character_id: [
            entries[article.wa_id] for article in natural_order(a for a, _ in entries.values())
        ]
        for character_id, entries in links.items()
    }


def _previews(entries: Iterable[PersonEntry]) -> list[Preview]:
    ranked = sorted(entries, key=lambda entry: entry.image is None)
    return [
        Preview(entry.image, (entry.name.strip()[:1] or "?").upper())
        for entry in ranked[:MAX_PREVIEWS]
    ]


GM_BADGE = Badge("DM Only", "muted")


def fold(text: str) -> str:
    """Lower case without accents, punctuation as spaces: « Pürev » is found by « purev »."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    bare = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^\w]+", " ", bare).split())


def _matches(needle: str, *texts: str) -> bool:
    if not needle:
        return True
    haystack = fold(" ".join(texts))
    return all(word in haystack for word in needle.split())


def app_npc_entries(
    db: Session, category: str | None, query: str = "", *, with_category: bool = True
) -> list[PersonEntry]:
    """App NPCs without World Anvil article, as person cards (`category` None = every tag).

    The card names the NPC's title, organisation and place; the search (accents ignored, every
    word must match) reads the name, title, race, organisation, place and description.
    """
    needle = fold(query)
    statement = select(Npc).where(Npc.wa_article_id.is_(None)).order_by(Npc.name)
    if category is not None:
        statement = statement.where(Npc.category == category)
    rows = list(db.scalars(statement))
    places = dict(db.execute(select(Place.id, Place.name)).all())
    organisations = dict(db.execute(select(Organisation.id, Organisation.name)).all())
    wa_ids = {npc.organisation_id for npc in rows if npc.organisation_id}
    titles = (
        dict(
            db.execute(
                select(WaArticle.wa_id, WaArticle.title).where(
                    WaArticle.wa_id.in_(wa_ids), WaArticle.removed_at.is_(None)
                )
            ).all()
        )
        if wa_ids
        else {}
    )
    by_article = dict(
        db.execute(
            select(Organisation.wa_article_id, Organisation.name).where(
                Organisation.wa_article_id.in_(wa_ids)
            )
        ).all()
    )
    titles.update(by_article)
    entries = []
    for npc in rows:
        organisation = _organisation_name(npc, organisations, titles)
        place = places.get(npc.place_id, "") if npc.place_id else ""
        if not _matches(
            needle, npc.name, npc.title, npc.race, organisation, place, npc.description
        ):
            continue
        badges = []
        if with_category:
            badges.append(npc_badge(npc.category))
        if npc.visibility == "mj":
            badges.append(GM_BADGE)
        role = " · ".join(part for part in (npc.title, organisation, place) if part)
        entries.append(
            PersonEntry(npc.name, None, f"/mj/pnj/{npc.key}", role or None, badges, None)
        )
    return entries


def npc_badge(category: str) -> Badge:
    if category == "lien":
        return Badge(TAG_LABELS[LINKS_TAG], "liens")
    return category_badge(category)


def _organisation_name(npc: Npc, organisations: dict[int, str], titles: dict[str, str]) -> str:
    """The NPC's organisation as its card names it: an app organisation or a World Anvil one."""
    if npc.app_organisation_id is not None:
        return organisations.get(npc.app_organisation_id, "")
    return titles.get(npc.organisation_id or "", "")


def is_app_character(character: Character) -> bool:
    """A played character whose fiche lives in the app, without a World Anvil article."""
    return (
        character.main_article_id is None
        and not character.is_guest
        and character.profile is not None
    )


def _app_character_entry(character: Character, href: str) -> PersonEntry:
    sheet = (character.profile.combat or {}).get("sheet", {})
    role = " · ".join(value for value in (sheet.get("species"), sheet.get("class_level")) if value)
    portrait = character.portrait
    return PersonEntry(
        character.name,
        None,
        href,
        role or None,
        [category_badge(CHARACTER_CATEGORY)],
        media_url(portrait, "thumb") if portrait is not None else None,
    )


def app_character_entries(db: Session, query: str = "") -> list[PersonEntry]:
    needle = query.strip().casefold()
    return [
        _app_character_entry(character, f"/mj/personnages/{character.id}")
        for character in _all_characters(db)
        if is_app_character(character) and needle in character.name.casefold()
    ]


def _npc_links(character: Character, root: str) -> list[PersonEntry]:
    entries: dict[int, PersonEntry] = {}
    for relation in character.relations:
        npc = relation.npc
        if npc is None or relation.wa_article_id is not None:
            continue
        entries.setdefault(
            npc.id,
            PersonEntry(
                npc.name,
                None,
                f"{root}/pnj/{npc.key}",
                relation.role,
                [link_badge(character)],
                None,
            ),
        )
    return list(entries.values())


def dm_badge_index(db: Session) -> dict[str, list[Badge]]:
    categories = category_map(db)
    index = {
        article.wa_id: [category_badge(category_of(categories, article.wa_id))]
        for article in person_articles(db)
    }
    characters = _all_characters(db)
    links = _links(db, characters, categories)
    for character in characters:
        for article, _ in links.get(character.id, []):
            index.setdefault(article.wa_id, []).append(link_badge(character))
    return index


def player_badge_index(db: Session, player: User) -> dict[str, list[Badge]]:
    categories = category_map(db)
    characters = characters_of(db, player)
    index: dict[str, list[Badge]] = {}
    for character in characters:
        main = character.main_article
        if main is not None and category_of(categories, main.wa_id) == CHARACTER_CATEGORY:
            index.setdefault(main.wa_id, []).append(category_badge(CHARACTER_CATEGORY))
    links = _links(db, characters, categories)
    for character in characters:
        for article, _ in links.get(character.id, []):
            index.setdefault(article.wa_id, []).append(link_badge(character))
    return index


def _dm_entry(article: WaArticle, badges: dict[str, list[Badge]]) -> PersonEntry:
    return PersonEntry(
        article.title,
        article,
        f"/mj/articles/{article.wa_id}",
        None,
        badges.get(article.wa_id, []),
        article_image(article),
    )


def dm_articles_in(db: Session, articles: Iterable[WaArticle], category: str) -> list[WaArticle]:
    categories = category_map(db)
    return [
        article
        for article in articles
        if is_person(article) and category_of(categories, article.wa_id) == category
    ]


def dm_link_groups(db: Session, badges: dict[str, list[Badge]] | None = None) -> list[LinkGroup]:
    badges = dm_badge_index(db) if badges is None else badges
    characters = _all_characters(db)
    links = _links(db, characters, category_map(db))
    groups = []
    for character in characters:
        entries = [_dm_entry(article, badges) for article, _ in links.get(character.id, [])]
        entries += _npc_links(character, "/mj")
        groups.append(
            LinkGroup(
                character,
                entries,
                _previews(entries),
                f"/mj/articles?section={PERSON_SECTION}&tag={LINKS_TAG}&pj={character.id}",
            )
        )
    return groups


def dm_tiles(db: Session) -> list[Tile]:
    categories = category_map(db)
    badges = dm_badge_index(db)
    entries: dict[str, list[PersonEntry]] = {category: [] for category in PERSON_CATEGORIES}
    for article in person_articles(db):
        entries[category_of(categories, article.wa_id)].append(_dm_entry(article, badges))
    for category in PERSON_CATEGORIES:
        entries[category].extend(app_npc_entries(db, category))
    entries[CHARACTER_CATEGORY].extend(app_character_entries(db))
    linked: dict[str, PersonEntry] = {}
    for group in dm_link_groups(db, badges):
        for entry in group.entries:
            key = entry.article.wa_id if entry.article is not None else entry.href
            linked.setdefault(key, entry)
    entries[LINKS_TAG] = list(linked.values())
    return [
        Tile(
            key,
            TAG_LABELS[key],
            DM_DESCRIPTIONS[key],
            len(entries[key]),
            _previews(entries[key]),
            f"/mj/articles?section={PERSON_SECTION}&tag={key}",
        )
        for key in TAG_ORDER
    ]


def _sort_key(entry: PersonEntry) -> tuple[str, str]:
    return (fold(entry.name), entry.name)


def dm_people(db: Session, query: str, tag: str = "") -> list[PersonEntry]:
    """Every person of the Characters section matching `query`, World Anvil and app alike.

    One list in name order: World Anvil persons (full-text search), app NPCs (every tag, the
    Connections included) and app-kept played characters. `tag` keeps one tag only.
    """
    if not query.strip():
        return []
    badges = dm_badge_index(db)
    categories = category_map(db)
    articles = [
        article
        for article in search_articles(db, query=query, limit=500)
        if is_person(article) and (not tag or category_of(categories, article.wa_id) == tag)
    ]
    entries = [_dm_entry(article, badges) for article in articles]
    if tag in ("", *PERSON_CATEGORIES):
        entries += app_npc_entries(db, tag or None, query)
    if tag in ("", CHARACTER_CATEGORY):
        entries += app_character_entries(db, query)
    return sorted(entries, key=_sort_key)


def dm_tag_entries(db: Session, tag: str, query: str = "") -> list[PersonEntry]:
    """The people of one tag in one name-ordered list (World Anvil and app cards mixed)."""
    if query.strip():
        return dm_people(db, query, tag)
    categories = category_map(db)
    badges = dm_badge_index(db)
    entries = [
        _dm_entry(article, badges)
        for article in person_articles(db)
        if category_of(categories, article.wa_id) == tag
    ]
    entries += app_npc_entries(db, tag)
    if tag == CHARACTER_CATEGORY:
        entries += app_character_entries(db)
    return sorted(entries, key=_sort_key)


@dataclass(frozen=True)
class PlayerPersonView:
    characters: list[PersonEntry]
    groups: list[LinkGroup]

    def tiles(self) -> list[Tile]:
        linked = [entry for group in self.groups for entry in group.entries]
        entries = {"character": self.characters, LINKS_TAG: linked}
        return [
            Tile(
                key,
                TAG_LABELS[key],
                PLAYER_DESCRIPTIONS[key],
                len(entries[key]),
                _previews(entries[key]),
                f"/joueur/articles?section={PERSON_SECTION}&tag={key}",
            )
            for key in PLAYER_TAGS
        ]

    def group(self, character_id: int) -> LinkGroup | None:
        return next((group for group in self.groups if group.character.id == character_id), None)


def player_view(db: Session, player: User) -> PlayerPersonView:
    accessible = accessible_article_ids(db, player)
    categories = category_map(db)
    characters = characters_of(db, player)
    own: list[PersonEntry] = []
    for character in characters:
        main = character.main_article
        if is_app_character(character):
            own.append(_app_character_entry(character, "/joueur"))
            continue
        if (
            main is None
            or main.removed_at is not None
            or category_of(categories, main.wa_id) != CHARACTER_CATEGORY
        ):
            continue
        shared = main.wa_id in accessible
        own.append(
            PersonEntry(
                main.title if shared else character.name,
                main if shared else None,
                f"/joueur/articles/{main.wa_id}" if shared else "/joueur",
                None,
                [category_badge(CHARACTER_CATEGORY)],
                article_image(main, True) if shared else None,
            )
        )
    links = _links(db, characters, categories)
    groups = []
    for character in characters:
        entries = []
        for article, relations in links.get(character.id, []):
            shared = article.wa_id in accessible
            entries.append(
                PersonEntry(
                    article.title if shared else relations[0].name,
                    article if shared else None,
                    f"/joueur/articles/{article.wa_id}" if shared else None,
                    relations[0].role,
                    [link_badge(character)],
                    article_image(article, True) if shared else None,
                )
            )
        entries += _npc_links(character, "/joueur")
        groups.append(
            LinkGroup(
                character,
                entries,
                _previews(entries),
                f"/joueur/articles?section={PERSON_SECTION}&tag={LINKS_TAG}&pj={character.id}",
            )
        )
    return PlayerPersonView(own, groups)


def _is_minimal(relation: CharacterRelation) -> bool:
    return not any(
        (value or "").strip()
        for value in (relation.role, relation.status, relation.text, relation.gm_notes)
    )


def _link_candidates(db: Session, article: WaArticle) -> list[Character]:
    return [
        character for character in _all_characters(db) if character.main_article_id != article.wa_id
    ]


def fiche_tags(db: Session, article: WaArticle) -> FicheTags | None:
    if not is_person(article):
        return None
    choices = []
    for character in _link_candidates(db, article):
        relations = [r for r in character.relations if r.wa_article_id == article.wa_id]
        choices.append(
            LinkChoice(
                character,
                bool(relations),
                any(not _is_minimal(relation) for relation in relations),
            )
        )
    return FicheTags(
        category_of(category_map(db), article.wa_id),
        choices,
        list(CATEGORY_LABELS.items()),
    )


def set_category(db: Session, article: WaArticle, category: str) -> None:
    if not is_person(article):
        raise PersonTagError("article")
    if category not in PERSON_CATEGORIES:
        raise PersonTagError("category")
    row = db.get(ArticleCategory, article.wa_id)
    if row is None:
        db.add(ArticleCategory(wa_id=article.wa_id, category=category))
    else:
        row.category = category


def _set_links(db: Session, article: WaArticle, wanted: set[int]) -> None:
    for character in _link_candidates(db, article):
        relations = [r for r in character.relations if r.wa_article_id == article.wa_id]
        if character.id in wanted and not relations:
            position = max((r.position for r in character.relations), default=-1) + 1
            character.relations.append(
                CharacterRelation(
                    position=position,
                    category=LINK_CATEGORY,
                    name=article.title[:200],
                    wa_article_id=article.wa_id,
                    text="",
                    gm_notes="",
                )
            )
            mark_relations_edited(character)
        elif (
            character.id not in wanted
            and relations
            and all(_is_minimal(relation) for relation in relations)
        ):
            for relation in relations:
                character.relations.remove(relation)
            mark_relations_edited(character)


def update_fiche(db: Session, article: WaArticle, category: str, wanted: set[int]) -> None:
    set_category(db, article, category)
    if category != CHARACTER_CATEGORY:
        _set_links(db, article, wanted)
    db.commit()
