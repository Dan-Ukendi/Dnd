"""Episodes: the DM episode pages (the DM-POV « Journal de session » and its illustrated scenes).

DM only for now (`visibility` is ready for a later sharing rule). The texts come from
`source/episodes/*.toml` (`episode_import`); here the DM only manages the pictures: every
picture is a Scene Image (generated, uploaded through `scene_images.store_upload`, or an
existing one linked), shown on the TV with `scene_images.set_display`.
"""

import hashlib
from dataclasses import dataclass, field

from markupsafe import Markup
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Episode,
    EpisodeScene,
    EpisodeScenePerson,
    Place,
    SceneImage,
)
from app.services.access import dm_render_context
from app.services.scenes import scene_images
from app.services.scenes.episode_import import caption_picture
from app.services.scenes.scene_images import SceneExtra
from app.worldanvil.bbcode import render_bbcode, render_text_blocks

LIST_URL = "/mj/aventure/episodes"
PICK_LIMIT = 24


class EpisodeError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


ERROR_MESSAGES = {
    "not_ready": "That Scene Image is not finished.",
    "no_picture": "This scene has no finished picture yet.",
    "missing_file": "Choose a picture to upload.",
    "bad_image": scene_images.ERROR_MESSAGES["bad_image"],
}


def episode_url(number: int) -> str:
    return f"{LIST_URL}/{number}"


def scene_url(scene: EpisodeScene) -> str:
    return f"{episode_url(scene.episode.number)}#episode-scene-{scene.id}"


def all_episodes(db: Session) -> list[Episode]:
    return list(
        db.scalars(select(Episode).options(selectinload(Episode.scenes)).order_by(Episode.number))
    )


def episode_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(Episode)) or 0)


def get_episode(db: Session, number: int) -> Episode | None:
    return db.scalar(
        select(Episode)
        .where(Episode.number == number)
        .options(
            selectinload(Episode.scenes).selectinload(EpisodeScene.pov_character),
            selectinload(Episode.scenes)
            .selectinload(EpisodeScene.people)
            .options(
                selectinload(EpisodeScenePerson.character),
                selectinload(EpisodeScenePerson.npc),
                selectinload(EpisodeScenePerson.article),
                selectinload(EpisodeScenePerson.monster),
            ),
        )
    )


def get_scene(episode: Episode, scene_id: int) -> EpisodeScene | None:
    return next((scene for scene in episode.scenes if scene.id == scene_id), None)


# --- Shelf and list --------------------------------------------------------------------------


@dataclass(frozen=True)
class EpisodeCard:
    number: int
    title: str
    days: str
    scenes: int
    pictures: int
    url: str


def episode_cards(db: Session) -> list[EpisodeCard]:
    return [
        EpisodeCard(
            episode.number,
            episode.title,
            episode.days,
            len(episode.scenes),
            sum(1 for scene in episode.scenes if scene.scene_image_id is not None),
            episode_url(episode.number),
        )
        for episode in all_episodes(db)
    ]


# --- The episode page ------------------------------------------------------------------------


@dataclass(frozen=True)
class PickOption:
    id: int
    label: str


@dataclass(frozen=True)
class PersonLink:
    """Someone in a scene: the printed name and the DM page it opens (None = plain name)."""

    label: str
    href: str | None = None


def person_link(person: EpisodeScenePerson) -> PersonLink:
    href = None
    if person.character is not None:
        character = person.character
        href = (
            f"/mj/articles/{character.main_article_id}"
            if character.main_article_id
            else f"/mj/personnages/{character.id}"
        )
    elif person.npc is not None:
        href = f"/mj/pnj/{person.npc.key}"
    elif person.article is not None and person.article.removed_at is None:
        href = f"/mj/articles/{person.article.wa_id}"
    elif person.monster is not None:
        href = f"/mj/monstres/{person.monster.key}"
    return PersonLink(person.name, href)


@dataclass
class SceneView:
    scene: EpisodeScene
    status: str  # "none" | "pending" | "done" | "failed"
    image: SceneImage | None
    on_display: bool
    pov: str
    place: Place | None
    people: list[PersonLink]
    generate_url: str
    generate_reason: str
    picks: list[PickOption] = field(default_factory=list)
    key: str = ""

    @property
    def ready(self) -> bool:
        return self.status == "done"


@dataclass
class EpisodePage:
    episode: Episode
    journal: Markup
    gm_notes: Markup
    scenes: list[SceneView]


def _picks(db: Session, place_id: int | None, current: int | None) -> list[PickOption]:
    """Finished Scene Images: those of the scene's place first, then the latest others."""
    rows = list(
        db.scalars(
            select(SceneImage)
            .where(SceneImage.status == "done")
            .order_by((SceneImage.place_id == place_id).desc().nulls_last(), SceneImage.id.desc())
            .limit(PICK_LIMIT)
        )
    )
    return [
        PickOption(row.id, f"#{row.id} · {scene_images.scene_label(db, row) or 'No place'}")
        for row in rows
        if row.id != current
    ]


