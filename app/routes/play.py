"""What changes a character during play (`/jeu/{character_id}/…`): Hit Points, rests, slots, dice.

`Member` is the DM or ANY player: `_character` is what checks that the character is theirs.
"""

import json
import random
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.deps import CurrentDm, DbSession, require_player, require_user
from app.models import Character, CharacterAction, Role, User
from app.services import dice
from app.services.characters import heroics
from app.services.characters import play as play_rules
from app.services.characters import spells as spell_rules
from app.templating import flash, is_htmx, render

router = APIRouter()

_system_random = random.SystemRandom()
MAX_DAMAGE_ROLLS = 4


def get_rng() -> random.Random:
    return _system_random


def require_member(request: Request, user: Annotated[User, Depends(require_user)]) -> User:
    if user.role == Role.PLAYER:
        return require_player(request, user)
    return user


Member = Annotated[User, Depends(require_member)]
Rng = Annotated[random.Random, Depends(get_rng)]
Amount = Annotated[int, Form(ge=0, le=play_rules.MAX_AMOUNT)]


def _character(db: DbSession, user: User, character_id: int) -> Character:
    character = db.get(Character, character_id)
    if character is None or (user.role != Role.DM and character.player_id != user.id):
        raise HTTPException(status_code=404)
    return character


def _dossier_url(user: User, character: Character, player_page: str) -> str:
    if user.role == Role.DM:
        if character.main_article_id:
            return f"/mj/articles/{character.main_article_id}#actions"
        return f"/mj/personnages/{character.id}"
    return player_page


def _respond(
    request: Request,
    db: DbSession,
    user: User,
    character: Character,
    message: str,
    *,
    error: bool = False,
    details: list[str] | None = None,
    undo: tuple[str, int] | None = None,
    undo_url: str | None = None,
    player_page: str = "/joueur/fiche",
    extra: dict[str, object] | None = None,
) -> Response:
    """Commit (or roll back) and answer.

    DM: the whole play panel. Player (Session mode): out-of-band fragments of every place that
    shows play state (vitals bar, Hit Points and Rests blocks, resource rows, strip, action tiles),
    and a toast message with an Undo for a cast or a use.
    """
    if error:
        db.rollback()
    else:
        db.commit()
    db.refresh(character)
    if not is_htmx(request):
        flash(request, message, "error" if error else "success")
        return RedirectResponse(_dossier_url(user, character, player_page), status_code=303)
    payload: dict[str, object] = {
        "text": message,
        "kind": "error" if error else "success",
        "details": details or [],
    }
    headers = {"HX-Trigger": json.dumps({"play-message": payload})}
    if user.role == Role.DM:
        return render(
            request,
            "components/play_panel.html",
            {"play": play_rules.play_view(character), "play_oob": True, **(extra or {})},
            headers=headers,
        )
    from app.routes.player import session_of  # imported here: avoids an import cycle

    if undo is not None and not error:
        key, amount = undo
        payload["undo"] = {
            "url": f"/jeu/{character.id}/ressources/{key}/rendre",
            "amount": amount,
        }
        payload["close"] = True
    elif undo_url is not None and not error:
        payload["undo"] = {"url": undo_url, "amount": 1}
        payload["close"] = True
    headers = {"HX-Trigger": json.dumps({"play-message": payload})}
    return render(
        request,
        "player/_play_oob.html",
        {"view": session_of(db, user, character)},
        headers=headers,
    )


@router.post("/des")
def roll_dice(
    request: Request,
    user: CurrentDm,
    rng: Rng,
    expression: Annotated[str, Form(max_length=dice.MAX_EXPRESSION_LENGTH)] = "",
    kind: Annotated[str, Form(max_length=20)] = "free",
    mode: Annotated[str, Form(max_length=20)] = "normal",
    crit: Annotated[str, Form(max_length=1)] = "",
    label: Annotated[str, Form(max_length=120)] = "",
    damage: Annotated[str, Form(max_length=300)] = "",
) -> Response:
    try:
        result = dice.roll(
            expression,
            rng,
            kind=kind,
            mode=mode if kind in dice.D20_KINDS else "normal",
            critical=crit == "1" and kind == "damage",
        )
    except dice.DiceError:
        return render(
            request,
            "components/dice_result.html",
            {"error": "Invalid dice formula.", "label": label.strip(), "expression": expression},
            status_code=422,
        )
    follow_ups = []
    if result.critical:
        for item in damage.split(";")[:MAX_DAMAGE_ROLLS]:
            try:
                follow_ups.append(dice.parse(item).text)
            except dice.DiceError:
                continue
    return render(
        request,
        "components/dice_result.html",
        {"roll": result, "label": label.strip(), "follow_ups": follow_ups},
    )


