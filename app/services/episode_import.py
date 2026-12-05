"""Episodes: TOML import of `source/episodes/episode-<n>.toml` (CLI `import-episodes`).

One file per episode: `number`, `title`, `days`, `journal` (the DM-POV « Journal de session »),
`gm_notes` (DM only) and at most five `[[scenes]]` (`title`, `quote`, `pov`, `place_key`,
`people`, optional `position` and the transitional `recap_moment`).

All-or-nothing: every problem of the run (unknown key, character, NPC, place, monster or World
Anvil title, too many scenes, duplicate numbers or positions, empty title or quote, a quote that
is not in the POV character's journal of that episode) is listed in ONE error and nothing is
written. Idempotent by `number` (created / updated / unchanged); scenes are matched by
position, so their picture stays; a scene removed from the file is deleted (its Scene Image
stays in the archives). Texts always come from the file: there is no in-app text editing. New
episodes are hidden from the players (`mj`).

`--adopt-recap-images` (transitional, removed with the Session Recaps): a scene with
`recap_moment` and no picture takes the picture of that moment of the Session Recap with the
same number: its Scene Image when it still exists and is done, else the moment's own bytes
through `scene_images.store_upload`.
"""

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    EPISODE_SCENE_LIMIT,
    Character,
    CharacterJournalEntry,
    Episode,
    EpisodeScene,
    EpisodeScenePerson,
    Monster,
    Npc,
    Place,
    RecapMoment,
    SceneImage,
    SessionRecap,
)
from app.services import scene_images
from app.services.imports import ImportLine
from app.services.media import find_article

DOCUMENT_KEYS = frozenset({"number", "title", "days", "journal", "gm_notes", "scenes"})
SCENE_KEYS = frozenset({"position", "title", "quote", "pov", "place_key", "people", "recap_moment"})
PERSON_KEYS = frozenset({"character", "npc", "article", "monster", "name", "label"})
PERSON_TARGETS = ("character", "npc", "article", "monster", "name")
TITLE_LIMIT = 200
DAYS_LIMIT = 100
LABEL_LIMIT = 100
SENTENCE_RE = re.compile(r"(?<=[.!?…»])\s+")


class EpisodeFileError(Exception):
    pass


@dataclass
class PersonData:
    label: str
    character: str = ""
    npc: str = ""
    article: str = ""
    monster: str = ""


@dataclass
class SceneData:
    position: int
    title: str
    quote: str
    pov: str
    place_key: str
    people: list[PersonData]
    recap_moment: int | None = None


@dataclass
class EpisodeDocument:
    source: str
    number: int
    title: str
    days: str
    journal: str
    gm_notes: str
    scenes: list[SceneData] = field(default_factory=list)


def episode_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.suffix == ".toml" and path.is_file():
            files.append(path)
    return files


