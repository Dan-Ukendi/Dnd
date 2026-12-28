"""The DM's general pages: home, sync, articles, players and accounts, characters, dossiers."""

from itertools import zip_longest
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select

from app.config import get_settings
from app.deps import CurrentDm, DbSession
from app.models import (
    Character,
    CharacterEvent,
    CharacterRelation,
    MediaAsset,
    MediaRole,
    Role,
    SyncStatus,
    User,
    WaArticle,
)
from app.presentation import in_section
from app.routes import monde
from app.routes.here import since_label
from app.routes.lore import LORE_SECTION, artefact_fiche, lore_add_panel, lore_page_context
from app.routes.personnage import PERSON_SECTION, dm_page_context
from app.routes.structures import territory_response
from app.sections import (
    ADVENTURE_KEY,
    SECTIONS,
    SECTIONS_BY_KEY,
    Section,
    section_counts,
    section_of,
)
from app.services import articles as article_service
from app.services import media as media_service
from app.services.access import dm_render_context
from app.services.accounts import (
    AccountError,
    create_invitation,
    create_user,
    delete_player,
    set_active,
    set_temporary_password,
)
from app.services.characters import characters as character_service
from app.services.characters import dossiers as dossier_service
from app.services.characters import guests as guest_service
from app.services.characters.dossiers import build_dossier
from app.services.here import here_page
from app.services.media_processing import MAX_UPLOAD_BYTES, MediaError
from app.services.people import person_tags as person_service
from app.services.places import organisations as organisation_service
from app.services.places import world as world_service
from app.services.places.fiches import article_npc_sheet, article_place_sections
from app.services.places.structures import Viewer, build_structure
from app.services.scenes import episodes as episode_service
from app.services.sync import SyncAlreadyRunningError, latest_run, run_sync_job, start_run
from app.templating import flash, is_htmx, render
from app.worldanvil.bbcode import render_bbcode

router = APIRouter(prefix="/mj")

PLAYER_ERROR_MESSAGES = {
    "invalid_display_name": "The display name is required (100 characters at most).",
    "invalid_login": (
        "The login must have 3 to 50 characters: lowercase letters, digits, "
        "dot, hyphen or underscore."
    ),
    "login_taken": "This login is already taken.",
}
MEDIA_ERROR_MESSAGES = {
    "invalid_role": "Unknown file type.",
    "missing_file": "Choose a file to upload.",
    "empty_file": "The uploaded file is empty.",
    "file_too_large": "The file exceeds the maximum size of 15 MB.",
    "image_too_large": "The image is too large (60 megapixels at most).",
    "unsupported_type": "Unsupported format: upload a JPEG, PNG or WebP image.",
    "invalid_image": "The image is unreadable or damaged.",
    "invalid_svg": "The SVG file is invalid or malformed.",
    "invalid_pdf": "This file is not a valid PDF.",
}
MEDIA_SAVED_MESSAGES = {
    MediaRole.PORTRAIT: "Portrait saved.",
    MediaRole.MAP: "Map saved.",
    MediaRole.SHEET: "Character sheet (PDF) saved.",
}
MEDIA_REMOVED_MESSAGES = {
    MediaRole.PORTRAIT: "Portrait removed.",
    MediaRole.MAP: "Map removed.",
    MediaRole.SHEET: "Character sheet (PDF) removed.",
}
RELATION_ERROR_MESSAGES = {
    "name": "The name is required (200 characters at most).",
    "category": "The category is required (40 characters at most).",
    "role": "The relationship is too long (200 characters at most).",
    "status": "The status is too long (100 characters at most).",
    "article": "No available World Anvil article has exactly this title.",
    "text": "The description is too long.",
    "gm_notes": "The DM notes are too long.",
}
EVENT_ERROR_MESSAGES = {
    "title": "The title is required (200 characters at most).",
    "session": "The session is too long (100 characters at most).",
    "year": "The year must be a whole number, negative before Year 0.",
    "age": "The age must be a positive whole number.",
    "place": "The place is too long (200 characters at most).",
    "place_article": "No available World Anvil article has exactly the place's title.",
    "people": (
        "Each person needs a name or an existing article (exact title, 200 characters at most)."
    ),
    "organizations": (
        "Each organization needs a name or an existing article "
        "(exact title, 200 characters at most)."
    ),
    "text": "The event's account is too long.",
    "consequences": "The consequences are too long.",
    "gm_notes": "The DM notes are too long.",
}
GUEST_ERROR_MESSAGES = {
    "missing_file": "Choose the character sheet (PDF) to upload.",
    "file_too_large": "The file exceeds the maximum size of 15 MB.",
    "invalid_pdf": "This file is not a readable PDF character sheet.",
    "empty_sheet": "No readable statistics in this sheet.",
    "invalid_name": "The display name is required (100 characters at most).",
}
CHARACTER_ERROR_MESSAGES = {
    "invalid_name": "The character's name is required.",
    "invalid_player": "Choose a valid player.",
    "invalid_article": "The chosen article does not exist or was deleted.",
}


