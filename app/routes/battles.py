import hashlib
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.deps import CurrentDm, CurrentPlayer, DbSession
from app.models import Battle, BattleMap, BattleToken, Character, Place, User
from app.services import battle_maps as maps
from app.services import scene_images as scenes
from app.services.battle_maps import MapOptions, MapRequest, run_map_job
from app.services.battles import (
    ENEMY_COLORS,
    MAX_ENEMIES_PER_COLOR,
    BattleError,
    Window,
    active_battle,
    add_guest,
    create_battle,
    crop_image,
    default_battle_name,
    default_enemies,
    end_battle,
    enemies_of_types,
    enemy_counts,
    list_battles,
    list_maps,
    missing_characters,
    move_token,
    player_token,
    player_window,
    resume_battle,
    shown_enemy_types,
    visible_tokens,
)
from app.services.scene_images import SceneGenerationError
from app.templating import flash, is_htmx, render

dm_router = APIRouter(prefix="/mj/combat")
player_router = APIRouter(prefix="/joueur/combat")

IMAGE_CACHE = "private, max-age=3600"
WIZARD = "/mj/combat/nouveau"
PLACES_TARGET = "scene-places"
MAP_TARGET = "battle-map-status"
PENDING_TARGET = "battle-map-pending"
STALE_MESSAGE = "This map took too long and was abandoned."


def _image_response(request: Request, data: bytes, media_type: str, etag: str) -> Response:
    headers = {"ETag": etag, "Cache-Control": IMAGE_CACHE, "X-Content-Type-Options": "nosniff"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type=media_type, headers=headers)


def _battle(db: DbSession, battle_id: int) -> Battle:
    battle = db.get(Battle, battle_id)
    if battle is None:
        raise HTTPException(status_code=404)
    return battle


def _board(request: Request, db: DbSession, battle: Battle | None) -> Response:
    active = active_battle(db)
    context = {
        "battle": battle,
        "battles": list_battles(db),
        "active_id": active.id if active else None,
        "missing_guests": missing_characters(db, battle)
        if battle is not None and battle.ended_at is None
        else [],
    }
    return render(request, "battle/dm.html", context)


