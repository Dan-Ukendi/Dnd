"""The party's present (DM only): where it is, the campaign moment, the episode in play.

ONE owner of « where the party is »: `campaign_present.place_id` (read with `place_id_of`). The
scene pages (tree mark, search ranking, « Current place » chip) and the Here page read it; the
present never follows a scene image by itself. Every move writes one `PartyFootprint`.

Time is counted in parts of the day, never minutes: a moment is a campaign day (« Day 14 ») and
one of `DAY_PARTS`; `tick = (day - 1) * 7 + index(part)` orders two moments.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import DAY_PARTS, FOOTPRINT_SOURCES, CampaignPresent, PartyFootprint, Place, utcnow

PART_LABELS = {part: part.capitalize() for part in DAY_PARTS}  # « Dusk »
ADVANCES = ("part", "day", "dawn")  # Next Part, Next Day, Long Rest: Next Dawn
MAX_DAY = 100_000
MAX_EPISODE = 10_000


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
    if row.place_id == place.id:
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
