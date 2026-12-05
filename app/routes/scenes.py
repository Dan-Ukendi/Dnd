"""Scene Images (DM only): place columns, scene desk, archives, scene page, Display, Remote."""

import hashlib
from dataclasses import dataclass
from typing import Annotated, cast
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.deps import CurrentDm, DbSession
from app.models import (
    DISPLAY_ENTRANCES,
    DISPLAY_FILTERS,
    EpisodeScene,
    Place,
    PlaceVisual,
    SceneImage,
)
from app.services import episodes as episode_service
from app.services import recaps
from app.services import scene_images as scenes
from app.services.scene_images import (
    CharacterState,
    SceneExtra,
    SceneGenerationError,
    SceneOptions,
    SceneRequest,
    run_scene_job,
)
from app.services.structures import KIND_LABELS
from app.templating import DISPLAY_TIMEZONE, flash, is_htmx, render

dm_router = APIRouter(prefix="/mj")

SCENE_TARGET = "scene-view"
PENDING_TARGET = "scene-pending"
PLACES_TARGET = "scene-places"
GALLERY_TARGET = "scene-gallery"
MORE_TARGET = "scene-gallery-more"
NOW_TARGET = "scene-now"
REMOTE_TARGET = "display-remote"
IMAGE_CACHE = "private, max-age=86400"
STALE_MESSAGE = "This scene took too long and was abandoned."
REMOTE_STRIP = 12
ARCHIVES = "/mj/scenes/archives"
Message = Annotated[str, Form(max_length=2000)]
Retour = Annotated[str, Form(max_length=200)]
Choice = Annotated[str, Form(max_length=20)]
Flags = Annotated[list[str] | None, Form()]

ENTRANCE_LABELS = {
    "fade": "Fade",
    "black": "Up from Black",
    "unblur": "Out of the Blur",
    "cut": "Hard Cut",
}
FILTER_LABELS = {
    "": "Normal",
    "lights_out": "Lights Out",
    "firelight": "Firelight",
    "alarm": "Alarm",
    "dream": "Dream",
}
GALLERY_STATES = {"": "", "echecs": "failed", "utilisees": "used"}
# Form field of each prompt control (French keys like every form field of the app).
CONTROL_FIELDS = {
    "view": "vue",
    "distance": "distance",
    "angle": "angle",
    "mood": "ambiance",
    "light": "lumiere",
    "hour": "heure",
    "weather": "meteo",
}


def _place(db: DbSession, key: str) -> Place:
    place = db.scalar(select(Place).where(Place.key == key))
    if place is None:
        raise HTTPException(status_code=404)
    return place


def _scene(db: DbSession, scene_id: int) -> SceneImage:
    scene = db.get(SceneImage, scene_id)
    if scene is None:
        raise HTTPException(status_code=404)
    return scene


def _back(retour: str, default: str = "/mj/scenes") -> str:
    """Where a POST returns: a scene id, or a local DM path given by the page that posted."""
    if retour.isdigit():
        return f"/mj/scenes/{retour}"
    if retour.startswith("/mj/") and "//" not in retour and "\\" not in retour:
        return retour
    return default


def _last(values: list[str] | None, default: bool) -> bool:
    """A tick box sent as a hidden « 0 » followed by « 1 » when ticked; absent = the default."""
    return values[-1] == "1" if values else default


# --- Shared views ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SceneCard:
    scene: SceneImage
    status: str
    label: str
    pinned: bool
    idle: bool


def _cards(db: DbSession, rows: list[SceneImage]) -> list[SceneCard]:
    used = scenes.roles(db)
    return [
        SceneCard(
            scene,
            scenes.effective_status(scene),
            scenes.scene_label(db, scene),
            scene.id in used.pinned,
            scene.id == used.idle_id,
        )
        for scene in rows
    ]


def _view_key(*parts: object) -> str:
    """A short digest of everything a polled fragment shows. The fragment sends it back with
    its poll (`?vue=`), and the route answers 204 while it is unchanged: htmx then swaps
    nothing, so focus, taps and the scroll of the page are left alone."""
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:16]


def _strip_parts(context: dict[str, object]) -> tuple[object, ...]:
    """What the strip reads (`scenes/_now.html`), as plain values (never object reprs)."""
    state = cast("scenes.DisplayState", context["display"])
    recap = state.recap
    place = state.place
    pending = cast("list[tuple[SceneImage, str]]", context["display_pending"])
    return (
        state.mode,
        state.key,
        state.curtain,
        state.filter,
        state.focus_text,
        state.entrance,
        state.scene.id if state.scene else None,
        context["display_label"],
        (recap.number, recap.position, recap.total, recap.moment_id, recap.label, recap.thumb_url)
        if recap
        else None,
        (place.place_key, place.label, place.thumb_url) if place else None,
        tuple((scene.id, label) for scene, label in pending),
    )


