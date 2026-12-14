"""Builds the page of a place, an NPC or a role (`FicheBuilder`) for the DM or a player.

Players never get hidden sections, the Intrigue tab, notes of the DM or stat blocks: dropped here.
"""

import html
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.credits import Credit, credit_for
from app.models import (
    FicheSection,
    Npc,
    NpcRelation,
    Place,
    PlaceVisual,
    Position,
    SceneSettings,
    StatBlock,
)
from app.services import shops as shop_rules
from app.services.maps import place_maps
from app.services.places.references import RefGroup, references_to
from app.services.places.structures import (
    KIND_LABELS,
    TAB_ABOUT,
    TAB_DESCRIPTION,
    TAB_INHABITANTS,
    TAB_INTRIGUE,
    TAB_WITHIN,
    Building,
    Hierarchy,
    Inhabitants,
    Link,
    Member,
    Viewer,
    _World,
    section_tab,
)
from app.worldanvil.bbcode import RenderContext, render_plain_text, render_text_blocks

ABILITY_LABELS = ("STR", "DEX", "CON", "INT", "WIS", "CHA")
CATEGORY_LABELS = {
    "lore": "Lore",
    "character": "Character",
    "encounter": "Campaign Encounter",
    "lien": "Connections",
    "inconnu": "Not Yet Met",
}
ATTACK_RE = re.compile(
    r"^((?:Melee or Ranged|Melee|Ranged) (?:Weapon|Spell) Attack)(\s*[:,])", re.IGNORECASE
)
HIT_RE = re.compile(r"\bHit:")
BUILDING_KIND = "batiment"
CITY_KIND = "ville"
# Place page tabs, in order; the third tab's label depends on the kind of place.
TAB_LABELS = {
    TAB_DESCRIPTION: "Description",
    TAB_INHABITANTS: "Inhabitants",
    TAB_ABOUT: "About",
    TAB_INTRIGUE: "Intrigue",
}
WITHIN_LABELS = {CITY_KIND: "Districts", BUILDING_KIND: "Architecture"}
WITHIN_LABEL = "Places Within"
TAB_ORDER = (TAB_DESCRIPTION, TAB_INHABITANTS, TAB_WITHIN, TAB_ABOUT, TAB_INTRIGUE)

# Districts tab of a city (DM, 2026-12-05: « la différence bâtiments dans la ville et lieux dans
# la ville »): the places inside a city or a district are split into districts, buildings and
# other places (squares, bridges, markets, gates, terraces, open-air and natural spots).
GROUP_DISTRICT = "district"
GROUP_BUILDING = "building"
GROUP_PLACE = "place"
DISTRICT_KINDS = frozenset({"quartier", "niveau"})
# Built with walls: a building, or a room standing on its own in a district.
BUILT_KINDS = frozenset({BUILDING_KIND, "piece"})
FLOOR_KIND = "niveau"
# Kinds of place whose third tab is split (the others keep the nested list).
SPLIT_KINDS = frozenset({CITY_KIND, "quartier"})
GROUP_NAMES = {
    GROUP_DISTRICT: ("Districts", "district", "districts", "quartiers"),
    GROUP_BUILDING: ("Buildings", "building", "buildings", "batiments"),
    GROUP_PLACE: ("Places", "place", "places", "lieux"),
}
GROUP_ORDER = (GROUP_DISTRICT, GROUP_BUILDING, GROUP_PLACE)


def place_group(kind: str, child_kinds: Iterable[str] = ()) -> str:
    """District, building or other place: the kind decides; a place with floors is built."""
    if kind in DISTRICT_KINDS:
        return GROUP_DISTRICT
    if kind in BUILT_KINDS or FLOOR_KIND in child_kinds:
        return GROUP_BUILDING
    return GROUP_PLACE


def count_words(count: int, group: str) -> str:
    _, one, many, _ = GROUP_NAMES[group]
    return f"{count} {one if count == 1 else many}"


@dataclass(frozen=True)
class SectionView:
    title: str
    html: Markup
    visibility: str
    # Place page tab (`structures.section_tab`) and the fold's anchor (`partie-<n>`).
    tab: str = TAB_DESCRIPTION
    anchor: str = ""


@dataclass(frozen=True)
class StatEntry:
    name: str
    html: Markup
    spells: list[tuple[str, str]]


