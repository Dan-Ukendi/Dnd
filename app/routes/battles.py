"""Battles: the DM's board, tokens, enemies, maps and pictures; the player's map and move.

Thin handlers over `app/services/battle/`. What a player receives is decided there
(`battles.player_sight`, `battles.visible_tokens`, `battles.player_mark`, `obstacles.player_marks`,
`movement.player_sides`, `battle_icons.player_icons`), never here.
"""

import hashlib
import json
import logging
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.deps import CurrentDm, CurrentPlayer, DbSession
from app.models import (
    SIGHT_MODES,
    Battle,
    BattleMap,
    BattleToken,
    Character,
    Encounter,
    Place,
    TokenIcon,
    User,
)
from app.services.battle import battle_icons as icons
from app.services.battle import battle_maps as maps
from app.services.battle import battle_monsters as enemies
from app.services.battle import movement, obstacles, sight_picture
from app.services.battle.battle_icons import run_icon_job
from app.services.battle.battle_maps import MapOptions, MapRequest, run_map_job
from app.services.battle.battles import (
    MAX_ENEMIES_PER_COLOR,
    BattleError,
    active_battle,
    add_guest,
    create_battle,
    default_battle_name,
    dim_sides,
    end_battle,
    enemies_of_types,
    list_battles,
    list_maps,
    missing_characters,
    player_mark,
    player_sight,
    player_token,
    resume_battle,
    visible_tokens,
)
from app.services.battle.movement import MoveError
from app.services.battle.sight import Sight
from app.services.characters import heroics
from app.services.characters import play as play_rules
from app.services.here import present
from app.services.media_processing import MAX_UPLOAD_BYTES, MediaError
from app.services.monsters import monsters as monster_rules
from app.services.monsters.monsters import MonsterError
from app.services.scenes import scene_images as scenes
from app.services.scenes.scene_images import SceneGenerationError
from app.services.units import feet_to_metres
from app.templating import flash, is_htmx, render

logger = logging.getLogger(__name__)
dm_router = APIRouter(prefix="/mj/combat")
player_router = APIRouter(prefix="/joueur/combat")

IMAGE_CACHE = "private, max-age=3600"
# An icon's URL carries the version of its picture.
ICON_CACHE = "private, max-age=31536000, immutable"
WIZARD = "/mj/combat/nouveau"
PLACES_TARGET = "scene-places"
MAP_TARGET = "battle-map-status"
PANEL_TARGET = "battle-panel"
RESULTS_TARGET = "battle-adder-results"
PENDING_TARGET = "battle-map-pending"
STALE_MESSAGE = "This map took too long and was abandoned."
Key = Annotated[str, Form(max_length=200)]
OBSTACLES_LIMIT = 40_000  # characters: the largest grid (120 x 120) and its walls fit
SQUARE_M = f"{feet_to_metres(movement.SQUARE_FT):g}"
# About the player's own token only: nothing here may hint at what the player cannot see.
MOVE_ERROR_MESSAGES = {
    "stale": "The map changed. Look again and retry.",
    "paused": "The DM has paused movement.",
    "no_speed": "Your Speed is not on your sheet: ask the DM.",
    "no_movement": "No movement left this round.",
    "too_far": "Too far for the movement you have left.",
    "occupied": "That square is occupied.",
    "blocked": "That square is blocked.",
    "no_route": "No way there from here, as far as you can see.",
    "outside": "Pick a square of the map.",
    "unseen": "You cannot see that square: get closer first.",
    "not_placed": "Your character is not on the map.",
    "nothing_to_undo": "Nothing to undo.",
    "not_yours": "The DM moved your character: nothing to undo.",
    "dash_limit": "Dash is already used twice this turn.",
    "dash_spent": "That Dash is already spent.",
    "bad_value": "Not possible now.",
}
DM_MOVE_ERROR_MESSAGES = {
    "nothing_to_undo": "Nothing to undo.",
    "no_speed": "Set a Speed first.",
    "dash_limit": "Dash is already used twice this turn.",
    "dash_spent": "That Dash is already spent.",
    "bad_value": "Not possible.",
}
ICON_ERROR_MESSAGES = {
    "no_subject": "Attach a monster to this token first.",
    "unsupported": "Use a JPEG, PNG or WebP picture.",
    "too_large": "That picture is too large.",
    "description_missing": "Needs a portrait or an appearance text.",
    "no_figure": "There is no cut-out picture to mirror.",
}


def _image_response(
    request: Request, data: bytes, media_type: str, etag: str, cache: str = IMAGE_CACHE
) -> Response:
    headers = {"ETag": etag, "Cache-Control": cache, "X-Content-Type-Options": "nosniff"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type=media_type, headers=headers)


def _battle(db: DbSession, battle_id: int) -> Battle:
    battle = db.get(Battle, battle_id)
    if battle is None:
        raise HTTPException(status_code=404)
    return battle


def _token(db: DbSession, battle_id: int, token_id: int) -> BattleToken:
    token = db.get(BattleToken, token_id)
    if token is None or token.battle_id != battle_id:
        raise HTTPException(status_code=404)
    return token


def _controls(db: DbSession, token: BattleToken | None, message: str = "") -> dict[str, object]:
    """Context of `battle/_move_controls.html` (the movement part of the selected token's panel)."""
    if token is None:
        return {"token": None, "move": None, "message": ""}
    state = movement.move_state(token.battle, token, movement.token_speeds(db, token))
    return {"token": token, "move": state, "message": message}


