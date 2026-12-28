"""The party's present (DM only): where it is, the campaign moment, the episode in play.

ONE owner of « where the party is »: `campaign_present.place_id` (read with `place_id_of`). The
scene pages (tree mark, search ranking, « Current place » chip) and the Here page read it; the
present never follows a scene image by itself. Every move writes one `PartyFootprint`.

Time is counted in parts of the day, never minutes: a moment is a campaign day (« Day 14 ») and
one of `DAY_PARTS`; `tick = (day - 1) * 7 + index(part)` orders two moments.

Actions never move the party by themselves: showing a place or a scene on the Display, starting a
battle on a map tied to a place or arriving at a place in Travel store a SUGGESTION (`suggest`)
that the DM confirms or dismisses on the « We Are Here / Not Now » bar (`answer_suggestion`).
While a journey is linked (`campaign_present.journey_id`), Travel drives the clock: it is set
ABSOLUTELY from the journey after every travel action, undo included (`follow_journey`).
"""

import hashlib
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import (
    DAY_PARTS,
    FOOTPRINT_SOURCES,
    SUGGESTION_SOURCES,
    CampaignPresent,
    Journey,
    JourneyStep,
    PartyFootprint,
    Place,
    utcnow,
)

PART_LABELS = {part: part.capitalize() for part in DAY_PARTS}  # « Dusk »
ADVANCES = ("part", "day", "dawn")  # Next Part, Next Day, Long Rest: Next Dawn
MAX_DAY = 100_000
MAX_EPISODE = 10_000
# Why the bar proposes a move: « The party at X? (shown on the Display) ».
SUGGESTION_LABELS = {
    "display": "shown on the Display",
    "scene": "scene sent to the Display",
    "battle": "battle started",
    "journey": "journey arrived",
}
# The journey's march hour (hours since setting off) -> part of the day: 0-3 morning, up to 5
# midday, later afternoon.
MORNING_MARCH_HOURS = 3
MIDDAY_MARCH_HOURS = 5


class HereError(Exception):
    """A refused change of the present; `code` is mapped to an English message by the route."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Moment:
    day: int
    part: str

    @property
    def tick(self) -> int:
        return (self.day - 1) * len(DAY_PARTS) + DAY_PARTS.index(self.part)

    @property
    def part_label(self) -> str:
        return PART_LABELS[self.part]

    @property
    def label(self) -> str:
        return f"Day {self.day} · {self.part_label}"

    def next_part(self) -> "Moment":
        """The next part of the day; after the night comes the next day's dawn."""
        index = DAY_PARTS.index(self.part)
        if index + 1 < len(DAY_PARTS):
            return Moment(self.day, DAY_PARTS[index + 1])
        return Moment(self.day + 1, DAY_PARTS[0])

    def next_dawn(self) -> "Moment":
        """A Long Rest: always the dawn of the next day."""
        return Moment(self.day + 1, DAY_PARTS[0])

    def plus_days(self, count: int) -> "Moment":
        return Moment(self.day + count, self.part)


def get(db: Session) -> CampaignPresent:
    """The single row, for a WRITE path. The migration creates it; when it is missing (the tests
    TRUNCATE it) it is inserted and committed at once, `ON CONFLICT DO NOTHING`: an uncommitted
    insert would make any other session that needs the row wait for this one. Pages read with
    `read` (a commit during a GET would expire the request's objects)."""
    row = db.get(CampaignPresent, 1)
    if row is None:
        db.execute(
            insert(CampaignPresent)
            .values(id=1, day=1, part=DAY_PARTS[1])
            .on_conflict_do_nothing(index_elements=["id"])
        )
        db.commit()
        row = db.get(CampaignPresent, 1)
        assert row is not None
    return row


def read(db: Session) -> CampaignPresent:
    """The row for a page (GET): never written, never committed. When it is missing, an unsaved
    default (Day 1, morning, nowhere) that is NOT added to the session."""
    row = db.get(CampaignPresent, 1)
    return row if row is not None else CampaignPresent(id=1, day=1, part=DAY_PARTS[1])


def place_id_of(db: Session) -> int | None:
    """Where the party is (None: nowhere set yet). Reads only, never creates the row."""
    return db.scalar(select(CampaignPresent.place_id).where(CampaignPresent.id == 1))


def place_of(db: Session) -> Place | None:
    place_id = place_id_of(db)
    return db.get(Place, place_id) if place_id is not None else None


def moment_of(row: CampaignPresent) -> Moment:
    return Moment(row.day, row.part)


