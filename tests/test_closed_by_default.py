"""Every fold starts closed (DM rule 2026-12-05): no `<details open>` on page load.

« De base tout est au minima et c'est seulement moi qui ouvre des menus. » Allowed exceptions:
a link that targets one item (`?dans=<key>`, a `#anchor`, the latter opened by core.js), the
answer to a search or filter the user set, and the Expand all / Collapse all buttons.

`PAGES` is module level on purpose: other areas append their pages (with the placeholders of
`_seed`) so one test walks the whole app. Invented data only.
"""

import copy
import random
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleMap,
    BattleToken,
    Episode,
    EpisodeScene,
    FicheSection,
    LoreStory,
    Monster,
    Organisation,
    PersonGroup,
    PersonGroupMember,
    Position,
    Role,
    Shop,
    TokenIcon,
    WorldThread,
    WorldThreadStep,
)
from app.services.battle import battle_monsters
from app.services.characters.dossiers import import_dossier
from app.services.here import present
from app.services.lore.lore_import import import_lore, load_lore_file
from app.services.maps.map_import import import_maps, load_map_file
from app.services.monsters import monsters
from app.services.scenes import scene_images as si
from app.services.travel import engine as travel_engine
from app.services.travel import journeys as travel_journeys
from app.services.travel import travel_data, travel_import
from tests.factories import app_js, login, make_article, make_character, make_user
from tests.test_chronology import seed as seed_timeline
from tests.test_lore_import import LORE_FILE
from tests.test_monsters import LURKER, _batch
from tests.test_place_map import MAP_TOML
from tests.test_place_map import _place as _map_place
from tests.test_player_session import LILITH
from tests.test_scene_images import _world
from tests.test_scenes_pages import _done
from tests.travel_books import write_books

ROOT = Path(__file__).resolve().parents[1]
APP_JS = app_js()


@dataclass(frozen=True)
class Page:
    path: str  # may hold {scene}, {character}, {article}, {monster}, {encounter}, {story}
    player: bool = False  # True: fetched as the player « lilith »


PAGES: list[Page] = [
    # Here and Now; State of Play (a thread with steps: its steps fold is closed)
    Page("/mj/ici"),
    Page("/mj/situation"),
    # Scene Images
    Page("/mj/scenes"),
    Page("/mj/scenes?haut=1"),
    Page("/mj/scenes/archives"),
    Page("/mj/scenes/couverture"),
    Page("/mj/scenes/nouvelle?lieu=hall"),
    Page("/mj/scenes/nouvelle?lieu=hall&depuis={scene}"),
    Page("/mj/scenes/{scene}"),
    Page("/mj/display/telecommande"),
    # Battle wizard
    Page("/mj/combat/nouveau"),
    Page("/mj/combat/nouveau?lieu=hall"),
    # Battle board, a token selected, and the player's map
    Page("/mj/combat/{battle}?pion={token}"),
    Page("/mj/combat/{battle}?pion={monster_token}"),  # its kind has an icon
    Page("/mj/combat/{battle}?pion={character_token}"),  # no icon yet
    Page("/joueur/combat", player=True),
    # Monde
    Page("/mj/articles?section=monde"),
    Page("/mj/articles?section=monde&categorie=lieux"),
    # Chronology (filters set: the panel stays closed, its summary says so)
    Page("/mj/chronologie"),
    Page("/mj/chronologie?importance=majeur"),
    # Characters, sharing, article fiche
    Page("/mj/personnages/{character}"),
    Page("/mj/articles/{article}"),
    # Monster Manual
    Page("/mj/monstres"),
    Page("/mj/monstres/{monster}"),
    Page("/mj/rencontres/{encounter}"),
    # Travel (a journey with a finished day)
    Page("/mj/voyages"),
    Page("/mj/voyages/nouveau"),
    Page("/mj/voyages/{journey}"),
    # Shops
    Page("/mj/boutiques"),
    # DM rules search (empty book table in tests: the page and an unanswered query)
    Page("/mj/regles"),
    Page("/mj/regles?q=Fireball"),
    Page("/mj/boutiques/lieux/town"),
    Page("/mj/boutiques/lieux/town?par=type"),
    # Player
    Page("/joueur/actions", player=True),
    Page("/joueur/jets", player=True),
    Page("/joueur/fiche", player=True),
    Page("/joueur/profil", player=True),
    Page("/joueur/chronologie", player=True),
    Page("/joueur/chronologie?importance=majeur", player=True),
    Page("/joueur/profil/histoire", player=True),
    Page("/joueur/profil/relations", player=True),
    Page("/joueur/profil/identite", player=True),
    Page("/joueur/profil/aptitudes", player=True),
    Page("/joueur/sorts", player=True),
    Page("/mj/personnages/{character}/sorts"),
    # Level Up (the player's flow holds no fold: tests/test_level_up.py checks it)
    Page("/mj/personnages"),
    Page("/mj/personnages/{character}/niveau"),
    # Section menus, place tabs, app organisations, NPCs, lore, city map
    Page("/mj/articles?section=organisation"),
    Page("/mj/articles?section=personnage"),
    Page("/mj/articles?section=lore"),
    Page("/mj/lieux/hall"),
    Page("/mj/lieux/town"),
    Page("/mj/organisations/test-guild"),
    Page("/mj/pnj/clerk"),
    Page("/mj/lore/recits/{story}"),
    Page("/mj/lore/artefacts/sceau-de-test"),
    Page("/mj/lieux/tower-town/plan"),
    # Episodes (2026-12-05): the scene column, the DM Notes, each card's Passage and Picture
    Page("/mj/aventure/episodes"),
    Page("/mj/aventure/episodes/1"),
    Page("/mj/scenes/nouvelle?lieu=hall&episode={episode_scene}"),
]


