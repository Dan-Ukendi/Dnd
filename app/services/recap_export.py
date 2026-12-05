"""Export every Session Recap before the recap code is removed (`python -m app.cli export-recaps`).

Read-only on the database. Writes, in the given folder (default
`source/export/session-recaps-<date>/`, git-ignored):
- `session-<n>.toml` in the `import-sessions` format, with EVERYTHING as stored: title,
  summary, places, DM notes, participants, moments (place, place key, text, DM note, people),
  loot / threads / people met lines with `gm_only`, `resolved` and `resolved_note`; the WA
  report title; visibility and `edited_at` as comments at the top (not import keys);
- `moment-<n>-<position>.webp` for every moment that holds picture bytes;
- `manifest.json`: per recap and moment the Scene Image it came from, the file name and size.
"""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from app.models import RecapMoment, SessionRecap

LINE_TABLES = {"loot": "loot", "thread": "threads", "encounter": "encounters"}


@dataclass(frozen=True)
class ExportResult:
    folder: Path
    recaps: int
    moments: int
    images: int
    bytes: int


def default_folder(root: Path = Path("source/export"), today: date | None = None) -> Path:
    return root / f"session-recaps-{(today or date.today()).isoformat()}"


def _string(value: str) -> str:
    """A TOML basic string (JSON escapes are valid TOML escapes)."""
    return json.dumps(value, ensure_ascii=False)


def _line(key: str, value: object) -> str:
    if isinstance(value, bool):
        return f"{key} = {'true' if value else 'false'}"
    if isinstance(value, int):
        return f"{key} = {value}"
    return f"{key} = {_string(str(value))}"


def recap_toml(recap: SessionRecap) -> str:
    out: list[str] = [
        f"# Session Recap {recap.number}, exported {date.today().isoformat()}.",
        f"# visibility = {recap.visibility}",
        f"# edited_at = {recap.edited_at.isoformat() if recap.edited_at else ''}",
        f"# source_file = {recap.source_file}",
        _line("number", recap.number),
        _line("title", recap.title),
        _line("report", recap.article.title if recap.article is not None else ""),
        _line("places", recap.places),
        _line("summary", recap.summary),
        _line("gm_notes", recap.gm_notes),
    ]
    for participant in recap.participants:
        if participant.character is None:
            out += ["", f"# participant without character: {participant.label}"]
            continue
        out += ["", "[[participants]]", _line("character", participant.character.name)]
        if participant.label:
            out.append(_line("label", participant.label))
    for moment in recap.moments:
        out += ["", "[[moments]]", _line("title", moment.title)]
        if moment.place_name:
            out.append(_line("place", moment.place_name))
        if moment.place is not None:
            out.append(_line("place_key", moment.place.key))
        out += [_line("text", moment.text), _line("gm_note", moment.gm_note)]
        for person in moment.people:
            out.append("[[moments.people]]")
            if person.character is not None:
                out.append(_line("character", person.character.name))
            elif person.npc is not None:
                out.append(_line("npc", person.npc.key))
            elif person.article is not None:
                out.append(_line("article", person.article.title))
            else:
                out.append(_line("name", person.label or "?"))
                continue
            if person.label:
                out.append(_line("label", person.label))
    for line in sorted(recap.lines, key=lambda row: (row.kind, row.position, row.id)):
        out += ["", f"[[{LINE_TABLES[line.kind]}]]", _line("text", line.text)]
        out += [_line("gm_only", line.gm_only), _line("resolved", line.resolved)]
        if line.resolved_note:
            out.append(_line("resolved_note", line.resolved_note))
    return "\n".join(out) + "\n"


def export_recaps(db: Session, folder: Path) -> ExportResult:
    folder.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    moments = images = size = 0
    recaps = list(db.scalars(select(SessionRecap).order_by(SessionRecap.number)))
    for recap in recaps:
        (folder / f"session-{recap.number}.toml").write_text(recap_toml(recap), encoding="utf-8")
        entry: dict[str, Any] = {
            "number": recap.number,
            "title": recap.title,
            "visibility": recap.visibility,
            "edited_at": recap.edited_at.isoformat() if recap.edited_at else None,
            "file": f"session-{recap.number}.toml",
            "moments": [],
        }
        rows = db.scalars(
            select(RecapMoment)
            .where(RecapMoment.recap_id == recap.id)
            .options(undefer(RecapMoment.image))
            .order_by(RecapMoment.position)
        )
        for moment in rows:
            moments += 1
            item: dict[str, Any] = {
                "position": moment.position,
                "title": moment.title,
                "scene_image_id": moment.scene_image_id,
                "file": None,
                "size": 0,
            }
            if moment.image:
                name = f"moment-{recap.number}-{moment.position}.webp"
                (folder / name).write_bytes(moment.image)
                item["file"], item["size"] = name, len(moment.image)
                images += 1
                size += len(moment.image)
            entry["moments"].append(item)
        manifest.append(entry)
    (folder / "manifest.json").write_text(
        json.dumps({"recaps": manifest}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    return ExportResult(folder, len(recaps), moments, images, size)
