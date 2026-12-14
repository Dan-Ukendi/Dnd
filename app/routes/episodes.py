"""Episodes: the DM pages `/mj/aventure/episodes[/<n>]` (journal + up to five scenes).

DM only (players 404, visitors 303). The texts come from the episode files; these routes only
manage the scene pictures: show on the TV, upload, link an existing Scene Image, unlink. The
paid path stays the scene form (`/mj/scenes/nouvelle?lieu=…&episode=<scene id>`).
"""

from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from app.deps import CurrentDm, DbSession
from app.models import Episode, EpisodeScene
from app.routes.scenes import now_context
from app.services.media_processing import MAX_UPLOAD_BYTES
from app.services.scenes import episodes as service
from app.services.scenes import scene_images
from app.services.scenes.episodes import ERROR_MESSAGES, EpisodeError
from app.templating import flash, is_htmx, render

dm_router = APIRouter(prefix=service.LIST_URL)

Retour = Annotated[str, Form(max_length=200)]


def _episode(db: DbSession, number: int) -> Episode:
    episode = service.get_episode(db, number)
    if episode is None:
        raise HTTPException(status_code=404)
    return episode


def _scene(db: DbSession, number: int, scene_id: int) -> EpisodeScene:
    scene = service.get_scene(_episode(db, number), scene_id)
    if scene is None:
        raise HTTPException(status_code=404)
    return scene


def _back(scene: EpisodeScene, retour: str = "") -> RedirectResponse:
    if retour.startswith("/mj/") and "//" not in retour and "\\" not in retour:
        return RedirectResponse(retour, status_code=303)
    return RedirectResponse(service.scene_url(scene), status_code=303)


def _error(request: Request, exc: EpisodeError) -> None:
    flash(request, ERROR_MESSAGES.get(exc.code, "Could not save."), "error")


@dm_router.get("")
def episode_list(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    return render(request, "episodes/list.html", {"cards": service.episode_cards(db)})


@dm_router.get("/{number}")
def episode_page(request: Request, db: DbSession, dm: CurrentDm, number: int) -> Response:
    episode = _episode(db, number)
    return render(
        request,
        "episodes/episode.html",
        {
            **now_context(db),
            "page": service.build_page(db, episode),
            "configured": scene_images.is_configured(),
        },
    )


@dm_router.get("/{number}/scenes/{scene_id}/carte")
def episode_scene_card(
    request: Request, db: DbSession, dm: CurrentDm, number: int, scene_id: int, vue: str = ""
) -> Response:
    """Poll of a scene whose picture is being generated: 204 while nothing changed, then the
    whole card once, in place of `#episode-scene-<id>`."""
    scene = _scene(db, number, scene_id)
    view = service.scene_view(db, scene, scene_images.displayed(db))
    if vue and vue == view.key:
        return Response(status_code=204)
    headers = {}
    if is_htmx(request):
        headers = {"HX-Retarget": f"#episode-scene-{scene.id}", "HX-Reswap": "outerHTML"}
    return render(
        request,
        "episodes/_scene_card.html",
        {"view": view, "episode": scene.episode, "configured": scene_images.is_configured()},
        headers=headers,
    )


@dm_router.post("/{number}/scenes/{scene_id}/afficher")
def episode_scene_show(
    request: Request, db: DbSession, dm: CurrentDm, number: int, scene_id: int, retour: Retour = ""
) -> Response:
    scene = _scene(db, number, scene_id)
    try:
        service.show(db, scene)
        flash(request, f"On the Display: {scene.title}.", "success")
    except EpisodeError as exc:
        db.rollback()
        _error(request, exc)
    return _back(scene, retour)


@dm_router.post("/{number}/scenes/{scene_id}/image")
async def episode_scene_upload(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    scene_id: int,
    image: Annotated[UploadFile | None, File()] = None,
) -> Response:
    scene = _scene(db, number, scene_id)
    data = await image.read(MAX_UPLOAD_BYTES + 1) if image is not None else b""
    if len(data) > MAX_UPLOAD_BYTES:
        flash(request, "The file exceeds the maximum size of 15 MB.", "error")
        return _back(scene)
    try:
        service.upload(db, scene, data)
        flash(request, "Picture added to the scene.", "success")
    except EpisodeError as exc:
        _error(request, exc)
    return _back(scene)


@dm_router.post("/{number}/scenes/{scene_id}/lier")
def episode_scene_link(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    number: int,
    scene_id: int,
    scene: Annotated[str, Form(max_length=12)] = "",
) -> Response:
    target = _scene(db, number, scene_id)
    try:
        if not scene.isdigit():
            raise EpisodeError("not_ready")
        service.link_existing(db, target, int(scene))
        flash(request, "Scene Image linked to the scene.", "success")
    except EpisodeError as exc:
        db.rollback()
        _error(request, exc)
    return _back(target)


@dm_router.post("/{number}/scenes/{scene_id}/retirer")
def episode_scene_unlink(
    request: Request, db: DbSession, dm: CurrentDm, number: int, scene_id: int
) -> Response:
    scene = _scene(db, number, scene_id)
    service.unlink(db, scene)
    flash(request, "Picture removed from the scene; it stays in the Scene Archives.", "success")
    return _back(scene)
