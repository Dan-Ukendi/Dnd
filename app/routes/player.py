"""The player's own pages: Rolls, Actions, Sheet, Profile, shared articles, journal and PIN."""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.deps import CurrentPlayer, DbSession, is_master_key_session, log_in
from app.models import Character, User, WaArticle
from app.presentation import article_media
from app.routes import monde
from app.routes.lore import LORE_SECTION, artefact_fiche, lore_page_context
from app.routes.personnage import PERSON_SECTION, player_page_context
from app.routes.structures import territory_response
from app.sections import ADVENTURE_KEY
from app.services.access import (
    accessible_article_ids,
    get_player_article,
    player_render_context,
    player_shared_articles,
)
from app.services.accounts import AccountError, change_pin
from app.services.articles import articles_by_ids
from app.services.battle.battles import player_token
from app.services.characters import spells as spell_rules
from app.services.characters.characters import characters_of
from app.services.characters.dossiers import (
    build_dossier,
    find_journal_entry,
    journal_entry_view,
    journal_shelves,
)
from app.services.characters.session import SessionView, build_session
from app.services.media import player_section_banner
from app.services.people.person_tags import player_badge_index, player_view
from app.services.places import organisations as organisation_service
from app.services.places.structures import Viewer, build_structure
from app.services.places.world import (
    place_entries,
    player_articles,
    search_place_entries,
    world_fiche,
)
from app.templating import flash, render
from app.worldanvil.bbcode import render_bbcode

router = APIRouter(prefix="/joueur")


SESSION_PAGES = {
    "rolls": "player/rolls.html",
    "actions": "player/actions.html",
    "sheet": "player/sheet.html",
}


def session_of(db: Session, player: User, character: Character) -> SessionView:
    """The Session-mode view of one of the player's characters."""
    accessible = accessible_article_ids(db, player)
    article = character.main_article
    context = player_render_context(db, player, current=article.wa_id if article else None)
    if spell_rules.ensure_spells(db, character):
        db.commit()
    dossier = build_dossier(character, context, _player_article_href(accessible))
    return build_session(
        dossier,
        context,
        spell_rules.tile_plan(db, character),
        has_spells=character.spell_state is not None,
    )


def current_session(db: Session, player: User) -> SessionView | None:
    characters = characters_of(db, player)
    return session_of(db, player, characters[0]) if characters else None


def _session_page(request: Request, db: Session, player: User, page: str) -> Response:
    return render(
        request,
        SESSION_PAGES[page],
        {"view": current_session(db, player), "nav": page, "session_mode": True},
    )


@router.get("")
def landing(db: DbSession, player: CurrentPlayer) -> Response:
    """Actions while a battle is running with the player's token, otherwise Rolls."""
    target = "/joueur/actions" if player_token(db, player) is not None else "/joueur/jets"
    return RedirectResponse(target, status_code=303)