def move_to(db: Session, place: Place, source: str = "move") -> bool:
    """Put the party at `place` and write ONE footprint. False (nothing written) when the party
    is already there."""
    if source not in FOOTPRINT_SOURCES:
        raise HereError("bad_source")
    row = get(db)
    cleared = row.suggested_place_id == place.id
    if cleared:
        _clear_suggestion(row)  # the move answers the suggestion of that place
    if row.place_id == place.id:
        if cleared:
            db.commit()
        return False
    now = utcnow()
    row.place_id = place.id
    row.place_set_at = now
    db.add(
        PartyFootprint(
            place_id=place.id,
            place_name=place.name[:200],
            day=row.day,
            part=row.part,
            episode=row.episode,
            source=source,
            arrived_at=now,
        )
    )
    db.commit()
    return True


def _newest_footprints(db: Session, limit: int) -> list[PartyFootprint]:
    return list(
        db.scalars(
            select(PartyFootprint)
            .order_by(PartyFootprint.arrived_at.desc(), PartyFootprint.id.desc())
            .limit(limit)
        )
    )


def footprints(db: Session, limit: int = 20) -> list[PartyFootprint]:
    """The places the party stood in, newest first."""
    return _newest_footprints(db, limit)


def undo_move(db: Session) -> Place | None:
    """Forget the last move: its footprint is deleted and the party is back where the previous
    footprint put it (nowhere when there is none). Returns that place."""
    newest = _newest_footprints(db, 2)
    if not newest:
        raise HereError("nothing_to_undo")
    row = get(db)
    db.delete(newest[0])
    previous = newest[1] if len(newest) > 1 else None
    place = db.get(Place, previous.place_id) if previous and previous.place_id else None
    row.place_id = place.id if place is not None else None
    row.place_set_at = previous.arrived_at if place is not None and previous else None
    db.commit()
    return place


def _check_day(day: int) -> None:
    if not 1 <= day <= MAX_DAY:
        raise HereError("bad_day")


def set_clock(db: Session, day: int, part: str) -> Moment:
    _check_day(day)
    if part not in DAY_PARTS:
        raise HereError("bad_part")
    row = get(db)
    row.day, row.part = day, part
    row.clock_set_at = utcnow()
    db.commit()
    return Moment(day, part)


def advance(db: Session, how: str) -> Moment:
    """« Next Part » (`part`), « Next Day » (`day`, same part) or « Long Rest: Next Dawn »
    (`dawn`). The character rests of the players never move this clock."""
    if how not in ADVANCES:
        raise HereError("bad_advance")
    current = moment_of(get(db))
    if how == "part":
        moment = current.next_part()
    elif how == "day":
        moment = current.plus_days(1)
    else:
        moment = current.next_dawn()
    return set_clock(db, moment.day, moment.part)


def set_episode(db: Session, number: int | None) -> None:
    """The « Episode in Play » (None: none); new footprints carry it."""
    if number is not None and not 1 <= number <= MAX_EPISODE:
        raise HereError("bad_episode")
    get(db).episode = number
    db.commit()


# --- Suggestions: an action proposes a move, the DM answers on the bar --------------------------


@dataclass(frozen=True)
class Suggestion:
    place: Place
    label: str  # « Place · Parent »
    source: str
    reason: str  # « shown on the Display »


def _clear_suggestion(row: CampaignPresent) -> None:
    row.suggested_place_id = None
    row.suggested_source = ""
    row.suggested_at = None


def suggest(db: Session, place: Place | None, source: str) -> bool:
    """Propose « the party is at `place` » (False, nothing written: no place, the party is
    already there, or that place is already proposed). Never moves the party."""
    if source not in SUGGESTION_SOURCES:
        raise HereError("bad_source")
    if place is None:
        return False
    row = get(db)
    if place.id in (row.place_id, row.suggested_place_id):
        return False
    row.suggested_place_id = place.id
    row.suggested_source = source
    row.suggested_at = utcnow()
    db.commit()
    return True


def pending_suggestion(db: Session) -> Suggestion | None:
    """The move waiting for « We Are Here / Not Now » (reads only, never creates the row)."""
    from app.services.scenes import scene_images  # imports this module: no cycle at load

    row = db.get(CampaignPresent, 1)
    if row is None or row.suggested_place_id is None or row.suggested_place_id == row.place_id:
        return None
    place = db.get(Place, row.suggested_place_id)
    if place is None:
        return None
    source = row.suggested_source if row.suggested_source in SUGGESTION_LABELS else "display"
    return Suggestion(
        place=place,
        label=scene_images.place_label(db, place),
        source=source,
        reason=SUGGESTION_LABELS[source],
    )