@router.post("/jeu/{character_id}/pv")
def change_hit_points(
    request: Request,
    character_id: int,
    db: DbSession,
    user: Member,
    operation: Annotated[str, Form(max_length=20)] = "",
    amount: Amount = 0,
) -> Response:
    character = _character(db, user, character_id)
    actions = {
        "degats": play_rules.take_damage,
        "soins": play_rules.heal,
        "temporaires": play_rules.set_temp_hp,
    }
    if operation not in actions:
        raise HTTPException(status_code=400)
    try:
        message = actions[operation](character, amount)
    except play_rules.PlayError as exc:
        return _respond(request, db, user, character, str(exc), error=True)
    if operation == "degats":
        concentration = heroics.after_damage(character, amount)
        message = f"{message} {concentration}" if concentration else message
    return _respond(request, db, user, character, message)


def _roll_line(roll: dice.Roll) -> str:
    values = " + ".join(str(die.value) for die in roll.dice)
    bonus = f" {dice.format_modifier(roll.modifier)}" if roll.modifier else ""
    return f"{roll.expression} : {values}{bonus} = {roll.total}"


@router.post("/jeu/{character_id}/repos-court")
def take_short_rest(
    request: Request,
    character_id: int,
    db: DbSession,
    user: Member,
    rng: Rng,
    hit_dice: Annotated[int, Form(ge=0, le=play_rules.MAX_HIT_DICE_SPENT)] = 0,
    regained: Annotated[str, Form(max_length=6)] = "",
) -> Response:
    """Short Rest. Players roll their Hit Dice with physical dice and type the total
    (`regained`); the DM area keeps the in-app roll."""
    character = _character(db, user, character_id)
    total: int | None = None
    if user.role != Role.DM and hit_dice:
        value = regained.strip()
        if not value.isdigit():
            return _respond(
                request,
                db,
                user,
                character,
                "Enter the Hit Points you regained (the total of your Hit Dice roll).",
                error=True,
            )
        total = int(value)
    try:
        report = play_rules.short_rest(character, hit_dice, rng, total)
    except play_rules.PlayError as exc:
        return _respond(request, db, user, character, str(exc), error=True)
    details = [_roll_line(roll) for roll in report.rolls]
    spells = spell_rules.on_short_rest(db, character)
    message = f"{report.message} {spells}" if spells else report.message
    return _respond(request, db, user, character, message, details=details)


@router.post("/jeu/{character_id}/repos-long")
def take_long_rest(request: Request, character_id: int, db: DbSession, user: Member) -> Response:
    character = _character(db, user, character_id)
    message = play_rules.long_rest(character).message
    extras = [spell_rules.on_long_rest(db, character), heroics.on_long_rest(character)]
    message = " ".join([message, *(extra for extra in extras if extra)])
    return _respond(request, db, user, character, message)


@router.post("/jeu/{character_id}/ressources/{key}/{operation}")
def change_resource(
    request: Request,
    character_id: int,
    key: str,
    operation: str,
    db: DbSession,
    user: Member,
    amount: Annotated[int, Form(ge=1, le=play_rules.MAX_AMOUNT)] = 1,
) -> Response:
    character = _character(db, user, character_id)
    if operation not in {"utiliser", "rendre"}:
        raise HTTPException(status_code=404)
    change = play_rules.spend if operation == "utiliser" else play_rules.restore
    try:
        message = change(character, key, amount)
    except play_rules.PlayError as exc:
        return _respond(request, db, user, character, str(exc), error=True)
    undo = (key, amount) if operation == "utiliser" else None
    return _respond(request, db, user, character, message, undo=undo, player_page="/joueur/actions")