@router.get("/jets")
def rolls_page(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    return _session_page(request, db, player, "rolls")


@router.get("/actions")
def actions_page(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    return _session_page(request, db, player, "actions")


@router.get("/fiche")
def sheet_page(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    return _session_page(request, db, player, "sheet")


def _profile_context(db: Session, player: User) -> dict[str, Any]:
    view = current_session(db, player)
    if view is None:
        return {"view": None, "nav": "profile"}
    character = view.character
    article = character.main_article
    accessible = accessible_article_ids(db, player)
    own_article = article if article is not None and article.wa_id in accessible else None
    portrait = (article_media(article, "portrait") if article else None) or character.portrait
    sheet = (article_media(article, "sheet") if article else None) or next(
        (asset for asset in character.media if asset.role == "sheet"), None
    )
    links = next(
        (group for group in player_view(db, player).groups if group.character.id == character.id),
        None,
    )
    return {
        "view": view,
        "nav": "profile",
        "character": character,
        "own_article": own_article,
        "portrait": portrait,
        "sheet_pdf": sheet,
        "shared_count": len(player_shared_articles(db, player)),
        "linked_count": len(links.entries) if links else 0,
    }


@router.get("/profil")
def profile(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    return render(request, "player/profile.html", _profile_context(db, player))


PROFILE_PAGES = {
    "histoire": "player/story.html",
    "relations": "player/relationships.html",
    "identite": "player/identity.html",
    "aptitudes": "player/features.html",
}


@router.get("/profil/{page}")
def profile_page(request: Request, page: str, db: DbSession, player: CurrentPlayer) -> Response:
    template = PROFILE_PAGES.get(page)
    view = current_session(db, player)
    if template is None or view is None:
        raise HTTPException(status_code=404)
    return render(request, template, {"view": view, "nav": "profile", "dossier": view.dossier})


@router.get("/articles")
def shared_articles(
    request: Request,
    db: DbSession,
    player: CurrentPlayer,
    section: Annotated[str, Query(max_length=30)] = "",
    tag: Annotated[str, Query(max_length=20)] = "",
    pj: Annotated[str, Query(max_length=12)] = "",
    q: Annotated[str, Query(max_length=200)] = "",
    categorie: Annotated[str, Query(max_length=20)] = "",
) -> Response:
    banner = player_section_banner(db, player, section)
    if section == monde.WORLD_SECTION:
        accessible = accessible_article_ids(db, player)
        articles = player_articles(db, accessible)
        context = monde.page_context(
            articles,
            "/joueur",
            categorie,
            q.strip(),
            dm=False,
            places=place_entries(db, Viewer(dm=False, accessible=frozenset(accessible))),
        )
        return monde.render_page(request, {**context, "banner": banner})
    if section == PERSON_SECTION:
        return render(
            request,
            "personnage/page.html",
            {
                "banner": banner,
                "person_badges": player_badge_index(db, player),
                **player_page_context(db, player, tag, pj),
            },
        )
    if section == LORE_SECTION:
        return render(
            request,
            "lore/page.html",
            {"banner": banner, **lore_page_context(request, db, dm=False, player=player)},
        )
    journals = (
        journal_shelves(characters_of(db, player), player_render_context(db, player))
        if section == ADVENTURE_KEY
        else []
    )
    articles, organisation_cards = organisation_service.listing(
        db, Viewer(dm=False), section, q, player_shared_articles(db, player)
    )
    return render(
        request,
        "fiches/player_organisations.html" if organisation_cards else "player/articles.html",
        {
            "organisation_cards": organisation_cards,
            # Revealed organisations only, filed by category (no World Anvil article here).
            "organisation_groups": organisation_service.category_groups(organisation_cards),
            "articles": articles,
            "banner": banner,
            "journals": journals,
            "person_badges": player_badge_index(db, player),
            "q": q.strip(),
            "places": (
                search_place_entries(
                    place_entries(
                        db,
                        Viewer(dm=False, accessible=frozenset(accessible_article_ids(db, player))),
                    ),
                    q,
                )
                if q.strip()
                else []
            ),
        },
    )


@router.get("/journal/{character_id}/{episode}")
def journal_entry(
    request: Request, character_id: int, episode: int, db: DbSession, player: CurrentPlayer
) -> Response:
    character = db.get(Character, character_id)
    if character is None or character.player_id != player.id:
        raise HTTPException(status_code=404)
    entry = find_journal_entry(character, episode)
    if entry is None:
        raise HTTPException(status_code=404)
    accessible = accessible_article_ids(db, player)
    main = character.main_article
    return render(
        request,
        "journal/entry.html",
        {
            "character": character,
            "entry": journal_entry_view(entry, player_render_context(db, player)),
            "episodes": [item.episode for item in character.journal],
            "base_href": f"/joueur/journal/{character.id}",
            "crumbs": [
                ("Profile", "/joueur/profil"),
                ("Adventure", f"/joueur/articles?section={ADVENTURE_KEY}"),
            ],
            "back_href": f"/joueur/articles?section={ADVENTURE_KEY}",
            "fiche_href": f"/joueur/articles/{main.wa_id}"
            if main is not None and main.wa_id in accessible
            else None,
        },
    )


@router.get("/articles/{wa_id}")
def shared_article(
    request: Request,
    wa_id: str,
    db: DbSession,
    player: CurrentPlayer,
    lieu: Annotated[str, Query(max_length=80)] = "",
) -> Response:
    article = get_player_article(db, player, wa_id)
    if article is None:
        raise HTTPException(status_code=404)
    accessible = accessible_article_ids(db, player)
    linked = [
        item for item in articles_by_ids(db, article.linked_ids or []) if item.wa_id in accessible
    ]
    render_context = player_render_context(db, player, current=wa_id)
    own = next((item for item in characters_of(db, player) if item.main_article_id == wa_id), None)
    return render(
        request,
        "player/article.html",
        {
            "article": article,
            "content_html": render_bbcode(article.content, render_context),
            "linked": linked,
            "own_character": own,
            "artefact_fiche": artefact_fiche(db, article, render_context, dm=False, player=player),
            "person_badges": player_badge_index(db, player),
            "structure": build_structure(
                db,
                article,
                Viewer(dm=False, accessible=frozenset(accessible)),
                render_context,
                lieu,
            ),
            "world_fiche": world_fiche(
                db, article, Viewer(dm=False, accessible=frozenset(accessible))
            ),
        },
    )


@router.get("/articles/{wa_id}/territoire")
def shared_article_territory(
    request: Request,
    wa_id: str,
    db: DbSession,
    player: CurrentPlayer,
    lieu: Annotated[str, Query(max_length=80)] = "",
) -> Response:
    article = get_player_article(db, player, wa_id)
    if article is None:
        raise HTTPException(status_code=404)
    viewer = Viewer(dm=False, accessible=frozenset(accessible_article_ids(db, player)))
    return territory_response(
        request,
        db,
        article,
        viewer,
        player_render_context(db, player, current=wa_id),
        lieu,
        player_mode=True,
    )


def _player_article_href(accessible: set[str]) -> Callable[[WaArticle], str | None]:
    def href(article: WaArticle) -> str | None:
        return f"/joueur/articles/{article.wa_id}" if article.wa_id in accessible else None

    return href


def _require_own_session(request: Request) -> None:
    if is_master_key_session(request):
        raise HTTPException(status_code=404)


PIN_ERROR_MESSAGES = {
    "wrong_pin": "The current PIN is incorrect.",
    "pin_invalid": "The PIN must be exactly 4 digits.",
    "pin_mismatch": "The two PINs do not match.",
    "pin_unchanged": "Choose a PIN different from the current one.",
}


@router.get("/mot-de-passe")
def pin_form(request: Request, player: CurrentPlayer) -> Response:
    _require_own_session(request)
    return render(request, "player/password.html", {"forced": player.must_change_password})


@router.post("/mot-de-passe")
def pin_submit(
    request: Request,
    db: DbSession,
    player: CurrentPlayer,
    current_pin: Annotated[str, Form(max_length=512)] = "",
    new_pin: Annotated[str, Form(max_length=512)] = "",
    new_pin_confirmation: Annotated[str, Form(max_length=512)] = "",
) -> Response:
    _require_own_session(request)
    forced = player.must_change_password
    try:
        change_pin(db, player, None if forced else current_pin, new_pin, new_pin_confirmation)
    except AccountError as exc:
        return render(
            request,
            "player/password.html",
            {
                "forced": forced,
                "error": PIN_ERROR_MESSAGES.get(exc.code, "Could not change the PIN."),
            },
            status_code=400,
        )
    log_in(request, player)
    flash(request, "Your PIN has been saved.")
    return RedirectResponse("/joueur", status_code=303)
