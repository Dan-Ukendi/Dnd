"""The Spells page: the player's (`/joueur/sorts`), the DM's (`/mj/personnages/<id>/sorts`) and
what changes the spells (`/jeu/<id>/grimoire/…`: prepare, unprepare, done, cast a prepared spell
the dossier has no action for)."""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.deps import CurrentDm, CurrentPlayer, DbSession
from app.models import Character, Role, User
from app.routes.play import Member, _character, _respond, concentrate_on_cast
from app.services.access import dm_render_context, player_render_context
from app.services.characters import play as play_rules
from app.services.characters import spells as spell_rules
from app.services.characters.characters import characters_of
from app.services.characters.spell_page import build_spells
from app.templating import flash, render

dm_router = APIRouter(prefix="/mj/personnages")
player_router = APIRouter(prefix="/joueur")
play_router = APIRouter(prefix="/jeu")

SpellKey = Annotated[str, Form(max_length=120)]

SPELL_ERROR_MESSAGES = {
    "always": "This spell is always prepared.",
    "already": "This spell is already prepared.",
    "not_available": "This spell is not one you can prepare.",
    "closed": "You can change your prepared spells only when your class allows it.",
    "no_changes": "You have no change left: unprepare a spell you just added first.",
    "full": "Your prepared spells are full: unprepare one first.",
    "not_prepared": "This spell is not prepared.",
    "unknown_spell": "This spell is not in the rules database: give its level.",
    "not_found": "This spell is no longer on the list.",
}
ADD_KINDS = ("prepared", "always", "spellbook", "known")


def _spells_url(user: User, character: Character) -> str:
    if user.role == Role.DM:
        return f"/mj/personnages/{character.id}/sorts"
    return "/joueur/sorts"


def _back(request: Request, user: User, character: Character, message: str, kind: str) -> Response:
    flash(request, message, kind)
    return RedirectResponse(_spells_url(user, character), status_code=303)


