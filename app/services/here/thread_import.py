"""Threads and clocks: TOML import (`import-threads`, the `threads` step of `import-all`).

Content lives in `source/threads/*.toml` (git-ignored). `*.template.toml` files are never read
(`thread_files` skips them, on a folder AND when named). One file holds `[[threads]]`, each with
its `[[threads.steps]]`:

    [[threads]]
    key = "kebab-case-key"        # unique in the whole run
    name = "…"                    # required
    kind = "faction"              # faction | deadline | festival | thread
    organisation = "org-key"      # optional, an existing organisations.key
    place = "place-key"           # optional, an existing places.key
    status = "…"                  # optional, at most 500 characters
    as_of_episode = 2             # optional
    position = 1                  # optional (default: its rank in the file)

    [[threads.steps]]
    text = "…"                    # required, never empty: a step with no text cannot exist
    due = { day = 18, part = "dusk" }   # optional: both or none

All-or-nothing: every problem of the run (unknown key with « did you mean », bad kind or part,
unknown organisation or place key, duplicate key) is reported in ONE error and nothing is
written. Idempotent by `key` (created / updated / unchanged). Steps are matched by POSITION:
their DM answer (`state`, `settled_at`, `event_id`) is kept; a step removed from the file is
deleted (its filed chronology event stays). A thread whose `source_file` is a file of the run but
whose key left that file is DELETED; threads of other files are never touched.
"""

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import text as text_tools
from app.models import (
    DAY_PARTS,
    THREAD_KINDS,
    Organisation,
    Place,
    WorldThread,
    WorldThreadStep,
)
from app.services.here.present import MAX_DAY, MAX_EPISODE
from app.services.imports import ImportLine

TEMPLATE_SUFFIX = ".template.toml"
DOCUMENT_KEYS = frozenset({"threads"})
THREAD_KEYS = frozenset(
    {"key", "name", "kind", "organisation", "place", "status", "as_of_episode", "position", "steps"}
)
STEP_KEYS = frozenset({"text", "due"})
DUE_KEYS = frozenset({"day", "part"})
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,78}[a-z0-9]$")
MAX_NAME = 200
MAX_STATUS = 500
MAX_STEP_TEXT = 4000
MAX_STEPS = 20


class ThreadFileError(Exception):
    pass


@dataclass(frozen=True)
class StepData:
    text: str
    due_day: int | None
    due_part: str | None


@dataclass
class ThreadData:
    key: str
    name: str
    kind: str
    organisation: str
    place: str
    status: str
    as_of_episode: int | None
    position: int
    steps: list[StepData]
    where: str


@dataclass
class ThreadDocument:
    source: str
    threads: list[ThreadData] = field(default_factory=list)


def thread_files(paths: Iterable[Path]) -> list[Path]:
    """Every `*.toml` of the folders (sorted) and the `.toml` files named, never a template."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found.extend(sorted(path.glob("*.toml")))
        elif path.is_file() and path.suffix == ".toml":
            found.append(path)
    return [path for path in found if not path.name.endswith(TEMPLATE_SUFFIX)]


class _Problems:
    """Every problem of a file, reported together."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def add(self, text: str) -> None:
        self.lines.append(text)

    def unknown_keys(self, data: dict[str, Any], allowed: frozenset[str], where: str) -> None:
        for name in sorted(set(data) - allowed):
            self.add(f"{where}: unknown key '{name}'{text_tools.suggest(name, allowed)}")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(
    data: dict[str, Any], name: str, where: str, limit: int, problems: _Problems, *, required: bool
) -> str:
    value = data.get(name, "")
    if not isinstance(value, str):
        problems.add(f"{where}: {name} must be text")
        return ""
    value = value.strip().replace("\r\n", "\n")
    if required and not value:
        problems.add(f"{where}: {name} is required and cannot be empty")
    if len(value) > limit:
        problems.add(f"{where}: {name} is longer than {limit} characters")
    return value


def _step(value: object, where: str, problems: _Problems) -> StepData | None:
    if not isinstance(value, dict):
        problems.add(f"{where}: must be a table")
        return None
    problems.unknown_keys(value, STEP_KEYS, where)
    text = _text(value, "text", where, MAX_STEP_TEXT, problems, required=True)
    due = value.get("due")
    if due is None:
        return StepData(text, None, None)
    if not isinstance(due, dict):
        problems.add(f'{where}: due must be a table {{ day = 18, part = "dusk" }}')
        return None
    problems.unknown_keys(due, DUE_KEYS, f"{where}.due")
    day, part = due.get("day"), due.get("part")
    if day is None or part is None:
        problems.add(f"{where}: due needs both a day and a part")
        return None
    if not _whole(day) or not 1 <= day <= MAX_DAY:
        problems.add(f"{where}: due day must be a whole number from 1 to {MAX_DAY}")
    if part not in DAY_PARTS:
        problems.add(
            f"{where}: due part must be one of {', '.join(DAY_PARTS)}"
            f"{text_tools.suggest(str(part), DAY_PARTS)}"
        )
    return StepData(text, day if _whole(day) else None, part if part in DAY_PARTS else None)