def now_context(db: DbSession) -> dict[str, object]:
    """The « Now on Display » strip and the Remote read the same state (also used by the
    Session Recap page, which shows the strip)."""
    state = scenes.display_state(db)
    context: dict[str, object] = {
        "display": state,
        "display_label": scenes.scene_label(db, state.scene) if state.scene else "",
        "display_pending": [
            (scene, scenes.scene_label(db, scene)) for scene in scenes.pending_scenes(db)[:3]
        ],
        "filter_label": FILTER_LABELS.get(state.filter, ""),
        "entrance_labels": ENTRANCE_LABELS,
        "filter_labels": FILTER_LABELS,
    }
    context["now_key"] = _view_key("strip", *_strip_parts(context))
    return context


def _remote_context(db: DbSession) -> dict[str, object]:
    latest = scenes.gallery(db, REMOTE_STRIP * 2)
    done = [scene for scene in latest if scene.status == "done"][:REMOTE_STRIP]
    context = {
        **now_context(db),
        "latest": _cards(db, done),
        "reel_count": len(scenes.reel_scenes(db)),
        # Session Recaps lost their entry points (Episodes, release 1): the strip still
        # shows and stops a recap that is playing, the Remote no longer starts one.
        "session_recaps": [],
    }
    cards = cast("list[SceneCard]", context["latest"])
    context["remote_key"] = _view_key(
        "remote",
        *_strip_parts(context),
        tuple((card.scene.id, card.label) for card in cards),
        context["reel_count"],
        tuple(cast("list[tuple[int, str, int]]", context["session_recaps"])),
    )
    return context


def _with_notice(context: dict[str, object], notice: str) -> dict[str, object]:
    """A strip or Remote that carries a notice gets a key no poll can match: the next poll
    brings the plain fragment back (the notice goes away, as it did before the 204 rule)."""
    if notice:
        for name in ("now_key", "remote_key"):
            if name in context:
                context[name] = f"{context[name]}-notice"
    context["notice"] = notice
    return context


def _unchanged(vue: str, key: object) -> bool:
    return bool(vue) and vue == key


def _page(db: DbSession, **context: object) -> dict[str, object]:
    return {**now_context(db), "configured": scenes.is_configured(), **context}


# --- Scenes home (the places) and Archives (the generated scenes) ---------------------------------


def _places_context(db: DbSession, q: str, dans: str, haut: int) -> dict[str, object]:
    """Search results when something is typed, else the dropdown tree of places."""
    return {
        "q": q,
        "found": scenes.search_places(db, q) if q else None,
        "tree": None if q else scenes.place_tree(db, dans, top=bool(haut)),
    }


def _gallery_context(
    db: DbSession, lieu: str, etat: str, avant: int | None, jour: str
) -> dict[str, object]:
    place = db.scalar(select(Place).where(Place.key == lieu)) if lieu else None
    state = GALLERY_STATES.get(etat, "")
    rows = scenes.gallery(
        db,
        scenes.GALLERY_PAGE + 1,
        place_ids=scenes.descendant_ids(db, place) if place is not None else None,
        state=state,
        before_id=avant,
    )
    more = len(rows) > scenes.GALLERY_PAGE
    rows = rows[: scenes.GALLERY_PAGE]
    cards = _cards(db, rows)
    days: list[tuple[str, list[SceneCard]]] = []
    for card in cards:
        day = card.scene.created_at.astimezone(DISPLAY_TIMEZONE).strftime("%d/%m/%Y")
        if days and days[-1][0] == day:
            days[-1][1].append(card)
        else:
            days.append((day, [card]))
    return {
        "days": days,
        "previous_day": jour,
        "gallery_place": place,
        "gallery_state": etat if state else "",
        "gallery_more": rows[-1].id if more and rows else None,
        "last_day": days[-1][0] if days else "",
        "gallery_pending": any(card.status == "pending" for card in cards),
        "on_display": scenes.displayed(db),
    }


@dm_router.get("/scenes")
def scene_list(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    q: str = "",
    dans: str = "",
    haut: int = 0,
    lieu: str = "",
    etat: str = "",
) -> Response:
    if lieu or etat:
        # Links made before the gallery moved to the Archives page.
        query = urlencode({key: value for key, value in (("lieu", lieu), ("etat", etat)) if value})
        return RedirectResponse(f"{ARCHIVES}?{query}", status_code=303)
    q = q.strip()[:100]
    places = _places_context(db, q, dans[:100], haut)
    if is_htmx(request) and request.headers.get("hx-target") == PLACES_TARGET:
        return render(request, "scenes/_places.html", places)
    count, _ = scenes.storage(db)
    context = _page(
        db,
        recent=[(place, scenes.place_label(db, place)) for place in scenes.recent_places(db)],
        tonight=scenes.tonight(db),
        stored_count=count,
        **places,
    )
    return render(request, "scenes/list.html", context)


@dm_router.get("/scenes/archives")
def scene_archives(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    lieu: str = "",
    etat: str = "",
    avant: int | None = None,
    jour: str = "",
) -> Response:
    gallery = _gallery_context(db, lieu[:100], etat, avant, jour[:10])
    target = request.headers.get("hx-target") if is_htmx(request) else None
    if target == MORE_TARGET:
        return render(request, "scenes/_gallery_page.html", gallery)
    if target == GALLERY_TARGET:
        return render(request, "scenes/_gallery.html", gallery)
    count, size = scenes.storage(db)
    context = _page(
        db,
        tonight=scenes.tonight(db),
        stored_count=count,
        stored_size=size,
        cleanup=scenes.cleanup_preview(db),
        cleanup_days=scenes.CLEANUP_AFTER_DAYS,
        **gallery,
    )
    return render(request, "scenes/archives.html", context)


