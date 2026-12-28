"""The patch a Level Up writes into a character's profile, and how it reads to the DM.

A patch is a list of small operations on the profile `combat` dict (`stats`, `resources`,
`sheet`) and on the dossier actions. Numbers move by DELTAS (« +11 Hit Points », « +1 to the
Charisma save »), so the same patch replayed on a re-imported dossier that is still below the
level keeps any other correction the DM wrote in the file. `apply_ops` is deterministic and
never reads the rules database: everything it needs is in the operations.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from app.models import CharacterAction
from app.services import dice
from app.services.characters.rolls import ABILITIES, ABILITY_LOOKUP, SKILL_LOOKUP
from app.services.characters.rolls import _key as fold

HIT_DICE_RE = re.compile(r"^\s*(\d+)\s*d\s*(\d+)\s*$", re.I)
CLASS_LEVEL_RE = re.compile(r"^(\s*[A-Za-z][A-Za-z' -]*?\s+)(\d{1,2})\b(\s*\([^)]*\))?")
SAVE_DC_RE = re.compile(r"\b(\d{1,2})\b")
DAMAGE_MOD_RE = re.compile(r"^(\s*\d+d\d+\s*)([+\-−])\s*(\d+)\b")
LIST_ITEM_RE = re.compile(r"\[li\](.*?)\[/li\]", re.S)
SIGNED_KEYS = {"spell_attack", "initiative", "constitution_modifier"}
ACTION_FIELDS = ("kind", "name", "category", "hit", "damage", "save", "range", "uses", "text")
ABILITY_NAMES = {key: name for key, _f, _fa, _abbr, name in ABILITIES}


# ------------------------------------------------------------------------------- small helpers
def signed(value: int) -> str:
    return dice.format_modifier(value)


def number(value: object) -> int | None:
    """An int from 28, "28", "+5", "-1" (a minus sign too); None when not a plain number."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    if text.lstrip("+-−").isdigit():
        return dice.parse_modifier(text) if text[0] in "+-−" else int(text)
    return None


def ability_key(label: object) -> str | None:
    return ABILITY_LOOKUP.get(fold(label))


def skill_of(label: object) -> tuple[str, str, str] | None:
    """(French, English, ability key) of a skill label (« Medicine (Expertise) » included)."""
    return SKILL_LOOKUP.get(fold(re.sub(r"\s*\(.*?\)\s*", " ", str(label or ""))))


def base_name(name: str) -> str:
    return name.split("(", 1)[0].strip()


def sheet_of(combat: dict[str, Any]) -> dict[str, Any]:
    sheet = combat.get("sheet")
    if not isinstance(sheet, dict):
        sheet = {}
        combat["sheet"] = sheet
    return sheet


def stats_of(combat: dict[str, Any]) -> dict[str, Any]:
    stats = combat.get("stats")
    if not isinstance(stats, dict):
        stats = {}
        combat["stats"] = stats
    return stats


def ability_entry(combat: dict[str, Any], key: str) -> dict[str, Any] | None:
    for entry in sheet_of(combat).get("abilities") or []:
        if isinstance(entry, dict) and ability_key(entry.get("label")) == key:
            return entry
    return None


def ability_modifier(combat: dict[str, Any], key: str) -> int | None:
    entry = ability_entry(combat, key)
    if entry is None:
        return None
    modifier = number(entry.get("modifier"))
    if modifier is None and number(entry.get("score")) is not None:
        modifier = (int(number(entry.get("score")) or 10) - 10) // 2
    return modifier


def action_dict(action: CharacterAction) -> dict[str, Any]:
    values: dict[str, Any] = {field: getattr(action, field) for field in ACTION_FIELDS}
    values["concentration"] = bool(action.concentration)
    values["position"] = action.position
    return values


def action_from(values: dict[str, Any]) -> CharacterAction:
    return CharacterAction(
        position=int(values.get("position") or 0),
        kind=str(values.get("kind") or "free"),
        name=str(values.get("name") or "")[:200],
        category=values.get("category"),
        hit=values.get("hit"),
        damage=values.get("damage"),
        save=values.get("save"),
        range=values.get("range"),
        uses=values.get("uses"),
        concentration=bool(values.get("concentration")),
        text=str(values.get("text") or ""),
    )