@dataclass(frozen=True)
class StatBlockView:
    key: str
    name: str
    subtitle: str
    armor: str
    hit_points: str
    speed: str
    abilities: list[tuple[str, int, str]]
    properties: list[tuple[str, str]]
    traits: list[StatEntry]
    groups: list[tuple[str, list[StatEntry]]]
    source: str
    credit: Credit | None


@dataclass(frozen=True)
class PositionView:
    member: Member
    scope: str
    site: Link | None
    organisation: Link | None
    reports_to: Link | None


@dataclass(frozen=True)
class ChildPlace:
    name: str
    href: str | None
    kind_label: str
    description: Markup
    visibility: str
    key: str = ""
    # The places inside this one, nested to any depth (place page third tab).
    children: list["ChildPlace"] = field(default_factory=list)
    kind: str = ""

    @property
    def group(self) -> str:
        return place_group(self.kind, (child.kind for child in self.children))


@dataclass(frozen=True)
class PlaceGroupView:
    """« Buildings » or « Places » of a city or a district: one closed fold."""

    group: str
    places: list[ChildPlace]
    anchor: str

    @property
    def label(self) -> str:
        return GROUP_NAMES[self.group][0]

    @property
    def count_label(self) -> str:
        return count_words(len(self.places), self.group)


@dataclass(frozen=True)
class DistrictView:
    place: ChildPlace
    split: "PlaceSplit"


@dataclass(frozen=True)
class PlaceSplit:
    """The places inside a city or a district: its districts (each a closed fold holding its
    own split), then its buildings and its other places. Empty groups are absent."""

    districts: list[DistrictView]
    groups: list[PlaceGroupView]

    @property
    def summary(self) -> str:
        """« 2 districts · 12 buildings · 7 places » (direct children, empty groups left out)."""
        parts = [count_words(len(self.districts), GROUP_DISTRICT)] if self.districts else []
        parts.extend(group.count_label for group in self.groups)
        return " · ".join(parts)

    @property
    def empty(self) -> bool:
        return not self.districts and not self.groups


def split_places(children: list[ChildPlace], anchor: str) -> PlaceSplit:
    """Split `children` into districts, buildings and places; `anchor` prefixes the fold ids."""
    by_group: dict[str, list[ChildPlace]] = {key: [] for key in GROUP_ORDER}
    for child in children:
        by_group[child.group].append(child)
    districts = [
        DistrictView(child, split_places(child.children, f"lieu-{child.key}"))
        for child in by_group[GROUP_DISTRICT]
    ]
    groups = [
        PlaceGroupView(key, by_group[key], f"{anchor}-{GROUP_NAMES[key][3]}")
        for key in (GROUP_BUILDING, GROUP_PLACE)
        if by_group[key]
    ]
    return PlaceSplit(districts, groups)


@dataclass(frozen=True)
class PlaceSceneThumb:
    id: int
    message: str
    pinned: bool
    on_display: bool


