"""Session Recaps: a played session told again, moment by moment (app-owned).

Not the player « Session » mode (`app/services/session.py`) and not the TV Display of Scene
Images (`/mj/display`): the presentation of a recap lives at `/…/aventure/sessions/<n>/display`.

Golden rule: everything DM-only (`SessionRecap.gm_notes`, `RecapMoment.gm_note`, `gm_only` lines)
is dropped HERE when the view is built for a player (`build_recap(..., dm=False)`); the player
templates never receive it and there is no JSON endpoint.
"""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field

from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    RECAP_LINE_KINDS,
    STRUCTURE_VISIBILITIES,
    Character,
    MediaAsset,
    Npc,
    Place,
    RecapLine,
    RecapMoment,
    RecapMomentPerson,
    RecapParticipant,
    SceneImage,
    SessionRecap,
    User,
    WaArticle,
    WaImage,
    utcnow,
)
from app.presentation import article_media, media_url
from app.services.access import (
    accessible_article_ids,
    dm_render_context,
    player_render_context,
)
from app.services.characters import characters_of
from app.services.media import find_article
from app.services.media_processing import (
    MAP_EDGE,
    MAX_UPLOAD_BYTES,
    MediaError,
    detect_kind,
    process_raster,
)
from app.services.place_links import PlaceResolver, name_key
from app.services.structures import Link, Viewer, _World
from app.worldanvil.bbcode import ImageRef, RenderContext, render_bbcode, render_text_blocks

LINE_TITLES = {"loot": "Loot and Rewards", "thread": "Open Threads", "encounter": "People Met"}
MAX_PEOPLE = 12
EMPTY = Markup("")
TITLE_LIMIT = 200
LABEL_LIMIT = 100
TEXT_LIMIT = 20000


class RecapError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --- Access ----------------------------------------------------------------------------------


def get_recap(db: Session, number: int) -> SessionRecap | None:
    return db.scalar(select(SessionRecap).where(SessionRecap.number == number))


def all_recaps(db: Session) -> list[SessionRecap]:
    return list(db.scalars(select(SessionRecap).order_by(SessionRecap.number)).all())


def can_open(recap: SessionRecap, user: User) -> bool:
    """DM always; a player only when the recap is revealed and one of his characters was there."""
    if user.is_dm:
        return True
    if not user.is_active or recap.visibility != "joueurs":
        return False
    return any(
        participant.character is not None and participant.character.player_id == user.id
        for participant in recap.participants
    )


def openable_recaps(db: Session, user: User) -> list[SessionRecap]:
    return [recap for recap in all_recaps(db) if can_open(recap, user)]


def recap_of_article(db: Session, wa_id: str, user: User) -> SessionRecap | None:
    recap = db.scalar(select(SessionRecap).where(SessionRecap.wa_article_id == wa_id))
    return recap if recap is not None and can_open(recap, user) else None


# --- Views -----------------------------------------------------------------------------------


@dataclass
class PersonView:
    label: str
    href: str | None = None
    portrait: str | None = None

    @property
    def initial(self) -> str:
        return (self.label.strip()[:1] or "?").upper()


@dataclass
class MomentView:
    id: int
    position: int
    title: str
    place: Link | None
    people: list[PersonView]
    text: Markup
    gm_note: Markup = EMPTY
    image_url: str | None = None
    thumb_url: str | None = None
    image_width: int = 0
    image_height: int = 0
    edit_url: str = ""


@dataclass
class LineView:
    id: int
    kind: str
    text: Markup
    raw: str
    gm_only: bool = False
    resolved: bool = False
    resolved_note: str = ""


@dataclass
class RecapView:
    number: int
    title: str
    summary: Markup
    places: str
    dm: bool
    url: str
    display_url: str
    visibility: str = "mj"
    gm_notes: Markup = EMPTY
    gm_notes_raw: str = ""
    summary_raw: str = ""
    report_href: str | None = None
    report_title: str = ""
    participants: list[PersonView] = field(default_factory=list)
    moments: list[MomentView] = field(default_factory=list)
    loot: list[LineView] = field(default_factory=list)
    threads: list[LineView] = field(default_factory=list)
    encounters: list[LineView] = field(default_factory=list)

    @property
    def revealed(self) -> bool:
        return self.visibility == "joueurs"

    @property
    def slide_count(self) -> int:
        return len(self.moments) + 1


