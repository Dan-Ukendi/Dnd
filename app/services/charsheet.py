import io
import re
from dataclasses import dataclass, field
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.services import dice
from app.services.play import POOL_THRESHOLD, base_slug, slug

MAX_PAGES = 20
MAX_WEAPONS = 12
MAX_SPELLS = 120
ABILITIES = (
    ("str", "FOR", "Force", "Strength"),
    ("dex", "DEX", "Dextérité", "Dexterity"),
    ("con", "CON", "Constitution", "Constitution"),
    ("int", "INT", "Intelligence", "Intelligence"),
    ("wis", "SAG", "Sagesse", "Wisdom"),
    ("cha", "CHA", "Charisme", "Charisma"),
)
ABILITY_FR = {key.upper(): short for key, short, _, _ in ABILITIES}
SKILLS = (
    ("acrobatics", "Acrobaties"),
    ("animal", "Dressage"),
    ("arcana", "Arcanes"),
    ("athletics", "Athlétisme"),
    ("deception", "Tromperie"),
    ("history", "Histoire"),
    ("insight", "Intuition"),
    ("intimidation", "Intimidation"),
    ("investigation", "Investigation"),
    ("medicine", "Médecine"),
    ("nature", "Nature"),
    ("perception", "Perception"),
    ("performance", "Représentation"),
    ("persuasion", "Persuasion"),
    ("religion", "Religion"),
    ("sleightofhand", "Escamotage"),
    ("stealth", "Discrétion"),
    ("survival", "Survie"),
)
WORDS = {
    "acid": "acide",
    "bludgeoning": "contondants",
    "cold": "froid",
    "fire": "feu",
    "force": "force",
    "lightning": "foudre",
    "necrotic": "nécrotiques",
    "piercing": "perforants",
    "poison": "poison",
    "psychic": "psychiques",
    "radiant": "radiants",
    "slashing": "tranchants",
    "thunder": "tonnerre",
    "touch": "Contact",
    "self": "Soi-même",
    "sight": "Vue",
    "unlimited": "Illimitée",
    "cone": "cône",
    "cube": "cube",
    "sphere": "sphère",
    "line": "ligne",
    "radius": "rayon",
    "cylinder": "cylindre",
    "emanation": "émanation",
    "darkvision": "Vision dans le noir",
    "blindsight": "Vision aveugle",
    "truesight": "Vision véritable",
    "tremorsense": "Perception des vibrations",
}
WORD_RE = re.compile(r"\b(" + "|".join(WORDS) + r")\b", re.I)
FEET_RE = re.compile(r"(\d+)\s*ft\.?", re.I)
SAVE_RE = re.compile(r"^(STR|DEX|CON|INT|WIS|CHA)\s+(\d{1,2})$", re.I)
SECTION_RE = re.compile(r"^===\s*(.+?)\s*===")
LIMIT_RE = re.compile(r"^(.*?)\s*•\s*(\d{1,3})\s*/\s*(Long|Short) Rest", re.I)
FEATURE_LIMIT_RE = re.compile(r"^\|\s*(.*?)[\s:]*(\d{1,3})\s*/\s*(Long|Short) Rest", re.I)
LEVEL_RE = re.compile(r"(\d)(?:st|nd|rd|th)\s+LEVEL", re.I)
SLOT_HEADER_RE = re.compile(r"^(\d{1,2})\s+(Slots?|Pact)\b", re.I)
COMPONENTS_RE = re.compile(r"^[VSM/, ]*$")
WEAPON_NAME_RE = re.compile(r"^wpn name(?: (\d+))?$")
CAST_KINDS = {"1a": "action", "1ba": "bonus", "1r": "reaction"}
ACTION_SECTIONS = {
    "actions": "action",
    "bonus actions": "bonus",
    "reactions": "reaction",
    "special": "free",
}
PARTIAL_SHORT_REST = re.compile(r"regain one expended use.*short rest", re.I | re.S)
LIMITS = {"name": 200, "category": 100, "hit": 60, "damage": 200, "save": 60, "range": 100}
TEXT_PATTERNS = {
    "armor_class": re.compile(r"armor\s+class\D{0,10}(\d{1,2})\b", re.I),
    "hit_points": re.compile(r"(?:max(?:imum)?\s+)?hit\s+points\D{0,10}(\d{1,3})\b", re.I),
    "speed": re.compile(r"speed\D{0,10}(\d{1,3}\s*ft\.?)", re.I),
    "initiative": re.compile(r"initiative\s*([+\-−]\d{1,2})\b", re.I),
}


class SheetError(ValueError):
    pass


