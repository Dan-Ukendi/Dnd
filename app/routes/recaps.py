"""Session Recaps: the session pages, the DM editor and the « Display » presentation.

URLs `/mj|joueur/aventure/sessions/<n>[/display]`. Not the TV Display of Scene Images
(`/mj/display`) and not the player « Session » mode.
"""

import hashlib
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from app.deps import CurrentDm, CurrentPlayer, DbSession
from app.models import RECAP_LINE_KINDS, RecapLine, RecapMoment, SessionRecap, User
from app.routes.scenes import now_context
from app.services import recaps, scene_images
from app.services.media_processing import MAX_UPLOAD_BYTES, MediaError
from app.services.recaps import PersonEntry, RecapError
from app.templating import flash, render

dm_router = APIRouter(prefix="/mj/aventure/sessions")
player_router = APIRouter(prefix="/joueur/aventure/sessions")

LIST_URL = "/mj/aventure/sessions"
IMAGE_CACHE = "private, max-age=86400"
ERROR_MESSAGES = {
    "bad_number": "Give a session number between 1 and 9999.",
    "number_taken": "A recap already exists for that session number.",
    "report_missing": "No World Anvil article has that exact title.",
    "bad_value": "Unknown value.",
    "place_missing": "No place has that key.",
    "person_missing": "That person no longer exists.",
    "scene_not_ready": "That generated image is not finished.",
    "empty_text": "Write the text of the line.",
    "missing_file": "Choose an image to upload.",
    "empty_file": "The uploaded file is empty.",
    "file_too_large": "The file exceeds the maximum size of 15 MB.",
    "image_too_large": "The image is too large (60 megapixels at most).",
    "unsupported_type": "Unsupported format: upload a JPEG, PNG or WebP image.",
    "invalid_image": "The image is unreadable or damaged.",
}
LINE_LABELS = {"loot": "Loot and Rewards", "thread": "Open Thread", "encounter": "People Met"}


def _error(request: Request, code: str) -> None:
    flash(request, ERROR_MESSAGES.get(code, "Could not save."), "error")


def _recap(db: DbSession, number: int) -> SessionRecap:
    recap = recaps.load_recap(db, number)
    if recap is None:
        raise HTTPException(status_code=404)
    return recap


def _player_recap(db: DbSession, number: int, player: User) -> SessionRecap:
    recap = recaps.load_recap(db, number)
    if recap is None or not recaps.can_open(recap, player):
        raise HTTPException(status_code=404)
    return recap


def _page_url(number: int) -> str:
    return f"{LIST_URL}/{number}"


def _image_response(request: Request, recap: SessionRecap, moment_id: int, thumb: bool) -> Response:
    moment = recaps.get_moment(recap, moment_id)
    if moment is None or not moment.has_image:
        raise HTTPException(status_code=404)
    data = moment.thumbnail if thumb else moment.image
    if not data:
        raise HTTPException(status_code=404)
    digest = hashlib.sha256(data).hexdigest()[:20]
    etag = f'"recap-{moment.id}-{"thumb" if thumb else "full"}-{digest}"'
    headers = {"ETag": etag, "Cache-Control": IMAGE_CACHE, "X-Content-Type-Options": "nosniff"}
    candidates = {
        item.strip().removeprefix("W/")
        for item in request.headers.get("if-none-match", "").split(",")
    }
    if etag in candidates or "*" in candidates:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="image/webp", headers=headers)


def _session_page(request: Request, db: DbSession, recap: SessionRecap, user: User) -> Response:
    view = recaps.build_recap(db, recap, user)
    context: dict[str, object] = {"view": view, "dm": user.is_dm}
    if user.is_dm:
        context["line_labels"] = LINE_LABELS
        context["tv_screen"] = _tv_screen(db, recap)
        context.update(now_context(db))
    return render(request, "recap/session.html", context)


def _tv_screen(db: DbSession, recap: SessionRecap) -> int | None:
    """The screen (1-based) of this recap on the TV Display, None when it is not playing there."""
    playing = scene_images.playing_recap(db)
    if playing is None or playing[0].id != recap.id:
        return None
    return playing[1] + 1


