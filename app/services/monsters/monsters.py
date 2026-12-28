"""Monster Manual stat blocks (import, browse, stat block view) and DM encounters.

The batch files (`source/monsters/batches/b*.json`, git-ignored) hold the stat blocks as
printed; `import_monsters` stores each one by `key`. Everything rules-related is derived from
the text by `app/services/monsters/monster_rules.py`. An instance plays a Monster Manual
monster or an app stat block (NPCs and roles): `source_of` gives both the same shape.
"""

import json
import random
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.orm import Session, defer, object_session

from app.models import Battle, BattleToken, Encounter, Monster, MonsterInstance, Npc, NpcRole
from app.models import StatBlock as AppStatBlock
from app.services import dice
from app.services.battle import movement
from app.services.battle.battles import active_battle
from app.services.imports import ImportLine
from app.services.monsters import monster_rules as rules

MAX_COPIES = 20
MAX_AMOUNT = 999
NAME_LENGTH = 100
LABEL_LENGTH = 120
NOTES_LENGTH = 300
KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TEXT_FIELDS = (
    "entry",
    "habitat",
    "treasure",
    "size",
    "creature_type",
    "alignment",
    "hit_dice",
    "speed",
    "skills",
    "vulnerabilities",
    "resistances",
    "immunities",
    "gear",
    "senses",
    "languages",
    "legendary_intro",
)
INT_FIELDS = ("ac", "initiative_bonus", "initiative_score", "hp", "xp", "pb")
NOT_IMPORTED = ("description",)
SORTS = {
    "cr": "Challenge Rating",
    "name": "Name",
    "hp": "Hit Points",
    "ac": "Armor Class",
    "type": "Creature Type",
}
MATCH_SORT = "match"
BROWSE_PATH = "/mj/monstres"
PAGE_SIZE = 50
MAX_PAGE = 10_000
MAX_LEVEL = 20
MAX_TOKENS = 8


class MonsterError(ValueError):
    pass


# Import -------------------------------------------------------------------------------------


def monster_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.json")))
        elif path.is_file():
            files.append(path)
    return files