def scene_key(view_status: str, image: SceneImage | None, on_display: bool) -> str:
    parts = (view_status, image.id if image else None, image.caption if image else "", on_display)
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:16]


def scene_view(
    db: Session, scene: EpisodeScene, shown: SceneImage | None, *, picks: bool = True
) -> SceneView:
    image = db.get(SceneImage, scene.scene_image_id) if scene.scene_image_id else None
    status = scene_images.effective_status(image) if image is not None else "none"
    place = db.get(Place, scene.place_id) if scene.place_id else None
    on_display = image is not None and shown is not None and shown.id == image.id
    reason = ""
    if place is None:
        reason = "This scene has no place: add a place_key in the episode file."
    elif not scene_images.is_configured():
        reason = "Image generation is not configured (no Gemini API key)."
    url = f"/mj/scenes/nouvelle?lieu={place.key}&episode={scene.id}" if place is not None else ""
    return SceneView(
        scene=scene,
        status=status,
        image=image,
        on_display=on_display,
        pov=scene.pov_character.name.split()[0] if scene.pov_character else "",
        place=place,
        people=[person_link(person) for person in scene.people if person.name],
        generate_url=url,
        generate_reason=reason,
        picks=_picks(db, scene.place_id, scene.scene_image_id) if picks else [],
        key=scene_key(status, image, on_display),
    )


def build_page(db: Session, episode: Episode) -> EpisodePage:
    context = dm_render_context(db)
    shown = scene_images.displayed(db)
    return EpisodePage(
        episode=episode,
        journal=render_bbcode(episode.journal, context),
        gm_notes=render_text_blocks(episode.gm_notes, context) if episode.gm_notes else Markup(),
        scenes=[scene_view(db, scene, shown) for scene in episode.scenes],
    )


# --- Pictures --------------------------------------------------------------------------------


def link_image(db: Session, scene: EpisodeScene, image: SceneImage) -> None:
    """THE picture of the scene (any status: a pending one shows a spinner until it is done)."""
    scene.scene_image_id = image.id
    caption_picture(image, scene.title)
    db.commit()


def link_existing(db: Session, scene: EpisodeScene, image_id: int) -> None:
    image = db.get(SceneImage, image_id)
    if image is None or image.status != "done":
        raise EpisodeError("not_ready")
    link_image(db, scene, image)


def unlink(db: Session, scene: EpisodeScene) -> None:
    """The scene loses its picture; the Scene Image stays in the archives."""
    scene.scene_image_id = None
    db.commit()


def upload(db: Session, scene: EpisodeScene, data: bytes) -> SceneImage:
    if not data:
        raise EpisodeError("missing_file")
    place = db.get(Place, scene.place_id) if scene.place_id else None
    try:
        image = scene_images.store_upload(
            db, place, data, scene.quote, caption=scene.title, commit=False
        )
    except scene_images.SceneGenerationError as exc:
        db.rollback()
        raise EpisodeError("bad_image") from exc
    link_image(db, scene, image)
    return image


def show(db: Session, scene: EpisodeScene) -> None:
    """« Show on the Display »: the picture goes to the TV with the scene title as caption."""
    image = db.get(SceneImage, scene.scene_image_id) if scene.scene_image_id else None
    if image is None or image.status != "done":
        raise EpisodeError("no_picture")
    caption_picture(image, scene.title)
    scene_images.set_display(db, image)


# --- « Generate picture »: the scene form prefilled ------------------------------------------


@dataclass(frozen=True)
class FormPrefill:
    message: str
    caption: str
    character_ids: set[int]
    extras: list[SceneExtra]


def form_prefill(db: Session, scene: EpisodeScene, place: Place) -> FormPrefill:
    """Message = the quote, the scene's characters ticked, its NPCs and monsters as extras."""
    candidates = {character.id for character in scene_images.candidate_characters(db)}
    ticked = {
        person.character_id
        for person in scene.people
        if person.character_id is not None and person.character_id in candidates
    }
    extras: list[SceneExtra] = []
    for person in scene.people:
        extra = None
        if person.npc_id is not None:
            extra = SceneExtra.parse("npc", str(person.npc_id), 1, "")
        elif person.monster_id is not None:
            extra = SceneExtra.parse("monster", str(person.monster_id), 1, "")
        if extra is not None and len(extras) < scene_images.MAX_EXTRAS:
            extras.append(extra)
    return FormPrefill(
        message=scene.quote[:2000],
        caption=scene.title[:200],
        character_ids=ticked,
        extras=extras,
    )
