"""Name folding and slugs: the one definition of « the same name » for the whole app.

A LEAF module: it imports only the standard library, so any module of `app` can import it
without an import cycle. Stored keys of other families (monster slugs, tier map slugs, the
auto-link matcher with source offsets) are deliberately NOT here.
"""

import difflib
import re
import unicodedata
from collections.abc import Iterable

LEADING_ARTICLE_RE = re.compile(r"^(?:le|la|les|l|un|une) ")

# « Khara Suld (La Lance Noire) »: a trailing gloss in parentheses.
GLOSS_RE = re.compile(r"\s*\(([^()]*)\)\s*$")

SUGGEST_CUTOFF = 0.75

_NON_WORD_RE = re.compile(r"[^a-z0-9]+")
_SPACES_RE = re.compile(r"\s+")


def _unaccented(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def words(value: str) -> str:
    """Lower case, no accents, punctuation as one space: « L'Épée-Brisée » -> « l epee brisee »."""
    return _NON_WORD_RE.sub(" ", _unaccented(value).casefold()).strip()


def name_key(value: str) -> str:
    """`words` without a leading French article: « Le marché noir » -> « marche noir »."""
    return LEADING_ARTICLE_RE.sub("", words(value))


def split_gloss(value: str) -> tuple[str, str]:
    """« Khara Suld (La Lance Noire) » -> (« Khara Suld », « La Lance Noire »); no gloss -> ''."""
    match = GLOSS_RE.search(value)
    if match is None:
        return value.strip(), ""
    return value[: match.start()].strip(), match.group(1).strip()


def slug(value: str | None) -> str:
    """Like `words` with `-` between the words: « Charm Person » -> « charm-person »."""
    return _NON_WORD_RE.sub("-", _unaccented(value or "").casefold()).strip("-")


def spaces(value: str) -> str:
    """Lower case, no accents, whitespace collapsed; punctuation is kept."""
    return _SPACES_RE.sub(" ", _unaccented(value).casefold()).strip()


def exact_title(value: str) -> str:
    """Exact title comparison: NFC, trimmed, case-insensitive, accents kept."""
    return unicodedata.normalize("NFC", value).strip().casefold()


def matches_all(query_words: Iterable[str], haystack: str) -> bool:
    """True when every word of the query is somewhere in the haystack (both already folded)."""
    return all(word in haystack for word in query_words)


def closest(value: str, known: Iterable[str]) -> str | None:
    """The one entry of `known` that is close to `value` (a typo away), else None."""
    found = difflib.get_close_matches(value, sorted(set(known)), n=1, cutoff=SUGGEST_CUTOFF)
    return found[0] if found else None


def suggest(value: str, known: Iterable[str]) -> str:
    """` (did you mean 'x'?)` for the closest of `known` to `value`, else ''."""
    found = closest(value, known)
    return f" (did you mean '{found}'?)" if found else ""