@dataclass
class _Reader:
    """What one viewer may read: links and portraits come only from the existing rules."""

    db: Session
    viewer: Viewer
    context: RenderContext
    world: _World
    user: User | None  # None = the TV Display (DM viewer, no player)

    @property
    def dm(self) -> bool:
        return self.viewer.dm

    def portrait(self, asset: MediaAsset | None) -> str | None:
        if asset is None:
            return None
        if self.dm:
            return media_url(asset, "thumb")
        if asset.character_id is not None:
            character = self.db.get(Character, asset.character_id)
            if character is None or self.user is None or character.player_id != self.user.id:
                return None
            return media_url(asset, "thumb")
        if asset.wa_article_id and asset.wa_article_id in self.viewer.accessible:
            return media_url(asset, "thumb")
        return None

    def article_portrait(self, article: WaArticle | None) -> str | None:
        if article is None or not self.viewer.can_read(article):
            return None
        return self.portrait(article_media(article, "portrait"))

    def character(self, character: Character, label: str) -> PersonView:
        article = character.main_article
        if self.dm:
            href = (
                self.viewer.href(article)
                if article is not None and article.removed_at is None
                else f"/mj/personnages/{character.id}"
            )
        elif self.user is not None and character.player_id == self.user.id:
            href = "/joueur/profil"
        else:
            href = self.viewer.href(article)
        portrait = self.portrait(character.portrait) or self.article_portrait(article)
        return PersonView(label or character.name, href, portrait)

    def person(self, row: RecapMomentPerson) -> PersonView:
        if row.character is not None:
            return self.character(row.character, row.label)
        if row.npc is not None:
            npc = row.npc
            article = self.world.article(npc.wa_article_id) or (
                self.db.get(WaArticle, npc.wa_article_id) if npc.wa_article_id else None
            )
            return PersonView(
                row.label or npc.name, self.world.npc_href(npc), self.article_portrait(article)
            )
        if row.article is not None:
            org_href = (
                self._places().organisation(row.label or row.article.title, row.article.wa_id).href
            )
            return PersonView(
                row.label or row.article.title,
                org_href or self.viewer.href(row.article),
                self.article_portrait(row.article),
            )
        # A plain name: an app organisation of that exact name gets its fiche.
        rows = self._places().orgs_by_name.get(name_key(row.label), [])
        href = self.world.organisation_href(rows[0]) if len(rows) == 1 else None
        return PersonView(row.label, href)

    def place(self, moment: RecapMoment) -> Link | None:
        label = moment.place_name or (moment.place.name if moment.place else "")
        if not label:
            return None
        return Link(label, self._places().resolve(moment.place_name, moment.place_id).href)

    def _places(self) -> PlaceResolver:
        resolver = self.__dict__.get("_resolver")
        if resolver is None:
            resolver = self.__dict__["_resolver"] = PlaceResolver(self.db, self.viewer, self.world)
        return resolver


def _reader(db: Session, user: User) -> _Reader:
    if user.is_dm:
        viewer = Viewer(dm=True)
        context = dm_render_context(db)
    else:
        viewer = Viewer(
            dm=False,
            accessible=frozenset(accessible_article_ids(db, user)),
            linked_npcs=frozenset(
                relation.npc_id
                for character in characters_of(db, user)
                for relation in character.relations
                if relation.npc_id is not None
            ),
        )
        context = player_render_context(db, user)
    return _Reader(db, viewer, context, _World(db, viewer, context), user)


def recap_url(number: int, dm: bool) -> str:
    return f"{'/mj' if dm else '/joueur'}/aventure/sessions/{number}"


def _image_urls(base: str, moment: RecapMoment) -> tuple[str | None, str | None]:
    if not moment.has_image:
        return None, None
    version = moment.image_etag[:12]
    root = f"{base}/moments/{moment.id}"
    return f"{root}/image?v={version}", f"{root}/vignette?v={version}"