def _sync_context(request: Request, db: DbSession) -> dict[str, object]:
    run = latest_run(db)
    return {
        "run": run,
        "running": run is not None and run.status == SyncStatus.RUNNING,
        "world_anvil_configured": get_settings().world_anvil_configured,
        # Polling key (`?vue=`): the block shows nothing else that changes while a sync runs.
        "sync_key": f"{run.id}-{run.status}" if run is not None else "none",
    }


@router.get("")
def dashboard(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    stats = {
        "articles": db.scalar(
            select(func.count()).select_from(WaArticle).where(WaArticle.removed_at.is_(None))
        ),
        "visible": db.scalar(
            select(func.count())
            .select_from(WaArticle)
            .where(WaArticle.removed_at.is_(None), WaArticle.player_visible.is_(True))
        ),
        "players": db.scalar(
            select(func.count()).select_from(User).where(User.role == Role.PLAYER)
        ),
        "characters": db.scalar(select(func.count()).select_from(Character)),
    }
    here = here_page.summary(db)
    return render(
        request,
        "dm/dashboard.html",
        {
            "stats": stats,
            "section_counts": section_counts(db, dm),
            "here": here,
            "here_since": since_label(here.since),
            **_sync_context(request, db),
        },
    )


@router.post("/synchroniser")
def trigger_sync(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    background: BackgroundTasks,
    mode: Annotated[str, Form()] = "incremental",
) -> Response:
    error: str | None = None
    if not get_settings().world_anvil_configured:
        error = "The World Anvil keys are not configured on the server."
    else:
        try:
            run = start_run(db, full=mode == "full", trigger="ui")
            background.add_task(run_sync_job, run.id)
        except SyncAlreadyRunningError:
            error = "A sync is already running."
    if is_htmx(request):
        return render(
            request, "dm/_sync_status.html", {**_sync_context(request, db), "error": error}
        )
    if error:
        flash(request, error, "error")
    return RedirectResponse("/mj", status_code=303)


@router.get("/synchronisation")
def sync_status(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    vue: Annotated[str, Query(max_length=80)] = "",
) -> Response:
    context = _sync_context(request, db)
    if vue and vue == context["sync_key"]:
        return Response(status_code=204)
    return render(request, "dm/_sync_status.html", context)


def _matching_places(
    db: DbSession, q: str, template_type: str, tag: str
) -> list[world_service.PlaceEntry]:
    """App places whose name, key or ancestors match `q` (the archive search lists them too)."""
    if not q.strip() or tag or template_type not in ("", *world_service.WORLD_CATEGORIES):
        return []
    return world_service.search_place_entries(world_service.place_entries(db, Viewer(dm=True)), q)


@router.get("/articles")
def article_list(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    q: Annotated[str, Query(max_length=200)] = "",
    type: Annotated[str, Query(max_length=50)] = "",
    section: Annotated[str, Query(max_length=30)] = "",
    tag: Annotated[str, Query(max_length=20)] = "",
    pj: Annotated[str, Query(max_length=12)] = "",
    categorie: Annotated[str, Query(max_length=20)] = "",
) -> Response:
    if section == monde.WORLD_SECTION:
        context = monde.page_context(
            world_service.dm_articles(db),
            "/mj",
            categorie,
            q.strip(),
            dm=True,
            places=world_service.place_entries(db, Viewer(dm=True)),
        )
        context["banner"] = media_service.section_banner(db, section)
        return monde.render_page(request, context)
    articles = article_service.search_articles(db, query=q, template_type=type)
    tag = tag if section == PERSON_SECTION else ""
    if tag in person_service.CATEGORY_LABELS:
        articles = person_service.dm_articles_in(db, articles, tag)
    organisation_cards: list[organisation_service.OrganisationCard] = []
    if type in ("", "organization"):
        articles, organisation_cards = organisation_service.listing(
            db, Viewer(dm=True), section, q, list(articles)
        )
    if tag in person_service.CATEGORY_LABELS and type in ("", "person"):
        app_people = (
            person_service.app_character_entries(db, q)
            if tag == person_service.CHARACTER_CATEGORY
            else []
        ) + person_service.app_npc_entries(db, tag, q)
    elif section == "" and q.strip() and type in ("", "person"):
        # The archive-wide search also finds app NPCs (every tag) and app-kept characters.
        app_people = person_service.app_character_entries(db, q) + person_service.app_npc_entries(
            db, None, q
        )
    else:
        app_people = []
    context = {
        "organisation_cards": organisation_cards,
        "articles": articles,
        "q": q,
        "selected_type": type,
        "types": article_service.template_type_counts(db),
        "tag": tag,
        "person_badges": person_service.dm_badge_index(db),
        "app_people": app_people,
        "places": _matching_places(db, q, type, tag),
        # The Organisation section shows the app organisations FIRST, grouped by category,
        # inside the results block (an archive-wide search keeps the cards below).
        "organisation_groups": (
            organisation_service.category_groups(
                organisation_cards, in_section(articles, organisation_service.ORGANISATION_SECTION)
            )
            if section == organisation_service.ORGANISATION_SECTION
            else []
        ),
    }
    if is_htmx(request) and request.headers.get("hx-target") == "article-results":
        if section == "":
            return render(request, "fiches/_organisation_results.html", context)
        return render(request, "dm/_article_results.html", context)
    banner = media_service.section_banner(db, section)
    if section == PERSON_SECTION:
        return render(
            request,
            "personnage/page.html",
            {**context, "banner": banner, **dm_page_context(db, tag, pj)},
        )
    if section == LORE_SECTION:
        return render(
            request,
            "lore/page.html",
            {**context, "banner": banner, **lore_page_context(request, db, dm=True)},
        )
    journals = (
        dossier_service.journal_shelves(
            list(db.scalars(select(Character).order_by(Character.name)).all()),
            dm_render_context(db),
        )
        if section == ADVENTURE_KEY
        else []
    )
    episode_list = episode_service.episode_cards(db) if section == ADVENTURE_KEY else []
    return render(
        request,
        "dm/articles.html",
        {**context, "banner": banner, "journals": journals, "episodes": episode_list},
    )


@router.get("/journal/{character_id}/{episode}")
def journal_entry(
    request: Request, character_id: int, episode: int, db: DbSession, dm: CurrentDm
) -> Response:
    character = db.get(Character, character_id)
    entry = dossier_service.find_journal_entry(character, episode) if character else None
    if character is None or entry is None:
        raise HTTPException(status_code=404)
    main = character.main_article
    return render(
        request,
        "journal/entry.html",
        {
            "character": character,
            "entry": dossier_service.journal_entry_view(entry, dm_render_context(db)),
            "episodes": [item.episode for item in character.journal],
            "base_href": f"/mj/journal/{character.id}",
            "crumbs": [("Home", "/mj"), ("Adventure", f"/mj/articles?section={ADVENTURE_KEY}")],
            "back_href": f"/mj/articles?section={ADVENTURE_KEY}",
            "fiche_href": f"/mj/articles/{main.wa_id}" if main is not None else None,
            "player_name": character.player.display_name,
        },
    )


@router.get("/articles/{wa_id}")
def article_detail(
    request: Request,
    wa_id: str,
    db: DbSession,
    dm: CurrentDm,
    lieu: Annotated[str, Query(max_length=80)] = "",
) -> Response:
    article = _get_article(db, wa_id)
    render_context = dm_render_context(db, current=wa_id)
    extra_fields = [
        (field.label, render_bbcode(field.value, render_context))
        for field in article_service.dm_extra_fields(article.raw)
    ]
    characters = db.scalars(
        select(Character).where(Character.main_article_id == wa_id).order_by(Character.name)
    ).all()
    return render(
        request,
        "dm/article.html",
        {
            "article": article,
            "content_html": render_bbcode(article.content, render_context),
            "extra_fields": extra_fields,
            "secrets": article_service.attached_secrets(article.raw),
            "linked": article_service.articles_by_ids(db, article.linked_ids or []),
            "backlinks": article_service.backlinks(db, wa_id),
            "characters": characters,
            "dossier": build_dossier(characters[0], render_context, _dm_article_href, dm=True)
            if characters
            else None,
            "relation_categories": dossier_service.RELATION_CATEGORIES,
            "relation_articles": article_service.all_available_articles(db) if characters else [],
            "artefact_fiche": artefact_fiche(db, article, render_context, dm=True),
            "lore_add": lore_add_panel(db, article),
            "person_badges": person_service.dm_badge_index(db),
            "person_tags": person_service.fiche_tags(db, article),
            "structure": build_structure(db, article, Viewer(dm=True), render_context, lieu),
            "npc_sheet": article_npc_sheet(db, wa_id, render_context),
            "place_sections": article_place_sections(db, wa_id, render_context),
            "world_fiche": world_service.world_fiche(db, article, Viewer(dm=True)),
            "world_options": world_service.CATEGORY_LABELS
            if world_service.is_eligible(article)
            else None,
            "building_options": world_service.BUILDING_TYPE_LABELS,
        },
    )


@router.get("/articles/{wa_id}/territoire")
def article_territory(
    request: Request,
    wa_id: str,
    db: DbSession,
    dm: CurrentDm,
    lieu: Annotated[str, Query(max_length=80)] = "",
) -> Response:
    article = _get_article(db, wa_id)
    return territory_response(
        request,
        db,
        article,
        Viewer(dm=True),
        dm_render_context(db, current=wa_id),
        lieu,
        player_mode=False,
    )


def _dm_article_href(article: WaArticle) -> str | None:
    return f"/mj/articles/{article.wa_id}" if article.removed_at is None else None


def _get_article(db: DbSession, wa_id: str) -> WaArticle:
    article = db.get(WaArticle, wa_id)
    if article is None:
        raise HTTPException(status_code=404)
    return article


@router.post("/articles/{wa_id}/medias")
def upload_media(
    request: Request,
    wa_id: str,
    db: DbSession,
    dm: CurrentDm,
    role: Annotated[str, Form(max_length=20)] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> Response:
    article = _get_article(db, wa_id)
    try:
        media_role = media_service.parse_role(role)
        if file is None or not file.filename:
            raise MediaError("missing_file")
        data = file.file.read(MAX_UPLOAD_BYTES + 1)
        media_service.attach_media(
            db, article=article, role=media_role, data=data, filename=file.filename
        )
    except MediaError as exc:
        db.rollback()
        flash(request, MEDIA_ERROR_MESSAGES.get(exc.code, "Could not upload the file."), "error")
    else:
        flash(request, MEDIA_SAVED_MESSAGES[media_role])
    return RedirectResponse(f"/mj/articles/{wa_id}", status_code=303)


@router.post("/articles/{wa_id}/medias/{media_id}/supprimer")
def remove_media(
    request: Request, wa_id: str, media_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    asset = db.get(MediaAsset, media_id)
    if asset is None or asset.wa_article_id != wa_id:
        raise HTTPException(status_code=404)
    role = MediaRole(asset.role)
    media_service.remove_media(db, asset)
    flash(request, MEDIA_REMOVED_MESSAGES[role])
    return RedirectResponse(f"/mj/articles/{wa_id}", status_code=303)


@router.get("/joueurs")
def players_page(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    return render(
        request,
        "dm/players.html",
        {"players": character_service.list_players(db), "form": {}},
    )


@router.post("/joueurs")
def create_player(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    display_name: Annotated[str, Form(max_length=200)] = "",
    login: Annotated[str, Form(max_length=200)] = "",
) -> Response:
    try:
        player = create_user(db, display_name=display_name, login=login, role=Role.PLAYER)
    except AccountError as exc:
        return render(
            request,
            "dm/players.html",
            {
                "players": character_service.list_players(db),
                "form": {"display_name": display_name, "login": login},
                "error": PLAYER_ERROR_MESSAGES.get(exc.code, "Could not create the player."),
            },
            status_code=400,
        )
    flash(request, f"Player “{player.display_name}” created. Now generate their invitation link.")
    return RedirectResponse("/mj/joueurs", status_code=303)


def _get_player(db: DbSession, player_id: int) -> User:
    player = db.get(User, player_id)
    if player is None or player.role != Role.PLAYER:
        raise HTTPException(status_code=404)
    return player


@router.post("/joueurs/{player_id}/invitation")
def invite_player(request: Request, player_id: int, db: DbSession, dm: CurrentDm) -> Response:
    player = _get_player(db, player_id)
    if not player.is_active:
        raise HTTPException(status_code=400)
    token = create_invitation(db, player, get_settings().invitation_ttl_hours)
    invitation_url = str(request.url_for("invitation_form", token=token))
    context = {
        "player": player,
        "invitation_url": invitation_url,
        "ttl_hours": get_settings().invitation_ttl_hours,
    }
    if is_htmx(request):
        return render(request, "dm/_invitation_link.html", context)
    return render(
        request,
        "dm/players.html",
        {"players": character_service.list_players(db), "form": {}, "invitation": context},
    )


@router.post("/joueurs/{player_id}/code-initial")
def reset_player_password(
    request: Request, player_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    player = _get_player(db, player_id)
    if not player.is_active:
        raise HTTPException(status_code=400)
    set_temporary_password(db, player, get_settings().player_initial_password.get_secret_value())
    flash(
        request,
        f"{player.display_name} now signs in with the initial code and will have to choose a PIN.",
    )
    return RedirectResponse("/mj/joueurs", status_code=303)


@router.post("/joueurs/{player_id}/desactiver")
def deactivate_player(request: Request, player_id: int, db: DbSession, dm: CurrentDm) -> Response:
    player = _get_player(db, player_id)
    set_active(db, player, False)
    flash(request, f"{player.display_name}'s account is deactivated.")
    return RedirectResponse("/mj/joueurs", status_code=303)


@router.post("/joueurs/{player_id}/reactiver")
def reactivate_player(request: Request, player_id: int, db: DbSession, dm: CurrentDm) -> Response:
    player = _get_player(db, player_id)
    set_active(db, player, True)
    flash(request, f"{player.display_name}'s account is reactivated.")
    return RedirectResponse("/mj/joueurs", status_code=303)


@router.post("/joueurs/{player_id}/supprimer")
def delete_player_account(
    request: Request, player_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    player = _get_player(db, player_id)
    name = player.display_name
    try:
        delete_player(db, player)
    except AccountError:
        flash(request, "Deactivate the account before deleting it.", "error")
        return RedirectResponse("/mj/joueurs", status_code=303)
    flash(request, f"{name}'s account and everything it owned are deleted.")
    return RedirectResponse("/mj/joueurs", status_code=303)


@router.get("/personnages")
def characters_page(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    return render(
        request,
        "dm/characters.html",
        {
            "characters": character_service.list_characters(db),
            "players": character_service.list_players(db),
            "articles": article_service.all_available_articles(db),
            "form": {},
        },
    )


@router.post("/invites")
def create_guest(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    display_name: Annotated[str, Form(max_length=200)] = "",
    sheet: Annotated[UploadFile | None, File()] = None,
) -> Response:
    data = sheet.file.read(guest_service.MAX_SHEET_BYTES + 1) if sheet is not None else b""
    filename = (sheet.filename or "") if sheet is not None else ""
    try:
        character = guest_service.create_guest(db, display_name, data, filename)
    except guest_service.GuestError as exc:
        db.rollback()
        flash(request, GUEST_ERROR_MESSAGES.get(exc.code, "Could not add the guest."), "error")
        return RedirectResponse("/mj/personnages#invites", status_code=303)
    flash(
        request,
        f"Guest character “{character.name}” added. Login: {character.player.login}.",
    )
    return RedirectResponse(f"/mj/personnages/{character.id}", status_code=303)


@router.post("/invites/{character_id}/retirer")
def remove_guest(request: Request, character_id: int, db: DbSession, dm: CurrentDm) -> Response:
    character = _get_character(db, character_id)
    if not character.is_guest:
        raise HTTPException(status_code=404)
    guest_service.remove_guest(db, character)
    flash(
        request, f"{character.name} is removed: account deactivated and token taken out of battles."
    )
    return RedirectResponse("/mj/personnages", status_code=303)


@router.post("/personnages")
def create_character(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    name: Annotated[str, Form(max_length=300)] = "",
    player_id: Annotated[int, Form()] = 0,
    main_article_id: Annotated[str, Form(max_length=36)] = "",
) -> Response:
    try:
        character = character_service.create_character(
            db, name=name, player_id=player_id, main_article_id=main_article_id or None
        )
    except character_service.CharacterError as exc:
        return render(
            request,
            "dm/characters.html",
            {
                "characters": character_service.list_characters(db),
                "players": character_service.list_players(db),
                "articles": article_service.all_available_articles(db),
                "form": {"name": name, "player_id": player_id, "main_article_id": main_article_id},
                "error": CHARACTER_ERROR_MESSAGES.get(exc.code, "Could not create the character."),
            },
            status_code=400,
        )
    flash(request, f"Character “{character.name}” created.")
    return RedirectResponse(f"/mj/personnages/{character.id}", status_code=303)


def _get_character(db: DbSession, character_id: int) -> Character:
    character = db.get(Character, character_id)
    if character is None:
        raise HTTPException(status_code=404)
    return character


def _shared_groups(articles: list[WaArticle]) -> list[tuple[Section, list[WaArticle]]]:
    """Articles grouped by app section, in the order of the section tiles."""
    by_key: dict[str, list[WaArticle]] = {}
    for article in articles:
        by_key.setdefault(section_of(article).key, []).append(article)
    return [(section, by_key[section.key]) for section in SECTIONS if section.key in by_key]


def _candidate_context(
    db: DbSession,
    character: Character,
    shared_ids: set[str],
    q: str,
    template_type: str,
    section: str = "",
    shared_only: bool = False,
) -> dict[str, object]:
    if shared_only:
        needle = q.strip().casefold()
        candidates = [
            article
            for article in article_service.articles_by_ids(db, shared_ids)
            if needle in article.title.casefold()
            and (not template_type or article.template_type == template_type)
        ]
    else:
        candidates = article_service.search_articles(db, query=q, template_type=template_type)
    truncated = len(candidates) >= article_service.SEARCH_LIMIT
    candidates = [
        article
        for article in candidates
        if article.wa_id != character.main_article_id
        and (section not in SECTIONS_BY_KEY or section_of(article).key == section)
    ]
    return {
        "character": character,
        "candidate_groups": _shared_groups(candidates),
        "candidate_total": len(candidates),
        "candidates_truncated": truncated,
        "shared_ids": shared_ids,
        "shared_groups": _shared_groups(article_service.articles_by_ids(db, shared_ids)),
        "q": q,
        "selected_type": template_type,
        "selected_section": section if section in SECTIONS_BY_KEY else "",
        "shared_only": shared_only,
        "filtered": bool(q.strip() or template_type or shared_only or section in SECTIONS_BY_KEY),
    }


@router.get("/personnages/{character_id}")
def character_page(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    q: Annotated[str, Query(max_length=200)] = "",
    type: Annotated[str, Query(max_length=50)] = "",
    section: Annotated[str, Query(max_length=30)] = "",
    partage: Annotated[str, Query(max_length=1)] = "",
) -> Response:
    character = _get_character(db, character_id)
    shared_ids = character_service.extra_article_ids(db, character)
    context = _candidate_context(db, character, shared_ids, q, type, section, partage == "1")
    if is_htmx(request) and request.headers.get("hx-target") == "candidate-results":
        return render(request, "dm/_character_candidates.html", context)
    return render(
        request,
        "dm/character.html",
        {
            **context,
            "players": character_service.list_players(db),
            "articles": article_service.all_available_articles(db),
            "types": article_service.template_type_counts(db),
            "dossier": build_dossier(character, dm_render_context(db), _dm_article_href, dm=True)
            if character.is_guest or person_service.is_app_character(character)
            else None,
        },
    )


@router.post("/personnages/{character_id}")
def update_character(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    name: Annotated[str, Form(max_length=300)] = "",
    player_id: Annotated[int, Form()] = 0,
    main_article_id: Annotated[str, Form(max_length=36)] = "",
) -> Response:
    character = _get_character(db, character_id)
    try:
        character_service.update_character(
            db,
            character,
            name=name,
            player_id=player_id,
            main_article_id=main_article_id or None,
        )
    except character_service.CharacterError as exc:
        db.rollback()
        flash(
            request, CHARACTER_ERROR_MESSAGES.get(exc.code, "Could not save the change."), "error"
        )
    else:
        flash(request, "Character saved.")
    return RedirectResponse(f"/mj/personnages/{character_id}", status_code=303)


@router.post("/personnages/{character_id}/articles")
def toggle_character_article(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    article_id: Annotated[str, Form(max_length=36)] = "",
    shared: Annotated[str, Form()] = "",
) -> Response:
    character = _get_character(db, character_id)
    try:
        character_service.set_extra_article(db, character, article_id, shared == "1")
    except character_service.CharacterError as exc:
        raise HTTPException(status_code=404) from exc
    if is_htmx(request):
        article = db.get(WaArticle, article_id)
        shared_ids = character_service.extra_article_ids(db, character)
        return render(
            request,
            "dm/_candidate_row.html",
            {
                "character": character,
                "article": article,
                "shared": article_id in shared_ids,
                "shared_groups": _shared_groups(article_service.articles_by_ids(db, shared_ids)),
                "summary_oob": True,
            },
        )
    return RedirectResponse(f"/mj/personnages/{character_id}", status_code=303)


@router.post("/personnages/{character_id}/supprimer")
def delete_character(request: Request, character_id: int, db: DbSession, dm: CurrentDm) -> Response:
    character = _get_character(db, character_id)
    name = character.name
    character_service.delete_character(db, character)
    flash(request, f"Character “{name}” deleted.")
    return RedirectResponse("/mj/personnages", status_code=303)


def _dossier_url(character: Character) -> str:
    if character.main_article_id is None:
        return f"/mj/personnages/{character.id}"
    return f"/mj/articles/{character.main_article_id}#relations"


def _get_relation(db: DbSession, character: Character, relation_id: int) -> CharacterRelation:
    relation = db.get(CharacterRelation, relation_id)
    if relation is None or relation.character_id != character.id:
        raise HTTPException(status_code=404)
    return relation


def _relation_entry(
    name: str, category: str, role: str, status: str, article: str, text: str, gm_notes: str
) -> dict[str, str]:
    return {
        "name": name,
        "category": category,
        "role": role,
        "status": status,
        "article": article,
        "text": text,
        "gm_notes": gm_notes,
    }


def _relation_error(request: Request, db: DbSession, exc: dossier_service.DossierError) -> None:
    db.rollback()
    message = RELATION_ERROR_MESSAGES.get(exc.field or "", "Relationship not saved.")
    flash(request, f"Relationship not saved: {message[:1].lower()}{message[1:]}", "error")


RelationName = Annotated[str, Form(max_length=300)]
RelationShort = Annotated[str, Form(max_length=300)]
RelationText = Annotated[str, Form(max_length=60_000)]


@router.post("/personnages/{character_id}/relations")
def add_relation(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    name: RelationName = "",
    category: RelationShort = "",
    role: RelationShort = "",
    status: RelationShort = "",
    article: Annotated[str, Form(max_length=600)] = "",
    text: RelationText = "",
    gm_notes: RelationText = "",
) -> Response:
    character = _get_character(db, character_id)
    entry = _relation_entry(name, category, role, status, article, text, gm_notes)
    try:
        relation = dossier_service.add_relation(db, character, entry)
    except dossier_service.DossierError as exc:
        _relation_error(request, db, exc)
    else:
        flash(request, f"Relationship “{relation.name}” added.")
    return RedirectResponse(_dossier_url(character), status_code=303)


@router.post("/personnages/{character_id}/relations/{relation_id}")
def update_relation(
    request: Request,
    character_id: int,
    relation_id: int,
    db: DbSession,
    dm: CurrentDm,
    name: RelationName = "",
    category: RelationShort = "",
    role: RelationShort = "",
    status: RelationShort = "",
    article: Annotated[str, Form(max_length=600)] = "",
    text: RelationText = "",
    gm_notes: RelationText = "",
) -> Response:
    character = _get_character(db, character_id)
    relation = _get_relation(db, character, relation_id)
    entry = _relation_entry(name, category, role, status, article, text, gm_notes)
    try:
        dossier_service.update_relation(db, character, relation, entry)
    except dossier_service.DossierError as exc:
        _relation_error(request, db, exc)
    else:
        flash(request, f"Relationship “{relation.name}” saved.")
    return RedirectResponse(_dossier_url(character), status_code=303)


@router.post("/personnages/{character_id}/relations/{relation_id}/supprimer")
def delete_relation(
    request: Request, character_id: int, relation_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    character = _get_character(db, character_id)
    relation = _get_relation(db, character, relation_id)
    name = relation.name
    dossier_service.delete_relation(db, character, relation)
    flash(request, f"Relationship “{name}” deleted.")
    return RedirectResponse(_dossier_url(character), status_code=303)


def _get_event(db: DbSession, character: Character, event_id: int) -> CharacterEvent:
    event = db.get(CharacterEvent, event_id)
    if event is None or event.character_id != character.id:
        raise HTTPException(status_code=404)
    return event


def _events_url(character: Character, anchor: str = "evenements") -> str:
    if character.main_article_id is None:
        return f"/mj/personnages/{character.id}"
    return f"/mj/articles/{character.main_article_id}#{anchor}"


def _whole_number(value: str, field: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise dossier_service.DossierError(f"'{field}' must be a whole number", field) from exc


def _rows(keys: tuple[str, ...], *columns: list[str]) -> list[dict[str, str]]:
    return [
        dict(zip(keys, values, strict=True))
        for values in zip_longest(*columns, fillvalue="")
        if any(value.strip() for value in values)
    ]


EventShort = Annotated[str, Form(max_length=600)]
EventText = Annotated[str, Form(max_length=60_000)]
EventColumn = Annotated[list[str], Form()]


def _event_entry(
    title: str,
    session: str,
    year: str,
    age: str,
    approximate: str,
    place: str,
    place_article: str,
    text: str,
    consequences: str,
    gm_notes: str,
    people: list[dict[str, str]],
    organizations: list[dict[str, str]],
) -> dict[str, object]:
    return {
        "title": title,
        "session": session,
        "year": _whole_number(year, "year"),
        "age": _whole_number(age, "age"),
        "approximate": bool(approximate),
        "place": place,
        "place_article": place_article,
        "text": text,
        "consequences": consequences,
        "gm_notes": gm_notes,
        "people": people,
        "organizations": organizations,
    }


def _event_error(request: Request, db: DbSession, exc: dossier_service.DossierError) -> None:
    db.rollback()
    message = EVENT_ERROR_MESSAGES.get(exc.field or "", "Event not saved.")
    flash(request, f"Event not saved: {message[:1].lower()}{message[1:]}", "error")


@router.post("/personnages/{character_id}/evenements")
@router.post("/personnages/{character_id}/evenements/{event_id}")
def save_event(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    event_id: int | None = None,
    title: EventShort = "",
    session: EventShort = "",
    year: EventShort = "",
    age: EventShort = "",
    approximate: EventShort = "",
    place: EventShort = "",
    place_article: EventShort = "",
    text: EventText = "",
    consequences: EventText = "",
    gm_notes: EventText = "",
    person_name: EventColumn = [],  # noqa: B006
    person_role: EventColumn = [],  # noqa: B006
    person_article: EventColumn = [],  # noqa: B006
    organization_name: EventColumn = [],  # noqa: B006
    organization_article: EventColumn = [],  # noqa: B006
) -> Response:
    character = _get_character(db, character_id)
    event = _get_event(db, character, event_id) if event_id is not None else None
    try:
        entry = _event_entry(
            title,
            session,
            year,
            age,
            approximate,
            place,
            place_article,
            text,
            consequences,
            gm_notes,
            _rows(("name", "role", "article"), person_name, person_role, person_article),
            _rows(("name", "article"), organization_name, organization_article),
        )
        if event is None:
            event = dossier_service.add_event(db, character, entry)
            flash(request, f"Event “{event.title}” added.")
        else:
            dossier_service.update_event(db, character, event, entry)
            flash(request, f"Event “{event.title}” saved.")
    except dossier_service.DossierError as exc:
        _event_error(request, db, exc)
        return RedirectResponse(_events_url(character), status_code=303)
    return RedirectResponse(_events_url(character, f"evenement-{event.id}"), status_code=303)


@router.post("/personnages/{character_id}/evenements/{event_id}/supprimer")
def delete_event(
    request: Request, character_id: int, event_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    character = _get_character(db, character_id)
    event = _get_event(db, character, event_id)
    title = event.title
    dossier_service.delete_event(db, character, event)
    flash(request, f"Event “{title}” deleted.")
    return RedirectResponse(_events_url(character), status_code=303)
