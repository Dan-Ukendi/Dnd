"""`import-rules`: rules data files (JSON or TOML) -> the rules tables.

A file holds any of the lists `spells`, `classes`, `subclasses`, `feats`, `options` and an optional
top-level `source` (« PHB 2024 », « Homebrew »; default: the file stem). Files are read in the order
given; an entry whose key was already read (same spell, class, `class` + subclass, feat,
`group` + option) is MERGED over it: its fields replace the earlier ones and its `features` are
merged by level + name. That is how a homebrew file renames a printed subclass (`display_name`)
or adds a subclass without repeating the book.

A SUMMARIES file (top-level `kind = "summaries"`, or a file name ending in `summaries`, such as
`source/rules/homebrew/phb-summaries.toml`) adds nothing: each of its entries names an entry of
the run (spell, feat, `group` + option, `class` + subclass with `features` by level + name) and
gives its original English `summary` (-> `english_summary`), for a spell an optional
`higher_levels` (-> `english_higher_levels`) and a `reference` (-> `data.summary_reference`).
An empty `summary` (and `higher_levels`) is skipped: facts only; a name that matches nothing in
the run is an error.

All-or-nothing: every entry is checked first; one invalid entry fails the run and nothing is
written. Idempotent by key (created / updated / unchanged); a class or subclass that lists its
`levels` / `features` owns them (rows absent from the run are deleted), one that does not list
them keeps the stored ones. Rows of entries absent from the run are never deleted. A spell named
by a grant or a choice and found nowhere is a `warning` line (exit 0).
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import text
from app.models import (
    RULES_CASTERS,
    RULES_FEAT_CATEGORIES,
    RulesClass,
    RulesClassLevel,
    RulesFeat,
    RulesFeature,
    RulesOption,
    RulesSpell,
    RulesSubclass,
)
from app.services.imports import ImportLine

LISTS = ("spells", "classes", "subclasses", "feats", "options")
CHOICE_KINDS = (
    "subclass",
    "feat",
    "option",
    "skill_proficiency",
    "skill_or_tool",
    "expertise",
    "weapon_mastery",
    "cantrip",
    "known_cantrip",
    "spell",
    "spell_list",
    "language",
    "tool",
    "crafted_item",
    "damage_type",
    "saving_throw",
    "ability",
)
CHOICE_TIMINGS = ("level_up", "level_up_replace", "long_rest", "rest", "use")


class RulesFileError(Exception):
    """A rules file cannot be read or holds an invalid entry (message = what and where)."""


def rules_files(paths: Iterable[Path]) -> list[Path]:
    """Every `.json` / `.toml` of the folders (sorted) plus the files given, in the order given."""
    out: list[Path] = []
    for path in paths:
        if path.is_dir():
            out.extend(
                sorted(p for p in path.iterdir() if p.suffix in {".json", ".toml"} and p.is_file())
            )
        elif path.is_file():
            out.append(path)
    return out


def load_file(path: Path) -> dict[str, Any]:
    try:
        if path.suffix == ".toml":
            with path.open("rb") as handle:
                return tomllib.load(handle)
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RulesFileError(f"{path.name}: cannot read ({exc})") from exc


# --------------------------------------------------------------------------------------- merging
def spell_key(name: str) -> str:
    return text.slug(name)


def subclass_key(class_name: str, name: str) -> str:
    return f"{text.slug(class_name)}:{text.slug(name)}"


def option_key(group: str, name: str) -> str:
    return f"{text.slug(group)}:{text.slug(name)}"


def feature_key(class_name: str, subclass: str | None, level: int, name: str) -> str:
    return f"{text.slug(class_name)}:{text.slug(subclass) or '-'}:{level}:{text.slug(name)}"


def _entry_key(kind: str, entry: dict[str, Any]) -> str:
    name = str(entry.get("name") or "").strip()
    if not name:
        raise RulesFileError("entry without 'name'")
    if kind == "subclasses":
        return subclass_key(str(entry.get("class") or ""), name)
    if kind == "options":
        return option_key(str(entry.get("group") or ""), name)
    return text.slug(name)


def _merge_features(old: list[dict], new: list[dict]) -> list[dict]:
    merged = [dict(feature) for feature in old]
    for feature in new:
        same = next(
            (
                f
                for f in merged
                if f.get("level") == feature.get("level")
                and text.slug(f.get("name")) == text.slug(feature.get("name"))
            ),
            None,
        )
        if same is None:
            merged.append(dict(feature))
        else:
            same.update(feature)
    return merged


def is_summaries(path: Path, data: dict[str, Any]) -> bool:
    """A summaries file: `kind = "summaries"` at the top, or a stem ending in « summaries »."""
    return data.get("kind") == "summaries" or path.stem.casefold().endswith("summaries")


@dataclass
class _Summary:
    kind: str
    key: str
    entry: dict[str, Any]
    where: str


@dataclass
class Bundle:
    """Every entry of the run, merged by key, with the source of each."""

    entries: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=lambda: {kind: {} for kind in LISTS}
    )
    summaries: list[_Summary] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add_summaries(self, data: dict[str, Any], file_name: str) -> None:
        for kind in LISTS:
            items = data.get(kind, [])
            if not isinstance(items, list):
                raise RulesFileError(f"{file_name}: '{kind}' must be a list")
            for index, entry in enumerate(items, start=1):
                if not isinstance(entry, dict):
                    raise RulesFileError(f"{file_name}: {kind}[{index}] is not a table")
                try:
                    key = _entry_key(kind, entry)
                except RulesFileError as exc:
                    raise RulesFileError(f"{file_name}: {kind}[{index}]: {exc}") from exc
                where = f"{file_name}: {kind}[{index}] « {entry['name']} »"
                self.summaries.append(_Summary(kind, key, entry, where))

    def apply_summaries(self) -> None:
        """Write each summary onto the entry it names (after every file of the run is read)."""
        for item in self.summaries:
            target = self.entries[item.kind].get(item.key)
            if target is None:
                known = [e["name"] for e in self.entries[item.kind].values()]
                self.errors.append(
                    f"{item.where}: no such {item.kind[:-1]} in this run"
                    f"{text.suggest(str(item.entry['name']), known)}"
                )
                continue
            _set_summary(target, item.entry, spell=item.kind == "spells")
            for index, feature in enumerate(item.entry.get("features") or [], start=1):
                if not isinstance(feature, dict) or not feature.get("name"):
                    self.errors.append(f"{item.where}: features[{index}] needs a 'name'")
                    continue
                found = [
                    f
                    for f in target.get("features") or []
                    if text.slug(f.get("name")) == text.slug(feature["name"])
                    and (feature.get("level") is None or f.get("level") == feature.get("level"))
                ]
                if len(found) != 1:
                    names = [f.get("name", "") for f in target.get("features") or []]
                    self.errors.append(
                        f"{item.where}: features[{index}] « {feature['name']} »"
                        f"{' level ' + str(feature['level']) if feature.get('level') else ''}"
                        f": no such feature{text.suggest(str(feature['name']), names)}"
                    )
                    continue
                _set_summary(found[0], feature, spell=False)

    def add(self, data: dict[str, Any], source: str, file_name: str) -> None:
        for kind in LISTS:
            items = data.get(kind, [])
            if not isinstance(items, list):
                raise RulesFileError(f"{file_name}: '{kind}' must be a list")
            for index, entry in enumerate(items, start=1):
                if not isinstance(entry, dict):
                    raise RulesFileError(f"{file_name}: {kind}[{index}] is not a table")
                try:
                    key = _entry_key(kind, entry)
                except RulesFileError as exc:
                    raise RulesFileError(f"{file_name}: {kind}[{index}]: {exc}") from exc
                current = self.entries[kind].get(key)
                if current is None:
                    self.entries[kind][key] = {**entry, "source": entry.get("source") or source}
                    continue
                features = entry.get("features")
                current.update({k: v for k, v in entry.items() if k != "features"})
                if features is not None:
                    current["features"] = _merge_features(current.get("features") or [], features)


def _set_summary(target: dict[str, Any], entry: dict[str, Any], *, spell: bool) -> None:
    summary = str(entry.get("summary") or "").strip()
    higher = str(entry.get("higher_levels") or "").strip() if spell else ""
    if not summary and not higher:
        return
    if summary:
        target["english_summary"] = summary
    if higher:
        target["english_higher_levels"] = higher
    if entry.get("reference"):
        target["data"] = {**(target.get("data") or {}), "summary_reference": entry["reference"]}


def load_bundle(files: Iterable[Path]) -> Bundle:
    bundle = Bundle()
    for path in files:
        data = load_file(path)
        if is_summaries(path, data):
            bundle.add_summaries(data, path.name)
            continue
        source = str(data.get("source") or path.stem)
        bundle.add(data, source, path.name)
    bundle.apply_summaries()
    return bundle


# ------------------------------------------------------------------------------------ validation
def _check_choices(where: str, choices: object, errors: list[str]) -> None:
    if not isinstance(choices, list):
        errors.append(f"{where}: 'choices' must be a list")
        return
    for index, choice in enumerate(choices, start=1):
        label = f"{where}: choices[{index}]"
        if not isinstance(choice, dict):
            errors.append(f"{label} is not a table")
            continue
        if choice.get("kind") not in CHOICE_KINDS:
            errors.append(
                f"{label}: unknown kind {choice.get('kind')!r}"
                f"{text.suggest(str(choice.get('kind')), CHOICE_KINDS)}"
            )
        count = choice.get("count")
        if count is None and not choice.get("count_column") and not choice.get("count_formula"):
            errors.append(f"{label}: needs 'count', 'count_column' or 'count_formula'")
        elif count is not None and (not isinstance(count, int) or count < 1):
            errors.append(f"{label}: 'count' must be a whole number >= 1")
        if choice.get("timing", "level_up") not in CHOICE_TIMINGS:
            errors.append(f"{label}: unknown timing {choice.get('timing')!r}")
        if choice.get("kind") == "option" and not choice.get("group"):
            errors.append(f"{label}: kind 'option' needs a 'group'")


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def validate(bundle: Bundle, known_classes: set[str]) -> list[str]:
    errors: list[str] = []
    for key, spell in bundle.entries["spells"].items():
        level = _int(spell.get("level"))
        if level is None or not 0 <= level <= 9:
            errors.append(f"spell « {spell['name']} »: 'level' must be 0 to 9")
        if not isinstance(spell.get("classes", []), list):
            errors.append(f"spell « {spell['name']} »: 'classes' must be a list")
        del key
    class_names = {c["name"] for c in bundle.entries["classes"].values()} | known_classes
    for klass in bundle.entries["classes"].values():
        where = f"class « {klass['name']} »"
        if _int(klass.get("hit_die")) is None:
            errors.append(f"{where}: 'hit_die' must be a whole number")
        if klass.get("caster", "none") not in RULES_CASTERS:
            errors.append(f"{where}: 'caster' must be one of {', '.join(RULES_CASTERS)}")
        levels = klass.get("levels")
        if levels is not None:
            numbers = [_int(row.get("level")) for row in levels if isinstance(row, dict)]
            if sorted(n for n in numbers if n is not None) != list(range(1, 21)):
                errors.append(f"{where}: 'levels' must hold levels 1 to 20 once each")
            for row in levels:
                slots = row.get("spell_slots", [0] * 9)
                if not isinstance(slots, list) or len(slots) != 9:
                    errors.append(
                        f"{where}: level {row.get('level')}: 'spell_slots' needs 9 numbers"
                    )
        elif klass["name"] not in known_classes:
            errors.append(f"{where}: a new class needs its 'levels' (1 to 20)")
        _check_features(where, klass.get("features"), errors)
    for sub in bundle.entries["subclasses"].values():
        where = f"subclass « {sub['name']} »"
        if sub.get("class") not in class_names:
            errors.append(
                f"{where}: unknown class {sub.get('class')!r}"
                f"{text.suggest(str(sub.get('class')), class_names)}"
            )
        _check_features(where, sub.get("features"), errors)
    for feat in bundle.entries["feats"].values():
        where = f"feat « {feat['name']} »"
        if feat.get("category") not in RULES_FEAT_CATEGORIES:
            errors.append(f"{where}: 'category' must be one of {', '.join(RULES_FEAT_CATEGORIES)}")
        _check_choices(where, feat.get("choices", []), errors)
    for option in bundle.entries["options"].values():
        where = f"option « {option.get('group')}: {option['name']} »"
        if not option.get("group"):
            errors.append(f"{where}: missing 'group'")
        _check_choices(where, option.get("choices", []), errors)
    return errors


def _check_features(where: str, features: object, errors: list[str]) -> None:
    if features is None:
        return
    if not isinstance(features, list):
        errors.append(f"{where}: 'features' must be a list")
        return
    seen: set[tuple[int, str]] = set()
    for index, feature in enumerate(features, start=1):
        label = f"{where}: features[{index}]"
        if not isinstance(feature, dict) or not str(feature.get("name") or "").strip():
            errors.append(f"{label}: needs a 'name'")
            continue
        level = _int(feature.get("level"))
        if level is None or not 1 <= level <= 20:
            errors.append(f"{label} « {feature['name']} »: 'level' must be 1 to 20")
            continue
        mark = (level, text.slug(feature["name"]))
        if mark in seen:
            errors.append(f"{label}: « {feature['name']} » twice at level {level}")
        seen.add(mark)
        _check_choices(f"{label} « {feature['name']} »", feature.get("choices", []), errors)


def spell_references(bundle: Bundle) -> list[tuple[str, str]]:
    """(owner label, spell name) of every spell a grant, always-prepared row or choice names."""
    refs: list[tuple[str, str]] = []

    def walk(owner: str, grants: dict, choices: list) -> None:
        for spell in (grants or {}).get("always_prepared", []):
            refs.append((owner, spell))
        for cast in (grants or {}).get("free_casts", []):
            refs.append((owner, cast.get("spell", "")))
        for choice in choices or []:
            if choice.get("kind") in {"spell", "cantrip"}:
                refs.extend((owner, spell) for spell in choice.get("options", []))

    for klass in bundle.entries["classes"].values():
        for feature in klass.get("features") or []:
            walk(
                f"{klass['name']} « {feature['name']} »",
                feature.get("grants"),
                feature.get("choices"),
            )
    for sub in bundle.entries["subclasses"].values():
        for row in sub.get("always_prepared") or []:
            refs.extend((sub["name"], spell) for spell in row.get("spells", []))
        for feature in sub.get("features") or []:
            walk(
                f"{sub['name']} « {feature['name']} »",
                feature.get("grants"),
                feature.get("choices"),
            )
    for option in bundle.entries["options"].values():
        walk(option["name"], option.get("grants"), option.get("choices"))
    return refs


# --------------------------------------------------------------------------------------- writing
def _apply(row: object, values: dict[str, Any]) -> bool:
    changed = False
    for name, value in values.items():
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed = True
    return changed


def _status(created: bool, changed: bool) -> str:
    return "created" if created else "updated" if changed else "unchanged"


def _spell_values(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": entry["name"].strip(),
        "level": entry["level"],
        "school": entry.get("school", ""),
        "casting_time": entry.get("casting_time", ""),
        "range": entry.get("range", ""),
        "components": entry.get("components", ""),
        "duration": entry.get("duration", ""),
        "concentration": bool(entry.get("concentration", False)),
        "ritual": bool(entry.get("ritual", False)),
        "classes": list(entry.get("classes", [])),
        "area": entry.get("area", ""),
        "save_or_attack": entry.get("save_or_attack", ""),
        "description": entry.get("description", ""),
        "higher_levels": entry.get("higher_levels", ""),
        "summary": entry.get("summary", ""),
        "higher_levels_summary": entry.get("higher_levels_summary", ""),
        "english_summary": entry.get("english_summary", ""),
        "english_higher_levels": entry.get("english_higher_levels", ""),
        "source": entry.get("source", ""),
        "data": entry.get("data", {}),
    }


def _write_spells(db: Session, bundle: Bundle, lines: list[ImportLine]) -> None:
    stored = {row.key: row for row in db.scalars(select(RulesSpell))}
    for key, entry in sorted(bundle.entries["spells"].items()):
        row = stored.get(key)
        created = row is None
        if created:
            row = RulesSpell(key=key)
            db.add(row)
        changed = _apply(row, _spell_values(entry))
        lines.append(ImportLine(_status(created, changed), f"spell « {entry['name']} »", ""))


def _class_values(entry: dict[str, Any], current: RulesClass | None) -> dict[str, Any]:
    keep = (lambda name, default: getattr(current, name)) if current else (lambda n, d: d)
    fields = {
        "hit_die": 0,
        "hp_level_1": 0,
        "hp_per_level": 0,
        "primary_ability": "",
        "saving_throws": [],
        "skill_choice": {},
        "subclass_level": 3,
        "spellcasting_ability": "",
        "caster": "none",
        "counters": [],
        "preparation": {},
        "description": "",
        "source": "",
        "data": {},
    }
    values = {"name": entry["name"].strip()}
    for name, default in fields.items():
        values[name] = entry[name] if name in entry else keep(name, default)
    if "subclass_feature_levels" in entry:
        values["data"] = {
            **values["data"],
            "subclass_feature_levels": entry["subclass_feature_levels"],
        }
    return values


def _level_values(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "proficiency_bonus": row.get("proficiency_bonus") or 0,
        "features": list(row.get("features", [])),
        "cantrips": row.get("cantrips"),
        "prepared_spells": row.get("prepared_spells"),
        "spell_slots": list(row.get("spell_slots", [0] * 9)),
        "pact_slots": row.get("pact_slots"),
        "pact_slot_level": row.get("pact_slot_level"),
        "counters": dict(row.get("counters", {})),
        "data": dict(row.get("data", {})),
    }


def _feature_values(
    feature: dict[str, Any], class_name: str, subclass: RulesSubclass | None, source: str
) -> dict[str, Any]:
    name = feature["name"].strip()
    display = feature.get("display_name", "")
    if not display and subclass is not None and subclass.display_name and subclass.name in name:
        display = name.replace(subclass.name, subclass.display_name)
    return {
        "level": feature["level"],
        "position": feature.get("position", 0),
        "name": name,
        "display_name": display,
        "action_cost": feature.get("action_cost", ""),
        "resource": feature.get("resource", ""),
        "recharge": feature.get("recharge", ""),
        "description": feature.get("description", ""),
        "summary": feature.get("summary", ""),
        "english_summary": feature.get("english_summary", ""),
        "choices": list(feature.get("choices", [])),
        "grants": dict(feature.get("grants", {})),
        "source": feature.get("source") or source,
        "data": dict(feature.get("data", {})),
    }


def _sync_features(
    db: Session,
    klass: RulesClass,
    subclass: RulesSubclass | None,
    features: list[dict[str, Any]],
    source: str,
) -> bool:
    """Make the stored features of this class (subclass None) or subclass equal to `features`."""
    query = select(RulesFeature).where(RulesFeature.class_id == klass.id)
    query = query.where(
        RulesFeature.subclass_id == subclass.id
        if subclass is not None
        else RulesFeature.subclass_id.is_(None)
    )
    stored = {row.key: row for row in db.scalars(query)}
    changed = False
    wanted: set[str] = set()
    for feature in features:
        key = feature_key(
            klass.name, subclass.name if subclass else None, feature["level"], feature["name"]
        )
        wanted.add(key)
        row = stored.get(key)
        if row is None:
            row = RulesFeature(key=key, class_id=klass.id, subclass_id=subclass and subclass.id)
            db.add(row)
            changed = True
        if _apply(row, _feature_values(feature, klass.name, subclass, source)):
            changed = True
    for key, row in stored.items():
        if key not in wanted:
            db.delete(row)
            changed = True
    return changed


def _write_classes(db: Session, bundle: Bundle, lines: list[ImportLine]) -> dict[str, RulesClass]:
    stored = {row.key: row for row in db.scalars(select(RulesClass))}
    for key, entry in bundle.entries["classes"].items():
        row = stored.get(key)
        created = row is None
        if created:
            row = RulesClass(key=key)
            db.add(row)
        changed = _apply(row, _class_values(entry, None if created else row))
        db.flush()
        if entry.get("levels") is not None:
            current = {level.level: level for level in row.levels}
            for level_entry in entry["levels"]:
                level_row = current.pop(level_entry["level"], None)
                if level_row is None:
                    level_row = RulesClassLevel(class_id=row.id, level=level_entry["level"])
                    db.add(level_row)
                    row.levels.append(level_row)
                    changed = True
                if _apply(level_row, _level_values(level_entry)):
                    changed = True
            for level_row in current.values():
                db.delete(level_row)
                changed = True
        if entry.get("features") is not None and _sync_features(
            db, row, None, entry["features"], entry.get("source", "")
        ):
            changed = True
        stored[key] = row
        lines.append(
            ImportLine(_status(created, changed and not created), f"class « {row.name} »", "")
        )
    return stored


def _write_subclasses(
    db: Session, bundle: Bundle, classes: dict[str, RulesClass], lines: list[ImportLine]
) -> None:
    stored = {row.key: row for row in db.scalars(select(RulesSubclass))}
    by_name = {klass.name: klass for klass in classes.values()}
    for key, entry in bundle.entries["subclasses"].items():
        klass = by_name[entry["class"]]
        row = stored.get(key)
        created = row is None
        if created:
            row = RulesSubclass(key=key, class_id=klass.id)
            db.add(row)
        values = {"name": entry["name"].strip(), "class_id": klass.id}
        for name, default in (
            ("display_name", ""),
            ("feature_levels", []),
            ("always_prepared", []),
            ("spellcasting", {}),
            ("description", ""),
            ("english_summary", ""),
            ("source", ""),
            ("data", {}),
        ):
            values[name] = (
                entry[name] if name in entry else (default if created else getattr(row, name))
            )
        changed = _apply(row, values)
        db.flush()
        if entry.get("features") is not None:
            if _sync_features(db, klass, row, entry["features"], entry.get("source", "")):
                changed = True
        elif changed:
            # a display name set alone still renames the stored features' display names
            for feature in db.scalars(
                select(RulesFeature).where(RulesFeature.subclass_id == row.id)
            ):
                values = _feature_values(
                    {"name": feature.name, "level": feature.level}, klass.name, row, feature.source
                )
                feature.display_name = values["display_name"]
        lines.append(
            ImportLine(
                _status(created, changed and not created),
                f"subclass « {klass.name}: {row.name} »",
                f"(shown as « {row.display_name} »)" if row.display_name else "",
            )
        )


def _write_feats(db: Session, bundle: Bundle, lines: list[ImportLine]) -> None:
    stored = {row.key: row for row in db.scalars(select(RulesFeat))}
    for key, entry in sorted(bundle.entries["feats"].items()):
        row = stored.get(key)
        created = row is None
        if created:
            row = RulesFeat(key=key)
            db.add(row)
        values = {
            "name": entry["name"].strip(),
            "category": entry["category"],
            "prerequisite": entry.get("prerequisite", ""),
            "prerequisites": dict(entry.get("prerequisites", {})),
            "repeatable": bool(entry.get("repeatable", False)),
            "repeatable_note": entry.get("repeatable_note", ""),
            "ability_increase": dict(entry.get("ability_increase", {})),
            "benefits": list(entry.get("benefits", [])),
            "choices": list(entry.get("choices", [])),
            "resources": list(entry.get("resources", [])),
            "description": entry.get("description", ""),
            "summary": entry.get("summary", ""),
            "english_summary": entry.get("english_summary", ""),
            "source": entry.get("source", ""),
            "data": dict(entry.get("data", {})),
        }
        changed = _apply(row, values)
        lines.append(ImportLine(_status(created, changed), f"feat « {row.name} »", ""))


def _write_options(db: Session, bundle: Bundle, lines: list[ImportLine]) -> None:
    stored = {row.key: row for row in db.scalars(select(RulesOption))}
    for key, entry in sorted(bundle.entries["options"].items()):
        row = stored.get(key)
        created = row is None
        if created:
            row = RulesOption(key=key)
            db.add(row)
        values = {
            "group": entry["group"],
            "name": entry["name"].strip(),
            "class_name": entry.get("class", ""),
            "parent_feature": entry.get("parent_feature", ""),
            "min_level": entry.get("min_level"),
            "prerequisites": dict(entry.get("prerequisites", {})),
            "repeatable": bool(entry.get("repeatable", False)),
            "description": entry.get("description", ""),
            "summary": entry.get("summary", ""),
            "english_summary": entry.get("english_summary", ""),
            "choices": list(entry.get("choices", [])),
            "grants": dict(entry.get("grants", {})),
            "source": entry.get("source", ""),
            "data": dict(entry.get("data", {})),
        }
        changed = _apply(row, values)
        lines.append(
            ImportLine(_status(created, changed), f"option « {row.group}: {row.name} »", "")
        )


def import_rules(db: Session, files: list[Path], *, dry_run: bool = False) -> list[ImportLine]:
    """Read every file, check everything, then write (or roll back with `dry_run`)."""
    try:
        bundle = load_bundle(files)
    except RulesFileError as exc:
        return [ImportLine("failed", "rules files", str(exc))]
    known_classes = set(db.scalars(select(RulesClass.name)))
    errors = bundle.errors + validate(bundle, known_classes)
    if errors:
        return [ImportLine("failed", "rules files", error) for error in errors]
    lines: list[ImportLine] = []
    known_spells = {spell_key(name) for name in db.scalars(select(RulesSpell.name))}
    known_spells |= set(bundle.entries["spells"])
    for owner, spell in spell_references(bundle):
        if spell_key(spell) not in known_spells:
            lines.append(ImportLine("warning", owner, f"names an unknown spell « {spell} »"))
    try:
        _write_spells(db, bundle, lines)
        classes = _write_classes(db, bundle, lines)
        _write_subclasses(db, bundle, classes, lines)
        _write_feats(db, bundle, lines)
        _write_options(db, bundle, lines)
        db.flush()
    except Exception:
        db.rollback()
        raise
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines
