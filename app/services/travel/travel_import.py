"""`import-travel`: the travel files of `source/rules/travel/` into `travel_tables`.

Book files (`kind = "book"`) hold the rules data of the travel system; campaign files
(`kind = "campaign"`) the DM's own road tables, seasons and routes. All-or-nothing: every problem
of the run is reported in ONE error. Idempotent by `key` (created / updated / unchanged). A campaign
row whose `source_file` is a file of the run but whose key left it is deleted. Unknown monster,
NPC and role keys are `warning` lines (monsters are not part of `import-all`); they never fail.
`*.template.toml` files are skipped.
"""

import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Monster, Npc, NpcRole, Place, TravelTable
from app.services.imports import ImportLine
from app.services.travel import travel_data
from app.services.travel.travel_data import CampaignCheck, TravelDataError


class TravelFileError(TravelDataError):
    pass


def travel_files(paths: Iterable[Path]) -> list[Path]:
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found.extend(sorted(path.glob("*.toml")))
        elif path.suffix == ".toml":
            found.append(path)
    return [path for path in found if not path.name.endswith(".template.toml")]


def load_travel_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise TravelFileError(f"{path.name}: cannot read the file ({exc})") from exc
    document["__file__"] = path.name
    return document


def _hazard_keys(documents: list[dict[str, Any]], db: Session) -> set[str]:
    keys: set[str] = set()
    environment = next((d for d in documents if d.get("key") == "environment"), None)
    if environment is None:
        row = db.scalar(select(TravelTable).where(TravelTable.key == "environment"))
        environment = row.data if row is not None else {}
    for name in ("effects", "hazards"):
        keys |= {str(item.get("key")) for item in environment.get(name) or [] if item.get("key")}
    return keys


def _known(db: Session, documents: list[dict[str, Any]]) -> CampaignCheck:
    roles = set(db.scalars(select(NpcRole.key)))
    npcs = set(db.scalars(select(Npc.key)))
    return CampaignCheck(
        places=set(db.scalars(select(Place.key))),
        hazards=_hazard_keys(documents, db),
        monsters=set(db.scalars(select(Monster.key))),
        npcs=npcs,
        roles=roles,
    )


def import_travel(
    db: Session, documents: list[dict[str, Any]], *, dry_run: bool = False
) -> list[ImportLine]:
    problems: list[str] = []
    warnings: list[ImportLine] = []
    seen: dict[str, str] = {}
    known = _known(db, documents)
    for document in documents:
        name = document.get("__file__", "?")
        kind = document.get("kind")
        key = str(document.get("key") or "")
        if kind not in ("book", "campaign"):
            problems.append(f"{name}: 'kind' must be book or campaign")
            continue
        if not key:
            problems.append(f"{name}: missing 'key'")
            continue
        if key in seen:
            problems.append(f"{name}: key '{key}' is also in {seen[key]}")
        seen[key] = name
        if kind == "book":
            problems.extend(f"{name}: {p}" for p in travel_data.book_problems(document))
        else:
            if key in travel_data.BOOK_KEYS:
                problems.append(f"{name}: key '{key}' is a book key")
            errors, warns = travel_data.campaign_problems(document, known)
            problems.extend(f"{name}: {p}" for p in errors)
            warnings.extend(ImportLine("warning", name, w) for w in warns)
    if problems:
        raise TravelFileError("\n".join(problems))
    lines: list[ImportLine] = []
    existing = {row.key: row for row in db.scalars(select(TravelTable))}
    files = {str(document["__file__"]) for document in documents}
    for document in documents:
        key = str(document["key"])
        data = {k: v for k, v in document.items() if k != "__file__"}
        row = existing.get(key)
        label = f"{document['kind']} {key}"
        source_file = str(document["__file__"])
        name = str(document.get("name") or key)[:200]
        if row is None:
            db.add(
                TravelTable(
                    key=key, kind=document["kind"], name=name, data=data, source_file=source_file
                )
            )
            lines.append(ImportLine("created", label, source_file))
        elif (row.kind, row.name, row.data, row.source_file) == (
            document["kind"],
            name,
            data,
            source_file,
        ):
            lines.append(ImportLine("unchanged", label, source_file))
        else:
            row.kind, row.name, row.data, row.source_file = (
                document["kind"],
                name,
                data,
                source_file,
            )
            lines.append(ImportLine("updated", label, source_file))
    for key, row in existing.items():
        if row.kind == "campaign" and row.source_file in files and key not in seen:
            db.delete(row)
            lines.append(ImportLine("deleted", f"campaign {key}", row.source_file))
    lines.extend(warnings)
    if dry_run:
        db.rollback()
    else:
        db.commit()
    travel_data.forget(db)
    return lines
