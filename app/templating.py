"""Jinja: `render()`, the filters and globals of the templates, flash messages.

`ASSET_VERSION` is the one version of every stylesheet and script: raise it when one changes.
"""

import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.responses import HTMLResponse

from app.branding import APP_TAGLINE, APP_TITLE, THEME_COLOR
from app.chronology import (
    IMPORTANCE_LABELS,
    ORIGIN_LABELS,
    VISIBILITY_LABELS,
    format_duration,
    format_span,
    format_year,
)
from app.config import get_settings
from app.deps import is_master_key_session
from app.models import WaArticle
from app.presentation import (
    article_image,
    article_media,
    article_tagline,
    fiche_body,
    group_by_section,
    in_section,
    media_url,
    natural_order,
    section_types,
    world_anvil_image,
)
from app.sections import ADVENTURE_KEY, SECTIONS, SECTIONS_BY_KEY, section_of
from app.security import get_csrf_token
from app.services.places.world import category_label
from app.services.units import metric, temperature_label

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"

# The one place to bump after a CSS / JS change: templates read it as the Jinja global of the same
# name and `/sw.js` substitutes it for `__ASSET_VERSION__` (cache name and precache URLs).
ASSET_VERSION = "88"
DISPLAY_TIMEZONE = ZoneInfo("Europe/Paris")
FLASH_SESSION_KEY = "flash"

TEMPLATE_LABELS = {
    "article": "Article",
    "condition": "Condition",
    "document": "Document",
    "ethnicity": "Ethnicity",
    "formation": "Military Formation",
    "item": "Item",
    "landmark": "Landmark",
    "language": "Language",
    "law": "Law",
    "location": "Location",
    "material": "Material",
    "militaryconflict": "Military Conflict",
    "myth": "Myth",
    "organization": "Organization",
    "person": "Person",
    "plot": "Plot",
    "profession": "Profession",
    "prose": "Prose",
    "rank": "Rank",
    "report": "Report",
    "ritual": "Ritual",
    "settlement": "Settlement",
    "species": "Species",
    "spell": "Spell",
    "technology": "Technology",
    "vehicle": "Vehicle",
}


def template_label(value: str | None) -> str:
    if not value:
        return "Untyped"
    return TEMPLATE_LABELS.get(value.lower(), value.capitalize())


def type_label(article: WaArticle) -> str:
    return category_label(article.world_category) or template_label(article.template_type)


def type_option_label(value: str | None) -> str:
    return category_label(value) or template_label(value)


def format_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone(DISPLAY_TIMEZONE).strftime("%d/%m/%Y at %H:%M")


def format_filesize(size: int | None) -> str:
    if not size:
        return "—"
    if size < 1024 * 1024:
        return f"{max(1, round(size / 1024))} KB"
    return f"{size / (1024 * 1024):.1f} MB"


FICHE_HREF_RE = re.compile(r"^/(?:mj|joueur)/articles/[0-9A-Fa-f-]{36}(?:#[\w-]+)?$")


def boost(href: object) -> Markup:
    if isinstance(href, str) and FICHE_HREF_RE.match(href):
        return Markup(' hx-boost="true"')
    return Markup("")


def flash(request: Request, message: str, kind: str = "success") -> None:
    request.session[FLASH_SESSION_KEY] = {"message": message, "kind": kind}


def _token_mark(token: object) -> str:
    from app.services.battle.battles import token_mark  # imported here: avoids an import cycle

    return token_mark(token)  # type: ignore[arg-type]


def _player_mark(token: object) -> str:
    from app.services.battle.battles import player_mark  # imported here: avoids an import cycle

    return player_mark(token)  # type: ignore[arg-type]


def _token_ink(color: str) -> str:
    from app.services.battle.battles import token_ink  # imported here: avoids an import cycle

    return token_ink(color)


def _squares_of(size: str) -> int:
    from app.services.battle.movement import squares_of  # imported here: avoids an import cycle

    return squares_of(size)


def _battle_dot(request: Request) -> bool:
    """True when a battle is running with a token of the current player (Map dot)."""
    user = getattr(request.state, "user", None)
    db = getattr(request.state, "db", None)
    if user is None or db is None or user.is_dm:
        return False
    from app.services.battle.battles import player_token  # imported here: avoids an import cycle

    return player_token(db, user) is not None


def _open_shop(request: Request) -> bool:
    """True when the DM has a shop open (Shop entry of the player navigation)."""
    user = getattr(request.state, "user", None)
    db = getattr(request.state, "db", None)
    if user is None or db is None or user.is_dm:
        return False
    from app.services.shops import has_open_shop  # imported here: avoids an import cycle

    return has_open_shop(db)


def _level_up_waiting(request: Request) -> int | None:
    """The level a Level Up waiting for the player's character leads to (banner), else None."""
    user = getattr(request.state, "user", None)
    db = getattr(request.state, "db", None)
    if user is None or db is None or user.is_dm:
        return None
    from app.services.characters.characters import characters_of  # avoids an import cycle
    from app.services.characters.level_up import open_record

    characters = characters_of(db, user)
    record = open_record(characters[0]) if characters else None
    return record.to_level if record is not None else None


def _context(request: Request) -> dict[str, Any]:
    return {
        "csrf_token": get_csrf_token(request),
        "current_user": getattr(request.state, "user", None),
        "pop_flash": lambda: request.session.pop(FLASH_SESSION_KEY, None),
        "battle_dot": lambda: _battle_dot(request),
        "open_shop": lambda: _open_shop(request),
        "level_up_waiting": lambda: _level_up_waiting(request),
    }


templates = Jinja2Templates(directory=TEMPLATES_DIR, context_processors=[_context])
templates.env.filters.update(
    {
        "template_label": template_label,
        "type_label": type_label,
        "type_option_label": type_option_label,
        "datetime_fr": format_datetime,
        "tagline": article_tagline,
        "fiche_body": fiche_body,
        "article_image": article_image,
        "article_media": article_media,
        "media_url": media_url,
        "world_anvil_image": world_anvil_image,
        "filesize": format_filesize,
        "in_section": in_section,
        "group_by_section": group_by_section,
        "natural_order": natural_order,
        "section_of": section_of,
        "boost": boost,
        "metric": metric,
        "temperature": temperature_label,
    }
)
templates.env.globals.update(
    {
        "APP_TITLE": APP_TITLE,
        "APP_TAGLINE": APP_TAGLINE,
        "THEME_COLOR": THEME_COLOR,
        "SECTIONS": SECTIONS,
        "SECTIONS_BY_KEY": SECTIONS_BY_KEY,
        "ADVENTURE_KEY": ADVENTURE_KEY,
        "section_types": section_types,
        "ASSET_VERSION": ASSET_VERSION,
        "token_mark": _token_mark,
        "player_mark": _player_mark,
        "token_ink": _token_ink,
        "squares_of": _squares_of,
        "year_label": format_year,
        "span_label": format_span,
        "duration_label": format_duration,
        "IMPORTANCE_LABELS": IMPORTANCE_LABELS,
        "ORIGIN_LABELS": ORIGIN_LABELS,
        "VISIBILITY_LABELS": VISIBILITY_LABELS,
        "is_master_key_session": is_master_key_session,
        "passwordless_login": lambda: get_settings().passwordless_login,
    }
)


def render(
    request: Request,
    name: str,
    context: dict[str, Any] | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, name, context or {}, status_code=status_code, headers=headers
    )


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"
