"""People groups (migration 0048, `import-groups`): the DM's « People by Connection » menu.

A group lists people of the Characters section: its explicit members, plus, when `derive` is
set, the people of its source, computed at RENDER time so they follow every other import:
- a place: positions held there or in any place below it (`place_id` or `site_id`), the NPCs
  whose place is there, and the scene occupants tied to an NPC there;
- an organisation (app `organisation_id`, or World Anvil `wa_organisation_id`): positions and
  NPCs of that owner, compared through `_World.owner_of` (an app organisation carrying the WA
  article as `wa_article_id` is the same owner);
- a character: the relations of that character's dossier (only `relation_categories` when
  given), in dossier category order;
- a session: the people of that Session Recap who appear in no earlier recap, in order of
  first appearance.
Members marked `excluded` are taken out. A World Anvil person with an NPC sheet is ONE person;
player characters are never members. Order: derived people first (heads, then the hierarchy,
then natural name order for a place or an organisation), then the explicit members in the
order of the file.

DM ONLY: nothing here is ever built for a player.
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    ArticleCategory,
    Character,
    CharacterRelation,
    PersonGroup,
    PlaceOccupant,
    Position,
    RecapMoment,
    SessionRecap,
    WaArticle,
)
from app.services import person_tags
from app.services.dossiers import RELATION_CATEGORIES
from app.services.structures import Owner, Viewer, _World
from app.worldanvil.bbcode import RenderContext

SECTIONS: tuple[tuple[str, str], ...] = (
    ("arc", "Party's Story"),
    ("place", "Places"),
    ("backstory", "Backstories"),
    ("organisation", "Organizations"),
    ("city", "Cities and Realms"),
    ("history", "World History"),
)
CATEGORY_ORDER = {key: rank for rank, (key, _) in enumerate(RELATION_CATEGORIES)}

Identity = tuple[str, Any]


@dataclass(frozen=True)
class GroupView:
    key: str
    name: str
    kind: str
    description: str
    entries: list[person_tags.PersonEntry]
    source_label: str
    source_href: str | None

    @property
    def anchor(self) -> str:
        return f"groupe-{self.key}"

    @property
    def count_label(self) -> str:
        count = len(self.entries)
        return f"{count} {'person' if count == 1 else 'people'}"


@dataclass(frozen=True)
class GroupSection:
    key: str
    label: str
    groups: list[GroupView]


class _People:
    """Loads once what every group of the page needs (no query per group or member)."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.world = _World(db, Viewer(dm=True), cast("RenderContext", None))
        self.npcs = self.world.npcs
        self.npc_of_article = {
            row.wa_article_id: row for row in self.npcs.values() if row.wa_article_id
        }
        characters = list(db.scalars(select(Character)))
        self.characters = {row.id: row for row in characters}
        self.player_articles = {row.main_article_id for row in characters if row.main_article_id}
        self.player_articles |= set(
            db.scalars(
                select(ArticleCategory.wa_id).where(
                    ArticleCategory.category == person_tags.CHARACTER_CATEGORY
                )
            )
        )
        self.articles: dict[str, WaArticle] = {}
        self.badges = person_tags.dm_badge_index(db)
        self.npc_cards = {
            entry.href: entry for entry in person_tags.app_npc_entries(db, None, with_category=True)
        }
        self.depth: dict[int, int] = {}

    def load_articles(self, wa_ids: set[str]) -> None:
        missing = wa_ids - set(self.articles)
        if missing:
            for row in self.db.scalars(
                select(WaArticle).where(
                    WaArticle.wa_id.in_(missing), WaArticle.removed_at.is_(None)
                )
            ):
                self.articles[row.wa_id] = row

    def identity(self, npc_id: int | None, wa_id: str | None) -> Identity | None:
        if npc_id is not None:
            return ("npc", npc_id) if npc_id in self.npcs else None
        if not wa_id or wa_id in self.player_articles:
            return None
        npc = self.npc_of_article.get(wa_id)
        return ("npc", npc.id) if npc is not None else ("wa", wa_id)

    def name(self, who: Identity) -> str:
        kind, value = who
        if kind == "npc":
            return self.npcs[value].name
        article = self.articles.get(value)
        return article.title if article is not None else ""

    def entry(self, who: Identity, note: str) -> person_tags.PersonEntry | None:
        kind, value = who
        article = None
        if kind == "npc":
            npc = self.npcs[value]
            if npc.wa_article_id:
                article = self.articles.get(npc.wa_article_id)
            if article is None:
                card = self.npc_cards.get(f"/mj/pnj/{npc.key}")
                if card is None:
                    return None
                return person_tags.PersonEntry(
                    card.name, None, card.href, note or card.role, card.badges, card.image
                )
        else:
            article = self.articles.get(value)
            if article is None:
                return None
        entry = person_tags._dm_entry(article, self.badges)
        return person_tags.PersonEntry(
            entry.name, entry.article, entry.href, note or None, entry.badges, entry.image
        )

    def position_depth(self, position: Position) -> int:
        if position.id not in self.depth:
            depth, seen, current = 0, {position.id}, position
            while current.superior_id is not None and current.superior_id not in seen:
                seen.add(current.superior_id)
                current = self.world.positions.get(current.superior_id)  # type: ignore[assignment]
                if current is None:
                    break
                depth += 1
            self.depth[position.id] = depth
        return self.depth[position.id]