# --------------------------------------------------------------------------------- operations
def _add_to(value: object, by: int, *, signed_text: bool) -> object:
    current = number(value)
    if current is None:
        return value
    total = current + by
    if signed_text or (isinstance(value, str) and value.strip()[:1] in "+-−"):
        return signed(total)
    return str(total) if isinstance(value, str) else total


def _class_level(sheet: dict[str, Any], level: int, subclass: str | None) -> None:
    written = str(sheet.get("class_level") or "")
    match = CLASS_LEVEL_RE.match(written)
    if match is None:
        return
    paren = match.group(3) or ""
    if subclass:
        paren = f" ({subclass})"
    sheet["class_level"] = f"{match.group(1)}{level}{paren}{written[match.end() :]}"


def _resource(combat: dict[str, Any], op: dict[str, Any]) -> None:
    resources = combat.setdefault("resources", [])
    name = str(op["name"])
    found = next(
        (
            entry
            for entry in resources
            if isinstance(entry, dict) and str(entry.get("name") or "") == name
        ),
        None,
    )
    if found is None and op.get("match_base"):
        found = next(
            (
                entry
                for entry in resources
                if isinstance(entry, dict)
                and fold(base_name(str(entry.get("name") or ""))) == fold(base_name(name))
            ),
            None,
        )
    if found is None:
        entry = {"name": name, "uses": str(op["uses"]), "recharge": op.get("recharge")}
        # slot pools stay together, in level order, before the other counters
        position = len(resources)
        if op.get("slot"):
            slots = [
                index
                for index, item in enumerate(resources)
                if isinstance(item, dict)
                and str(item.get("name") or "").startswith(("Spell Slots", "Pact Magic Slots"))
                and str(item.get("name") or "") < name
            ]
            position = (max(slots) + 1) if slots else 0
        resources.insert(position, entry)
        return
    found["uses"] = str(op["uses"])
    if op.get("recharge"):
        found["recharge"] = op["recharge"]


def _resource_remove(combat: dict[str, Any], name: str) -> None:
    combat["resources"] = [
        entry
        for entry in combat.get("resources") or []
        if not (isinstance(entry, dict) and str(entry.get("name") or "") == name)
    ]


def _section_line(sheet: dict[str, Any], title: str, line: str) -> None:
    sections = sheet.setdefault("sections", [])
    item = f"[li]{line}[/li]"
    for section in sections:
        if isinstance(section, dict) and fold(section.get("title")).startswith(fold(title)):
            text = str(section.get("text") or "")
            if item in text:
                return
            closing = text.rfind("[/ul]")
            if closing >= 0:
                section["text"] = text[:closing] + item + text[closing:]
            else:
                section["text"] = (text + "\n\n" if text.strip() else "") + f"[ul]{item}[/ul]"
            return
    sections.append({"title": title, "text": f"[ul]{item}[/ul]"})


def _languages(sheet: dict[str, Any], names: list[str]) -> None:
    """Add languages to the « Languages » section and identity row (created when missing)."""
    added = ", ".join(names)
    for table, key in (("sections", "text"), ("identity", "value")):
        rows = sheet.setdefault(table, [])
        label = "title" if table == "sections" else "label"
        row = next(
            (r for r in rows if isinstance(r, dict) and fold(r.get(label)) == "languages"), None
        )
        if row is None:
            if table == "sections":
                rows.append({"title": "Languages", "text": added})
            continue
        current = str(row.get(key) or "").strip()
        new = [name for name in names if name.casefold() not in current.casefold()]
        if new:
            row[key] = (current + ", " if current else "") + ", ".join(new)