@dm_router.get("")
def dm_battle(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    return _board(request, db, active_battle(db))


@dm_router.get("/nouveau")
def dm_new_battle(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    params = request.query_params
    context: dict[str, object] = {
        "colors": ENEMY_COLORS,
        "max_per_color": MAX_ENEMIES_PER_COLOR,
    }
    battle_map = None
    if params.get("carte", "").isdigit():
        battle_map = db.get(BattleMap, int(params["carte"]))
    if battle_map is not None and not maps.is_ready(battle_map):
        # Still generating, or failed: its own page says so.
        return RedirectResponse(f"/mj/combat/cartes/{battle_map.id}", status_code=303)
    if battle_map is None:
        return _choose_map(request, db, context)
    if params.get("etape") != "noms":
        counts = enemy_counts(dict(params))
        wanted = int(params["types"]) if params.get("types", "").isdigit() else 1
        context.update(
            step=2, map=battle_map, counts=counts, shown=shown_enemy_types(counts, wanted)
        )
    else:
        counts = enemy_counts(dict(params))
        context.update(
            step=3,
            map=battle_map,
            counts=counts,
            enemies=default_enemies(counts),
            default_name=default_battle_name(db),
        )
    return render(request, "battle/new.html", context)


@dm_router.post("")
def dm_create_battle(
    db: DbSession,
    dm: CurrentDm,
    carte: Annotated[int, Form()],
    nom_combat: Annotated[str, Form(max_length=200)] = "",
    couleur: Annotated[list[str] | None, Form()] = None,
    nom: Annotated[list[str] | None, Form()] = None,
    type_ennemi: Annotated[list[str] | None, Form()] = None,
    nombre: Annotated[list[int] | None, Form()] = None,
    nom_type: Annotated[list[str] | None, Form()] = None,
) -> Response:
    battle_map = db.get(BattleMap, carte)
    colors, labels = couleur or [], nom or []
    types, numbers, names = type_ennemi or [], nombre or [], nom_type or []
    if (
        battle_map is None
        or not maps.is_ready(battle_map)
        or len(colors) != len(labels)
        or not len(types) == len(numbers) == len(names)
    ):
        raise HTTPException(status_code=422)
    try:
        enemies = list(zip(colors, labels, strict=True))
        enemies += enemies_of_types(list(zip(types, numbers, names, strict=True)))
        battle = create_battle(db, battle_map, nom_combat, enemies)
    except BattleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RedirectResponse(f"/mj/combat/{battle.id}", status_code=303)


# --- Step 1 of the wizard: a place and its generated maps, a typed place, or the library --------


def _map_card(battle_map: BattleMap) -> dict[str, object]:
    status = maps.effective_status(battle_map)
    error = battle_map.error
    if status == "failed" and battle_map.status == "pending":
        error = STALE_MESSAGE
    return {"map": battle_map, "status": status, "error": error}


def _map_forms() -> dict[str, object]:
    reason = "" if scenes.is_configured() else SceneGenerationError("not_configured").message
    return {
        "formats": maps.FORMATS,
        "default_format": maps.DEFAULT_FORMAT,
        "configured": not reason,
        "blocked_reason": reason,
    }


def _choose_map(request: Request, db: DbSession, context: dict[str, object]) -> Response:
    params = request.query_params
    context.update(step=1, **_map_forms())
    if params.get("bibliotheque"):
        context.update(mode="library", maps=list_maps(db))
        return render(request, "battle/new.html", context)
    if params.get("lieu"):
        place = db.scalar(select(Place).where(Place.key == params["lieu"][:100]))
        if place is None:
            raise HTTPException(status_code=404)
        cards = [_map_card(row) for row in maps.place_maps(db, place)]
        # The list polls itself while a map is generating (`?vue=` = this key): 204 while no
        # card changed, so a tap on a card or the Generate form is never cut by a swap.
        maps_key = hashlib.sha256(
            repr([(card["map"].id, card["status"], card["error"]) for card in cards]).encode()
        ).hexdigest()[:16]
        if is_htmx(request) and params.get("vue") == maps_key:
            return Response(status_code=204)
        context.update(
            maps_key=maps_key,
            mode="place",
            place=place,
            place_label=scenes.place_label(db, place),
            cards=cards,
            pending=any(card["status"] == "pending" for card in cards),
            choices=maps.choices_of(db, place),
            view_control=maps.VIEW,
            hour_control=maps.HOUR,
        )
        return render(request, "battle/new.html", context)
    q = params.get("q", "").strip()[:100]
    inside = params.get("dans", "")[:100]
    places = {
        "q": q,
        "found": scenes.search_places(db, q) if q else None,
        "tree": None if q else scenes.place_tree(db, inside, top="haut" in params),
        "places_url": WIZARD,
        "place_base": f"{WIZARD}?lieu=",
        "place_action": "Battle map",
        "map_counts": maps.map_counts(db),
    }
    if is_htmx(request) and request.headers.get("hx-target") == PLACES_TARGET:
        return render(request, "scenes/_places.html", places)
    context.update(
        mode="places",
        recent=[(place, scenes.place_label(db, place)) for place in scenes.recent_places(db)],
        free_cards=[_map_card(row) for row in maps.free_maps(db)],
        **places,
    )
    return render(request, "battle/new.html", context)


def _generated_map(db: DbSession, map_id: int) -> BattleMap:
    battle_map = db.get(BattleMap, map_id)
    if battle_map is None or not battle_map.generated:
        raise HTTPException(status_code=404)
    return battle_map


def _map_home(db: DbSession, battle_map: BattleMap) -> str:
    """Where the maps of the same place are listed."""
    place = db.get(Place, battle_map.place_id) if battle_map.place_id is not None else None
    return f"{WIZARD}?lieu={place.key}" if place is not None else WIZARD


@dm_router.post("/cartes")
def dm_generate_map(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    background: BackgroundTasks,
    lieu: Annotated[str, Form(max_length=100)] = "",
    note: Annotated[str, Form(max_length=maps.NOTE_LIMIT)] = "",
    titre: Annotated[str, Form(max_length=maps.TITLE_LIMIT)] = "",
    format: Annotated[str, Form(max_length=10)] = "",
    vue: Annotated[str, Form(max_length=20)] = "",
    heure: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    place = None
    if lieu:
        place = db.scalar(select(Place).where(Place.key == lieu))
        if place is None:
            raise HTTPException(status_code=404)
    back = f"{WIZARD}?lieu={place.key}" if place is not None else WIZARD
    try:
        options = MapOptions.parse({"view": vue, "hour": heure})
        battle_map, created = maps.submit(db, MapRequest(place, note, format, options, titre))
    except SceneGenerationError as exc:
        flash(request, exc.message, "error")
        return RedirectResponse(back, status_code=303)
    if created:
        background.add_task(run_map_job, battle_map.id)
    return RedirectResponse(f"/mj/combat/cartes/{battle_map.id}", status_code=303)


@dm_router.get("/cartes/{map_id}")
def dm_map_page(request: Request, map_id: int, db: DbSession, dm: CurrentDm) -> Response:
    battle_map = _generated_map(db, map_id)
    card = _map_card(battle_map)
    place = db.get(Place, battle_map.place_id) if battle_map.place_id is not None else None
    context = {
        **card,
        "place": place,
        "home": _map_home(db, battle_map),
        "option_labels": MapOptions.parse(battle_map.options).labels(),
        "used": maps.battles_using(db, battle_map),
        **_map_forms(),
    }
    target = request.headers.get("hx-target") if is_htmx(request) else None
    if target == PENDING_TARGET:
        # The « Generating » box polls alone: nothing is swapped while the map is on its way.
        if card["status"] == "pending":
            return Response(status_code=204)
        if card["status"] == "done":
            return Response(
                status_code=204, headers={"HX-Redirect": f"{WIZARD}?carte={battle_map.id}"}
            )
        return render(
            request,
            "battle/_map_status.html",
            context,
            headers={"HX-Retarget": f"#{MAP_TARGET}", "HX-Reswap": "outerHTML"},
        )
    if target == MAP_TARGET:
        headers = {}
        if card["status"] == "done":
            # The picture just arrived: on to the enemies.
            headers["HX-Redirect"] = f"{WIZARD}?carte={battle_map.id}"
        return render(request, "battle/_map_status.html", context, headers=headers)
    return render(request, "battle/map.html", context)


@dm_router.get("/cartes/{map_id}/image")
def dm_map_image(request: Request, map_id: int, db: DbSession, dm: CurrentDm) -> Response:
    battle_map = db.get(BattleMap, map_id)
    if battle_map is None or not maps.is_ready(battle_map):
        raise HTTPException(status_code=404)
    return _image_response(
        request, battle_map.image, battle_map.image_type, f'"{battle_map.image_sha256}"'
    )


@dm_router.post("/cartes/{map_id}/regenerer")
def dm_regenerate_map(
    request: Request, map_id: int, db: DbSession, dm: CurrentDm, background: BackgroundTasks
) -> Response:
    battle_map = _generated_map(db, map_id)
    try:
        fresh, created = maps.regenerate(db, battle_map)
    except SceneGenerationError as exc:
        flash(request, exc.message, "error")
        return RedirectResponse(f"/mj/combat/cartes/{map_id}", status_code=303)
    if created:
        background.add_task(run_map_job, fresh.id)
    return RedirectResponse(f"/mj/combat/cartes/{fresh.id}", status_code=303)


@dm_router.post("/cartes/{map_id}/supprimer")
def dm_delete_map(request: Request, map_id: int, db: DbSession, dm: CurrentDm) -> Response:
    battle_map = _generated_map(db, map_id)
    home = _map_home(db, battle_map)
    try:
        maps.delete_map(db, battle_map)
    except SceneGenerationError as exc:
        flash(request, exc.message, "error")
        return RedirectResponse(f"/mj/combat/cartes/{map_id}", status_code=303)
    flash(request, "Map deleted.")
    return RedirectResponse(home, status_code=303)


@dm_router.post("/cartes/{map_id}/grille")
def dm_map_grid(
    map_id: int,
    db: DbSession,
    dm: CurrentDm,
    valeur: Annotated[str, Form(max_length=5)] = "",
    retour: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    """Show or hide the grid the boards draw over that map (DM and players alike)."""
    battle_map = db.get(BattleMap, map_id)
    if battle_map is None:
        raise HTTPException(status_code=404)
    maps.set_grid_overlay(db, battle_map, valeur == "1")
    if retour.isdigit():
        return RedirectResponse(f"/mj/combat/{int(retour)}", status_code=303)
    target = f"/mj/combat/cartes/{map_id}" if battle_map.generated else WIZARD
    return RedirectResponse(target, status_code=303)


@dm_router.get("/cartes/{map_id}/apercu")
def dm_map_thumbnail(request: Request, map_id: int, db: DbSession, dm: CurrentDm) -> Response:
    battle_map = db.get(BattleMap, map_id)
    if battle_map is None or not maps.is_ready(battle_map):
        raise HTTPException(status_code=404)
    if battle_map.thumbnail is None:
        return _image_response(
            request, battle_map.image, battle_map.image_type, f'"{battle_map.image_sha256}"'
        )
    return _image_response(
        request, battle_map.thumbnail, "image/webp", f'"{battle_map.image_sha256}-t"'
    )


@dm_router.get("/{battle_id}")
def dm_battle_page(request: Request, battle_id: int, db: DbSession, dm: CurrentDm) -> Response:
    return _board(request, db, _battle(db, battle_id))


@dm_router.get("/{battle_id}/carte")
def dm_battle_map(request: Request, battle_id: int, db: DbSession, dm: CurrentDm) -> Response:
    battle_map = _battle(db, battle_id).map
    if battle_map is None:
        raise HTTPException(status_code=404)
    return _image_response(
        request, battle_map.image, battle_map.image_type, f'"{battle_map.image_sha256}"'
    )


@dm_router.post("/{battle_id}/pions/{token_id}", status_code=204)
def dm_move_token(
    battle_id: int,
    token_id: int,
    col: Annotated[int, Form()],
    row: Annotated[int, Form()],
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    token = db.get(BattleToken, token_id)
    if token is None or token.battle_id != battle_id or token.defeated:
        raise HTTPException(status_code=404)
    try:
        move_token(token, col, row)
    except BattleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return Response(status_code=204)


@dm_router.post("/{battle_id}/pions/{token_id}/orientation", status_code=204)
def dm_turn_token(
    battle_id: int,
    token_id: int,
    facing: Annotated[int, Form()],
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    token = db.get(BattleToken, token_id)
    if token is None or token.battle_id != battle_id:
        raise HTTPException(status_code=404)
    if not 0 <= facing < 8:
        raise HTTPException(status_code=422)
    token.facing = facing
    db.commit()
    return Response(status_code=204)


@dm_router.post("/{battle_id}/pions/{token_id}/tuer")
def dm_kill_token(battle_id: int, token_id: int, db: DbSession, dm: CurrentDm) -> Response:
    token = db.get(BattleToken, token_id)
    if token is None or token.battle_id != battle_id or token.character_id is not None:
        raise HTTPException(status_code=404)
    token.col = None
    token.row = None
    token.facing = None
    token.defeated = True
    db.commit()
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


@dm_router.post("/{battle_id}/invites/{character_id}")
def dm_add_guest(
    request: Request, battle_id: int, character_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    battle = _battle(db, battle_id)
    character = db.get(Character, character_id)
    if character is None or battle.ended_at is not None:
        raise HTTPException(status_code=404)
    try:
        add_guest(db, battle, character)
    except BattleError as exc:
        raise HTTPException(status_code=404) from exc
    db.commit()
    flash(request, f"{character.name} joins the battle.")
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


@dm_router.post("/{battle_id}/reinitialiser")
def dm_reset_battle(battle_id: int, db: DbSession, dm: CurrentDm) -> Response:
    battle = _battle(db, battle_id)
    for token in battle.tokens:
        token.col = None
        token.row = None
        token.facing = None
        token.defeated = False
    db.commit()
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


@dm_router.post("/{battle_id}/terminer")
def dm_end_battle(battle_id: int, db: DbSession, dm: CurrentDm) -> Response:
    end_battle(_battle(db, battle_id))
    db.commit()
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


@dm_router.post("/{battle_id}/reprendre")
def dm_resume_battle(battle_id: int, db: DbSession, dm: CurrentDm) -> Response:
    resume_battle(_battle(db, battle_id))
    db.commit()
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


def _player_view(db: DbSession, player: User) -> dict[str, object]:
    token = player_token(db, player)
    if token is None:
        return {"token": None, "view_key": _player_view_key(None, None, None, [])}
    battle = token.battle
    window = player_window(battle, token)
    tokens = visible_tokens(battle, window) if window is not None else []
    return {
        "token": token,
        "battle": battle,
        "window": window,
        "tokens": tokens,
        "view_key": _player_view_key(battle, token, window, tokens),
    }


def _player_view_key(
    battle: Battle | None,
    token: BattleToken | None,
    window: Window | None,
    tokens: list[BattleToken],
) -> str:
    """Digest of everything the player's map shows (window, picture, grid, tokens in view)."""
    parts: tuple[object, ...] = ("none",)
    if battle is not None and token is not None:
        parts = (
            battle.id,
            token.id,
            window.key if window else None,
            battle.map.image_sha256 if battle.map else None,
            battle.map.grid_overlay if battle.map else None,
            tuple(
                (
                    other.id,
                    other.label,
                    other.character_id,
                    other.color,
                    other.size,
                    other.col,
                    other.row,
                    other.facing,
                    other.defeated,
                )
                for other in tokens
            ),
        )
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:16]


@player_router.get("")
def player_battle(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    from app.routes.player import current_session  # imported here: avoids an import cycle

    context = {
        **_player_view(db, player),
        "view": current_session(db, player),
        "nav": "map",
        "session_mode": True,
    }
    return render(request, "battle/player.html", context)


@player_router.get("/vue")
def player_battle_view(
    request: Request, db: DbSession, player: CurrentPlayer, vue: str = ""
) -> Response:
    """The map's poll: 204 (nothing swapped) while the window and the tokens are unchanged."""
    context = _player_view(db, player)
    if vue and vue == context["view_key"]:
        return Response(status_code=204)
    return render(request, "battle/_player_view.html", context)


@player_router.get("/carte")
def player_battle_map(
    request: Request, fenetre: str, db: DbSession, player: CurrentPlayer
) -> Response:
    token = player_token(db, player)
    window = player_window(token.battle, token) if token is not None else None
    if token is None or window is None or window.key != fenetre or token.battle.map is None:
        raise HTTPException(status_code=404)
    etag = f'"{token.battle.map.image_sha256}-{window.key}"'
    if request.headers.get("if-none-match") == etag:
        return _image_response(request, b"", "image/webp", etag)
    return _image_response(request, crop_image(token.battle, window), "image/webp", etag)
