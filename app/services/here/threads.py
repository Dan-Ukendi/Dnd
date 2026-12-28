"""Threads and clocks (DM only for good): what came due, and the DM's answer to a step.

A thread (`WorldThread`, imported from `source/threads/*.toml` by `thread_import`) is a background
plot: a status line the DM wrote « as of Episode N » and, for a clock, steps. A DATED step comes
due when the campaign clock (`present`) reaches its day and part of the day; an UNDATED step is a
counted step that never comes due (the DM ticks it). « Came due » is COMPUTED at render time from
the clock row, never stored: Travel may move the clock (`present.follow_journey`), and a clock put
back makes a step not due again. Only the DM's answer is stored (`settle`): filed in the
chronology (a hidden event through `chronology.add_app_event`, code `CLK-<step id>`), it
happened, dismissed, or reopened. The app never writes a consequence: a step's text is the DM's,
and nothing is filed without the DM's tap.

Nothing here reaches a player, the TV or the maps (`present.player_line` owns those, and never
reads a thread).
"""

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.chronology import CURRENT_YEAR, Importance
from app.models import THREAD_KINDS, Place, TimelineEvent, WorldThread, WorldThreadStep, utcnow
from app.services.here import present
from app.services.here.present import Moment
from app.services.lore import chronology

KIND_LABELS = {
    "faction": "Faction Plan",
    "deadline": "Deadline",
    "festival": "Festival",
    "thread": "Plot Thread",
}
STATE_LABELS = {"waiting": "Waiting", "happened": "Happened", "skipped": "Dismissed"}
SETTLE_ACTIONS = ("file", "happened", "skip", "reopen")
IMPORTANCE_CHOICES = (
    (Importance.MINOR.value, "Minor"),
    (Importance.NOTABLE.value, "Notable"),
    (Importance.MAJOR.value, "Major"),
)
CODE_PREFIX = "CLK-"
SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s")
MAX_EVENT_TITLE = 300

assert tuple(KIND_LABELS) == THREAD_KINDS