def _ability(combat: dict[str, Any], op: dict[str, Any]) -> None:
    entry = ability_entry(combat, op["ability"])
    if entry is None:
        return
    if op.get("score_by"):
        score = number(entry.get("score"))
        if score is not None:
            entry["score"] = str(score + int(op["score_by"]))
    if op.get("modifier_by") and entry.get("modifier") not in (None, ""):
        entry["modifier"] = _add_to(entry.get("modifier"), int(op["modifier_by"]), signed_text=True)
    if op.get("save_by") and entry.get("save") not in (None, ""):
        entry["save"] = _add_to(entry.get("save"), int(op["save_by"]), signed_text=True)
    if op.get("save_proficient"):
        entry["save_proficient"] = True


def _skill(combat: dict[str, Any], op: dict[str, Any]) -> None:
    sheet = sheet_of(combat)
    skills = sheet.setdefault("skills", [])
    wanted = skill_of(op["skill"])
    for entry in skills:
        if isinstance(entry, dict) and skill_of(entry.get("label")) == wanted:
            if op.get("by"):
                entry["bonus"] = _add_to(entry.get("bonus"), int(op["by"]), signed_text=True)
            if op.get("proficient"):
                entry["proficient"] = True
            return
    if op.get("bonus") is not None:
        skills.append(
            {
                "label": op["skill"],
                "bonus": signed(int(op["bonus"])),
                "proficient": bool(op.get("proficient")),
            }
        )


def _edit_action(actions: list[CharacterAction], op: dict[str, Any]) -> None:
    for action in actions:
        if action.name != op["name"]:
            continue
        if op.get("hit_by") and number(action.hit) is not None:
            action.hit = signed(int(number(action.hit) or 0) + int(op["hit_by"]))
        if op.get("damage_by") and action.damage:
            match = DAMAGE_MOD_RE.match(action.damage)
            if match:
                value = int(match.group(3)) * (-1 if match.group(2) in "-−" else 1)
                value += int(op["damage_by"])
                sign = "+" if value >= 0 else "-"
                action.damage = f"{match.group(1)}{sign} {abs(value)}{action.damage[match.end() :]}"
        if op.get("save_by") and action.save:
            match = SAVE_DC_RE.search(action.save)
            if match:
                total = int(match.group(1)) + int(op["save_by"])
                action.save = f"{action.save[: match.start()]}{total}{action.save[match.end() :]}"


def apply_ops(
    combat: dict[str, Any], actions: list[CharacterAction], ops: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[CharacterAction]]:
    """Return a new combat dict and the (edited, extended) action list."""
    combat = copy.deepcopy(combat or {})
    actions = list(actions)
    for op in ops:
        kind = op.get("op")
        sheet = sheet_of(combat)
        stats = stats_of(combat)
        if kind == "class_level":
            _class_level(sheet, int(op["level"]), op.get("subclass"))
        elif kind == "proficiency_bonus":
            sheet["proficiency_bonus"] = signed(int(op["value"]))
        elif kind == "stat_add":
            key = str(op["key"])
            if key in stats:
                stats[key] = _add_to(stats[key], int(op["by"]), signed_text=key in SIGNED_KEYS)
        elif kind == "hit_dice":
            match = HIT_DICE_RE.match(str(stats.get("hit_dice") or ""))
            if match:
                stats["hit_dice"] = f"{int(match.group(1)) + int(op['by'])}d{match.group(2)}"
        elif kind == "ability":
            _ability(combat, op)
        elif kind == "skill":
            _skill(combat, op)
        elif kind == "resource":
            _resource(combat, op)
        elif kind == "resource_remove":
            _resource_remove(combat, str(op["name"]))
        elif kind == "languages":
            _languages(sheet, [str(name) for name in op.get("names") or []])
        elif kind == "section_line":
            _section_line(sheet, str(op["title"]), str(op["line"]))
        elif kind == "action_add":
            if not any(action.name == op["values"]["name"] for action in actions):
                values = dict(op["values"])
                values["position"] = max((a.position or 0 for a in actions), default=-1) + 1
                actions.append(action_from(values))
        elif kind == "action_edit":
            _edit_action(actions, op)
        elif kind == "action_remove":
            wanted = base_name(str(op["name"])).casefold()
            actions = [
                a
                for a in actions
                if base_name(a.name).casefold() != wanted
                or not re.search(r"spell|cantrip", a.category or "", re.I)
            ]
    return combat, actions