def answer_suggestion(db: Session, yes: bool) -> Place | None:
    """« We Are Here » (`yes`: the party moves, footprint source = the suggestion's source) or
    « Not Now ». Both clear the suggestion. Returns the proposed place (None: nothing pending)."""
    row = get(db)
    place = db.get(Place, row.suggested_place_id) if row.suggested_place_id is not None else None
    source = row.suggested_source if row.suggested_source in SUGGESTION_SOURCES else "move"
    _clear_suggestion(row)
    if yes and place is not None:
        move_to(db, place, source)  # commits
    else:
        db.commit()
    return place


# --- Travel drives the clock while a journey is linked ------------------------------------------


def _journey_started(journey: Journey) -> bool:
    return (journey.day or 1) > 1 or (journey.state or {}).get("phase", "dawn") != "dawn"


def _march_part(hour: float | None) -> str:
    hours = float(hour or 0)
    if hours <= MORNING_MARCH_HOURS:
        return "morning"
    if hours <= MIDDAY_MARCH_HOURS:
        return "midday"
    return "afternoon"


def _final_arrival(journey: Journey) -> JourneyStep | None:
    return next(
        (
            step
            for step in reversed(journey.steps)
            if step.kind == "arrival" and (step.data or {}).get("final")
        ),
        None,
    )


def journey_part(journey: Journey) -> str:
    """The part of the day a journey is at, from the travel engine's cursor `journeys.state`:
    `phase` dawn -> dawn, morning -> morning, travel -> by the march hour `state.today.hour`,
    evening -> evening, done -> night; an arrived journey -> the hour of its final arrival."""
    state = journey.state or {}
    if journey.status == "arrived":
        arrival = _final_arrival(journey)
        if arrival is not None:
            return _march_part(arrival.hour)
    phase = state.get("phase", "dawn")
    if phase == "travel":
        return _march_part((state.get("today") or {}).get("hour"))
    return {"dawn": "dawn", "morning": "morning", "evening": "evening", "done": "night"}.get(
        phase, "dawn"
    )


def journey_moment(journey: Journey) -> Moment | None:
    """Where a followed journey puts the clock (None: it was never followed)."""
    if journey.world_day_start is None:
        return None
    day = journey.world_day_start + max(journey.day or 1, 1) - 1
    return Moment(min(day, MAX_DAY), journey_part(journey))


def arrival_place(db: Session, journey: Journey) -> Place | None:
    """The place an arrived journey ended at: its last leg's end place, else the journey's
    destination place (the label the travel page prints); None for a text destination."""
    arrival = _final_arrival(journey)
    if journey.status != "arrived" or arrival is None:
        return None
    place_id = (arrival.data or {}).get("place_id") or journey.destination_place_id
    return db.get(Place, place_id) if place_id else None


def _arrived_in_last_advance(journey: Journey) -> bool:
    arrival = _final_arrival(journey)
    last = (journey.state or {}).get("last_advance") or []
    return arrival is not None and arrival.id in last


def follow_journey(db: Session, journey: Journey) -> bool:
    """Called after EVERY travel action (undo included). Links the journey when it may drive the
    clock, then sets the clock ABSOLUTELY from it (`day = world_day_start + journey day - 1`, the
    part from `journey_part`), never by adding. A journey links when it has started (past its
    first dawn) or was followed before (an undo back to its first dawn), the present follows
    no other ACTIVE journey, and it is active (or it arrived in the very advance that started it
    being followed). Its current day is today when the clock reads
    dawn or morning, else tomorrow (a journey sets off in the morning); for a fresh journey that
    current day is its day 1. When the journey is over
    (arrived / abandoned) the clock is set one last time and the link is cut; an arrival at a
    place then proposes it (source `journey`). Relinking (an undone arrival) drops a pending
    `journey` suggestion. False when nothing changed."""
    row = get(db)
    if row.journey_id != journey.id:
        if journey.world_day_start is None and not _journey_started(journey):
            return False
        if journey.status != "active" and not (
            journey.world_day_start is None and _arrived_in_last_advance(journey)
        ):
            return False
        other = db.get(Journey, row.journey_id) if row.journey_id is not None else None
        if other is not None and other.status == "active":
            return False
        if journey.world_day_start is None:
            early = DAY_PARTS.index(row.part) <= DAY_PARTS.index("morning")
            today = row.day if early else min(row.day + 1, MAX_DAY)
            # A journey already under way when it is first followed (it was played while another
            # one held the clock) carries on from today: its CURRENT day is today, the clock
            # never jumps ahead by the days it travelled unfollowed.
            journey.world_day_start = max(1, today - (max(journey.day or 1, 1) - 1))
        row.journey_id = journey.id
        if row.suggested_source == "journey":
            _clear_suggestion(row)
    moment = journey_moment(journey)
    if moment is not None:
        row.day, row.part = moment.day, moment.part
        row.clock_set_at = utcnow()
    if journey.status != "active":
        row.journey_id = None
        place = arrival_place(db, journey)
        if place is not None and place.id not in (row.place_id, row.suggested_place_id):
            row.suggested_place_id = place.id
            row.suggested_source = "journey"
            row.suggested_at = utcnow()
    db.commit()
    return True


