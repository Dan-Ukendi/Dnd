"""What the journey pages show: the current step, today's steps, finished days, readouts."""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Journey, JourneyLeg, JourneyStep
from app.services.battle import battles
from app.services.monsters import difficulty
from app.services.travel import journeys as jr
from app.services.travel.travel_data import TravelData

ATTENTION_FREE = ("nothing", "rest", "summary")


@dataclass(frozen=True)
class Day:
    number: int
    steps: list[JourneyStep]
    miles_label: str
    terrains: str


@dataclass
class JourneyView:
    journey: Journey
    data: TravelData | None
    current: JourneyStep | None
    also: list[JourneyStep]
    today: list[JourneyStep]
    days: list[Day]
    open: bool
    readouts: dict[int, difficulty.Readout] = field(default_factory=dict)
    running_battle: Any = None

    @property
    def legs_done(self) -> int:
        return sum(1 for leg in self.journey.legs if leg.status == "done")

    @property
    def total_miles(self) -> float:
        return sum(leg.length for leg in self.journey.legs)

    @property
    def current_leg(self) -> JourneyLeg | None:
        return next((leg for leg in self.journey.legs if leg.status != "done"), None)

    @property
    def tired(self) -> list[dict[str, Any]]:
        return [t for t in self.journey.party if int(t.get("exhaustion") or 0)]


def journeys_list(db: Session) -> tuple[list[Journey], list[Journey]]:
    rows = list(
        db.scalars(
            select(Journey)
            .options(selectinload(Journey.legs))
            .order_by(Journey.updated_at.desc(), Journey.id.desc())
        )
    )
    return [j for j in rows if j.status == "active"], [j for j in rows if j.status != "active"]


def _miles_of(steps: list[JourneyStep]) -> str:
    summary = next((s for s in steps if s.kind == "summary"), None)
    if summary is None:
        return ""
    head = summary.text.split(";")[0]
    return head.split(": ", 1)[1].split(" (")[0] if ": " in head else ""


def readout(journey: Journey, step: JourneyStep) -> difficulty.Readout:
    creatures = [
        difficulty.Creature(
            str(g["name"]), int(g.get("xp") or 0), str(g.get("cr") or ""), int(g.get("count") or 1)
        )
        for g in step.data.get("groups") or []
    ]
    return difficulty.assess(jr.party_members(journey.party), creatures)


def journey_view(db: Session, journey: Journey, data: TravelData | None) -> JourneyView:
    steps = list(journey.steps)
    open_step = jr.open_step(journey)
    last = set((journey.state or {}).get("last_advance") or [])
    advanced = [s for s in steps if s.id in last]
    current = open_step
    if current is None and advanced:
        attention = [s for s in advanced if s.kind not in ATTENTION_FREE]
        current = (attention or advanced)[-1]
    also = [s for s in advanced if s is not current]
    day = int((journey.state or {}).get("day") or journey.day or 1)
    phase = (journey.state or {}).get("phase")
    today_number = day if phase != "dawn" else day - 1
    today = [s for s in steps if s.day == today_number and phase != "done"]
    finished = sorted({s.day for s in steps if s.day < today_number or phase == "done"})
    legs = {leg.id: leg for leg in journey.legs}
    days = []
    for number in finished:
        items = [s for s in steps if s.day == number]
        names: list[str] = []
        for item in items:
            leg = legs.get(item.leg_id) if item.leg_id else None
            if leg is not None and data is not None:
                name = data.terrains[leg.terrain].name
                if name not in names:
                    names.append(name)
        days.append(Day(number, items, _miles_of(items), ", ".join(names)))
    readouts = {
        s.id: readout(journey, s) for s in steps if s.kind == "encounter" and s.data.get("groups")
    }
    return JourneyView(
        journey=journey,
        data=data,
        current=current,
        also=also,
        today=today,
        days=days,
        open=open_step is not None,
        readouts=readouts,
        running_battle=battles.active_battle(db),
    )