# ------------------------------------------------------------------------------ for the DM
def _quote(value: object) -> str:
    return '"' + str(value).replace('"', '\\"') + '"'


def _toml(value: object) -> str:
    return str(value).lower() if isinstance(value, bool) else _quote(value)


def describe(
    before: dict[str, Any],
    after: dict[str, Any],
    before_actions: list[dict[str, Any]],
    after_actions: list[dict[str, Any]],
) -> list[str]:
    """What to write in the dossier TOML so it matches the profile after the level up."""
    lines: list[str] = []
    old_sheet, new_sheet = before.get("sheet") or {}, after.get("sheet") or {}
    for key in ("class_level", "proficiency_bonus"):
        if old_sheet.get(key) != new_sheet.get(key):
            lines.append(f"[sheet] {key} = {_quote(new_sheet.get(key))}")
    old_stats, new_stats = before.get("stats") or {}, after.get("stats") or {}
    for key, value in new_stats.items():
        if old_stats.get(key) != value:
            shown = value if number(value) is not None and key == "hit_points" else _quote(value)
            if key in ("spell_save_dc",) and number(value) is not None:
                shown = value
            lines.append(f"[combat] {key} = {shown}")
    old_abilities = {
        ability_key(e.get("label")): e
        for e in old_sheet.get("abilities") or []
        if isinstance(e, dict)
    }
    for entry in new_sheet.get("abilities") or []:
        if not isinstance(entry, dict):
            continue
        old = old_abilities.get(ability_key(entry.get("label"))) or {}
        changed = [
            f"{key} = {_toml(entry.get(key))}"
            for key in ("score", "modifier", "save", "save_proficient")
            if old.get(key) != entry.get(key)
        ]
        if changed:
            lines.append(f"[[sheet.abilities]] {entry.get('label')}: " + ", ".join(changed))
    old_skills = {
        skill_of(e.get("label")): e for e in old_sheet.get("skills") or [] if isinstance(e, dict)
    }
    for entry in new_sheet.get("skills") or []:
        if not isinstance(entry, dict):
            continue
        old = old_skills.get(skill_of(entry.get("label"))) or {}
        changed = []
        if old.get("bonus") != entry.get("bonus"):
            changed.append(f"bonus = {_quote(entry.get('bonus'))}")
        if bool(old.get("proficient")) != bool(entry.get("proficient")):
            changed.append("proficient = true")
        if changed:
            lines.append(f"[[sheet.skills]] {entry.get('label')}: " + ", ".join(changed))
    old_resources = {
        str(e.get("name")): e for e in before.get("resources") or [] if isinstance(e, dict)
    }
    new_names = set()
    for entry in after.get("resources") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name"))
        new_names.add(name)
        old = old_resources.get(name)
        if old is None:
            recharge = f", recharge = {_quote(entry['recharge'])}" if entry.get("recharge") else ""
            lines.append(
                f"[[combat.resources]] add: name = {_quote(name)}, uses = {entry.get('uses')}"
                f"{recharge}"
            )
        elif str(old.get("uses")) != str(entry.get("uses")) or old.get("recharge") != entry.get(
            "recharge"
        ):
            lines.append(f"[[combat.resources]] {_quote(name)}: uses = {entry.get('uses')}")
    for name in old_resources:
        if name not in new_names:
            lines.append(f"[[combat.resources]] remove {_quote(name)}")
    old_sections = {
        fold(s.get("title")): str(s.get("text") or "")
        for s in old_sheet.get("sections") or []
        if isinstance(s, dict)
    }
    for section in new_sheet.get("sections") or []:
        if not isinstance(section, dict):
            continue
        text = str(section.get("text") or "")
        old = old_sections.get(fold(section.get("title")))
        if old is None:
            title = _quote(section.get("title"))
            lines.append(f"[[sheet.sections]] add: title = {title}, text = {_quote(text)}")
        elif old != text:
            known = set(LIST_ITEM_RE.findall(old))
            for item in LIST_ITEM_RE.findall(text):
                if item not in known:
                    lines.append(
                        f"[[sheet.sections]] {_quote(section.get('title'))}: add the list item "
                        f"{_quote(f'[li]{item}[/li]')}"
                    )
    old_actions = {a["name"]: a for a in before_actions}
    for action in after_actions:
        old = old_actions.get(action["name"])
        if old is None:
            fields = ", ".join(
                f"{key} = {_quote(action[key])}"
                for key in ("kind", "name", "category", "uses")
                if action.get(key)
            )
            lines.append(f"[[actions]] add: {fields.replace('kind =', 'type =')}")
            continue
        changed = [
            f"{key} = {_quote(action.get(key))}"
            for key in ("hit", "damage", "save")
            if old.get(key) != action.get(key)
        ]
        if changed:
            lines.append(f"[[actions]] {_quote(action['name'])}: " + ", ".join(changed))
    kept = {a["name"] for a in after_actions}
    for name in old_actions:
        if name not in kept:
            lines.append(f"[[actions]] remove the action {_quote(name)}")
    return lines