def _display(request: Request, db: DbSession, recap: SessionRecap, user: User) -> Response:
    view = recaps.build_recap(db, recap, user)
    context: dict[str, object] = {"view": view, "dm": user.is_dm}
    if user.is_dm:
        context["tv_screen"] = _tv_screen(db, recap)
    return render(request, "recap/display.html", context)


# --- DM -------------------------------------------------------------------------------------


@dm_router.get("")
def dm_list(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    cards = recaps.recap_cards(db, dm)
    next_number = 1 + max((card.number for card in cards), default=0)
    return render(request, "recap/list.html", {"cards": cards, "next_number": next_number})


@dm_router.post("")
def dm_create(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    numero: Annotated[int, Form(ge=1, le=9999)],
    titre: Annotated[str, Form(max_length=200)] = "",
) -> Response:
    try:
        recap = recaps.create_recap(db, numero, titre)
    except RecapError as exc:
        db.rollback()
        _error(request, exc.code)
        return RedirectResponse(LIST_URL, status_code=303)
    flash(request, f"Session {recap.number} created.", "success")
    return RedirectResponse(_page_url(recap.number), status_code=303)


@dm_router.get("/{number}")
def dm_page(request: Request, db: DbSession, dm: CurrentDm, number: int) -> Response:
    return _session_page(request, db, _recap(db, number), dm)


@dm_router.post("/{number}")
def dm_update(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    titre: Annotated[str, Form(max_length=200)] = "",
    resume: Annotated[str, Form(max_length=20000)] = "",
    lieux: Annotated[str, Form(max_length=2000)] = "",
    notes: Annotated[str, Form(max_length=20000)] = "",
    rapport: Annotated[str, Form(max_length=300)] = "",
) -> Response:
    recap = _recap(db, number)
    try:
        recaps.update_recap(
            db, recap, title=titre, summary=resume, places=lieux, gm_notes=notes, report=rapport
        )
    except RecapError as exc:
        db.rollback()
        _error(request, exc.code)
    else:
        flash(request, "Session saved.", "success")
    return RedirectResponse(_page_url(number), status_code=303)


@dm_router.post("/{number}/visibilite")
def dm_visibility(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    valeur: Annotated[str, Form(max_length=10)],
) -> Response:
    recap = _recap(db, number)
    try:
        recaps.set_visibility(db, recap, valeur)
    except RecapError as exc:
        raise HTTPException(status_code=400) from exc
    message = (
        "Revealed to the players of the characters present."
        if valeur == "joueurs"
        else "Hidden from the players."
    )
    flash(request, message, "success")
    return RedirectResponse(_page_url(number), status_code=303)


@dm_router.post("/{number}/supprimer")
def dm_delete(request: Request, db: DbSession, dm: CurrentDm, number: int) -> Response:
    recaps.delete_recap(db, _recap(db, number))
    flash(request, f"Session {number} deleted.", "success")
    return RedirectResponse(LIST_URL, status_code=303)


@dm_router.get("/{number}/display")
def dm_display(request: Request, db: DbSession, dm: CurrentDm, number: int) -> Response:
    return _display(request, db, _recap(db, number), dm)


@dm_router.post("/{number}/moments")
def dm_add_moment(request: Request, db: DbSession, dm: CurrentDm, number: int) -> Response:
    recap = _recap(db, number)
    moment = recaps.add_moment(db, recap)
    flash(request, "Scene added: write it below.", "success")
    return RedirectResponse(f"{_page_url(number)}/moments/{moment.id}", status_code=303)


def _moment(db: DbSession, number: int, moment_id: int) -> tuple[SessionRecap, RecapMoment]:
    recap = _recap(db, number)
    moment = recaps.get_moment(recap, moment_id)
    if moment is None:
        raise HTTPException(status_code=404)
    return recap, moment


@dm_router.get("/{number}/moments/{moment_id}")
def dm_moment_form(
    request: Request, db: DbSession, dm: CurrentDm, number: int, moment_id: int
) -> Response:
    recap, moment = _moment(db, number, moment_id)
    rows = [{"label": row.label, "target": recaps.person_target(row)} for row in moment.people]
    rows += [{"label": "", "target": ""}] * max(2, 6 - len(rows))
    view = recaps.build_recap(db, recap, dm)
    shown = next(item for item in view.moments if item.id == moment_id)
    return render(
        request,
        "recap/moment_form.html",
        {
            "recap": recap,
            "moment": moment,
            "shown": shown,
            "rows": rows[: recaps.MAX_PEOPLE],
            "choices": recaps.person_choices(db),
            "places": recaps.place_choices(db),
            "generated": recaps.generated_images(db),
            "page_url": _page_url(number),
        },
    )


@dm_router.post("/{number}/moments/{moment_id}")
def dm_moment_update(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    moment_id: int,
    titre: Annotated[str, Form(max_length=200)] = "",
    lieu: Annotated[str, Form(max_length=200)] = "",
    lieu_cle: Annotated[str, Form(max_length=100)] = "",
    texte: Annotated[str, Form(max_length=20000)] = "",
    note: Annotated[str, Form(max_length=20000)] = "",
    personne: Annotated[list[str] | None, Form(max_length=100)] = None,
    lien: Annotated[list[str] | None, Form(max_length=60)] = None,
) -> Response:
    _recap_row, moment = _moment(db, number, moment_id)
    labels = personne or []
    targets = lien or []
    entries = [
        PersonEntry(label, targets[index] if index < len(targets) else "")
        for index, label in enumerate(labels)
    ]
    try:
        recaps.update_moment(
            db,
            moment,
            title=titre,
            place_name=lieu,
            place_key=lieu_cle,
            text=texte,
            gm_note=note,
            people=entries,
        )
    except RecapError as exc:
        db.rollback()
        _error(request, exc.code)
        return RedirectResponse(f"{_page_url(number)}/moments/{moment_id}", status_code=303)
    flash(request, "Scene saved.", "success")
    return RedirectResponse(f"{_page_url(number)}#scene-{moment_id}", status_code=303)


@dm_router.post("/{number}/moments/{moment_id}/deplacer")
def dm_moment_move(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    moment_id: int,
    sens: Annotated[str, Form(max_length=10)],
) -> Response:
    if sens not in ("haut", "bas"):
        raise HTTPException(status_code=400)
    _recap_row, moment = _moment(db, number, moment_id)
    recaps.move_moment(db, moment, -1 if sens == "haut" else 1)
    return RedirectResponse(f"{_page_url(number)}#scene-{moment_id}", status_code=303)


@dm_router.post("/{number}/moments/{moment_id}/supprimer")
def dm_moment_delete(
    request: Request, db: DbSession, dm: CurrentDm, number: int, moment_id: int
) -> Response:
    _recap_row, moment = _moment(db, number, moment_id)
    recaps.delete_moment(db, moment)
    flash(request, "Scene deleted.", "success")
    return RedirectResponse(f"{_page_url(number)}#scenes", status_code=303)


@dm_router.post("/{number}/moments/{moment_id}/image")
def dm_moment_image(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    moment_id: int,
    image: Annotated[UploadFile | None, File()] = None,
    scene: Annotated[str, Form(max_length=12)] = "",
) -> Response:
    _recap_row, moment = _moment(db, number, moment_id)
    back = f"{_page_url(number)}/moments/{moment_id}"
    try:
        if scene.strip():
            if not scene.strip().isdigit():
                raise HTTPException(status_code=400)
            recaps.attach_scene_image(db, moment, int(scene))
        else:
            if image is None or not image.filename:
                raise MediaError("missing_file")
            recaps.attach_image(db, moment, image.file.read(MAX_UPLOAD_BYTES + 1))
    except (RecapError, MediaError) as exc:
        db.rollback()
        _error(request, exc.code)
        return RedirectResponse(back, status_code=303)
    flash(request, "Image saved.", "success")
    return RedirectResponse(back, status_code=303)


@dm_router.post("/{number}/moments/{moment_id}/image/supprimer")
def dm_moment_image_delete(
    request: Request, db: DbSession, dm: CurrentDm, number: int, moment_id: int
) -> Response:
    _recap_row, moment = _moment(db, number, moment_id)
    recaps.remove_image(db, moment)
    flash(request, "Image removed.", "success")
    return RedirectResponse(f"{_page_url(number)}/moments/{moment_id}", status_code=303)


@dm_router.get("/{number}/moments/{moment_id}/image")
def dm_moment_image_file(
    request: Request, db: DbSession, dm: CurrentDm, number: int, moment_id: int
) -> Response:
    return _image_response(request, _recap(db, number), moment_id, thumb=False)


@dm_router.get("/{number}/moments/{moment_id}/vignette")
def dm_moment_thumbnail(
    request: Request, db: DbSession, dm: CurrentDm, number: int, moment_id: int
) -> Response:
    return _image_response(request, _recap(db, number), moment_id, thumb=True)


@dm_router.post("/{number}/lignes")
def dm_add_line(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    genre: Annotated[str, Form(max_length=12)],
    texte: Annotated[str, Form(max_length=20000)] = "",
    mj: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    if genre not in RECAP_LINE_KINDS:
        raise HTTPException(status_code=400)
    recap = _recap(db, number)
    try:
        recaps.add_line(db, recap, genre, texte, mj == "1")
    except RecapError as exc:
        db.rollback()
        _error(request, exc.code)
    else:
        flash(request, "Line added.", "success")
    return RedirectResponse(f"{_page_url(number)}#lines", status_code=303)


def _line(db: DbSession, number: int, line_id: int) -> RecapLine:
    line = recaps.get_line(_recap(db, number), line_id)
    if line is None:
        raise HTTPException(status_code=404)
    return line


@dm_router.post("/{number}/lignes/{line_id}")
def dm_update_line(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    line_id: int,
    texte: Annotated[str, Form(max_length=20000)] = "",
    mj: Annotated[str, Form(max_length=1)] = "",
    resolu: Annotated[str, Form(max_length=1)] = "",
    note: Annotated[str, Form(max_length=100)] = "",
) -> Response:
    line = _line(db, number, line_id)
    try:
        recaps.update_line(
            db,
            line,
            text=texte,
            gm_only=mj == "1",
            resolved=resolu == "1",
            note=note,
        )
    except RecapError as exc:
        db.rollback()
        _error(request, exc.code)
    else:
        flash(request, "Line saved.", "success")
    return RedirectResponse(f"{_page_url(number)}#line-{line_id}", status_code=303)


@dm_router.post("/{number}/lignes/{line_id}/supprimer")
def dm_delete_line(
    request: Request, db: DbSession, dm: CurrentDm, number: int, line_id: int
) -> Response:
    recaps.delete_line(db, _line(db, number, line_id))
    flash(request, "Line deleted.", "success")
    return RedirectResponse(f"{_page_url(number)}#lines", status_code=303)


# --- Players --------------------------------------------------------------------------------


@player_router.get("/{number}")
def player_page(request: Request, db: DbSession, player: CurrentPlayer, number: int) -> Response:
    return _session_page(request, db, _player_recap(db, number, player), player)


@player_router.get("/{number}/display")
def player_display(request: Request, db: DbSession, player: CurrentPlayer, number: int) -> Response:
    return _display(request, db, _player_recap(db, number, player), player)


@player_router.get("/{number}/moments/{moment_id}/image")
def player_moment_image(
    request: Request, db: DbSession, player: CurrentPlayer, number: int, moment_id: int
) -> Response:
    return _image_response(request, _player_recap(db, number, player), moment_id, thumb=False)


@player_router.get("/{number}/moments/{moment_id}/vignette")
def player_moment_thumbnail(
    request: Request, db: DbSession, player: CurrentPlayer, number: int, moment_id: int
) -> Response:
    return _image_response(request, _player_recap(db, number, player), moment_id, thumb=True)
