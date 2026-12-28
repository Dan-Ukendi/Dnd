"""The DM « Here » page (`/mj/ici`): everything the DM may need at the party's present place.

A read-only view. Never reads `gm_notes`, `Place.description` nor `Npc.description`: the page
shows names, titles, spots and activities, shops, pictures, maps and encounters.
"""

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleMap,
    Encounter,
    Episode,
    Journey,
    Npc,
    Place,
    SceneImage,
)
from app.services import shops
from app.services.battle import battle_maps
from app.services.battle.battle_maps import StockMap
from app.services.here import present, threads
from app.services.here.present import Moment
from app.services.maps import place_maps
from app.services.scenes import scene_images

ENCOUNTERS_LIMIT = 5


@dataclass(frozen=True)
class PersonRow:
    name: str
    href: str  # `/mj/pnj/<key>`, '' for an occupant with no NPC
    detail: str  # « by the bar · polishing glasses » or the NPC's title
    present: bool  # False: usually here, not here right now (greyed)


@dataclass(frozen=True)
class SceneRow:
    """One finished picture of the place (the shape `scenes/_macros.html::place_strip` reads)."""

    scene: SceneImage
    label: str
    pinned: bool


@dataclass(frozen=True)
class HerePage:
    moment: Moment
    since: datetime | None
    episode: int | None
    proposed_episode: int  # the newest episode number + 1
    can_undo: bool
    place: Place | None
    label: str  # « Place · Parent »
    path: list[Place]  # ancestors, the top first
    neighbours: scene_images.Neighbours | None
    occupants: list[PersonRow]
    residents: list[PersonRow]
    shops: shops.PlaceShops | None
    has_display_text: bool
    playing: bool  # the place's Display text is on the TV now
    scenes: list[SceneRow]
    battle_maps: list[BattleMap]
    nearby_maps: list[StockMap]
    encounters: list[Encounter]
    city_map_href: str
    journey: Journey | None = None  # the journey whose days the clock follows (Travel)
    # Stage 3: the places the party stood in (newest first), the player switch and what the
    # players see now (None while the switch is off).
    footprints: list["FootprintRow"] = field(default_factory=list)
    show_players: bool = False
    player_line: present.PlayerLine | None = None
    # Stage 4: the steps that came due (first on the page) and the threads tied to the place or
    # an ancestor (last).
    came_due: list[threads.DueStep] = field(default_factory=list)
    threads_here: list[threads.ThreadView] = field(default_factory=list)


@dataclass(frozen=True)
class FootprintRow:
    """One footprint on the Here page: « Day 14 · Dusk · Episode 2 · Place »."""

    moment: str  # « Day 14 · Dusk »
    episode: int | None
    name: str
    href: str | None  # the DM place page; None when the place was deleted
    source: str  # « moved here », « shown on the Display »…


def _ancestors(db: Session, place: Place) -> list[Place]:
    chain: list[Place] = []
    seen = {place.id}
    current = db.get(Place, place.parent_id) if place.parent_id is not None else None
    while current is not None and current.id not in seen:
        seen.add(current.id)
        chain.append(current)
        current = db.get(Place, current.parent_id) if current.parent_id is not None else None
    chain.reverse()
    return chain


def _occupants(db: Session, place: Place) -> list[PersonRow]:
    rows = []
    for occupant in scene_images.occupants_of(db, place):
        npc = occupant.npc
        name = occupant.label or (npc.name if npc is not None else "")
        if npc is not None and occupant.label and npc.name not in occupant.label:
            name = f"{npc.name} ({occupant.label})"
        detail = " · ".join(part for part in (occupant.spot, occupant.activity) if part.strip())
        href = f"/mj/pnj/{npc.key}" if npc is not None else ""
        rows.append(PersonRow(name or "Someone", href, detail, occupant.present))
    return rows


def _residents(db: Session, place: Place, listed: set[int]) -> list[PersonRow]:
    npcs = db.scalars(select(Npc).where(Npc.place_id == place.id).order_by(Npc.position, Npc.name))
    return [
        PersonRow(npc.name, f"/mj/pnj/{npc.key}", npc.title, True)
        for npc in npcs
        if npc.id not in listed
    ]