@dm_router.post("/scenes/nettoyage")
def scene_cleanup(request: Request, db: DbSession, dm: CurrentDm, quoi: Choice = "") -> Response:
    kind = {"echecs": "failed", "anciennes": "old"}.get(quoi)
    if kind is None:
        raise HTTPException(status_code=400)
    deleted = scenes.cleanup(db, kind)
    what = "failed scenes" if kind == "failed" else "old images"
    flash(request, f"Clean up done: {deleted} {what} deleted.", "success")
    return RedirectResponse(ARCHIVES, status_code=303)


# --- NPCs and monsters added to one scene (HTMX fragments of the form) ---------------------------


def _results(
    request: Request, kind: str, q: str, lieu: str, rows: list[scenes.ExtraRow]
) -> Response:
    """At most `SEARCH_LIMIT` rows; one more was asked for, to say « keep typing »."""
    context = {
        "kind": kind,
        "results": rows[: scenes.SEARCH_LIMIT],
        "more": len(rows) > scenes.SEARCH_LIMIT,
        "q": q.strip(),
        "lieu": lieu[:100],
    }
    return render(request, "scenes/_extra_results.html", context)


def _added(request: Request, db: DbSession, kind: str, row_id: int, lieu: str) -> Response:
    place = db.scalar(select(Place).where(Place.key == lieu[:100])) if lieu else None
    row = scenes.extra_row(db, SceneExtra(kind, row_id), place)
    if row is None:
        raise HTTPException(status_code=404)
    context = {"row": row, "added": True, "monster_max": scenes.MONSTER_MAX}
    return render(request, "scenes/_extra_row.html", context)


@dm_router.get("/scenes/ajout/pnj")
def scene_npc_search(
    request: Request, db: DbSession, dm: CurrentDm, q: str = "", lieu: str = ""
) -> Response:
    rows = scenes.search_npcs(db, q[:100], scenes.SEARCH_LIMIT + 1)
    return _results(request, "pnj", q, lieu, rows)


@dm_router.get("/scenes/ajout/pnj/{npc_id}")
def scene_npc_add(
    request: Request, db: DbSession, dm: CurrentDm, npc_id: int, lieu: str = ""
) -> Response:
    return _added(request, db, "npc", npc_id, lieu)


@dm_router.get("/scenes/ajout/monstre")
def scene_monster_search(
    request: Request, db: DbSession, dm: CurrentDm, q: str = "", lieu: str = ""
) -> Response:
    rows = scenes.search_monsters(db, q[:100], scenes.SEARCH_LIMIT + 1)
    return _results(request, "monstre", q, lieu, rows)


@dm_router.get("/scenes/ajout/monstre/{monster_id}")
def scene_monster_add(
    request: Request, db: DbSession, dm: CurrentDm, monster_id: int, lieu: str = ""
) -> Response:
    return _added(request, db, "monster", monster_id, lieu)


@dm_router.get("/scenes/couverture")
def scene_coverage(request: Request, db: DbSession, dm: CurrentDm, sous: str = "") -> Response:
    report = scenes.coverage(db, sous[:100])
    if report is None:
        raise HTTPException(status_code=404)
    return render(request, "scenes/coverage.html", _page(db, report=report))


# --- Form -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ControlView:
    field: str
    label: str
    choices: list[tuple[str, str]]
    value: str


def _controls(view: scenes.ScenePreview, options: SceneOptions) -> list[ControlView]:
    """The prompt controls that make sense for this place."""
    result: list[ControlView] = []
    for control in scenes.CONTROLS:
        choices = [(choice.key, choice.label) for choice in control.choices]
        if control.key == "view" and not (view.interior and view.exterior):
            continue
        if control.key == "weather" and not view.open_air:
            continue
        if control.key == "hour" and not view.open_air:
            choices = [pair for pair in choices if pair[0] not in scenes.SKY_HOURS]
        result.append(
            ControlView(
                CONTROL_FIELDS[control.key], control.label, choices, getattr(options, control.key)
            )
        )
    return result


@dataclass(frozen=True)
class FormValues:
    """What the scene form shows as filled in: remembered defaults, another scene, or a post."""

    ticked: set[int]
    states: dict[int, CharacterState]
    present: set[int]
    options: SceneOptions
    extras: list[SceneExtra]
    message: str = ""
    show_when_ready: bool = True
    show_title: bool = True
    caption: str = ""
    curtain: bool = False
    parent: SceneImage | None = None
    episode_scene: EpisodeScene | None = None