def _sync(db: DbSession, battle: Battle) -> dict[str, object]:
    """Context of `battle/_dm_sync.html`: every token's cell and movement, and their digest."""
    urls = {
        token_id: (f"/mj/combat/icones/{ref.icon_id}?v={ref.version}", ref.shape)
        for token_id, ref in icons.icons_of(db, battle).items()
    }
    states = movement.dm_states(db, battle, urls)
    # Concentration badges (DM board only): in the key too, so a change reaches the board.
    concentrating = heroics.concentrating_tokens(db, battle)
    return {
        "battle": battle,
        "states": states,
        "state_of": {state.id: state for state in states},
        "concentrating": concentrating,
        "sync_key": _digest((movement.dm_sync_key(battle, states), sorted(concentrating.items()))),
        "obstacles": obstacles.marks_of(obstacles.terrain_of(battle.map)),
    }


def _selected_id(pion: str) -> int | None:
    return int(pion) if pion.isascii() and pion.isdigit() else None


def _feet(value: str) -> int | None:
    """Set Speed: empty = back to the sheet or the stat block."""
    if not value:
        return None
    if not (value.isascii() and value.isdigit()):
        raise MoveError("bad_value")
    return int(value)


def _panel_context(
    db: DbSession, battle: Battle, selected: BattleToken | None
) -> dict[str, object]:
    """Context of the board's fragments: `_panel.html` (the selected token, or the picker),
    `_roster.html` and `_strip.html`. `play_target` sends the forms of `monsters/_macros.html`
    to the panel."""
    board = enemies.board(db, battle, selected)
    instance = board.view.instance if board.view is not None else None
    return {
        **_sync(db, battle),
        **_controls(db, selected),
        "selected": selected,
        "board": board,
        "monster_spells": monster_rules.spell_names(instance) if instance is not None else [],
        "character_play": play_rules.play_view(selected.character)
        if selected is not None and selected.character is not None
        else None,
        "icon_block": icons.block_of(db, selected) if selected is not None else None,
        "play_target": PANEL_TARGET,
        "max_copies": MAX_ENEMIES_PER_COLOR,
    }


def _board(
    request: Request, db: DbSession, battle: Battle | None, selected_id: int | None = None
) -> Response:
    active = active_battle(db)
    context: dict[str, object] = {
        "battle": battle,
        "battles": list_battles(db),
        "active_id": active.id if active else None,
        "missing_guests": missing_characters(db, battle)
        if battle is not None and battle.ended_at is None
        else [],
    }
    if battle is not None:
        selected = next((token for token in battle.tokens if token.id == selected_id), None)
        context |= {**_panel_context(db, battle, selected), "square_m": SQUARE_M}
    return render(request, "battle/dm.html", context)


def board_update(
    request: Request,
    db: DbSession,
    battle: Battle,
    selected_id: int | None,
    message: str,
    *,
    error: bool = False,
    details: list[str] | None = None,
    off_map: int | None = None,
    extra: dict[str, object] | None = None,
) -> Response:
    """Commit (or roll back) a change of the board's enemies and answer it.

    HTMX: the panel, then the roster and the strip out of band; `off_map` = a token that stood on
    the map before the change: its element is deleted when it left. The grid itself is never sent:
    the `battle-sync` event brings the other tokens' marks, names and sizes. Without HTMX: flash +
    back to the board."""
    if error:
        db.rollback()
    else:
        db.commit()
    db.expire_all()
    selected = next((token for token in battle.tokens if token.id == selected_id), None)
    if not is_htmx(request):
        flash(request, message, "error" if error else "success")
        suffix = f"?pion={selected.id}" if selected is not None else ""
        return RedirectResponse(f"/mj/combat/{battle.id}{suffix}", status_code=303)
    placed = {token.id for token in battle.tokens if token.placed and not token.defeated}
    context = {
        **_panel_context(db, battle, selected),
        "notice": message,
        "notice_error": error,
        "gone": off_map if off_map not in placed else None,
        **(extra or {}),
    }
    headers = {"HX-Trigger-After-Swap": "battle-sync"}
    if details:
        # Dice were rolled: they go to the dice tray. Any other message stays in the panel, which
        # the tray would cover.
        payload = {"text": message, "kind": "error" if error else "success", "details": details}
        headers["HX-Trigger"] = json.dumps({"play-message": payload})
    return render(request, "battle/_update.html", context, headers=headers)


def _enemy(db: DbSession, battle_id: int, token_id: int) -> BattleToken:
    """An enemy token of that battle; a character's token answers 404."""
    token = _token(db, battle_id, token_id)
    if token.character_id is not None:
        raise HTTPException(status_code=404)
    return token


def _running(db: DbSession, battle_id: int) -> Battle:
    battle = _battle(db, battle_id)
    if battle.ended_at is not None:
        raise HTTPException(status_code=404)
    return battle


def _change_enemy(
    request: Request,
    db: DbSession,
    token: BattleToken,
    action: Callable[[], str],
    *,
    keep: bool = True,
) -> Response:
    """Run one change of an enemy token and answer the board. `keep` = it stays selected."""
    battle = token.battle
    token_id = token.id
    off_map = token_id if token.placed else None
    try:
        message = action()
    except (BattleError, MonsterError) as exc:
        return board_update(request, db, battle, token_id, str(exc), error=True)
    return board_update(request, db, battle, token_id if keep else None, message, off_map=off_map)