class _Folds(HTMLParser):
    """Every `<details>` of a page with its ancestors' keys, and which ones are open."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.opened: list[str] = []
        self.count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "details":
            return
        values = dict(attrs)
        key = values.get("data-place") or values.get("id") or values.get("class") or "details"
        self.count += 1
        self.stack.append(key)
        if "open" in values:
            self.opened.append(key)

    def handle_endtag(self, tag: str) -> None:
        if tag == "details" and self.stack:
            self.stack.pop()


def _folds(html: str) -> _Folds:
    parser = _Folds()
    parser.feed(html)
    return parser


def _battle_map() -> BattleMap:
    return BattleMap(
        name="Bog", cols=10, rows=10, image=b"", image_type="image/webp", image_sha256="0"
    )


def _seed(db: Session, tmp_path: Path) -> dict[str, object]:
    world = _world(db)  # land > town > hall > vault, with visuals and occupants
    make_user(db, "maitre", Role.DM)
    lilith = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    import_dossier(db, copy.deepcopy(LILITH))  # spell sub-groups on /joueur/actions
    scene = _done(db, world["hall"])
    present.move_to(db, world["hall"])  # the party is here: « Current place », /mj/ici
    thread = WorldThread(
        key="test-plan", name="Test Plan", kind="faction", place_id=world["city"].id
    )
    thread.steps = [
        WorldThreadStep(position=1, text="It comes due.", due_day=1, due_part="dawn"),
        WorldThreadStep(position=2, text="Counted."),
    ]
    db.add(thread)  # State of Play and Here: a came-due row, a thread card, its closed fold
    scene.caption = "Three days later"
    scene.characters = [
        {"id": lilith.id, "name": lilith.name, "state": ["wounded"], "note": "limping"}
    ]
    # Sharing groups: a character with a shared article in a group.
    alice = make_user(db, "alice")
    main = make_article(db, "Alice la voleuse")
    tavern = make_article(db, "La Taverne", template_type="landmark")
    make_article(db, "La Guilde", template_type="organization")
    character = make_character(db, "Alice", alice, main, [tavern])
    monsters.import_monsters(db, [_batch(tmp_path, "b01.json", LURKER)])
    lurker = db.scalars(select(Monster)).one()
    encounter = monsters.create_encounter(db, "Bog Ambush")
    monsters.add_monsters(db, encounter, lurker, 2)
    seed_timeline(db)  # chronology events, so the filter panel shows
    # A shop filed under the hall: the Shops tab by location (district and type folds).
    db.add(Shop(key="test-shop", name="Test Shop", place_id=world["hall"].id, shop_type="gear"))
    db.commit()
    story = _seed_team3(db, tmp_path, world)
    episode = Episode(number=1, title="The Test Road", journal="We walked.", gm_notes="Hidden.")
    episode.scenes = [
        EpisodeScene(position=1, title="At the hall", quote="We walked.", place_id=world["hall"].id)
    ]
    db.add(episode)
    battle = Battle(name="Bog Fight", map=_battle_map())
    battle.tokens = [
        BattleToken(label="Lilith", color="#d0bfff", character_id=lilith.id, col=2, row=2),
        BattleToken(label="Lurker", color="#111111", col=4, row=2, position=1),
    ]
    db.add(battle)
    db.flush()
    linked = battle_monsters.add_monsters(db, battle, battle_monsters.Creature(lurker), 1)
    db.add(TokenIcon(monster_id=lurker.id, status="done", image=b"x", image_sha256="a" * 64))
    db.commit()
    journey = _journey(db, tmp_path, lilith.id)
    return {
        "journey": journey,
        "battle": battle.id,
        "token": battle.tokens[1].id,
        "character_token": battle.tokens[0].id,
        "monster_token": linked.tokens[0].id,
        "episode_scene": episode.scenes[0].id,
        "story": story,
        "world": world,
        "scene": scene.id,
        "character": character.id,
        "article": main.wa_id,
        "monster": lurker.key,
        "encounter": encounter.id,
    }


def _journey(db: Session, tmp_path: Path, character_id: int) -> int:
    """A journey with one finished day (the travel book files of tests/travel_books.py)."""
    folder = write_books(tmp_path / "travel")
    documents = [travel_import.load_travel_file(p) for p in sorted(folder.glob("*.toml"))]
    travel_import.import_travel(db, documents)
    data = travel_data.load(db)
    assert data is not None
    form = {f"pj_{character_id}": "1", "t1_terrain": "forest", "t1_distance": "60"}
    form.update({"chance": "never", "jets_auto": "1", "nom": "Test Road"})
    journey = travel_journeys.create_journey(db, data, form)
    travel_engine.advance(db, journey, data, "jour", random.Random(3))  # noqa: S311
    db.commit()
    return journey.id


def _seed_team3(db: Session, tmp_path: Path, world: dict) -> int:
    """App organisation, sections, people group, app lore and a City Map. Returns the story id."""
    town, hall, clerk = world["city"], world["hall"], world["npc"]
    guild = Organisation(
        key="test-guild", name="Guild of Test", kind="Guild", category="trade", place_id=town.id
    )
    db.add(guild)
    db.flush()
    db.add(Organisation(key="test-cell", name="Cell of Test", parent_id=guild.id))
    db.add(FicheSection(organisation_id=guild.id, position=1, title="Rules", text="Pay dues."))
    db.add(FicheSection(place_id=hall.id, position=1, title="History", text="Old hall."))
    db.add(FicheSection(place_id=hall.id, position=2, title="Secrets", text="A trapdoor."))
    db.add(FicheSection(npc_id=clerk.id, position=1, title="Habits", text="Stamps."))
    db.add(Position(key="guild-head", app_organisation_id=guild.id, npc_id=clerk.id, is_head=True))
    group = PersonGroup(key="test-people", name="People of Test", kind="arc")
    db.add(group)
    db.flush()
    db.add(PersonGroupMember(group_id=group.id, position=1, npc_id=clerk.id))
    # « Linked From » on the organisation page (the hall and the clerk already get one from
    # the episode scene and the group member above).
    db.add(
        PersonGroup(
            key="test-guild-people",
            name="Guild People",
            kind="organisation",
            organisation_id=guild.id,
        )
    )
    db.commit()
    lore_path = tmp_path / "lore.toml"
    lore_path.write_text(LORE_FILE.replace("ville-essai", "town"), encoding="utf-8")
    import_lore(db, [load_lore_file(lore_path)])
    # City Map: the places of tests/test_place_map.py, then its map file.
    _map_place(db, "far-harbour", "Far Harbour", "ville")
    _map_place(db, "salt-flats", "The Salt Flats", "region")
    tower = _map_place(db, "tower-town", "Tower Town", "ville")
    low = _map_place(db, "low-ward", "Low Ward", "quartier", tower)
    high = _map_place(db, "high-ward", "High Ward", "quartier", tower)
    under = _map_place(db, "undercroft", "Undercroft", "quartier", tower)
    _map_place(db, "lantern-stair", "The Lantern Stair", "lieu", tower)
    gate = _map_place(db, "ferry-gate", "The Ferry Gate", "lieu", low)
    _map_place(db, "ferry-gate-tollbooth", "The Tollbooth", "batiment", gate)
    bell = _map_place(db, "bell-hall", "The Bell Hall", "batiment", high)
    _map_place(db, "bell-hall-heart", "The Heart Bell", "piece", bell)
    _map_place(db, "bell-hall-outer", "The Outer Gallery", "piece", bell)
    _map_place(db, "whisper-vault", "The Whisper Vault", "lieu", under)
    db.commit()
    map_path = tmp_path / "tower-town.toml"
    map_path.write_text(MAP_TOML, encoding="utf-8")
    import_maps(db, [load_map_file(map_path)])
    story = db.scalars(select(LoreStory).where(LoreStory.key == "histoire-de-test")).one()
    return story.id


@pytest.fixture
def seeded(db: Session, tmp_path: Path) -> dict[str, object]:
    return _seed(db, tmp_path)


def test_no_fold_is_open_on_page_load(
    db: Session, client: TestClient, other_client: TestClient, seeded: dict
) -> None:
    login(client, "maitre")
    login(other_client, "lilith")
    failures: list[str] = []
    checked = 0
    for page in PAGES:
        path = page.path.format(**seeded)
        response = (other_client if page.player else client).get(path)
        if response.status_code != 200:
            failures.append(f"{path}: status {response.status_code}")
            continue
        folds = _folds(response.text)
        checked += folds.count
        if folds.opened:
            failures.append(f"{path}: open {folds.opened}")
    assert failures == []
    assert checked > 20  # the pages above really hold folds


def _tree_opened(html: str) -> list[str]:
    tree = html.split('id="scene-places"')[1]
    return _folds(tree).opened


@pytest.mark.parametrize("base", ["/mj/scenes", "/mj/combat/nouveau"])
def test_dans_opens_exactly_the_way_to_the_place(
    db: Session, client: TestClient, seeded: dict, base: str
) -> None:
    login(client, "maitre")
    assert _tree_opened(client.get(base).text) == []
    # A place that holds others: its ancestors and itself.
    assert _tree_opened(client.get(f"{base}?dans=hall").text) == ["land", "town", "hall"]
    # A leaf (no fold of its own): its ancestors only.
    assert _tree_opened(client.get(f"{base}?dans=vault").text) == ["land", "town", "hall"]
    for query in ("haut=1", "dans=nowhere"):
        assert _tree_opened(client.get(f"{base}?{query}").text) == [], query


def test_current_place_is_marked_but_not_unfolded(
    db: Session, client: TestClient, seeded: dict
) -> None:
    login(client, "maitre")
    page = client.get("/mj/scenes").text
    assert "place-tree__node--here" in page and "Current place" in page
    assert not any(node.open for node in si.place_tree(db))
    assert [node.row.place.key for node in si.place_tree(db, "hall")[:1]] == ["land"]


@pytest.mark.parametrize(
    "path", ["/mj/lieux/hall", "/mj/lieux/town", "/mj/pnj/clerk", "/mj/organisations/test-guild"]
)
def test_linked_from_fold_is_there_and_closed(
    db: Session, client: TestClient, seeded: dict, path: str
) -> None:
    login(client, "maitre")
    html = client.get(path).text
    assert '<details class="place-card place-fold" id="references">' in html
    assert "references" not in _folds(html).opened


def test_share_groups_open_only_for_a_search(db: Session, client: TestClient, seeded: dict) -> None:
    login(client, "maitre")
    url = f"/mj/personnages/{seeded['character']}"
    plain = client.get(url).text
    assert 'class="share-group"' in plain and "1 shared" in plain
    assert "share-group" not in " ".join(_folds(plain).opened)
    found = client.get(url, params={"q": "taverne"}).text
    assert "share-group" in _folds(found).opened  # the answer to a typed search


def test_scene_desk_folds_say_what_they_hold(db: Session, client: TestClient, seeded: dict) -> None:
    login(client, "maitre")
    page = client.get(f"/mj/scenes/nouvelle?lieu=hall&depuis={seeded['scene']}").text
    assert _folds(page).opened == []
    assert "Other caption<span" in page and "data-fold-value> · set</span>" in page
    assert "data-fold-value> · Wounded, note</span>" in page
    assert 'value="Three days later"' in page and 'value="limping"' in page
    blank = client.get("/mj/scenes/nouvelle?lieu=hall").text
    assert "data-fold-value></span>" in blank and " · set<" not in blank


def test_active_filters_are_said_on_the_closed_summary(
    db: Session, client: TestClient, seeded: dict
) -> None:
    login(client, "maitre")
    page = client.get("/mj/chronologie", params={"importance": "majeur", "q": "x"}).text
    panel = re.search(r"<details[^>]*chrono-filters[^>]*>", page)
    assert panel and " open" not in panel.group(0) and "data-active" in panel.group(0)
    assert "· 2 active</span>" in page
    assert "active</span>" not in client.get("/mj/chronologie").text


def test_app_js_reopens_nothing_on_load() -> None:
    # No remembered open state, no « first one open », filters closed on phones even when set.
    assert set(re.findall(r'Storage\.\w+\("([^"]+)"', APP_JS)) == {"dice-mode"}
    assert "SUBGROUP_KEY" not in APP_JS
    sync = APP_JS[APP_JS.index("function syncFilterPanels") :]
    assert 'hasAttribute("data-active")' not in sync[: sync.index("}\n")]
    search = APP_JS[APP_JS.index("(function initPlaceSearch()") :]
    assert "place-tree__node--here" not in search[: search.index("})();")]
    # The allowed exception: a #hash opens the folds around its target.
    reveal = APP_JS[APP_JS.index("function revealHashTarget") :]
    assert "openDetailsAround(target)" in reveal[: reveal.index("\n}\n")]
