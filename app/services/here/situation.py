"""The DM « State of Play » page (`/mj/situation`): the campaign's status quo at a glance.

A read-only view module (never writes, never commits; the present is read with `present.read`):
where and when the party is and what came due, every background thread with its status line and
next step, one merged feed of what the app already records (no new recording table), the party,
the quests and leads of the newest journals, and the latest chronicle events. DM only for good.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Battle,
    BattleMap,
    Character,
    CharacterJournalEntry,
    CharacterLevelUp,
    CharacterPlayState,
    CharacterPurchase,
    Episode,
    Journey,
    Place,
    SceneImage,
    SceneShowing,
    TimelineEvent,
    WorldThread,
    WorldThreadStep,
)
from app.services.characters import level_up
from app.services.here import present, threads
from app.services.here.present import Moment
from app.services.monsters import difficulty

FEED_LIMIT = 30
FEED_PER_KIND = 8
CHRONICLE_LIMIT = 8
STEP_SETTLED_WORDS = {"happened": "happened", "skipped": "was dismissed"}


@dataclass(frozen=True)
class Now:
    moment: Moment
    place: Place | None
    label: str  # « Place · Parent »
    since: datetime | None
    episode: int | None
    journey: Journey | None


@dataclass(frozen=True)
class FeedItem:
    at: datetime
    kind: str  # « Move », « Display », « Battle », « Purchase », « Level Up », « Journey »…
    text: str
    href: str


@dataclass(frozen=True)
class PartyRow:
    name: str
    href: str
    level: int | None
    level_up_waiting: bool
    inspiration: bool
    concentration: str


@dataclass(frozen=True)
class QuestRow:
    name: str
    href: str
    episode: int
    title: str
    quests: list[str]
    leads: list[str]

    @property
    def summary(self) -> str:
        """« 3 quests · 2 leads » for the closed fold."""

        def count(items: list[str], noun: str) -> str:
            return f"{len(items)} {noun}{'' if len(items) == 1 else 's'}"

        return f"{count(self.quests, 'quest')} · {count(self.leads, 'lead')}"


@dataclass(frozen=True)
class Situation:
    now: Now
    came_due: list[threads.DueStep]
    groups: list[threads.ThreadGroup]
    thread_count: int
    latest: list[FeedItem]
    party: list[PartyRow]
    quests: list[QuestRow]
    chronicle: list[TimelineEvent]
    last_episode: Episode | None


# --- the merged feed: one query per kind, each capped ---------------------------------------------


def _place_labels(db: Session, ids: set[int]) -> dict[int, tuple[str, str]]:
    """{place id: (key, « Place · Parent »)} in two queries."""
    if not ids:
        return {}
    rows = list(
        db.execute(
            select(Place.id, Place.key, Place.name, Place.parent_id).where(Place.id.in_(ids))
        )
    )
    parents = {row.parent_id for row in rows if row.parent_id is not None}
    names = (
        {
            pid: name
            for pid, name in db.execute(select(Place.id, Place.name).where(Place.id.in_(parents)))
        }
        if parents
        else {}
    )
    return {
        row.id: (
            row.key,
            f"{row.name} · {names[row.parent_id]}" if row.parent_id in names else row.name,
        )
        for row in rows
    }


def _footprints(db: Session) -> list[FeedItem]:
    rows = present.footprints(db, FEED_PER_KIND)
    labels = _place_labels(db, {row.place_id for row in rows if row.place_id is not None})
    items = []
    for row in rows:
        key, label = labels.get(row.place_id or 0, ("", row.place_name))
        moment = Moment(row.day, row.part).label
        items.append(
            FeedItem(
                row.arrived_at,
                "Move",
                f"Moved to {label} · {moment}",
                f"/mj/lieux/{key}" if key else "/mj/ici",
            )
        )
    return items


def _showings(db: Session) -> list[FeedItem]:
    rows = list(
        db.execute(
            select(SceneShowing.shown_at, SceneImage.id, SceneImage.place_id, SceneImage.place_name)
            .join(SceneImage, SceneImage.id == SceneShowing.scene_image_id)
            .order_by(SceneShowing.shown_at.desc(), SceneShowing.id.desc())
            .limit(FEED_PER_KIND)
        )
    )
    labels = _place_labels(db, {row.place_id for row in rows if row.place_id is not None})
    return [
        FeedItem(
            row.shown_at,
            "Display",
            "Shown on the Display: "
            + (labels[row.place_id][1] if row.place_id in labels else row.place_name or "a scene"),
            f"/mj/scenes/{row.id}",
        )
        for row in rows
    ]


def _battles(db: Session) -> list[FeedItem]:
    newest = func.coalesce(Battle.ended_at, Battle.started_at)
    rows = list(
        db.execute(
            select(Battle.id, Battle.name, Battle.started_at, Battle.ended_at, BattleMap.place_id)
            .outerjoin(BattleMap, BattleMap.id == Battle.map_id)
            .order_by(newest.desc(), Battle.id.desc())
            .limit(FEED_PER_KIND)
        )
    )
    labels = _place_labels(db, {row.place_id for row in rows if row.place_id is not None})
    items = []
    for row in rows:
        where = f" at {labels[row.place_id][1]}" if row.place_id in labels else ""
        href = f"/mj/combat/{row.id}"
        items.append(
            FeedItem(row.started_at, "Battle", f"Battle « {row.name} » started{where}", href)
        )
        if row.ended_at is not None:
            items.append(
                FeedItem(row.ended_at, "Battle", f"Battle « {row.name} » ended{where}", href)
            )
    return items


def _purchases(db: Session) -> list[FeedItem]:
    rows = db.execute(
        select(
            CharacterPurchase.created_at,
            CharacterPurchase.item_name,
            CharacterPurchase.quantity,
            CharacterPurchase.shop_name,
            Character.id,
            Character.name,
        )
        .join(Character, Character.id == CharacterPurchase.character_id)
        .order_by(CharacterPurchase.created_at.desc(), CharacterPurchase.id.desc())
        .limit(FEED_PER_KIND)
    )
    items = []
    for row in rows:
        what = f"{row.item_name} (quantity {row.quantity})" if row.quantity > 1 else row.item_name
        shop = f" at {row.shop_name}" if row.shop_name else ""
        items.append(
            FeedItem(
                row.created_at,
                "Purchase",
                f"{row.name} bought {what}{shop}",
                f"/mj/personnages/{row.id}",
            )
        )
    return items


def _level_ups(db: Session) -> list[FeedItem]:
    newest = func.coalesce(CharacterLevelUp.completed_at, CharacterLevelUp.granted_at)
    rows = db.execute(
        select(
            CharacterLevelUp.granted_at,
            CharacterLevelUp.completed_at,
            CharacterLevelUp.to_level,
            Character.id,
            Character.name,
        )
        .join(Character, Character.id == CharacterLevelUp.character_id)
        .order_by(newest.desc(), CharacterLevelUp.id.desc())
        .limit(FEED_PER_KIND)
    )
    items = []
    for row in rows:
        href = f"/mj/personnages/{row.id}/niveau"
        items.append(
            FeedItem(
                row.granted_at, "Level Up", f"Level {row.to_level} granted to {row.name}", href
            )
        )
        if row.completed_at is not None:
            items.append(
                FeedItem(
                    row.completed_at, "Level Up", f"{row.name} reached level {row.to_level}", href
                )
            )
    return items


def _journeys(db: Session) -> list[FeedItem]:
    newest = func.coalesce(Journey.ended_at, Journey.created_at)
    rows = db.execute(
        select(Journey.id, Journey.name, Journey.status, Journey.created_at, Journey.ended_at)
        .order_by(newest.desc(), Journey.id.desc())
        .limit(FEED_PER_KIND)
    )
    items = []
    for row in rows:
        href = f"/mj/voyages/{row.id}"
        items.append(FeedItem(row.created_at, "Journey", f"Journey « {row.name} » planned", href))
        if row.ended_at is not None and row.status in ("arrived", "abandoned"):
            items.append(
                FeedItem(row.ended_at, "Journey", f"Journey « {row.name} » {row.status}", href)
            )
    return items


def _settled_steps(db: Session) -> list[FeedItem]:
    rows = db.execute(
        select(
            WorldThreadStep.settled_at,
            WorldThreadStep.state,
            WorldThreadStep.event_id,
            WorldThread.key,
            WorldThread.name,
        )
        .join(WorldThread, WorldThread.id == WorldThreadStep.thread_id)
        .where(WorldThreadStep.settled_at.is_not(None))
        .order_by(WorldThreadStep.settled_at.desc(), WorldThreadStep.id.desc())
        .limit(FEED_PER_KIND)
    )
    items = []
    for row in rows:
        words = STEP_SETTLED_WORDS.get(row.state, row.state)
        if row.event_id is not None:
            words += ", filed in the chronology"
        items.append(
            FeedItem(
                row.settled_at,
                "Thread",
                f"« {row.name} »: a step {words}",
                f"/mj/situation#fil-{row.key}",
            )
        )
    return items


def latest(db: Session) -> list[FeedItem]:
    """The merged feed, newest first: at most `FEED_PER_KIND` per kind, `FEED_LIMIT` in all."""
    items: list[FeedItem] = []
    for kind in (
        _footprints,
        _showings,
        _battles,
        _purchases,
        _level_ups,
        _journeys,
        _settled_steps,
    ):
        items.extend(sorted(kind(db), key=lambda item: item.at, reverse=True)[:FEED_PER_KIND])
    items.sort(key=lambda item: item.at, reverse=True)
    return items[:FEED_LIMIT]


# --- the party, quests and leads, the chronicle ---------------------------------------------------


def _characters(db: Session) -> list[Character]:
    ids = [member.character_id for member in difficulty.party(db)]
    if not ids:
        return []
    return list(
        db.scalars(
            select(Character)
            .where(Character.id.in_(ids))
            .options(selectinload(Character.profile), selectinload(Character.level_ups))
            .order_by(Character.name)
        )
    )


def party(db: Session, characters: list[Character]) -> list[PartyRow]:
    ids = [character.id for character in characters]
    states = (
        {
            row.character_id: row
            for row in db.scalars(
                select(CharacterPlayState).where(CharacterPlayState.character_id.in_(ids))
            )
        }
        if ids
        else {}
    )
    rows = []
    for character in characters:
        state = states.get(character.id)
        rows.append(
            PartyRow(
                name=character.name,
                href=f"/mj/personnages/{character.id}",
                level=difficulty.character_level(character),
                level_up_waiting=level_up.waiting(character) is not None,
                inspiration=bool(state and state.heroic_inspiration),
                concentration=(state.concentration if state else "").strip(),
            )
        )
    return rows


def quests(db: Session, characters: list[Character]) -> list[QuestRow]:
    """The `quests` and `leads` lists of each character's NEWEST journal entry."""
    ids = [character.id for character in characters]
    if not ids:
        return []
    newest: dict[int, CharacterJournalEntry] = {}
    for entry in db.scalars(
        select(CharacterJournalEntry)
        .where(CharacterJournalEntry.character_id.in_(ids))
        .order_by(CharacterJournalEntry.episode.desc(), CharacterJournalEntry.id.desc())
    ):
        newest.setdefault(entry.character_id, entry)
    rows = []
    for character in characters:
        entry = newest.get(character.id)
        if entry is None:
            continue
        lists = entry.lists or {}
        found = [str(item) for item in lists.get("quests") or [] if str(item).strip()]
        leads = [str(item) for item in lists.get("leads") or [] if str(item).strip()]
        if not found and not leads:
            continue
        rows.append(
            QuestRow(
                name=character.name,
                href=f"/mj/journal/{character.id}/{entry.episode}",
                episode=entry.episode,
                title=entry.title,
                quests=found,
                leads=leads,
            )
        )
    return rows