def _form_context(db: DbSession, place: Place, values: FormValues) -> dict[str, object]:
    view = scenes.preview(db, place)
    characters = scenes.candidate_characters(db)
    return _page(
        db,
        place=place,
        kind_label=KIND_LABELS.get(place.kind, place.kind),
        ancestors=scenes.ancestors_of(db, place),
        near=scenes.neighbours(db, place),
        characters=characters,
        ticked=values.ticked,
        states=values.states,
        state_choices=[(key, label) for key, (label, _) in scenes.CHARACTER_STATES.items()],
        occupants=scenes.occupants_of(db, place),
        present=values.present,
        held=scenes.held_items(db, characters),
        extras=scenes.extra_rows(db, values.extras, place),
        monster_max=scenes.MONSTER_MAX,
        view=view,
        occupant_info={o.id: o for o in view.occupants},
        has_visual=any((view.style, view.exterior, view.interior, view.atmosphere)),
        controls=_controls(view, values.options),
        show_characters=values.options.show_characters,
        message=values.message,
        show_when_ready=values.show_when_ready,
        show_title=values.show_title,
        caption=values.caption,
        curtain=values.curtain,
        parent=values.parent,
        episode_scene=values.episode_scene,
        earlier=_cards(db, scenes.place_scenes(db, place)),
        on_display=scenes.displayed(db),
    )


@dm_router.get("/scenes/nouvelle")
def scene_form(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    lieu: str = "",
    depuis: int | None = None,
    suite: int | None = None,
    episode: int | None = None,
) -> Response:
    if not lieu:
        return RedirectResponse("/mj/scenes", status_code=303)
    place = _place(db, lieu)
    if episode is not None:
        # « Generate picture » of an episode scene: the quote is the message, its people are
        # ticked or added. Nothing is generated until the DM presses Generate.
        moment = db.get(EpisodeScene, episode)
        if moment is None:
            raise HTTPException(status_code=404)
        prefill = episode_service.form_prefill(db, moment, place)
        values = FormValues(
            ticked=prefill.character_ids,
            states={},
            present={o.id for o in scenes.occupants_of(db, place) if o.present},
            options=SceneOptions.parse(None),
            extras=prefill.extras,
            message=prefill.message,
            show_when_ready=scenes.remembered(db).show_when_ready,
            caption=prefill.caption,
            episode_scene=moment,
        )
        return render(request, "scenes/form.html", _form_context(db, place, values))
    characters = scenes.candidate_characters(db)
    occupants = scenes.occupants_of(db, place)

    source = db.get(SceneImage, depuis) if depuis is not None else None
    parent = db.get(SceneImage, suite) if suite is not None else None
    if parent is not None and (parent.status != "done" or parent.place_id != place.id):
        parent = None
    base = source or parent
    memory = scenes.remembered(db)
    if base is not None:
        ticked = set(scenes._ids(base.characters))
        states = scenes.states_of(base)
    else:
        states = {}
        if memory.character_ids is None:
            ticked = {character.id for character in characters}
        else:
            ticked = {
                character.id
                for character in characters
                if character.id in memory.character_ids
                or (memory.since is not None and character.created_at > memory.since)
            }
    same_place = base is not None and base.place_id == place.id
    present = (
        set(scenes._ids(base.occupants))
        if base is not None and same_place
        else {occupant.id for occupant in occupants if occupant.present}
    )
    values = FormValues(
        ticked=ticked,
        states=states,
        present=present,
        options=SceneOptions.parse(base.options if base is not None else None),
        extras=scenes.extras_of(base) if base is not None else [],
        message=source.message if source is not None else "",
        show_when_ready=base.show_when_ready if base is not None else memory.show_when_ready,
        show_title=base.show_title if base is not None else True,
        caption=source.caption if source is not None else "",
        parent=parent,
    )
    return render(request, "scenes/form.html", _form_context(db, place, values))


def _states(etat: list[str] | None, ids: list[str] | None, notes: list[str] | None) -> dict:
    """« Right now » per character: ticks sent as `<id>:<key>`, notes as parallel lists."""
    keys: dict[int, list[str]] = {}
    for value in etat or []:
        character, _, key = value.partition(":")
        if character.isdigit():
            keys.setdefault(int(character), []).append(key)
    texts = {
        int(character): note
        for character, note in zip(ids or [], notes or [], strict=False)
        if character.isdigit()
    }
    result: dict[int, CharacterState] = {}
    for character in set(keys) | set(texts):
        state = CharacterState.parse(keys.get(character, []), texts.get(character, ""))
        if not state.empty:
            result[character] = state
    return result


def _extras(
    pnj: list[str] | None,
    pnj_id: list[str] | None,
    pnj_note: list[str] | None,
    monstre: list[str] | None,
    monstre_id: list[str] | None,
    monstre_nombre: list[str] | None,
    monstre_note: list[str] | None,
) -> list[SceneExtra]:
    """Added NPCs and monsters: the ticked ids, with the note and count of their row."""
    npc_notes = dict(zip(pnj_id or [], pnj_note or [], strict=False))
    counts = dict(zip(monstre_id or [], monstre_nombre or [], strict=False))
    notes = dict(zip(monstre_id or [], monstre_note or [], strict=False))
    found = [
        SceneExtra.parse("npc", value, 1, npc_notes.get(value, ""))
        for value in dict.fromkeys(pnj or [])
    ]
    found.extend(
        SceneExtra.parse("monster", value, counts.get(value, 1), notes.get(value, ""))
        for value in dict.fromkeys(monstre or [])
    )
    return [extra for extra in found if extra is not None]


