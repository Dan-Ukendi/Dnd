"""Automatic links: which names of articles, places, NPCs and organisations become links in a text.

Builds the index read by the matcher of `app/worldanvil/linking.py`, with the DM's aliases and
exclusions. `player_links` keeps only the names of what that player can open.
"""

import hashlib
import json
import logging
import threading
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import text as text_tools
from app.models import (
    Artefact,
    CharacterProfile,
    LinkAlias,
    LinkExclusion,
    Npc,
    Organisation,
    Place,
    Position,
    SyncRun,
    SyncStatus,
    WaArticle,
    WorldCategory,
)
from app.presentation import article_tagline
from app.sections import WORLD_KEY, article_section_key
from app.services.places.structures import Viewer, _World
from app.services.places.world import category_label
from app.worldanvil.linking import (
    MIN_NAME_LENGTH,
    WORD_RE,
    Matcher,
    Name,
    Target,
    name_key,
    name_parts,
)

logger = logging.getLogger("app.linking")

ITEM_TEMPLATE = "item"
KINDS = {
    "personnage": ("personnage", "Character"),
    "monde": ("lieu", "Place"),
    "organisation": ("organisation", "Organization"),
    "lore": ("lore", "Lore"),
    "aventure": ("aventure", "Adventure"),
}
OBJECT_KIND = ("objet", "Item")
MAX_TERM_LENGTH = 200

# App entities named in prose. kind -> (CSS kind, label read aloud, URL segment).
PLACE = "place"
NPC = "npc"
ORGANISATION = "org"
APP_KINDS = {
    PLACE: ("lieu", "Place", "lieux"),
    NPC: ("personnage", "Character", "pnj"),
    ORGANISATION: ("organisation", "Organization", "organisations"),
}
# A name of one word links only from this many letters (people's names are rarely common words).
SINGLE_WORD_MIN = 5
SINGLE_WORD_MIN_PERSON = 4
PLAYER_MATCHERS = 16
VISIBLE = "joueurs"

SKIP_COMMON = "common"
SKIP_SHORT = "short"
SKIP_ARTICLE = "article"
SKIP_DOSSIER = "dossier"
SKIP_LABELS = {
    SKIP_COMMON: "Common words (written without a capital letter)",
    SKIP_SHORT: "A single short word",
    SKIP_ARTICLE: "Already the name of a World Anvil article or alias",
    SKIP_DOSSIER: "A character dossier alias",
}


@dataclass(frozen=True)
class AppEntity:
    """A place, an NPC or an app organisation whose name may become a link."""

    kind: str
    id: int
    key: str
    name: str
    wa_id: str | None = None  # the live World Anvil article it carries

    @property
    def token(self) -> str:
        return f"{self.kind}:{self.key}"

    @property
    def path(self) -> str:
        return f"{APP_KINDS[self.kind][2]}/{self.key}"

    @property
    def owner(self) -> str:
        """The matcher id its names belong to: the carried article when there is one."""
        return self.wa_id or self.token

    @property
    def kind_label(self) -> str:
        return APP_KINDS[self.kind][1]


def app_token(kind: str, key: str) -> str:
    return f"{kind}:{key}"


@dataclass(frozen=True)
class AppName:
    text: str
    entity: AppEntity
    conflict: bool = False


@dataclass(frozen=True)
class Skipped:
    entity: AppEntity
    reason: str


@dataclass
class LinkIndex:
    """Everything the auto-linker knows, built once per fingerprint.

    `matcher` knows every name (the DM's); `base` knows World Anvil titles and aliases only.
    A player gets `for_tokens(openable)`: `base` plus the names of the app entities that player
    can open, so a hidden entity changes nothing in what a player is served.
    """

    matcher: Matcher
    base: Matcher
    wa_targets: list[Target]
    wa_names: list[Name]
    exclusions: list[str]
    entities: dict[str, AppEntity] = field(default_factory=dict)
    carried: dict[str, str] = field(default_factory=dict)
    public: frozenset[str] = frozenset()
    app_names: list[AppName] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    _players: dict[frozenset[str], Matcher] = field(default_factory=dict)

    def entity(self, target_id: str | None) -> AppEntity | None:
        """The app entity behind a matcher id (its token, or the article it carries)."""
        if not target_id:
            return None
        return self.entities.get(self.carried.get(target_id, target_id))

    def same_as(self, current: str | None) -> frozenset[str]:
        """The other id of the current fiche (an entity and its carried article are one page)."""
        entity = self.entity(current)
        if entity is None:
            return frozenset()
        return frozenset({entity.token, entity.owner}) - {current}

    def for_tokens(self, tokens: frozenset[str]) -> Matcher:
        tokens = tokens & frozenset(self.entities)
        if not tokens:
            return self.base
        with _lock:
            found = self._players.get(tokens)
        if found is not None:
            return found
        names = [name for name in self.app_names if name.entity.token in tokens]
        built = Matcher.build(
            [*self.wa_targets, *_app_targets(name.entity for name in names)],
            [*self.wa_names, *_strict_names(name for name in names if not name.conflict)],
            self.exclusions,
        )
        with _lock:
            if len(self._players) >= PLAYER_MATCHERS:
                self._players.clear()
            self._players[tokens] = built
        return built


