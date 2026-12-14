"""Token icons from picture files already paid for (`load-token-icons`): no Google call."""

import hashlib
import tomllib
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Character, Monster, StatBlock, TokenIcon
from app.services.battle import battle_icons
from app.services.battle.battle_icons import FILE_MODEL, EncodedIcon, Subject
from app.services.imports import ImportLine
from app.services.media_processing import MAX_UPLOAD_BYTES, MediaError
from app.text import suggest

MAP_FILE = "icons.toml"
SUBJECTS = ("character", "monster", "stat_block")


class IconImportError(Exception):
    """The map file itself cannot be used."""


def _entries(map_file: Path) -> list[dict[str, Any]]:
    try:
        data = tomllib.loads(map_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise IconImportError(f"cannot read {map_file}: {exc}") from exc
    entries = data.get("icon")
    if set(data) != {"icon"} or not isinstance(entries, list):
        raise IconImportError(f"{map_file.name} holds [[icon]] tables and nothing else")
    return entries


def _subject(db: Session, entry: dict[str, Any]) -> Subject:
    """`character` = exact name, `monster` / `stat_block` = key."""
    named = [kind for kind in SUBJECTS if kind in entry]
    unknown = set(entry) - {"file", *SUBJECTS}
    if unknown:
        raise LookupError(f"unknown key {', '.join(sorted(unknown))}")
    if len(named) != 1 or not all(isinstance(value, str) for value in entry.values()):
        raise LookupError("needs `file` and one of character, monster, stat_block")
    kind, name = named[0], entry[named[0]]
    column = {
        "character": Character.name,
        "monster": Monster.key,
        "stat_block": StatBlock.key,
    }[kind]
    found = db.scalars(select(column.class_).where(column == name)).all()
    if len(found) != 1:
        if found:
            raise LookupError(f"{kind} '{name}' is not unique")
        raise LookupError(f"{kind} '{name}' not found{suggest(name, db.scalars(select(column)))}")
    if isinstance(found[0], Character):
        return Subject(character=found[0])
    if isinstance(found[0], Monster):
        return Subject(monster=found[0])
    return Subject(block=found[0])


def _load(
    db: Session, subject: Subject, encoded: EncodedIcon, prompt: str, *, replace: bool
) -> str:
    """created / updated / unchanged, or kept: a figure made or uploaded in the app since."""
    icon = battle_icons.icon_of(db, subject, lock=True)
    outcome = "updated"
    if icon is None:
        icon = TokenIcon(**subject.columns)
        db.add(icon)
        outcome = "created"
    elif icon.image_sha256 == hashlib.sha256(encoded.picture).hexdigest():
        same_words = icon.prompt == prompt or not prompt
        if same_words and (icon.shape, icon.status) == (encoded.shape, "done"):
            return "unchanged"
    elif icon.shape == "figure" and icon.model != FILE_MODEL and not replace:
        return "kept"
    battle_icons.store_picture(icon, encoded, model=FILE_MODEL)
    icon.prompt = prompt
    db.flush()
    return outcome


def load_icons(
    db: Session, folder: Path, map_file: Path | None = None, *, replace: bool = False
) -> list[ImportLine]:
    """Load the pictures named by `[[icon]]` (`file` + its subject), with `<file stem>.prompt.txt`
    when there is one. Idempotent by picture hash. A line that fails stops no other line."""
    lines = []
    for entry in _entries(map_file or folder / MAP_FILE):
        name = str(entry.get("file", "?")) if isinstance(entry, dict) else "?"
        label = f"icon {name}"
        try:
            subject = _subject(db, entry)
            path = folder / name
            if path.parent != folder or not path.is_file():
                raise LookupError(f"no such file in {folder}")
            if path.stat().st_size > MAX_UPLOAD_BYTES:
                raise MediaError("too_large")
            encoded = battle_icons.encode_icon(path.read_bytes())
        except LookupError as exc:
            lines.append(ImportLine("failed", label, str(exc)))
            continue
        except MediaError as exc:
            lines.append(ImportLine("failed", label, exc.code))
            continue
        note = path.with_name(f"{path.stem}.prompt.txt")
        prompt = note.read_text(encoding="utf-8").strip() if note.is_file() else ""
        outcome = _load(db, subject, encoded, prompt, replace=replace)
        detail = f"{encoded.shape}, {len(encoded.picture) // 1024} KB"
        if encoded.problem:
            detail += f", {battle_icons.NOTICES[encoded.problem]}"
        if outcome == "kept":
            detail = "a figure made in the app is there (--replace to load this one over it)"
        lines.append(ImportLine(outcome, label, detail))
    db.commit()
    return lines