STAT_LABELS = (
    ("hit_points", "Hit Point Maximum"),
    ("hit_dice", "Hit Point Dice"),
    ("spell_save_dc", "Spell Save DC"),
    ("spell_attack", "Spell Attack Bonus"),
    ("initiative", "Initiative"),
)


def friendly(before: dict[str, Any], after: dict[str, Any]) -> list[tuple[str, str]]:
    """(label, « from X to Y ») of what the player sees change on their sheet."""
    found: list[tuple[str, str]] = []
    old_sheet, new_sheet = before.get("sheet") or {}, after.get("sheet") or {}
    for key, label in (
        ("class_level", "Class and Level"),
        ("proficiency_bonus", "Proficiency Bonus"),
    ):
        if old_sheet.get(key) != new_sheet.get(key):
            found.append((label, f"from {old_sheet.get(key) or 'none'} to {new_sheet.get(key)}"))
    old_stats, new_stats = before.get("stats") or {}, after.get("stats") or {}
    for key, label in STAT_LABELS:
        if key in new_stats and old_stats.get(key) != new_stats.get(key):
            found.append((label, f"from {old_stats.get(key)} to {new_stats.get(key)}"))
    old_abilities = {
        ability_key(e.get("label")): e
        for e in old_sheet.get("abilities") or []
        if isinstance(e, dict)
    }
    for entry in new_sheet.get("abilities") or []:
        if not isinstance(entry, dict):
            continue
        key = ability_key(entry.get("label"))
        old = old_abilities.get(key) or {}
        name = ABILITY_NAMES.get(key or "", str(entry.get("label")))
        if old.get("score") != entry.get("score"):
            found.append((name, f"score from {old.get('score')} to {entry.get('score')}"))
        if old.get("save") != entry.get("save"):
            found.append((f"{name} Saving Throw", f"from {old.get('save')} to {entry.get('save')}"))
    old_skills = {
        skill_of(e.get("label")): e for e in old_sheet.get("skills") or [] if isinstance(e, dict)
    }
    for entry in new_sheet.get("skills") or []:
        if not isinstance(entry, dict):
            continue
        known = skill_of(entry.get("label"))
        old = old_skills.get(known) or {}
        if old.get("bonus") != entry.get("bonus"):
            label = known[1] if known else str(entry.get("label"))
            found.append((label, f"from {old.get('bonus') or 'none'} to {entry.get('bonus')}"))
    old_resources = {
        str(e.get("name")): e for e in before.get("resources") or [] if isinstance(e, dict)
    }
    for entry in after.get("resources") or []:
        if not isinstance(entry, dict):
            continue
        old = old_resources.get(str(entry.get("name")))
        if old is None:
            found.append((str(entry.get("name")), f"new, {entry.get('uses')} in all"))
        elif str(old.get("uses")) != str(entry.get("uses")):
            found.append((str(entry.get("name")), f"from {old.get('uses')} to {entry.get('uses')}"))
    return found