def prepared_encounters(db: Session, limit: int = ENCOUNTERS_LIMIT) -> list[Encounter]:
    """Encounters no battle owns, newest first (encounters have no place yet: any place)."""
    owned = select(Battle.encounter_id).where(Battle.encounter_id.is_not(None))
    return list(
        db.scalars(
            select(Encounter)
            .where(Encounter.id.not_in(owned))
            .order_by(Encounter.created_at.desc(), Encounter.id.desc())
            .limit(limit)
        )
    )


def _scenes(db: Session, place: Place) -> list[SceneRow]:
    roles = scene_images.roles(db)
    return [
        SceneRow(scene, scene_images.scene_label(db, scene), scene.id in roles.pinned)
        for scene in scene_images.place_scenes(db, place)
    ]


FOOTPRINTS_LIMIT = 20
FOOTPRINT_SOURCES_LABELS = {
    "move": "moved here",
    "display": "shown on the Display",
    "scene": "scene sent to the Display",
    "battle": "battle started",
    "journey": "journey arrived",
}


def footprint_rows(db: Session, limit: int = FOOTPRINTS_LIMIT) -> list[FootprintRow]:
    """The last footprints, newest first (DM only)."""
    rows = present.footprints(db, limit)
    ids = {row.place_id for row in rows if row.place_id is not None}
    keys = (
        {pid: key for pid, key in db.execute(select(Place.id, Place.key).where(Place.id.in_(ids)))}
        if ids
        else {}
    )
    return [
        FootprintRow(
            moment=present.Moment(row.day, row.part).label,
            episode=row.episode,
            name=row.place_name,
            href=f"/mj/lieux/{keys[row.place_id]}" if row.place_id in keys else None,
            source=FOOTPRINT_SOURCES_LABELS.get(row.source, ""),
        )
        for row in rows
    ]


def build(db: Session) -> HerePage:
    row = present.read(db)
    place = db.get(Place, row.place_id) if row.place_id is not None else None
    newest = db.scalar(select(func.max(Episode.number)))
    moment = present.moment_of(row)
    common = {
        "moment": moment,
        "came_due": threads.came_due(db, moment),
        "threads_here": [
            threads.view(thread, moment) for thread in threads.threads_here(db, place)
        ],
        "since": row.place_set_at if place is not None else None,
        "episode": row.episode,
        "proposed_episode": (newest or 0) + 1,
        "can_undo": bool(present.footprints(db, 1)),
        "encounters": prepared_encounters(db),
        "journey": present.followed_journey(db),
        "footprints": footprint_rows(db),
        "show_players": bool(row.show_players),
        "player_line": present.player_line(db),
    }
    if place is None:
        return HerePage(
            place=None,
            label="",
            path=[],
            neighbours=None,
            occupants=[],
            residents=[],
            shops=None,
            has_display_text=False,
            playing=False,
            scenes=[],
            battle_maps=[],
            nearby_maps=[],
            city_map_href="",
            **common,  # type: ignore[arg-type]
        )
    occupants = scene_images.occupants_of(db, place)
    listed = {occupant.npc_id for occupant in occupants if occupant.npc_id is not None}
    playing = scene_images.playing_place(db)
    return HerePage(
        place=place,
        label=scene_images.place_label(db, place),
        path=_ancestors(db, place),
        neighbours=scene_images.neighbours(db, place),
        occupants=_occupants(db, place),
        residents=_residents(db, place, listed),
        shops=shops.place_shops(db, place.id),
        has_display_text=bool(place.display_text.strip()),
        playing=playing is not None and playing.id == place.id,
        scenes=_scenes(db, place),
        battle_maps=battle_maps.place_maps(db, place),
        nearby_maps=battle_maps.nearby_maps(db, place),
        city_map_href=place_maps.dm_map_href(db, place),
        **common,  # type: ignore[arg-type]
    )


@dataclass(frozen=True)
class HereSummary:
    """The dashboard's Here block: the place and the moment, nothing else."""

    place: Place | None
    label: str
    moment: Moment
    since: datetime | None
    episode: int | None
    came_due: int = 0  # how many thread steps came due (stage 4)


def summary(db: Session) -> HereSummary:
    row = present.read(db)
    place = db.get(Place, row.place_id) if row.place_id is not None else None
    return HereSummary(
        place,
        scene_images.place_label(db, place) if place is not None else "",
        present.moment_of(row),
        row.place_set_at if place is not None else None,
        row.episode,
        threads.came_due_count(db),
    )