def build_recap(db: Session, recap: SessionRecap, user: User) -> RecapView:
    """The view of a recap for this user; DM-only texts never leave this function for a player."""
    reader = _reader(db, user)
    dm = reader.dm
    base = recap_url(recap.number, dm)
    view = RecapView(
        number=recap.number,
        title=recap.title or f"Session {recap.number}",
        summary=render_bbcode(recap.summary, reader.context),
        places=recap.places,
        dm=dm,
        url=base,
        display_url=f"{base}/display",
        visibility=recap.visibility,
    )
    if dm:
        view.gm_notes = render_text_blocks(recap.gm_notes, reader.context)
        view.gm_notes_raw = recap.gm_notes
        view.summary_raw = recap.summary
    if recap.article is not None:
        view.report_href = reader.viewer.href(recap.article)
        view.report_title = recap.article.title if dm or view.report_href else ""
    view.participants = [
        reader.character(participant.character, participant.label)
        if participant.character is not None
        else PersonView(participant.label)
        for participant in recap.participants
        if participant.character is not None or participant.label
    ]
    for moment in recap.moments:
        image_url, thumb_url = _image_urls(base, moment)
        view.moments.append(
            MomentView(
                id=moment.id,
                position=moment.position,
                title=moment.title,
                place=reader.place(moment),
                people=[reader.person(row) for row in moment.people if _shown(row)],
                text=render_text_blocks(moment.text, reader.context),
                gm_note=render_text_blocks(moment.gm_note, reader.context) if dm else EMPTY,
                image_url=image_url,
                thumb_url=thumb_url,
                image_width=moment.image_width,
                image_height=moment.image_height,
                edit_url=f"{base}/moments/{moment.id}" if dm else "",
            )
        )
    for line in recap.lines:
        if line.gm_only and not dm:
            continue
        item = LineView(
            id=line.id,
            kind=line.kind,
            text=render_bbcode(line.text, reader.context),
            raw=line.text if dm else "",
            gm_only=line.gm_only,
            resolved=line.resolved,
            resolved_note=line.resolved_note,
        )
        {"loot": view.loot, "thread": view.threads, "encounter": view.encounters}[line.kind].append(
            item
        )
    return view


def _shown(row: RecapMomentPerson) -> bool:
    return bool(row.label or row.character or row.npc or row.article)


# --- The TV Display (a screen the players look at) ------------------------------------------------

# Text length classes of a screen: the TV cannot scroll, so the type gets smaller as the text grows.
SCREEN_SIZES = ((260, "s"), (520, "m"), (1000, "l"), (2000, "xl"))


def screen_render_context(db: Session) -> RenderContext:
    """Render texts for the TV: no link (nothing to click), restricted BBCode dropped as for a
    player, only public World Anvil images."""
    public = {
        image.wa_id: ImageRef(image.url or "", image.title or "")
        for image in db.scalars(
            select(WaImage).where(WaImage.url.is_not(None), WaImage.player_visible.is_(True))
        )
    }
    return RenderContext(
        resolve_article=lambda _wa_id: None,
        resolve_article_url=lambda _url: None,
        resolve_image=public.get,
        player_mode=True,
    )


def screen_size(length: int) -> str:
    """Size class of a TV screen's text (also used by a place's Display text)."""
    return next((size for limit, size in SCREEN_SIZES if length <= limit), "xxl")


@dataclass
class RecapScreen:
    """One screen of a Session Recap played on the TV Display. Player-facing only: no DM note,
    no DM-only line; people show their portrait (the DM chose to project them), never a link."""

    recap_id: int
    number: int
    session_title: str
    index: int  # 0-based; the last screen is the end screen
    total: int
    kind: str  # "moment" | "end"
    title: str
    moment_id: int | None = None
    place: str = ""
    people: list[PersonView] = field(default_factory=list)
    text: Markup = EMPTY
    size: str = "s"
    image_url: str | None = None
    thumb_url: str | None = None
    next_image_url: str | None = None
    loot: list[LineView] = field(default_factory=list)
    threads: list[LineView] = field(default_factory=list)
    digest: str = ""

    @property
    def position(self) -> int:
        return self.index + 1

    @property
    def key(self) -> str:
        return f"recap-{self.recap_id}-{self.index}-{self.digest}"

    @property
    def label(self) -> str:
        """« Session 2 · 5 / 16 · La hache » for the strip and the Remote."""
        return f"Session {self.number} · {self.position} / {self.total} · {self.title}"


def screen_count(recap: SessionRecap) -> int:
    return len(recap.moments) + 1


