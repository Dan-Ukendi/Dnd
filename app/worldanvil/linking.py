"""The matcher of automatic links: finds known names in a text and keeps the author's spelling."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

MIN_NAME_LENGTH = 3
APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "′": "'"})
LEADING_ARTICLE_RE = re.compile(r"^(?:(le|la|les) |(l)')")
# App names (strict): « The Wall » is the name « Wall » behind an article, like « Le Mur ».
STRICT_ARTICLE_RE = re.compile(r"^(?:(le|la|les|the) |(l)')")
WORD_RE = re.compile(r"[^\W_]+")
# What may stand before a one-word strict name stored with an article (« the Circle »,
# « de l'Abîme », « du Nugun »): without it the word is taken for an ordinary one.
DETERMINER_RE = re.compile(r"(?:(?<![\w-])(?:the|le|la|les|du|des|au|aux) |(?<![\w-])[ld]')$")


@dataclass(frozen=True)
class Target:
    wa_id: str
    title: str
    kind: str
    label: str


@dataclass(frozen=True)
class Name:
    text: str
    wa_id: str
    is_title: bool = True
    # A strict name (an app entity's) links only where the text writes its capitals.
    strict: bool = False


@dataclass(frozen=True)
class Found:
    start: int
    end: int
    wa_id: str | None


def fold(text: str) -> tuple[str, list[int]]:
    """Case-fold, strip accents and collapse whitespace, keeping a map to the source."""
    chars: list[str] = []
    origins: list[int] = []
    previous_space = False
    for index, char in enumerate(text.translate(APOSTROPHES)):
        if char.isspace():
            if previous_space:
                if char == "\n":
                    chars[-1] = "\n"
                continue
            chars.append("\n" if char == "\n" else " ")
            origins.append(index)
            previous_space = True
            continue
        previous_space = False
        for part in unicodedata.normalize("NFKD", char):
            if unicodedata.combining(part):
                continue
            for folded in part.casefold():
                chars.append(folded)
                origins.append(index)
    return "".join(chars), origins


def name_parts(text: str, *, strict: bool = False) -> tuple[str, str, str]:
    """The folded name without its leading article, that article, and the name as written
    (capitals kept) without the article."""
    source = text.strip()
    folded, origins = fold(source)
    folded = folded.replace("\n", " ")
    match = (STRICT_ARTICLE_RE if strict else LEADING_ARTICLE_RE).match(folded)
    if match is None:
        return folded, "", source
    start = match.end()
    while start < len(folded) and folded[start] == " ":
        start += 1
    written = source[origins[start] :] if start < len(folded) else ""
    return folded[start:], match.group(0), written


def name_key(text: str, *, strict: bool = False) -> tuple[str, str]:
    """Return the folded name without its leading article, and that article."""
    key, article, _written = name_parts(text, strict=strict)
    return key, article


def capital_mask(written: str) -> tuple[bool, ...]:
    """One flag per word: does it start with a capital letter?"""
    return tuple(word[0].isupper() for word in WORD_RE.findall(written))


def written_as(written: str, mask: tuple[bool, ...]) -> bool:
    """True when the text has a capital wherever the name has one."""
    found = capital_mask(written)
    return len(found) == len(mask) and all(
        have or not want for have, want in zip(found, mask, strict=True)
    )


@dataclass
class Matcher:
    targets: dict[str, Target]
    keys: dict[str, str | None]
    articles: dict[str, str]
    conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    pattern: re.Pattern[str] | None = None
    strict: dict[str, tuple[bool, ...]] = field(default_factory=dict)
    needs_article: frozenset[str] = frozenset()

    @classmethod
    def build(
        cls,
        targets: Iterable[Target],
        names: Iterable[Name],
        exclusions: Iterable[str] = (),
    ) -> "Matcher":
        by_id = {target.wa_id: target for target in targets}
        owners: dict[str, set[str]] = defaultdict(set)
        articles: dict[str, str] = {}
        strict: dict[str, tuple[bool, ...]] = {}
        loose: set[str] = set()
        needs_article: set[str] = set()
        for name in names:
            if name.wa_id not in by_id:
                continue
            key, article, written = name_parts(name.text, strict=name.strict)
            if len(key) < MIN_NAME_LENGTH:
                continue
            owners[key].add(name.wa_id)
            if name.strict:
                mask = strict.setdefault(key, capital_mask(written))
                if article and len(mask) == 1:
                    needs_article.add(key)
            else:
                loose.add(key)
            if (name.is_title or name.strict) and article:
                articles.setdefault(key, article)
        for key in loose:
            strict.pop(key, None)
        keys: dict[str, str | None] = {}
        conflicts: dict[str, tuple[str, ...]] = {}
        for key, wa_ids in owners.items():
            if len(wa_ids) > 1:
                conflicts[key] = tuple(sorted(wa_ids))
                keys[key] = None
            else:
                keys[key] = next(iter(wa_ids))
        for exclusion in exclusions:
            key = name_key(exclusion)[0]
            if key:
                keys[key] = None
                articles.pop(key, None)
                conflicts.pop(key, None)
                strict.pop(key, None)
            short = name_key(exclusion, strict=True)[0]
            if short in strict:
                keys[short] = None
                articles.pop(short, None)
                conflicts.pop(short, None)
                strict.pop(short, None)
        alternatives = sorted(keys, key=lambda key: (-len(key), key))
        pattern = (
            re.compile(
                r"(?<![\w-])(?:" + "|".join(re.escape(key) for key in alternatives) + r")(?![\w-])"
            )
            if alternatives
            else None
        )
        return cls(
            by_id,
            keys,
            articles,
            conflicts,
            pattern,
            strict,
            frozenset(needs_article) & set(strict),
        )

    def find(self, text: str) -> list[Found]:
        if self.pattern is None or not text:
            return []
        folded, origins = fold(text)
        found: list[Found] = []
        for match in self.pattern.finditer(folded):
            key = match.group(0)
            start = match.start()
            mask = self.strict.get(key)
            if mask is not None and not written_as(
                text[origins[start] : origins[match.end() - 1] + 1], mask
            ):
                continue
            if key in self.needs_article and not DETERMINER_RE.search(folded, 0, start):
                continue
            article = self.articles.get(key, "")
            if article and folded[max(0, start - len(article)) : start] == article:
                before = start - len(article)
                if before == 0 or not _joins(folded[before - 1]):
                    start = before
            found.append(Found(origins[start], origins[match.end() - 1] + 1, self.keys[key]))
        return found


def _joins(char: str) -> bool:
    return char.isalnum() or char in "_-"
