"""App-only Lore: TOML import of tales, books and artefacts (`import-lore`, migration 0046).

Content files live in `source/lore/*.toml` (git-ignored). The import is all-or-nothing and
idempotent by `key`: a story or artefact with that key is created, rewritten or left unchanged.
Rows made in the app or from a World Anvil article (`key` NULL) are never touched. Everything is
DM only by default (`gm_only = true`).
"""

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Artefact,
    LoreEntry,
    LoreGroup,
    LoreStory,
    LoreType,
    Npc,
    Organisation,
    Place,
)
from app.services.imports import ImportLine
from app.services.lore import lore as service

DOCUMENT_KEYS = frozenset({"stories", "artefacts"})
STORY_KEYS = frozenset(
    {
        "key",
        "kind",
        "title",
        "type",
        "group",
        "description",
        "start_year",
        "end_year",
        "era",
        "approximate",
        "position",
        "legend",
        "artefact",
        "gm_only",
        "related",
        "parts",
    }
)
PART_KEYS = frozenset(
    {"title", "text", "start_year", "end_year", "era", "approximate", "gm_only", "element"}
)
ARTEFACT_KEYS = frozenset(
    {"key", "name", "gm_only", "related", "sections", *service.ARTEFACT_LIMITS}
)
SECTION_KEYS = frozenset({"title", "text", "placement", "gm_only"})
RELATED_KINDS = {"place": Place, "npc": Npc, "organisation": Organisation}
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,118}[a-z0-9]$")
KINDS = (service.LEGEND, service.BOOK)
ELEMENTS = ("artefact", "lieu", "personnage", "organisation", "divinite", "evenement")


class LoreFileError(Exception):
    pass


@dataclass
class PartData:
    title: str
    text: str
    start_year: int | None
    end_year: int | None
    era: str | None
    approximate: bool
    gm_only: bool
    element: str


@dataclass
class StoryData:
    key: str
    kind: str
    title: str
    type_label: str
    group: str
    description: str
    start_year: int | None
    end_year: int | None
    era: str | None
    approximate: bool
    position: int
    legend: str
    artefact: str
    gm_only: bool
    related: list[dict[str, str]]
    parts: list[PartData]
    where: str


@dataclass
class SectionData:
    title: str
    text: str
    placement: str
    gm_only: bool


@dataclass
class ArtefactData:
    key: str
    name: str
    gm_only: bool
    values: dict[str, str]
    related: list[dict[str, str]]
    sections: list[SectionData]
    where: str


@dataclass
class LoreDocument:
    source: str
    stories: list[StoryData] = field(default_factory=list)
    artefacts: list[ArtefactData] = field(default_factory=list)


def lore_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.is_file():
            files.append(path)
    return files