@router.post("/jeu/{character_id}/sorts/{action_id}")
def cast_spell(
    request: Request,
    character_id: int,
    action_id: int,
    db: DbSession,
    user: Member,
    option: Annotated[str, Form(max_length=100)] = "",
) -> Response:
    character = _character(db, user, character_id)
    action = db.get(CharacterAction, action_id)
    if action is None or action.character_id != character.id:
        return _respond(
            request,
            db,
            user,
            character,
            "This spell is no longer in the dossier.",
            error=True,
            player_page="/joueur/actions",
        )
    effective = spell_rules.effective_action(spell_rules.tile_plan(db, character), action)
    if effective is None:
        return _respond(
            request,
            db,
            user,
            character,
            "Prepare this spell first on the Spells page.",
            error=True,
            player_page="/joueur/actions",
        )
    try:
        message = play_rules.cast(character, effective, option)
    except play_rules.PlayError as exc:
        return _respond(
            request, db, user, character, str(exc), error=True, player_page="/joueur/actions"
        )
    spell_rules.on_cast(character)
    message = concentrate_on_cast(character, effective, str(action.id), message)
    kind, _, key = option.partition(":")
    undo = (key, 1) if kind in {"slot", "free"} and key else None
    return _respond(request, db, user, character, message, undo=undo, player_page="/joueur/actions")


def concentrate_on_cast(
    character: Character, action: CharacterAction, tile: str, message: str
) -> str:
    """A spell marked Concentration starts it (and ends the one held before)."""
    if not action.concentration:
        return message
    return f"{message} {heroics.start(character, action.name, tile)}"


INSPIRATION_OPERATIONS = ("depenser", "annuler", "accorder", "retirer")


@router.post("/jeu/{character_id}/inspiration/{operation}")
def change_inspiration(
    request: Request,
    character_id: int,
    operation: str,
    db: DbSession,
    user: Member,
    pour: Annotated[str, Form(max_length=12)] = "",
) -> Response:
    """Heroic Inspiration. The player spends it (`depenser`, with Undo `annuler`); the DM also
    grants it (`accorder`; `pour` = another character to give it to when this one already holds
    it) and takes it away (`retirer`)."""
    character = _character(db, user, character_id)
    dm = user.role == Role.DM
    if operation not in INSPIRATION_OPERATIONS or (operation in {"accorder", "retirer"} and not dm):
        raise HTTPException(status_code=404)
    extra: dict[str, object] = {}
    try:
        if operation == "depenser":
            message = heroics.spend(character)
        elif operation == "annuler":
            message = heroics.undo_spend(character)
        elif operation == "retirer":
            message = heroics.take_away(character)
        elif pour:
            other = db.get(Character, int(pour)) if pour.isdigit() else None
            if other is None:
                raise HTTPException(status_code=404)
            message = heroics.grant(other)
        elif heroics.holds(character):
            message = (
                f"{character.name} already has Heroic Inspiration: a character can hold only "
                "one. Give it to another character instead."
            )
            extra["inspiration_choices"] = heroics.candidates(db, character)
            db.rollback()
            return _respond(request, db, user, character, message, extra=extra)
        else:
            message = heroics.grant(character)
    except heroics.HeroicError as exc:
        return _respond(request, db, user, character, str(exc), error=True)
    undo_url = f"/jeu/{character.id}/inspiration/annuler" if operation == "depenser" else None
    return _respond(request, db, user, character, message, undo_url=undo_url)


CONCENTRATION_ACTIONS = ("commencer", "fin", "garde", "perdue")


@router.post("/jeu/{character_id}/concentration")
def change_concentration(
    request: Request,
    character_id: int,
    db: DbSession,
    user: Member,
    action: Annotated[str, Form(max_length=20)] = "",
    sort: Annotated[str, Form(max_length=heroics.MAX_SPELL_NAME)] = "",
    tuile: Annotated[str, Form(max_length=heroics.MAX_TILE_KEY)] = "",
) -> Response:
    """Concentration by hand: start it on a spell cast without a slot (`commencer`, `sort`,
    `tuile`), end it (`fin`), answer the Constitution Saving Throw (`garde` = Kept, `perdue` =
    Lost)."""
    character = _character(db, user, character_id)
    if action not in CONCENTRATION_ACTIONS:
        raise HTTPException(status_code=400)
    try:
        if action == "commencer":
            message = heroics.start(character, sort, tuile)
        elif action == "fin":
            message = heroics.end(character)
        else:
            message = heroics.answer_save(character, kept=action == "garde")
    except heroics.HeroicError as exc:
        return _respond(
            request, db, user, character, str(exc), error=True, player_page="/joueur/actions"
        )
    return _respond(request, db, user, character, message, player_page="/joueur/actions")
