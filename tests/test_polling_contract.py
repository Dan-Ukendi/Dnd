"""Polling contract (2026-12-05, the DM: « the Scenes pages send me back to the top »).

Every element that polls on a timer must:
- answer 204 (htmx swaps nothing) while what it shows is unchanged;
- never be an ancestor of content the user expands or loads (« Show more » pages, folds, text
  fields), so a poll can never close, drop or overwrite it;
- and JS handlers of `htmx:afterSettle` / `htmx:afterSwap` that move the page or a scroll box
  must check which target was swapped (the strip settles every 5 s).
Never calls Google: pending rows are made by `submit` with the job only recorded.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Battle, BattleMap
from app.services.scenes import scene_images as si
from tests.factories import app_js, csrf_token, login
from tests.test_battles import battle, battle_map, place  # noqa: F401 (fixtures)
from tests.test_scene_images import FakeSource
from tests.test_scenes_pages import _dm, _done, _post

ROOT = Path(__file__).resolve().parents[1]
APP_JS = app_js()
NOW = {"HX-Request": "true", "HX-Target": "scene-now"}
REMOTE = {"HX-Request": "true", "HX-Target": "display-remote"}
POLL_RE = re.compile(r'hx-trigger="[^"]*\bevery [^"]+"')
VOID = {"input", "img", "br", "hr", "meta", "link", "source", "area", "col", "embed", "wbr"}


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The background job is only recorded: scenes stay pending (no Google)."""
    started: list[int] = []
    monkeypatch.setattr("app.routes.scenes.run_scene_job", started.append)
    return started


