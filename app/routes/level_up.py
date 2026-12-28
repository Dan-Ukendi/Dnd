"""Level Up: the DM grants the next level (`/mj/personnages/<id>/niveau`, the whole party at
`/mj/niveaux/groupe`), the player goes through the steps (`/joueur/niveau`), the answers and the
Confirm are posted to `/jeu/<id>/niveau/…` (the DM may answer in the player's place)."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.deps import CurrentDm, CurrentPlayer, DbSession
from app.models import Character, CharacterLevelUp, Role, User
from app.routes.play import Member, _character
from app.routes.player import session_of
from app.services.characters import level_up as level_rules
from app.services.characters import spells as spell_rules
from app.services.characters.characters import characters_of, list_characters
from app.templating import flash, render

dm_router = APIRouter(prefix="/mj")
player_router = APIRouter(prefix="/joueur")
play_router = APIRouter(prefix="/jeu")

LEVEL_UP_ERROR_MESSAGES = {
    "no_class": "This character's class and level are not in the rules database: "
    "Level Up is not supported for it.",
    "multiclass": "Level Up does not support multiclass characters yet.",
    "max_level": "This character is already level 20.",
    "open": "A Level Up is already waiting for this character.",
    "exists": "This level was already granted: check the character's sheet.",
    "not_open": "No Level Up is waiting.",
    "unknown_step": "This step is no longer part of the Level Up.",
    "bad_roll": "Type the number your Hit Point Die shows, or take the fixed value.",
    "count": "Choose exactly the number asked.",
    "invalid": "That choice is not available.",
    "replace": "Pick what you give up and what you take, or keep everything.",
    "same_level": "The new spell must be of the same level as the one you give up.",
    "cap": "An ability score would go above its maximum.",
    "incomplete": "Some steps are not done yet.",
    "nothing_done": "There is no completed Level Up to undo.",
    "open_after": "Cancel the waiting Level Up first.",
    "caught_up": "The dossier file already holds this level: change the file instead.",
}
StepIndex = Annotated[int, Query(ge=0, le=200)]


def _flow_url(user: User, character: Character) -> str:
    if user.role == Role.DM:
        return f"/mj/personnages/{character.id}/niveau"
    return "/joueur/niveau"


def _start_index(plan: level_rules.Plan) -> int:
    """Where the flow opens: the overview for a fresh Level Up, else the first step left (the
    review when everything is answered)."""
    if plan.record.status == "pending":
        return 0
    for index, step in enumerate(plan.steps, start=1):
        if not step.done:
            return index
    return len(plan.steps) + 1


def flow_context(
    db: Session, character: Character, record: CharacterLevelUp, etape: int | None
) -> dict[str, object]:
    plan = level_rules.build_plan(db, character, record)
    total = len(plan.steps)
    index = _start_index(plan) if etape is None else min(etape, total + 1)
    step = plan.steps[index - 1] if 1 <= index <= total else None
    preview = level_rules.preview(db, character, plan) if index == total + 1 else None
    return {
        "plan": plan,
        "index": index,
        "total": total,
        "step": step,
        "preview": preview,
        "character": character,
    }


# ------------------------------------------------------------------------------------ player
@player_router.get("/niveau")
def player_level_up(
    request: Request, db: DbSession, player: CurrentPlayer, etape: StepIndex | None = None
) -> Response:
    characters = characters_of(db, player)
    record = level_rules.open_record(characters[0]) if characters else None
    if record is None:
        raise HTTPException(status_code=404)
    character = characters[0]
    try:
        context = flow_context(db, character, record, etape)
    except level_rules.LevelUpError as exc:
        raise HTTPException(status_code=404) from exc
    return render(
        request,
        "player/level_up.html",
        {
            **context,
            "view": session_of(db, player, character),
            "nav": "profile",
            "session_mode": True,
            "flow_url": "/joueur/niveau",
        },
    )


# ---------------------------------------------------------------------- answers and Confirm
def _form_lists(form: dict[str, list[str]]) -> dict[str, list[str]]:
    return {key: [value[:300] for value in values][:40] for key, values in form.items()}


@play_router.post("/{character_id}/niveau/etape")
async def save_step(request: Request, character_id: int, db: DbSession, user: Member) -> Response:
    character = _character(db, user, character_id)
    raw = await request.form()
    form = _form_lists({key: [str(v) for v in raw.getlist(key)] for key in raw})
    step_id = (form.get("step") or [""])[0]
    current = (form.get("etape") or ["1"])[0]
    url = _flow_url(user, character)
    try:
        level_rules.save_answer(db, character, step_id, form)
    except level_rules.LevelUpError as exc:
        db.rollback()
        flash(request, LEVEL_UP_ERROR_MESSAGES[exc.code], "error")
        index = int(current) if current.isdigit() else 1
        return RedirectResponse(f"{url}?etape={index}", status_code=303)
    db.commit()
    db.refresh(character)
    plan = level_rules.build_plan(db, character)
    ids = [step.id for step in plan.steps]
    index = ids.index(step_id) + 2 if step_id in ids else 1
    return RedirectResponse(f"{url}?etape={index}", status_code=303)


@play_router.post("/{character_id}/niveau/confirmer")
def confirm(request: Request, character_id: int, db: DbSession, user: Member) -> Response:
    character = _character(db, user, character_id)
    url = _flow_url(user, character)
    try:
        record = level_rules.complete(db, character, by="dm" if user.role == Role.DM else "player")
    except level_rules.LevelUpError as exc:
        db.rollback()
        flash(request, LEVEL_UP_ERROR_MESSAGES[exc.code], "error")
        return RedirectResponse(url, status_code=303)
    level = record.to_level
    db.commit()
    if user.role == Role.DM:
        flash(request, f"{character.name} is now level {level}.", "success")
        return RedirectResponse(url, status_code=303)
    flash(request, f"Level Up done: you are now level {level}.", "success")
    return RedirectResponse("/joueur/fiche", status_code=303)


# ---------------------------------------------------------------------------------------- DM
@dm_router.get("/personnages/{character_id}/niveau")
def dm_level_up(
    request: Request,
    character_id: int,
    db: DbSession,
    dm: CurrentDm,
    etape: StepIndex | None = None,
) -> Response:
    character = db.get(Character, character_id)
    if character is None:
        raise HTTPException(status_code=404)
    caster = spell_rules.caster_of(db, character)
    record = level_rules.open_record(character)
    context: dict[str, object] = {"character": character, "plan": None}
    if record is not None:
        try:
            context = flow_context(db, character, record, etape)
        except level_rules.LevelUpError as exc:
            context["flow_error"] = LEVEL_UP_ERROR_MESSAGES[exc.code]
    problem = level_rules.problem(db, character)
    done = level_rules.done_records(character)
    return render(
        request,
        "dm/character_level_up.html",
        {
            **context,
            "character": character,
            "caster": caster,
            "record": record,
            "problem": LEVEL_UP_ERROR_MESSAGES.get(problem or "") if problem != "open" else None,
            "done": list(reversed(done)),
            "last": done[-1] if done else None,
            "flow_url": f"/mj/personnages/{character.id}/niveau",
            "status_labels": level_rules.STATUS_LABELS,
        },
    )


def _dm_back(request: Request, character: Character, message: str, kind: str) -> Response:
    flash(request, message, kind)
    return RedirectResponse(f"/mj/personnages/{character.id}/niveau", status_code=303)


@dm_router.post("/personnages/{character_id}/niveau/accorder")
def dm_grant(request: Request, character_id: int, db: DbSession, dm: CurrentDm) -> Response:
    character = _character(db, dm, character_id)
    try:
        record = level_rules.grant(db, character)
    except level_rules.LevelUpError as exc:
        db.rollback()
        return _dm_back(request, character, LEVEL_UP_ERROR_MESSAGES[exc.code], "error")
    level = record.to_level
    db.commit()
    return _dm_back(
        request,
        character,
        f"Level {level} granted: the player can now make their choices.",
        "success",
    )


@dm_router.post("/personnages/{character_id}/niveau/annuler")
def dm_cancel(request: Request, character_id: int, db: DbSession, dm: CurrentDm) -> Response:
    character = _character(db, dm, character_id)
    try:
        level_rules.cancel(db, character)
    except level_rules.LevelUpError as exc:
        db.rollback()
        return _dm_back(request, character, LEVEL_UP_ERROR_MESSAGES[exc.code], "error")
    db.commit()
    return _dm_back(request, character, "The waiting Level Up is cancelled.", "success")


@dm_router.post("/personnages/{character_id}/niveau/defaire")
def dm_undo(request: Request, character_id: int, db: DbSession, dm: CurrentDm) -> Response:
    character = _character(db, dm, character_id)
    try:
        record = level_rules.undo_last(db, character)
    except level_rules.LevelUpError as exc:
        db.rollback()
        return _dm_back(request, character, LEVEL_UP_ERROR_MESSAGES[exc.code], "error")
    level = record.from_level
    db.commit()
    return _dm_back(
        request, character, f"Undone: {character.name} is level {level} again.", "success"
    )


@dm_router.post("/niveaux/groupe")
def dm_party(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    """Grant the next level to every character of an active player that supports it."""
    granted: list[str] = []
    skipped: list[str] = []
    for character in list_characters(db):
        if character.player is None or not character.player.is_active:
            continue
        try:
            record = level_rules.grant(db, character)
        except level_rules.LevelUpError as exc:
            skipped.append(f"{character.name} ({LEVEL_UP_ERROR_MESSAGES[exc.code]})")
            continue
        granted.append(f"{character.name} (level {record.to_level})")
    db.commit()
    parts = []
    if granted:
        parts.append("Level Up granted to " + ", ".join(granted) + ".")
    if skipped:
        parts.append("Not granted: " + "; ".join(skipped))
    flash(
        request, " ".join(parts) or "No character to level up.", "success" if granted else "error"
    )
    return RedirectResponse("/mj/personnages", status_code=303)