# ----------------------------------------------------------------------------------- the pages
@player_router.get("/sorts")
def player_spells(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    from app.routes.player import session_of  # imported here: avoids an import cycle

    characters = characters_of(db, player)
    if not characters:
        raise HTTPException(status_code=404)
    character = characters[0]
    article = character.main_article
    context = player_render_context(db, player, current=article.wa_id if article else None)
    spells = build_spells(db, character, context)
    if spells is None:
        raise HTTPException(status_code=404)
    return render(
        request,
        "player/spells.html",
        {
            "view": session_of(db, player, character),
            "spells": spells,
            "nav": "actions",
            "session_mode": True,
        },
    )


@dm_router.get("/{character_id}/sorts")
def dm_spells(request: Request, character_id: int, db: DbSession, dm: CurrentDm) -> Response:
    character = db.get(Character, character_id)
    if character is None:
        raise HTTPException(status_code=404)
    spells = build_spells(db, character, dm_render_context(db), dm=True)
    return render(request, "dm/character_spells.html", {"character": character, "spells": spells})


# ------------------------------------------------------------------------------- the changes
@play_router.post("/{character_id}/grimoire/preparer")
def prepare_spell(
    request: Request, character_id: int, db: DbSession, user: Member, spell: SpellKey = ""
) -> Response:
    character = _character(db, user, character_id)
    try:
        row = spell_rules.prepare(db, character, spell, dm=user.role == Role.DM)
    except spell_rules.SpellError as exc:
        db.rollback()
        return _back(request, user, character, SPELL_ERROR_MESSAGES[exc.code], "error")
    db.commit()
    return _back(request, user, character, f"{row.name} prepared.", "success")


@play_router.post("/{character_id}/grimoire/retirer")
def unprepare_spell(
    request: Request, character_id: int, db: DbSession, user: Member, spell: SpellKey = ""
) -> Response:
    character = _character(db, user, character_id)
    try:
        row = spell_rules.unprepare(db, character, spell, dm=user.role == Role.DM)
    except spell_rules.SpellError as exc:
        db.rollback()
        return _back(request, user, character, SPELL_ERROR_MESSAGES[exc.code], "error")
    name = row.name
    db.commit()
    return _back(request, user, character, f"{name} is no longer prepared.", "success")


@play_router.post("/{character_id}/grimoire/terminer")
def finish_preparing(request: Request, character_id: int, db: DbSession, user: Member) -> Response:
    character = _character(db, user, character_id)
    spell_rules.close_allowance(character)
    db.commit()
    return _back(request, user, character, "Prepared spells saved for the day.", "success")


@play_router.post("/{character_id}/grimoire/lancer/{spell_id}")
def cast_listed_spell(
    request: Request,
    character_id: int,
    spell_id: int,
    db: DbSession,
    user: Member,
    option: Annotated[str, Form(max_length=100)] = "",
) -> Response:
    """Cast a prepared spell that has no dossier action (its tile is built from the rules)."""
    character = _character(db, user, character_id)
    plan = spell_rules.tile_plan(db, character)
    row = next((row for row in character.spells if row.id == spell_id), None)
    spell = plan.spells.get(row.spell_key) if plan is not None and row is not None else None
    if plan is None or row is None or spell is None:
        return _respond(
            request,
            db,
            user,
            character,
            "This spell is no longer on your list.",
            error=True,
            player_page="/joueur/actions",
        )
    ritual_only = plan.ritual_only(row)
    if not (plan.castable(row) or ritual_only):
        return _respond(
            request,
            db,
            user,
            character,
            "Prepare this spell first on the Spells page.",
            error=True,
            player_page="/joueur/actions",
        )
    stats = ((character.profile.combat if character.profile else None) or {}).get("stats") or {}
    made = spell_rules.catalogue_action(row, spell, stats, ritual_only=ritual_only)
    try:
        message = play_rules.cast(character, made, option)
    except play_rules.PlayError as exc:
        return _respond(
            request, db, user, character, str(exc), error=True, player_page="/joueur/actions"
        )
    spell_rules.on_cast(character)
    message = concentrate_on_cast(character, made, f"spell-{row.id}", message)
    kind, _, key = option.partition(":")
    undo = (key, 1) if kind in {"slot", "free"} and key else None
    return _respond(request, db, user, character, message, undo=undo, player_page="/joueur/actions")


# ------------------------------------------------------------------------------- DM only
@dm_router.post("/{character_id}/sorts/ajouter")
def dm_add_spell(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    name: Annotated[str, Form(max_length=120)] = "",
    kind: Annotated[str, Form(max_length=20)] = "prepared",
    level: Annotated[str, Form(max_length=1)] = "",
    source: Annotated[str, Form(max_length=80)] = "",
) -> Response:
    character = _character(db, dm, character_id)
    if kind not in ADD_KINDS or not name.strip():
        raise HTTPException(status_code=400)
    try:
        row = spell_rules.add_spell(
            db,
            character,
            name.strip(),
            level=int(level) if level.isdigit() else None,
            spellbook=kind == "spellbook",
            always_prepared=kind == "always",
            prepared=kind == "prepared",
            source=source.strip(),
            origin="dm",
        )
    except spell_rules.SpellError as exc:
        db.rollback()
        return _back(request, dm, character, SPELL_ERROR_MESSAGES[exc.code], "error")
    db.commit()
    return _back(request, dm, character, f"{row.name} added.", "success")


@dm_router.post("/{character_id}/sorts/{spell_id}/supprimer")
def dm_remove_spell(
    request: Request, character_id: int, spell_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    character = _character(db, dm, character_id)
    try:
        name = spell_rules.remove_spell(db, character, spell_id)
    except spell_rules.SpellError as exc:
        db.rollback()
        return _back(request, dm, character, SPELL_ERROR_MESSAGES[exc.code], "error")
    db.commit()
    return _back(request, dm, character, f"{name} removed.", "success")


@dm_router.post("/{character_id}/sorts/permission")
def dm_allowance(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    count: Annotated[str, Form(max_length=3)] = "0",
) -> Response:
    """Re-open (« any » or a number of changes) or close the player's permission."""
    character = _character(db, dm, character_id)
    if count == "any":
        spell_rules.grant_allowance(character, any_number=True, source="dm")
        message = "The player can change any prepared spell."
    elif count.isdigit() and int(count) <= 20:
        spell_rules.grant_allowance(character, count=int(count), source="dm")
        message = (
            f"The player can change {count} prepared spell{'s' if count != '1' else ''}."
            if int(count)
            else "The player can no longer change prepared spells."
        )
    else:
        raise HTTPException(status_code=400)
    db.commit()
    return _back(request, dm, character, message, "success")
