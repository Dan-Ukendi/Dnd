"""City maps: the DM map and the map the DM gives to the players.

- DM `GET /mj/lieux/<key>/plan[?secrets=1][&vue=joueur]`: the complete map; `vue=joueur` =
  the PLAYER version previewed by the DM. `POST /mj/lieux/<key>/plan/visibilite` (`valeur` =
  mj | joueurs) gives the map to the players or takes it back.
- Player `GET /joueur/lieux/<key>/plan`: 404 until the DM gave that map; then the player
  version (allow-list, see `app/services/place_maps.py`) for every active player.
A visitor is sent to the login page. A place without a map answers 404.

Illustrated tier maps (MAP3, `app/services/tier_maps.py`):
- DM `GET /mj/lieux/<key>/plan/<tier>[?vue=joueur][&secrets=1][&noms=1][&deplacer=1|<marker>]`:
  the DM picture (or the player one with `vue=joueur`) with its markers, the two version cards
  and their Generate buttons. `POST .../plan/<tier>/generer` (`version`), `POST
  .../plan/generer-tout` (`retour` = tier key or empty), `POST .../plan/<tier>/marqueurs`
  (`version`, `marqueur`, `x`, `y` 0..100) and `.../marqueurs/retirer` (`marqueur` empty =
  all). `GET .../plan/<tier>/image?version=dm|player[&taille=vignette]`.
- Player `GET /joueur/lieux/<key>/plan/<tier>` and `.../image`: the PLAYER picture only, 404
  until the City Map is given and that picture exists.

The Jinja global `given_place_maps()` (registered here) lists the given maps for the player
Profile hub (« Maps » row).
"""

import re
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from jinja2 import pass_context
from jinja2.runtime import Context
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import CurrentDm, CurrentPlayer, DbSession
from app.models import MAP_VISIBILITIES, TIER_MAP_VERSIONS, Place, PlaceMap, TierMapImage
from app.services import place_maps, tier_maps
from app.services.place_links import viewer_for
from app.services.scene_images import SceneGenerationError
from app.services.structures import Viewer
from app.services.tier_maps import run_missing_job, run_tier_job
from app.templating import flash, is_htmx, render, templates

KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
GIVEN_MESSAGES = {
    "joueurs": "The map is now in the players' hands.",
    "mj": "The map is back in your hands.",
}

dm_router = APIRouter(prefix="/mj")
player_router = APIRouter(prefix="/joueur")


def _place(db: Session, key: str) -> Place:
    if not KEY_RE.fullmatch(key):
        raise HTTPException(status_code=404)
    place = db.scalar(select(Place).where(Place.key == key))
    if place is None:
        raise HTTPException(status_code=404)
    return place


@dm_router.get("/lieux/{key}/plan")
def city_map(
    request: Request, key: str, db: DbSession, dm: CurrentDm, secrets: str = "", vue: str = ""
) -> Response:
    place = _place(db, key)
    preview = vue == "joueur"
    viewer = Viewer(dm=False) if preview else Viewer(dm=True)
    view = place_maps.build_map(db, place, viewer=viewer, secrets=secrets == "1" and not preview)
    if view is None:
        raise HTTPException(status_code=404)
    row = place_maps.get_map(db, place)
    if row is None:
        raise HTTPException(status_code=404)
    links = tier_maps.tier_links(db, row, place, player=False, preview=preview)
    if preview:
        # The player crumbs start at the player's Profile, which the DM cannot open.
        view.crumbs = [
            ("Home", "/mj"),
            (place.name, place_maps.place_href(place.key)),
            ("City Map", f"/mj/lieux/{place.key}/plan"),
            ("Player Version", ""),
        ]
    context = {
        "map": view,
        "dm": True,
        "preview": preview,
        "tier_maps": links,
        "missing_tier_maps": 0 if preview else len(tier_maps.missing(db, row)),
        "tier_maps_configured": tier_maps.scenes.is_configured(),
    }
    return render(request, "fiches/place_map.html", context)