@dm_router.post("/scenes")
def scene_create(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    background: BackgroundTasks,
    lieu: Annotated[str, Form(max_length=100)],
    message: Message = "",
    personnage: Annotated[list[int] | None, Form()] = None,
    occupant: Annotated[list[int] | None, Form()] = None,
    vue: Choice = "",
    distance: Choice = "",
    angle: Choice = "",
    ambiance: Choice = "",
    lumiere: Choice = "",
    heure: Choice = "",
    meteo: Choice = "",
    montrer: Flags = None,
    etat: Flags = None,
    note_id: Flags = None,
    note: Annotated[list[str] | None, Form()] = None,
    quand_pret: Flags = None,
    rideau: Flags = None,
    titre: Flags = None,
    legende: Annotated[str, Form(max_length=200)] = "",
    suite: Annotated[str, Form(max_length=12)] = "",
    episode_scene: Annotated[str, Form(max_length=12)] = "",
    pnj: Flags = None,
    pnj_id: Flags = None,
    pnj_note: Flags = None,
    monstre: Flags = None,
    monstre_id: Flags = None,
    monstre_nombre: Flags = None,
    monstre_note: Flags = None,
) -> Response:
    place = _place(db, lieu)
    moment = db.get(EpisodeScene, int(episode_scene)) if episode_scene.isdigit() else None
    options = SceneOptions.parse(
        {
            "view": vue,
            "distance": distance,
            "angle": angle,
            "mood": ambiance,
            "light": lumiere,
            "hour": heure,
            "weather": meteo,
            "show_characters": _last(montrer, True),
        }
    )
    order = SceneRequest(
        place=place,
        message=message,
        character_ids=personnage or [],
        occupant_ids=occupant or [],
        options=options,
        states=_states(etat, note_id, note),
        show_when_ready=_last(quand_pret, False),
        show_title=_last(titre, True),
        caption=legende,
        parent=db.get(SceneImage, int(suite)) if suite.isdigit() else None,
        curtain=_last(rideau, False),
        extras=_extras(pnj, pnj_id, pnj_note, monstre, monstre_id, monstre_nombre, monstre_note),
    )
    try:
        scene, created = scenes.submit(db, order)
    except SceneGenerationError as exc:
        # Nothing typed is lost: the same form comes back filled in, with the reason.
        db.rollback()
        values = FormValues(
            ticked=set(order.character_ids),
            states=dict(order.states),
            present=set(order.occupant_ids),
            options=options,
            extras=list(order.extras),
            message=message,
            show_when_ready=order.show_when_ready,
            show_title=order.show_title,
            caption=legende,
            curtain=order.curtain,
            parent=order.parent if exc.code != "parent_missing" else None,
            episode_scene=moment,
        )
        context = {**_form_context(db, place, values), "form_error": exc.message}
        return render(request, "scenes/form.html", context, status_code=400)
    if created:
        background.add_task(run_scene_job, scene.id)
    if moment is not None:
        # The new picture (or the identical one asked a moment ago) becomes that scene's.
        episode_service.link_image(db, moment, scene)
        return RedirectResponse(episode_service.scene_url(moment), status_code=303)
    return RedirectResponse(f"/mj/scenes/{scene.id}", status_code=303)


# --- Scene page -------------------------------------------------------------------------------


def _scene_context(db: DbSession, scene: SceneImage) -> dict[str, object]:
    status = scenes.effective_status(scene)
    place = db.get(Place, scene.place_id) if scene.place_id is not None else None
    visual = db.get(PlaceVisual, scene.place_id) if scene.place_id is not None else None
    idle = scenes.idle_image(db)
    parent = db.get(SceneImage, scene.parent_id) if scene.parent_id is not None else None
    states = scenes.states_of(scene)
    people = []
    for row in scene.characters or []:
        if isinstance(row, dict) and row.get("name"):
            state = states.get(row.get("id"))
            extra = state.phrase().removeprefix("Right now: ").rstrip(".") if state else ""
            people.append(f"{row['name']} ({extra})" if extra else row["name"])
    return _page(
        db,
        scene=scene,
        status=status,
        error=scene.error or (STALE_MESSAGE if status == "failed" else ""),
        place=place,
        label=scenes.scene_label(db, scene),
        near=scenes.neighbours(db, place) if place is not None else None,
        is_pinned=visual is not None and visual.reference_image_id == scene.id,
        is_idle=idle is not None and idle.id == scene.id,
        parent=parent,
        people=people,
        extras=scenes.extra_labels(scene),
        choices=SceneOptions.parse(scene.options).labels(),
        title_lines=scenes.title_of(db, scene),
    )