LAST = (2, 0, 0, 0)


def _rank_positions(
    people: _People, positions: list[Position], place_depth: dict[int, int] | None = None
) -> dict[Identity, tuple]:
    """Heads first, then the hierarchy (depth, file order), then everyone else.

    For a place, `place_depth` puts the heads of the place itself before the heads of the
    places inside it (a temple's high priest before the captain of its guard room).
    """
    ranks: dict[Identity, tuple] = {}
    for position in positions:
        who = people.identity(position.npc_id, position.person_article_id)
        if who is None:
            continue
        where = 0
        if place_depth is not None:
            where = min(
                place_depth.get(place_id, len(place_depth))
                for place_id in (position.place_id, position.site_id)
                if place_id is not None
            )
        if position.is_head:
            rank: tuple = (0, where, people.position_depth(position), position.position)
        elif position.in_hierarchy:
            rank = (1, where, people.position_depth(position), position.position)
        else:
            rank = LAST
        ranks[who] = min(ranks.get(who, rank), rank)
    return ranks


def _place_people(people: _People, place_id: int) -> dict[Identity, tuple]:
    world = people.world
    place = world.places.get(place_id)
    if place is None:
        return {}
    depth = {place_id: 0}
    stack = [place_id]
    while stack:
        current = stack.pop()
        for child in world.children.get(current, []):
            if child.id not in depth:
                depth[child.id] = depth[current] + 1
                stack.append(child.id)
    under = set(depth)
    positions = [row for row in world.ordered if row.place_id in under or row.site_id in under]
    found = _rank_positions(people, positions, depth)
    for npc in people.npcs.values():
        if npc.place_id in under:
            found.setdefault(("npc", npc.id), LAST)
    occupants = people.db.scalars(
        select(PlaceOccupant.npc_id).where(
            PlaceOccupant.place_id.in_(under), PlaceOccupant.npc_id.is_not(None)
        )
    )
    for npc_id in occupants:
        who = people.identity(npc_id, None)
        if who is not None:
            found.setdefault(who, LAST)
    return found


def _organisation_people(people: _People, owner: Owner | None) -> dict[Identity, tuple]:
    if owner is None:
        return {}
    world = people.world
    positions = [row for row in world.ordered if world.owner_of(row) == owner]
    found = _rank_positions(people, positions)
    for npc in people.npcs.values():
        if world.owner_of(npc) == owner:
            found.setdefault(("npc", npc.id), LAST)
    return found


def _character_people(people: _People, group: PersonGroup) -> list[Identity]:
    wanted = {value.casefold() for value in group.relation_categories or []}
    relations = people.db.scalars(
        select(CharacterRelation)
        .where(CharacterRelation.character_id == group.character_id)
        .order_by(CharacterRelation.position, CharacterRelation.id)
    ).all()
    ordered = sorted(
        (
            relation
            for relation in relations
            if not wanted or relation.category.casefold() in wanted
        ),
        key=lambda row: (CATEGORY_ORDER.get(row.category, len(CATEGORY_ORDER) - 1), row.position),
    )
    found: list[Identity] = []
    for relation in ordered:
        who = people.identity(relation.npc_id, relation.wa_article_id)
        if who is not None and who not in found:
            found.append(who)
    return found


def _session_people(people: _People, number: int, recaps: list[SessionRecap]) -> list[Identity]:
    earlier: set[Identity] = set()
    found: list[Identity] = []
    for recap in recaps:
        if recap.number > number:
            break
        for moment in recap.moments:
            for person in moment.people:
                if person.character_id is not None:
                    continue
                who = people.identity(person.npc_id, person.wa_article_id)
                if who is None:
                    continue
                if recap.number < number:
                    earlier.add(who)
                elif who not in earlier and who not in found:
                    found.append(who)
    return found