def _thread(value: object, where: str, rank: int, problems: _Problems) -> ThreadData | None:
    if not isinstance(value, dict):
        problems.add(f"{where}: must be a table")
        return None
    key = value.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        problems.add(f"{where}: key must be kebab-case (3 to 80 characters)")
        key = str(key or "")
    else:
        where = f"{where} ({key})"
    problems.unknown_keys(value, THREAD_KEYS, where)
    kind = value.get("kind")
    if kind not in THREAD_KINDS:
        problems.add(
            f"{where}: kind must be one of {', '.join(THREAD_KINDS)}"
            f"{text_tools.suggest(str(kind or ''), THREAD_KINDS)}"
        )
    episode = value.get("as_of_episode")
    if episode is not None and (not _whole(episode) or not 1 <= episode <= MAX_EPISODE):
        problems.add(f"{where}: as_of_episode must be a whole number from 1 to {MAX_EPISODE}")
        episode = None
    position = value.get("position", rank)
    if not _whole(position):
        problems.add(f"{where}: position must be a whole number")
        position = rank
    links = {}
    for name in ("organisation", "place"):
        link = value.get(name, "")
        if not isinstance(link, str):
            problems.add(f"{where}: {name} must be a key (text)")
            link = ""
        links[name] = link.strip()
    raw_steps = value.get("steps", [])
    if not isinstance(raw_steps, list):
        problems.add(f"{where}: steps must be a list of [[threads.steps]]")
        raw_steps = []
    if len(raw_steps) > MAX_STEPS:
        problems.add(f"{where}: at most {MAX_STEPS} steps")
    steps = [
        _step(item, f"{where}.steps[{index}]", problems)
        for index, item in enumerate(raw_steps, start=1)
    ]
    return ThreadData(
        key=key,
        name=_text(value, "name", where, MAX_NAME, problems, required=True),
        kind=kind if kind in THREAD_KINDS else "thread",
        organisation=links["organisation"],
        place=links["place"],
        status=_text(value, "status", where, MAX_STATUS, problems, required=False),
        as_of_episode=episode,
        position=position,
        steps=[step for step in steps if step is not None],
        where=where,
    )


def load_thread_file(path: Path) -> ThreadDocument:
    """Read and check one file; every problem of the file in one `ThreadFileError`."""
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ThreadFileError(f"{path.name}: {exc}") from exc
    problems = _Problems()
    problems.unknown_keys(raw, DOCUMENT_KEYS, path.name)
    items = raw.get("threads", [])
    if not isinstance(items, list):
        problems.add(f"{path.name}: threads must be a list of [[threads]]")
        items = []
    document = ThreadDocument(source=path.name)
    for rank, item in enumerate(items, start=1):
        thread = _thread(item, f"{path.name}: threads[{rank}]", rank, problems)
        if thread is not None:
            document.threads.append(thread)
    if problems.lines:
        raise ThreadFileError("\n".join(problems.lines))
    return document


def _check(db: Session, documents: list[ThreadDocument]) -> tuple[dict, dict]:
    organisations = {row.key: row for row in db.scalars(select(Organisation))}
    places = {row.key: row for row in db.scalars(select(Place))}
    errors: list[str] = []
    seen: dict[str, str] = {}
    for document in documents:
        for thread in document.threads:
            if thread.key in seen:
                errors.append(
                    f"{thread.where}: key « {thread.key} » also used in {seen[thread.key]}"
                )
            seen[thread.key] = thread.where
            if thread.organisation and thread.organisation not in organisations:
                errors.append(
                    f"{thread.where}: unknown organisation « {thread.organisation} »"
                    f"{text_tools.suggest(thread.organisation, organisations)}"
                )
            if thread.place and thread.place not in places:
                errors.append(
                    f"{thread.where}: unknown place « {thread.place} »"
                    f"{text_tools.suggest(thread.place, places)}"
                )
    if errors:
        raise ThreadFileError("\n".join(errors))
    return organisations, places


def _assign(row: object, values: dict[str, Any]) -> bool:
    changed = False
    for name, value in values.items():
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed = True
    return changed


def _sync_steps(db: Session, thread: WorldThread, wanted: list[StepData]) -> bool:
    """Steps matched by position (1, 2, …): the DM's answer of a kept step stays."""
    changed = False
    current = {step.position: step for step in thread.steps}
    for position, data in enumerate(wanted, start=1):
        values = {"text": data.text, "due_day": data.due_day, "due_part": data.due_part}
        step = current.pop(position, None)
        if step is None:
            thread.steps.append(WorldThreadStep(position=position, **values))
            changed = True
        else:
            changed |= _assign(step, values)
    for step in current.values():
        thread.steps.remove(step)
        changed = True
    if changed:
        db.flush()
    return changed


def _status(created: bool, changed: bool) -> str:
    if created:
        return "created"
    return "updated" if changed else "unchanged"


def import_threads(
    db: Session, documents: list[ThreadDocument], *, dry_run: bool = False
) -> list[ImportLine]:
    organisations, places = _check(db, documents)
    existing = {
        row.key: row
        for row in db.scalars(select(WorldThread).options(selectinload(WorldThread.steps)))
    }
    lines: list[ImportLine] = []
    try:
        kept: set[str] = set()
        for document in documents:
            for data in document.threads:
                thread = existing.get(data.key)
                created = thread is None
                if thread is None:
                    thread = WorldThread(key=data.key, name=data.name, kind=data.kind)
                    thread.steps = []
                    db.add(thread)
                organisation = organisations.get(data.organisation)
                place = places.get(data.place)
                changed = _assign(
                    thread,
                    {
                        "name": data.name,
                        "kind": data.kind,
                        "status": data.status,
                        "as_of_episode": data.as_of_episode,
                        "organisation_id": organisation.id if organisation else None,
                        "place_id": place.id if place else None,
                        "position": data.position,
                        "source_file": document.source,
                    },
                )
                db.flush()
                changed |= _sync_steps(db, thread, data.steps)
                kept.add(data.key)
                lines.append(ImportLine(_status(created, changed), f"thread {data.key}", data.name))
        sources = {document.source for document in documents}
        for row in existing.values():
            if row.source_file in sources and row.key not in kept:
                db.delete(row)
                lines.append(ImportLine("deleted", f"thread {row.key}", row.name))
        db.flush()
    except Exception:
        db.rollback()
        raise
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines
