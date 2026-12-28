"""Monster Manual and encounters (DM only): search, stat blocks, Hit Points and uses in play."""

import json
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.deps import CurrentDm, DbSession
from app.models import Battle, Encounter, Monster, MonsterInstance
from app.routes.battles import PANEL_TARGET, board_update
from app.routes.play import Rng
from app.services.battle import battle_monsters, movement
from app.services.battle.battles import BattleError
from app.services.monsters import difficulty
from app.services.monsters import monsters as monster_rules
from app.templating import flash, is_htmx, render

dm_router = APIRouter(prefix="/mj")

PLAY_TARGET = "encounter-play"
QUICK_TARGET = "monster-quick"
BROWSE_PARTIALS = {
    "monster-browse": "monsters/_browse.html",
    "monster-results": "monsters/_results.html",
    "monster-more": "monsters/_rows.html",
}
Name = Annotated[str, Form(max_length=200)]
Selected = Annotated[str, Form(max_length=12)]
Amount = Annotated[int, Form(ge=0, le=monster_rules.MAX_AMOUNT)]
Count = Annotated[int, Form(ge=1, le=monster_rules.MAX_COPIES)]
HP_OPERATIONS = {
    "degats": monster_rules.take_damage,
    "soins": monster_rules.heal,
    "temporaires": monster_rules.set_temp_hp,
}


