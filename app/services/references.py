"""« Linked From »: what points at a place, an NPC or an app organisation (DM only).

The app equivalent of `articles.backlinks` for app entities. It reads ONLY links that are
already stored (foreign keys, JSONB keys and ids), one small query per kind of link, and
leaves out what the page already shows elsewhere (an owner, a listed inhabitant, a member
with a position, the place's own City Map). Nothing is stored and nothing is computed for a
player: `references_to` answers an empty list unless the viewer is the DM, and the fiche
builders call it only under `viewer.dm`.

Known limits (2026-12-09):
- Free-text links are NOT covered: dossier event places, people and organisations, and
  timeline event places are names resolved at render time (`place_links.PlaceResolver`),
  not stored links; reversing them means resolving every event of the campaign per page.
- Session Recaps are not covered on purpose (no entry point any more, removal pending).
- People groups: only the group SOURCE (place, organisation) and EXPLICIT member rows count;
  derived membership is computed at render time by `person_groups` and is not recomputed here.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session, contains_eager

from app.models import (
    Artefact,
    BattleMap,
    Character,
    CharacterRelation,
    Episode,
    EpisodeScene,
    EpisodeScenePerson,
    LoreStory,
    Npc,
    Organisation,
    PersonGroup,
    PersonGroupMember,
    Place,
    PlaceMap,
    PlaceOccupant,
    Position,
    SceneImage,
)
from app.services.structures import DWELLING, _World, in_tree

CITY_KIND = "ville"
BUILDING_KIND = "batiment"
SCENE_LIMIT = 12
PEOPLE_GROUPS_HREF = "{base}?section=personnage#groupe-{key}"


@dataclass(frozen=True)
class RefLink:
    label: str
    href: str | None
    note: str = ""


@dataclass(frozen=True)
class RefGroup:
    key: str
    label: str
    links: list[RefLink]

    @property
    def count(self) -> int:
        return len(self.links)


def link_count(groups: list[RefGroup] | None) -> int:
    return sum(group.count for group in groups or [])


def references_to(db: Session, world: _World, target: Place | Npc | Organisation) -> list[RefGroup]:
    """The groups of links pointing at `target`, empty groups left out (DM only)."""
    if not world.viewer.dm:
        return []
    if isinstance(target, Place):
        groups = _place_groups(db, world, target)
    elif isinstance(target, Npc):
        groups = _npc_groups(db, world, target)
    else:
        groups = _organisation_groups(db, world, target)
    return [group for group in groups if group is not None and group.links]


# --- Shared readers ---------------------------------------------------------------------------


def _group(key: str, label: str, links: list[RefLink]) -> RefGroup | None:
    return RefGroup(key, label, links) if links else None


def _lore(db: Session, kind: str, key: str) -> RefGroup | None:
    """App lore stories and artefacts whose `related` JSONB names this key."""
    from app.services import lore

    needle = [{"kind": kind, "key": key}]
    stories = db.scalars(
        select(LoreStory)
        .where(LoreStory.related.contains(needle))
        .order_by(LoreStory.kind, LoreStory.title)
    ).all()
    artefacts = db.scalars(
        select(Artefact).where(Artefact.related.contains(needle)).order_by(Artefact.name)
    ).all()
    links = [
        RefLink(
            story.title,
            lore.story_href(story, lore.DM_SCOPE),
            "Tale" if story.kind == lore.LEGEND else "Book",
        )
        for story in stories
    ]
    links += [
        RefLink(artefact.title, lore.artefact_href(artefact, lore.DM_SCOPE), "Artifact")
        for artefact in artefacts
    ]
    return _group("lore", "Lore", links)


def _group_href(world: _World, group: PersonGroup) -> str:
    return PEOPLE_GROUPS_HREF.format(base=world.viewer.base, key=group.key)


def _episode_links(scenes: list[EpisodeScene]) -> list[RefLink]:
    from app.services.episodes import scene_url

    return [
        RefLink(
            f"Episode {scene.episode.number} · {scene.title}",
            scene_url(scene),
            scene.episode.title,
        )
        for scene in scenes
    ]


def _episode_scenes(db: Session, condition: ColumnElement[bool]) -> list[EpisodeScene]:
    return list(
        db.scalars(
            select(EpisodeScene)
            .join(EpisodeScene.episode)
            .options(contains_eager(EpisodeScene.episode))
            .where(condition)
            .order_by(Episode.number, EpisodeScene.position, EpisodeScene.id)
        )
    )


def _place_label(world: _World, place: Place | None) -> str:
    if place is None:
        return ""
    parent = world.places.get(place.parent_id) if place.parent_id else None
    return f"{place.name} · {parent.name}" if parent is not None else place.name


def _npc_link(world: _World, npc: Npc) -> RefLink:
    return RefLink(npc.name, world.npc_href(npc), npc.title)


# --- Place ------------------------------------------------------------------------------------


def _place_groups(db: Session, world: _World, place: Place) -> list[RefGroup | None]:
    return [
        _seated(world, place),
        _people_here(db, world, place),
        _group(
            "episodes",
            "Episodes",
            _episode_links(_episode_scenes(db, EpisodeScene.place_id == place.id)),
        ),
        _lore(db, "place", place.key),
        _place_people_groups(db, world, place),
        _city_maps(db, world, place),
        _battle_maps(db, place),
    ]


def _seated(world: _World, place: Place) -> RefGroup | None:
    """Organisations seated here that the page does not already name as the owner."""
    owner = world.owner_of(place)
    links = [
        RefLink(row.name, world.organisation_href(row), row.kind)
        for row in sorted(world.organisations.values(), key=lambda row: (row.position, row.id))
        if row.place_id == place.id and world.owner(organisation_id=row.id) != owner
    ]
    return _group("seat", "Seat of", links)


def _listed_people(world: _World, place: Place) -> tuple[set[int], set[str]]:
    """NPC ids and WA person ids the place page already lists through a position."""
    article = world.article(place.wa_article_id)
    building_type = (article.building_type if article is not None else None) or (
        world.default_building_type(place)
    )
    if place.kind == BUILDING_KIND and building_type == DWELLING:
        scope = {place.id} | {row.id for row in world.descendants(place.id)}
        positions = [row for row in world.ordered if row.place_id in scope or row.site_id in scope]
    else:
        positions = [
            row
            for row in world.local_positions(place)
            if in_tree(row) or (row.is_staff and row.in_hierarchy)
        ]
        positions += [
            row
            for row in world.ordered
            if not row.in_hierarchy and place.id in (row.site_id, row.place_id)
        ]
    return _identities(positions)


def _identities(positions: list[Position]) -> tuple[set[int], set[str]]:
    npc_ids = {row.npc_id for row in positions if row.npc_id is not None}
    article_ids = {row.person_article_id for row in positions if row.person_article_id}
    return npc_ids, article_ids


def _people_here(db: Session, world: _World, place: Place) -> RefGroup | None:
    """NPCs whose `place` is this place and that no list of the page shows yet."""
    if place.kind == CITY_KIND:
        return None  # « People by Organization » already lists every NPC of a city.
    candidates = [
        npc
        for npc in sorted(world.npcs.values(), key=lambda row: (row.position, row.id))
        if npc.place_id == place.id
    ]
    if not candidates:
        return None
    npc_ids, article_ids = _listed_people(world, place)
    npc_ids |= set(
        db.scalars(
            select(PlaceOccupant.npc_id).where(
                PlaceOccupant.place_id == place.id,
                PlaceOccupant.present.is_(True),
                PlaceOccupant.npc_id.is_not(None),
            )
        )
    )
    links = [
        _npc_link(world, npc)
        for npc in candidates
        if npc.id not in npc_ids and not (npc.wa_article_id and npc.wa_article_id in article_ids)
    ]
    return _group("people", "People Found Here", links)


def _place_people_groups(db: Session, world: _World, place: Place) -> RefGroup | None:
    rows = db.scalars(
        select(PersonGroup)
        .where(PersonGroup.place_id == place.id)
        .order_by(PersonGroup.position, PersonGroup.id)
    ).all()
    links = [RefLink(row.name, _group_href(world, row)) for row in rows]
    return _group("groups", "People Groups", links)


def _city_maps(db: Session, world: _World, place: Place) -> RefGroup | None:
    """The City Map of an ancestor that draws this place (a tier, node, child or spot)."""
    ancestors: list[Place] = []
    seen = {place.id}
    current = world.places.get(place.parent_id) if place.parent_id else None
    while current is not None and current.id not in seen:
        seen.add(current.id)
        ancestors.append(current)
        current = world.places.get(current.parent_id) if current.parent_id else None
    if not ancestors:
        return None
    rows = db.scalars(
        select(PlaceMap).where(PlaceMap.place_id.in_([row.id for row in ancestors]))
    ).all()
    by_place = {row.place_id: row for row in rows}
    links = []
    for ancestor in ancestors:  # nearest first
        row = by_place.get(ancestor.id)
        if row is not None and place.key in _drawn_keys(row.data or {}):
            label = row.title or f"Map of {ancestor.name}"
            links.append(RefLink(label, f"{world.viewer.root}/lieux/{ancestor.key}/plan"))
    return _group("maps", "City Map", links)


def _drawn_keys(data: dict[str, Any]) -> set[str]:
    """The place keys a map file draws: tier bands, nodes, their children and spots."""
    keys: set[str] = set()
    for tier in data.get("tiers", []) or []:
        keys.add(str(tier.get("key") or ""))
    for node in data.get("nodes", []) or []:
        keys.add(str(node.get("key") or ""))
        keys.update(str(child) for child in node.get("children", []) or [])
    for spot in data.get("spots", []) or []:
        keys.add(str(spot.get("key") or ""))
    keys.discard("")
    return keys


def _battle_maps(db: Session, place: Place) -> RefGroup | None:
    rows = db.execute(
        select(BattleMap.id, BattleMap.name, BattleMap.cols, BattleMap.rows)
        .where(BattleMap.place_id == place.id, BattleMap.status == "done")
        .order_by(BattleMap.id)
    ).all()
    links = [
        RefLink(name, f"/mj/combat/cartes/{map_id}", f"{cols} x {rows_} squares")
        for map_id, name, cols, rows_ in rows
    ]
    return _group("battle-maps", "Battle Maps", links)


# --- NPC --------------------------------------------------------------------------------------


def _npc_groups(db: Session, world: _World, npc: Npc) -> list[RefGroup | None]:
    return [
        _characters(db, npc),
        _usually_present(db, world, npc),
        _group(
            "episodes",
            "Episodes",
            _episode_links(
                _episode_scenes(
                    db,
                    EpisodeScene.id.in_(
                        select(EpisodeScenePerson.scene_id).where(
                            EpisodeScenePerson.npc_id == npc.id
                        )
                    ),
                )
            ),
        ),
        _scenes(db, world, npc),
        _npc_people_groups(db, world, npc),
        _lore(db, "npc", npc.key),
    ]


def _character_href(character: Character) -> str:
    """The DM page of a played character, as the DM character lists link it."""
    if character.main_article_id:
        return f"/mj/articles/{character.main_article_id}#relations"
    return f"/mj/personnages/{character.id}"


def _characters(db: Session, npc: Npc) -> RefGroup | None:
    rows = db.execute(
        select(CharacterRelation.role, Character)
        .join(Character, Character.id == CharacterRelation.character_id)
        .where(CharacterRelation.npc_id == npc.id)
        .order_by(Character.name, CharacterRelation.position, CharacterRelation.id)
    ).all()
    notes: dict[int, list[str]] = {}
    characters: dict[int, Character] = {}
    for role, character in rows:
        characters.setdefault(character.id, character)
        if role and role not in notes.setdefault(character.id, []):
            notes[character.id].append(role)
    links = [
        RefLink(character.name, _character_href(character), " · ".join(notes.get(cid, [])))
        for cid, character in characters.items()
    ]
    return _group("characters", "Connected Characters", links)


def _usually_present(db: Session, world: _World, npc: Npc) -> RefGroup | None:
    rows = db.scalars(
        select(PlaceOccupant)
        .where(PlaceOccupant.npc_id == npc.id)
        .order_by(PlaceOccupant.place_id, PlaceOccupant.position, PlaceOccupant.id)
    ).all()
    links = []
    seen: set[int] = set()
    for row in rows:
        place = world.places.get(row.place_id)
        if place is None or place.id in seen:
            continue
        seen.add(place.id)
        links.append(RefLink(_place_label(world, place), world.place_href(place), row.spot))
    return _group("present", "Usually Present At", links)


def _scenes(db: Session, world: _World, npc: Npc) -> RefGroup | None:
    """Finished Scene Images where the DM added this NPC (`extras` JSONB), latest first."""
    rows = db.execute(
        select(SceneImage.id, SceneImage.place_id, SceneImage.place_name, SceneImage.created_at)
        .where(
            SceneImage.extras.contains([{"kind": "npc", "id": npc.id}]),
            SceneImage.status == "done",
        )
        .order_by(SceneImage.created_at.desc(), SceneImage.id.desc())
        .limit(SCENE_LIMIT)
    ).all()
    links = [
        RefLink(
            _place_label(world, world.places.get(place_id) if place_id else None)
            or place_name
            or "Place removed",
            f"/mj/scenes/{scene_id}",
            f"{created.day} {created:%b %Y}",
        )
        for scene_id, place_id, place_name, created in rows
    ]
    return _group("scenes", "Scenes", links)


def _npc_people_groups(db: Session, world: _World, npc: Npc) -> RefGroup | None:
    rows = db.execute(
        select(PersonGroup, PersonGroupMember.note)
        .join(PersonGroupMember, PersonGroupMember.group_id == PersonGroup.id)
        .where(PersonGroupMember.npc_id == npc.id, PersonGroupMember.excluded.is_(False))
        .order_by(PersonGroup.position, PersonGroup.id)
    ).all()
    links = [RefLink(group.name, _group_href(world, group), note) for group, note in rows]
    return _group("groups", "People Groups", links)


# --- Organisation -----------------------------------------------------------------------------


def _organisation_groups(
    db: Session, world: _World, organisation: Organisation
) -> list[RefGroup | None]:
    return [
        _unplaced_members(world, organisation),
        _organisation_people_groups(db, world, organisation),
        _lore(db, "organisation", organisation.key),
    ]


def _unplaced_members(world: _World, organisation: Organisation) -> RefGroup | None:
    """NPCs and roles of the organisation that no position of the organisation shows."""
    owner = world.owner(organisation_id=organisation.id)
    positions = [row for row in world.ordered if world.owner_of(row) == owner]
    npc_ids, article_ids = _identities(positions)
    role_ids = {row.npc_role_id for row in positions if row.npc_role_id is not None}
    links = [
        _npc_link(world, npc)
        for npc in sorted(world.npcs.values(), key=lambda row: (row.position, row.id))
        if world.owner_of(npc) == owner
        and npc.id not in npc_ids
        and not (npc.wa_article_id and npc.wa_article_id in article_ids)
    ]
    links += [
        RefLink(role.name, world.role_href(role), "Role")
        for role in sorted(world.roles.values(), key=lambda row: (row.position, row.id))
        if world.owner_of(role) == owner and role.id not in role_ids
    ]
    return _group("members", "Members Without a Position", links)


def _organisation_people_groups(
    db: Session, world: _World, organisation: Organisation
) -> RefGroup | None:
    condition = PersonGroup.organisation_id == organisation.id
    if organisation.wa_article_id:
        condition = or_(condition, PersonGroup.wa_organisation_id == organisation.wa_article_id)
    rows = db.scalars(
        select(PersonGroup).where(condition).order_by(PersonGroup.position, PersonGroup.id)
    ).all()
    links = [RefLink(row.name, _group_href(world, row)) for row in rows]
    return _group("groups", "People Groups", links)