class _Tree(HTMLParser):
    """Each polling element with the tags and ids found inside it."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict] = []
        self.polls: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        for open_node in self.stack:
            if open_node["poll"]:
                open_node["inside"].append((tag, values))
        if tag in VOID:
            return
        trigger = values.get("hx-trigger") or ""
        node = {"tag": tag, "attrs": values, "poll": "every " in trigger, "inside": []}
        self.stack.append(node)
        if node["poll"]:
            self.polls.append(node)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                del self.stack[index:]
                return


def _polls(html: str) -> list[dict]:
    tree = _Tree()
    tree.feed(html)
    return tree.polls


def _poll_url(html: str, element_id: str) -> str:
    match = re.search(rf'id="{element_id}"[^>]*hx-get="([^"]+)"', html)
    assert match, element_id
    return match.group(1).replace("&amp;", "&")


# --- The page scripts -----------------------------------------------------------------------------


def test_place_tree_settle_handler_checks_its_target() -> None:
    start = APP_JS.index("(function initPlaceSearch()")
    block = APP_JS[start : APP_JS.index("})();", start)]
    handler = block[block.index('addEventListener("htmx:afterSettle"') :]
    guard = handler.index('swapped.id !== "scene-places"')
    assert guard < handler.index("showSelected()")
    assert guard < handler.index('field.value = ""')
    # a row folded away has no box: the tree is never moved for it
    assert "getClientRects().length" in block


def test_the_player_map_script_keeps_the_polling_rules() -> None:
    stage = (ROOT / "app" / "static" / "js" / "battle-stage.js").read_text(encoding="utf-8")
    # every handler of a swap checks that the swapped element is the map
    for event in ("htmx:beforeSwap", "htmx:afterSwap", "htmx:afterSettle"):
        handler = stage[stage.index(f'addEventListener("{event}"') :]
        assert '?.id === "battle-view"' in handler[: handler.index("});")] or (
            '?.id !== "battle-view"' in handler[: handler.index("});")]
        )
    # an answer dropped under a finger is asked for again by the event the template listens to
    assert 'htmx.trigger(view, "stage-free")' in stage
    template = (ROOT / "app" / "templates" / "battle" / "_player_view.html").read_text("utf-8")
    assert 'hx-trigger="every 3s, stage-free"' in template
    # an answer held back for its picture goes in through htmx itself (status out of band too)
    assert "htmx.swap(target, detail.serverResponse" in stage
    # no fold or view state is kept between pages
    assert "sessionStorage" not in stage and "localStorage" not in stage


def test_encounter_pick_brings_the_sheet_into_view() -> None:
    assert 'target.id === "encounter-play"' in APP_JS and "[data-creature-pick]" in APP_JS
    # the element that asked is `requestConfig.elt` (`detail.elt` is the swapped element)
    assert "event.detail.requestConfig.elt" in APP_JS
    play = (ROOT / "app" / "templates" / "monsters" / "_play.html").read_text(encoding="utf-8")
    assert "data-creature-pick" in play and 'tabindex="-1" data-creature-heading' in play


# --- Scenes home, archives, scene page --------------------------------------------------------


def test_gallery_poll_never_holds_show_more(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    world = _dm(db, client)
    for _ in range(si.GALLERY_PAGE + 2):
        _done(db, world["hall"])
    pending = si.start_scene(db, world["hall"], "En cours", [], [])
    page = client.get("/mj/scenes/archives").text
    assert 'id="scene-gallery-more"' in page
    polls = _polls(page)
    assert polls, "the pending card polls"
    for node in polls:
        assert node["attrs"].get("id") != "scene-gallery"
        inside_ids = {attrs.get("id") for _, attrs in node["inside"]}
        assert "scene-gallery-more" not in inside_ids and "scene-gallery" not in inside_ids
    card = next(node for node in polls if node["attrs"].get("id") == f"scene-card-{pending.id}")
    url = card["attrs"]["hx-get"]
    headers = {"HX-Request": "true", "HX-Target": f"scene-card-{pending.id}"}
    assert client.get(url, headers=headers).status_code == 204
    si.run_scene_job(pending.id, FakeSource())
    done = client.get(url, headers=headers)
    assert done.status_code == 200 and "<html" not in done.text
    assert f'id="scene-card-{pending.id}"' in done.text and "every 3s" not in done.text


def test_pending_scene_polls_a_small_box_only(
    db: Session, client: TestClient, jobs: list[int]
) -> None:
    world = _dm(db, client)
    scene = si.start_scene(db, world["hall"], "En cours", [], [])
    page = client.get(f"/mj/scenes/{scene.id}").text
    polls = [node for node in _polls(page) if node["attrs"].get("id") != "scene-now"]
    assert len(polls) == 1 and polls[0]["attrs"]["id"] == "scene-pending"
    tags = {(tag, attrs.get("type", "text")) for tag, attrs in polls[0]["inside"]}
    assert not any(tag in ("details", "textarea", "select", "form") for tag, _ in tags)
    assert not any(tag == "input" for tag, _ in tags)
    poll = {"HX-Request": "true", "HX-Target": "scene-pending"}
    assert client.get(f"/mj/scenes/{scene.id}", headers=poll).status_code == 204
    si.run_scene_job(scene.id, FakeSource())
    done = client.get(f"/mj/scenes/{scene.id}", headers=poll)
    assert done.status_code == 200
    assert done.headers["hx-retarget"] == "#scene-view" and done.headers["hx-reswap"] == "outerHTML"
    assert 'id="scene-view"' in done.text and "every 2s" not in done.text


def test_strip_and_remote_answer_204_while_unchanged(db: Session, client: TestClient) -> None:
    _dm(db, client)
    page = client.get("/mj/scenes").text
    url = _poll_url(page, "scene-now")
    assert "vue=" in url
    assert client.get(url, headers=NOW).status_code == 204
    assert client.get(url, headers=NOW).status_code == 204
    remote_page = client.get("/mj/display/telecommande").text
    remote_url = _poll_url(remote_page, "display-remote")
    assert "vue=" in remote_url
    assert client.get(remote_url, headers=REMOTE).status_code == 204

    assert _post(client, "/mj/display/rideau", {"valeur": "1"}).status_code == 303
    changed = client.get(url, headers=NOW)
    assert changed.status_code == 200 and "Curtain down" in changed.text
    assert _poll_url(changed.text, "scene-now") != url
    assert client.get(_poll_url(changed.text, "scene-now"), headers=NOW).status_code == 204
    remote = client.get(remote_url, headers=REMOTE)
    assert remote.status_code == 200 and "Lift the Curtain" in remote.text
    # no key (an old page): the fragment, as before
    assert client.get("/mj/display/maintenant", headers=NOW).status_code == 200


def test_a_strip_notice_goes_away_at_the_next_poll(db: Session, client: TestClient) -> None:
    _dm(db, client)
    answer = client.post(
        "/mj/display/zoom",
        data={"x": "10", "y": "10", "csrf_token": csrf_token(client, "/mj/scenes")},
        headers=NOW,
    )
    assert answer.status_code == 200 and "scene-now__notice" in answer.text
    following = client.get(_poll_url(answer.text, "scene-now"), headers=NOW)
    assert following.status_code == 200 and "scene-now__notice" not in following.text


def test_remote_pictures_keep_a_fixed_ratio() -> None:
    css = (ROOT / "app" / "static" / "css" / "scenes.css").read_text(encoding="utf-8")
    for selector in (".remote__picture img {", ".remote__recap-thumb {"):
        rule = css[css.index(selector) :]
        assert "aspect-ratio: 16 / 9" in rule[: rule.index("}")], selector
    assert "100dvh" not in css


# --- Battle maps and the player's map ----------------------------------------------------------


def test_pending_battle_map_polls_a_small_box_only(db: Session, client: TestClient) -> None:
    from app.services.battle import battle_maps as bm
    from app.services.battle.battle_maps import MapRequest
    from tests.test_battle_maps_generated import FakeMapSource
    from tests.test_battle_maps_generated import _dm as map_dm

    w = map_dm(db, client)
    generated, _ = bm.submit(db, MapRequest(w["hall"]))
    page = client.get(f"/mj/combat/cartes/{generated.id}").text
    polls = _polls(page)
    assert len(polls) == 1 and polls[0]["attrs"]["id"] == "battle-map-pending"
    assert not any(tag in ("details", "input", "form") for tag, _ in polls[0]["inside"])
    poll = {"HX-Request": "true", "HX-Target": "battle-map-pending"}
    assert client.get(f"/mj/combat/cartes/{generated.id}", headers=poll).status_code == 204
    bm.run_map_job(generated.id, FakeMapSource())
    arrived = client.get(f"/mj/combat/cartes/{generated.id}", headers=poll)
    assert arrived.headers["hx-redirect"] == f"/mj/combat/nouveau?carte={generated.id}"
    # the place's list of maps polls with its key: 204 while no card changed
    pending, _ = bm.submit(db, MapRequest(w["hall"], "autre"))
    wizard = client.get("/mj/combat/nouveau?lieu=hall").text
    url = re.search(r'hx-get="(/mj/combat/nouveau\?lieu=hall[^"]*)"', wizard).group(1)
    url = url.replace("&amp;", "&")
    assert "vue=" in url
    assert client.get(url, headers={"HX-Request": "true"}).status_code == 204
    assert pending.id


def test_player_map_polls_its_tokens_only(
    client: TestClient,
    db: Session,
    battle: Battle,  # noqa: F811
    battle_map: BattleMap,  # noqa: F811
) -> None:
    place(db, battle, {"Zilvra": (10, 10), "Troll": (12, 13)})
    login(client, "alice")
    page = client.get("/joueur/combat").text
    # The picture keeps its size while another one loads, and no poll replaces it.
    image = re.search(r"<img data-battle-picture[^>]*>", page).group(0)
    assert 'src="/joueur/combat/carte?vue=' in image
    assert f'width="{32 * 64}" height="{24 * 64}"' in image
    # The second picture, where the next one is loaded and fades in: same size, nothing to fetch.
    second = re.search(r"<img data-battle-next[^>]*>", page).group(0)
    assert f'width="{32 * 64}" height="{24 * 64}"' in second and "src=" not in second
    assert page.index("<img data-battle-next") < page.index('id="battle-view"')
    polls = _polls(page)
    assert len(polls) == 1 and polls[0]["attrs"]["id"] == "battle-view"
    # The timer, and the event the page sends when an answer was dropped under a finger.
    assert polls[0]["attrs"]["hx-trigger"] == "every 3s, stage-free"
    unswappable = {"img", "button", "form", "input", "select", "textarea", "details"}
    assert not unswappable & {tag for tag, _ in polls[0]["inside"]}
    assert "hx-swap-oob" not in page and page.count('id="battle-status"') == 1
    url = _poll_url(page, "battle-view")
    assert "vue=" in url
    assert client.get(url, headers={"HX-Request": "true"}).status_code == 204
    place(db, battle, {"Troll": (13, 13)})
    moved = client.get(url, headers={"HX-Request": "true"})
    assert moved.status_code == 200 and "<html" not in moved.text
    assert "<img" not in moved.text and "data-stage-box" not in moved.text
    assert '<div id="battle-status" data-battle-status hx-swap-oob="true">' in moved.text


def test_dm_board_polls_only_the_hidden_sync(
    client: TestClient,
    db: Session,
    battle: Battle,  # noqa: F811
) -> None:
    """The grid, the panel and the tray are never swapped by a timer: a drag, a typed value and a
    selection survive every poll."""
    place(db, battle, {"Zilvra": (10, 10), "Troll": (12, 13)})
    login(client, "maitre")
    token = next(token for token in battle.tokens if token.label == "Troll")
    page = client.get(f"/mj/combat/{battle.id}?pion={token.id}").text
    polls = _polls(page)
    assert len(polls) == 1 and polls[0]["attrs"]["id"] == "battle-sync"
    assert "hidden" in polls[0]["attrs"]
    assert {tag for tag, _ in polls[0]["inside"]} == {"span"}
    url = _poll_url(page, "battle-sync")
    assert client.get(url, headers={"HX-Request": "true"}).status_code == 204


def test_player_move_bar_is_outside_the_polled_map(
    client: TestClient,
    db: Session,
    battle: Battle,  # noqa: F811
) -> None:
    place(db, battle, {"Zilvra": (10, 10)})
    login(client, "alice")
    page = client.get("/joueur/combat").text
    polls = _polls(page)
    assert [poll["attrs"]["id"] for poll in polls] == ["battle-view"]
    fields = ("form", "input", "select", "textarea", "details")
    assert not any(tag in fields for tag, _ in polls[0]["inside"])
    assert "data-battle-move-bar" in page


def test_every_poll_in_the_templates_is_known() -> None:
    """A new `every` poll must be added here once it follows the rules above."""
    known = {
        "battle/_dm_sync.html",
        "battle/_icon_block.html",
        "battle/_map_status.html",
        "battle/_player_view.html",
        "battle/new.html",
        "dm/_sync_status.html",
        "episodes/_scene_card.html",
        "fiches/_tier_map.html",
        "scenes/_macros.html",
        "scenes/_now.html",
        "scenes/_remote.html",
        "scenes/_scene.html",
    }
    templates = ROOT / "app" / "templates"
    found = {
        path.relative_to(templates).as_posix()
        for path in templates.rglob("*.html")
        if POLL_RE.search(path.read_text(encoding="utf-8"))
    }
    assert found == known


def test_sync_status_poll_answers_204_while_the_run_is_unchanged(
    db: Session, client: TestClient
) -> None:
    from app.models import Role, SyncStatus
    from app.services.sync import start_run
    from tests.factories import make_user

    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    run = start_run(db, full=False, trigger="ui")
    page = client.get("/mj").text
    key = f"{run.id}-{SyncStatus.RUNNING}"
    assert f'hx-get="/mj/synchronisation?vue={key}"' in page
    assert client.get(f"/mj/synchronisation?vue={key}").status_code == 204
    run.status = SyncStatus.SUCCESS
    db.commit()
    answer = client.get(f"/mj/synchronisation?vue={key}")
    assert answer.status_code == 200
    assert "Succeeded" in answer.text
    assert "every 2s" not in answer.text