@dm_router.post("/lieux/{key}/plan/visibilite")
def city_map_visibility(
    request: Request,
    key: str,
    db: DbSession,
    dm: CurrentDm,
    valeur: Annotated[str, Form(max_length=10)] = "",
) -> Response:
    place = _place(db, key)
    row = place_maps.get_map(db, place)
    if row is None:
        raise HTTPException(status_code=404)
    if valeur not in MAP_VISIBILITIES:
        raise HTTPException(status_code=400)
    place_maps.set_visibility(db, row, valeur)
    flash(request, GIVEN_MESSAGES[valeur], "success")
    return RedirectResponse(f"/mj/lieux/{key}/plan", status_code=303)


@player_router.get("/lieux/{key}/plan")
def player_map(request: Request, key: str, db: DbSession, player: CurrentPlayer) -> Response:
    place = _place(db, key)
    if not place_maps.is_given(place_maps.get_map(db, place)):
        raise HTTPException(status_code=404)
    view = place_maps.build_map(db, place, viewer=viewer_for(db, player))
    row = place_maps.get_map(db, place)
    if view is None or row is None:
        raise HTTPException(status_code=404)
    context = {
        "map": view,
        "dm": False,
        "preview": False,
        "tier_maps": tier_maps.tier_links(db, row, place, player=True),
    }
    return render(request, "fiches/place_map.html", context)


# ----------------------------------------------------------------------------- tier maps

TIER_KEY_RE = KEY_RE
MARKER_RE = re.compile(r"^(?:[a-z0-9]+(?:-[a-z0-9]+)*|text:[a-z0-9-]{1,120})$")
GENERATE_MESSAGES = {
    True: "The picture is being painted. It usually takes under a minute.",
    False: "That picture is already being painted.",
}


def _map_row(db: Session, place: Place) -> PlaceMap:
    row = place_maps.get_map(db, place)
    if row is None:
        raise HTTPException(status_code=404)
    return row


def _tier_context(page: tier_maps.TierPage, *, preview: bool) -> dict[str, object]:
    return {"page": page, "dm": not page.player, "preview": preview}


@dm_router.get("/lieux/{key}/plan/{tier}")
def tier_map(
    request: Request,
    key: str,
    tier: str,
    db: DbSession,
    dm: CurrentDm,
    vue: str = "",
    secrets: str = "",
    noms: str = "",
    deplacer: str = "",
    statut: str = "",
    lieu: str = "",
) -> Response:
    place = _place(db, key)
    if not TIER_KEY_RE.fullmatch(tier):
        raise HTTPException(status_code=404)
    row = _map_row(db, place)
    if statut:
        # The pending box of one version polls here: 204 while that picture is unchanged.
        if statut not in TIER_MAP_VERSIONS or tier_maps.tier_config(row, tier) is None:
            raise HTTPException(status_code=404)
        picture = tier_maps.get_picture(db, row, tier, statut)
        if tier_maps.poll_key(picture) == request.query_params.get("cle", ""):
            return Response(status_code=204)
    preview = vue == "joueur"
    config = tier_maps.tier_config(row, tier)
    if (
        not vue
        and (config is None or not config.fabric)
        and not tier_maps.has_picture(tier_maps.get_picture(db, row, tier, "dm"))
    ):
        # No DM picture yet: open on the player picture when there is one (a tier with a
        # Street Plan always opens on the DM version: the plan is what the DM came for).
        preview = tier_maps.has_picture(tier_maps.get_picture(db, row, tier, "player"))
    move = deplacer if MARKER_RE.fullmatch(deplacer) or deplacer == "1" else ""
    page = tier_maps.tier_page(
        db,
        place,
        row,
        tier,
        viewer=Viewer(dm=True),
        version="player" if preview else "dm",
        secrets=secrets == "1",
        names=noms == "1",
        move=move,
        focus=lieu if TIER_KEY_RE.fullmatch(lieu) else "",
    )
    if page is None:
        raise HTTPException(status_code=404)
    context = _tier_context(page, preview=preview)
    if statut and is_htmx(request):
        headers = {"HX-Retarget": "#tier-map", "HX-Reswap": "outerHTML"}
        return render(request, "fiches/_tier_map.html", context, headers=headers)
    return render(request, "fiches/tier_map.html", context)