def load_monster_file(path: Path) -> list[Any]:
    """The `monsters` list of a batch file; raises MonsterError on anything unreadable."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MonsterError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("monsters"), list):
        raise MonsterError(f"{path.name}: no 'monsters' list")
    return document["monsters"]


def _check_entries(raw: dict[str, Any], section: str) -> None:
    entries = raw.get(section, [])
    if not isinstance(entries, list):
        raise MonsterError(f"'{section}' must be a list")
    for number, entry in enumerate(entries, 1):
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or not isinstance(entry.get("text"), str)
            or not entry["name"].strip()
        ):
            raise MonsterError(f"{section} entry {number} needs a 'name' and a 'text'")


def prepare_monster(raw: object) -> dict[str, Any]:
    """Check one transcribed stat block and return the columns of its row."""
    if not isinstance(raw, dict):
        raise MonsterError("a monster must be an object")
    key = raw.get("key")
    name = raw.get("name")
    if not isinstance(key, str) or not KEY_RE.match(key) or len(key) > 120:
        raise MonsterError("'key' must be a lowercase slug")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise MonsterError("'name' is required")
    for item in TEXT_FIELDS:
        if not isinstance(raw.get(item, ""), str):
            raise MonsterError(f"'{item}' must be text")
    for item in INT_FIELDS:
        value = raw.get(item)
        if not isinstance(value, int) or isinstance(value, bool):
            raise MonsterError(f"'{item}' must be a whole number")
    if raw.get("xp_lair") is not None and not isinstance(raw.get("xp_lair"), int):
        raise MonsterError("'xp_lair' must be a whole number")
    page = raw.get("page")
    if page is not None and not isinstance(page, int):
        raise MonsterError("'page' must be a whole number")
    try:
        cr_value = rules.cr_value(str(raw.get("cr", "")))
    except ValueError as exc:
        raise MonsterError(str(exc)) from exc
    abilities = raw.get("abilities")
    if not isinstance(abilities, dict):
        raise MonsterError("'abilities' is required")
    for ability in rules.ABILITY_KEYS:
        values = abilities.get(ability)
        if not isinstance(values, dict) or not all(
            isinstance(values.get(part), int) for part in ("score", "mod", "save")
        ):
            raise MonsterError(f"ability '{ability}' needs score, mod and save")
    for section, _ in rules.SECTIONS:
        _check_entries(raw, section)
    data = {item: value for item, value in raw.items() if item not in NOT_IMPORTED}
    for limit, item in ((200, "entry"), (40, "size"), (120, "creature_type"), (120, "alignment")):
        if len(data.get(item, "")) > limit:
            raise MonsterError(f"'{item}' is longer than {limit} characters")
    return {
        "key": key,
        "name": name.strip(),
        "entry": data.get("entry", ""),
        "page": page,
        "size": data.get("size", ""),
        "creature_type": data.get("creature_type", ""),
        "creature_types": rules.creature_types(data.get("creature_type", "")),
        "alignment": data.get("alignment", ""),
        "armor_class": data["ac"],
        "hit_points": data["hp"],
        "hit_dice": data.get("hit_dice", "")[:60],
        "cr": str(raw["cr"]).strip(),
        "cr_value": cr_value,
        "xp": data["xp"],
        "xp_lair": data.get("xp_lair"),
        "proficiency_bonus": data["pb"],
        "habitats": rules.habitats(data.get("habitat", "")),
        "treasure": data.get("treasure", "")[:200],
        "sizes": rules.sizes(data.get("size", "")),
        "speed_modes": rules.speed_modes(data.get("speed", "")),
        "is_legendary": rules.is_legendary(data),
        "is_spellcaster": rules.is_spellcaster(data),
        "search_text": rules.search_text(
            name.strip(), data.get("entry", ""), data.get("creature_type", "")
        ),
        "data": data,
    }


def import_monsters(db: Session, files: list[Path], *, dry_run: bool = False) -> list[ImportLine]:
    """Create or update every stat block of the files by `key` (unchanged rows are left
    alone). A bad file or stat block is reported as failed; the others are still imported."""
    lines: list[ImportLine] = []
    seen: dict[str, str] = {}
    existing = {monster.key: monster for monster in db.scalars(select(Monster))}
    for path in files:
        try:
            raws = load_monster_file(path)
        except MonsterError as exc:
            lines.append(ImportLine("failed", path.name, str(exc)))
            continue
        for number, raw in enumerate(raws, 1):
            label = raw.get("name") if isinstance(raw, dict) else None
            label = f"{label or f'monster {number}'} ({path.name})"
            try:
                values = prepare_monster(raw)
            except MonsterError as exc:
                lines.append(ImportLine("failed", label, str(exc)))
                continue
            key = values["key"]
            if key in seen:
                lines.append(ImportLine("failed", label, f"key '{key}' already in {seen[key]}"))
                continue
            seen[key] = path.name
            values["source"] = path.name
            row = existing.get(key)
            if row is None:
                db.add(Monster(**values))
                lines.append(ImportLine("created", label, f"CR {values['cr']}"))
                continue
            if all(getattr(row, column) == value for column, value in values.items()):
                lines.append(ImportLine("unchanged", label, ""))
                continue
            for column, value in values.items():
                setattr(row, column, value)
            lines.append(ImportLine("updated", label, f"CR {values['cr']}"))
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return lines


# Browse -------------------------------------------------------------------------------------


def _cr_param(value: str | None) -> float | None:
    try:
        return rules.cr_value(value) if value else None
    except ValueError:
        return None


def _values(params: Mapping[str, object], key: str) -> list[str]:
    """Every value of a query parameter, from a multi-dict or from a plain mapping."""
    getlist = getattr(params, "getlist", None)
    if getlist is not None:
        return [str(value) for value in getlist(key)]
    value = params.get(key)
    if value is None:
        return []
    return [str(item) for item in value] if isinstance(value, (list, tuple)) else [str(value)]


def _first(params: Mapping[str, object], key: str) -> str:
    values = _values(params, key)
    return values[0].strip() if values else ""


def _known(params: Mapping[str, object], key: str, known: tuple[str, ...]) -> tuple[str, ...]:
    asked = {value.strip() for value in _values(params, key)}
    return tuple(name for name in known if name in asked)


def _cr_label(value: str) -> str:
    text = rules.normalize(value).strip()[:10]
    return text if _cr_param(text) is not None else ""


def _level_range(level: int) -> tuple[str, str]:
    """Challenge Ratings worth a look for a party of this level: a quarter of it to two above."""
    low = "1/4" if level < 2 else "1/2" if level < 4 else str(level // 4)
    return low, str(level + 2)


def _like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def cr_tier(value: float) -> int:
    """Colour tier of a Challenge Rating: 0-4, 5-10, 11-16, 17 and above."""
    return 1 if value < 5 else 2 if value < 11 else 3 if value < 17 else 4


@dataclass(frozen=True)
class Chip:
    label: str
    href: str


@dataclass(frozen=True)
class SortLink:
    key: str
    label: str
    href: str
    current: bool
    descending: bool


@dataclass(frozen=True)
class Filters:
    q: str = ""
    types: tuple[str, ...] = ()
    habitats: tuple[str, ...] = ()
    sizes: tuple[str, ...] = ()
    moves: tuple[str, ...] = ()
    cr_min: str = ""
    cr_max: str = ""
    level: int | None = None
    legendary: bool = False
    lair: bool = False
    caster: bool = False
    sort: str = "cr"
    explicit_sort: bool = False
    descending: bool = False
    page: int = 1

    @classmethod
    def parse(cls, params: Mapping[str, object]) -> "Filters":
        """Read the query string; unknown or invalid values are dropped."""
        q = " ".join(_first(params, "q").split())[:100]
        cr_min, cr_max = _cr_label(_first(params, "cr_min")), _cr_label(_first(params, "cr_max"))
        if cr_min and cr_max and _cr_param(cr_min) > _cr_param(cr_max):  # type: ignore[operator]
            cr_min, cr_max = cr_max, cr_min
        level = _first(params, "niveau")
        sort = _first(params, "tri")
        explicit = sort in SORTS or (sort == MATCH_SORT and bool(q))
        if not explicit:
            sort = MATCH_SORT if q else "cr"
        page = _first(params, "page")
        return cls(
            q=q,
            types=_known(params, "type", rules.CREATURE_TYPES),
            habitats=_known(params, "habitat", rules.HABITATS),
            sizes=_known(params, "taille", rules.SIZES),
            moves=_known(params, "deplacement", rules.SPEED_MODES),
            cr_min=cr_min,
            cr_max=cr_max,
            level=int(level) if level.isdigit() and 1 <= int(level) <= MAX_LEVEL else None,
            legendary=_first(params, "legendaire") == "1",
            lair=_first(params, "antre") == "1",
            caster=_first(params, "lanceur") == "1",
            sort=sort,
            explicit_sort=explicit,
            descending=_first(params, "ordre") == "desc" and sort != MATCH_SORT,
            page=min(int(page), MAX_PAGE) if page.isdigit() and int(page) >= 1 else 1,
        )

    @property
    def cr_range(self) -> tuple[str, str]:
        """Challenge Rating bounds as printed; the party level fills the ones left empty."""
        low, high = self.cr_min, self.cr_max
        if self.level is not None:
            level_low, level_high = _level_range(self.level)
            low, high = low or level_low, high or level_high
        return low, high

    def _filter_pairs(self) -> list[tuple[str, str, str]]:
        """(parameter, value, chip label) of every active filter, in display order."""
        pairs: list[tuple[str, str, str]] = []
        if self.q:
            pairs.append(("q", self.q, f"“{self.q}”"))
        pairs.extend(("type", name, name) for name in self.types)
        pairs.extend(("habitat", name, name) for name in self.habitats)
        pairs.extend(("taille", name, name) for name in self.sizes)
        pairs.extend(("deplacement", name, name) for name in self.moves)
        if self.level is not None:
            low, high = _level_range(self.level)
            pairs.append(("niveau", str(self.level), f"Party level {self.level} (CR {low}–{high})"))
        if self.cr_min:
            pairs.append(("cr_min", self.cr_min, f"CR {self.cr_min} or more"))
        if self.cr_max:
            pairs.append(("cr_max", self.cr_max, f"CR {self.cr_max} or less"))
        if self.legendary:
            pairs.append(("legendaire", "1", "Legendary"))
        if self.lair:
            pairs.append(("antre", "1", "Has a lair"))
        if self.caster:
            pairs.append(("lanceur", "1", "Spellcaster"))
        return pairs

    def _sort_pairs(self) -> list[tuple[str, str]]:
        pairs = [("tri", self.sort)] if self.explicit_sort else []
        return pairs + ([("ordre", "desc")] if self.descending else [])

    @staticmethod
    def _url(pairs: list[tuple[str, str]]) -> str:
        return f"{BROWSE_PATH}?{urlencode(pairs)}" if pairs else BROWSE_PATH

    @property
    def active(self) -> bool:
        return bool(self._filter_pairs())

    @property
    def facet_count(self) -> int:
        """Active filters other than the name search."""
        return sum(1 for key, _, _ in self._filter_pairs() if key != "q")

    @property
    def clear_url(self) -> str:
        return self._url(self._sort_pairs())

    @property
    def chips(self) -> list[Chip]:
        """One removable chip per active filter: its link is this page without that filter."""
        pairs = self._filter_pairs()
        sort = self._sort_pairs()
        chips = []
        for index, (key, _, label) in enumerate(pairs):
            kept = [(k, v) for i, (k, v, _) in enumerate(pairs) if i != index]
            drops_sort = key == "q" and self.sort == MATCH_SORT
            chips.append(Chip(label, self._url(kept if drops_sort else kept + sort)))
        return chips

    @property
    def sort_links(self) -> list[SortLink]:
        """A link per sort; the current one flips its direction."""
        filters = [(key, value) for key, value, _ in self._filter_pairs()]
        labels = ({MATCH_SORT: "Best match"} if self.q else {}) | SORTS
        links = []
        for key, label in labels.items():
            current = key == self.sort
            flip = current and not self.descending and key != MATCH_SORT
            pairs = [*filters, ("tri", key)] + ([("ordre", "desc")] if flip else [])
            links.append(
                SortLink(key, label, self._url(pairs), current, current and self.descending)
            )
        return links

    def page_url(self, page: int) -> str:
        filters = [(key, value) for key, value, _ in self._filter_pairs()]
        return self._url([*filters, *self._sort_pairs(), ("page", str(page))])


def _conditions(filters: Filters) -> list[Any]:
    """Facets are ANDed together; the values picked inside one facet are ORed."""
    conditions: list[Any] = []
    for token in rules.fold(filters.q).split()[:MAX_TOKENS]:
        conditions.append(Monster.search_text.like(f"%{_like(token)}%", escape="\\"))
    for column, names in (
        (Monster.creature_types, filters.types),
        (Monster.habitats, filters.habitats),
        (Monster.sizes, filters.sizes),
        (Monster.speed_modes, filters.moves),
    ):
        if names:
            conditions.append(or_(*(column.contains([name]) for name in names)))
    low, high = (_cr_param(bound) for bound in filters.cr_range)
    if low is not None:
        conditions.append(Monster.cr_value >= low)
    if high is not None:
        conditions.append(Monster.cr_value <= high)
    if filters.legendary:
        conditions.append(Monster.is_legendary.is_(True))
    if filters.lair:
        conditions.append(Monster.xp_lair.is_not(None))
    if filters.caster:
        conditions.append(Monster.is_spellcaster.is_(True))
    return conditions


def _match_rank(q: str) -> ColumnElement[int]:
    """Exact name first, then names starting with the search, then names holding every word."""
    folded = rules.fold(q)
    whole = _like(folded)
    name = func.split_part(Monster.search_text, "\n", 1)
    in_name = and_(
        *(name.like(f"%{_like(token)}%", escape="\\") for token in folded.split()[:MAX_TOKENS])
    )
    return case(
        (name == folded, 0),
        (name.like(f"{whole}%", escape="\\"), 1),
        (in_name, 2),
        else_=3,
    )


def _ordering(filters: Filters) -> list[Any]:
    name = Monster.search_text
    if filters.sort == MATCH_SORT:
        return [_match_rank(filters.q), Monster.cr_value, name, Monster.id]
    column = {
        "cr": Monster.cr_value,
        "hp": Monster.hit_points,
        "ac": Monster.armor_class,
        "type": func.lower(Monster.creature_type),
        "name": name,
    }[filters.sort]
    first = column.desc() if filters.descending else column.asc()
    return [first, name, Monster.id] if filters.sort != "name" else [first, Monster.id]


@dataclass(frozen=True)
class Group:
    label: str
    count: int


@dataclass(frozen=True)
class Row:
    monster: Monster
    tier: int
    group: Group | None = None

    @property
    def ctype(self) -> str:
        types = self.monster.creature_types or []
        return types[0] if types else ""


@dataclass(frozen=True)
class Results:
    rows: list[Row]
    matching: int
    page: int
    pages: int
    next_url: str | None

    @property
    def shown(self) -> int:
        return min(self.page * PAGE_SIZE, self.matching)


def _group_key(filters: Filters) -> ColumnElement[str] | None:
    if filters.sort == "cr":
        return Monster.cr
    if filters.sort == "name":
        return func.upper(func.left(Monster.search_text, 1))
    return None


def _group_of(filters: Filters, monster: Monster) -> str:
    return monster.cr if filters.sort == "cr" else (monster.search_text or monster.name)[:1].upper()


def browse(db: Session, filters: Filters) -> Results:
    """One page of the catalogue (without the stat block text). A page past the end is the
    last one. Sorted by Challenge Rating or by name, a row that opens a group carries it."""
    conditions = _conditions(filters)
    matching = db.scalar(select(func.count()).select_from(Monster).where(*conditions)) or 0
    pages = max(1, -(-matching // PAGE_SIZE))
    page = min(filters.page, pages)
    start = (page - 1) * PAGE_SIZE
    lead = 1 if start else 0
    found = list(
        db.scalars(
            select(Monster)
            .options(defer(Monster.data))
            .where(*conditions)
            .order_by(*_ordering(filters))
            .offset(start - lead)
            .limit(PAGE_SIZE + lead)
        )
    )
    previous = found.pop(0) if lead and found else None
    group_key = _group_key(filters)
    counts: dict[str, int] = {}
    if group_key is not None and found:
        counts = {
            key: count
            for key, count in db.execute(
                select(group_key, func.count()).where(*conditions).group_by(group_key)
            )
        }
    rows = []
    last = _group_of(filters, previous) if previous is not None and counts else None
    for monster in found:
        group = None
        if counts:
            key = _group_of(filters, monster)
            if key != last:
                label = f"Challenge {key}" if filters.sort == "cr" else key
                group = Group(label, counts.get(key, 0))
            last = key
        rows.append(Row(monster, cr_tier(monster.cr_value), group))
    next_url = filters.page_url(page + 1) if page < pages else None
    return Results(rows, matching, page, pages, next_url)


@dataclass(frozen=True)
class Option:
    value: str
    count: int


@dataclass(frozen=True)
class FilterOptions:
    types: list[Option]
    habitats: list[Option]
    sizes: list[Option]
    moves: list[Option]
    crs: list[str]
    total: int


_options_cache: tuple[tuple[int, Any], FilterOptions] | None = None


def _counted(counts: dict[str, int], known: tuple[str, ...]) -> list[Option]:
    extra = sorted(name for name in counts if name not in known)
    return [Option(name, counts[name]) for name in (*known, *extra) if counts.get(name)]


def filter_options(db: Session) -> FilterOptions:
    """Values the catalogue holds for each facet, with their number of stat blocks. Kept in
    memory until the table changes (row count or latest update)."""
    global _options_cache
    signature = tuple(db.execute(select(func.count(), func.max(Monster.updated_at))).one())
    if _options_cache is not None and _options_cache[0] == signature:
        return _options_cache[1]
    facets: tuple[dict[str, int], ...] = ({}, {}, {}, {})
    crs: dict[str, float] = {}
    rows = db.execute(
        select(
            Monster.creature_types,
            Monster.habitats,
            Monster.sizes,
            Monster.speed_modes,
            Monster.cr,
            Monster.cr_value,
        )
    )
    total = 0
    for *lists, cr, value in rows:
        total += 1
        crs[cr] = value
        for counts, names in zip(facets, lists, strict=True):
            for name in names or []:
                counts[name] = counts.get(name, 0) + 1
    options = FilterOptions(
        _counted(facets[0], rules.CREATURE_TYPES),
        _counted(facets[1], rules.HABITATS),
        _counted(facets[2], rules.SIZES),
        _counted(facets[3], rules.SPEED_MODES),
        sorted(crs, key=lambda cr: crs[cr]),
        total,
    )
    _options_cache = (signature, options)
    return options


def get_monster(db: Session, key: str) -> Monster | None:
    return db.scalar(select(Monster).where(Monster.key == key))


def find_monster(db: Session, text: str) -> Monster | None:
    """A monster by key or by exact name (case-insensitive)."""
    value = " ".join((text or "").split())
    if not value:
        return None
    return get_monster(db, value) or db.scalar(
        select(Monster).where(func.lower(Monster.name) == value.lower()).limit(1)
    )


def quick_search(db: Session, q: str, limit: int = 12) -> list[tuple[int, Monster]]:
    """The first monsters for a few typed letters, best match first, each with its rank
    (`_match_rank`), without their stat block text."""
    q = " ".join((q or "").split())[:100]
    if not q:
        return []
    rank = _match_rank(q)
    rows = db.execute(
        select(rank, Monster)
        .options(defer(Monster.data))
        .where(*_conditions(Filters(q=q)))
        .order_by(rank, Monster.cr_value, Monster.search_text, Monster.id)
        .limit(limit)
    )
    return [(position, monster) for position, monster in rows]


def recent_monsters(db: Session, limit: int = 8) -> list[Monster]:
    """The monsters used last in any encounter, latest first."""
    latest = (
        select(MonsterInstance.monster_id, func.max(MonsterInstance.id).label("last"))
        .where(MonsterInstance.monster_id.is_not(None))
        .group_by(MonsterInstance.monster_id)
        .order_by(func.max(MonsterInstance.id).desc())
        .limit(limit)
        .subquery()
    )
    return list(
        db.scalars(
            select(Monster)
            .options(defer(Monster.data))
            .join(latest, latest.c.monster_id == Monster.id)
            .order_by(latest.c.last.desc())
        )
    )


def monster_names(db: Session) -> list[str]:
    return list(db.scalars(select(Monster.name).order_by(func.lower(Monster.name))))


# Stat block view ----------------------------------------------------------------------------


METRIC_SPEED_RE = re.compile(r"[\d.,]+ m \((\d+ ft\b\.?)\)")
SAVE_BONUS_RE = re.compile(r"\b([A-Za-z]{3})\s*([+-]\d+)")
FRENCH_ABILITIES = {"for": "str", "sag": "wis"}  # a few stat blocks keep the French short names


@dataclass(frozen=True)
class Source:
    """What an instance plays, in one shape: a Monster Manual monster or an app stat block."""

    name: str
    size: str
    creature_type: str
    alignment: str
    armor_class: int
    hit_points: int
    cr: str
    xp: int
    challenge: str
    data: dict[str, Any]


def _challenge(monster: Monster) -> str:
    xp = f"XP {monster.xp:,}"
    if monster.xp_lair is not None:
        xp += f", or {monster.xp_lair:,} in lair"
    return f"{monster.cr} ({xp}; PB {rules.signed(monster.proficiency_bonus)})"


def stat_block_data(block: AppStatBlock) -> dict[str, Any]:
    """An app stat block (NPC, role) in the shape of a Monster Manual one. The modifiers come
    from the scores; a Saving Throw is the printed bonus when there is one."""
    bonuses = {
        FRENCH_ABILITIES.get(name.lower(), name.lower()): int(bonus)
        for name, bonus in SAVE_BONUS_RE.findall(rules.normalize(block.saves).split("(")[0])
    }
    scores = [*(block.abilities or []), *[10] * len(rules.ABILITY_KEYS)]
    abilities = {}
    for key, score in zip(rules.ABILITY_KEYS, scores, strict=False):
        mod = (int(score) - 10) // 2
        abilities[key] = {"score": int(score), "mod": mod, "save": bonuses.get(key, mod)}
    immunities = [line for line in (block.immunities, block.condition_immunities) if line]
    note = re.search(r"\(([^()]*)\)", block.saves)
    return {
        "name": block.name,
        "ac": block.armor_class or 10,
        "hp": block.hit_points or 1,
        "hit_dice": block.hit_dice,
        "speed": METRIC_SPEED_RE.sub(r"\1", block.speed),
        "abilities": abilities,
        "initiative_bonus": abilities["dex"]["mod"],
        "saves_note": note.group(1) if note else "",
        "skills": block.skills,
        "vulnerabilities": block.vulnerabilities,
        "resistances": block.resistances,
        "immunities": "; ".join(immunities),
        "senses": block.senses,
        "languages": block.languages,
        "traits": block.traits,
        "actions": block.actions,
        "bonus_actions": block.bonus_actions,
        "reactions": block.reactions,
    }


def monster_source(monster: Monster) -> Source:
    return Source(
        name=monster.name,
        size=monster.size,
        creature_type=monster.creature_type,
        alignment=monster.alignment,
        armor_class=monster.armor_class,
        hit_points=monster.hit_points,
        cr=monster.cr,
        xp=monster.xp,
        challenge=_challenge(monster),
        data=monster.data or {},
    )


def stat_block_source(block: AppStatBlock) -> Source:
    data = stat_block_data(block)
    return Source(
        name=block.name,
        size=block.size,
        creature_type=block.creature_type,
        alignment=block.alignment,
        armor_class=data["ac"],
        hit_points=data["hp"],
        cr=block.challenge,
        xp=0,
        challenge=block.challenge or "not set",
        data=data,
    )


def source_of(instance: MonsterInstance) -> Source:
    if instance.stat_block is not None:
        return stat_block_source(instance.stat_block)
    if instance.monster is None:
        raise MonsterError("This creature has no stat block.")
    return monster_source(instance.monster)


@dataclass(frozen=True)
class AbilityView:
    key: str
    name: str
    abbreviation: str
    score: int
    mod: int
    save: int

    @property
    def mod_text(self) -> str:
        return rules.signed(self.mod)

    @property
    def save_text(self) -> str:
        return rules.signed(self.save)


@dataclass(frozen=True)
class SectionView:
    key: str
    title: str
    entries: list[rules.EntryRules]


@dataclass(frozen=True)
class StatBlock:
    monster: Monster | Source
    data: dict[str, Any]
    abilities: list[AbilityView]
    skills: list[tuple[str, int]]
    sections: list[SectionView]
    legendary_intro: tuple[rules.Segment, ...]
    legendary: rules.Legendary | None
    initiative: int
    initiative_score: int
    hit_dice_roll: str
    challenge: str
    has_lair: bool

    def line(self, key: str) -> str:
        return str(self.data.get(key) or "")

    @property
    def initiative_text(self) -> str:
        return rules.signed(self.initiative)

    @property
    def skill_rolls(self) -> list[tuple[str, str]]:
        return [(name, rules.signed(bonus)) for name, bonus in self.skills]


def stat_block(monster: Monster | Source) -> StatBlock:
    data = monster.data or {}
    raw_abilities = data.get("abilities") or {}
    abilities = []
    for key in rules.ABILITY_KEYS:
        values = raw_abilities.get(key) or {}
        abilities.append(
            AbilityView(
                key,
                rules.ABILITY_NAMES[key],
                key.upper(),
                int(values.get("score", 10)),
                int(values.get("mod", 0)),
                int(values.get("save", values.get("mod", 0))),
            )
        )
    entries = rules.entries_of(data)
    sections = [
        SectionView(key, title, entries[key]) for key, title in rules.SECTIONS if entries[key]
    ]
    hit_dice = rules.dice_expression(str(data.get("hit_dice") or ""))
    try:
        dice.parse(hit_dice)
    except dice.DiceError:
        hit_dice = ""
    intro = str(data.get("legendary_intro") or "")
    return StatBlock(
        monster=monster,
        data=data,
        abilities=abilities,
        skills=rules.parse_skills(str(data.get("skills") or "")),
        sections=sections,
        legendary_intro=tuple(rules.segments(intro)),
        legendary=rules.parse_legendary(intro),
        initiative=int(data.get("initiative_bonus") or 0),
        initiative_score=int(data.get("initiative_score") or 0),
        hit_dice_roll=hit_dice,
        challenge=monster.challenge if isinstance(monster, Source) else _challenge(monster),
        has_lair=rules.has_lair_values(data),
    )


# Encounters ---------------------------------------------------------------------------------


def owning_battle(db: Session, encounter_id: int) -> Battle | None:
    """The battle that owns this encounter (None: a prepared encounter)."""
    return db.scalar(select(Battle).where(Battle.encounter_id == encounter_id))


def prepared_encounters(db: Session) -> list[Encounter]:
    """The encounters no battle owns: reusable rosters."""
    owned = select(Battle.encounter_id).where(Battle.encounter_id.is_not(None))
    return list(
        db.scalars(
            select(Encounter)
            .where(Encounter.id.not_in(owned))
            .order_by(Encounter.created_at.desc(), Encounter.id)
        )
    )


def _name(name: str) -> str:
    value = " ".join((name or "").split())
    if not value:
        raise MonsterError("Enter a name for the encounter.")
    if len(value) > NAME_LENGTH:
        raise MonsterError(f"The name is longer than {NAME_LENGTH} characters.")
    return value


def default_encounter_name(db: Session) -> str:
    count = db.scalar(select(func.count()).select_from(Encounter)) or 0
    return f"Encounter {count + 1}"


def create_encounter(db: Session, name: str) -> Encounter:
    encounter = Encounter(name=_name(name))
    db.add(encounter)
    db.flush()
    return encounter


def rename_encounter(encounter: Encounter, name: str) -> None:
    encounter.name = _name(name)


def add_monsters(
    db: Session,
    encounter: Encounter,
    monster: Monster | AppStatBlock,
    count: int,
    base: str = "",
) -> list[MonsterInstance]:
    """Add `count` copies labelled `<name> N`, numbered after the copies already there. `base`
    replaces the printed name; a single copy keeps it bare when it is free."""
    if not 1 <= count <= MAX_COPIES:
        raise MonsterError(f"Add from 1 to {MAX_COPIES} copies at a time.")
    name = " ".join(base.split())[: LABEL_LENGTH - 5] or monster.name
    pattern = re.compile(rf"^{re.escape(name)} (\d+)$")
    numbers = [
        int(match.group(1))
        for instance in encounter.instances
        if (match := pattern.match(instance.label))
    ]
    taken = {instance.label for instance in encounter.instances}
    if name in taken:
        numbers.append(1)
    block = monster if isinstance(monster, AppStatBlock) else None
    hit_points = (block.hit_points or 1) if block is not None else monster.hit_points or 0
    position = max((instance.position for instance in encounter.instances), default=-1) + 1
    start = max(numbers, default=0) + 1
    added = []
    number = start
    for _ in range(count):
        while f"{name} {number}" in taken:
            number += 1
        label = f"{name} {number}"[:LABEL_LENGTH]
        if base and count == 1 and name not in taken:
            label = name
        taken.add(label)
        instance = MonsterInstance(
            monster=None if block is not None else monster,
            stat_block=block,
            label=label,
            position=position,
            max_hp=hit_points,
            current_hp=hit_points,
            temp_hp=0,
            uses={},
        )
        encounter.instances.append(instance)
        added.append(instance)
        position += 1
        number += 1
    db.flush()
    return added


@dataclass(frozen=True)
class PoolState:
    pool: rules.Pool
    used: int
    total: int

    @property
    def key(self) -> str:
        return self.pool.key

    @property
    def left(self) -> int:
        return max(self.total - self.used, 0)

    @property
    def spent(self) -> bool:
        return self.left == 0

    @property
    def text(self) -> str:
        if self.pool.kind == "recharge":
            return "Spent" if self.spent else "Ready"
        if self.pool.kind == "rest":
            return "Spent" if self.spent else "Ready"
        return f"{self.left} / {self.total} left"


def _pools(instance: MonsterInstance) -> list[rules.Pool]:
    return rules.pools_of(source_of(instance).data)


def _pool(instance: MonsterInstance, key: str) -> rules.Pool:
    for pool in _pools(instance):
        if pool.key == key:
            return pool
    raise MonsterError("This ability has no limited uses.")


def _used(instance: MonsterInstance, pool: rules.Pool) -> int:
    value = (instance.uses or {}).get(pool.key, 0)
    total = pool.total(in_lair=instance.in_lair)
    return min(max(int(value), 0), total) if isinstance(value, int) else 0


def _set_used(instance: MonsterInstance, pool: rules.Pool, used: int) -> None:
    uses = dict(instance.uses or {})
    if used:
        uses[pool.key] = used
    else:
        uses.pop(pool.key, None)
    instance.uses = uses


def pool_states(instance: MonsterInstance) -> list[PoolState]:
    return [
        PoolState(pool, _used(instance, pool), pool.total(in_lair=instance.in_lair))
        for pool in _pools(instance)
    ]


def _amount(amount: int) -> int:
    if not 1 <= amount <= MAX_AMOUNT:
        raise MonsterError(f"Enter a number from 1 to {MAX_AMOUNT}.")
    return amount


def _hp(instance: MonsterInstance) -> str:
    return f"{instance.current_hp} / {instance.max_hp} HP"


def _mark_token(instance: MonsterInstance, *, defeated: bool) -> None:
    token = instance.battle_token
    if token is None:
        return
    if defeated:
        movement.take_off_map(token)
    token.defeated = defeated


def set_defeated(instance: MonsterInstance, *, defeated: bool) -> str:
    instance.defeated = defeated
    _mark_token(instance, defeated=defeated)
    return (
        f"{instance.label} is defeated." if defeated else f"{instance.label} is back in the fight."
    )


def take_damage(instance: MonsterInstance, amount: int) -> str:
    amount = _amount(amount)
    absorbed = min(instance.temp_hp, amount)
    instance.temp_hp -= absorbed
    instance.current_hp = max(instance.current_hp - (amount - absorbed), 0)
    detail = f" ({absorbed} absorbed by Temporary Hit Points)" if absorbed else ""
    message = f"{instance.label} took {amount} damage{detail}: {_hp(instance)}."
    if instance.concentration:
        message += " " + _concentration_after_damage(instance, amount)
    if instance.current_hp == 0 and not instance.defeated:
        message += " " + set_defeated(instance, defeated=True)
    return message


# Concentration of a monster (0066, DM only). Same rules as the characters' (`characters/heroics`):
# the DC is `min(30, max(10, damage // 2))`, 0 Hit Points ends it, so does a Long Rest.
CONCENTRATION_LENGTH = 120


def concentration_dc(damage: int) -> int:
    return min(30, max(10, damage // 2))


def _concentration_after_damage(instance: MonsterInstance, amount: int) -> str:
    if instance.current_hp == 0:
        return _end_concentration(instance, "0 Hit Points")
    instance.concentration_dc = concentration_dc(amount)
    return (
        f"Concentration on {instance.concentration}: "
        f"Constitution Saving Throw, DC {instance.concentration_dc}."
    )


def _end_concentration(instance: MonsterInstance, why: str = "") -> str:
    held = instance.concentration
    instance.concentration = ""
    instance.concentration_dc = None
    return f"{instance.label}'s Concentration on {held} ends{f' ({why})' if why else ''}."


def set_concentration(instance: MonsterInstance, text: str) -> str:
    """Mark what the creature concentrates on (free text or one of its spells); empty = end."""
    value = " ".join((text or "").split())
    if len(value) > CONCENTRATION_LENGTH:
        raise MonsterError(f"Write at most {CONCENTRATION_LENGTH} characters.")
    if not value:
        if not instance.concentration:
            raise MonsterError(f"{instance.label} is not concentrating.")
        return _end_concentration(instance)
    previous = instance.concentration
    instance.concentration = value
    instance.concentration_dc = None
    ended = f"Concentration on {previous} ends. " if previous and previous != value else ""
    return f"{ended}{instance.label} is concentrating on {value}."


def answer_concentration(instance: MonsterInstance, *, kept: bool) -> str:
    """The DM rolled the Constitution Saving Throw: Kept or Lost."""
    if not instance.concentration:
        raise MonsterError(f"{instance.label} is not concentrating.")
    if kept:
        instance.concentration_dc = None
        return f"{instance.label} keeps Concentration on {instance.concentration}."
    return _end_concentration(instance, "failed save")


def spell_names(instance: MonsterInstance) -> list[str]:
    """The spells of its Spellcasting entries, printed order, for the Concentration field."""
    names: list[str] = []
    for entries in rules.entries_of(source_of(instance).data).values():
        for entry in entries:
            if entry.spellcasting is None:
                continue
            for group in entry.spellcasting.groups:
                names.extend(spell.base for spell in group.spells if spell.base not in names)
    return names


def heal(instance: MonsterInstance, amount: int) -> str:
    amount = _amount(amount)
    instance.current_hp = min(instance.current_hp + amount, instance.max_hp)
    message = f"{instance.label} regained {amount} Hit Points: {_hp(instance)}."
    if instance.defeated and instance.current_hp > 0:
        message += " " + set_defeated(instance, defeated=False)
    return message


def set_temp_hp(instance: MonsterInstance, amount: int) -> str:
    if not 0 <= amount <= MAX_AMOUNT:
        raise MonsterError(f"Enter a number from 0 to {MAX_AMOUNT}.")
    instance.temp_hp = amount
    if amount:
        return f"{instance.label} has {amount} Temporary Hit Points."
    return f"{instance.label} has no Temporary Hit Points."


def spend(instance: MonsterInstance, key: str) -> str:
    pool = _pool(instance, key)
    total = pool.total(in_lair=instance.in_lair)
    used = _used(instance, pool)
    if used >= total:
        raise MonsterError(f"{pool.label}: no use left.")
    _set_used(instance, pool, used + 1)
    if pool.kind in {"recharge", "rest"}:
        return f"{instance.label} used {pool.label}."
    if pool.kind == "legendary":
        return f"{instance.label} took a Legendary Action: {total - used - 1} / {total} left."
    return f"{instance.label} used {pool.label}: {total - used - 1} / {total} left."


def restore(instance: MonsterInstance, key: str) -> str:
    pool = _pool(instance, key)
    total = pool.total(in_lair=instance.in_lair)
    used = _used(instance, pool)
    if used <= 0:
        raise MonsterError(f"{pool.label} is already fully available.")
    _set_used(instance, pool, used - 1)
    if pool.kind in {"recharge", "rest"}:
        return f"{instance.label}: {pool.label} is available again."
    if pool.kind == "legendary":
        return f"{instance.label}: Legendary Actions {total - used + 1} / {total} left."
    return f"{instance.label}: {pool.label} {total - used + 1} / {total} left."


@dataclass(frozen=True)
class RechargeRoll:
    pool: rules.Pool
    value: int
    recharged: bool

    @property
    def text(self) -> str:
        outcome = "recharged" if self.recharged else "still spent"
        return f"{self.pool.label} (Recharge {_range(self.pool)}): rolled {self.value}, {outcome}."


def _range(pool: rules.Pool) -> str:
    low = pool.recharge_min or 6
    return "6" if low == 6 else f"{low}-6"


def _roll_recharge(instance: MonsterInstance, pool: rules.Pool, rng: random.Random) -> RechargeRoll:
    value = rng.randint(1, 6)
    recharged = value >= (pool.recharge_min or 6)
    if recharged:
        _set_used(instance, pool, 0)
    return RechargeRoll(pool, value, recharged)


def roll_recharge(instance: MonsterInstance, key: str, rng: random.Random) -> str:
    pool = _pool(instance, key)
    if pool.kind != "recharge":
        raise MonsterError(f"{pool.label} does not recharge on a die.")
    if _used(instance, pool) == 0:
        raise MonsterError(f"{pool.label} is ready: nothing to roll.")
    return f"{instance.label}: {_roll_recharge(instance, pool, rng).text}"


@dataclass
class TurnReport:
    message: str
    details: list[str] = field(default_factory=list)


def start_turn(instance: MonsterInstance, rng: random.Random) -> TurnReport:
    """Start of the monster's turn: Legendary Action Uses come back and every spent Recharge
    ability rolls its d6."""
    details = []
    for pool in _pools(instance):
        if pool.kind == "legendary" and _used(instance, pool):
            _set_used(instance, pool, 0)
            details.append(f"{pool.label}: all {pool.total(in_lair=instance.in_lair)} regained.")
        elif pool.kind == "recharge" and _used(instance, pool):
            details.append(_roll_recharge(instance, pool, rng).text)
    message = f"Start of {instance.label}'s turn."
    if not details:
        message += " Nothing to recharge."
    return TurnReport(message, details)


def long_rest(instance: MonsterInstance) -> str:
    instance.current_hp = instance.max_hp
    instance.temp_hp = 0
    instance.uses = {}
    instance.concentration = ""
    instance.concentration_dc = None
    if instance.defeated:
        set_defeated(instance, defeated=False)
    return f"{instance.label} finished a Long Rest: {_hp(instance)}, every use regained."


def set_lair(instance: MonsterInstance, *, in_lair: bool) -> str:
    instance.in_lair = in_lair
    return f"{instance.label} is {'in' if in_lair else 'out of'} its lair."


def set_notes(instance: MonsterInstance, text: str) -> str:
    value = " ".join((text or "").split())
    if len(value) > NOTES_LENGTH:
        raise MonsterError(f"Notes are limited to {NOTES_LENGTH} characters.")
    instance.notes = value
    return f"Notes of {instance.label} saved."


def enemy_tokens(db: Session) -> tuple[Battle | None, list[BattleToken]]:
    battle = active_battle(db)
    if battle is None:
        return None, []
    return battle, [token for token in battle.tokens if token.character_id is None]


def link_token(db: Session, instance: MonsterInstance, token_id: int | None) -> str:
    """Tie an instance of a PREPARED encounter to an enemy token (a battle's own encounter has
    one token per creature, made by `battle_monsters`)."""
    owner = owning_battle(db, instance.encounter_id)
    if owner is not None:
        raise MonsterError(f"{instance.label} already has its token in {owner.name}.")
    if token_id is None:
        instance.battle_token = None
        return f"{instance.label} is no longer linked to a battle token."
    _, tokens = enemy_tokens(db)
    token = next((token for token in tokens if token.id == token_id), None)
    if token is None:
        raise MonsterError("This token is not an enemy of the running battle.")
    linked = db.scalar(
        select(MonsterInstance).where(
            MonsterInstance.battle_token_id == token.id, MonsterInstance.id != instance.id
        )
    )
    if linked is not None:
        raise MonsterError(f"This token already plays {linked.label}.")
    instance.battle_token = token
    if instance.defeated:
        _mark_token(instance, defeated=True)
    return f"{instance.label} is linked to the token {token.label}."


# Encounter view -----------------------------------------------------------------------------


@dataclass(frozen=True)
class InstanceView:
    """One instance of an encounter. The roster only reads HP; the stat block and counters are
    parsed on first use (for the selected instance)."""

    instance: MonsterInstance

    @cached_property
    def source(self) -> Source:
        return source_of(self.instance)

    @cached_property
    def sheet(self) -> StatBlock:
        return stat_block(self.source)

    @cached_property
    def page_url(self) -> str:
        """The page that prints the whole stat block (for the selected instance)."""
        if self.instance.monster is not None:
            return f"{BROWSE_PATH}/{self.instance.monster.key}"
        return fiche_url(self.instance)

    @cached_property
    def pools(self) -> list[PoolState]:
        return pool_states(self.instance)

    @cached_property
    def by_entry(self) -> dict[tuple[str, str], PoolState]:
        return {
            (state.pool.section, state.pool.entry): state
            for state in self.pools
            if state.pool.kind in {"day", "recharge", "rest"}
        }

    @cached_property
    def spells(self) -> dict[tuple[str, str, str], PoolState]:
        return {
            (state.pool.section, state.pool.entry, state.pool.label): state
            for state in self.pools
            if state.pool.kind == "spell"
        }

    @property
    def legendary(self) -> PoolState | None:
        return next((state for state in self.pools if state.pool.kind == "legendary"), None)

    @property
    def hp_percent(self) -> int:
        maximum = self.instance.max_hp
        return round(100 * self.instance.current_hp / maximum) if maximum else 0

    @property
    def hp_band(self) -> str:
        if self.instance.defeated or self.instance.current_hp == 0:
            return "down"
        if self.hp_percent <= 50:
            return "bloodied"
        return "healthy"


def fiche_url(instance: MonsterInstance) -> str:
    """The NPC or role page of an app stat block: the one this instance is named after, else the
    first one that uses the block; empty when nobody does."""
    db = object_session(instance)
    if db is None or instance.stat_block_id is None:
        return ""
    pages = [
        (name, f"/mj/{path}/{key}")
        for model, path in ((Npc, "pnj"), (NpcRole, "roles"))
        for name, key in db.execute(
            select(model.name, model.key)
            .where(model.stat_block_id == instance.stat_block_id)
            .order_by(model.position, model.id)
        )
    ]
    named = (url for name, url in pages if instance.label.startswith(name))
    return next(named, pages[0][1] if pages else "")


def instance_view(instance: MonsterInstance) -> InstanceView:
    return InstanceView(instance)


@dataclass(frozen=True)
class EncounterView:
    encounter: Encounter
    rows: list[InstanceView]
    selected: InstanceView | None
    battle: Battle | None
    tokens: list[BattleToken]
    owner: Battle | None = None  # the battle that owns the encounter

    @property
    def xp(self) -> int:
        return sum(row.source.xp for row in self.rows)


def encounter_view(db: Session, encounter: Encounter, selected_id: int | None) -> EncounterView:
    rows = [instance_view(instance) for instance in encounter.instances]
    selected = next((row for row in rows if row.instance.id == selected_id), None)
    if selected is None:
        selected = next((row for row in rows if not row.instance.defeated), None)
        selected = selected or (rows[0] if rows else None)
    owner = owning_battle(db, encounter.id)
    battle, tokens = (None, []) if owner is not None else enemy_tokens(db)
    return EncounterView(encounter, rows, selected, battle, tokens, owner)