@dm_router.get("/scenes/{scene_id}")
def scene_page(request: Request, db: DbSession, dm: CurrentDm, scene_id: int) -> Response:
    scene = _scene(db, scene_id)
    target = request.headers.get("hx-target") if is_htmx(request) else None
    if target == PENDING_TARGET:
        # The small « Generating » box polls alone: 204 while the image is on its way (the
        # folds, the caption field and the scroll are left alone), then the whole scene view
        # once, in place of `#scene-view`, when the image is done or has failed.
        if scenes.effective_status(scene) == "pending":
            return Response(status_code=204)
        return render(
            request,
            "scenes/_scene.html",
            _scene_context(db, scene),
            headers={"HX-Retarget": f"#{SCENE_TARGET}", "HX-Reswap": "outerHTML"},
        )
    context = _scene_context(db, scene)
    if target == SCENE_TARGET:
        return render(request, "scenes/_scene.html", context)
    return render(request, "scenes/scene.html", context)


@dm_router.get("/scenes/{scene_id}/carte")
def scene_card_poll(
    request: Request, db: DbSession, dm: CurrentDm, scene_id: int, retour: str = ""
) -> Response:
    """Poll of one archive card that is generating: 204 while pending, then the card once."""
    scene = _scene(db, scene_id)
    if scenes.effective_status(scene) == "pending":
        return Response(status_code=204)
    back = retour[:300] if retour.startswith(ARCHIVES) and "//" not in retour else ARCHIVES
    shown = scenes.displayed(db)
    context = {"card": _cards(db, [scene])[0], "retour": back, "on_display": shown}
    return render(request, "scenes/_card.html", context)


@dm_router.post("/scenes/{scene_id}/regenerer")
def scene_regenerate(
    request: Request, db: DbSession, dm: CurrentDm, background: BackgroundTasks, scene_id: int
) -> Response:
    scene = _scene(db, scene_id)
    try:
        fresh, created = scenes.submit(db, scenes.request_from_scene(db, scene))
    except SceneGenerationError as exc:
        db.rollback()
        flash(request, exc.message, "error")
        return RedirectResponse(f"/mj/scenes/{scene.id}", status_code=303)
    if created:
        background.add_task(run_scene_job, fresh.id)
    return RedirectResponse(f"/mj/scenes/{fresh.id}", status_code=303)


def _display_answer(
    request: Request, db: DbSession, message: str, level: str, retour: str, default: str
) -> Response:
    """After a Display action: the strip or the Remote for HTMX, else flash and go back."""
    target = request.headers.get("hx-target") if is_htmx(request) else None
    if target in (NOW_TARGET, REMOTE_TARGET):
        remote = target == REMOTE_TARGET
        context = _remote_context(db) if remote else now_context(db)
        _with_notice(context, message if level == "error" else "")
        return render(request, "scenes/_remote.html" if remote else "scenes/_now.html", context)
    if message:
        flash(request, message, level)
    return RedirectResponse(_back(retour, default), status_code=303)


def _act(
    request: Request,
    db: DbSession,
    scene_id: int,
    action: str,
    done: str,
    retour: str = "",
    **arguments: object,
) -> Response:
    scene = _scene(db, scene_id)
    message, level = done, "success"
    try:
        getattr(scenes, action)(db, scene, **arguments)
    except SceneGenerationError as exc:
        db.rollback()
        message, level = exc.message, "error"
    return _display_answer(request, db, message, level, retour, f"/mj/scenes/{scene_id}")


@dm_router.post("/scenes/{scene_id}/afficher")
def scene_show(
    request: Request, db: DbSession, dm: CurrentDm, scene_id: int, retour: Retour = ""
) -> Response:
    return _act(request, db, scene_id, "set_display", "Sent to the Display.", retour)


@dm_router.post("/scenes/{scene_id}/epingler")
def scene_pin(request: Request, db: DbSession, dm: CurrentDm, scene_id: int) -> Response:
    return _act(request, db, scene_id, "pin_as_place_look", "Pinned as this place's look.")


@dm_router.post("/scenes/{scene_id}/desepingler")
def scene_unpin(request: Request, db: DbSession, dm: CurrentDm, scene_id: int) -> Response:
    return _act(request, db, scene_id, "unpin", "No longer this place's look.")


@dm_router.post("/scenes/{scene_id}/fond")
def scene_idle(request: Request, db: DbSession, dm: CurrentDm, scene_id: int) -> Response:
    return _act(request, db, scene_id, "set_idle", "Now the idle background of the Display.")


@dm_router.post("/scenes/{scene_id}/fond-retirer")
def scene_idle_clear(request: Request, db: DbSession, dm: CurrentDm, scene_id: int) -> Response:
    return _act(request, db, scene_id, "clear_idle", "No longer the idle background.")


@dm_router.post("/scenes/{scene_id}/etoile")
def scene_star(
    request: Request, db: DbSession, dm: CurrentDm, scene_id: int, valeur: Choice = "1"
) -> Response:
    on = valeur == "1"
    done = "Starred for the idle rotation." if on else "Removed from the idle rotation."
    return _act(request, db, scene_id, "set_star", done, on=on)


@dm_router.post("/scenes/{scene_id}/titre")
def scene_title(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    scene_id: int,
    titre: Flags = None,
    legende: Annotated[str, Form(max_length=200)] = "",
) -> Response:
    return _act(
        request,
        db,
        scene_id,
        "set_title",
        "Title card saved.",
        show=_last(titre, False),
        caption=legende,
    )