def _back(key: str, tier: str, version: str = "dm", extra: str = "") -> str:
    query = "&".join(part for part in ("vue=joueur" if version == "player" else "", extra) if part)
    base = f"/mj/lieux/{key}/plan/{tier}"
    return f"{base}?{query}" if query else base


@dm_router.post("/lieux/{key}/plan/generer-tout")
def tier_maps_generate_all(
    request: Request,
    key: str,
    db: DbSession,
    dm: CurrentDm,
    background: BackgroundTasks,
    retour: Annotated[str, Form(max_length=80)] = "",
) -> Response:
    place = _place(db, key)
    row = _map_row(db, place)
    started: list[int] = []
    problems: list[str] = []
    for tier, version in tier_maps.missing(db, row):
        try:
            picture, created = tier_maps.submit(db, row, tier, version)
        except SceneGenerationError as exc:
            problems.append(exc.message)
            if exc.code == "not_configured":
                break
            continue
        if created:
            started.append(picture.id)
    if started:
        background.add_task(run_missing_job, started)
        count = len(started)
        flash(
            request,
            f"{count} picture{'' if count == 1 else 's'} will be painted one after the other.",
            "success",
        )
    if problems:
        flash(request, " ".join(dict.fromkeys(problems)), "error")
    elif not started:
        flash(request, "Every tier map already has its pictures.", "success")
    back = f"/mj/lieux/{key}/plan"
    if TIER_KEY_RE.fullmatch(retour) and tier_maps.tier_config(row, retour) is not None:
        back = _back(key, retour)
    return RedirectResponse(back, status_code=303)


@dm_router.post("/lieux/{key}/plan/{tier}/generer")
def tier_map_generate(
    request: Request,
    key: str,
    tier: str,
    db: DbSession,
    dm: CurrentDm,
    background: BackgroundTasks,
    version: Annotated[str, Form(max_length=10)] = "",
) -> Response:
    place = _place(db, key)
    row = _map_row(db, place)
    if tier_maps.tier_config(row, tier) is None:
        raise HTTPException(status_code=404)
    if version not in TIER_MAP_VERSIONS:
        raise HTTPException(status_code=400)
    try:
        picture, created = tier_maps.submit(db, row, tier, version)
    except SceneGenerationError as exc:
        flash(request, exc.message, "error")
        return RedirectResponse(_back(key, tier, version), status_code=303)
    if created:
        background.add_task(run_tier_job, picture.id)
    flash(request, GENERATE_MESSAGES[created], "success")
    return RedirectResponse(_back(key, tier, version), status_code=303)


def _picture_for_move(
    db: Session, key: str, tier: str, version: str
) -> tuple[PlaceMap, TierMapImage, "tier_maps.TierConfig"]:
    place = _place(db, key)
    row = _map_row(db, place)
    config = tier_maps.tier_config(row, tier)
    if config is None:
        raise HTTPException(status_code=404)
    if version not in TIER_MAP_VERSIONS:
        raise HTTPException(status_code=400)
    picture = tier_maps.get_picture(db, row, tier, version)
    if picture is None or not tier_maps.has_picture(picture):
        raise HTTPException(status_code=404)
    return row, picture, config


@dm_router.post("/lieux/{key}/plan/{tier}/marqueurs")
def tier_map_move(
    request: Request,
    key: str,
    tier: str,
    db: DbSession,
    dm: CurrentDm,
    version: Annotated[str, Form(max_length=10)] = "",
    marqueur: Annotated[str, Form(max_length=130)] = "",
    x: Annotated[float, Form(ge=0, le=100)] = 50,
    y: Annotated[float, Form(ge=0, le=100)] = 50,
) -> Response:
    row, picture, config = _picture_for_move(db, key, tier, version)
    if marqueur not in tier_maps.marker_ids(db, row, config, version):
        raise HTTPException(status_code=400)
    tier_maps.set_nudge(db, picture, marqueur, x, y)
    return RedirectResponse(_back(key, tier, version, "deplacer=1"), status_code=303)