def followed_journey(db: Session) -> Journey | None:
    """The journey the clock follows now (reads only)."""
    journey_id = db.scalar(select(CampaignPresent.journey_id).where(CampaignPresent.id == 1))
    return db.get(Journey, journey_id) if journey_id is not None else None


# --- What the players (phones, idle TV) and the player maps may see -----------------------------


def set_show_players(db: Session, on: bool) -> None:
    """The DM switch « Show the time and place to players » (OFF by default)."""
    get(db).show_players = on
    db.commit()


def players_see(db: Session) -> bool:
    """True when the DM switch is on (reads only, never creates the row)."""
    return bool(db.scalar(select(CampaignPresent.show_players).where(CampaignPresent.id == 1)))


@dataclass(frozen=True)
class PlayerLine:
    """The one line players and the idle TV get: « Dusk, Day 14 · Place » or « Dusk, Day 14 »."""

    moment: str  # « Dusk, Day 14 »
    place: str  # the name of a place every player may see; '' = time only

    @property
    def text(self) -> str:
        return f"{self.moment} · {self.place}" if self.place else self.moment

    @property
    def digest(self) -> str:
        """A short digest of the text (the TV key: one swap per real change)."""
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:10]


def _chain(db: Session, place: Place | None) -> list[Place]:
    """The place, then its ancestors, nearest first (a loop in the data stops the walk)."""
    out: list[Place] = []
    seen: set[int] = set()
    while place is not None and place.id not in seen:
        seen.add(place.id)
        out.append(place)
        place = db.get(Place, place.parent_id) if place.parent_id is not None else None
    return out


def player_line(db: Session) -> PlayerLine | None:
    """THE owner of what a player (and the idle TV) learns of the present. None while the DM
    switch is off. The place is the first of [present place, its ancestors nearest first] that
    `_World.place_visible` lets a non-DM viewer see (it reads only `Place.visibility` up the
    chain, so the answer is the same for every player and for the TV); with none, time only.
    Never `Place.location`, `gm_notes`, a description, a hidden name, a suggestion or a source.
    Reads only."""
    row = db.get(CampaignPresent, 1)
    if row is None or not row.show_players:
        return None
    moment = moment_of(row)
    label = ""
    place = db.get(Place, row.place_id) if row.place_id is not None else None
    if place is not None:
        from app.services.places.structures import Viewer, _World  # heavy: only when on
        from app.worldanvil.bbcode import RenderContext

        world = _World(
            db,
            Viewer(dm=False),
            RenderContext(
                resolve_article=lambda _wa_id: None,
                resolve_article_url=lambda _url: None,
                resolve_image=lambda _id: None,
                player_mode=True,
            ),
        )
        visible = next((p for p in _chain(db, place) if world.place_visible(p)), None)
        label = visible.name if visible is not None else ""
    return PlayerLine(moment=f"{moment.part_label}, Day {moment.day}", place=label)


@dataclass(frozen=True)
class MapMarks:
    """The « You are here » pin and the « Visited » marks of a map, among the markers shown."""

    here_key: str = ""
    visited: frozenset[str] = frozenset()


def map_marks(db: Session, keys: set[str], *, dm: bool) -> MapMarks:
    """`keys` = the place keys of the markers ALREADY shown to that viewer (the map's own
    allow-list stays the owner of what is drawn: this only marks some of them). `here_key` =
    the first of [present place, its ancestors] whose key is in `keys`; `visited` = the keys
    in `keys` of every footprint's place and its ancestors. For a non-DM viewer: nothing while
    the DM switch is off. Reads only."""
    if not keys:
        return MapMarks()
    row = db.get(CampaignPresent, 1)
    if row is None or (not dm and not row.show_players):
        return MapMarks()
    places = {
        pid: (key, parent)
        for pid, key, parent in db.execute(select(Place.id, Place.key, Place.parent_id))
    }

    def chain(place_id: int | None) -> list[str]:
        out: list[str] = []
        seen: set[int] = set()
        while place_id is not None and place_id in places and place_id not in seen:
            seen.add(place_id)
            key, parent = places[place_id]
            out.append(key)
            place_id = parent
        return out

    here_key = next((key for key in chain(row.place_id) if key in keys), "")
    visited: set[str] = set()
    for place_id in set(
        db.scalars(select(PartyFootprint.place_id).where(PartyFootprint.place_id.is_not(None)))
    ):
        visited.update(key for key in chain(place_id) if key in keys)
    return MapMarks(here_key=here_key, visited=frozenset(visited))