@dataclass(frozen=True)
class PlaceScenes:
    """Scene Images of a place, built for the DM only (never for a player)."""

    described: bool
    picture_id: int | None
    strip: list[PlaceSceneThumb]
    inside: list[tuple[str, str]]
    # « People usually present »: (name, NPC key or "", where / doing what).
    occupants: list[tuple[str, str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class PlacePage:
    key: str
    name: str
    kind_label: str
    location: str
    parent: Link | None
    owner: Link | None
    article: Link | None
    description: Markup
    sections: list[SectionView]
    children: list[ChildPlace]
    hierarchy: Hierarchy
    presences: list[PositionView]
    crumbs: list[Link]
    gm_notes: Markup
    visibility: str
    building: Building | None = None
    is_enclave: bool = False
    host_country: Link | None = None
    scenes: PlaceScenes | None = None
    # DM only (0043): the place's Display text to read aloud, and whether the TV shows it.
    read_aloud: Markup | None = None
    read_aloud_on_display: bool = False
    # A city: its people grouped by organisation (app or World Anvil), as on a WA city fiche.
    inhabitants: Inhabitants | None = None
    # Tabs that have something to show, in `TAB_ORDER`: (key, label). One entry that is
    # Description = no tab bar. Intrigue only for the DM.
    tabs: list[tuple[str, str]] = field(default_factory=list)
    kind: str = ""
    # The « City Map » button of the page, '' = none. DM: the place's own map, or the map of
    # an ancestor opened at this place (`place_maps.dm_map_href`: every place a map draws).
    # Player: only the map of this very place, once the DM gave it (`has_given_map`).
    city_map: str = ""
    # A city or a district: its places split into districts, buildings and places.
    split: PlaceSplit | None = None
    # DM only: « Linked From », what points at this place (None for players).
    references: list[RefGroup] | None = None
    # DM only: the shops standing in this place or under it (None for players, or none).
    shops: shop_rules.PlaceShops | None = None

    def sections_in(self, tab: str) -> list[SectionView]:
        return [section for section in self.sections if section.tab == tab]

    @property
    def tab_keys(self) -> list[str]:
        return [key for key, _ in self.tabs]

    @property
    def show_tabs(self) -> bool:
        return self.tab_keys not in ([], [TAB_DESCRIPTION])


@dataclass(frozen=True)
class RelationView:
    target: Link
    label: str
    visibility: str


@dataclass(frozen=True)
class NpcPage:
    key: str
    name: str
    title: str
    category: str
    category_label: str
    facts: list[tuple[str, Link]]
    description: Markup
    sections: list[SectionView]
    positions: list[PositionView]
    relations: list[RelationView]
    gm_notes: Markup
    stat_block: StatBlockView | None
    visibility: str
    # DM only: « Linked From », what points at this NPC (None for players).
    references: list[RefGroup] | None = None


@dataclass(frozen=True)
class RolePage:
    key: str
    name: str
    description: Markup
    headcount: str
    facts: list[tuple[str, Link]]
    sections: list[SectionView]
    positions: list[PositionView]
    gm_notes: Markup
    stat_block: StatBlockView | None
    visibility: str


def _modifier(score: int) -> str:
    value = (score - 10) // 2
    return f"+{value}" if value >= 0 else f"−{abs(value)}"


def _entry_html(text: str) -> Markup:
    if not text:
        return Markup("")
    body = text[:1].upper() + text[1:]
    escaped = html.escape(body, quote=False)
    escaped = ATTACK_RE.sub(lambda m: f"<em>{m.group(1)}</em>{m.group(2)}", escaped, count=1)
    escaped = HIT_RE.sub("<em>Hit:</em>", escaped)
    return Markup(escaped)  # noqa: S704


def _entries(items: Iterable[dict]) -> list[StatEntry]:
    return [
        StatEntry(
            item.get("name", ""),
            _entry_html(item.get("text", "")),
            [(label, names) for label, names in item.get("spells", [])],
        )
        for item in items
    ]


def stat_block_view(block: StatBlock | None) -> StatBlockView | None:
    if block is None:
        return None
    subtitle = " ".join(part for part in (block.size, block.creature_type) if part)
    if block.alignment:
        subtitle = f"{subtitle}, {block.alignment}" if subtitle else block.alignment
    armor = "" if block.armor_class is None else str(block.armor_class)
    if armor and block.armor_desc:
        armor = f"{armor} ({block.armor_desc})"
    hit_points = "" if block.hit_points is None else str(block.hit_points)
    if hit_points and block.hit_dice:
        hit_points = f"{hit_points} ({block.hit_dice})"
    scores = block.abilities if len(block.abilities or []) == 6 else []
    properties = [
        (label, value)
        for label, value in (
            ("Saving Throws", block.saves),
            ("Skills", block.skills),
            ("Damage Vulnerabilities", block.vulnerabilities),
            ("Damage Resistances", block.resistances),
            ("Damage Immunities", block.immunities),
            ("Condition Immunities", block.condition_immunities),
            ("Senses", block.senses),
            ("Languages", block.languages),
            ("Challenge", f"CR {block.challenge}" if block.challenge else ""),
        )
        if value
    ]
    groups = [
        (label, _entries(items))
        for label, items in (
            ("Actions", block.actions),
            ("Bonus Actions", block.bonus_actions),
            ("Reactions", block.reactions),
        )
        if items
    ]
    return StatBlockView(
        key=block.key,
        name=block.name,
        subtitle=subtitle,
        armor=armor,
        hit_points=hit_points,
        speed=block.speed,
        abilities=[
            (label, score, _modifier(score))
            for label, score in zip(ABILITY_LABELS, scores, strict=True)
        ],
        properties=properties,
        traits=_entries(block.traits or []),
        groups=groups,
        source=block.source,
        credit=credit_for(block.source),
    )


class FicheBuilder:
    def __init__(self, db: Session, viewer: Viewer, context: RenderContext) -> None:
        self.db = db
        self.viewer = viewer
        self.context = context
        self.world = _World(db, viewer, context)

    def _sections(self, column: str, owner_id: int) -> list[SectionView]:
        rows = self.db.scalars(
            select(FicheSection)
            .where(getattr(FicheSection, column) == owner_id)
            .order_by(FicheSection.position, FicheSection.id)
        )
        views = []
        for index, row in enumerate(rows, start=1):
            tab = section_tab(row.title, row.tab)
            if not self.viewer.dm and (row.visibility != "joueurs" or tab == TAB_INTRIGUE):
                continue  # Intrigue never reaches a player, whatever its visibility.
            views.append(
                SectionView(
                    row.title,
                    render_text_blocks(row.text, self.context),
                    row.visibility if self.viewer.dm else "",
                    tab,
                    f"partie-{index}",
                )
            )
        return views

    def _gm(self, text: str) -> Markup:
        if not self.viewer.dm:
            return Markup("")
        return render_plain_text(text, self.context, paragraphs=True)

    def _visibility(self, value: str) -> str:
        return value if self.viewer.dm else ""

    def _place_link(self, place: Place | None) -> Link | None:
        if place is None or not self.world.place_visible(place):
            return None
        return Link(place.name, self.world.place_href(place), place.key)

    def _position_views(
        self, positions: Iterable[Position], here: Place | None = None
    ) -> list[PositionView]:
        views = []
        world = self.world
        for position in sorted(positions, key=lambda row: (row.position, row.id)):
            if not world.position_visible(position):
                continue
            superior = world.positions.get(position.superior_id) if position.superior_id else None
            reports_to = None
            if superior is not None and world.position_visible(superior):
                boss = world.member(superior)
                reports_to = Link(boss.name, boss.href, boss.key)
            site_id = position.site_id if here is None or position.site_id != here.id else None
            views.append(
                PositionView(
                    member=world.member(position),
                    scope=position.scope,
                    site=self._place_link(world.places.get(site_id) if site_id else None),
                    organisation=world.owner_link(world.owner_of(position)),
                    reports_to=reports_to,
                )
            )
        return views

    def place(self, key: str) -> PlacePage | None:
        world = self.world
        place = next((row for row in world.places.values() if row.key == key), None)
        if place is None or not world.place_reachable(place):
            return None
        chain: list[Place] = []
        current = world.places.get(place.parent_id) if place.parent_id else None
        seen = {place.id}
        while current is not None and current.id not in seen:
            seen.add(current.id)
            chain.insert(0, current)
            current = world.places.get(current.parent_id) if current.parent_id else None
        crumbs = [Link(row.name, world.place_href(row), row.key) for row in chain]
        children = self._child_places(place, {place.id})
        presences = [
            row
            for row in world.positions.values()
            if not row.in_hierarchy and place.id in (row.site_id, row.place_id)
        ]
        parent = world.places.get(place.parent_id) if place.parent_id else None
        page = PlacePage(
            key=place.key,
            name=place.name,
            kind_label=KIND_LABELS.get(place.kind, place.kind),
            location=place.location,
            parent=self._place_link(parent),
            owner=world.owner_link(world.owner_of(place)),
            article=world.link(place.wa_article_id),
            description=render_text_blocks(place.description, self.context),
            sections=self._sections("place_id", place.id),
            children=children,
            hierarchy=world.local_hierarchy(place),
            presences=self._position_views(presences, here=place),
            crumbs=crumbs,
            gm_notes=self._gm(place.gm_notes),
            visibility=self._visibility(place.visibility),
            building=world.building(place) if place.kind == BUILDING_KIND else None,
            is_enclave=place.is_enclave,
            host_country=self._host_country(place) if place.is_enclave else None,
            scenes=self._place_scenes(place) if self.viewer.dm else None,
            read_aloud=(
                render_text_blocks(place.display_text, self.context)
                if self.viewer.dm and place.display_text
                else None
            ),
            read_aloud_on_display=self.viewer.dm and self._place_on_display(place),
            inhabitants=world.inhabitants(place) if place.kind == CITY_KIND else None,
            kind=place.kind,
            city_map=(
                place_maps.dm_map_href(self.db, place)
                if self.viewer.dm
                else (
                    f"/joueur/lieux/{place.key}/plan"
                    if place_maps.has_given_map(self.db, place)
                    else ""
                )
            ),
            split=(
                split_places(children, "quartiers")
                if place.kind in SPLIT_KINDS and children
                else None
            ),
            references=references_to(self.db, world, place) if self.viewer.dm else None,
            shops=shop_rules.place_shops(self.db, place.id) if self.viewer.dm else None,
        )
        page.tabs.extend(self._place_tabs(page))
        return page

    def _child_places(self, place: Place, seen: set[int]) -> list[ChildPlace]:
        """The visible places inside `place`, nested to any depth (each place once)."""
        world = self.world
        views = []
        for child in world.children.get(place.id, []):
            if child.id in seen or not world.place_visible(child):
                continue
            seen.add(child.id)
            views.append(
                ChildPlace(
                    child.name,
                    world.place_href(child),
                    KIND_LABELS.get(child.kind, child.kind),
                    render_text_blocks(child.description, self.context),
                    self._visibility(child.visibility),
                    child.key,
                    self._child_places(child, seen),
                    child.kind,
                )
            )
        return views

    def _place_tabs(self, page: PlacePage) -> list[tuple[str, str]]:
        """The tabs of a place page that have something to show, in `TAB_ORDER`."""
        building = page.building
        dwelling = building is not None and building.is_dwelling
        filled = {
            TAB_DESCRIPTION: bool(
                page.is_enclave or page.description or page.sections_in(TAB_DESCRIPTION)
            ),
            TAB_INHABITANTS: bool(
                page.sections_in(TAB_INHABITANTS)
                or (dwelling and building.household)
                or (not dwelling and (not page.hierarchy.empty or page.presences))
                or (page.inhabitants and page.inhabitants.count)
                or (page.scenes and page.scenes.occupants)
            ),
            TAB_WITHIN: bool(
                page.sections_in(TAB_WITHIN)
                or (building and building.rooms)
                or (page.children and not building)
            ),
            TAB_ABOUT: bool(page.sections_in(TAB_ABOUT)),
            TAB_INTRIGUE: self.viewer.dm and bool(page.sections_in(TAB_INTRIGUE) or page.gm_notes),
        }
        within = WITHIN_LABELS.get(page.kind, WITHIN_LABEL)
        return [
            (key, within if key == TAB_WITHIN else TAB_LABELS[key])
            for key in TAB_ORDER
            if filled[key]
        ]

    def _place_on_display(self, place: Place) -> bool:
        settings = self.db.get(SceneSettings, 1)
        return settings is not None and settings.display_place_id == place.id

    def _place_scenes(self, place: Place) -> PlaceScenes:
        """DM only: the pinned look or latest image, earlier scenes, and the places inside."""
        from app.services.scenes import scene_images

        visual = self.db.get(PlaceVisual, place.id)
        pinned_id = visual.reference_image_id if visual else None
        rows = scene_images.place_scenes(self.db, place)
        return PlaceScenes(
            described=scene_images._described(visual),
            picture_id=rows[0].id if rows else None,
            strip=[
                PlaceSceneThumb(row.id, row.message, row.id == pinned_id, row.on_display)
                for row in rows
            ],
            occupants=[
                (
                    row.label or (row.npc.name if row.npc else ""),
                    row.npc.key if row.npc else "",
                    " · ".join(part for part in (row.spot, row.activity) if part),
                )
                for row in scene_images.occupants_of(self.db, place)
                if row.present
            ],
            inside=[
                (child.key, child.name)
                for child in sorted(
                    self.world.children.get(place.id, []), key=scene_images.place_sort_key
                )
            ],
        )

    def _host_country(self, place: Place) -> Link | None:
        world = self.world
        seen = {place.id}
        current = world.places.get(place.parent_id) if place.parent_id else None
        while current is not None and current.id not in seen:
            seen.add(current.id)
            if current.wa_article_id:
                return world.link(current.wa_article_id) or Link(current.name)
            current = world.places.get(current.parent_id) if current.parent_id else None
        return None

    def npc(self, key: str, *, references: bool = True) -> NpcPage | None:
        world = self.world
        npc = next((row for row in world.npcs.values() if row.key == key), None)
        if npc is None or not world.npc_visible(npc):
            return None
        facts: list[tuple[str, Link]] = [
            (label, Link(value))
            for label, value in (
                ("Gender", npc.gender),
                ("Species", npc.race),
                ("Age", npc.age),
                ("Standing", npc.standing),
            )
            if value
        ]
        organisation = world.owner_link(world.owner_of(npc))
        if organisation is not None:
            facts.append(("Organization", organisation))
        place = self._place_link(world.places.get(npc.place_id) if npc.place_id else None)
        if place is not None:
            facts.append(("Place", place))
        article = world.link(npc.wa_article_id)
        if article is not None:
            facts.append(("Article", article))
        block = self.db.get(StatBlock, npc.stat_block_id) if npc.stat_block_id else None
        return NpcPage(
            key=npc.key,
            name=npc.name,
            title=npc.title,
            category=npc.category,
            category_label=CATEGORY_LABELS.get(npc.category, npc.category),
            facts=facts,
            description=render_text_blocks(npc.description, self.context),
            sections=self._sections("npc_id", npc.id),
            positions=self._position_views(
                row for row in world.positions.values() if row.npc_id == npc.id
            ),
            relations=self._relations(npc),
            gm_notes=self._gm(npc.gm_notes),
            stat_block=stat_block_view(block) if self.viewer.dm else None,
            visibility=self._visibility(npc.visibility),
            references=(
                references_to(self.db, world, npc) if self.viewer.dm and references else None
            ),
        )

    def _relations(self, npc: Npc) -> list[RelationView]:
        world = self.world
        rows = self.db.scalars(
            select(NpcRelation)
            .where((NpcRelation.npc_id == npc.id) | (NpcRelation.target_npc_id == npc.id))
            .order_by(NpcRelation.position, NpcRelation.id)
        )
        views = []
        for row in rows:
            if not self.viewer.dm and row.visibility != "joueurs":
                continue
            if row.npc_id == npc.id and row.target_npc_id is not None:
                other = world.npcs.get(row.target_npc_id)
                if other is None or not world.npc_visible(other):
                    continue
                target = Link(other.name, world.npc_href(other), other.key)
                label = row.label
            elif row.npc_id == npc.id:
                link = world.link(row.target_article_id)
                if link is None:
                    continue
                target, label = link, row.label
            else:
                other = world.npcs.get(row.npc_id)
                if other is None or not world.npc_visible(other):
                    continue
                target = Link(other.name, world.npc_href(other), other.key)
                label = row.reverse_label
            views.append(RelationView(target, label, self._visibility(row.visibility)))
        return views

    def role(self, key: str) -> RolePage | None:
        world = self.world
        role = next((row for row in world.roles.values() if row.key == key), None)
        if role is None or not world.role_visible(role):
            return None
        facts: list[tuple[str, Link]] = []
        organisation = world.owner_link(world.owner_of(role))
        if organisation is not None:
            facts.append(("Organization", organisation))
        place = self._place_link(world.places.get(role.place_id) if role.place_id else None)
        if place is not None:
            facts.append(("Place", place))
        if role.headcount:
            facts.append(("Headcount", Link(role.headcount)))
        block = self.db.get(StatBlock, role.stat_block_id) if role.stat_block_id else None
        return RolePage(
            key=role.key,
            name=role.name,
            description=render_text_blocks(role.description, self.context),
            headcount=role.headcount,
            facts=facts,
            sections=self._sections("npc_role_id", role.id),
            positions=self._position_views(
                row for row in world.positions.values() if row.npc_role_id == role.id
            ),
            gm_notes=self._gm(role.gm_notes),
            stat_block=stat_block_view(block) if self.viewer.dm else None,
            visibility=self._visibility(role.visibility),
        )


def article_place_sections(db: Session, wa_id: str, context: RenderContext) -> list[SectionView]:
    place = db.scalar(select(Place).where(Place.wa_article_id == wa_id))
    if place is None:
        return []
    return FicheBuilder(db, Viewer(dm=True), context)._sections("place_id", place.id)


def article_npc_sheet(db: Session, wa_id: str, context: RenderContext) -> NpcPage | None:
    npc = db.scalar(select(Npc).where(Npc.wa_article_id == wa_id))
    if npc is None:
        return None
    # The sheet shown inside a WA article page: no « Linked From » there.
    return FicheBuilder(db, Viewer(dm=True), context).npc(npc.key, references=False)