_lock = threading.Lock()
_cache: tuple[tuple[object, ...], LinkIndex] | None = None


class LinkError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def kind_of(article: WaArticle) -> tuple[str, str]:
    if (article.template_type or "").lower() == ITEM_TEMPLATE:
        return OBJECT_KIND
    key = article_section_key(article)
    if key == WORLD_KEY and article.world_category:
        return KINDS[key][0], category_label(article.world_category) or KINDS[key][1]
    return KINDS[key]


def dossier_alias_keys(db: Session) -> set[str]:
    keys: set[str] = set()
    for aliases in db.scalars(select(CharacterProfile.aliases)):
        for alias in aliases or []:
            if isinstance(alias, dict) and alias.get("name"):
                keys.add(name_key(str(alias["name"]))[0])
    return keys


def _fingerprint(db: Session) -> tuple[object, ...]:
    statements = (
        select(func.count()).select_from(WaArticle),
        select(func.max(WaArticle.synced_at)),
        select(func.count(WaArticle.removed_at)),
        select(func.max(SyncRun.id)).where(SyncRun.status == SyncStatus.SUCCESS),
        select(func.count()).select_from(LinkAlias),
        select(func.max(LinkAlias.id)),
        select(func.count()).select_from(LinkExclusion),
        select(func.max(LinkExclusion.id)),
        select(func.count()).select_from(CharacterProfile),
        select(func.max(CharacterProfile.updated_at)),
        select(func.count()).select_from(WorldCategory),
        select(func.max(WorldCategory.updated_at)),
        *(
            statement
            for model in (Place, Npc, Organisation, Position)
            for statement in (
                select(func.count()).select_from(model),
                select(func.max(model.updated_at)),
            )
        ),
    )
    return tuple(db.execute(select(*(item.scalar_subquery() for item in statements))).one())


def _app_targets(entities: Iterable[AppEntity]) -> list[Target]:
    return [
        Target(entity.token, entity.name, *APP_KINDS[entity.kind][:2])
        for entity in {entity.token: entity for entity in entities}.values()
        if entity.wa_id is None
    ]


def _strict_names(names: Iterable[AppName]) -> list[Name]:
    return [Name(name.text, name.entity.owner, is_title=False, strict=True) for name in names]


def name_quality(text: str, kind: str, *, gloss: bool = False) -> str | None:
    """Why this app name never links by itself (a SKIP_* code), or None when it may.

    A name links only when it reads as a proper name: at least one word with a capital letter,
    and, for a single word, enough letters not to be an everyday word. When in doubt, no link.
    """
    key, _article, written = name_parts(text, strict=True)
    words = WORD_RE.findall(written)
    if len(key) < MIN_NAME_LENGTH or not words:
        return SKIP_SHORT
    if not any(word[0].isupper() for word in words):
        return SKIP_COMMON
    if len(words) == 1:
        if gloss:
            return SKIP_COMMON
        if len(key) < (SINGLE_WORD_MIN_PERSON if kind == NPC else SINGLE_WORD_MIN):
            return SKIP_SHORT
    return None


@dataclass
class _AppRows:
    entities: list[AppEntity]
    public: frozenset[str]
    seats: set[frozenset[str]]