@dm_router.post("/lieux/{key}/plan/{tier}/marqueurs/retirer")
def tier_map_put_back(
    request: Request,
    key: str,
    tier: str,
    db: DbSession,
    dm: CurrentDm,
    version: Annotated[str, Form(max_length=10)] = "",
    marqueur: Annotated[str, Form(max_length=130)] = "",
) -> Response:
    row, picture, config = _picture_for_move(db, key, tier, version)
    if marqueur and marqueur not in tier_maps.marker_ids(db, row, config, version):
        raise HTTPException(status_code=400)
    tier_maps.clear_nudge(db, picture, marqueur)
    flash(request, "Marker put back." if marqueur else "Every marker put back.", "success")
    return RedirectResponse(_back(key, tier, version, "deplacer=1"), status_code=303)


def _image_response(request: Request, picture: TierMapImage | None, small: bool) -> Response:
    data = (picture.thumbnail if small else picture.image) if picture is not None else None
    if picture is None or not data:
        raise HTTPException(status_code=404)
    etag = f'"{picture.image_sha256[:32]}{"-t" if small else ""}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/webp", headers=headers)


@dm_router.get("/lieux/{key}/plan/{tier}/image")
def tier_map_image(
    request: Request,
    key: str,
    tier: str,
    db: DbSession,
    dm: CurrentDm,
    version: str = "dm",
    taille: str = "",
) -> Response:
    place = _place(db, key)
    row = _map_row(db, place)
    if version not in TIER_MAP_VERSIONS:
        raise HTTPException(status_code=404)
    picture = tier_maps.get_picture(db, row, tier, version)
    if not tier_maps.has_picture(picture):
        raise HTTPException(status_code=404)
    return _image_response(request, picture, taille == "vignette")


def _player_row(db: Session, key: str, tier: str) -> tuple[Place, PlaceMap]:
    place = _place(db, key)
    row = place_maps.get_map(db, place)
    if row is None or not TIER_KEY_RE.fullmatch(tier):
        raise HTTPException(status_code=404)
    if not tier_maps.player_can_open(db, row, tier):
        raise HTTPException(status_code=404)
    return place, row


@player_router.get("/lieux/{key}/plan/{tier}")
def player_tier_map(
    request: Request, key: str, tier: str, db: DbSession, player: CurrentPlayer, noms: str = ""
) -> Response:
    place, row = _player_row(db, key, tier)
    page = tier_maps.tier_page(
        db, place, row, tier, viewer=viewer_for(db, player), names=noms == "1"
    )
    if page is None:
        raise HTTPException(status_code=404)
    return render(request, "fiches/tier_map.html", _tier_context(page, preview=False))


@player_router.get("/lieux/{key}/plan/{tier}/image")
def player_tier_map_image(
    request: Request, key: str, tier: str, db: DbSession, player: CurrentPlayer, taille: str = ""
) -> Response:
    """The PLAYER picture only: there is no version parameter on this route."""
    _, row = _player_row(db, key, tier)
    picture = tier_maps.get_picture(db, row, tier, "player")
    if not tier_maps.has_picture(picture):
        raise HTTPException(status_code=404)
    return _image_response(request, picture, taille == "vignette")


@pass_context
def given_place_maps(context: Context) -> list[tuple[str, str]]:
    """(title, href) of every map given to the players; empty for the DM or without a session."""
    request = context.get("request")
    user = getattr(getattr(request, "state", None), "user", None)
    db = getattr(getattr(request, "state", None), "db", None)
    if user is None or db is None or user.is_dm:
        return []
    return [
        (place_maps.player_title(row, place), f"/joueur/lieux/{place.key}/plan")
        for row, place in place_maps.given_maps(db)
    ]


templates.env.globals["given_place_maps"] = given_place_maps