@dm_router.post("/scenes/{scene_id}/supprimer")
def scene_delete(request: Request, db: DbSession, dm: CurrentDm, scene_id: int) -> Response:
    scene = _scene(db, scene_id)
    scenes.delete_scene(db, scene)
    flash(request, "Scene deleted.", "success")
    return RedirectResponse(ARCHIVES, status_code=303)


def _image_response(
    request: Request, db: DbSession, scene_id: int, variant: str, *, download: bool = False
) -> Response:
    scene = _scene(db, scene_id)
    if scenes.effective_status(scene) != "done":
        raise HTTPException(status_code=404)
    data = scene.thumbnail if variant == "thumb" else scene.image
    if not data:
        raise HTTPException(status_code=404)
    digest = hashlib.sha256(data).hexdigest()[:20]
    etag = f'"scene-{scene.id}-{variant}-{digest}"'
    headers = {"ETag": etag, "Cache-Control": IMAGE_CACHE, "X-Content-Type-Options": "nosniff"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="scene-{scene.id}.webp"'
    candidates = {
        item.strip().removeprefix("W/")
        for item in request.headers.get("if-none-match", "").split(",")
    }
    if etag in candidates or "*" in candidates:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="image/webp", headers=headers)


@dm_router.get("/scenes/{scene_id}/image")
def scene_image(
    request: Request, db: DbSession, dm: CurrentDm, scene_id: int, telecharger: int = 0
) -> Response:
    return _image_response(request, db, scene_id, "full", download=bool(telecharger))


@dm_router.get("/scenes/{scene_id}/vignette")
def scene_thumbnail(request: Request, db: DbSession, dm: CurrentDm, scene_id: int) -> Response:
    return _image_response(request, db, scene_id, "thumb")


# --- Display, strip and Remote ------------------------------------------------------------------


def _display_headers(state: scenes.DisplayState) -> dict[str, str]:
    return {
        "X-Display-Key": state.key,
        "X-Display-Curtain": "1" if state.curtain else "0",
        "X-Display-Filter": state.filter,
        "X-Display-Focus": state.focus_text,
        "X-Display-Entrance": state.entrance,
        # « <session number>:<screen, 1-based> » while a Session Recap plays, else empty: the
        # DM's recap presentation follows the TV with it.
        "X-Display-Recap": f"{state.recap.number}:{state.recap.position}" if state.recap else "",
    }


