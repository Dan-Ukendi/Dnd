"""Scene images: TOML import of place visuals, occupants, NPC and character looks, art direction.

Content files live in `source/scenes/*.toml` (git-ignored). The import is all-or-nothing and
idempotent. It never touches `place_visuals.reference_image_id`, `scene_settings.idle_image_id`
or `scene_images`.
"""

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import (
    Character,
    CharacterVisual,
    Npc,
    NpcVisual,
    Place,
    PlaceOccupant,
    PlaceVisual,
    SceneSettings,
)
from app.services.imports import ImportLine

DOCUMENT_KEYS = frozenset({"style", "places", "npcs", "characters"})
STYLE_KEYS = frozenset({"art_direction"})
PLACE_KEYS = frozenset(
    {"key", "style", "exterior", "interior", "atmosphere", "open_air", "occupants"}
)
OCCUPANT_KEYS = frozenset({"npc", "label", "appearance", "spot", "activity", "present"})
NPC_KEYS = frozenset({"key", "appearance"})
CHARACTER_KEYS = frozenset({"name", "appearance", "held_item", "held_label"})
HELD_LABEL_LIMIT = 40
TEXT_LIMIT = 20000


class SceneError(Exception):
    pass


@dataclass
class OccupantData:
    npc: str
    label: str
    appearance: str
    spot: str
    activity: str
    present: bool


@dataclass
class PlaceData:
    key: str
    style: str
    exterior: str
    interior: str
    atmosphere: str
    occupants: list[OccupantData]
    where: str
    open_air: bool = False


@dataclass
class SceneDocument:
    source: str
    art_direction: str | None = None
    places: list[PlaceData] = field(default_factory=list)
    npcs: list[tuple[str, str, str]] = field(default_factory=list)  # (key, appearance, where)
    # (name, appearance, held_item, held_label, where)
    characters: list[tuple[str, str, str, str, str]] = field(default_factory=list)


def scene_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.is_file():
            files.append(path)
    return files