@dataclass
class ParsedSheet:
    name: str = ""
    stats: dict[str, str] = field(default_factory=dict)
    resources: list[dict[str, Any]] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)
    actions: list[dict[str, Any]] = field(default_factory=list)

    @property
    def combat(self) -> dict[str, Any]:
        return {"stats": self.stats, "resources": self.resources, "sheet": self.info}

    @property
    def is_empty(self) -> bool:
        return not (self.stats or self.actions or self.info.get("abilities"))


def _clean(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("﻿", "").strip()


def metric(text: str) -> str:
    def convert(match: re.Match[str]) -> str:
        metres = int(match.group(1)) * 3 / 10
        number = f"{metres:g}".replace(".", ",")
        return f"{number} m"

    return FEET_RE.sub(convert, text)


def french(text: str) -> str:
    return metric(WORD_RE.sub(lambda match: WORDS[match.group(1).casefold()], text))


def _save(value: str) -> str | None:
    match = SAVE_RE.match(value.strip())
    if match is None:
        return None
    return f"{ABILITY_FR[match.group(1).upper()]} {match.group(2)}"


def _clip(entry: dict[str, Any]) -> dict[str, Any]:
    for key, limit in LIMITS.items():
        if isinstance(entry.get(key), str):
            entry[key] = entry[key][:limit].strip() or None
    return entry


def _modifier(value: str | None) -> str | None:
    parsed = dice.parse_modifier(value)
    return dice.format_modifier(parsed) if parsed is not None else None


def _widgets(reader: PdfReader) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for page in reader.pages[:MAX_PAGES]:
        annotations = page.get("/Annots")
        for reference in annotations.get_object() if annotations is not None else []:
            widget = reference.get_object()
            if widget.get("/Subtype") != "/Widget":
                continue
            name, value = widget.get("/T"), widget.get("/V")
            parent = widget.get("/Parent")
            if parent is not None:
                parent = parent.get_object()
                name = name if name is not None else parent.get("/T")
                value = value if value is not None else parent.get("/V")
            if name is None or value is None:
                continue
            text = _clean(str(value))
            if text and text != "/Off":
                found.append((" ".join(str(name).split()).casefold(), text))
    return found


class _Builder:
    def __init__(self, ordered: list[tuple[str, str]]) -> None:
        self.ordered = ordered
        self.fields: dict[str, str] = {}
        for key, value in ordered:
            self.fields.setdefault(key, value)
        self.sheet = ParsedSheet()
        self.pools: dict[str, dict[str, Any]] = {}

    def get(self, key: str) -> str:
        value = self.fields.get(key, "")
        return "" if value in ("--", "—") else value

    def joined(self, prefix: str) -> str:
        parts = [self.get(f"{prefix}{index}") for index in range(1, 10)]
        return " ".join(part for part in parts if part)

    def build(self) -> ParsedSheet:
        sheet = self.sheet
        sheet.name = self.get("charactername")[:200]
        self._stats()
        self._info()
        self._features()
        self._action_blocks()
        self._weapons()
        self._spells()
        self._unlinked_pools()
        sheet.resources = list(self.pools.values())
        sheet.actions = [_clip(entry) for entry in sheet.actions]
        return sheet

    def _stats(self) -> None:
        speed = re.sub(r"\s*\(walking\)", "", self.get("speed"), flags=re.I)
        values = {
            "armor_class": self.get("ac"),
            "hit_points": self.get("maxhp"),
            "speed": metric(speed),
            "initiative": _modifier(self.get("init")) or "",
            "spell_save_dc": self.get("spellsavedc0"),
            "spell_attack": _modifier(self.get("spellatkbonus0")) or "",
            "hit_dice": self.get("total"),
            "constitution_modifier": _modifier(self.get("conmod")) or "",
        }
        self.sheet.stats = {key: value[:40] for key, value in values.items() if value}

    def _info(self) -> None:
        abilities = []
        for key, short, label, english in ABILITIES:
            score = self.get(key)
            if not score:
                continue
            abilities.append(
                {
                    "short": short,
                    "label": label,
                    "score": score[:10],
                    "modifier": _modifier(self.get(f"{key}mod")),
                    "save": _modifier(self.get(f"st {english.casefold()}")),
                    "save_proficient": bool(self.get(f"{key}prof")),
                }
            )
        skills = [
            {
                "label": label,
                "ability": ABILITY_FR.get(self.get(f"{key}mod").upper(), ""),
                "bonus": bonus,
                "proficient": bool(self.get(f"{key}prof")),
            }
            for key, label in SKILLS
            if (bonus := _modifier(self.get(key)))
        ]
        info = {
            "class_level": self.get("class level"),
            "species": self.get("race"),
            "proficiency_bonus": _modifier(self.get("profbonus")),
            "senses": french(self.get("additionalsenses")),
            "defenses": self.get("defenses"),
            "abilities": abilities,
            "skills": skills,
        }
        self.sheet.info = {key: value for key, value in info.items() if value}

    def _pool(self, name: str, uses: int, rest: str, text: str = "") -> dict[str, Any]:
        key = base_slug(name)
        if key in self.pools:
            return self.pools[key]
        recharge = "Repos court" if rest.casefold() == "short" else "Repos long"
        if recharge == "Repos long" and PARTIAL_SHORT_REST.search(text):
            recharge = "Repos long, 1 récupérée au repos court"
        pool = {"name": name[:200], "uses": uses, "recharge": recharge, "text": text}
        self.pools[key] = pool
        return pool

    def _features(self) -> None:
        heading, lines = "", []
        self.feature_limits: list[tuple[str, int, str, str]] = []
        self.descriptions: dict[str, str] = {}
        for raw in self.joined("featurestraits").split("\n"):
            line = raw.strip()
            if line.startswith("* "):
                if heading:
                    self.descriptions[heading] = " ".join(lines).strip()
                heading, lines = line[2:].split("•", 1)[0].strip(), []
                continue
            limit = FEATURE_LIMIT_RE.match(line)
            if limit and heading:
                name = limit.group(1).strip(" :") or heading
                self.feature_limits.append((name, int(limit.group(2)), limit.group(3), heading))
            elif line and not line.startswith(("|", "===")):
                lines.append(line)
        if heading:
            self.descriptions[heading] = " ".join(lines).strip()

    def _action_blocks(self) -> None:
        kind: str | None = None
        current: dict[str, Any] | None = None
        previous_blank = True
        entries: list[dict[str, Any]] = []
        for raw in self.joined("actions").split("\n"):
            line = raw.rstrip()
            section = SECTION_RE.match(line.strip())
            if section:
                kind = ACTION_SECTIONS.get(section.group(1).casefold())
                current, previous_blank = None, True
                continue
            if not line.strip():
                previous_blank = True
                if current is not None:
                    current["paragraphs"].append("")
                continue
            indented = line[:1].isspace()
            is_title = (
                not indented and previous_blank and len(line) <= 80 and not line.endswith(".")
            )
            previous_blank = False
            if kind is None:
                continue
            if is_title:
                current = {"kind": kind, "title": line.strip(), "paragraphs": []}
                entries.append(current)
            elif current is not None:
                current["paragraphs"].append(line.strip())
        for name, uses, rest, heading in self.feature_limits:
            self._pool(name, uses, rest, self.descriptions.get(heading, ""))
        for entry in entries:
            self._block_action(entry)

    def _block_action(self, entry: dict[str, Any]) -> None:
        title = entry["title"]
        if title.casefold() == "standard actions":
            return
        text = "\n".join(entry["paragraphs"]).strip()
        text = re.sub(r"\n{2,}", "\n\n", text)
        name, uses = title, None
        limit = LIMIT_RE.match(title)
        if limit:
            name = limit.group(1).strip()
            pool = self._pool(name, int(limit.group(2)), limit.group(3), text)
            pool["linked"] = True
            uses = f"{pool['uses']} / {pool['recharge'].split(',')[0].lower()}"
        else:
            uses = self._linked_uses(name)
        self.sheet.actions.append(
            {
                "kind": entry["kind"],
                "name": name,
                "category": "Capacité",
                "uses": uses,
                "text": text,
            }
        )

    def _linked_uses(self, name: str) -> str | None:
        own = base_slug(name)
        if own in self.pools:
            self.pools[own]["linked"] = True
            return None
        prefix = base_slug(name.split(":", 1)[0]) if ":" in name else ""
        for key, pool in self.pools.items():
            if prefix and (key == prefix or key.startswith(f"{prefix}-")):
                pool["linked"] = True
                return pool["name"] if pool["uses"] > POOL_THRESHOLD else f"1 {pool['name']}"
        return None

    def _weapons(self) -> None:
        names: dict[int, str] = {}
        for key, value in self.fields.items():
            match = WEAPON_NAME_RE.match(key)
            if match:
                names[int(match.group(1) or 1)] = value
        for index in sorted(names)[:MAX_WEAPONS]:
            bonus = self.get(f"wpn{index} atkbonus")
            damage = self.get(f"wpn{index} damage")
            notes = self.get(f"wpn notes {index}")
            notes = "" if COMPONENTS_RE.match(notes) else notes
            save = _save(bonus)
            self.sheet.actions.append(
                {
                    "kind": "action",
                    "name": names[index],
                    "category": "Attaque",
                    "hit": _modifier(bonus) if save is None else None,
                    "save": save,
                    "damage": french(damage) if damage else None,
                    "text": notes,
                }
            )

    def _spells(self) -> None:
        level: int | None = None
        levels: dict[int, int] = {}
        for key, value in self.ordered:
            if key.startswith("spellheader"):
                level = 0 if "cantrip" in value.casefold() else _level(value)
            elif key.startswith("spellslotheader") and level:
                self._slots(level, value)
            elif (index := _index(key, "spellname")) is not None and level is not None:
                levels.setdefault(index, level)
        attacks = {slug(entry["name"]): entry for entry in self.sheet.actions}
        seen: dict[str, dict[str, Any]] = {}
        for index in sorted(levels)[:MAX_SPELLS]:
            self._spell(index, levels[index], attacks, seen)

    def _slots(self, level: int, header: str) -> None:
        match = SLOT_HEADER_RE.match(header)
        if match is None:
            return
        pact = match.group(2).casefold() == "pact"
        name = (
            f"Emplacements de magie de pacte (niveau {level})"
            if pact
            else f"Emplacements de sort (niveau {level})"
        )
        recharge = "Repos court" if pact else "Repos long"
        self.pools.setdefault(
            slug(name), {"name": name, "uses": int(match.group(1)), "recharge": recharge}
        )

    def _spell(
        self,
        index: int,
        level: int,
        attacks: dict[str, dict[str, Any]],
        seen: dict[str, dict[str, Any]],
    ) -> None:
        raw = self.get(f"spellname{index}")
        ritual = "[r]" in raw.casefold()
        name = re.sub(r"\s*\[[^\]]*\]", "", raw).strip()
        if not name:
            return
        category = "Sort mineur" if level == 0 else f"Sort niv. {level}"
        if ritual:
            category += ", rituel"
        notes = self.get(f"spellnotes{index}")
        free = level > 0 and "1/lr" in notes.casefold().replace(" ", "")
        key = slug(name)
        if free:
            self._pool(f"{name} sans emplacement", 1, "long")["linked"] = True
        if key in attacks:
            attacks[key].update(category=category, range=french(self.get(f"spellrange{index}")))
            return
        if key in seen:
            if free:
                seen[key]["uses"] = "1 fois par repos long sans emplacement"
            return
        save_hit = self.get(f"spellsavehit{index}")
        duration = self.get(f"spellduration{index}")
        cast_time = self.get(f"spellcastingtime{index}")
        text = []
        if cast_time and cast_time.casefold() not in CAST_KINDS:
            text.append(f"Temps d'incantation : {cast_time}")
        if duration and duration.casefold() != "instantaneous":
            text.append(f"Durée : {duration}")
        entry = {
            "kind": CAST_KINDS.get(cast_time.casefold(), "action"),
            "name": name,
            "category": category,
            "hit": _modifier(save_hit),
            "save": _save(save_hit),
            "range": french(self.get(f"spellrange{index}")) or None,
            "uses": "À volonté"
            if level == 0
            else ("1 fois par repos long sans emplacement" if free else None),
            "concentration": duration.casefold().startswith("concentration"),
            "text": "\n\n".join(text),
        }
        seen[key] = entry
        self.sheet.actions.append(entry)

    def _unlinked_pools(self) -> None:
        for pool in self.pools.values():
            linked = pool.pop("linked", False)
            text = pool.pop("text", "")
            if linked or pool["name"].startswith("Emplacements"):
                continue
            self.sheet.actions.append(
                {
                    "kind": "free",
                    "name": pool["name"],
                    "category": "Capacité",
                    "uses": f"{pool['uses']} / {pool['recharge'].split(',')[0].lower()}",
                    "text": text,
                }
            )


def _level(header: str) -> int | None:
    match = LEVEL_RE.search(header)
    return int(match.group(1)) if match else None


def _index(key: str, prefix: str) -> int | None:
    rest = key[len(prefix) :] if key.startswith(prefix) else ""
    return int(rest) if rest.isdigit() else None


def _from_text(reader: PdfReader) -> ParsedSheet:
    text = "\n".join(page.extract_text() or "" for page in reader.pages[:MAX_PAGES])
    stats = {}
    for key, pattern in TEXT_PATTERNS.items():
        match = pattern.search(text)
        if match:
            value = match.group(1).replace("−", "-")
            stats[key] = metric(value) if key == "speed" else value
    return ParsedSheet(stats=stats)


def parse_sheet(data: bytes) -> ParsedSheet:
    if not data.startswith(b"%PDF"):
        raise SheetError("not a PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise SheetError("encrypted PDF")
        widgets = _widgets(reader)
        sheet = _Builder(widgets).build() if widgets else _from_text(reader)
    except (PyPdfError, OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        if isinstance(exc, SheetError):
            raise
        raise SheetError("unreadable PDF") from exc
    return sheet