class ThreadError(Exception):
    """A refused answer to a step; `code` is mapped to an English message by the route."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def due_moment(step: WorldThreadStep) -> Moment | None:
    """The moment a dated step comes due (None: a counted step, never due)."""
    if step.due_day is None or step.due_part is None:
        return None
    return Moment(step.due_day, step.due_part)


def is_due(step: WorldThreadStep, now: Moment) -> bool:
    """Came due: dated, still waiting, and the clock reached it."""
    due = due_moment(step)
    return step.state == "waiting" and due is not None and due.tick <= now.tick


def _days(count: int) -> str:
    return "1 day" if count == 1 else f"{count} days"


def relative_label(due: Moment, now: Moment) -> str:
    """« today », « 2 days ago », « in 3 days » (by campaign day)."""
    gap = due.day - now.day
    if gap == 0:
        return "today"
    return f"{_days(-gap)} ago" if gap < 0 else f"in {_days(gap)}"


def due_label(step: WorldThreadStep, now: Moment) -> str:
    """« Day 12 · Dusk, 2 days ago »; « when you say so » for a counted step."""
    due = due_moment(step)
    if due is None:
        return "when you say so"
    return f"{due.label}, {relative_label(due, now)}"


def next_step(thread: WorldThread) -> WorldThreadStep | None:
    """The first waiting step, by position."""
    return next((step for step in thread.steps if step.state == "waiting"), None)


def progress(thread: WorldThread) -> str:
    """« 2 of 5 steps happened » ('' for a status-only thread)."""
    total = len(thread.steps)
    if not total:
        return ""
    happened = sum(step.state == "happened" for step in thread.steps)
    noun = "step" if total == 1 else "steps"
    return f"{happened} of {total} {noun} happened"


def fold_label(thread: WorldThread) -> str:
    """The summary of the closed steps fold: « 5 steps · 2 happened »."""
    total = len(thread.steps)
    happened = sum(step.state == "happened" for step in thread.steps)
    return f"{total} {'step' if total == 1 else 'steps'} · {happened} happened"


@dataclass(frozen=True)
class DueStep:
    """One step that came due (on State of Play, the Here page, the dashboard count)."""

    step: WorldThreadStep
    thread: WorldThread
    due_label: str  # « Day 12 · Dusk, 2 days ago »


def _threads(db: Session) -> list[WorldThread]:
    return list(
        db.scalars(
            select(WorldThread)
            .options(selectinload(WorldThread.steps))
            .order_by(WorldThread.position, WorldThread.name, WorldThread.id)
        )
    )


def now_moment(db: Session) -> Moment:
    """The campaign moment, read from the row (never written)."""
    return present.moment_of(present.read(db))


def came_due(db: Session, moment: Moment | None = None) -> list[DueStep]:
    """Every waiting dated step the clock reached, the oldest first. Reads only."""
    now = moment or now_moment(db)
    rows = db.scalars(
        select(WorldThreadStep)
        .where(WorldThreadStep.state == "waiting", WorldThreadStep.due_day.is_not(None))
        .where(WorldThreadStep.due_day <= now.day)
        .options(selectinload(WorldThreadStep.thread))
    )
    due = [step for step in rows if is_due(step, now)]
    due.sort(
        key=lambda step: (
            due_moment(step).tick,  # type: ignore[union-attr]
            step.thread.position,
            step.thread.name,
            step.position,
        )
    )
    return [DueStep(step, step.thread, due_label(step, now)) for step in due]


def came_due_count(db: Session) -> int:
    return len(came_due(db))


def _chain_ids(db: Session, place: Place) -> set[int]:
    ids: set[int] = set()
    current: Place | None = place
    while current is not None and current.id not in ids:
        ids.add(current.id)
        current = db.get(Place, current.parent_id) if current.parent_id is not None else None
    return ids


def threads_here(db: Session, place: Place | None) -> list[WorldThread]:
    """The threads tied to the place or to one of its ancestors."""
    if place is None:
        return []
    ids = _chain_ids(db, place)
    return [thread for thread in _threads(db) if thread.place_id in ids]


@dataclass(frozen=True)
class ThreadView:
    thread: WorldThread
    kind_label: str
    progress: str
    next_step: WorldThreadStep | None
    next_due: str  # « due Day 18 · Dusk, in 3 days » / « when you say so »
    fold_label: str
    due_ids: frozenset[int]  # its steps that came due


@dataclass(frozen=True)
class ThreadGroup:
    kind: str
    label: str
    threads: list[ThreadView]


def view(thread: WorldThread, now: Moment) -> ThreadView:
    step = next_step(thread)
    due = due_moment(step) if step is not None else None
    return ThreadView(
        thread=thread,
        kind_label=KIND_LABELS.get(thread.kind, thread.kind),
        progress=progress(thread),
        next_step=step,
        next_due=(
            ""
            if step is None
            else (f"due {due_label(step, now)}" if due is not None else "when you say so")
        ),
        fold_label=fold_label(thread),
        due_ids=frozenset(s.id for s in thread.steps if is_due(s, now)),
    )


def grouped(db: Session, now: Moment | None = None) -> list[ThreadGroup]:
    """Every thread, grouped by kind (in `THREAD_KINDS` order), then by position."""
    now = now or now_moment(db)
    by_kind: dict[str, list[ThreadView]] = {}
    for thread in _threads(db):
        by_kind.setdefault(thread.kind, []).append(view(thread, now))
    return [
        ThreadGroup(kind, KIND_LABELS[kind], by_kind[kind])
        for kind in THREAD_KINDS
        if kind in by_kind
    ]


def _event_title(thread: WorldThread, text: str) -> str:
    first = SENTENCE_END_RE.split(text.strip(), maxsplit=1)[0].strip()
    return f"{thread.name}: {first}"[:MAX_EVENT_TITLE].strip()


def _file(db: Session, step: WorldThreadStep, importance: str) -> TimelineEvent:
    """The hidden chronicle event of a step. Filed twice (after a Reopen), the step's first
    event is linked again: one step, one event."""
    code = f"{CODE_PREFIX}{step.id}"
    existing = db.scalar(select(TimelineEvent).where(TimelineEvent.code == code))
    if existing is not None:
        return existing
    row = present.read(db)
    thread = step.thread
    place = thread.place or (db.get(Place, row.place_id) if row.place_id is not None else None)
    try:
        return chronology.add_app_event(
            db,
            code=code,
            title=_event_title(thread, step.text),
            summary=step.text,
            start_year=CURRENT_YEAR,
            importance=importance,
            session=row.episode,
            place=place.name if place is not None else None,
        )
    except chronology.ChronologyError as exc:
        raise ThreadError("not_filed") from exc


def settle(db: Session, step: WorldThreadStep, how: str, importance: str = "mineur") -> None:
    """The DM's answer to a step: `file` (a hidden `mj` chronicle event `CLK-<id>`, session =
    the episode in play, place = the thread's place or the party's; the step happened),
    `happened`, `skip` (dismissed) or `reopen` (waiting again; a filed event stays, the DM
    reveals or keeps it in the chronology). Commits."""
    if how not in SETTLE_ACTIONS:
        raise ThreadError("bad_action")
    if how == "reopen":
        if step.state == "waiting":
            raise ThreadError("not_settled")
        step.state, step.settled_at = "waiting", None
    elif how == "file":
        if importance not in {value for value, _label in IMPORTANCE_CHOICES}:
            raise ThreadError("bad_importance")
        if step.state == "skipped":
            raise ThreadError("already_settled")
        event = _file(db, step, importance)
        step.event_id = event.id
        if step.state != "happened":
            step.state, step.settled_at = "happened", utcnow()
    else:
        if step.state != "waiting":
            raise ThreadError("already_settled")
        step.state = "happened" if how == "happened" else "skipped"
        step.settled_at = utcnow()
    db.commit()
