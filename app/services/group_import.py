"""People groups: TOML import (`import-groups`, tables of migration 0048).

Content lives in `source/people/groups.toml` (git-ignored). A group gathers people of the
Characters section under one heading of the DM's « People by Connection » menu: an arc of the
campaign, a place, a backstory, an organisation, a city or realm, a period of history.

The import is all-or-nothing and idempotent by `key` (created / updated / unchanged): every
problem of the whole run (unknown key, unknown person, place, organisation, character or session)
is reported in ONE error and nothing is written. A group whose `source_file` is one of the files
of the run but whose key is no longer in that file is deleted (the file is the truth for its own
groups); groups of other files are never touched. Everything is DM only (`visibility = "mj"`).
"""

import re
import tomllib
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    PERSON_GROUP_KINDS,
    ArticleCategory,
    Character,
    Npc,
    Organisation,
    PersonGroup,
    PersonGroupMember,
    Place,
    SessionRecap,
    WaArticle,
)
from app.services.imports import ImportLine

DOCUMENT_KEYS = frozenset({"groups"})
GROUP_KEYS = frozenset(
    {
        "key",
        "previous_keys",
        "name",
        "kind",
        "description",
        "position",
        "place",
        "organisation_key",
        "organisation",
        "character",
        "session",
        "derive",
        "relation_categories",
        "members",
        "exclude",
        "visibility",
    }
)
MEMBER_KEYS = frozenset({"npc", "article", "article_id", "note"})
EXCLUDE_KEYS = frozenset({"npc", "article", "article_id"})
SOURCE_KEYS = ("place", "organisation_key", "organisation", "character", "session")
VISIBILITIES = ("mj", "joueurs")
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,78}[a-z0-9]$")
CATEGORY_RE = re.compile(r"^[^\n]{1,40}$")
MAX_NAME = 200
MAX_NOTE = 200
MAX_DESCRIPTION = 4000
CHARACTER_CATEGORY = "character"


class GroupFileError(Exception):
    pass


@dataclass(frozen=True)
class PersonRef:
    """A person named in a file: an app NPC key, a WA title or a WA id (exactly one)."""

    npc: str = ""
    article: str = ""
    article_id: str = ""
    note: str = ""

    @property
    def label(self) -> str:
        if self.npc:
            return f"npc « {self.npc} »"
        if self.article:
            return f"article « {self.article} »"
        return f"article_id « {self.article_id} »"


@dataclass
class GroupData:
    key: str
    previous_keys: list[str]
    name: str
    kind: str
    description: str
    position: int
    source: tuple[str, Any] | None
    derive: bool
    relation_categories: list[str]
    members: list[PersonRef]
    exclude: list[PersonRef]
    visibility: str
    where: str


@dataclass
class GroupDocument:
    source: str
    groups: list[GroupData] = field(default_factory=list)


def group_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.is_file():
            files.append(path)
    return files


