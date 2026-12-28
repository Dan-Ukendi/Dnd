"""Travel (DM only): journeys played day by day on the DMG / PHB travel rules."""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.deps import CurrentDm, DbSession
from app.models import TRAVEL_PACES, TRAVEL_TERRAINS, Journey, JourneyLeg, JourneyStep
from app.routes.play import Rng
from app.services.here import present
from app.services.monsters import difficulty
from app.services.monsters import monsters as monster_rules
from app.services.travel import engine, travel_data
from app.services.travel import journeys as jr
from app.services.travel import view as travel_view
from app.templating import flash, is_htmx, render

dm_router = APIRouter(prefix="/mj/voyages")

PLAY_TARGET = "journey-play"
ERROR_MESSAGES = {
    "party": "Tick at least one character of the party.",
    "pace": "Choose a pace: Slow, Normal or Fast.",
    "legs": "Fill in at least one leg: a terrain and a distance.",
    "terrain": "Choose a terrain for every leg.",
    "distance": "A leg's distance is a number of miles (or days) above zero.",
    "vehicle": "Choose a vehicle from the list.",
    "hours": "Travel hours per day go from 1 to 24.",
    "chance": "Choose an encounter chance from the list.",
    "difficulty": "Choose a difficulty: Low, Moderate or High.",
    "name": "Enter a name for the journey.",
    "too_many_legs": "A journey has at most 30 legs.",
    "leg_started": "Only a leg not yet started can be changed.",
    "traveller": "No such traveller in this journey.",
    "supplies": "Enter at least one change of supplies.",
    "mode": "Unknown way to advance.",
    "over": "This journey is over.",
    "open_step": "Answer the current step first.",
    "not_open": "This step is already answered.",
    "issue": "That answer does not fit this step.",
    "not_encounter": "This is not an encounter waiting to be played.",
    "fixed_encounter": "These creatures come from your table: choose another creature instead.",
    "monster": "No monster of that name: pick one from the list.",
    "count": "Choose from 1 to 20 creatures.",
    "no_creature": "Add a creature before preparing the encounter.",
    "note": "Write the note (2,000 characters at most).",
    "nothing_to_undo": "Nothing to undo.",
}
Text = Annotated[str, Form(max_length=200)]


def _data(db: DbSession) -> travel_data.TravelData:
    data = travel_data.load(db)
    if data is None:
        raise HTTPException(status_code=409, detail="travel rules not loaded")
    return data


def _journey(db: DbSession, journey_id: int) -> Journey:
    journey = db.scalar(
        select(Journey)
        .where(Journey.id == journey_id)
        .options(selectinload(Journey.legs), selectinload(Journey.steps))
    )
    if journey is None:
        raise HTTPException(status_code=404)
    return journey


def _step(journey: Journey, step_id: int) -> JourneyStep:
    step = next((item for item in journey.steps if item.id == step_id), None)
    if step is None:
        raise HTTPException(status_code=404)
    return step


def _message(exc: jr.TravelError) -> str:
    return ERROR_MESSAGES.get(exc.code, "That did not work.")


