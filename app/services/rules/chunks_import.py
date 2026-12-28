"""`import-rule-chunks`: rules book passages (`chunks.jsonl`) -> `rules_chunks`.

A file holds one JSON object per line (`source/rules/books/<book>/chunks.jsonl`, git-ignored):
`id`, `book`, `source`, `edition`, `chapter`, `path` (list of headings), `name`, `kind`, `group`,
`subtitle`, `page_start`, `page_end`, `part`, `parts`, `player_safe`, `text`, optional `ref`.
Folders give every `chunks.jsonl` below them, sorted (never `elements.jsonl`).

All-or-nothing on a wrong line (every error listed). Idempotent by `id` (created / updated /
unchanged); the chunks of a book that the run holds but whose id is absent from the run are
DELETED (a book not in the run is never touched). Not a step of `import-all`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RulesChunk
from app.services.imports import ImportLine

REQUIRED = ("id", "book", "text")


def chunk_files(paths: Iterable[Path]) -> list[Path]:
    out: list[Path] = []
    for path in paths:
        if path.is_dir():
            out.extend(sorted(p for p in path.rglob("chunks.jsonl") if p.is_file()))
        elif path.is_file():
            out.append(path)
    return out


def _page(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "1", "yes"}
    return bool(value)


def chunk_values(entry: dict[str, Any]) -> dict[str, Any]:
    """The row values of one chunk (pure: tested without a database)."""
    path = entry.get("path") or []
    if isinstance(path, str):
        path = [part.strip() for part in path.split(">") if part.strip()]
    path = [str(part) for part in path]
    return {
        "book": str(entry["book"]).strip(),
        "source": str(entry.get("source") or "").strip(),
        "edition": str(entry.get("edition") or "").strip(),
        "chapter": str(entry.get("chapter") or "").strip(),
        "path": path,
        "path_text": " > ".join(path),
        "name": str(entry.get("name") or "").strip(),
        "kind": str(entry.get("kind") or "").strip(),
        "group": str(entry.get("group") or "").strip(),
        "subtitle": str(entry.get("subtitle") or "").strip(),
        "page_start": _page(entry.get("page_start")),
        "page_end": _page(entry.get("page_end")),
        "part": _page(entry.get("part")) or 1,
        "parts": _page(entry.get("parts")) or 1,
        "player_safe": _bool(entry.get("player_safe")),
        "text": str(entry.get("text") or ""),
        "ref": (str(entry["ref"]).strip() or None) if entry.get("ref") else None,
    }


def read_chunks(files: Iterable[Path]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """{id: values} of every line of the files, and the errors (file:line: what)."""
    chunks: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            errors.append(f"{path.name}: cannot read ({exc})")
            continue
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            where = f"{path.name}:{number}"
            try:
                entry = json.loads(line)
            except ValueError as exc:
                errors.append(f"{where}: not JSON ({exc})")
                continue
            if not isinstance(entry, dict):
                errors.append(f"{where}: not an object")
                continue
            missing = [key for key in REQUIRED if not str(entry.get(key) or "").strip()]
            if missing:
                errors.append(f"{where}: missing {', '.join(repr(key) for key in missing)}")
                continue
            chunk_id = str(entry["id"]).strip()
            if len(chunk_id) > 200:
                errors.append(f"{where}: 'id' longer than 200 characters")
                continue
            if chunk_id in chunks:
                errors.append(f"{where}: id {chunk_id!r} twice")
                continue
            chunks[chunk_id] = chunk_values(entry)
    return chunks, errors


def import_rule_chunks(
    db: Session, files: list[Path], *, dry_run: bool = False
) -> list[ImportLine]:
    chunks, errors = read_chunks(files)
    if errors:
        return [ImportLine("failed", "rules passages", error) for error in errors]
    books = sorted({values["book"] for values in chunks.values()})
    stored = {row.chunk_id: row for row in db.scalars(select(RulesChunk))}
    counts: dict[str, dict[str, int]] = {
        book: {"created": 0, "updated": 0, "unchanged": 0, "deleted": 0} for book in books
    }
    try:
        for chunk_id, values in chunks.items():
            row = stored.get(chunk_id)
            if row is None:
                db.add(RulesChunk(chunk_id=chunk_id, **values))
                counts[values["book"]]["created"] += 1
                continue
            changed = False
            for name, value in values.items():
                if getattr(row, name) != value:
                    setattr(row, name, value)
                    changed = True
            counts[values["book"]]["updated" if changed else "unchanged"] += 1
        for chunk_id, row in stored.items():
            if row.book in counts and chunk_id not in chunks:
                db.delete(row)
                counts[row.book]["deleted"] += 1
        db.flush()
    except Exception:
        db.rollback()
        raise
    if dry_run:
        db.rollback()
    else:
        db.commit()
    lines = []
    for book in books:
        for status, count in counts[book].items():
            if count:
                lines.append(
                    ImportLine(status, f"book « {book} »", f"{count} passage{'s' * (count != 1)}")
                )
    return lines