@dm_router.get("/display")
def display_page(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    state = scenes.display_state(db)
    return render(request, "scenes/display.html", {"state": state, "zoom": scenes.SPOTLIGHT_ZOOM})


@dm_router.get("/display/etat")
def display_state(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    state = scenes.display_state(db)
    return render(
        request, "scenes/_display_stage.html", {"state": state}, headers=_display_headers(state)
    )


@dm_router.get("/display/maintenant")
def display_now(request: Request, db: DbSession, dm: CurrentDm, vue: str = "") -> Response:
    """The strip's poll: 204 (nothing swapped) while what it shows is unchanged."""
    context = now_context(db)
    if _unchanged(vue, context["now_key"]):
        return Response(status_code=204)
    return render(request, "scenes/_now.html", context)


@dm_router.get("/display/telecommande")
def display_remote(request: Request, db: DbSession, dm: CurrentDm, vue: str = "") -> Response:
    context = _remote_context(db)
    if is_htmx(request) and request.headers.get("hx-target") == REMOTE_TARGET:
        if _unchanged(vue, context["remote_key"]):
            return Response(status_code=204)
        return render(request, "scenes/_remote.html", context)
    return render(request, "scenes/remote.html", context)


def _display_action(
    request: Request, db: DbSession, retour: str, done: str, action: str, *arguments: object
) -> Response:
    message, level = done, "success"
    try:
        getattr(scenes, action)(db, *arguments)
    except SceneGenerationError as exc:
        db.rollback()
        message, level = exc.message, "error"
    return _display_answer(request, db, message, level, retour, "/mj/display/telecommande")


@dm_router.post("/display/vider")
def display_clear(request: Request, db: DbSession, dm: CurrentDm, retour: Retour = "") -> Response:
    scenes.clear_display(db)
    return _display_answer(request, db, "The Display is empty.", "success", retour, "/mj/scenes")


@dm_router.post("/display/rideau")
def display_curtain(
    request: Request, db: DbSession, dm: CurrentDm, valeur: Choice = "1", retour: Retour = ""
) -> Response:
    on = valeur == "1"
    done = "Curtain lowered." if on else "Curtain lifted."
    return _display_action(request, db, retour, done, "set_curtain", on)


@dm_router.post("/display/entree")
def display_entrance(
    request: Request, db: DbSession, dm: CurrentDm, valeur: Choice = "", retour: Retour = ""
) -> Response:
    if valeur not in DISPLAY_ENTRANCES:
        raise HTTPException(status_code=400)
    done = f"Next entrance: {ENTRANCE_LABELS[valeur]}."
    return _display_action(request, db, retour, done, "set_entrance", valeur)


@dm_router.post("/display/filtre")
def display_filter(
    request: Request, db: DbSession, dm: CurrentDm, valeur: Choice = "", retour: Retour = ""
) -> Response:
    if valeur not in DISPLAY_FILTERS:
        raise HTTPException(status_code=400)
    done = f"Filter: {FILTER_LABELS[valeur]}."
    return _display_action(request, db, retour, done, "set_filter", valeur)


@dm_router.post("/display/zoom")
def display_zoom(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    x: Annotated[int, Form(ge=0, le=100)] = 50,
    y: Annotated[int, Form(ge=0, le=100)] = 50,
    retour: Retour = "",
) -> Response:
    return _display_action(request, db, retour, "Spotlight set.", "set_focus", x, y)


@dm_router.post("/display/zoom/retirer")
def display_zoom_clear(
    request: Request, db: DbSession, dm: CurrentDm, retour: Retour = ""
) -> Response:
    return _display_action(request, db, retour, "Pulled back.", "clear_focus")


@dm_router.post("/display/precedent")
def display_previous(
    request: Request, db: DbSession, dm: CurrentDm, retour: Retour = ""
) -> Response:
    return _display_action(request, db, retour, "Previous image shown.", "step_display", -1)


@dm_router.post("/display/suivant")
def display_next(request: Request, db: DbSession, dm: CurrentDm, retour: Retour = "") -> Response:
    return _display_action(request, db, retour, "Next image shown.", "step_display", 1)


@dm_router.post("/display/parcours")
def display_reel(
    request: Request, db: DbSession, dm: CurrentDm, valeur: Choice = "1", retour: Retour = ""
) -> Response:
    on = valeur == "1"
    done = "Playing tonight's journey." if on else "Journey stopped."
    return _display_action(request, db, retour, done, "set_reel", on)


# --- A Session Recap played on the Display -------------------------------------------------------

RECAP_SYNC_HEADER = "x-recap-sync"


def _recap_answer(
    request: Request, db: DbSession, message: str, level: str, retour: str
) -> Response:
    """The DM's recap presentation posts in the background (header `X-Recap-Sync: 1`): 204 with
    the new position; otherwise the strip, the Remote or flash + 303 like every Display button."""
    if request.headers.get(RECAP_SYNC_HEADER) == "1":
        state = scenes.display_state(db)
        status = 204 if level == "success" else 409
        return Response(status_code=status, headers=_display_headers(state))
    return _display_answer(request, db, message, level, retour, "/mj/display/telecommande")


@dm_router.post("/display/recap")
def display_recap(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    numero: Annotated[int, Form(ge=1, le=9999)],
    ecran: Annotated[int, Form(ge=1, le=10000)] = 1,
    retour: Retour = "",
) -> Response:
    """Play the Session Recap `numero` on the Display at screen `ecran` (1-based), or jump there."""
    recap = recaps.get_recap(db, numero)
    if recap is None:
        raise HTTPException(status_code=404)
    index = scenes.show_recap(db, recap, ecran - 1)
    message = f"On the Display: Session {recap.number}, screen {index + 1}."
    return _recap_answer(request, db, message, "success", retour)


def _recap_step(request: Request, db: DbSession, retour: str, delta: int) -> Response:
    message, level = "", "success"
    try:
        scenes.step_recap(db, delta)
    except SceneGenerationError as exc:
        db.rollback()
        message, level = exc.message, "error"
    return _recap_answer(request, db, message, level, retour)


@dm_router.post("/display/recap/suivant")
def display_recap_next(
    request: Request, db: DbSession, dm: CurrentDm, retour: Retour = ""
) -> Response:
    return _recap_step(request, db, retour, 1)


@dm_router.post("/display/recap/precedent")
def display_recap_back(
    request: Request, db: DbSession, dm: CurrentDm, retour: Retour = ""
) -> Response:
    return _recap_step(request, db, retour, -1)


@dm_router.post("/display/recap/arreter")
def display_recap_stop(
    request: Request, db: DbSession, dm: CurrentDm, retour: Retour = ""
) -> Response:
    scenes.stop_recap(db)
    return _recap_answer(request, db, "Session Recap stopped on the Display.", "success", retour)


# --- A place's Display text played on the Display -------------------------------------------------


@dm_router.post("/display/lieu")
def display_place(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    cle: Annotated[str, Form(max_length=80)],
    retour: Retour = "",
) -> Response:
    """Show the Display text of the place `cle` on the TV (unknown key = 404)."""
    place = _place(db, cle)
    message, level = f"On the Display: {place.name}.", "success"
    try:
        scenes.show_place(db, place)
    except SceneGenerationError as exc:
        db.rollback()
        message, level = exc.message, "error"
    return _display_answer(request, db, message, level, retour, f"/mj/lieux/{place.key}")


@dm_router.post("/display/lieu/arreter")
def display_place_stop(
    request: Request, db: DbSession, dm: CurrentDm, retour: Retour = ""
) -> Response:
    scenes.stop_place(db)
    return _display_answer(
        request, db, "Place text removed from the Display.", "success", retour, "/mj/scenes"
    )
