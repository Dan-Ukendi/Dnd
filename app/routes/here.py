"""Here and Now (DM only): the party's present place, the campaign clock, the Here page."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from jinja2 import pass_context
from jinja2.runtime import Context
from sqlalchemy import select

from app.deps import CurrentDm, DbSession
from app.models import DAY_PARTS, Place
from app.services.here import here_page, present
from app.services.here.present import PART_LABELS, HereError
from app.services.scenes import scene_images
from app.templating import DISPLAY_TIMEZONE, flash, is_htmx, render, templates

dm_router = APIRouter(prefix="/mj")

HERE = "/mj/ici"
PLACES_TARGET = "here-places"
HERE_ERROR_MESSAGES = {
    "bad_day": f"The day must be a whole number from 1 to {present.MAX_DAY}.",
    "bad_part": "Choose a part of the day.",
    "bad_advance": "Unknown clock action.",
    "bad_episode": f"The episode must be a whole number from 1 to {present.MAX_EPISODE}.",
    "nothing_to_undo": "There is no move to undo.",
    "bad_source": "Unknown source.",
    "no_suggestion": "There is no suggested move to answer.",
}
Short = Annotated[str, Form(max_length=20)]


def since_label(value: datetime | None, now: datetime | None = None) -> str:
    """« since 21:40 » today, « since 26 Dec » before (Paris time); '' when unknown."""
    if value is None:
        return ""
    local = value.astimezone(DISPLAY_TIMEZONE)
    today = (now or datetime.now(DISPLAY_TIMEZONE)).astimezone(DISPLAY_TIMEZONE).date()
    if local.date() == today:
        return f"since {local:%H:%M}"
    return f"since {local.day} {local:%b}"


def _error(request: Request, exc: HereError) -> Response:
    flash(request, HERE_ERROR_MESSAGES.get(exc.code, "Not possible."), "error")
    return RedirectResponse(HERE, status_code=303)


@dm_router.get("/ici")
def here(request: Request, db: DbSession, dm: CurrentDm, q: str = "") -> Response:
    """The Here page; `?q=` with `hx-target: here-places` answers the « Move To » results."""
    q = q.strip()[:100]
    context: dict[str, object] = {
        "q": q,
        "found": scene_images.search_places(db, q) if q else None,
    }
    if is_htmx(request) and request.headers.get("hx-target") == PLACES_TARGET:
        return render(request, "here/_places.html", context)
    page = here_page.build(db)
    context.update(
        page=page,
        since=since_label(page.since),
        day_parts=[(part, PART_LABELS[part]) for part in DAY_PARTS],
    )
    return render(request, "here/here.html", context)


@dm_router.post("/ici/lieu")
def here_move(
    request: Request, db: DbSession, dm: CurrentDm, cle: Annotated[str, Form(max_length=80)]
) -> Response:
    """« We Are Here »: the party is now at the place `cle` (unknown key = 404)."""
    place = db.scalar(select(Place).where(Place.key == cle))
    if place is None:
        raise HTTPException(status_code=404)
    label = scene_images.place_label(db, place)
    if present.move_to(db, place):
        flash(request, f"The party is at {label}.", "success")
    else:
        flash(request, f"The party is already at {label}.", "success")
    return RedirectResponse(HERE, status_code=303)


@dm_router.post("/ici/annuler")
def here_undo(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    try:
        place = present.undo_move(db)
    except HereError as exc:
        db.rollback()
        return _error(request, exc)
    where = scene_images.place_label(db, place) if place is not None else "no place set"
    flash(request, f"Last move undone: back to {where}.", "success")
    return RedirectResponse(HERE, status_code=303)


@dm_router.post("/ici/temps")
def here_clock(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    quoi: Short,
    jour: Short = "",
    moment: Short = "",
) -> Response:
    """The clock: `quoi` = part | day | dawn (one step) or set (`jour`, `moment`); else 400."""
    try:
        if quoi == "set":
            day = int(jour.strip()) if jour.strip().isdigit() else 0
            when = present.set_clock(db, day, moment)
        elif quoi in present.ADVANCES:
            when = present.advance(db, quoi)
        else:
            raise HTTPException(status_code=400)
    except HereError as exc:
        # Refused before anything changed (no rollback: it would expire the error page's user).
        raise HTTPException(status_code=400) from exc
    flash(request, f"It is now {when.label}.", "success")
    return RedirectResponse(HERE, status_code=303)


@dm_router.post("/ici/episode")
def here_episode(request: Request, db: DbSession, dm: CurrentDm, numero: Short = "") -> Response:
    """The « Episode in Play » (`numero` empty = none)."""
    text = numero.strip()
    if text and not text.isdigit():
        return _error(request, HereError("bad_episode"))
    try:
        present.set_episode(db, int(text) if text else None)
    except HereError as exc:
        db.rollback()
        return _error(request, exc)
    flash(request, f"Episode {text} is in play." if text else "No episode in play.", "success")
    return RedirectResponse(HERE, status_code=303)


def _back(retour: str) -> str:
    """Where an answer to the bar returns: the local DM page it was on, else Here."""
    if retour.startswith("/mj/") and "//" not in retour and "\\" not in retour:
        return retour
    return HERE


@dm_router.post("/ici/suggestion")
def here_suggestion_answer(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    valeur: Short,
    retour: Annotated[str, Form(max_length=300)] = "",
) -> Response:
    """The bar: « We Are Here » (`valeur=oui`) moves the party, « Not Now » (`non`) drops it."""
    if valeur not in ("oui", "non"):
        raise HTTPException(status_code=400)
    yes = valeur == "oui"
    place = present.answer_suggestion(db, yes)
    if place is None:
        flash(request, HERE_ERROR_MESSAGES["no_suggestion"], "error")
    elif yes:
        flash(request, f"The party is at {scene_images.place_label(db, place)}.", "success")
    else:
        flash(request, "Suggestion dismissed: the party stays where it is.", "success")
    return RedirectResponse(_back(retour), status_code=303)


@dm_router.post("/ici/joueurs")
def here_players(request: Request, db: DbSession, dm: CurrentDm, valeur: Short) -> Response:
    """The switch « Show the time and place to players » (`valeur` 1 | 0, else 400)."""
    if valeur not in ("1", "0"):
        raise HTTPException(status_code=400)
    present.set_show_players(db, valeur == "1")
    if valeur == "1":
        flash(request, "The players now see the time, and a place only once revealed.", "success")
    else:
        flash(request, "The players no longer see the time and place.", "success")
    return RedirectResponse(HERE, status_code=303)


@pass_context
def player_here(context: Context) -> present.PlayerLine | None:
    """The place / time line of a PLAYER page (None for the DM, a visitor, without a session,
    or while the DM switch is off). Read at page load; never polled."""
    request = context.get("request")
    user = getattr(getattr(request, "state", None), "user", None)
    db = getattr(getattr(request, "state", None), "db", None)
    if user is None or db is None or user.is_dm:
        return None
    return present.player_line(db)


templates.env.globals["player_here"] = player_here


@pass_context
def here_suggestion(context: Context) -> present.Suggestion | None:
    """The move waiting for « We Are Here / Not Now », for the DM only (None for a player, a
    visitor or without a session). Read at page load; never polled."""
    request = context.get("request")
    user = getattr(getattr(request, "state", None), "user", None)
    db = getattr(getattr(request, "state", None), "db", None)
    if user is None or db is None or not user.is_dm:
        return None
    return present.pending_suggestion(db)


templates.env.globals["here_suggestion"] = here_suggestion