def _derived(people: _People, group: PersonGroup, recaps: list[SessionRecap]) -> list[Identity]:
    if not group.derive:
        return []
    if group.session_number is not None:
        return _session_people(people, group.session_number, recaps)
    if group.character_id is not None:
        return _character_people(people, group)
    if group.place_id is not None:
        ranks = _place_people(people, group.place_id)
    elif group.organisation_id is not None or group.wa_organisation_id is not None:
        owner = people.world.owner(group.wa_organisation_id, group.organisation_id)
        ranks = _organisation_people(people, owner)
    else:
        return []
    wa_ids = {value for kind, value in ranks if kind == "wa"}
    people.load_articles(wa_ids)
    return sorted(
        ranks,
        key=lambda who: (ranks[who], person_tags.fold(people.name(who)), people.name(who)),
    )


def _source(people: _People, group: PersonGroup) -> tuple[str, str | None]:
    world = people.world
    if group.place_id is not None and group.place_id in world.places:
        place = world.places[group.place_id]
        return place.name, f"/mj/lieux/{place.key}"
    if group.organisation_id is not None and group.organisation_id in world.organisations:
        organisation = world.organisations[group.organisation_id]
        return organisation.name, f"/mj/organisations/{organisation.key}"
    if group.wa_organisation_id is not None:
        article = people.articles.get(group.wa_organisation_id)
        if article is not None:
            return article.title, f"/mj/articles/{article.wa_id}"
    if group.character_id is not None and group.character_id in people.characters:
        character = people.characters[group.character_id]
        if character.main_article_id:
            return character.name, f"/mj/articles/{character.main_article_id}#relations"
        return character.name, f"/mj/personnages/{character.id}"
    if group.session_number is not None:
        number = group.session_number
        return f"Session {number} recap", f"/mj/aventure/sessions/{number}"
    return "", None


def group_members(
    people: _People, group: PersonGroup, recaps: list[SessionRecap]
) -> list[tuple[Identity, str]]:
    """The people of one group in page order, each with the note of the file (if any)."""
    excluded = {
        who
        for member in group.members
        if member.excluded
        for who in [people.identity(member.npc_id, member.wa_article_id)]
        if who is not None
    }
    notes: dict[Identity, str] = {}
    explicit: list[Identity] = []
    for member in group.members:
        if member.excluded:
            continue
        who = people.identity(member.npc_id, member.wa_article_id)
        if who is None or who in excluded or who in explicit:
            continue
        explicit.append(who)
        notes[who] = member.note
    ordered: list[Identity] = []
    for who in [*_derived(people, group, recaps), *explicit]:
        if who not in excluded and who not in ordered:
            ordered.append(who)
    return [(who, notes.get(who, "")) for who in ordered]


def dm_menu(db: Session) -> list[GroupSection]:
    """The « People by Connection » menu of the DM's Characters page: non-empty groups only."""
    groups = list(
        db.scalars(
            select(PersonGroup)
            .options(selectinload(PersonGroup.members))
            .order_by(PersonGroup.position, PersonGroup.name, PersonGroup.id)
        )
    )
    if not groups:
        return []
    people = _People(db)
    recaps = list(
        db.scalars(
            select(SessionRecap)
            .options(selectinload(SessionRecap.moments).selectinload(RecapMoment.people))
            .order_by(SessionRecap.number)
        )
    )
    members = {group.id: group_members(people, group, recaps) for group in groups}
    wa_ids = {value for rows in members.values() for (kind, value), _ in rows if kind == "wa"}
    wa_ids |= {npc.wa_article_id for npc in people.npcs.values() if npc.wa_article_id}
    wa_ids |= {group.wa_organisation_id for group in groups if group.wa_organisation_id}
    people.load_articles(wa_ids)
    by_kind: dict[str, list[GroupView]] = defaultdict(list)
    for group in groups:
        entries = [
            entry
            for who, note in members[group.id]
            for entry in [people.entry(who, note)]
            if entry is not None
        ]
        if not entries:
            continue
        label, href = _source(people, group)
        by_kind[group.kind].append(
            GroupView(group.key, group.name, group.kind, group.description, entries, label, href)
        )
    return [GroupSection(key, label, by_kind[key]) for key, label in SECTIONS if by_kind.get(key)]