def _table(value: object, where: str, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SceneError(f"{where}: must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise SceneError(f"{where}: unknown keys {unknown}")
    return value


def _list(value: object, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise SceneError(f"{where}: must be a list of tables")
    return value


def _text(data: dict[str, Any], key: str, where: str, limit: int, *, required: bool) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise SceneError(f"{where}: '{key}' must be text")
    value = value.strip()
    if required and not value:
        raise SceneError(f"{where}: '{key}' is required")
    if len(value) > limit:
        raise SceneError(f"{where}: '{key}' is longer than {limit} characters")
    return value


def _occupant(raw: object, where: str) -> OccupantData:
    data = _table(raw, where, OCCUPANT_KEYS)
    npc = _text(data, "npc", where, 100, required=False)
    present = data.get("present", True)
    if not isinstance(present, bool):
        raise SceneError(f"{where}: 'present' must be true or false")
    return OccupantData(
        npc=npc,
        label=_text(data, "label", where, 200, required=not npc),
        appearance=_text(data, "appearance", where, TEXT_LIMIT, required=not npc),
        spot=_text(data, "spot", where, 300, required=False),
        activity=_text(data, "activity", where, 300, required=False),
        present=present,
    )


def _place(raw: object, where: str) -> PlaceData:
    data = _table(raw, where, PLACE_KEYS)
    occupants = _list(data.get("occupants", []), f"{where}: 'occupants'")
    open_air = data.get("open_air", False)
    if not isinstance(open_air, bool):
        raise SceneError(f"{where}: 'open_air' must be true or false")
    return PlaceData(
        key=_text(data, "key", where, 100, required=True),
        style=_text(data, "style", where, 400, required=False),
        exterior=_text(data, "exterior", where, TEXT_LIMIT, required=False),
        interior=_text(data, "interior", where, TEXT_LIMIT, required=False),
        atmosphere=_text(data, "atmosphere", where, TEXT_LIMIT, required=False),
        occupants=[_occupant(o, f"{where}, occupant {n}") for n, o in enumerate(occupants, 1)],
        where=where,
        open_air=open_air,
    )


def load_scene_file(path: Path) -> SceneDocument:
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SceneError(f"cannot read {path.name}: {exc}") from exc
    unknown = sorted(set(document) - DOCUMENT_KEYS)
    if unknown:
        raise SceneError(f"{path.name}: unknown sections {unknown}")
    result = SceneDocument(source=path.name)
    if "style" in document:
        style = _table(document["style"], f"{path.name}, [style]", STYLE_KEYS)
        result.art_direction = _text(
            style, "art_direction", f"{path.name}, [style]", TEXT_LIMIT, required=True
        )
    for n, raw in enumerate(_list(document.get("places", []), f"{path.name}: 'places'"), 1):
        result.places.append(_place(raw, f"{path.name}, place {n}"))
    for n, raw in enumerate(_list(document.get("npcs", []), f"{path.name}: 'npcs'"), 1):
        where = f"{path.name}, npc {n}"
        data = _table(raw, where, NPC_KEYS)
        result.npcs.append(
            (
                _text(data, "key", where, 100, required=True),
                _text(data, "appearance", where, TEXT_LIMIT, required=True),
                where,
            )
        )
    for n, raw in enumerate(_list(document.get("characters", []), f"{path.name}: 'characters'"), 1):
        where = f"{path.name}, character {n}"
        data = _table(raw, where, CHARACTER_KEYS)
        result.characters.append(
            (
                _text(data, "name", where, 200, required=True),
                _text(data, "appearance", where, TEXT_LIMIT, required=True),
                _text(data, "held_item", where, TEXT_LIMIT, required=False),
                _text(data, "held_label", where, HELD_LABEL_LIMIT, required=False),
                where,
            )
        )
    return result


def _check_unique(documents: list[SceneDocument]) -> None:
    styles = [d.source for d in documents if d.art_direction is not None]
    if len(styles) > 1:
        raise SceneError(f"[style] appears more than once in this run ({', '.join(styles)})")
    seen: dict[tuple[str, str], str] = {}
    for document in documents:
        entries = (
            [("place", p.key, p.where) for p in document.places]
            + [("npc", k.lower(), w) for k, _, w in document.npcs]
            + [("character", n.lower(), w) for n, _, _, _, w in document.characters]
        )
        for kind, name, where in entries:
            if (kind, name) in seen:
                raise SceneError(f"{where}: {kind} '{name}' already listed in {seen[(kind, name)]}")
            seen[(kind, name)] = where


def _character_by_name(db: Session, name: str) -> list[Character]:
    return list(
        db.scalars(select(Character).where(func.lower(Character.name) == name.lower())).all()
    )


def import_scenes(
    db: Session, documents: list[SceneDocument], *, dry_run: bool = False
) -> list[ImportLine]:
    """Apply the files: replace listed places' visuals and occupants, set NPC/character looks.

    All or nothing: every reference is resolved first and every problem is reported in one error.
    """
    _check_unique(documents)
    problems: list[str] = []
    places: dict[str, Place] = {}
    npcs: dict[str, Npc] = {}
    characters: dict[str, Character] = {}

    def npc_for(key: str, where: str) -> Npc | None:
        if key not in npcs:
            row = db.scalar(select(Npc).where(Npc.key == key))
            if row is None:
                problems.append(f"{where}: unknown NPC key '{key}'")
                return None
            npcs[key] = row
        return npcs[key]

    for document in documents:
        for place in document.places:
            row = db.scalar(select(Place).where(Place.key == place.key))
            if row is None:
                problems.append(f"{place.where}: unknown place key '{place.key}'")
            else:
                places[place.key] = row
            for n, occupant in enumerate(place.occupants, 1):
                if occupant.npc:
                    npc_for(occupant.npc, f"{place.where}, occupant {n}")
        for key, _, where in document.npcs:
            npc_for(key, where)
        for name, _, _, _, where in document.characters:
            found = _character_by_name(db, name)
            if not found:
                problems.append(f"{where}: unknown character '{name}'")
            elif len(found) > 1:
                problems.append(f"{where}: character name '{name}' is ambiguous")
            else:
                characters[name.lower()] = found[0]
    if problems:
        raise SceneError("\n".join(problems))

    lines: list[ImportLine] = []
    for document in documents:
        if document.art_direction is not None:
            lines.append(_apply_style(db, document.art_direction))
        for place in document.places:
            lines.append(_apply_place(db, places[place.key], place, npcs))
        for key, appearance, _ in document.npcs:
            lines.append(_apply_npc(db, npcs[key], appearance))
        for name, appearance, held_item, held_label, _ in document.characters:
            lines.append(
                _apply_character(db, characters[name.lower()], appearance, held_item, held_label)
            )
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines


def _apply_style(db: Session, art_direction: str) -> ImportLine:
    row = db.get(SceneSettings, 1)
    if row is None:
        db.add(SceneSettings(id=1, art_direction=art_direction))
        return ImportLine("created", "style", "art direction")
    status = "unchanged" if row.art_direction == art_direction else "updated"
    row.art_direction = art_direction
    return ImportLine(status, "style", "art direction")


def _apply_place(db: Session, place: Place, data: PlaceData, npcs: dict[str, Npc]) -> ImportLine:
    values = {
        "style": data.style,
        "exterior": data.exterior,
        "interior": data.interior,
        "atmosphere": data.atmosphere,
        "open_air": data.open_air,
    }
    wanted = [
        (
            npcs[o.npc].id if o.npc else None,
            o.label or (npcs[o.npc].name if o.npc else ""),
            o.appearance,
            o.spot,
            o.activity,
            o.present,
        )
        for o in data.occupants
    ]
    visual = db.get(PlaceVisual, place.id)
    existing = list(
        db.scalars(
            select(PlaceOccupant)
            .where(PlaceOccupant.place_id == place.id)
            .order_by(PlaceOccupant.position, PlaceOccupant.id)
        ).all()
    )
    current = [(o.npc_id, o.label, o.appearance, o.spot, o.activity, o.present) for o in existing]
    if visual is None:
        db.add(PlaceVisual(place_id=place.id, **values))
        status = "created"
    else:
        same = all(getattr(visual, k) == v for k, v in values.items()) and current == wanted
        status = "unchanged" if same else "updated"
        for key, value in values.items():
            setattr(visual, key, value)
    if current != wanted:
        db.execute(delete(PlaceOccupant).where(PlaceOccupant.place_id == place.id))
        db.flush()
        for position, (npc_id, label, appearance, spot, activity, present) in enumerate(wanted, 1):
            db.add(
                PlaceOccupant(
                    place_id=place.id,
                    position=position,
                    npc_id=npc_id,
                    label=label,
                    appearance=appearance,
                    spot=spot,
                    activity=activity,
                    present=present,
                )
            )
    return ImportLine(status, f"place {data.key}", f"{len(wanted)} occupants")


def _apply_npc(db: Session, npc: Npc, appearance: str) -> ImportLine:
    row = db.get(NpcVisual, npc.id)
    if row is None:
        db.add(NpcVisual(npc_id=npc.id, appearance=appearance))
        return ImportLine("created", f"npc {npc.key}", "appearance")
    status = "unchanged" if row.appearance == appearance else "updated"
    row.appearance = appearance
    return ImportLine(status, f"npc {npc.key}", "appearance")


def _apply_character(
    db: Session, character: Character, appearance: str, held_item: str, held_label: str = ""
) -> ImportLine:
    detail = "appearance and held item" if held_item else "appearance"
    row = db.get(CharacterVisual, character.id)
    if row is None:
        db.add(
            CharacterVisual(
                character_id=character.id,
                appearance=appearance,
                held_item=held_item,
                held_label=held_label,
            )
        )
        return ImportLine("created", f"character {character.name}", detail)
    same = (row.appearance, row.held_item, row.held_label) == (appearance, held_item, held_label)
    row.appearance = appearance
    row.held_item = held_item
    row.held_label = held_label
    return ImportLine("unchanged" if same else "updated", f"character {character.name}", detail)