def _table(value: object, where: str, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise LoreFileError(f"{where}: must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise LoreFileError(f"{where}: unknown key(s) {', '.join(unknown)}")
    return value


def _list(value: object, where: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise LoreFileError(f"{where}: must be a list")
    return value


def _text(
    data: dict[str, Any], name: str, where: str, limit: int, *, required: bool = False
) -> str:
    value = data.get(name, "")
    if not isinstance(value, str):
        raise LoreFileError(f"{where}: {name} must be text")
    value = value.strip().replace("\r\n", "\n")
    if required and not value:
        raise LoreFileError(f"{where}: {name} is required")
    if len(value) > limit:
        raise LoreFileError(f"{where}: {name} is longer than {limit} characters")
    return value


def _flag(data: dict[str, Any], name: str, where: str, default: bool) -> bool:
    value = data.get(name, default)
    if not isinstance(value, bool):
        raise LoreFileError(f"{where}: {name} must be true or false")
    return value


def _key(data: dict[str, Any], where: str) -> str:
    key = data.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise LoreFileError(f"{where}: key must be kebab-case (3 to 120 characters)")
    return key


def _dates(data: dict[str, Any], where: str) -> tuple[int | None, int | None, str | None]:
    raw = []
    for name in ("start_year", "end_year"):
        value = data.get(name)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise LoreFileError(f"{where}: {name} must be a whole number")
        raw.append("" if value is None else str(value))
    era = data.get("era", "")
    if not isinstance(era, str):
        raise LoreFileError(f"{where}: era must be text")
    try:
        return service._dates(raw[0], raw[1], era)
    except service.LoreError as exc:
        raise LoreFileError(f"{where}: bad date ({exc.code})") from exc


def _related(value: object, where: str) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for index, item in enumerate(_list(value, f"{where}.related"), start=1):
        place = f"{where}.related[{index}]"
        table = _table(item, place, frozenset(RELATED_KINDS))
        if len(table) != 1:
            raise LoreFileError(f"{place}: give exactly one of place, npc, organisation")
        ((kind, key),) = table.items()
        if not isinstance(key, str) or not key:
            raise LoreFileError(f"{place}: {kind} must be a key")
        links.append({"kind": kind, "key": key})
    return links


def _part(value: object, where: str) -> PartData:
    data = _table(value, where, PART_KEYS)
    start, end, era = _dates(data, where)
    element = data.get("element", service.DEFAULT_ELEMENT)
    if element not in ELEMENTS:
        raise LoreFileError(f"{where}: element must be one of {', '.join(ELEMENTS)}")
    return PartData(
        title=_text(data, "title", where, service.MAX_TITLE, required=True),
        text=_text(data, "text", where, service.MAX_TEXT, required=True),
        start_year=start,
        end_year=end,
        era=era,
        approximate=_flag(data, "approximate", where, False),
        gm_only=_flag(data, "gm_only", where, True),
        element=element,
    )


def _story(value: object, where: str) -> StoryData:
    data = _table(value, where, STORY_KEYS)
    key = _key(data, where)
    where = f"{where} ({key})"
    kind = data.get("kind", service.LEGEND)
    if kind not in KINDS:
        raise LoreFileError(f"{where}: kind must be legende or ouvrage")
    start, end, era = _dates(data, where)
    position = data.get("position", 0)
    if not isinstance(position, int) or isinstance(position, bool):
        raise LoreFileError(f"{where}: position must be a whole number")
    parts = [
        _part(item, f"{where}.parts[{index}]")
        for index, item in enumerate(_list(data.get("parts"), f"{where}.parts"), start=1)
    ]
    if not parts:
        raise LoreFileError(f"{where}: at least one part is required")
    legend = _text(data, "legend", where, 120)
    if legend and kind != service.BOOK:
        raise LoreFileError(f"{where}: only a book (ouvrage) can name a legend")
    type_label = _text(data, "type", where, service.MAX_LABEL)
    group = _text(data, "group", where, service.MAX_TITLE)
    if (type_label or group) and kind != service.LEGEND:
        raise LoreFileError(f"{where}: type and group are for legends only")
    return StoryData(
        key=key,
        kind=kind,
        title=_text(data, "title", where, service.MAX_TITLE, required=True),
        type_label=type_label,
        group=group,
        description=_text(data, "description", where, service.MAX_TEXT),
        start_year=start,
        end_year=end,
        era=era,
        approximate=_flag(data, "approximate", where, False),
        position=position,
        legend=legend,
        artefact=_text(data, "artefact", where, 120),
        gm_only=_flag(data, "gm_only", where, True),
        related=_related(data.get("related"), where),
        parts=parts,
        where=where,
    )


def _section(value: object, where: str) -> SectionData:
    data = _table(value, where, SECTION_KEYS)
    placement = data.get("placement", "characteristic")
    if placement not in service.FICHE_PLACEMENTS:
        raise LoreFileError(f"{where}: placement must be characteristic, physical or dm_note")
    return SectionData(
        title=_text(data, "title", where, service.MAX_TITLE, required=True),
        text=_text(data, "text", where, service.MAX_TEXT, required=True),
        placement=placement,
        gm_only=_flag(data, "gm_only", where, True),
    )


def _artefact(value: object, where: str) -> ArtefactData:
    data = _table(value, where, ARTEFACT_KEYS)
    key = _key(data, where)
    where = f"{where} ({key})"
    return ArtefactData(
        key=key,
        name=_text(data, "name", where, service.MAX_TITLE, required=True),
        gm_only=_flag(data, "gm_only", where, True),
        values={
            name: _text(data, name, where, limit) for name, limit in service.ARTEFACT_LIMITS.items()
        },
        related=_related(data.get("related"), where),
        sections=[
            _section(item, f"{where}.sections[{index}]")
            for index, item in enumerate(_list(data.get("sections"), f"{where}.sections"), start=1)
        ],
        where=where,
    )


def load_lore_file(path: Path) -> LoreDocument:
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise LoreFileError(f"{path.name}: {exc}") from exc
    data = _table(raw, path.name, DOCUMENT_KEYS)
    document = LoreDocument(source=path.name)
    for index, item in enumerate(_list(data.get("stories"), f"{path.name}: stories"), start=1):
        document.stories.append(_story(item, f"{path.name}: stories[{index}]"))
    for index, item in enumerate(_list(data.get("artefacts"), f"{path.name}: artefacts"), start=1):
        document.artefacts.append(_artefact(item, f"{path.name}: artefacts[{index}]"))
    return document


def _check(db: Session, documents: list[LoreDocument]) -> list[str]:
    errors: list[str] = []
    story_keys: dict[str, str] = {}
    artefact_keys: dict[str, str] = {}
    for document in documents:
        for story in document.stories:
            if story.key in story_keys:
                errors.append(f"{story.where}: key also used in {story_keys[story.key]}")
            story_keys[story.key] = story.where
        for artefact in document.artefacts:
            if artefact.key in artefact_keys:
                errors.append(f"{artefact.where}: key also used in {artefact_keys[artefact.key]}")
            artefact_keys[artefact.key] = artefact.where
    known_stories = set(db.scalars(select(LoreStory.key).where(LoreStory.key.is_not(None))))
    known_artefacts = set(db.scalars(select(Artefact.key).where(Artefact.key.is_not(None))))
    for document in documents:
        for story in document.stories:
            if story.legend:
                legend_kind = next(
                    (
                        other.kind
                        for doc in documents
                        for other in doc.stories
                        if other.key == story.legend
                    ),
                    None,
                )
                if legend_kind is None and story.legend in known_stories:
                    legend_kind = db.scalar(
                        select(LoreStory.kind).where(LoreStory.key == story.legend)
                    )
                if legend_kind != service.LEGEND:
                    errors.append(f"{story.where}: unknown legend « {story.legend} »")
            if story.artefact and story.artefact not in set(artefact_keys) | known_artefacts:
                errors.append(f"{story.where}: unknown artefact « {story.artefact} »")
            errors.extend(_check_related(db, story.related, story.where))
        for artefact in document.artefacts:
            errors.extend(_check_related(db, artefact.related, artefact.where))
    return errors


def _check_related(db: Session, links: list[dict[str, str]], where: str) -> list[str]:
    errors = []
    for link in links:
        model = RELATED_KINDS[link["kind"]]
        if db.scalar(select(model.id).where(model.key == link["key"])) is None:
            errors.append(f"{where}: unknown {link['kind']} « {link['key']} »")
    return errors


def _type_id(db: Session, label: str) -> int | None:
    if not label:
        return None
    row = db.scalar(select(LoreType).where(LoreType.label == label))
    if row is None:
        top = db.scalar(select(func.max(LoreType.position))) or 0
        row = LoreType(label=label, position=top + 1)
        db.add(row)
        db.flush()
    return row.id


def _group_id(db: Session, title: str) -> int | None:
    if not title:
        return None
    row = db.scalar(select(LoreGroup).where(LoreGroup.title == title))
    if row is None:
        top = db.scalar(select(func.max(LoreGroup.position))) or 0
        row = LoreGroup(title=title, position=top + 1)
        db.add(row)
        db.flush()
    return row.id


def _assign(row: object, values: dict[str, Any]) -> bool:
    changed = False
    for name, value in values.items():
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed = True
    return changed


def _sync_children(
    db: Session, existing: list[LoreEntry], wanted: list[dict[str, Any]], **owner: int
) -> bool:
    changed = False
    for position, values in enumerate(wanted):
        values = {**values, **owner, "position": position}
        if position < len(existing):
            changed |= _assign(existing[position], values)
        else:
            db.add(LoreEntry(**values))
            changed = True
    for extra in existing[len(wanted) :]:
        db.delete(extra)
        changed = True
    return changed


def _apply_artefact(db: Session, data: ArtefactData, source: str) -> tuple[Artefact, bool, bool]:
    artefact = db.scalar(select(Artefact).where(Artefact.key == data.key))
    created = artefact is None
    if artefact is None:
        artefact = Artefact(key=data.key, name=data.name)
        db.add(artefact)
    changed = _assign(
        artefact,
        {
            "name": data.name,
            "gm_only": data.gm_only,
            "source_file": source,
            "related": data.related,
            "sections": [
                {
                    "title": section.title,
                    "text": section.text,
                    "placement": section.placement,
                    "gm_only": section.gm_only,
                }
                for section in data.sections
            ],
            **data.values,
        },
    )
    db.flush()
    return artefact, created, changed


def _apply_story(
    db: Session, data: StoryData, source: str, artefact_ids: dict[str, int]
) -> tuple[LoreStory, bool, bool]:
    type_id = _type_id(db, data.type_label)
    group_id = _group_id(db, data.group)
    story = db.scalar(select(LoreStory).where(LoreStory.key == data.key))
    created = story is None
    if story is None:
        story = LoreStory(key=data.key, kind=data.kind, title=data.title)
        db.add(story)
    changed = _assign(
        story,
        {
            "kind": data.kind,
            "title": data.title,
            "description": data.description,
            "type_id": type_id,
            "group_id": group_id,
            "position": data.position,
            "start_year": data.start_year,
            "end_year": data.end_year,
            "era": data.era,
            "approximate": data.approximate,
            "artefact_id": artefact_ids.get(data.artefact) if data.artefact else None,
            "gm_only": data.gm_only,
            "source_file": source,
            "related": data.related,
        },
    )
    db.flush()
    existing = list(
        db.scalars(
            select(LoreEntry)
            .where(LoreEntry.story_id == story.id)
            .order_by(LoreEntry.position, LoreEntry.id)
        ).all()
    )
    wanted = [
        {
            "title": part.title,
            "text": part.text,
            "start_year": part.start_year,
            "end_year": part.end_year,
            "era": part.era,
            "approximate": part.approximate,
            "gm_only": part.gm_only,
            "element_type": part.element,
            "placement": "part",
            "wa_article_id": None,
            "source_article_id": None,
            "source_section": None,
            "timeline_event_id": None,
        }
        for part in data.parts
    ]
    changed |= _sync_children(db, existing, wanted, story_id=story.id)
    return story, created, changed


def _status(created: bool, changed: bool) -> str:
    if created:
        return "created"
    return "updated" if changed else "unchanged"


def import_lore(
    db: Session, documents: list[LoreDocument], *, dry_run: bool = False
) -> list[ImportLine]:
    errors = _check(db, documents)
    if errors:
        raise LoreFileError("\n".join(errors))
    lines: list[ImportLine] = []
    artefact_ids = {
        artefact.key: artefact.id
        for artefact in db.scalars(select(Artefact).where(Artefact.key.is_not(None)))
        if artefact.key is not None
    }
    try:
        for document in documents:
            for data in document.artefacts:
                artefact, created, changed = _apply_artefact(db, data, document.source)
                artefact_ids[data.key] = artefact.id
                lines.append(
                    ImportLine(_status(created, changed), f"artifact {data.key}", data.name)
                )
        stories: dict[str, tuple[LoreStory, bool, bool]] = {}
        for document in documents:
            for data in document.stories:
                stories[data.key] = _apply_story(db, data, document.source, artefact_ids)
        for document in documents:
            for data in document.stories:
                story, created, changed = stories[data.key]
                legend_id = None
                if data.legend:
                    legend = stories.get(data.legend, (None,))[0] or db.scalar(
                        select(LoreStory).where(LoreStory.key == data.legend)
                    )
                    legend_id = legend.id if legend else None
                if story.legend_id != legend_id:
                    story.legend_id = legend_id
                    changed = True
                lines.append(
                    ImportLine(_status(created, changed), f"{data.kind} {data.key}", data.title)
                )
        db.flush()
    except Exception:
        db.rollback()
        raise
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines
