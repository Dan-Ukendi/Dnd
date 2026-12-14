"""May players read this article? Decided at each sync from World Anvil's own settings."""

from dataclasses import dataclass
from typing import Any

from app.worldanvil.bbcode import restricted_tags_in

GM_ONLY_ENTITY_CLASSES = frozenset({"plot"})


@dataclass(frozen=True)
class Visibility:
    player_visible: bool
    reason: str | None


def _truthy(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "null", "none"}
    return bool(value)


def assess_player_visibility(article: dict[str, Any]) -> Visibility:
    if article.get("state") != "public":
        return Visibility(False, "Private article on World Anvil")
    if article.get("isDraft") is not False:
        return Visibility(False, "Not published on World Anvil, or unknown publication status")
    if article.get("subscribergroups"):
        return Visibility(False, "Restricted to subscriber groups")
    if article.get("secrets"):
        return Visibility(False, "Secrets are attached to the article")
    if _truthy(article.get("isLocked")):
        return Visibility(False, "Article locked on World Anvil")
    if _truthy(article.get("passcodecta")):
        return Visibility(False, "Article protected by a passcode")
    entity_class = str(article.get("entityClass") or article.get("templateType") or "").lower()
    if entity_class in GM_ONLY_ENTITY_CLASSES:
        return Visibility(False, "Plot article, DM only")
    content = article.get("content")
    if content is not None and not isinstance(content, str):
        return Visibility(False, "Content in an unexpected format")
    if restricted_tags_in(content):
        return Visibility(False, "The text contains restricted tags (secrets, subscribers)")
    return Visibility(True, None)