def _app_rows(db: Session, live: set[str]) -> _AppRows:
    """Places, NPCs and organisations as link targets, read with plain column queries."""

    def carried(wa_id: str | None) -> str | None:
        return wa_id if wa_id in live else None

    places = db.execute(
        select(
            Place.id,
            Place.key,
            Place.name,
            Place.wa_article_id,
            Place.visibility,
            Place.parent_id,
            Place.app_owner_id,
        ).order_by(Place.id)
    ).all()
    npcs = db.execute(
        select(Npc.id, Npc.key, Npc.name, Npc.wa_article_id, Npc.visibility, Npc.place_id).order_by(
            Npc.id
        )
    ).all()
    organisations = db.execute(
        select(
            Organisation.id,
            Organisation.key,
            Organisation.name,
            Organisation.wa_article_id,
            Organisation.visibility,
            Organisation.place_id,
        ).order_by(Organisation.id)
    ).all()
    held = db.execute(
        select(Position.npc_id, Position.place_id).where(
            Position.npc_id.is_not(None), Position.visibility == VISIBLE
        )
    ).all()
    by_id = {row.id: row for row in places}
    open_places: dict[int, bool] = {}

    def place_open(place_id: int | None) -> bool:
        """Necessary for `_World.place_visible`: the place and every ancestor are revealed."""
        row = by_id.get(place_id) if place_id is not None else None
        if row is None:
            return False
        if row.id not in open_places:
            open_places[row.id] = False
            open_places[row.id] = row.visibility == VISIBLE and (
                row.parent_id is None or place_open(row.parent_id)
            )
        return open_places[row.id]

    # Necessary for `_World.npc_visible`: a revealed position that is not at a hidden place.
    positioned = {row.npc_id for row in held if row.place_id is None or place_open(row.place_id)}
    entities: list[AppEntity] = []
    public: set[str] = set()
    place_keys = {row.id: row.key for row in places}
    organisation_keys = {row.id: row.key for row in organisations}
    seats: set[frozenset[str]] = set()
    for row in places:
        entity = AppEntity(PLACE, row.id, row.key, row.name, carried(row.wa_article_id))
        entities.append(entity)
        if place_open(row.id):
            public.add(entity.token)
        if row.app_owner_id in organisation_keys:
            seats.add(
                frozenset(
                    {entity.token, app_token(ORGANISATION, organisation_keys[row.app_owner_id])}
                )
            )
    for row in npcs:
        entity = AppEntity(NPC, row.id, row.key, row.name, carried(row.wa_article_id))
        entities.append(entity)
        if row.visibility == VISIBLE and (row.id in positioned or place_open(row.place_id)):
            public.add(entity.token)
    for row in organisations:
        entity = AppEntity(ORGANISATION, row.id, row.key, row.name, carried(row.wa_article_id))
        entities.append(entity)
        if row.visibility == VISIBLE:
            public.add(entity.token)
        if row.place_id in place_keys:
            seats.add(frozenset({entity.token, app_token(PLACE, place_keys[row.place_id])}))
    return _AppRows(entities, frozenset(public), seats)


def _app_names(
    rows: _AppRows, wa_owners: dict[str, set[str]], blocked: set[str]
) -> tuple[list[AppName], list[Skipped]]:
    """Decide, name by name, which app names link and to whom.

    Per entity: its full name, then (lower priority) the name without its trailing gloss, then
    the gloss itself. A World Anvil title or alias keeps its name; a dossier alias blocks it.
    Among app entities the highest-priority claim wins; equal claims by several entities are a
    conflict (no link), except a place and the organisation seated there: the place wins.
    """
    skipped: list[Skipped] = []
    claims: dict[str, dict[int, list[AppName]]] = defaultdict(lambda: defaultdict(list))
    for entity in rows.entities:
        base, gloss = text_tools.split_gloss(entity.name)
        variants = [(0, entity.name)]
        if gloss and base:
            variants += [(1, base), (2, gloss)]
        primary = base if gloss and base else entity.name
        for rank, text in variants:
            reason = name_quality(text, entity.kind, gloss=rank == 2)
            key = name_key(text, strict=True)[0]
            if reason is None and (key in blocked or name_key(text)[0] in blocked):
                reason = SKIP_DOSSIER
            if reason is None:
                owners = wa_owners.get(key, set()) | wa_owners.get(name_key(text)[0], set())
                if owners == {entity.wa_id}:
                    continue  # already the name of the article it carries
                if owners:
                    reason = SKIP_ARTICLE
            if reason is not None:
                if text == primary:
                    skipped.append(Skipped(entity, reason))
                continue
            claims[key][rank].append(AppName(text, entity))
    names: list[AppName] = []
    for by_rank in claims.values():
        rank = min(by_rank)
        claimants = list({name.entity.token: name for name in by_rank[rank]}.values())
        if len(claimants) == 2:
            pair = {name.entity.kind: name for name in claimants}
            if set(pair) == {PLACE, ORGANISATION} and (
                frozenset(name.entity.token for name in claimants) in rows.seats
            ):
                claimants = [pair[PLACE]]
        if len(claimants) == 1:
            names.append(claimants[0])
        elif rank < 2:
            names.extend(AppName(name.text, name.entity, conflict=True) for name in claimants)
    return names, skipped