def _check_keys(table: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise EpisodeFileError(f"{where}: unknown key(s) {', '.join(unknown)}")


def _text(table: dict[str, Any], key: str, where: str, limit: int | None = None) -> str:
    value = table.get(key, "")
    if not isinstance(value, str):
        raise EpisodeFileError(f"{where}: '{key}' must be text")
    value = value.strip()
    if limit is not None and len(value) > limit:
        raise EpisodeFileError(f"{where}: '{key}' is longer than {limit} characters")
    return value


def _whole(table: dict[str, Any], key: str, where: str) -> int | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise EpisodeFileError(f"{where}: '{key}' must be a whole number >= 1")
    return value


def _tables(data: dict[str, Any], key: str, where: str) -> list[dict[str, Any]]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise EpisodeFileError(f"{where}: '{key}' must be a list of tables")
    return value


def _person(person: dict[str, Any], where: str) -> PersonData:
    _check_keys(person, PERSON_KEYS, where)
    targets = [key for key in PERSON_TARGETS if person.get(key)]
    if len(targets) != 1:
        raise EpisodeFileError(f"{where}: give exactly one of {', '.join(PERSON_TARGETS)}")
    label = _text(person, "label", where, LABEL_LIMIT)
    name = _text(person, "name", where, LABEL_LIMIT)
    return PersonData(
        label=label or name,
        character=_text(person, "character", where),
        npc=_text(person, "npc", where),
        article=_text(person, "article", where),
        monster=_text(person, "monster", where),
    )


def parse_episode(data: dict[str, Any], where: str) -> EpisodeDocument:
    _check_keys(data, DOCUMENT_KEYS, where)
    number = _whole(data, "number", where)
    if number is None:
        raise EpisodeFileError(f"{where}: 'number' must be a whole number >= 1")
    document = EpisodeDocument(
        source=where,
        number=number,
        title=_text(data, "title", where, TITLE_LIMIT),
        days=_text(data, "days", where, DAYS_LIMIT),
        journal=_text(data, "journal", where),
        gm_notes=_text(data, "gm_notes", where),
    )
    if not document.title:
        raise EpisodeFileError(f"{where}: 'title' is required")
    scenes = _tables(data, "scenes", where)
    if len(scenes) > EPISODE_SCENE_LIMIT:
        raise EpisodeFileError(
            f"{where}: {len(scenes)} scenes, at most {EPISODE_SCENE_LIMIT} are allowed"
        )
    for index, entry in enumerate(scenes, start=1):
        spot = f"{where} scene {index}"
        _check_keys(entry, SCENE_KEYS, spot)
        position = _whole(entry, "position", spot) or index
        if position > EPISODE_SCENE_LIMIT:
            raise EpisodeFileError(f"{spot}: 'position' must be between 1 and 5")
        title = _text(entry, "title", spot, TITLE_LIMIT)
        quote = _text(entry, "quote", spot)
        pov = _text(entry, "pov", spot)
        if not title:
            raise EpisodeFileError(f"{spot}: 'title' is required")
        if not quote:
            raise EpisodeFileError(f"{spot}: 'quote' is required")
        if not pov:
            raise EpisodeFileError(f"{spot}: 'pov' is required (the character whose journal)")
        people_value = entry.get("people", [])
        if not isinstance(people_value, list) or not all(
            isinstance(item, dict) for item in people_value
        ):
            raise EpisodeFileError(f"{spot}: 'people' must be a list of tables")
        document.scenes.append(
            SceneData(
                position=position,
                title=title,
                quote=quote,
                pov=pov,
                place_key=_text(entry, "place_key", spot),
                people=[
                    _person(person, f"{spot} person {number_}")
                    for number_, person in enumerate(people_value, start=1)
                ],
                recap_moment=_whole(entry, "recap_moment", spot),
            )
        )
    positions = [scene.position for scene in document.scenes]
    twice = sorted({p for p in positions if positions.count(p) > 1})
    if twice:
        raise EpisodeFileError(
            f"{where}: the same scene position is used twice: {', '.join(map(str, twice))}"
        )
    document.scenes.sort(key=lambda scene: scene.position)
    return document


def load_episode_file(path: Path) -> EpisodeDocument:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise EpisodeFileError(f"{path.name}: {exc}") from exc
    return parse_episode(data, path.name)


# --- Quotes ----------------------------------------------------------------------------------


def fold_spaces(text: str) -> str:
    return " ".join(text.split())


def quote_in_journal(quote: str, journal: str) -> bool:
    """True when the quote is in the journal: whole, or as sentence runs found in order.

    Whitespace is folded on both sides; every other character must match exactly. A quote
    made of several passages (the DM may join two paragraphs and skip what lies between)
    passes when each of its sentences is found after the previous one.
    """
    quote, journal = fold_spaces(quote), fold_spaces(journal)
    if not quote:
        return False
    if quote in journal:
        return True
    cursor = 0
    for sentence in SENTENCE_RE.split(quote):
        found = journal.find(sentence, cursor)
        if found < 0:
            return False
        cursor = found + len(sentence)
    return True


# --- Resolution and writing ------------------------------------------------------------------


class _Resolver:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.problems: list[str] = []
        self.cache: dict[tuple[str, str], Any] = {}

    def _lookup(self, kind: str, value: str, where: str, find: Any) -> Any:  # noqa: ANN401
        key = (kind, value.casefold() if kind == "character" else value)
        if key not in self.cache:
            self.cache[key] = find()
        if self.cache[key] is None:
            self.problems.append(f'{where}: {kind} "{value}" not found')
        return self.cache[key]

    def character(self, name: str, where: str) -> int | None:
        return self._lookup(
            "character",
            name,
            where,
            lambda: self.db.scalar(
                select(Character.id).where(func.lower(Character.name) == name.lower())
            ),
        )

    def npc(self, key: str, where: str) -> int | None:
        return self._lookup(
            "NPC", key, where, lambda: self.db.scalar(select(Npc.id).where(Npc.key == key))
        )

    def monster(self, key: str, where: str) -> int | None:
        return self._lookup(
            "monster",
            key,
            where,
            lambda: self.db.scalar(select(Monster.id).where(Monster.key == key)),
        )

    def place(self, key: str, where: str) -> int | None:
        return self._lookup(
            "place", key, where, lambda: self.db.scalar(select(Place.id).where(Place.key == key))
        )

    def article(self, title: str, where: str) -> str | None:
        def find() -> str | None:
            try:
                return find_article(self.db, title=title).wa_id
            except LookupError:
                return None

        return self._lookup("article", title, where, find)

    def journal(self, character_id: int, episode: int) -> str | None:
        return self.db.scalar(
            select(CharacterJournalEntry.text).where(
                CharacterJournalEntry.character_id == character_id,
                CharacterJournalEntry.episode == episode,
            )
        )


def _wanted(document: EpisodeDocument, resolver: _Resolver) -> dict[str, Any]:
    where = document.source
    scenes = []
    for scene in document.scenes:
        spot = f"{where} scene {scene.position}"
        pov_id = resolver.character(scene.pov, spot)
        if pov_id is not None:
            journal = resolver.journal(pov_id, document.number)
            if journal is None:
                resolver.problems.append(
                    f'{spot}: "{scene.pov}" has no journal for episode {document.number}'
                )
            elif not quote_in_journal(scene.quote, journal):
                resolver.problems.append(
                    f'{spot}: the quote is not in the journal of "{scene.pov}" '
                    f"(episode {document.number})"
                )
        people = [
            (
                person.label,
                resolver.character(person.character, spot) if person.character else None,
                resolver.npc(person.npc, spot) if person.npc else None,
                resolver.article(person.article, spot) if person.article else None,
                resolver.monster(person.monster, spot) if person.monster else None,
            )
            for person in scene.people
        ]
        scenes.append(
            (
                scene.position,
                scene.title,
                fold_spaces(scene.quote),
                pov_id,
                resolver.place(scene.place_key, spot) if scene.place_key else None,
                people,
            )
        )
    return {
        "title": document.title,
        "days": document.days,
        "journal": document.journal,
        "gm_notes": document.gm_notes,
        "scenes": scenes,
    }


def _current(episode: Episode) -> dict[str, Any]:
    return {
        "title": episode.title,
        "days": episode.days,
        "journal": episode.journal,
        "gm_notes": episode.gm_notes,
        "scenes": [
            (
                scene.position,
                scene.title,
                scene.quote,
                scene.pov_character_id,
                scene.place_id,
                [
                    (row.label, row.character_id, row.npc_id, row.wa_article_id, row.monster_id)
                    for row in scene.people
                ],
            )
            for scene in episode.scenes
        ],
    }


def _apply(db: Session, episode: Episode, state: dict[str, Any], source: str) -> None:
    episode.title = state["title"]
    episode.days = state["days"]
    episode.journal = state["journal"]
    episode.gm_notes = state["gm_notes"]
    episode.source_file = source
    by_position = {scene.position: scene for scene in episode.scenes}
    wanted_positions = {row[0] for row in state["scenes"]}
    for position, scene in list(by_position.items()):
        if position not in wanted_positions:
            episode.scenes.remove(scene)
    db.flush()
    for position, title, quote, pov_id, place_id, people in state["scenes"]:
        scene = by_position.get(position)
        if scene is None:
            scene = EpisodeScene(position=position)
            episode.scenes.append(scene)
        scene.title = title
        scene.quote = quote
        scene.pov_character_id = pov_id
        scene.place_id = place_id
        scene.people = [
            EpisodeScenePerson(
                position=index,
                label=label,
                character_id=character_id,
                npc_id=npc_id,
                wa_article_id=article_id,
                monster_id=monster_id,
            )
            for index, (label, character_id, npc_id, article_id, monster_id) in enumerate(
                people, start=1
            )
        ]
    db.flush()
    episode.scenes.sort(key=lambda scene: scene.position)


def caption_picture(image: SceneImage, title: str) -> None:
    """A picture linked to an episode scene shows the scene title on the TV (if no caption)."""
    if not image.caption:
        image.caption = " ".join(title.split())[:200]
        image.show_title = True


def _adopt(db: Session, episode: Episode, document: EpisodeDocument) -> list[ImportLine]:
    lines: list[ImportLine] = []
    moments = {scene.position: scene.recap_moment for scene in document.scenes}
    recap = db.scalar(select(SessionRecap).where(SessionRecap.number == episode.number))
    for scene in episode.scenes:
        position = moments.get(scene.position)
        label = f"episode {episode.number} scene {scene.position}"
        if position is None or scene.scene_image_id is not None:
            continue
        moment = (
            db.scalar(
                select(RecapMoment).where(
                    RecapMoment.recap_id == recap.id, RecapMoment.position == position
                )
            )
            if recap is not None
            else None
        )
        if moment is None:
            lines.append(
                ImportLine("skipped", label, f"no recap moment {episode.number}.{position}")
            )
            continue
        image = db.get(SceneImage, moment.scene_image_id) if moment.scene_image_id else None
        if image is not None and image.status == "done":
            scene.scene_image_id = image.id
            how = f"Scene Image {image.id}"
        elif moment.image:
            place = db.get(Place, scene.place_id) if scene.place_id else None
            image = scene_images.store_upload(
                db, place, moment.image, scene.quote, caption=scene.title, commit=False
            )
            scene.scene_image_id = image.id
            how = f"bytes of moment {episode.number}.{position} -> Scene Image {image.id}"
        else:
            lines.append(
                ImportLine(
                    "skipped", label, f"recap moment {episode.number}.{position} has no picture"
                )
            )
            continue
        caption_picture(image, scene.title)
        lines.append(ImportLine("adopted", label, how))
    db.flush()
    return lines


def import_episodes(
    db: Session,
    documents: list[EpisodeDocument],
    *,
    dry_run: bool = False,
    adopt_recap_images: bool = False,
) -> list[ImportLine]:
    numbers = [document.number for document in documents]
    duplicates = sorted({number for number in numbers if numbers.count(number) > 1})
    if duplicates:
        raise EpisodeFileError(
            "the same episode number is in several files: "
            + ", ".join(str(number) for number in duplicates)
        )
    resolver = _Resolver(db)
    states = [(document, _wanted(document, resolver)) for document in documents]
    if resolver.problems:
        raise EpisodeFileError("; ".join(dict.fromkeys(resolver.problems)))
    report: list[ImportLine] = []
    try:
        for document, state in states:
            label = f"episode {document.number}"
            detail = f"({len(document.scenes)} scenes)"
            episode = db.scalar(select(Episode).where(Episode.number == document.number))
            if episode is None:
                episode = Episode(number=document.number, visibility="mj")
                db.add(episode)
                _apply(db, episode, state, document.source)
                report.append(ImportLine("created", label, detail))
            elif _current(episode) == state and episode.source_file == document.source:
                report.append(ImportLine("unchanged", label, ""))
            else:
                _apply(db, episode, state, document.source)
                report.append(ImportLine("updated", label, detail))
            if adopt_recap_images:
                report.extend(_adopt(db, episode, document))
        if dry_run:
            db.rollback()
        else:
            db.commit()
    except Exception:
        db.rollback()
        raise
    return report