def recap_screen(db: Session, recap: SessionRecap, index: int) -> RecapScreen:
    """The screen `index` (clamped) of the recap as the TV shows it."""
    total = screen_count(recap)
    index = min(max(index, 0), total - 1)
    viewer = Viewer(dm=True)
    links = dm_render_context(db)
    reader = _Reader(db, viewer, links, _World(db, viewer, links), None)
    context = screen_render_context(db)
    base = recap_url(recap.number, True)
    moments = list(recap.moments)
    screen = RecapScreen(
        recap_id=recap.id,
        number=recap.number,
        session_title=recap.title or f"Session {recap.number}",
        index=index,
        total=total,
        kind="end",
        title="",
    )
    if index < len(moments):
        moment = moments[index]
        screen.kind = "moment"
        screen.moment_id = moment.id
        screen.title = moment.title
        place = reader.place(moment)
        screen.place = place.label if place else ""
        screen.people = [
            PersonView(person.label, None, person.portrait)
            for person in (reader.person(row) for row in moment.people if _shown(row))
        ]
        screen.text = render_text_blocks(moment.text, context)
        screen.size = screen_size(len(moment.text) + 40 * len(screen.people))
        screen.image_url, screen.thumb_url = _image_urls(base, moment)
        if index + 1 < len(moments):
            screen.next_image_url = _image_urls(base, moments[index + 1])[0]
        sources = [screen.title, screen.place, moment.text, moment.image_etag]
        sources += [f"{person.label}|{person.portrait}" for person in screen.people]
    else:
        for line in recap.lines:
            if line.gm_only or line.kind not in ("loot", "thread"):
                continue
            item = LineView(
                id=line.id,
                kind=line.kind,
                text=render_bbcode(line.text, context),
                raw="",
                resolved=line.resolved,
                resolved_note=line.resolved_note,
            )
            (screen.loot if line.kind == "loot" else screen.threads).append(item)
        screen.title = "Loot and Open Threads" if screen.loot or screen.threads else "The End"
        # Two columns side by side: the longer one decides the size of the type.
        screen.size = screen_size(
            max(
                sum(len(line.text.striptags()) + 30 for line in column)
                for column in (screen.loot, screen.threads)
            )
        )
        sources = [screen.title] + [str(line.text) for line in screen.loot + screen.threads]
    sources.append(screen.session_title)
    screen.digest = hashlib.sha256("\x1f".join(sources).encode()).hexdigest()[:10]
    return screen


@dataclass
class RecapCard:
    number: int
    title: str
    moments: int
    url: str
    display_url: str
    revealed: bool


def recap_cards(db: Session, user: User) -> list[RecapCard]:
    cards = []
    for recap in openable_recaps(db, user):
        url = recap_url(recap.number, user.is_dm)
        cards.append(
            RecapCard(
                recap.number,
                recap.title or f"Session {recap.number}",
                len(recap.moments),
                url,
                f"{url}/display",
                recap.visibility == "joueurs",
            )
        )
    return cards


# --- DM edits (each sets `edited_at`: the importer then keeps the recap) -------------------------


def _touch(recap: SessionRecap) -> None:
    recap.edited_at = utcnow()


def _clean(value: str, limit: int) -> str:
    return value.strip()[:limit]


def create_recap(db: Session, number: int, title: str) -> SessionRecap:
    if number < 1 or number > 9999:
        raise RecapError("bad_number")
    if get_recap(db, number) is not None:
        raise RecapError("number_taken")
    recap = SessionRecap(number=number, title=_clean(title, TITLE_LIMIT), visibility="mj")
    _touch(recap)
    db.add(recap)
    db.commit()
    return recap


def update_recap(
    db: Session,
    recap: SessionRecap,
    *,
    title: str,
    summary: str,
    places: str,
    gm_notes: str,
    report: str,
) -> None:
    article_id: str | None = None
    if report.strip():
        article_id = _article_by_title(db, report)
        if article_id is None:
            raise RecapError("report_missing")
    recap.title = _clean(title, TITLE_LIMIT)
    recap.summary = summary.strip()[:TEXT_LIMIT]
    recap.places = places.strip()[:TEXT_LIMIT]
    recap.gm_notes = gm_notes.strip()[:TEXT_LIMIT]
    recap.wa_article_id = article_id
    _touch(recap)
    db.commit()


def set_visibility(db: Session, recap: SessionRecap, value: str) -> None:
    if value not in STRUCTURE_VISIBILITIES:
        raise RecapError("bad_value")
    recap.visibility = value
    _touch(recap)
    db.commit()