def build_index(db: Session) -> LinkIndex:
    articles = db.scalars(select(WaArticle).where(WaArticle.removed_at.is_(None))).all()
    targets = [Target(article.wa_id, article.title, *kind_of(article)) for article in articles]
    names = [Name(article.title, article.wa_id) for article in articles]
    blocked = dossier_alias_keys(db)
    for alias in db.scalars(select(LinkAlias).order_by(LinkAlias.id)):
        if name_key(alias.alias)[0] in blocked:
            logger.warning("Alias %r ignored: it is a character dossier alias", alias.alias)
            continue
        names.append(Name(alias.alias, alias.wa_article_id, is_title=False))
    exclusions = list(db.scalars(select(LinkExclusion.term)).all())
    base = Matcher.build(targets, names, exclusions)
    for key, wa_ids in sorted(base.conflicts.items()):
        logger.warning("Name conflict, no automatic link for %r: %s", key, ", ".join(wa_ids))

    live = {target.wa_id for target in targets}
    rows = _app_rows(db, live)
    if not rows.entities:
        return LinkIndex(base, base, targets, names, exclusions)
    wa_owners: dict[str, set[str]] = defaultdict(set)
    for name in names:
        if name.wa_id in live:
            wa_owners[name_key(name.text)[0]].add(name.wa_id)
    app_names, skipped = _app_names(rows, wa_owners, blocked)
    full = Matcher.build(
        [*targets, *_app_targets(rows.entities)], [*names, *_strict_names(app_names)], exclusions
    )
    return LinkIndex(
        matcher=full,
        base=base,
        wa_targets=targets,
        wa_names=names,
        exclusions=exclusions,
        entities={entity.token: entity for entity in rows.entities},
        carried={entity.wa_id: entity.token for entity in rows.entities if entity.wa_id},
        public=rows.public,
        app_names=app_names,
        skipped=skipped,
    )


def link_index(db: Session) -> LinkIndex:
    global _cache
    fingerprint = _fingerprint(db)
    with _lock:
        if _cache is not None and _cache[0] == fingerprint:
            return _cache[1]
    built = build_index(db)
    with _lock:
        _cache = (fingerprint, built)
    return built


def matcher(db: Session) -> Matcher:
    """The DM's matcher: every name. A player's comes from `LinkIndex.for_tokens`."""
    return link_index(db).matcher


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def refresh(db: Session) -> Matcher:
    invalidate()
    return matcher(db)


def player_links(db: Session, index: LinkIndex, accessible: set[str]) -> dict[str, str]:
    """token -> href of the app entities this player may open AND whose names may link.

    Decided by the fiche rules (`_World.place_href`, `npc_href`, `organisation_href`), on the
    live rows. Stricter than « can open » on one point: an NPC must be revealed (`joueurs`);
    an NPC a player opens only through a character's relation is not linked from prose.
    `index.public` is a cheap necessary condition, so nothing is loaded while everything is hidden.
    """
    if not index.public:
        return {}
    world = _World(db, Viewer(dm=False, accessible=frozenset(accessible)), None)  # type: ignore[arg-type]
    finders = {
        PLACE: lambda row_id: world.place_href(world.places.get(row_id)),
        NPC: lambda row_id: world.npc_href(world.npcs.get(row_id)),
        ORGANISATION: lambda row_id: world.organisation_href(world.organisations.get(row_id)),
    }
    links: dict[str, str] = {}
    for token in sorted(index.public):
        entity = index.entities[token]
        href = finders[entity.kind](entity.id)
        if href is not None:
            links[token] = href
    return links


def preview_index(db: Session, accessible: set[str] | None) -> dict[str, Any]:
    query = select(WaArticle).where(WaArticle.removed_at.is_(None)).order_by(WaArticle.wa_id)
    if accessible is not None:
        if not accessible:
            return {"fiches": {}}
        query = query.where(WaArticle.wa_id.in_(accessible))
    articles = db.scalars(query).all()
    taglines = dict(
        db.execute(
            select(Artefact.wa_article_id, Artefact.tagline).where(
                Artefact.wa_article_id.in_([article.wa_id for article in articles])
            )
        ).all()
    )
    fiches = {}
    for article in articles:
        kind, label = kind_of(article)
        tagline = (
            taglines.get(article.wa_id) if article.wa_id in taglines else article_tagline(article)
        )
        fiches[article.wa_id] = {"kind": kind, "type": label, "title": article.title}
        if tagline:
            fiches[article.wa_id]["excerpt"] = tagline
    return {"fiches": fiches}