def _back(journey_id: int, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/mj/voyages/{journey_id}{anchor}", status_code=303)


def _page(request: Request, db: DbSession, journey: Journey) -> dict:
    data = travel_data.load(db)
    return {
        "view": travel_view.journey_view(db, journey, data),
        "places": jr.place_options(db),
        "terrains": TRAVEL_TERRAINS,
        "paces": TRAVEL_PACES,
        "chances": jr.CHANCE_LABELS,
        "chance": jr.chance_key((journey.settings.get("encounters") or {}).get("fallback")),
        "difficulties": difficulty.DIFFICULTY_LABELS,
        "monster_names": monster_rules.monster_names(db),
        # The « We Are Here / Not Now » bar is in the play area, not above the page.
        "suggestion_in_page": True,
    }


def _answer(
    request: Request, db: DbSession, journey: Journey, message: str, *, error: bool = False
) -> Response:
    """Commit (or roll back), then the play area (HTMX) or the journey page. Every travel action
    that plays the journey answers here (undo included): after a success the Here and Now clock
    follows the journey (`present.follow_journey`, absolute, so an undo takes it back)."""
    if error:
        db.rollback()
    else:
        db.commit()
        present.follow_journey(db, journey)
    if is_htmx(request) and request.headers.get("hx-target") == PLAY_TARGET:
        db.expire_all()
        journey = _journey(db, journey.id)
        context = {**_page(request, db, journey), "message": message, "error": error}
        return render(request, "travel/_play.html", context)
    flash(request, message, "error" if error else "success")
    return _back(journey.id, "#journey-play")


@dm_router.get("")
def journey_list(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    active, ended = travel_view.journeys_list(db)
    context = {"active": active, "ended": ended, "loaded": travel_data.load(db) is not None}
    return render(request, "travel/list.html", context)


@dm_router.get("/nouveau")
def journey_new(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    data = travel_data.load(db)
    context: dict = {"loaded": data is not None, "data": data}
    if data is not None:
        party = jr.default_party(db, difficulty.absent_ids(request.session))
        settings = jr.default_settings(data, party)
        route = request.query_params.get("route") or ""
        context.update(
            {
                "party": party,
                "settings": settings,
                "chance": jr.chance_key(settings["encounters"]["fallback"]),
                "chances": jr.CHANCE_LABELS,
                "difficulties": difficulty.DIFFICULTY_LABELS,
                "places": jr.place_options(db),
                "terrains": TRAVEL_TERRAINS,
                "paces": TRAVEL_PACES,
                "values": jr.route_prefill(data, db, route) if route else {},
                "legs": range(1, jr.FORM_LEGS + 1),
                "companions": range(1, jr.MAX_COMPANIONS + 1),
            }
        )
    return render(request, "travel/new.html", context)


@dm_router.post("")
async def journey_create(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    data = travel_data.load(db)
    if data is None:
        flash(request, "The travel rules are not loaded. Run import-travel.", "error")
        return RedirectResponse("/mj/voyages", status_code=303)
    form = await request.form()
    try:
        journey = jr.create_journey(db, data, form)
    except jr.TravelError as exc:
        db.rollback()
        flash(request, _message(exc), "error")
        return RedirectResponse("/mj/voyages/nouveau", status_code=303)
    db.commit()
    flash(request, f"{journey.name} is ready: press Next Interaction or Next Day.", "success")
    return _back(journey.id)


@dm_router.get("/{journey_id}")
def journey_page(request: Request, db: DbSession, dm: CurrentDm, journey_id: int) -> Response:
    journey = _journey(db, journey_id)
    return render(request, "travel/journey.html", _page(request, db, journey))


@dm_router.post("/{journey_id}/suivant")
def journey_next(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    rng: Rng,
    journey_id: int,
    mode: Annotated[str, Form(max_length=12)] = "interaction",
) -> Response:
    journey = _journey(db, journey_id)
    data = _data(db)
    try:
        created = engine.advance(db, journey, data, mode, rng)
    except jr.TravelError as exc:
        return _answer(request, db, journey, _message(exc), error=True)
    if not created:
        return _answer(request, db, journey, "Answer the current step first.", error=True)
    return _answer(request, db, journey, created[-1].title)


@dm_router.post("/{journey_id}/etapes/{step_id}")
async def step_resolve(
    request: Request, db: DbSession, dm: CurrentDm, rng: Rng, journey_id: int, step_id: int
) -> Response:
    journey = _journey(db, journey_id)
    step = _step(journey, step_id)
    form = await request.form()
    issue = str(form.get("issue") or "")[:12]
    try:
        engine.resolve(db, journey, _data(db), step, issue, form, rng)
    except jr.TravelError as exc:
        return _answer(request, db, journey, _message(exc), error=True)
    return _answer(request, db, journey, f"{step.title}: done.")


@dm_router.post("/{journey_id}/etapes/{step_id}/rencontre")
def step_prepare(
    request: Request, db: DbSession, dm: CurrentDm, journey_id: int, step_id: int
) -> Response:
    journey = _journey(db, journey_id)
    step = _step(journey, step_id)
    try:
        engine.prepare(db, journey, step)
    except (jr.TravelError, monster_rules.MonsterError) as exc:
        message = _message(exc) if isinstance(exc, jr.TravelError) else str(exc)
        return _answer(request, db, journey, message, error=True)
    return _answer(request, db, journey, "Encounter prepared: play it or start a battle.")


@dm_router.post("/{journey_id}/etapes/{step_id}/tirer")
def step_draw_again(
    request: Request, db: DbSession, dm: CurrentDm, rng: Rng, journey_id: int, step_id: int
) -> Response:
    journey = _journey(db, journey_id)
    step = _step(journey, step_id)
    try:
        engine.draw_again(db, journey, _data(db), step, rng)
    except jr.TravelError as exc:
        return _answer(request, db, journey, _message(exc), error=True)
    return _answer(request, db, journey, step.title)


@dm_router.post("/{journey_id}/etapes/{step_id}/creature")
def step_creature(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    journey_id: int,
    step_id: int,
    monstre: Text = "",
    nombre: Annotated[int, Form(ge=1, le=20)] = 1,
    ajouter: Annotated[str, Form(max_length=3)] = "",
) -> Response:
    journey = _journey(db, journey_id)
    step = _step(journey, step_id)
    try:
        engine.choose_creature(db, step, monstre, nombre, add=ajouter == "1")
    except jr.TravelError as exc:
        return _answer(request, db, journey, _message(exc), error=True)
    return _answer(request, db, journey, step.title)


@dm_router.post("/{journey_id}/annuler")
def journey_undo(request: Request, db: DbSession, dm: CurrentDm, journey_id: int) -> Response:
    journey = _journey(db, journey_id)
    removed = jr.undo(db, journey)
    if not removed:
        return _answer(request, db, journey, ERROR_MESSAGES["nothing_to_undo"], error=True)
    return _answer(request, db, journey, f"Undone: {removed} steps removed.")


@dm_router.post("/{journey_id}/pistage")
def journey_tracking(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    rng: Rng,
    journey_id: int,
    qui: Annotated[str, Form(max_length=12)] = "",
    avantage: Annotated[str, Form(max_length=12)] = "normal",
) -> Response:
    journey = _journey(db, journey_id)
    try:
        engine.tracking(db, journey, _data(db), qui, avantage, rng)
    except jr.TravelError as exc:
        return _answer(request, db, journey, _message(exc), error=True)
    return _answer(request, db, journey, "Tracking check added.")


@dm_router.post("/{journey_id}/note")
def journey_note(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    rng: Rng,
    journey_id: int,
    texte: Annotated[str, Form(max_length=jr.MAX_NOTE)] = "",
) -> Response:
    journey = _journey(db, journey_id)
    text = texte.strip()
    if not text:
        return _answer(request, db, journey, ERROR_MESSAGES["note"], error=True)
    engine.note(db, journey, _data(db), text, rng)
    return _answer(request, db, journey, "Note added.")


@dm_router.post("/{journey_id}/vivres")
async def journey_supplies(
    request: Request, db: DbSession, dm: CurrentDm, rng: Rng, journey_id: int
) -> Response:
    journey = _journey(db, journey_id)
    form = await request.form()
    try:
        changes = jr.adjust_supplies(journey, form)
    except jr.TravelError as exc:
        return _answer(request, db, journey, _message(exc), error=True)
    reason = " ".join(str(form.get("raison") or "").split())[:200]
    labels = {
        "rations_days": "days of Rations",
        "water_gallons": "gallons of water",
        "feed_days": "days of Feed",
    }
    text = ", ".join(f"{value:+g} {labels[key]}" for key, value in changes.items())
    engine.note(
        db,
        journey,
        _data(db),
        text + (f" ({reason})" if reason else ""),
        rng,
        kind="supplies",
        title="Supplies adjusted",
    )
    return _answer(request, db, journey, "Supplies adjusted.")


@dm_router.post("/{journey_id}/voyageurs/{traveller_id}")
async def journey_traveller(
    request: Request, db: DbSession, dm: CurrentDm, rng: Rng, journey_id: int, traveller_id: str
) -> Response:
    journey = _journey(db, journey_id)
    form = await request.form()
    try:
        message = jr.edit_traveller(journey, traveller_id[:12], form)
    except jr.TravelError as exc:
        return _answer(request, db, journey, _message(exc), error=True)
    if form.get("exhaustion") in ("plus", "moins"):
        engine.note(db, journey, _data(db), message, rng, kind="exhaustion", title="Exhaustion")
    return _answer(request, db, journey, message)


@dm_router.post("/{journey_id}/troncons")
async def journey_add_leg(
    request: Request, db: DbSession, dm: CurrentDm, journey_id: int
) -> Response:
    journey = _journey(db, journey_id)
    form = await request.form()
    try:
        jr.add_leg(db, _data(db), journey, form)
    except jr.TravelError as exc:
        db.rollback()
        flash(request, _message(exc), "error")
        return _back(journey_id, "#route")
    db.commit()
    flash(request, "Leg added.", "success")
    return _back(journey_id, "#route")


@dm_router.post("/{journey_id}/troncons/{leg_id}")
async def journey_edit_leg(
    request: Request, db: DbSession, dm: CurrentDm, journey_id: int, leg_id: int
) -> Response:
    journey = _journey(db, journey_id)
    leg = db.get(JourneyLeg, leg_id)
    if leg is None or leg.journey_id != journey.id:
        raise HTTPException(status_code=404)
    form = await request.form()
    try:
        jr.edit_leg(db, _data(db), journey, leg, form)
    except jr.TravelError as exc:
        db.rollback()
        flash(request, _message(exc), "error")
        return _back(journey_id, "#route")
    db.commit()
    flash(request, "Route updated.", "success")
    return _back(journey_id, "#route")


@dm_router.post("/{journey_id}/modifier")
async def journey_settings(
    request: Request, db: DbSession, dm: CurrentDm, journey_id: int
) -> Response:
    journey = _journey(db, journey_id)
    form = await request.form()
    try:
        jr.edit_settings(_data(db), journey, form)
    except jr.TravelError as exc:
        db.rollback()
        flash(request, _message(exc), "error")
        return _back(journey_id, "#settings")
    db.commit()
    flash(request, "Settings saved.", "success")
    return _back(journey_id, "#settings")


@dm_router.post("/{journey_id}/terminer")
def journey_abandon(request: Request, db: DbSession, dm: CurrentDm, journey_id: int) -> Response:
    from datetime import UTC, datetime

    journey = _journey(db, journey_id)
    if journey.status == "active":
        journey.status, journey.ended_at = "abandoned", datetime.now(UTC)
    db.commit()
    present.follow_journey(db, journey)  # last follow, then the clock is the DM's again
    flash(request, f"{journey.name} abandoned.", "success")
    return _back(journey_id)


@dm_router.post("/{journey_id}/supprimer")
def journey_delete(request: Request, db: DbSession, dm: CurrentDm, journey_id: int) -> Response:
    journey = _journey(db, journey_id)
    name = journey.name
    db.delete(journey)
    db.commit()
    flash(request, f"{name} deleted.", "success")
    return RedirectResponse("/mj/voyages", status_code=303)