@dm_router.get("")
def dm_battle(request: Request, db: DbSession, dm: CurrentDm, pion: str = "") -> Response:
    return _board(request, db, active_battle(db), _selected_id(pion))


@dm_router.get("/nouveau")
def dm_new_battle(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    params = request.query_params
    battle_map = None
    if params.get("carte", "").isdigit():
        battle_map = db.get(BattleMap, int(params["carte"]))
    if battle_map is not None and not maps.is_ready(battle_map):
        # Still generating, or failed: its own page says so.
        return RedirectResponse(f"/mj/combat/cartes/{battle_map.id}", status_code=303)
    if battle_map is None:
        return _choose_map(request, db)
    # The enemies are added on the board (`battle_monsters`), not here.
    context = {"step": 2, "map": battle_map, "default_name": default_battle_name(db)}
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
        tokens = list(zip(colors, labels, strict=True))
        tokens += enemies_of_types(list(zip(types, numbers, names, strict=True)))
        battle = create_battle(db, battle_map, nom_combat, tokens)
    except BattleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if battle_map.place_id is not None:  # a generated map of a place: the bar asks, never moves
        present.suggest(db, db.get(Place, battle_map.place_id), "battle")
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


def _choose_map(request: Request, db: DbSession) -> Response:
    params = request.query_params
    context: dict[str, object] = {"step": 1, **_map_forms()}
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
            nearby=maps.nearby_maps(db, place),
            pending=any(card["status"] == "pending" for card in cards),
            choices=maps.choices_of(db, place),
            view_control=maps.VIEW,
            hour_control=maps.HOUR,
        )
        return render(request, "battle/new.html", context)
    q = params.get("q", "").strip()[:100]
    inside = params.get("dans", "")[:100]
    stock = maps.stock(db, q)
    places = {
        "q": q,
        # « Your Maps »: the first ones, the rest one click away; a search shows them all.
        "stock": stock if q else stock[: maps.FIRST_MAPS],
        "more_stock": [] if q else stock[maps.FIRST_MAPS :],
        "found": scenes.search_places(db, q) if q else None,
        "tree": None if q else scenes.place_tree(db, inside, top="haut" in params),
        "places_url": WIZARD,
        "place_base": f"{WIZARD}?lieu=",
        "place_action": "Battle map",
        "map_counts": maps.map_counts(db),
    }
    if is_htmx(request) and request.headers.get("hx-target") == PLACES_TARGET:
        return render(request, "battle/_wizard_results.html", places)
    context.update(
        mode="places",
        recent=[(place, scenes.place_label(db, place)) for place in scenes.recent_places(db)],
        here_place_id=present.place_id_of(db),
        unfinished=[_map_card(row) for row in maps.unfinished_free_maps(db)],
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
    if not battle_map.generated:
        return f"{WIZARD}?bibliotheque=1"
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
    """A generated map, or a map of the library: its picture and its obstacles."""
    battle_map = db.get(BattleMap, map_id)
    if battle_map is None:
        raise HTTPException(status_code=404)
    card = _map_card(battle_map)
    place = db.get(Place, battle_map.place_id) if battle_map.place_id is not None else None
    context = {
        **card,
        "place": place,
        "home": _map_home(db, battle_map),
        "option_labels": MapOptions.parse(battle_map.options).labels(),
        "used": maps.battles_using(db, battle_map),
        "obstacles": obstacles.marks_of(obstacles.terrain_of(battle_map)),
        "obstacles_edited": obstacles.is_edited(battle_map),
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
            # The picture just arrived: on to the battle's name.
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
    return RedirectResponse(f"/mj/combat/cartes/{map_id}", status_code=303)


@dm_router.post("/cartes/{map_id}/obstacles")
def dm_map_obstacles(
    request: Request,
    map_id: int,
    db: DbSession,
    dm: CurrentDm,
    grille: Annotated[str, Form(max_length=OBSTACLES_LIMIT)] = "",
    murs: Annotated[str, Form(max_length=OBSTACLES_LIMIT)] = "",
) -> Response:
    """Save what the DM drew on the map page. From then on imports keep this map as it is."""
    battle_map = db.get(BattleMap, map_id)
    if battle_map is None or not maps.is_ready(battle_map):
        raise HTTPException(status_code=404)
    try:
        obstacles.save_edit(battle_map, grille, murs)
    except obstacles.ObstacleError:
        flash(request, "These obstacles do not fit the map: nothing was saved.", "error")
    else:
        db.commit()
        flash(request, "Obstacles saved.")
    return RedirectResponse(f"/mj/combat/cartes/{map_id}", status_code=303)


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


@dm_router.get("/icones/{icon_id}")
def dm_icon_image(request: Request, icon_id: int, db: DbSession, dm: CurrentDm) -> Response:
    icon = db.get(TokenIcon, icon_id)
    if icon is None or not icons.has_picture(icon):
        raise HTTPException(status_code=404)
    return _image_response(
        request, icon.image, "image/webp", f'"{icon.image_sha256}"', cache=ICON_CACHE
    )


@dm_router.get("/{battle_id}")
def dm_battle_page(
    request: Request, battle_id: int, db: DbSession, dm: CurrentDm, pion: str = ""
) -> Response:
    return _board(request, db, _battle(db, battle_id), _selected_id(pion))


@dm_router.get("/{battle_id}/etat")
def dm_battle_state(
    request: Request, battle_id: int, db: DbSession, dm: CurrentDm, vue: str = ""
) -> Response:
    """The board's poll: 204 while no token moved; battle.js applies the answer to the tokens."""
    context = _sync(db, _battle(db, battle_id))
    if vue == context["sync_key"]:
        return Response(status_code=204)
    return render(request, "battle/_dm_sync.html", context)


@dm_router.post("/{battle_id}/tour")
def dm_round(
    battle_id: int,
    action: Annotated[str, Form(max_length=20)],
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    """Start, advance or end the rounds: every token gets its whole movement back."""
    battle = _battle(db, battle_id)
    actions = {
        "commencer": movement.start_rounds,
        "suivant": movement.next_round,
        "arreter": movement.end_rounds,
    }
    if action not in actions:
        raise HTTPException(status_code=400)
    actions[action](db, battle)
    db.commit()
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


@dm_router.post("/{battle_id}/pause")
def dm_pause_players(
    battle_id: int,
    valeur: Annotated[str, Form(max_length=5)],
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    movement.set_paused(db, _battle(db, battle_id), valeur == "1")
    db.commit()
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


@dm_router.post("/{battle_id}/vision")
def dm_players_sight(
    battle_id: int,
    valeur: Annotated[str, Form(max_length=5)],  # line | all
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    """What the players of this battle see: their line of sight, or the whole map."""
    battle = _battle(db, battle_id)
    if valeur not in SIGHT_MODES:
        raise HTTPException(status_code=422)
    movement.set_sight(db, battle, valeur)
    db.commit()
    return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)


def _character_token(db: DbSession, battle_id: int, token_id: int) -> BattleToken:
    token = _token(db, battle_id, token_id)
    if token.character_id is None:
        raise HTTPException(status_code=404)
    return token


@dm_router.get("/{battle_id}/pions/{token_id}/vue")
def dm_see_as(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    """« See as »: exactly what that character's player gets, read-only."""
    token = _character_token(db, battle_id, token_id)
    context = player_view_of(db, token, base=f"/mj/combat/{battle_id}/pions/{token_id}/vue")
    if context["sight"] is None:
        flash(request, f"{token.label} is not on the map yet.", "error")
        return RedirectResponse(f"/mj/combat/{battle_id}?pion={token_id}", status_code=303)
    # The same pictures, by the DM's address.
    shown = {
        other: (f"/mj/combat/icones/{ref.icon_id}?v={ref.version}", ref.shape)
        for other, ref in icons.icons_of(db, token.battle).items()
        if other in context["icons"]
    }
    return render(request, "battle/preview.html", {**context, "icons": shown, "preview": True})


@dm_router.get("/{battle_id}/pions/{token_id}/vue/carte")
def dm_see_as_map(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm, vue: str = ""
) -> Response:
    return _sight_image(request, _character_token(db, battle_id, token_id), vue)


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
    libre: Annotated[str, Form(max_length=5)] = "",
) -> Response:
    token = _token(db, battle_id, token_id)
    try:
        movement.dm_move(db, token, col, row, free=libre == "1")
    except MoveError as exc:  # defeated
        raise HTTPException(status_code=404) from exc
    except BattleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return Response(status_code=204)


@dm_router.get("/{battle_id}/pions/{token_id}/fiche")
def dm_token_panel(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    """The panel of the selected token (`#battle-panel`)."""
    token = _token(db, battle_id, token_id)
    return render(request, "battle/_panel.html", _panel_context(db, token.battle, token))


def _character_token(db: DbSession, battle_id: int, token_id: int) -> BattleToken:
    """A character's token of that battle; an enemy answers 404."""
    token = _token(db, battle_id, token_id)
    if token.character is None:
        raise HTTPException(status_code=404)
    return token


@dm_router.post("/{battle_id}/pions/{token_id}/inspiration/{operation}")
def dm_token_inspiration(
    request: Request,
    battle_id: int,
    token_id: int,
    operation: str,
    db: DbSession,
    dm: CurrentDm,
    pour: Annotated[str, Form(max_length=12)] = "",
) -> Response:
    """Heroic Inspiration from the panel of a character token: `accorder` (`pour` = another
    character when this one already holds it), `retirer`."""
    token = _character_token(db, battle_id, token_id)
    character = token.character
    if operation not in {"accorder", "retirer"}:
        raise HTTPException(status_code=404)
    try:
        if operation == "retirer":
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
            choices = {"inspiration_choices": heroics.candidates(db, character)}
            return board_update(request, db, token.battle, token.id, message, extra=choices)
        else:
            message = heroics.grant(character)
    except heroics.HeroicError as exc:
        return board_update(request, db, token.battle, token.id, str(exc), error=True)
    return board_update(request, db, token.battle, token.id, message)


@dm_router.post("/{battle_id}/pions/{token_id}/concentration")
def dm_token_concentration(
    request: Request,
    battle_id: int,
    token_id: int,
    db: DbSession,
    dm: CurrentDm,
    action: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    """A character's Concentration from its token panel: `fin`, `garde` (Kept), `perdue` (Lost)."""
    token = _character_token(db, battle_id, token_id)
    if action not in {"fin", "garde", "perdue"}:
        raise HTTPException(status_code=400)
    try:
        if action == "fin":
            message = heroics.end(token.character)
        else:
            message = heroics.answer_save(token.character, kept=action == "garde")
    except heroics.HeroicError as exc:
        return board_update(request, db, token.battle, token.id, str(exc), error=True)
    return board_update(request, db, token.battle, token.id, message)


# --- The enemies of a battle (`services/battle/battle_monsters.py`) -------------------------


@dm_router.get("/{battle_id}/ennemis")
def dm_enemy_picker(
    request: Request,
    battle_id: int,
    db: DbSession,
    dm: CurrentDm,
    q: str = "",
    pion: str = "",
) -> Response:
    """« Add Enemies »: the panel without selected token; `HX-Target: battle-adder-results` = the
    search results alone, to add, or (`pion` = a plain token) to give it a stat block."""
    battle = _battle(db, battle_id)
    if is_htmx(request) and request.headers.get("hx-target") == RESULTS_TARGET:
        target = _selected_id(pion)
        context = {
            "battle": battle,
            "picks": enemies.search(db, q),
            "attach_to": _enemy(db, battle_id, target) if target is not None else None,
            "types": enemies.ENEMY_COLORS,
            "max_copies": MAX_ENEMIES_PER_COLOR,
        }
        return render(request, "battle/_adder_results.html", context)
    if not is_htmx(request):
        return RedirectResponse(f"/mj/combat/{battle_id}", status_code=303)
    return render(request, "battle/_panel.html", _panel_context(db, battle, None))


@dm_router.post("/{battle_id}/ennemis")
def dm_add_enemies(
    request: Request,
    battle_id: int,
    db: DbSession,
    dm: CurrentDm,
    monstre: Key = "",
    pnj: Key = "",
    role: Key = "",
    bloc: Key = "",
    nombre: Annotated[int, Form()] = 1,
    type: Annotated[str, Form(max_length=20)] = "",
    nom: Annotated[str, Form(max_length=60)] = "",
    cache: Annotated[str, Form(max_length=5)] = "",
) -> Response:
    """Copies of a monster, an NPC, a role or an app stat block; none of them = plain tokens.
    `cache` = « 1 »: players do not see them."""
    hidden = cache == "1"
    battle = _running(db, battle_id)
    try:
        if monstre or pnj or role or bloc:
            creature = enemies.find_creature(db, monstre=monstre, pnj=pnj, role=role, bloc=bloc)
            if creature is None:
                raise BattleError("No creature of that name: pick one from the list.")
            if nom.strip():
                creature = enemies.Creature(creature.source, " ".join(nom.split()))
            added = enemies.add_monsters(
                db, battle, creature, nombre, color_key=type, hidden=hidden
            )
        else:
            added = enemies.add_plain(db, battle, nombre, color_key=type, name=nom, hidden=hidden)
    except (BattleError, MonsterError) as exc:
        return board_update(request, db, battle, None, str(exc), error=True)
    return board_update(request, db, battle, None, added.message)


@dm_router.post("/{battle_id}/ennemis/rencontre")
def dm_add_encounter(
    request: Request,
    battle_id: int,
    db: DbSession,
    dm: CurrentDm,
    rencontre: Annotated[int, Form()],
    cache: Annotated[str, Form(max_length=5)] = "",
) -> Response:
    """Copy a prepared encounter into the battle."""
    battle = _running(db, battle_id)
    encounter = db.get(Encounter, rencontre)
    if encounter is None or enemies.battle_of(db, encounter) is not None:
        raise HTTPException(status_code=404)
    try:
        added = enemies.add_roster(db, battle, encounter, hidden=cache == "1")
    except (BattleError, MonsterError) as exc:
        return board_update(request, db, battle, None, str(exc), error=True)
    return board_update(request, db, battle, None, added.message)


@dm_router.post("/{battle_id}/pions/{token_id}/monstre")
def dm_attach_creature(
    request: Request,
    battle_id: int,
    token_id: int,
    db: DbSession,
    dm: CurrentDm,
    monstre: Key = "",
    pnj: Key = "",
    role: Key = "",
    bloc: Key = "",
) -> Response:
    """Give a stat block to a plain enemy token."""
    token = _enemy(db, battle_id, token_id)
    if enemies.instance_of(db, token) is not None:
        raise HTTPException(status_code=404)

    def attach() -> str:
        creature = enemies.find_creature(db, monstre=monstre, pnj=pnj, role=role, bloc=bloc)
        if creature is None:
            raise BattleError("No creature of that name: pick one from the list.")
        enemies.attach(db, token, creature)
        return f"{token.label} now plays {creature.label}."

    return _change_enemy(request, db, token, attach)


@dm_router.post("/{battle_id}/pions/{token_id}/renommer")
def dm_rename_enemy(
    request: Request,
    battle_id: int,
    token_id: int,
    db: DbSession,
    dm: CurrentDm,
    nom: Annotated[str, Form(max_length=60)] = "",
) -> Response:
    token = _enemy(db, battle_id, token_id)

    def rename() -> str:
        enemies.rename(db, token, nom)
        return f"Renamed {token.label}."

    return _change_enemy(request, db, token, rename)


@dm_router.post("/{battle_id}/pions/{token_id}/taille")
def dm_resize_enemy(
    request: Request,
    battle_id: int,
    token_id: int,
    taille: Annotated[str, Form(max_length=20)],
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    token = _enemy(db, battle_id, token_id)
    if taille not in enemies.ENEMY_SIZES:
        raise HTTPException(status_code=422)

    def resize() -> str:
        enemies.set_size(db, token, taille)
        return f"{token.label} is now {taille.capitalize()}."

    return _change_enemy(request, db, token, resize)


@dm_router.post("/{battle_id}/pions/{token_id}/relever")
def dm_revive_enemy(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    token = _enemy(db, battle_id, token_id)
    return _change_enemy(request, db, token, lambda: enemies.revive(db, token))


@dm_router.post("/{battle_id}/pions/{token_id}/retirer")
def dm_remove_enemy(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    """Delete the token and its creature."""
    token = _enemy(db, battle_id, token_id)

    def remove() -> str:
        label = token.label
        enemies.remove(db, token)
        return f"{label} removed from the battle."

    return _change_enemy(request, db, token, remove, keep=False)


@dm_router.post("/{battle_id}/pions/{token_id}/cacher")
def dm_hide_enemy(
    request: Request,
    battle_id: int,
    token_id: int,
    valeur: Annotated[str, Form(max_length=5)],
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    """Hide an enemy from the players (`valeur` 1) or reveal it."""
    token = _enemy(db, battle_id, token_id)
    return _change_enemy(request, db, token, lambda: enemies.set_hidden(token, valeur == "1"))


# --- The icon of a token's kind (`services/battle/battle_icons.py`) ---------------------------


def _change_icon(
    request: Request,
    db: DbSession,
    token: BattleToken,
    action: Callable[[icons.Subject], str],
) -> Response:
    """Run one change of the icon of that token's kind and answer the board. A refusal is a
    message of the panel."""
    battle, token_id = token.battle, token.id
    subject = icons.subject_of(db, token)
    try:
        if subject is None:
            raise MediaError("no_subject")
        message = action(subject)
    except SceneGenerationError as exc:
        text = ICON_ERROR_MESSAGES.get(exc.code, exc.message)
        return board_update(request, db, battle, token_id, text, error=True)
    except MediaError as exc:
        text = ICON_ERROR_MESSAGES.get(exc.code, "Could not use this picture.")
        return board_update(request, db, battle, token_id, text, error=True)
    return board_update(request, db, battle, token_id, message)


@dm_router.post("/{battle_id}/pions/{token_id}/icone")
def dm_make_icon(
    request: Request,
    battle_id: int,
    token_id: int,
    db: DbSession,
    dm: CurrentDm,
    background: BackgroundTasks,
    note: Annotated[str, Form(max_length=icons.NOTE_LIMIT)] = "",
    apparence: Annotated[str, Form(max_length=icons.APPEARANCE_LIMIT * 2)] = "",
    pose: Annotated[str, Form(max_length=icons.POSE_LIMIT * 2)] = "",
    encore: Annotated[str, Form(max_length=5)] = "",
) -> Response:
    """Pay for the picture of this token's kind (`encore` = « 1 »: again). The job is scheduled
    only when `submit` made one."""

    def make(subject: icons.Subject) -> str:
        wording = icons.Wording(note, apparence, pose)
        icon, created = icons.submit(db, subject, wording=wording, again=encore == "1")
        if created:
            background.add_task(run_icon_job, icon.id)
            return "Icon requested."
        if icon.status == "pending":
            return "This icon is already on its way."
        return "This icon already exists."

    return _change_icon(request, db, _token(db, battle_id, token_id), make)


@dm_router.get("/{battle_id}/pions/{token_id}/icone")
def dm_icon_status(
    request: Request,
    battle_id: int,
    token_id: int,
    db: DbSession,
    dm: CurrentDm,
    vue: str = "",
) -> Response:
    """The status poll of the « Icon » block: 204 until the job ends, then the block, and the
    board's sync brings the picture to the tokens."""
    token = _token(db, battle_id, token_id)
    block = icons.block_of(db, token)
    if block is not None and vue == block.key:
        return Response(status_code=204)
    context = {**_sync(db, token.battle), "selected": token, "icon_block": block}
    return render(
        request, "battle/_icon_block.html", context, headers={"HX-Trigger": "battle-sync"}
    )


@dm_router.post("/{battle_id}/pions/{token_id}/icone/fichier")
def dm_upload_icon(
    request: Request,
    battle_id: int,
    token_id: int,
    db: DbSession,
    dm: CurrentDm,
    fichier: Annotated[UploadFile | None, File()] = None,
) -> Response:
    def store(subject: icons.Subject) -> str:
        data = fichier.file.read(MAX_UPLOAD_BYTES + 1) if fichier is not None else b""
        icons.upload(db, subject, data)
        return "Your picture is the icon now."

    return _change_icon(request, db, _token(db, battle_id, token_id), store)


@dm_router.post("/{battle_id}/pions/{token_id}/icone/miroir")
def dm_mirror_icon(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    def mirror(subject: icons.Subject) -> str:
        icons.mirror(db, subject)
        return "Picture mirrored, for every token of this kind."

    return _change_icon(request, db, _token(db, battle_id, token_id), mirror)


@dm_router.post("/{battle_id}/pions/{token_id}/icone/supprimer")
def dm_remove_icon(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    def remove(subject: icons.Subject) -> str:
        icons.remove(db, subject)
        return "Icon removed: back to the plain disc."

    return _change_icon(request, db, _token(db, battle_id, token_id), remove)


@dm_router.get("/{battle_id}/pions/{token_id}/mouvement")
def dm_token_movement(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    token = _token(db, battle_id, token_id)
    return render(request, "battle/_move_controls.html", _controls(db, token))


@dm_router.post("/{battle_id}/pions/{token_id}/mouvement")
def dm_change_movement(
    request: Request,
    battle_id: int,
    token_id: int,
    action: Annotated[str, Form(max_length=20)],
    db: DbSession,
    dm: CurrentDm,
    mode: Annotated[str, Form(max_length=10)] = "",
    pieds: Annotated[str, Form(max_length=10)] = "",
) -> Response:
    """The movement controls: undo, give back, Dash, speed mode, Set Speed."""
    token = _token(db, battle_id, token_id)
    actions: dict[str, Callable[[], None]] = {
        "annuler": lambda: movement.dm_undo(db, token),
        "rendre": lambda: movement.dm_give_back(db, token),
        "foncer": lambda: movement.dm_dash(db, token),
        "foncer-annuler": lambda: movement.dm_dash(db, token, cancel=True),
        "mode": lambda: movement.dm_set_mode(db, token, mode),
        "vitesse": lambda: movement.dm_set_speed(db, token, _feet(pieds)),
    }
    if action not in actions:
        raise HTTPException(status_code=400)
    message = ""
    try:
        actions[action]()
        db.commit()
    except MoveError as exc:
        db.rollback()
        message = DM_MOVE_ERROR_MESSAGES.get(exc.code, DM_MOVE_ERROR_MESSAGES["bad_value"])
    return render(
        request,
        "battle/_move_controls.html",
        _controls(db, token, message),
        headers={"HX-Trigger": "battle-sync"},
    )


@dm_router.post("/{battle_id}/pions/{token_id}/orientation", status_code=204)
def dm_turn_token(
    battle_id: int,
    token_id: int,
    side: Annotated[str, Form(max_length=5)],  # left | right | auto
    db: DbSession,
    dm: CurrentDm,
) -> Response:
    """The token looks left or right until it moves, or toward its nearest enemy (`auto`)."""
    token = db.get(BattleToken, token_id)
    if token is None or token.battle_id != battle_id:
        raise HTTPException(status_code=404)
    if side != "auto" and side not in movement.FACINGS:
        raise HTTPException(status_code=422)
    movement.turn(db, token, "" if side == "auto" else side)
    db.commit()
    return Response(status_code=204)


@dm_router.post("/{battle_id}/pions/{token_id}/tuer")
def dm_kill_token(
    request: Request, battle_id: int, token_id: int, db: DbSession, dm: CurrentDm
) -> Response:
    token = _enemy(db, battle_id, token_id)
    return _change_enemy(request, db, token, lambda: enemies.kill(db, token))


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
    enemies.reset(db, _battle(db, battle_id))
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


# --- The player's map ---------------------------------------------------------------------------


def _player_view(db: DbSession, player: User) -> dict[str, object]:
    token = player_token(db, player)
    poll = {"poll_url": "/joueur/combat/vue"}
    if token is None:
        return {"token": None, "sight": None, "view_key": _digest("none"), **poll}
    view = player_view_of(db, token, base="/joueur/combat")
    # The player's own play state (Hit Points, slots, Heroic Inspiration, Concentration) is in the
    # key: what the DM changes reaches the vitals bar of the Map page with the next poll.
    view["view_key"] = _digest((view["view_key"], _own_play_key(token)))
    return {**view, **poll}


def _own_play_key(token: BattleToken) -> object:
    state = token.character.play_state if token.character is not None else None
    if state is None:
        return None
    return (
        state.current_hp,
        state.temp_hp,
        state.hit_dice_used,
        sorted((state.slots_used or {}).items()),
        sorted((state.resources_used or {}).items()),
        state.heroic_inspiration,
        state.concentration,
        state.concentration_dc,
    )


def _player_update(
    request: Request,
    db: DbSession,
    player: User,
    context: dict[str, object],
    headers: dict[str, str] | None = None,
) -> Response:
    """`battle/_player_update.html` + the player's vitals bar and its two sheets out of band."""
    from app.routes.player import session_of  # imported here: avoids an import cycle

    token = context.get("token")
    if isinstance(token, BattleToken) and token.character is not None:
        context = {**context, "player_session": session_of(db, player, token.character)}
    return render(request, "battle/_player_update.html", context, headers=headers)


def player_view_of(db: DbSession, token: BattleToken, *, base: str) -> dict[str, object]:
    """Everything the player of `token` gets of the battle. All of it comes from his sight: what is
    out of it, or hidden, changes no byte and no key."""
    battle = token.battle
    sight = player_sight(battle, token)
    if sight is None:
        view_key = _digest((battle.id, token.id))
        return {"token": token, "battle": battle, "sight": None, "view_key": view_key}
    tokens = visible_tokens(battle, sight, token)
    sides = movement.player_sides(token, tokens, sight)
    pictures = {
        token_id: (f"/joueur/combat/icones/{token_id}?v={icon.version}", icon.shape)
        for token_id, icon in icons.player_icons(db, battle, tokens).items()
    }
    move = movement.player_move_view(db, battle, token)
    marks = obstacles.player_marks(obstacles.terrain_of(battle.map), sight)
    dims = dim_sides(sight, tokens)
    ground = battle.map.image_sha256 if battle.map else ""
    parts = (
        battle.id,
        token.id,
        sight.key,
        ground,
        battle.map.grid_overlay if battle.map else None,
        tuple(
            (
                other.id,
                player_mark(other),
                other.label if other.character_id is not None else "",
                other.character_id,
                other.color,
                other.size,
                other.col,
                other.row,
                sides[other.id],
                other.defeated,
                pictures.get(other.id),
                dims.get(other.id, ""),
            )
            for other in tokens
        ),
        move.key,
        marks.key,
    )
    return {
        "token": token,
        "battle": battle,
        "sight": sight,
        "tokens": tokens,
        "icons": pictures,
        "sides": sides,
        "dims": dims,
        "move": move,
        "obstacles": marks,
        "picture_url": f"{base}/carte?vue={sight.key}&v={ground[:12]}",
        "square_m": SQUARE_M,
        "view_key": _digest(parts),
    }


def _digest(parts: object) -> str:
    """`parts` holds plain values only."""
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:16]


def _sight_image(request: Request, token: BattleToken, key: str) -> Response:
    """The map as the player of `token` sees it NOW: any other sight, even one he had a minute ago,
    answers 404."""
    battle = token.battle
    sight = player_sight(battle, token)
    if sight is None or sight.key != key or battle.map is None or not maps.is_ready(battle.map):
        raise HTTPException(status_code=404)
    etag = f'"{battle.map.image_sha256[:16]}-{sight.key}"'
    if request.headers.get("if-none-match") == etag:
        return _image_response(request, b"", sight_picture.MEDIA_TYPE, etag)
    try:
        data = sight_picture.player_picture(battle, sight)
    except BattleError as exc:
        raise HTTPException(status_code=404) from exc
    return _image_response(request, data, sight_picture.MEDIA_TYPE, etag)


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
    """The map's poll: 204 (nothing swapped) while nothing in sight changed."""
    context = _player_view(db, player)
    if vue and vue == context["view_key"]:
        return Response(status_code=204)
    return _player_update(request, db, player, context)


def _make_picture(context: dict[str, object]) -> None:
    """Paint the picture a player's answer points to before the answer leaves: the page waits for
    it to show the new place (battle-stage.js), and its request then finds it made. The answer
    itself never depends on it: a picture that cannot be made is the business of its own route."""
    token, sight = context.get("token"), context.get("sight")
    if not isinstance(token, BattleToken) or not isinstance(sight, Sight):
        return
    try:
        if token.battle.map is not None and maps.is_ready(token.battle.map):
            sight_picture.player_picture(token.battle, sight)
    except Exception:
        logger.exception("The picture of a player's map could not be made ahead")


def _player_action(
    request: Request, db: DbSession, player: User, action: Callable[[], object]
) -> Response:
    """Run one movement action of the player and answer the fresh map. A refusal is a 200 too:
    htmx swaps it, so the page is in step again, and the toast says why."""
    headers = {}
    try:
        action()
        db.commit()
    except MoveError as exc:
        db.rollback()
        message = {"text": MOVE_ERROR_MESSAGES[exc.code], "kind": "error"}
        headers["HX-Trigger"] = json.dumps({"play-message": message})
    context = _player_view(db, player)
    _make_picture(context)
    return _player_update(request, db, player, context, headers=headers)


@player_router.post("/deplacement")
def player_move_token(
    request: Request,
    db: DbSession,
    player: CurrentPlayer,
    col: Annotated[int, Form()],
    row: Annotated[int, Form()],
    de_col: Annotated[int, Form()],
    de_row: Annotated[int, Form()],
    vision: Annotated[str, Form(max_length=40)],
    double: Annotated[str, Form(max_length=5)] = "",
) -> Response:
    """One leg of the player's own token; `vision` = the key of the sight their page shows."""
    return _player_action(
        request,
        db,
        player,
        lambda: movement.player_move(
            db,
            player,
            col=col,
            row=row,
            vision=vision,
            from_col=de_col,
            from_row=de_row,
            double=double == "1",
        ),
    )


@player_router.post("/deplacement/annuler")
def player_undo_move(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    return _player_action(request, db, player, lambda: movement.player_undo(db, player))


@player_router.post("/foncer")
def player_dash(
    request: Request,
    db: DbSession,
    player: CurrentPlayer,
    annuler: Annotated[str, Form(max_length=5)] = "",
) -> Response:
    return _player_action(
        request, db, player, lambda: movement.player_dash(db, player, cancel=annuler == "1")
    )


@player_router.post("/vitesse")
def player_speed_mode(
    request: Request,
    db: DbSession,
    player: CurrentPlayer,
    mode: Annotated[str, Form(max_length=10)] = "",
) -> Response:
    return _player_action(request, db, player, lambda: movement.player_set_mode(db, player, mode))


@player_router.get("/icones/{token_id}")
def player_icon_image(
    request: Request, token_id: int, db: DbSession, player: CurrentPlayer
) -> Response:
    """The picture of a token the player sees now, by TOKEN id: nothing in the URL or the headers
    tells which creature it is, and every other id answers the same 404."""
    found = icons.player_icon_bytes(db, player, token_id)
    if found is None:
        raise HTTPException(status_code=404)
    data, sha = found
    return _image_response(request, data, "image/webp", f'"{sha}"', cache=ICON_CACHE)


@player_router.get("/carte")
def player_battle_map(
    request: Request, db: DbSession, player: CurrentPlayer, vue: str = ""
) -> Response:
    token = player_token(db, player)
    if token is None:
        raise HTTPException(status_code=404)
    return _sight_image(request, token, vue)