def delete_recap(db: Session, recap: SessionRecap) -> None:
    db.delete(recap)
    db.commit()


def _renumber(recap: SessionRecap) -> None:
    for index, moment in enumerate(recap.moments, start=1):
        moment.position = index


def get_moment(recap: SessionRecap, moment_id: int) -> RecapMoment | None:
    return next((moment for moment in recap.moments if moment.id == moment_id), None)


def add_moment(db: Session, recap: SessionRecap, title: str = "") -> RecapMoment:
    moment = RecapMoment(
        position=len(recap.moments) + 1, title=_clean(title, TITLE_LIMIT) or "New Scene"
    )
    recap.moments.append(moment)
    _touch(recap)
    db.commit()
    return moment


@dataclass
class PersonEntry:
    label: str
    target: str = ""  # "c:<id>", "n:<id>", "a:<wa_id>" or "" (free name)


def update_moment(
    db: Session,
    moment: RecapMoment,
    *,
    title: str,
    place_name: str,
    place_key: str,
    text: str,
    gm_note: str,
    people: Iterable[PersonEntry],
) -> None:
    place_id: int | None = None
    if place_key.strip():
        place_id = db.scalar(select(Place.id).where(Place.key == place_key.strip()))
        if place_id is None:
            raise RecapError("place_missing")
    rows = [_person_row(db, entry) for entry in people]
    rows = [row for row in rows if row is not None][:MAX_PEOPLE]
    moment.title = _clean(title, TITLE_LIMIT)
    moment.place_name = _clean(place_name, TITLE_LIMIT)
    moment.place_id = place_id
    moment.text = text.strip()[:TEXT_LIMIT]
    moment.gm_note = gm_note.strip()[:TEXT_LIMIT]
    moment.people = []
    db.flush()
    for index, row in enumerate(rows, start=1):
        row.position = index
        moment.people.append(row)
    _touch(moment.recap)
    db.commit()


def _person_row(db: Session, entry: PersonEntry) -> RecapMomentPerson | None:
    label = _clean(entry.label, LABEL_LIMIT)
    kind, _, value = entry.target.partition(":")
    row = RecapMomentPerson(label=label)
    if kind == "c" and value.isdigit():
        character = db.get(Character, int(value))
        if character is None:
            raise RecapError("person_missing")
        row.character_id = character.id
        row.label = label if label and label != character.name else ""
    elif kind == "n" and value.isdigit():
        npc = db.get(Npc, int(value))
        if npc is None:
            raise RecapError("person_missing")
        row.npc_id = npc.id
        row.label = label if label and label != npc.name else ""
    elif kind == "a" and value:
        article = db.get(WaArticle, value)
        if article is None or article.removed_at is not None:
            raise RecapError("person_missing")
        row.wa_article_id = article.wa_id
        row.label = label if label and label != article.title else ""
    elif entry.target:
        raise RecapError("person_missing")
    elif not label:
        return None
    return row


def person_target(row: RecapMomentPerson) -> str:
    if row.character_id is not None:
        return f"c:{row.character_id}"
    if row.npc_id is not None:
        return f"n:{row.npc_id}"
    if row.wa_article_id is not None:
        return f"a:{row.wa_article_id}"
    return ""


@dataclass
class PersonChoices:
    characters: list[tuple[str, str]]
    npcs: list[tuple[str, str]]
    articles: list[tuple[str, str]]


def person_choices(db: Session) -> PersonChoices:
    return PersonChoices(
        characters=[
            (f"c:{row.id}", row.name)
            for row in db.scalars(select(Character).order_by(Character.name))
        ],
        npcs=[(f"n:{row.id}", row.name) for row in db.scalars(select(Npc).order_by(Npc.name))],
        articles=[
            (f"a:{row.wa_id}", row.title)
            for row in db.scalars(
                select(WaArticle)
                .where(WaArticle.removed_at.is_(None), WaArticle.template_type == "person")
                .order_by(WaArticle.title)
            )
        ],
    )


def place_choices(db: Session) -> list[tuple[str, str]]:
    return [(row.key, row.name) for row in db.scalars(select(Place).order_by(Place.name))]


def move_moment(db: Session, moment: RecapMoment, step: int) -> None:
    recap = moment.recap
    moments = list(recap.moments)
    index = moments.index(moment)
    target = index + step
    if step not in (-1, 1) or not 0 <= target < len(moments):
        return
    moments[index], moments[target] = moments[target], moments[index]
    for position, row in enumerate(moments, start=1):
        row.position = position
    _touch(recap)
    db.commit()
    db.refresh(recap)