def _table(value: object, where: str, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GroupFileError(f"{where}: must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise GroupFileError(f"{where}: unknown key(s) {', '.join(unknown)}")
    return value


def _list(value: object, where: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise GroupFileError(f"{where}: must be a list")
    return value


def _text(
    data: dict[str, Any], name: str, where: str, limit: int, *, required: bool = False
) -> str:
    value = data.get(name, "")
    if not isinstance(value, str):
        raise GroupFileError(f"{where}: {name} must be text")
    value = value.strip().replace("\r\n", "\n")
    if required and not value:
        raise GroupFileError(f"{where}: {name} is required")
    if len(value) > limit:
        raise GroupFileError(f"{where}: {name} is longer than {limit} characters")
    return value


def _whole(data: dict[str, Any], name: str, where: str, default: int | None) -> int | None:
    value = data.get(name, default)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise GroupFileError(f"{where}: {name} must be a whole number")
    return value


def _person(value: object, where: str, allowed: frozenset[str]) -> PersonRef:
    data = _table(value, where, allowed)
    targets = [name for name in ("npc", "article", "article_id") if name in data]
    if len(targets) != 1:
        raise GroupFileError(f"{where}: give exactly one of npc, article, article_id")
    values = {name: _text(data, name, where, 200, required=True) for name in targets}
    return PersonRef(
        npc=values.get("npc", ""),
        article=values.get("article", ""),
        article_id=values.get("article_id", "").lower(),
        note=_text(data, "note", where, MAX_NOTE),
    )


def _source(data: dict[str, Any], where: str) -> tuple[str, Any] | None:
    given = [name for name in SOURCE_KEYS if name in data]
    if len(given) > 1:
        raise GroupFileError(f"{where}: give at most one of {', '.join(SOURCE_KEYS)}")
    if not given:
        return None
    name = given[0]
    if name == "session":
        number = _whole(data, "session", where, None)
        if number is None or number <= 0:
            raise GroupFileError(f"{where}: session must be a session number above 0")
        return name, number
    return name, _text(data, name, where, 200, required=True)


def _group(value: object, where: str) -> GroupData:
    data = _table(value, where, GROUP_KEYS)
    key = data.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise GroupFileError(f"{where}: key must be kebab-case (3 to 80 characters)")
    where = f"{where} ({key})"
    previous = _list(data.get("previous_keys"), f"{where}.previous_keys")
    if not all(isinstance(item, str) and KEY_RE.match(item) for item in previous):
        raise GroupFileError(f"{where}: previous_keys must be kebab-case keys")
    kind = data.get("kind")
    if kind not in PERSON_GROUP_KINDS:
        raise GroupFileError(f"{where}: kind must be one of {', '.join(PERSON_GROUP_KINDS)}")
    visibility = data.get("visibility", "mj")
    if visibility not in VISIBILITIES:
        raise GroupFileError(f"{where}: visibility must be mj or joueurs")
    derive = data.get("derive", False)
    if not isinstance(derive, bool):
        raise GroupFileError(f"{where}: derive must be true or false")
    source = _source(data, where)
    if derive and source is None:
        raise GroupFileError(
            f"{where}: derive needs a source (place, organisation_key, organisation, "
            "character or session)"
        )
    categories = _list(data.get("relation_categories"), f"{where}.relation_categories")
    if not all(isinstance(item, str) and CATEGORY_RE.match(item.strip()) for item in categories):
        raise GroupFileError(f"{where}: relation_categories must be short texts")
    if categories and (source is None or source[0] != "character"):
        raise GroupFileError(f"{where}: relation_categories needs a character")
    members = [
        _person(item, f"{where}.members[{index}]", MEMBER_KEYS)
        for index, item in enumerate(_list(data.get("members"), f"{where}.members"), start=1)
    ]
    exclude = [
        _person(item, f"{where}.exclude[{index}]", EXCLUDE_KEYS)
        for index, item in enumerate(_list(data.get("exclude"), f"{where}.exclude"), start=1)
    ]
    if not members and not derive:
        raise GroupFileError(f"{where}: give members, or a source with derive = true")
    return GroupData(
        key=key,
        previous_keys=list(previous),
        name=_text(data, "name", where, MAX_NAME, required=True),
        kind=kind,
        description=_text(data, "description", where, MAX_DESCRIPTION),
        position=_whole(data, "position", where, 0) or 0,
        source=source,
        derive=derive,
        relation_categories=[item.strip() for item in categories],
        members=members,
        exclude=exclude,
        visibility=visibility,
        where=where,
    )


def load_group_file(path: Path) -> GroupDocument:
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise GroupFileError(f"{path.name}: {exc}") from exc
    data = _table(raw, path.name, DOCUMENT_KEYS)
    document = GroupDocument(source=path.name)
    for index, item in enumerate(_list(data.get("groups"), f"{path.name}: groups"), start=1):
        document.groups.append(_group(item, f"{path.name}: groups[{index}]"))
    return document


def _normalize(title: str) -> str:
    return unicodedata.normalize("NFC", title).strip().casefold()


class _Index:
    """Everything a run resolves against, loaded once."""

    def __init__(self, db: Session) -> None:
        self.npcs = {row.key: row for row in db.scalars(select(Npc))}
        self.npc_of_article = {
            row.wa_article_id: row for row in self.npcs.values() if row.wa_article_id
        }
        articles = list(db.scalars(select(WaArticle).where(WaArticle.removed_at.is_(None))))
        self.articles = {row.wa_id: row for row in articles}
        self.by_title: dict[str, list[WaArticle]] = {}
        for row in articles:
            self.by_title.setdefault(_normalize(row.title), []).append(row)
        self.places = {row.key: row for row in db.scalars(select(Place))}
        self.organisations = {row.key: row for row in db.scalars(select(Organisation))}
        characters = list(db.scalars(select(Character)))
        self.characters = {_normalize(row.name): row for row in characters}
        self.recaps = set(db.scalars(select(SessionRecap.number)))
        self.player_articles = {row.main_article_id for row in characters if row.main_article_id}
        self.player_articles |= set(
            db.scalars(
                select(ArticleCategory.wa_id).where(ArticleCategory.category == CHARACTER_CATEGORY)
            )
        )

    def article(self, title: str) -> tuple[WaArticle | None, str]:
        matches = self.by_title.get(_normalize(title), [])
        if len(matches) > 1:
            return None, f"several articles are titled « {title} »"
        if not matches:
            return None, f"unknown article « {title} »"
        return matches[0], ""

    def person(self, ref: PersonRef) -> tuple[tuple[str, Any] | None, str]:
        """(("npc", Npc) | ("article", WaArticle)), or an error text."""
        if ref.npc:
            npc = self.npcs.get(ref.npc)
            return (("npc", npc), "") if npc else (None, f"unknown {ref.label}")
        if ref.article:
            article, error = self.article(ref.article)
        else:
            article = self.articles.get(ref.article_id)
            error = "" if article else f"unknown {ref.label}"
        if article is None:
            return None, error
        if article.wa_id in self.player_articles:
            return None, f"{ref.label} is a player character: player characters are never members"
        return ("article", article), ""


def identity(kind: str, row: Npc | WaArticle, npc_of_article: dict[str, Npc]) -> tuple[str, Any]:
    """One person, whatever the spelling: a WA person with an NPC sheet is that NPC."""
    if kind == "npc":
        return ("npc", row.id)
    npc = npc_of_article.get(row.wa_id)
    return ("npc", npc.id) if npc is not None else ("wa", row.wa_id)


def _check(db: Session, documents: list[GroupDocument], index: _Index) -> list[str]:
    errors: list[str] = []
    seen: dict[str, str] = {}
    for document in documents:
        for group in document.groups:
            for key in (group.key, *group.previous_keys):
                if key in seen:
                    errors.append(f"{group.where}: key « {key} » also used in {seen[key]}")
                seen[key] = group.where
    for document in documents:
        for group in document.groups:
            errors.extend(_check_group(group, index))
    return errors


def _check_group(group: GroupData, index: _Index) -> list[str]:
    errors = []
    if group.source is not None:
        name, value = group.source
        if name == "place" and value not in index.places:
            errors.append(f"{group.where}: unknown place « {value} »")
        elif name == "organisation_key" and value not in index.organisations:
            errors.append(f"{group.where}: unknown organisation « {value} »")
        elif name == "organisation":
            article, error = index.article(value)
            if article is None:
                errors.append(f"{group.where}: {error}")
        elif name == "character" and _normalize(value) not in index.characters:
            errors.append(f"{group.where}: unknown character « {value} »")
        elif name == "session" and value not in index.recaps:
            errors.append(f"{group.where}: no Session Recap number {value}")
    identities: dict[tuple[str, Any], str] = {}
    for label, refs in (("members", group.members), ("exclude", group.exclude)):
        for ref in refs:
            found, error = index.person(ref)
            if found is None:
                errors.append(f"{group.where}: {label}: {error}")
                continue
            who = identity(*found, index.npc_of_article)
            if who in identities:
                errors.append(
                    f"{group.where}: {label}: {ref.label} is the same person as "
                    f"{identities[who]} (listed twice)"
                )
            identities[who] = ref.label
    return errors


def _source_values(group: GroupData, index: _Index) -> dict[str, Any]:
    values: dict[str, Any] = {
        "place_id": None,
        "organisation_id": None,
        "wa_organisation_id": None,
        "character_id": None,
        "session_number": None,
    }
    if group.source is None:
        return values
    name, value = group.source
    if name == "place":
        values["place_id"] = index.places[value].id
    elif name == "organisation_key":
        values["organisation_id"] = index.organisations[value].id
    elif name == "organisation":
        values["wa_organisation_id"] = index.article(value)[0].wa_id  # type: ignore[union-attr]
    elif name == "character":
        values["character_id"] = index.characters[_normalize(value)].id
    else:
        values["session_number"] = value
    return values


def _wanted_members(group: GroupData, index: _Index) -> list[dict[str, Any]]:
    rows = []
    for excluded, refs in ((False, group.members), (True, group.exclude)):
        for ref in refs:
            kind, row = index.person(ref)[0]  # type: ignore[misc]
            rows.append(
                {
                    "npc_id": row.id if kind == "npc" else None,
                    "wa_article_id": row.wa_id if kind == "article" else None,
                    "note": "" if excluded else ref.note,
                    "excluded": excluded,
                }
            )
    return [{**row, "position": position} for position, row in enumerate(rows)]


def _assign(row: object, values: dict[str, Any]) -> bool:
    changed = False
    for name, value in values.items():
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed = True
    return changed


def _sync_members(db: Session, group: PersonGroup, wanted: list[dict[str, Any]]) -> bool:
    current = [
        {
            "npc_id": member.npc_id,
            "wa_article_id": member.wa_article_id,
            "note": member.note,
            "excluded": member.excluded,
            "position": member.position,
        }
        for member in group.members
    ]
    if current == wanted:
        return False
    # Rewritten whole: the unique (group, person) constraints forbid moving rows in place.
    for member in list(group.members):
        group.members.remove(member)
    db.flush()
    for values in wanted:
        group.members.append(PersonGroupMember(**values))
    return True


def _status(created: bool, changed: bool) -> str:
    if created:
        return "created"
    return "updated" if changed else "unchanged"


def import_groups(
    db: Session, documents: list[GroupDocument], *, dry_run: bool = False
) -> list[ImportLine]:
    index = _Index(db)
    errors = _check(db, documents, index)
    if errors:
        raise GroupFileError("\n".join(errors))
    lines: list[ImportLine] = []
    existing = {
        row.key: row
        for row in db.scalars(select(PersonGroup).options(selectinload(PersonGroup.members)))
    }
    try:
        kept: set[str] = set()
        for document in documents:
            for data in document.groups:
                group = existing.get(data.key) or next(
                    (existing[key] for key in data.previous_keys if key in existing), None
                )
                created = group is None
                if group is None:
                    group = PersonGroup(key=data.key, name=data.name, kind=data.kind)
                    db.add(group)
                changed = _assign(
                    group,
                    {
                        "key": data.key,
                        "name": data.name,
                        "kind": data.kind,
                        "description": data.description,
                        "position": data.position,
                        "derive": data.derive,
                        "relation_categories": data.relation_categories,
                        "visibility": data.visibility,
                        "source_file": document.source,
                        **_source_values(data, index),
                    },
                )
                db.flush()
                changed |= _sync_members(db, group, _wanted_members(data, index))
                kept.add(data.key)
                lines.append(ImportLine(_status(created, changed), f"group {data.key}", data.name))
        sources = {document.source for document in documents}
        for row in existing.values():
            if row.source_file in sources and row.key not in kept:
                db.delete(row)
                lines.append(ImportLine("deleted", f"group {row.key}", row.name))
        db.flush()
    except Exception:
        db.rollback()
        raise
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines
