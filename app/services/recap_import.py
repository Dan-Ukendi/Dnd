"""Session Recaps: TOML import of `source/sessions/*.toml` (`python -m app.cli import-sessions`).

All-or-nothing: every unknown key, character, NPC, place or World Anvil title of the run is
listed in ONE error and nothing is written. Idempotent by session `number` (created / updated /
unchanged). Keeps what the DM does in the app: `visibility`, the moment images (they follow
their position) and a recap edited in the app (`edited_at` set) is skipped unless `--replace`.
New recaps are hidden from the players (`mj`).
"""

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Character,
    Npc,
    Place,
    RecapLine,
    RecapMoment,
    RecapMomentPerson,
    RecapParticipant,
    SessionRecap,
)
from app.services.imports import ImportLine
from app.services.media import find_article

DOCUMENT_KEYS = frozenset(
    {
        "number",
        "title",
        "report",
        "places",
        "summary",
        "gm_notes",
        "participants",
        "moments",
        "loot",
        "threads",
        "encounters",
    }
)
PARTICIPANT_KEYS = frozenset({"character", "label"})
MOMENT_KEYS = frozenset({"title", "place", "place_key", "text", "gm_note", "people"})
PERSON_KEYS = frozenset({"character", "npc", "article", "name", "label"})
LINE_KEYS = frozenset({"text", "gm_only", "resolved", "resolved_note"})
LINE_TABLES = {"loot": "loot", "threads": "thread", "encounters": "encounter"}
LINE_ORDER = {"loot": 0, "thread": 1, "encounter": 2}
TITLE_LIMIT = 200
LABEL_LIMIT = 100


class SessionFileError(Exception):
    pass


@dataclass
class PersonData:
    label: str
    character: str = ""
    npc: str = ""
    article: str = ""


@dataclass
class MomentData:
    title: str
    place: str
    place_key: str
    text: str
    gm_note: str
    people: list[PersonData]


@dataclass
class LineData:
    kind: str
    text: str
    gm_only: bool
    resolved: bool
    resolved_note: str


@dataclass
class SessionDocument:
    source: str
    number: int
    title: str
    report: str
    places: str
    summary: str
    gm_notes: str
    participants: list[tuple[str, str]] = field(default_factory=list)  # (character, label)
    moments: list[MomentData] = field(default_factory=list)
    lines: list[LineData] = field(default_factory=list)


def session_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.suffix == ".toml" and path.is_file():
            files.append(path)
    return files


