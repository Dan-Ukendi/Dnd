"""Turn the places named as plain text (recap moments, dossier events, timeline events) into links.

One `PlaceResolver` per page: it loads the place index once and answers every row from memory.
Visibility is the one of the fiche routes (`_World.place_reachable` / `place_href`): a place the
viewer cannot reach stays plain text, never a link. Nothing here needs a World Anvil article.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Organisation, Place, User, WaArticle
from app.services.access import accessible_article_ids
from app.services.characters import characters_of
from app.services.structures import Viewer, _World
from app.worldanvil.bbcode import RenderContext

LEADING_ARTICLE_RE = re.compile(r"^(?:le|la|les|l|un|une) ")
SEPARATOR_RE = re.compile(r"\s*[·|]\s*")
GLOSS_RE = re.compile(r"\s*\([^()]*\)\s*$")  # « Khara Suld (La Lance Noire) »: trailing gloss


@dataclass(frozen=True)
class PlaceLink:
    label: str
    href: str | None = None


def fold(text: str) -> str:
    """Lower case, no accents, punctuation as spaces."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", stripped.casefold()).strip()


def name_key(text: str) -> str:
    return LEADING_ARTICLE_RE.sub("", fold(text))


def viewer_for(db: Session, user: User) -> Viewer:
    """The same viewer the fiche routes build for this user."""
    if user.is_dm:
        return Viewer(dm=True)
    return Viewer(
        dm=False,
        accessible=frozenset(accessible_article_ids(db, user)),
        linked_npcs=frozenset(
            relation.npc_id
            for character in characters_of(db, user)
            for relation in character.relations
            if relation.npc_id is not None
        ),
    )


class PlaceResolver:
    def __init__(self, db: Session, viewer: Viewer, world: _World | None = None) -> None:
        self.db = db
        self.viewer = viewer
        self.world = world or _World(db, viewer, cast("RenderContext", None))
        self.by_name: dict[str, list[Place]] = {}
        # Names without their trailing gloss, a fallback when no full name matches.
        self.by_short_name: dict[str, list[Place]] = {}
        self.by_article: dict[str, Place] = {}
        self.orgs_by_name: dict[str, list[Organisation]] = {}
        for organisation in self.world.organisations.values():
            self.orgs_by_name.setdefault(name_key(organisation.name), []).append(organisation)
        self._titles: dict[str, WaArticle | None] = {}
        for place in self.world.places.values():
            self.by_name.setdefault(name_key(place.name), []).append(place)
            short = name_key(GLOSS_RE.sub("", place.name))
            if short and short != name_key(place.name):
                self.by_short_name.setdefault(short, []).append(place)
            if place.wa_article_id:
                self.by_article[place.wa_article_id] = place

    @classmethod
    def for_user(cls, db: Session, user: User) -> PlaceResolver:
        return cls(db, viewer_for(db, user))

    def _ancestor_keys(self, place: Place) -> set[str]:
        keys: set[str] = set()
        current = self.world.places.get(place.parent_id) if place.parent_id else None
        while current is not None and name_key(current.name) not in keys:
            keys.add(name_key(current.name))
            current = self.world.places.get(current.parent_id) if current.parent_id else None
        return keys

    def _by_name(self, name: str, parent: str | None) -> Place | None:
        wanted = name_key(name)
        found = self.by_name.get(wanted) or self.by_short_name.get(wanted)
        parent_key = name_key(parent) if parent else ""
        if not found:
            parts = [part for part in SEPARATOR_RE.split(name.strip()) if part]
            if len(parts) < 2:
                return None
            wanted, parent_key = name_key(parts[0]), name_key(parts[1])
            found = self.by_name.get(wanted)
            if not found:
                return None
        if len(found) > 1:
            if not parent_key:
                return None
            found = [place for place in found if parent_key in self._ancestor_keys(place)]
        return found[0] if len(found) == 1 else None

    def place(self, place: Place | None) -> str | None:
        return self.world.place_href(place)

    def resolve(
        self,
        name: str | None = None,
        place_id: int | None = None,
        article_id: str | None = None,
        *,
        parent: str | None = None,
    ) -> PlaceLink:
        """The link for a place given by id, by name (optionally with a parent) or, as a legacy
        fallback, by World Anvil article. `href` is None when nothing resolves or the viewer
        cannot reach the place."""
        label = (name or "").strip()
        found = self.world.places.get(place_id) if place_id else None
        if found is None and label:
            found = self._by_name(label, parent)
        if found is None and article_id:
            found = self.by_article.get(article_id)
            if found is None:
                article = self.db.scalar(select(WaArticle).where(WaArticle.wa_id == article_id))
                label = label or (article.title if article else "")
                return PlaceLink(label, self.viewer.href(article))
        if found is None:
            return self._elsewhere(label)
        return PlaceLink(label or found.name, self.world.place_href(found))

    def organisation(self, name: str | None = None, article_id: str | None = None) -> PlaceLink:
        """The link of an organisation named as text: the app organisation of that exact name,
        else the one carrying that WA article, else the WA article itself (legacy fallback)."""
        label = (name or "").strip()
        found = None
        if label:
            rows = self.orgs_by_name.get(name_key(label), [])
            found = rows[0] if len(rows) == 1 else None
        if found is None and article_id:
            found = next(
                (
                    row
                    for row in self.world.organisations.values()
                    if row.wa_article_id == article_id
                ),
                None,
            )
        if found is not None:
            return PlaceLink(label or found.name, self.world.organisation_href(found))
        if article_id:
            article = self.db.scalar(select(WaArticle).where(WaArticle.wa_id == article_id))
            return PlaceLink(label or (article.title if article else ""), self.viewer.href(article))
        return PlaceLink(label, self._article_href(label))

    def _article_href(self, label: str) -> str | None:
        """Legacy: a World Anvil article whose title is exactly that text."""
        if not label:
            return None
        key = name_key(label)
        if key not in self._titles:
            self._titles[key] = next(
                (
                    row
                    for row in self.db.scalars(
                        select(WaArticle).where(
                            WaArticle.title == label, WaArticle.removed_at.is_(None)
                        )
                    )
                ),
                None,
            )
        return self.viewer.href(self._titles[key])

    def _elsewhere(self, label: str) -> PlaceLink:
        """No place of that name: an organisation, then a WA article of that exact title."""
        if not label:
            return PlaceLink(label)
        link = self.organisation(label)
        return PlaceLink(label, link.href)