@dm_router.get("/monstres")
def monster_list(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    """The catalogue page; an HTMX request for one of its parts gets that part alone."""
    filters = monster_rules.Filters.parse(request.query_params)
    context = {
        "filters": filters,
        "options": monster_rules.filter_options(db),
        "results": monster_rules.browse(db, filters),
    }
    headers = {"Vary": "HX-Request, HX-Target"}
    partial = BROWSE_PARTIALS.get(request.headers.get("hx-target", ""))
    if is_htmx(request) and partial:
        return render(request, partial, context, headers=headers)
    choices = battle_monsters.encounter_choices(db)
    context["encounters"] = choices
    context["quick_selected"] = choices[0][0].id if choices else None
    return render(request, "monsters/list.html", context, headers=headers)


@dm_router.get("/monstres/{key}")
def monster_detail(request: Request, db: DbSession, dm: CurrentDm, key: str) -> Response:
    monster = monster_rules.get_monster(db, key)
    if monster is None:
        raise HTTPException(status_code=404)
    context = {
        "sheet": monster_rules.stat_block(monster),
        "encounters": battle_monsters.encounter_choices(db),
        "default_name": monster_rules.default_encounter_name(db),
    }
    return render(request, "monsters/detail.html", context)


def _add_copies(
    db: DbSession, encounter: Encounter, monster: Monster, count: int
) -> list[MonsterInstance]:
    """Copies in an encounter; in a battle's own encounter each one gets its token."""
    added = monster_rules.add_monsters(db, encounter, monster, count)
    battle = battle_monsters.battle_of(db, encounter)
    if battle is not None:
        battle_monsters.tokens_for_instances(db, battle, added)
    return added


@dm_router.post("/monstres/{key}/rencontre")
def monster_to_encounter(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    key: str,
    rencontre: Annotated[str, Form(max_length=12)] = "",
    nom: Name = "",
    nombre: Count = 1,
) -> Response:
    """Add copies of this monster to an encounter, or to a new one (`rencontre` empty). From
    the catalogue's quick add (HTMX) the answer is the quick-add bar, not a redirect."""
    monster = monster_rules.get_monster(db, key)
    if monster is None:
        raise HTTPException(status_code=404)
    quick = is_htmx(request) and request.headers.get("hx-target") == QUICK_TARGET
    try:
        if rencontre.isdigit():
            encounter = _encounter(db, int(rencontre))
        else:
            encounter = monster_rules.create_encounter(
                db, nom or monster_rules.default_encounter_name(db)
            )
        added = _add_copies(db, encounter, monster, nombre)
    except (monster_rules.MonsterError, BattleError) as exc:
        db.rollback()
        if quick:
            selected = int(rencontre) if rencontre.isdigit() else None
            return _quick_bar(request, db, selected, str(exc), error=True)
        flash(request, str(exc), "error")
        return RedirectResponse(f"/mj/monstres/{key}", status_code=303)
    db.commit()
    message = f"Added {len(added)} × {monster.name} to {encounter.name}."
    if quick:
        return _quick_bar(request, db, encounter.id, message)
    flash(request, message, "success")
    return RedirectResponse(f"/mj/rencontres/{encounter.id}?creature={added[0].id}", 303)


def _quick_bar(
    request: Request, db: DbSession, selected: int | None, message: str, *, error: bool = False
) -> Response:
    context = {
        "encounters": battle_monsters.encounter_choices(db),
        "quick_selected": selected,
        "quick_message": message,
        "quick_error": error,
    }
    return render(request, "monsters/_quick.html", context)


def _encounter(db: DbSession, encounter_id: int) -> Encounter:
    encounter = db.get(Encounter, encounter_id)
    if encounter is None:
        raise HTTPException(status_code=404)
    return encounter


def _instance(db: DbSession, encounter_id: int, instance_id: int) -> MonsterInstance:
    instance = db.get(MonsterInstance, instance_id)
    if instance is None or instance.encounter_id != encounter_id:
        raise HTTPException(status_code=404)
    return instance


@dataclass(frozen=True)
class _Seat:
    """Where an instance stands on a battle board, read before a change may remove it."""

    battle: Battle
    token_id: int
    off_map: int | None  # the token's id when it was on the map


def _seat(instance: MonsterInstance) -> _Seat | None:
    token = instance.battle_token
    if token is None:
        return None
    return _Seat(token.battle, token.id, token.id if token.placed else None)


@dm_router.get("/rencontres")
def encounter_list(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    context = {
        "encounters": monster_rules.prepared_encounters(db),
        "battles": battle_monsters.battles_with_encounter(db),
        "default_name": monster_rules.default_encounter_name(db),
    }
    return render(request, "monsters/encounters.html", context)


@dm_router.post("/rencontres")
def encounter_create(request: Request, db: DbSession, dm: CurrentDm, nom: Name = "") -> Response:
    try:
        encounter = monster_rules.create_encounter(
            db, nom or monster_rules.default_encounter_name(db)
        )
    except monster_rules.MonsterError as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return RedirectResponse("/mj/rencontres", status_code=303)
    db.commit()
    flash(request, f"{encounter.name} created: add its monsters.", "success")
    return RedirectResponse(f"/mj/rencontres/{encounter.id}", status_code=303)


def _selected(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() else None


def _readout(request: Request, db: DbSession, encounter: Encounter) -> difficulty.Readout:
    return difficulty.encounter_readout(db, encounter, difficulty.absent_ids(request.session))


def _play_page(request: Request, db: DbSession, encounter: Encounter, selected: int | None) -> dict:
    return {
        "view": monster_rules.encounter_view(db, encounter, selected),
        "monster_names": monster_rules.monster_names(db),
        "difficulty": _readout(request, db, encounter),
    }


@dm_router.get("/rencontres/{encounter_id}")
def encounter_detail(request: Request, db: DbSession, dm: CurrentDm, encounter_id: int) -> Response:
    encounter = _encounter(db, encounter_id)
    selected = _selected(request.query_params.get("creature"))
    if is_htmx(request) and request.headers.get("hx-target") == PLAY_TARGET:
        view = monster_rules.encounter_view(db, encounter, selected)
        context = {"view": view, "difficulty": _readout(request, db, encounter)}
        return render(request, "monsters/_play.html", context)
    return render(request, "monsters/encounter.html", _play_page(request, db, encounter, selected))


@dm_router.post("/rencontres/{encounter_id}/groupe")
def encounter_party(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    encounter_id: int,
    present: Annotated[list[int] | None, Form()] = None,
) -> Response:
    """Who is at the table tonight: the ticked characters count in the XP budget."""
    _encounter(db, encounter_id)
    difficulty.set_present(request.session, difficulty.party(db), present or [])
    flash(request, "Party updated.", "success")
    return RedirectResponse(f"/mj/rencontres/{encounter_id}#difficulty", status_code=303)


@dm_router.post("/rencontres/{encounter_id}/renommer")
def encounter_rename(
    request: Request, db: DbSession, dm: CurrentDm, encounter_id: int, nom: Name = ""
) -> Response:
    encounter = _encounter(db, encounter_id)
    try:
        monster_rules.rename_encounter(encounter, nom)
    except monster_rules.MonsterError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    else:
        db.commit()
        flash(request, f"Encounter renamed {encounter.name}.", "success")
    return RedirectResponse(f"/mj/rencontres/{encounter_id}", status_code=303)


@dm_router.post("/rencontres/{encounter_id}/supprimer")
def encounter_delete(request: Request, db: DbSession, dm: CurrentDm, encounter_id: int) -> Response:
    encounter = _encounter(db, encounter_id)
    name = encounter.name
    battle = battle_monsters.battle_of(db, encounter)
    if battle is not None:
        flash(request, f"This encounter belongs to the battle {battle.name}.", "error")
        return RedirectResponse(f"/mj/rencontres/{encounter_id}", status_code=303)
    db.delete(encounter)
    db.commit()
    flash(request, f"{name} deleted.", "success")
    return RedirectResponse("/mj/rencontres", status_code=303)


@dm_router.post("/rencontres/{encounter_id}/monstres")
def encounter_add(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    encounter_id: int,
    monstre: Name = "",
    nombre: Count = 1,
) -> Response:
    encounter = _encounter(db, encounter_id)
    monster = monster_rules.find_monster(db, monstre)
    if monster is None:
        flash(request, "No monster of that name: pick one from the list.", "error")
        return RedirectResponse(f"/mj/rencontres/{encounter_id}", status_code=303)
    try:
        added = _add_copies(db, encounter, monster, nombre)
    except (monster_rules.MonsterError, BattleError) as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return RedirectResponse(f"/mj/rencontres/{encounter_id}", status_code=303)
    db.commit()
    flash(request, f"Added {len(added)} × {monster.name}.", "success")
    return RedirectResponse(
        f"/mj/rencontres/{encounter_id}?creature={added[0].id}", status_code=303
    )


def _answer(
    request: Request,
    db: DbSession,
    encounter: Encounter,
    selected: int | None,
    message: str,
    *,
    error: bool = False,
    details: list[str] | None = None,
    seat: _Seat | None = None,
) -> Response:
    """Commit (or roll back) a play change. HTMX: the play area (roster + selected sheet) and
    the message for the dice log; otherwise flash and back to the encounter page. Asked by the
    battle board (`HX-Target: battle-panel`): the board's fragments, its token selected."""
    if is_htmx(request) and request.headers.get("hx-target") == PANEL_TARGET:
        if seat is None:  # its token was removed on another screen: the board starts again
            db.rollback()
            return Response(headers={"HX-Refresh": "true"})
        return board_update(
            request,
            db,
            seat.battle,
            seat.token_id,
            message,
            error=error,
            details=details,
            off_map=seat.off_map,
        )
    if error:
        db.rollback()
    else:
        db.commit()
    db.expire_all()
    if not is_htmx(request):
        flash(request, message, "error" if error else "success")
        suffix = f"?creature={selected}" if selected else ""
        return RedirectResponse(f"/mj/rencontres/{encounter.id}{suffix}", status_code=303)
    payload = {"text": message, "kind": "error" if error else "success", "details": details or []}
    headers = {"HX-Trigger": json.dumps({"play-message": payload})}
    view = monster_rules.encounter_view(db, encounter, selected)
    context = {"view": view, "difficulty": _readout(request, db, encounter)}
    return render(request, "monsters/_play.html", context, headers=headers)


@dm_router.post("/rencontres/{encounter_id}/creatures/{instance_id}/pv")
def instance_hit_points(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    encounter_id: int,
    instance_id: int,
    operation: Annotated[str, Form(max_length=20)] = "",
    amount: Amount = 0,
    vue: Selected = "",
) -> Response:
    instance = _instance(db, encounter_id, instance_id)
    change = HP_OPERATIONS.get(operation)
    if change is None:
        raise HTTPException(status_code=400)
    selected = _selected(vue) or instance.id
    seat = _seat(instance)
    try:
        message = change(instance, amount)
    except monster_rules.MonsterError as exc:
        return _answer(request, db, instance.encounter, selected, str(exc), error=True, seat=seat)
    return _answer(request, db, instance.encounter, selected, message, seat=seat)


@dm_router.post("/rencontres/{encounter_id}/creatures/{instance_id}/usages/{key}/{operation}")
def instance_use(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    encounter_id: int,
    instance_id: int,
    key: str,
    operation: str,
    rng: Rng,
    vue: Selected = "",
) -> Response:
    """`utiliser` spends a use, `rendre` gives one back, `recharger` rolls the Recharge d6."""
    instance = _instance(db, encounter_id, instance_id)
    selected = _selected(vue) or instance.id
    seat = _seat(instance)
    try:
        if operation == "utiliser":
            message = monster_rules.spend(instance, key)
        elif operation == "rendre":
            message = monster_rules.restore(instance, key)
        elif operation == "recharger":
            message = monster_rules.roll_recharge(instance, key, rng)
        else:
            raise HTTPException(status_code=404)
    except monster_rules.MonsterError as exc:
        return _answer(request, db, instance.encounter, selected, str(exc), error=True, seat=seat)
    return _answer(request, db, instance.encounter, selected, message, seat=seat)


@dm_router.post("/rencontres/{encounter_id}/creatures/{instance_id}/{operation}")
def instance_operation(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    encounter_id: int,
    instance_id: int,
    operation: str,
    rng: Rng,
    vue: Selected = "",
    valeur: Annotated[str, Form(max_length=monster_rules.NOTES_LENGTH)] = "",
) -> Response:
    """Turn, rest, lair, defeat, notes, battle token and removal of one instance."""
    instance = _instance(db, encounter_id, instance_id)
    encounter = instance.encounter
    selected = _selected(vue) or instance.id
    seat = _seat(instance)
    details: list[str] = []
    try:
        if operation == "debut-tour":
            report = monster_rules.start_turn(instance, rng)
            message, details = report.message, report.details
            if instance.battle_token is not None:
                movement.dm_give_back(db, instance.battle_token)
        elif operation == "repos-long":
            message = monster_rules.long_rest(instance)
        elif operation == "antre":
            message = monster_rules.set_lair(instance, in_lair=valeur == "1")
        elif operation == "vaincu":
            message = monster_rules.set_defeated(instance, defeated=valeur == "1")
        elif operation == "notes":
            message = monster_rules.set_notes(instance, valeur)
        elif operation == "concentration":
            message = monster_rules.set_concentration(instance, valeur)
        elif operation in {"concentration-gardee", "concentration-perdue"}:
            message = monster_rules.answer_concentration(
                instance, kept=operation == "concentration-gardee"
            )
        elif operation == "pion":
            message = monster_rules.link_token(db, instance, _selected(valeur))
        elif operation == "retirer":
            message = f"{instance.label} removed from the encounter."
            selected = None if selected == instance.id else selected
            battle_monsters.remove_instance(db, instance)
        else:
            raise HTTPException(status_code=404)
    except monster_rules.MonsterError as exc:
        return _answer(request, db, encounter, selected, str(exc), error=True, seat=seat)
    return _answer(
        request,
        db,
        encounter,
        selected,
        message,
        details=details,
        seat=seat,
    )