def _check_keys(table: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise SessionFileError(f"{where}: unknown key(s) {', '.join(unknown)}")


def _text(table: dict[str, Any], key: str, where: str, limit: int | None = None) -> str:
    value = table.get(key, "")
    if not isinstance(value, str):
        raise SessionFileError(f"{where}: '{key}' must be text")
    value = value.strip()
    if limit is not None and len(value) > limit:
        raise SessionFileError(f"{where}: '{key}' is longer than {limit} characters")
    return value


def _bool(table: dict[str, Any], key: str, where: str) -> bool:
    value = table.get(key, False)
    if not isinstance(value, bool):
        raise SessionFileError(f"{where}: '{key}' must be true or false")
    return value


def _tables(data: dict[str, Any], key: str, where: str) -> list[dict[str, Any]]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise SessionFileError(f"{where}: '{key}' must be a list of tables")
    return value


def load_session_file(path: Path) -> SessionDocument:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SessionFileError(f"{path.name}: {exc}") from exc
    where = path.name
    _check_keys(data, DOCUMENT_KEYS, where)
    number = data.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise SessionFileError(f"{where}: 'number' must be a whole number >= 1")
    document = SessionDocument(
        source=path.name,
        number=number,
        title=_text(data, "title", where, TITLE_LIMIT),
        report=_text(data, "report", where),
        places=_text(data, "places", where),
        summary=_text(data, "summary", where),
        gm_notes=_text(data, "gm_notes", where),
    )
    for index, entry in enumerate(_tables(data, "participants", where), start=1):
        spot = f"{where} participant {index}"
        _check_keys(entry, PARTICIPANT_KEYS, spot)
        character = _text(entry, "character", spot)
        if not character:
            raise SessionFileError(f"{spot}: 'character' is required")
        document.participants.append((character, _text(entry, "label", spot, LABEL_LIMIT)))
    for index, entry in enumerate(_tables(data, "moments", where), start=1):
        spot = f"{where} moment {index}"
        _check_keys(entry, MOMENT_KEYS, spot)
        title = _text(entry, "title", spot, TITLE_LIMIT)
        if not title:
            raise SessionFileError(f"{spot}: 'title' is required")
        people = []
        for number_, person in enumerate(_tables(entry, "people", spot), start=1):
            who = f"{spot} person {number_}"
            _check_keys(person, PERSON_KEYS, who)
            targets = [key for key in ("character", "npc", "article", "name") if person.get(key)]
            if len(targets) != 1:
                raise SessionFileError(f"{who}: give exactly one of character, npc, article, name")
            label = _text(person, "label", who, LABEL_LIMIT)
            name = _text(person, "name", who, LABEL_LIMIT)
            people.append(
                PersonData(
                    label=label or name,
                    character=_text(person, "character", who),
                    npc=_text(person, "npc", who),
                    article=_text(person, "article", who),
                )
            )
        document.moments.append(
            MomentData(
                title=title,
                place=_text(entry, "place", spot, TITLE_LIMIT),
                place_key=_text(entry, "place_key", spot),
                text=_text(entry, "text", spot),
                gm_note=_text(entry, "gm_note", spot),
                people=people,
            )
        )
    for table, kind in LINE_TABLES.items():
        for index, entry in enumerate(_tables(data, table, where), start=1):
            spot = f"{where} {table} {index}"
            _check_keys(entry, LINE_KEYS, spot)
            text = _text(entry, "text", spot)
            if not text:
                raise SessionFileError(f"{spot}: 'text' is required")
            resolved = _bool(entry, "resolved", spot)
            if resolved and kind != "thread":
                raise SessionFileError(f"{spot}: only an open thread can be resolved")
            document.lines.append(
                LineData(
                    kind=kind,
                    text=text,
                    gm_only=_bool(entry, "gm_only", spot),
                    resolved=resolved,
                    resolved_note=_text(entry, "resolved_note", spot, LABEL_LIMIT),
                )
            )
    return document


class _Resolver:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.problems: list[str] = []
        self.characters: dict[str, int | None] = {}
        self.npcs: dict[str, int | None] = {}
        self.places: dict[str, int | None] = {}
        self.articles: dict[str, str | None] = {}

    def character(self, name: str, where: str) -> int | None:
        key = name.casefold()
        if key not in self.characters:
            self.characters[key] = self.db.scalar(
                select(Character.id).where(func.lower(Character.name) == name.lower())
            )
        if self.characters[key] is None:
            self.problems.append(f'{where}: character "{name}" not found')
        return self.characters[key]

    def npc(self, key: str, where: str) -> int | None:
        if key not in self.npcs:
            self.npcs[key] = self.db.scalar(select(Npc.id).where(Npc.key == key))
        if self.npcs[key] is None:
            self.problems.append(f'{where}: NPC "{key}" not found')
        return self.npcs[key]

    def place(self, key: str, where: str) -> int | None:
        if key not in self.places:
            self.places[key] = self.db.scalar(select(Place.id).where(Place.key == key))
        if self.places[key] is None:
            self.problems.append(f'{where}: place "{key}" not found')
        return self.places[key]

    def article(self, title: str, where: str) -> str | None:
        if title not in self.articles:
            try:
                self.articles[title] = find_article(self.db, title=title).wa_id
            except LookupError:
                self.articles[title] = None
        if self.articles[title] is None:
            self.problems.append(f'{where}: article "{title}" not found')
        return self.articles[title]


def _wanted(document: SessionDocument, resolver: _Resolver) -> dict[str, Any]:
    """The state the file asks for, as plain values (compared to the database for « unchanged »)."""
    where = document.source
    state: dict[str, Any] = {
        "title": document.title,
        "summary": document.summary,
        "places": document.places,
        "gm_notes": document.gm_notes,
        "wa_article_id": resolver.article(document.report, where) if document.report else None,
        "participants": [
            (resolver.character(name, f"{where} participant"), label)
            for name, label in document.participants
        ],
        "moments": [],
        "lines": [
            (line.kind, line.text, line.gm_only, line.resolved, line.resolved_note)
            for line in document.lines
        ],
    }
    for index, moment in enumerate(document.moments, start=1):
        spot = f"{where} moment {index}"
        people = []
        for person in moment.people:
            people.append(
                (
                    person.label,
                    resolver.character(person.character, spot) if person.character else None,
                    resolver.npc(person.npc, spot) if person.npc else None,
                    resolver.article(person.article, spot) if person.article else None,
                )
            )
        state["moments"].append(
            (
                moment.title,
                moment.place,
                resolver.place(moment.place_key, spot) if moment.place_key else None,
                moment.text,
                moment.gm_note,
                people,
            )
        )
    return state


def _current(recap: SessionRecap) -> dict[str, Any]:
    return {
        "title": recap.title,
        "summary": recap.summary,
        "places": recap.places,
        "gm_notes": recap.gm_notes,
        "wa_article_id": recap.wa_article_id,
        "participants": [(row.character_id, row.label) for row in recap.participants],
        "moments": [
            (
                moment.title,
                moment.place_name,
                moment.place_id,
                moment.text,
                moment.gm_note,
                [
                    (row.label, row.character_id, row.npc_id, row.wa_article_id)
                    for row in moment.people
                ],
            )
            for moment in recap.moments
        ],
        "lines": [
            (line.kind, line.text, line.gm_only, line.resolved, line.resolved_note)
            for line in sorted(
                recap.lines, key=lambda row: (LINE_ORDER[row.kind], row.position, row.id)
            )
        ],
    }


def _sorted_lines(lines: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return sorted(lines, key=lambda line: LINE_ORDER[line[0]])


def _apply(db: Session, recap: SessionRecap, state: dict[str, Any], source: str) -> None:
    recap.title = state["title"]
    recap.summary = state["summary"]
    recap.places = state["places"]
    recap.gm_notes = state["gm_notes"]
    recap.wa_article_id = state["wa_article_id"]
    recap.source_file = source
    recap.edited_at = None
    recap.participants = [
        RecapParticipant(position=index, character_id=character_id, label=label)
        for index, (character_id, label) in enumerate(state["participants"], start=1)
    ]
    moments = list(recap.moments)
    for index, (title, place, place_id, text, gm_note, people) in enumerate(
        state["moments"], start=1
    ):
        if index <= len(moments):
            moment = moments[index - 1]
        else:
            moment = RecapMoment()
            recap.moments.append(moment)
        moment.position = index
        moment.title = title
        moment.place_name = place
        moment.place_id = place_id
        moment.text = text
        moment.gm_note = gm_note
        moment.people = [
            RecapMomentPerson(
                position=number,
                label=label,
                character_id=character_id,
                npc_id=npc_id,
                wa_article_id=article_id,
            )
            for number, (label, character_id, npc_id, article_id) in enumerate(people, start=1)
        ]
    for extra in moments[len(state["moments"]) :]:
        recap.moments.remove(extra)
    positions: dict[str, int] = {}
    recap.lines = []
    for kind, text, gm_only, resolved, note in state["lines"]:
        positions[kind] = positions.get(kind, 0) + 1
        recap.lines.append(
            RecapLine(
                kind=kind,
                position=positions[kind],
                text=text,
                gm_only=gm_only,
                resolved=resolved,
                resolved_note=note,
            )
        )
    db.flush()


def import_sessions(
    db: Session, documents: list[SessionDocument], *, dry_run: bool = False, replace: bool = False
) -> list[ImportLine]:
    numbers = [document.number for document in documents]
    duplicates = sorted({number for number in numbers if numbers.count(number) > 1})
    if duplicates:
        raise SessionFileError(
            "the same session number is in several files: "
            + ", ".join(str(number) for number in duplicates)
        )
    resolver = _Resolver(db)
    states = [(document, _wanted(document, resolver)) for document in documents]
    if resolver.problems:
        raise SessionFileError("; ".join(dict.fromkeys(resolver.problems)))
    report: list[ImportLine] = []
    try:
        for document, state in states:
            label = f"session {document.number}"
            recap = db.scalar(select(SessionRecap).where(SessionRecap.number == document.number))
            if recap is None:
                recap = SessionRecap(number=document.number, visibility="mj")
                db.add(recap)
                _apply(db, recap, state, document.source)
                report.append(ImportLine("created", label, f"({len(document.moments)} scenes)"))
                continue
            wanted = {**state, "lines": _sorted_lines(state["lines"])}
            if _current(recap) == wanted and recap.edited_at is None:
                report.append(ImportLine("unchanged", label, ""))
                continue
            if recap.edited_at is not None and not replace:
                report.append(
                    ImportLine(
                        "skipped",
                        label,
                        "edited in the app: kept (use --replace to overwrite it with the file)",
                    )
                )
                continue
            _apply(db, recap, state, document.source)
            report.append(ImportLine("updated", label, f"({len(document.moments)} scenes)"))
        if dry_run:
            db.rollback()
        else:
            db.commit()
    except Exception:
        db.rollback()
        raise
    return report