def preview_payload(db: Session, accessible: set[str] | None) -> tuple[bytes, str]:
    body = json.dumps(
        preview_index(db, accessible), ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()
    return body, f'"{hashlib.sha256(body).hexdigest()[:32]}"'


@dataclass(frozen=True)
class ConflictOwner:
    label: str
    href: str


@dataclass(frozen=True)
class Conflict:
    name: str
    owners: list[ConflictOwner]


def _owner(index: LinkIndex, owner_id: str, articles: dict[str, WaArticle]) -> ConflictOwner | None:
    entity = index.entity(owner_id)
    if entity is not None:
        return ConflictOwner(f"{entity.name} ({entity.kind_label})", f"/mj/{entity.path}")
    article = articles.get(owner_id)
    return ConflictOwner(article.title, f"/mj/articles/{article.wa_id}") if article else None


def conflicts(db: Session, index: LinkIndex) -> list[Conflict]:
    current = index.matcher
    ids = {wa_id for wa_ids in current.conflicts.values() for wa_id in wa_ids}
    found = (
        {
            article.wa_id: article
            for article in db.scalars(select(WaArticle).where(WaArticle.wa_id.in_(ids)))
        }
        if ids
        else {}
    )
    return [
        Conflict(
            key,
            [owner for owner in (_owner(index, wa_id, found) for wa_id in wa_ids) if owner],
        )
        for key, wa_ids in sorted(current.conflicts.items())
    ]


@dataclass(frozen=True)
class SkippedGroup:
    label: str
    owners: list[ConflictOwner]


def skipped_names(index: LinkIndex) -> list[SkippedGroup]:
    """App names that never link by themselves, grouped by reason, for the DM's page."""
    groups: dict[str, list[ConflictOwner]] = defaultdict(list)
    for item in index.skipped:
        groups[item.reason].append(ConflictOwner(item.entity.name, f"/mj/{item.entity.path}"))
    return [
        SkippedGroup(
            label, sorted(groups[reason], key=lambda owner: text_tools.name_key(owner.label))
        )
        for reason, label in SKIP_LABELS.items()
        if groups.get(reason)
    ]


def list_aliases(db: Session) -> list[LinkAlias]:
    return list(
        db.scalars(
            select(LinkAlias)
            .join(WaArticle, WaArticle.wa_id == LinkAlias.wa_article_id)
            .order_by(func.lower(LinkAlias.alias), WaArticle.title)
        ).all()
    )


def list_exclusions(db: Session) -> list[LinkExclusion]:
    return list(db.scalars(select(LinkExclusion).order_by(func.lower(LinkExclusion.term))).all())


def _clean_term(value: str) -> str:
    term = " ".join(value.split())
    if len(name_key(term)[0]) < MIN_NAME_LENGTH or len(term) > MAX_TERM_LENGTH:
        raise LinkError("term")
    return term


def add_alias(db: Session, alias: str, article_title: str) -> LinkAlias:
    term = _clean_term(alias)
    title = article_title.strip()
    article = db.scalar(
        select(WaArticle).where(WaArticle.title == title, WaArticle.removed_at.is_(None))
    )
    if article is None:
        raise LinkError("article")
    key = name_key(term)[0]
    if key in dossier_alias_keys(db):
        raise LinkError("dossier_alias")
    existing = db.scalars(select(LinkAlias).where(LinkAlias.wa_article_id == article.wa_id))
    if key == name_key(article.title)[0] or any(name_key(row.alias)[0] == key for row in existing):
        raise LinkError("duplicate")
    row = LinkAlias(alias=term, wa_article_id=article.wa_id)
    db.add(row)
    db.commit()
    invalidate()
    return row


def add_exclusion(db: Session, value: str) -> LinkExclusion:
    term = _clean_term(value)
    key = name_key(term)[0]
    if any(name_key(row.term)[0] == key for row in list_exclusions(db)):
        raise LinkError("duplicate")
    row = LinkExclusion(term=term)
    db.add(row)
    db.commit()
    invalidate()
    return row


def delete_alias(db: Session, alias: LinkAlias) -> None:
    db.delete(alias)
    db.commit()
    invalidate()


def delete_exclusion(db: Session, exclusion: LinkExclusion) -> None:
    db.delete(exclusion)
    db.commit()
    invalidate()