def chronicle(db: Session) -> list[TimelineEvent]:
    """The newest chronicle events (by session, then their order in it), hidden ones included."""
    return list(
        db.scalars(
            select(TimelineEvent)
            .where(TimelineEvent.chronicle.is_(True), TimelineEvent.removed_at.is_(None))
            .order_by(
                TimelineEvent.session.desc().nulls_last(),
                TimelineEvent.sort_order.desc(),
                TimelineEvent.id.desc(),
            )
            .limit(CHRONICLE_LIMIT)
        )
    )


def build(db: Session) -> Situation:
    row = present.read(db)
    moment = present.moment_of(row)
    place = db.get(Place, row.place_id) if row.place_id is not None else None
    labels = _place_labels(db, {place.id}) if place is not None else {}
    characters = _characters(db)
    groups = threads.grouped(db, moment)
    return Situation(
        now=Now(
            moment=moment,
            place=place,
            label=labels[place.id][1] if place is not None else "",
            since=row.place_set_at if place is not None else None,
            episode=row.episode,
            journey=present.followed_journey(db),
        ),
        came_due=threads.came_due(db, moment),
        groups=groups,
        thread_count=sum(len(group.threads) for group in groups),
        latest=latest(db),
        party=party(db, characters),
        quests=quests(db, characters),
        chronicle=chronicle(db),
        last_episode=db.scalar(select(Episode).order_by(Episode.number.desc()).limit(1)),
    )