def delete_moment(db: Session, moment: RecapMoment) -> None:
    recap = moment.recap
    recap.moments.remove(moment)
    db.flush()
    _renumber(recap)
    _touch(recap)
    db.commit()


def _store_image(moment: RecapMoment, full: bytes, thumb: bytes, width: int, height: int) -> None:
    moment.image = full
    moment.thumbnail = thumb
    moment.image_width = width
    moment.image_height = height
    moment.image_etag = hashlib.sha256(full).hexdigest()[:32]


def attach_image(db: Session, moment: RecapMoment, data: bytes) -> None:
    if not data:
        raise MediaError("empty_file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise MediaError("file_too_large")
    if detect_kind(data) != "raster":
        raise MediaError("unsupported_type")
    processed = process_raster(data, MAP_EDGE)
    full = processed.full
    thumb = next(variant for variant in processed.variants if variant.name == "thumb")
    _store_image(moment, full.data, thumb.data, full.width or 0, full.height or 0)
    moment.scene_image_id = None
    _touch(moment.recap)
    db.commit()


def attach_scene_image(db: Session, moment: RecapMoment, scene_image_id: int) -> None:
    scene = db.get(SceneImage, scene_image_id)
    if scene is None or scene.status != "done" or not scene.image:
        raise RecapError("scene_not_ready")
    _store_image(
        moment, scene.image, scene.thumbnail or scene.image, scene.width or 0, scene.height or 0
    )
    moment.scene_image_id = scene.id
    _touch(moment.recap)
    db.commit()


def remove_image(db: Session, moment: RecapMoment) -> None:
    moment.image = None
    moment.thumbnail = None
    moment.image_width = 0
    moment.image_height = 0
    moment.image_etag = ""
    moment.scene_image_id = None
    _touch(moment.recap)
    db.commit()


def generated_images(db: Session, limit: int = 30) -> list[tuple[int, str]]:
    rows = db.execute(
        select(SceneImage.id, SceneImage.place_name, SceneImage.created_at)
        .where(SceneImage.status == "done")
        .order_by(SceneImage.id.desc())
        .limit(limit)
    ).all()
    return [
        (row.id, f"{row.place_name or 'Scene'} · {row.created_at:%Y-%m-%d %H:%M}") for row in rows
    ]


def get_line(recap: SessionRecap, line_id: int) -> RecapLine | None:
    return next((line for line in recap.lines if line.id == line_id), None)


def add_line(db: Session, recap: SessionRecap, kind: str, text: str, gm_only: bool) -> RecapLine:
    if kind not in RECAP_LINE_KINDS:
        raise RecapError("bad_value")
    if not text.strip():
        raise RecapError("empty_text")
    position = 1 + max((line.position for line in recap.lines if line.kind == kind), default=0)
    line = RecapLine(kind=kind, position=position, text=text.strip()[:TEXT_LIMIT], gm_only=gm_only)
    recap.lines.append(line)
    _touch(recap)
    db.commit()
    return line


def update_line(
    db: Session, line: RecapLine, *, text: str, gm_only: bool, resolved: bool, note: str
) -> None:
    if not text.strip():
        raise RecapError("empty_text")
    line.text = text.strip()[:TEXT_LIMIT]
    line.gm_only = gm_only
    line.resolved = resolved and line.kind == "thread"
    line.resolved_note = _clean(note, LABEL_LIMIT) if line.resolved else ""
    _touch(line.recap)
    db.commit()


def delete_line(db: Session, line: RecapLine) -> None:
    recap = line.recap
    recap.lines.remove(line)
    _touch(recap)
    db.commit()


def _article_by_title(db: Session, title: str) -> str | None:
    try:
        return find_article(db, title=title.strip()).wa_id
    except LookupError:
        return None


def load_recap(db: Session, number: int) -> SessionRecap | None:
    return db.scalar(
        select(SessionRecap)
        .options(
            selectinload(SessionRecap.participants).selectinload(RecapParticipant.character),
            selectinload(SessionRecap.moments).selectinload(RecapMoment.people),
            selectinload(SessionRecap.lines),
        )
        .where(SessionRecap.number == number)
    )
