"""Search the rules passages (`rules_chunks`): the DM's rules search and future retrieval.

`search(db, query, books=(), kinds=(), player_safe=None, limit=20)` answers, best first:
1. EXACT: passages whose name equals the query or one of its aliases (case-insensitive), in
   book order then part;
2. RANKED: the other passages matching `websearch_to_tsquery('english', query)`, ranked with
   `ts_rank_cd` (name weighs most, then path / subtitle / group, then the text); when the words
   match nothing, a prefix search on them (« fire » finds « Fireball »).

Aliases (`aliases(db, query)`): « Oathbreaker » (the DM's name) <-> the printed « Oath of
Vengeance »; a Player's Handbook spell name <-> the name the SRD 5.2.1 prints
(`rules_spells.data.srd_name`: « Tasha's Hideous Laughter » <-> « Hideous Laughter »).
Each passage says its book and pages. Text is returned as stored. No embedding is used today:
`rules_chunks.embedding` stays NULL (no extension, provider or API).

DM ONLY: the passages hold private book text (Tasha's Cauldron of Everything); a player page
never calls this. `player_safe=True` keeps only the passages the books mark as player material.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app import text as text_tools
from app.models import RulesChunk, RulesSpell

DISPLAY_NAMES = {"oath of vengeance": "Oathbreaker"}
NAME_ALIASES = {"oathbreaker": ["Oath of Vengeance"], "oath of vengeance": ["Oathbreaker"]}
BOOK_LABELS = {
    "srd-5.2.1": "SRD 5.2.1",
    "tashas-cauldron": "Tasha's Cauldron of Everything",
}
KIND_LABELS = {
    "spell": "Spell",
    "class_feature": "Class Feature",
    "subclass_feature": "Subclass Feature",
    "optional_class_feature": "Optional Class Feature",
    "subclass": "Subclass",
    "feat": "Feat",
    "option": "Option",
    "species": "Species",
    "background": "Background",
    "equipment": "Equipment",
    "magic_item": "Magic Item",
    "glossary": "Rules Glossary",
    "rule": "Rule",
    "table": "Table",
    "statblock": "Stat Block",
    "monster": "Monster",
    "sidekick_class": "Sidekick Class",
    "sidekick_feature": "Sidekick Feature",
}
MAX_QUERY = 200
WORD_RE = re.compile(r"[A-Za-z0-9]+")


@dataclass(frozen=True)
class Passage:
    chunk_id: str
    book: str
    source: str
    edition: str
    chapter: str
    path: list[str]
    name: str
    kind: str
    group: str
    subtitle: str
    page_start: int | None
    page_end: int | None
    part: int
    parts: int
    player_safe: bool
    text: str
    exact: bool = False
    rank: float = 0.0
    also_known_as: list[str] = field(default_factory=list)

    @property
    def title(self) -> str:
        """The name a user reads (« Oath of Vengeance » is shown « Oathbreaker »)."""
        return _display(self.name) or self.chapter

    @property
    def book_label(self) -> str:
        return self.source or BOOK_LABELS.get(self.book, self.book)

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind.replace("_", " ").title())

    @property
    def pages(self) -> str:
        if self.page_start is None:
            return ""
        if self.page_end is None or self.page_end == self.page_start:
            return f"p. {self.page_start}"
        return f"pp. {self.page_start}-{self.page_end}"

    @property
    def where(self) -> str:
        """« SRD 5.2.1, p. 107 » (part n of m when the entry is cut)."""
        parts = [self.book_label]
        if self.pages:
            parts.append(self.pages)
        if self.parts > 1:
            parts.append(f"part {self.part} of {self.parts}")
        return ", ".join(parts)

    @property
    def trail(self) -> str:
        return " > ".join(_display(step) for step in self.path)

    @property
    def words(self) -> int:
        return len(self.text.split())


def _display(value: str) -> str:
    for printed, shown in DISPLAY_NAMES.items():
        value = re.sub(re.escape(printed), shown, value, flags=re.IGNORECASE)
    return value


def spell_name_pairs(db: Session) -> list[tuple[str, str]]:
    """(catalogue name, SRD name) of every spell the SRD prints under another name."""
    rows = db.execute(
        select(RulesSpell.name, RulesSpell.data["srd_name"].astext).where(
            RulesSpell.data["srd_name"].astext.is_not(None)
        )
    )
    return [(name, srd) for name, srd in rows if srd and srd.casefold() != name.casefold()]


def aliases(db: Session, query: str) -> list[str]:
    """The other names of the same entry (lower-cased, the query itself excluded)."""
    folded = query.strip().casefold().replace("’", "'")
    found: list[str] = [alias.casefold() for alias in NAME_ALIASES.get(folded, [])]
    for name, srd in spell_name_pairs(db):
        if folded == name.casefold().replace("’", "'"):
            found.append(srd.casefold())
        elif folded == srd.casefold().replace("’", "'"):
            found.append(name.casefold())
    return [alias for alias in dict.fromkeys(found) if alias != folded]


def _filters(
    query: Select, books: Sequence[str], kinds: Sequence[str], player_safe: bool | None
) -> Select:
    if books:
        query = query.where(RulesChunk.book.in_(list(books)))
    if kinds:
        query = query.where(RulesChunk.kind.in_(list(kinds)))
    if player_safe is not None:
        query = query.where(RulesChunk.player_safe.is_(player_safe))
    return query


def _passage(
    row: RulesChunk, *, exact: bool = False, rank: float = 0.0, known: list[str] | None = None
) -> Passage:
    return Passage(
        chunk_id=row.chunk_id,
        book=row.book,
        source=row.source,
        edition=row.edition,
        chapter=row.chapter,
        path=list(row.path or []),
        name=row.name,
        kind=row.kind,
        group=row.group,
        subtitle=row.subtitle,
        page_start=row.page_start,
        page_end=row.page_end,
        part=row.part,
        parts=row.parts,
        player_safe=row.player_safe,
        text=row.text,
        exact=exact,
        rank=float(rank),
        also_known_as=known or [],
    )


def _prefix_query(query: str) -> str:
    words = WORD_RE.findall(query)[:8]
    return " & ".join(f"{word.lower()}:*" for word in words)


def search(
    db: Session,
    query: str,
    *,
    books: Sequence[str] = (),
    kinds: Sequence[str] = (),
    player_safe: bool | None = None,
    limit: int = 20,
) -> list[Passage]:
    """The passages for `query`, exact names first, then ranked full-text matches."""
    query = text_tools.spaces(query or "")[:MAX_QUERY]
    if not query.strip():
        return []
    limit = max(1, min(limit, 100))
    names = [query.casefold().replace("’", "'"), *aliases(db, query)]
    known = {name: srd for name, srd in spell_name_pairs(db)}
    reverse = {srd.casefold(): name for name, srd in known.items()}

    def other_names(row: RulesChunk) -> list[str]:
        catalogue = reverse.get(row.name.casefold())
        return [catalogue] if catalogue else []

    # « Grappled [Condition] » is the entry « Grappled »
    bare = func.regexp_replace(RulesChunk.name, r"\s*\[[^\]]*\]$", "")
    lowered = func.replace(func.lower(bare), "’", "'")
    exact_rows = db.scalars(
        _filters(select(RulesChunk), books, kinds, player_safe)
        .where(lowered.in_(names))
        .order_by(RulesChunk.book, RulesChunk.page_start, RulesChunk.part)
        .limit(limit)
    ).all()
    out = [_passage(row, exact=True, known=other_names(row)) for row in exact_rows]
    seen = {row.chunk_id for row in exact_rows}
    if len(out) >= limit:
        return out
    terms = [query, *(alias for alias in names[1:])]
    tsquery = func.websearch_to_tsquery("english", terms[0])
    for alias in terms[1:]:
        tsquery = tsquery.op("||")(func.websearch_to_tsquery("english", alias))
    ranked = _ranked(db, tsquery, books, kinds, player_safe, seen, limit - len(out))
    if not ranked and not out:
        prefix = _prefix_query(query)
        if prefix:
            ranked = _ranked(
                db, func.to_tsquery("english", prefix), books, kinds, player_safe, seen, limit
            )
    out += [_passage(row, rank=rank, known=other_names(row)) for row, rank in ranked]
    return out


def _ranked(
    db: Session,
    tsquery: object,
    books: Sequence[str],
    kinds: Sequence[str],
    player_safe: bool | None,
    seen: set[str],
    limit: int,
) -> list[tuple[RulesChunk, float]]:
    rank = func.ts_rank_cd(RulesChunk.search, tsquery)
    statement = (
        _filters(select(RulesChunk, rank.label("rank")), books, kinds, player_safe)
        .where(RulesChunk.search.op("@@")(tsquery))
        .order_by(rank.desc(), RulesChunk.name, RulesChunk.part)
        .limit(limit + len(seen))
    )
    rows = [(row, float(score)) for row, score in db.execute(statement)]
    return [(row, score) for row, score in rows if row.chunk_id not in seen][:limit]


def get_passage(db: Session, chunk_id: str) -> Passage | None:
    row = db.scalar(select(RulesChunk).where(RulesChunk.chunk_id == chunk_id))
    return _passage(row) if row is not None else None


def book_choices(db: Session) -> list[tuple[str, str]]:
    """(book, label) of the books imported, for the filter."""
    rows = db.execute(
        select(RulesChunk.book, RulesChunk.source).distinct().order_by(RulesChunk.book)
    )
    found: dict[str, str] = {}
    for book, source in rows:
        found.setdefault(book, source or BOOK_LABELS.get(book, book))
    return list(found.items())


def kind_choices(db: Session) -> list[tuple[str, str]]:
    kinds = db.scalars(select(RulesChunk.kind).distinct().order_by(RulesChunk.kind))
    return [(kind, KIND_LABELS.get(kind, kind)) for kind in kinds if kind]
