"""Movement on the battle board: speeds, geometry, the players' and the DM's moves, the sync.

Monster Speed lines and names are INVENTED (same shapes as the printed ones).
"""

import json
import re
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy.orm import Session

from app.db import get_session_factory
from app.models import (
    Battle,
    BattleMap,
    BattleToken,
    CharacterProfile,
    Encounter,
    Monster,
    MonsterInstance,
    User,
)
from app.services.battle import battle_monsters as enemies
from app.services.battle import movement
from app.services.battle.battles import active_battle, create_battle, player_sight
from app.services.battle.movement import MoveError, TokenSpeeds
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user
from tests.test_battles import COLS, ROWS, battle, battle_map, place, post_form, tokens

__all__ = ["battle", "battle_map"]  # fixtures of test_battles

HTMX = {"HX-Request": "true"}
UNSEEN = "You cannot see that square: get closer first."


def _sheet(db: Session, character_id: int, speed: str) -> None:
    db.merge(
        CharacterProfile(character_id=character_id, combat={"stats": {"speed": speed, "ac": 15}})
    )
    db.flush()


@pytest.fixture
def fight(db: Session, battle: Battle) -> Battle:
    """« Combat 1 » with « 30 ft. » on the sheet of both played characters."""
    for token in battle.tokens:
        if token.character_id is not None:
            _sheet(db, token.character_id, "30 ft.")
    db.commit()
    return battle


def _monster_for(db: Session, token: BattleToken, speed: str, name: str = "Bog Stalker") -> None:
    key = f"{name.lower().replace(' ', '-')}-{token.id}"
    monster = Monster(key=key, name=name, cr="1", cr_value=1, data={"speed": speed})
    encounter = Encounter(name="Test")
    encounter.instances = [
        MonsterInstance(monster=monster, label=name, max_hp=9, current_hp=9, battle_token=token)
    ]
    db.add(encounter)
    db.commit()


def _token(db: Session, fight: Battle, label: str) -> BattleToken:
    db.expire_all()
    return tokens(db, fight)[label]


def _cell(db: Session, fight: Battle, label: str) -> tuple[int | None, int | None]:
    token = _token(db, fight, label)
    return token.col, token.row


def _wall(db: Session, fight: Battle, line: int) -> None:
    """A tall thin wall from top to bottom, left of that column."""
    assert fight.map is not None
    fight.map.obstacles = {"grid": ["." * COLS] * ROWS, "walls": [f"v {line} 0-{ROWS - 1}"]}
    db.commit()


def _round(db: Session, fight: Battle, number: int = 1) -> None:
    fight.round_number = number
    db.commit()


# --- Units --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "walk", "modes"),
    [
        ("30 ft.", 30, ()),
        ("30 feet", 30, ()),
        ("30ft", 30, ()),
        ("30 ft., Fly 60 ft. (hover)", 30, (("Fly", 60),)),
        (
            "40 ft., Swim 40 ft., Burrow 30 ft., Fly 80 ft., Climb 20 ft.",
            40,
            (("Burrow", 30), ("Climb", 20), ("Fly", 80), ("Swim", 40)),
        ),
        ("20 ft., Climb or Fly 25 ft. (DM's choice)", 20, (("Fly", 25),)),
        ("30 ft., 45 ft. (toad form only)", 30, ()),
        ("5 ft., Swim Speed 40 ft.", 5, (("Swim", 40),)),
        ("Swim 40 ft.", None, (("Swim", 40),)),
        ("—", None, ()),
        ("", None, ()),
        (None, None, ()),
    ],
)
def test_parse_speed_line(
    line: str | None, walk: int | None, modes: tuple[tuple[str, int], ...]
) -> None:
    assert movement.parse_speed_line(line) == (walk, modes)


def test_squares_distance_cost_and_side() -> None:
    sizes = ["tiny", "small", "medium", "large", "huge", "gargantuan", "colossal"]
    assert [movement.squares_of(size) for size in sizes] == [1, 1, 1, 2, 3, 4, 1]
    assert movement.straight_squares(3, 3, 3, 8) == 5
    assert movement.straight_squares(3, 3, 6, 6) == 6  # side by side, never diagonal
    assert movement.straight_squares(3, 3, 1, 8) == 7
    # Eight stored values, two sides.
    sides = [movement.side_of(facing) for facing in (None, *range(8))]
    assert sides == ["right"] * 6 + ["left"] * 3
    assert movement.feet_label(30) == "9 m" and movement.feet_label(5) == "1.5 m"
    assert movement.feet_label(0) == "0 m"


def test_footprint_and_clamp(battle: Battle) -> None:
    token = BattleToken(label="Ogre", color="#111111", size="large", col=4, row=5)
    assert movement.footprint(token) == {(4, 5), (5, 5), (4, 6), (5, 6)}
    assert movement.clamp_anchor(battle, token, COLS - 1, ROWS - 1) == (COLS - 2, ROWS - 2)
    assert movement.clamp_anchor(battle, token, 0, 3) == (0, 3)
    assert movement.footprint(BattleToken(label="Out", color="#111111", size="large")) == set()


def test_speeds_come_from_sheet_monster_or_dm(
    db: Session,
    battle_map: BattleMap,
) -> None:
    played = make_character(db, "Zilvra", make_user(db, "alice"))
    guest = make_character(db, "Guest Test", make_user(db, "guest"))
    guest.is_guest = True
    _sheet(db, played.id, "30 ft.")
    _sheet(db, guest.id, "25 ft.")
    db.commit()
    fight = create_battle(db, battle_map, "Speeds", [("noir", "Linked"), ("vert", "Plain")])
    found = tokens(db, fight)
    _monster_for(db, found["Linked"], "40 ft., Fly 80 ft.")
    expected = {
        "Zilvra": TokenSpeeds(30, (), "sheet"),
        "Guest Test": TokenSpeeds(25, (), "sheet"),
        "Linked": TokenSpeeds(40, (("Fly", 80),), "monster"),
        "Plain": TokenSpeeds(None, (), "none"),
    }
    assert {label: movement.token_speeds(db, token) for label, token in found.items()} == expected
    every = movement.battle_speeds(db, fight)
    assert {label: every[token.id] for label, token in found.items()} == expected
    found["Linked"].speed_override = 10
    assert movement.token_speeds(db, found["Linked"]) == TokenSpeeds(10, (("Fly", 10),), "override")
    assert expected["Linked"].feet("Fly") == 80 and expected["Linked"].feet("Swim") == 40
    assert expected["Linked"].has_choice and not expected["Zilvra"].has_choice


def test_move_state() -> None:
    fight = Battle(name="State", round_number=0, moves_paused=False)
    token = BattleToken(label="A", color="#111111", col=1, row=1, dashes=0, move_mode="", trail=[])
    speeds = TokenSpeeds(30, (("Fly", 60),), "monster")
    free = movement.move_state(fight, token, speeds)
    assert (free.counted, free.left_ft, free.spent_ft, free.left_squares) == (False, 30, 0, 6)
    assert free.readout == "Speed 9 m" and not free.can_dash

    fight.round_number = 2
    token.trail = [{"c": 0, "r": 0, "f": None, "ft": 20, "by": "p"}]
    state = movement.move_state(fight, token, speeds)
    assert (state.spent_ft, state.left_ft, state.budget_ft, state.over_ft) == (20, 10, 30, 0)
    assert state.readout == "3 m left of 9 m" and state.can_undo_player

    token.dashes = 1
    dashed = movement.move_state(fight, token, speeds)
    assert (dashed.left_ft, dashed.budget_ft, dashed.can_cancel_dash) == (40, 60, True)
    token.trail = [*token.trail, {"c": 0, "r": 0, "f": None, "ft": 25, "by": "d"}]
    spent = movement.move_state(fight, token, speeds)
    assert spent.left_ft == 15 and not spent.can_cancel_dash and not spent.can_undo_player

    token.dashes = 0
    over = movement.move_state(fight, token, speeds)
    assert (over.left_ft, over.over_ft) == (0, 15)
    assert over.readout == "4.5 m over (13.5 m of 9 m)"
    token.move_mode = "Fly"  # what was spent stays spent
    flying = movement.move_state(fight, token, speeds)
    assert (flying.speed_ft, flying.left_ft) == (60, 15)
    unknown = movement.move_state(fight, token, TokenSpeeds(None))
    assert unknown.left_ft is None and unknown.left_squares is None
    assert unknown.readout == "Speed not set" and not unknown.can_dash


def test_long_trails_are_folded() -> None:
    token = BattleToken(label="A", color="#111111", col=0, row=0, trail=[])
    for number in range(1, 41):
        movement._add_leg(token, number, 0, feet=5, by="d")
    assert len(token.trail) == movement.TRAIL_LIMIT
    assert movement.spent_ft(token) == 200
    assert token.trail[0]["c"] == 0 and token.trail[0]["ft"] == 55
    assert token.trail[-1]["c"] == 39


# --- The player's moves -------------------------------------------------------------------------


@dataclass
class Phone:
    """A player on the Map page: posts what battle.js would post for the last fragment received."""

    client: TestClient
    html: str = ""
    token: str = ""

    def open(self) -> "Phone":
        self.html = self.client.get("/joueur/combat").text
        self.token = csrf_token(self.client, "/joueur/combat")
        return self

    def data(self, name: str) -> str | None:
        found = re.search(rf'<div id="battle-view"[^>]* data-{name}="([^"]*)"', self.html)
        return found.group(1) if found else None

    def view(self) -> dict[str, str]:
        """What the page knows of the own token: the hidden fields of the move bar."""
        return {
            "de_col": self.data("self-col") or "",
            "de_row": self.data("self-row") or "",
            "vision": self.data("vision") or "",
        }

    def post(self, path: str, **data: str) -> str:
        """The error message of the answer, or ''."""
        answer = self.client.post(
            f"/joueur/combat/{path}", data=data, headers={**HTMX, "X-CSRF-Token": self.token}
        )
        assert answer.status_code == 200 and "<html" not in answer.text
        assert 'id="battle-view"' in answer.text
        self.html = answer.text
        trigger = answer.headers.get("HX-Trigger")
        if trigger is None:
            return ""
        message = json.loads(trigger)["play-message"]
        assert message["kind"] == "error"
        return message["text"]

    def step(self, dc: int, dr: int, **extra: str) -> str:
        view = self.view()
        target = {"col": str(int(view["de_col"]) + dc), "row": str(int(view["de_row"]) + dr)}
        return self.post("deplacement", **{**view, **target, **extra})


@pytest.fixture
def phone(client: TestClient, db: Session, fight: Battle) -> Phone:
    place(db, fight, {"Zilvra": (10, 10)})
    login(client, "alice")
    return Phone(client).open()


def test_free_movement_is_one_speed_per_move(db: Session, fight: Battle, phone: Phone) -> None:
    assert "Free movement: up to 9 m per move" in phone.html
    assert phone.data("move-left") == "6" and "data-move-counted" not in phone.html
    assert phone.step(6, 0) == ""
    moved = _token(db, fight, "Zilvra")
    assert (moved.col, moved.row) == (16, 10)
    assert movement.spent_ft(moved) == 0 and moved.trail[-1]["by"] == "p"
    assert phone.data("move-left") == "6"
    assert "Dash" not in phone.html
    assert "Too far" in phone.step(7, 0)
    assert _cell(db, fight, "Zilvra") == (16, 10)
    assert phone.post("foncer") == "Not possible now."
    # the Difficult Terrain tick does not exist in free movement
    assert phone.step(-6, 0, double="1") == ""


def test_rounds_count_every_leg(db: Session, fight: Battle, phone: Phone) -> None:
    _round(db, fight)
    phone.open()
    assert "Movement: 9 m left of 9 m · Round 1" in phone.html
    assert phone.step(3, 0) == ""
    assert "Movement: 4.5 m left of 9 m" in phone.html and phone.data("move-left") == "3"
    assert phone.step(0, 3) == ""
    assert "No movement left this round." in phone.html
    assert phone.data("move-left") is None and "data-move-toggle" not in phone.html
    assert phone.step(1, 0) == "No movement left this round."
    assert _cell(db, fight, "Zilvra") == (13, 13)
    # Dash: one more Speed, twice at most
    assert phone.post("foncer") == ""
    assert "Movement: 9 m left of 18 m" in phone.html
    assert phone.post("foncer") == ""
    assert "Dash (+9 m)" not in phone.html and "Cancel Dash" in phone.html
    assert phone.post("foncer") == "Dash is already used twice this turn."
    assert phone.post("foncer", annuler="1") == ""
    assert phone.step(-1, 0) == ""
    assert "Cancel Dash" not in phone.html
    assert phone.post("foncer", annuler="1") == "That Dash is already spent."
    movement.next_round(db, fight)
    db.commit()
    phone.open()
    assert "Movement: 9 m left of 9 m · Round 2" in phone.html


def test_difficult_terrain_costs_double(db: Session, fight: Battle, phone: Phone) -> None:
    _round(db, fight)
    phone.open()
    assert "Too far" in phone.step(4, 0, double="1")
    assert phone.step(3, 0, double="1") == ""
    assert "No movement left this round." in phone.html


def test_occupied_own_and_outside_squares(db: Session, fight: Battle, phone: Phone) -> None:
    place(db, fight, {"Troll": (12, 10)})
    phone.open()
    outside = "Pick a square of the map."
    assert phone.step(2, 0) == "That square is occupied."
    assert phone.step(0, 0) == outside
    for col, row in ((-1, 0), (COLS, 0), (0, ROWS), (99999999999, 0)):
        assert phone.post("deplacement", **phone.view(), col=str(col), row=str(row)) == outside
    assert _cell(db, fight, "Zilvra") == (10, 10)
    bad = phone.client.post(
        "/joueur/combat/deplacement",
        data={**phone.view(), "col": "x", "row": "1"},
        headers={**HTMX, "X-CSRF-Token": phone.token},
    )
    assert bad.status_code == 400


def test_a_large_token_blocks_all_its_squares(db: Session, fight: Battle, phone: Phone) -> None:
    _token(db, fight, "Troll").size = "large"
    db.commit()
    place(db, fight, {"Troll": (12, 10)})
    phone.open()
    assert 'data-squares="2"' in phone.html
    for step in ((2, 0), (3, 0), (2, 1), (3, 1)):
        assert phone.step(*step) == "That square is occupied."
    assert phone.step(4, 0) == ""


def test_a_stale_view_never_moves(db: Session, fight: Battle, phone: Phone) -> None:
    stale = "The map changed. Look again and retry."
    assert phone.step(1, 0, vision="0" * 16) == stale
    place(db, fight, {"Zilvra": (12, 10)})  # the DM dragged the token meanwhile
    assert phone.step(1, 0) == stale
    assert _cell(db, fight, "Zilvra") == (12, 10)
    assert phone.step(1, 0) == ""  # the answer was the fresh map


def test_paused_unknown_and_zero_speed(db: Session, fight: Battle, phone: Phone) -> None:
    movement.set_paused(db, fight, True)
    db.commit()
    assert phone.step(1, 0) == "The DM has paused movement."
    assert "The DM has paused movement." in phone.html and "data-move-toggle" not in phone.html
    db.expire_all()
    movement.set_paused(db, fight, False)
    db.commit()
    token = _token(db, fight, "Zilvra")
    token.speed_override = 0
    db.commit()
    assert phone.step(1, 0) == "No movement left this round."
    assert "Your Speed is 0: you cannot move." in phone.html
    token.speed_override = None
    _sheet(db, token.character_id, "—")
    db.commit()
    assert "ask the DM" in phone.step(1, 0)
    assert "Your Speed is not on your sheet: ask the DM." in phone.html
    assert _cell(db, fight, "Zilvra") == (10, 10)


def test_player_undo(db: Session, fight: Battle, phone: Phone) -> None:
    _round(db, fight)
    phone.open()
    assert "Undo Last Move" not in phone.html
    assert phone.post("deplacement/annuler") == "Nothing to undo."
    phone.step(2, 0)
    phone.step(0, 2)
    assert phone.post("deplacement/annuler") == ""
    token = _token(db, fight, "Zilvra")
    assert (token.col, token.row) == (12, 10)
    assert "Movement: 6 m left of 9 m" in phone.html
    place(db, fight, {"Troll": (10, 10)})  # someone took the square to return to
    assert phone.post("deplacement/annuler") == "That square is occupied."
    place(db, fight, {"Troll": (20, 20)})
    movement.dm_move(db, _token(db, fight, "Zilvra"), 14, 10)
    db.commit()
    assert "The DM moved your character" in phone.post("deplacement/annuler")
    movement.next_round(db, fight)
    db.commit()
    assert phone.post("deplacement/annuler") == "Nothing to undo."


def test_player_chooses_among_several_speeds(db: Session, fight: Battle, phone: Phone) -> None:
    assert "/joueur/combat/vitesse" not in phone.html  # one Speed: no chooser
    assert phone.post("vitesse", mode="Fly") == "Not possible now."
    _sheet(db, _token(db, fight, "Zilvra").character_id, "30 ft., Fly 60 ft.")
    db.commit()
    phone.open()
    assert "Walk 9 m" in phone.html and "Fly 18 m" in phone.html
    assert phone.post("vitesse", mode="Fly") == ""
    assert "up to 18 m per move" in phone.html and phone.data("move-left") == "12"


def test_the_poll_says_when_to_swap(db: Session, fight: Battle, phone: Phone) -> None:
    def poll() -> int:
        url = re.search(r'hx-get="(/joueur/combat/vue\?vue=[^"]+)"', phone.html).group(1)
        answer = phone.client.get(url, headers=HTMX)
        if answer.status_code == 200:
            phone.html = answer.text
        return answer.status_code

    _round(db, fight)
    assert poll() == 200 and poll() == 204
    assert phone.step(5, 0) == ""
    assert phone.data("self-col") == "15" and poll() == 204
    movement.dm_give_back(db, _token(db, fight, "Zilvra"))
    db.commit()
    assert poll() == 200 and "9 m left of 9 m" in phone.html
    movement.next_round(db, fight)
    db.commit()
    assert poll() == 200 and "Round 2" in phone.html
    movement.set_paused(db, fight, True)
    db.commit()
    assert poll() == 200 and "paused" in phone.html
    place(db, fight, {"Zilvra": (31, 0)})
    assert poll() == 200 and phone.data("self-row") == "0"


def test_nothing_about_hidden_or_other_tokens_leaks(
    db: Session, fight: Battle, phone: Phone
) -> None:
    found = tokens(db, fight)
    _monster_for(db, found["Troll"], "35 ft., Fly 75 ft.")
    _wall(db, fight, 22)
    place(db, fight, {"Troll": (12, 10), "Gobelin 1": (25, 22)})
    _round(db, fight)
    movement.dm_move(db, _token(db, fight, "Troll"), 13, 10)
    db.commit()
    phone.open()
    hidden = tokens(db, fight)["Gobelin 1"].id

    def check(html: str) -> None:
        assert "Troll" not in html and "Gobelin" not in html and "Bog Stalker" not in html
        assert f'data-battle-token="{hidden}"' not in html
        assert f"/{hidden}" not in html
        assert "10.5 m" not in html and "22.5 m" not in html
        for tag in re.findall(r"<span[^>]*data-battle-token[^>]*>", html):
            assert "data-move" not in tag and "readout" not in tag
        assert not re.search(r"\d\s*ft\b", html)

    check(phone.html)
    assert phone.step(3, 0) == "That square is occupied."
    check(phone.html)
    # Every square out of sight is refused with the same words, occupied or not.
    for col, row in ((25, 22), (26, 22)):
        answer = phone.post("deplacement", **phone.view(), col=str(col), row=str(row))
        assert answer == UNSEEN
    check(phone.html)


def test_a_big_token_is_shown_by_any_of_its_squares(
    db: Session, fight: Battle, phone: Phone
) -> None:
    """One square in sight shows the whole creature; none, and it neither shows nor blocks."""
    _wall(db, fight, 12)
    _token(db, fight, "Troll").size = "large"
    place(db, fight, {"Troll": (13, 10)})
    phone.open()
    assert 'data-squares="2"' not in phone.html
    assert phone.step(3, 0) == UNSEEN
    place(db, fight, {"Troll": (11, 10)})  # half of it on this side of the wall
    phone.open()
    assert 'data-squares="2"' in phone.html
    assert phone.step(1, 0) == "That square is occupied."


def test_player_move_guards(
    client: TestClient, other_client: TestClient, db: Session, fight: Battle, phone: Phone
) -> None:
    paths = ["deplacement", "deplacement/annuler", "foncer", "vitesse"]
    data = {"col": "1", "row": "1", "de_col": "8", "de_row": "6", "vision": "0" * 16}
    for path in paths:
        assert client.post(f"/joueur/combat/{path}", data=data).status_code == 403
    visitor = {**data, "csrf_token": csrf_token(other_client, "/connexion/mj")}
    for path in paths:
        answer = other_client.post(f"/joueur/combat/{path}", data=visitor, follow_redirects=False)
        assert answer.status_code == 303
    login(other_client, "maitre")
    for path in paths:
        assert post_form(other_client, f"/joueur/combat/{path}", data).status_code == 404
    other_client.cookies.clear()
    place(db, fight, {"Khaetar": (3, 3)})
    login(other_client, "bob")
    assert Phone(other_client).open().step(1, 0) == ""
    assert _cell(db, fight, "Khaetar") == (4, 3) and _cell(db, fight, "Zilvra") == (10, 10)


def test_player_without_token_on_the_map(db: Session, fight: Battle, phone: Phone) -> None:
    token = _token(db, fight, "Zilvra")
    token.col = token.row = None
    db.commit()
    for path in ("deplacement/annuler", "foncer", "vitesse"):
        assert phone.post(path) == "Your character is not on the map."
    assert "not on the map yet" in phone.html and "data-vision" not in phone.html
    fight.ended_at = fight.started_at
    db.commit()
    assert phone.post("foncer") == "Your character is not on the map."
    assert "No battle is running" in phone.html and "data-picture" not in phone.html


def test_player_page_markup(db: Session, fight: Battle, phone: Phone) -> None:
    for number in (0, 1):
        _round(db, fight, number)
        page = phone.client.get("/joueur/combat").text
        assert bare_numbers(page) == []
        assert 'data-square-m="1.5"' in page
        view = phone.client.get("/joueur/combat/vue").text
        assert not re.search(r"<(form|input|select|textarea|details)\b", view)
        assert "data-battle-move-bar" not in view and 'id="battle-move"' in page


# --- The DM's board -----------------------------------------------------------------------------


@pytest.fixture
def dm(client: TestClient, fight: Battle) -> TestClient:
    login(client, "maitre")
    return client


def _post(client: TestClient, url: str, **data: str) -> Response:
    headers = {**HTMX, "X-CSRF-Token": csrf_token(client, "/mj/combat")}
    return client.post(url, data=data, headers=headers, follow_redirects=False)


def test_dm_moves_are_counted_never_refused(db: Session, fight: Battle, dm: TestClient) -> None:
    zilvra = tokens(db, fight)["Zilvra"]
    url = f"/mj/combat/{fight.id}/pions/{zilvra.id}"

    def drop(col: int, row: int, **extra: str) -> str:
        assert _post(dm, url, col=str(col), row=str(row), **extra).status_code == 204
        db.expire_all()
        states = {state.id: state for state in movement.dm_states(db, fight)}
        return states[zilvra.id].readout

    assert drop(4, 4) == "Speed 9 m" and zilvra.trail == []  # placed from the tray
    assert drop(10, 4) == "Speed 9 m"
    assert movement.spent_ft(zilvra) == 0  # free movement: nothing is counted
    movement.start_rounds(db, fight)
    db.commit()
    assert drop(12, 4) == "6 m left of 9 m"
    assert drop(12, 4) == "6 m left of 9 m" and len(zilvra.trail) == 1  # same square: no leg
    assert drop(20, 4, libre="1") == "6 m left of 9 m" and len(zilvra.trail) == 2
    assert drop(20, 12) == "6 m over (15 m of 9 m)"
    assert "is-over" in dm.get(f"/mj/combat/{fight.id}").text
    place(db, fight, {"Troll": (21, 12)})
    assert "over" in drop(21, 12)  # an occupied square is the DM's business
    assert _post(dm, url, col=str(COLS), row="0").status_code == 422
    zilvra.col = zilvra.row = None
    db.commit()
    assert drop(1, 1) == "9 m left of 9 m" and zilvra.trail == []


def test_a_large_token_is_pulled_back_on_the_map(
    db: Session, fight: Battle, dm: TestClient
) -> None:
    troll = tokens(db, fight)["Troll"]
    troll.size = "large"
    db.commit()
    url = f"/mj/combat/{fight.id}/pions/{troll.id}"
    assert _post(dm, url, col=str(COLS - 1), row=str(ROWS - 1)).status_code == 204
    assert _cell(db, fight, "Troll") == (COLS - 2, ROWS - 2)


def test_rounds_pause_reset_and_kill(db: Session, fight: Battle, dm: TestClient) -> None:
    base = f"/mj/combat/{fight.id}"
    troll = tokens(db, fight)["Troll"]

    def dirty() -> None:
        db.expire_all()
        for token in fight.tokens:
            token.col, token.row, token.dashes = 2, token.position, 1
            token.trail = [{"c": 1, "r": 1, "f": None, "ft": 5, "by": "d"}]
            token.speed_override = 25
        db.commit()

    def movements() -> set[tuple[int, int]]:
        db.expire_all()
        return {(len(token.trail), token.dashes) for token in fight.tokens}

    page = dm.get(base).text
    assert "Free Movement" in page and "Start Rounds" in page and "Next Round" not in page
    for action, number in (("commencer", 1), ("suivant", 2), ("suivant", 3), ("arreter", 0)):
        dirty()
        answer = _post(dm, f"{base}/tour", action=action)
        assert answer.status_code == 303 and answer.headers["location"] == base
        assert movements() == {(0, 0)} and fight.round_number == number
    assert _post(dm, f"{base}/tour", action="autre").status_code == 400

    assert _post(dm, f"{base}/pause", valeur="1").status_code == 303
    page = dm.get(base).text
    assert "Player Moves Paused" in page and "Resume Player Moves" in page
    _post(dm, f"{base}/pause", valeur="0")
    db.expire_all()
    assert fight.moves_paused is False

    dirty()
    _post(dm, f"{base}/pions/{troll.id}/tuer")
    db.expire_all()
    assert (troll.trail, troll.dashes) == ([], 0)
    dirty()
    fight.round_number, fight.moves_paused = 4, True
    troll.move_mode = "Fly"
    db.commit()
    assert _post(dm, f"{base}/reinitialiser").status_code == 303
    assert movements() == {(0, 0)}
    assert (fight.round_number, fight.moves_paused) == (0, False)
    assert troll.move_mode == "" and troll.speed_override == 25


def test_movement_controls(db: Session, fight: Battle, dm: TestClient) -> None:
    troll = tokens(db, fight)["Troll"]
    place(db, fight, {"Troll": (4, 4)})
    _round(db, fight)
    url = f"/mj/combat/{fight.id}/pions/{troll.id}/mouvement"

    def act(**data: str) -> str:
        answer = _post(dm, url, **data)
        assert answer.status_code == 200 and answer.headers["HX-Trigger"] == "battle-sync"
        assert 'id="battle-move-controls"' in answer.text and bare_numbers(answer.text) == []
        assert not re.search(r"\d\s*ft\b", answer.text)
        db.expire_all()
        return answer.text

    assert "Speed not set" in act(action="rendre")
    assert "Set a Speed first." in act(action="foncer")
    assert "Nothing to undo." in act(action="annuler")
    assert "Speed 9 m" in act(action="vitesse", pieds="30") and troll.speed_override == 30
    assert "set by you" in dm.get(url).text
    for wrong in ("32", "605", "x"):
        assert "Not possible." in act(action="vitesse", pieds=wrong)
        assert troll.speed_override == 30
    assert "Speed not set" in act(action="vitesse", pieds="")
    _monster_for(db, troll, "30 ft., Fly 60 ft.")
    text = dm.get(url).text
    assert "from the stat block" in text and "Walk 9 m" in text and "Fly 18 m" in text
    assert "Not possible." in act(action="mode", mode="Swim")
    assert "Fly Speed 18 m" in act(action="mode", mode="Fly") and troll.move_mode == "Fly"
    assert "Speed 9 m" in act(action="mode", mode="")
    movement.dm_move(db, troll, 7, 4)
    db.commit()
    assert "4.5 m left of 9 m" in dm.get(url).text
    assert "13.5 m left of 18 m" in act(action="foncer")
    assert "22.5 m left of 27 m" in act(action="foncer")
    assert "Dash is already used twice" in act(action="foncer")
    assert "13.5 m left of 18 m" in act(action="foncer-annuler")
    assert "9 m left of 9 m" in act(action="rendre") and (troll.col, troll.dashes) == (7, 0)
    movement.dm_move(db, troll, 9, 4)
    db.commit()
    act(action="annuler")
    assert (troll.col, troll.row, troll.trail) == (7, 4, [])
    assert _post(dm, url, action="autre").status_code == 400


def _side(db: Session, fight: Battle, label: str) -> str:
    token = _token(db, fight, label)  # first: it reads the battle again
    return movement.sides_of(fight)[token.id]


def _board_token(
    db: Session, fight: Battle, cell: tuple[int, int], enemy: bool = True, **values: object
) -> BattleToken:
    """One more token on the map, an enemy or (`enemy` False) another character."""
    character = None
    if not enemy:
        character = make_character(db, f"Ally {len(fight.tokens)}", make_user(db, "zoe")).id
    token = BattleToken(
        label=f"T{len(fight.tokens)}",
        color="#111111",
        character_id=character,
        col=cell[0],
        row=cell[1],
        position=len(fight.tokens),
        **values,
    )
    fight.tokens.append(token)
    db.commit()
    return token


def test_a_figure_faces_its_nearest_enemy(db: Session, fight: Battle) -> None:
    place(db, fight, {"Zilvra": (10, 10)})
    assert _side(db, fight, "Zilvra") == "right"  # nobody to look at
    far = _board_token(db, fight, (2, 10))
    assert _side(db, fight, "Zilvra") == "left"
    assert movement.sides_of(fight)[far.id] == "right"  # an enemy looks at the characters
    near = _board_token(db, fight, (13, 12))  # 5 squares away, the other 8
    assert _side(db, fight, "Zilvra") == "right"
    # at the same distance the lowest id wins
    movement.dm_move(db, near, 18, 10)
    db.commit()
    assert _side(db, fight, "Zilvra") == "left"
    # it never faces its own side, however near
    _board_token(db, fight, (11, 10), enemy=False)
    assert _side(db, fight, "Zilvra") == "left"


def test_a_large_token_counts_by_its_closest_squares(db: Session, fight: Battle) -> None:
    place(db, fight, {"Zilvra": (10, 10)})
    _board_token(db, fight, (14, 10))  # 3 squares between them
    huge = _board_token(db, fight, (5, 9), size="huge")  # columns 5 to 7: 2 squares between
    assert _side(db, fight, "Zilvra") == "left"
    movement.dm_move(db, huge, 3, 9)  # columns 3 to 5: 4 squares between
    db.commit()
    assert _side(db, fight, "Zilvra") == "right"


def test_an_enemy_in_the_same_column_gives_no_side(db: Session, fight: Battle) -> None:
    place(db, fight, {"Zilvra": (10, 10)})
    _board_token(db, fight, (10, 11))
    assert _side(db, fight, "Zilvra") == "right"  # the last side
    _board_token(db, fight, (9, 12), size="huge")  # its centre is on the same column
    assert _side(db, fight, "Zilvra") == "right"
    _board_token(db, fight, (1, 2))  # the next nearest that is clearly on a side
    assert _side(db, fight, "Zilvra") == "left"


def test_the_last_side_stays_when_the_enemy_is_gone(db: Session, fight: Battle) -> None:
    for leave in (
        lambda foe: enemies.kill(db, foe),
        lambda foe: enemies.remove(db, foe),
        lambda foe: enemies.set_hidden(foe, True),
    ):
        place(db, fight, {"Zilvra": (10, 10)})
        foe = _board_token(db, fight, (4, 10))
        assert _side(db, fight, "Zilvra") == "left"
        leave(foe)
        db.commit()
        assert _side(db, fight, "Zilvra") == "left"
        _token(db, fight, "Zilvra").facing = None
        db.commit()
    # a creature with a stat block, killed through its instance
    foe = _board_token(db, fight, (4, 10))
    _monster_for(db, foe, "30 ft.")
    assert "defeated" in enemies.kill(db, foe)
    db.commit()
    assert _side(db, fight, "Zilvra") == "left"


def test_the_dm_s_choice_lasts_until_the_token_moves(
    db: Session, fight: Battle, dm: TestClient
) -> None:
    place(db, fight, {"Zilvra": (10, 10)})
    foe = _board_token(db, fight, (4, 10))
    zilvra = _token(db, fight, "Zilvra")
    url = f"/mj/combat/{fight.id}/pions/{zilvra.id}/orientation"
    assert _side(db, fight, "Zilvra") == "left"
    assert _post(dm, url, side="right").status_code == 204
    assert _side(db, fight, "Zilvra") == "right"
    assert f'data-token-state="{zilvra.id}"' in dm.get("/mj/combat").text
    assert 'data-turned="right"' in dm.get("/mj/combat").text
    movement.dm_move(db, foe, 6, 12)  # what moves around it changes nothing
    movement.dm_move(db, zilvra, 10, 10)  # nor a drop on its own square
    db.commit()
    assert _side(db, fight, "Zilvra") == "right"
    movement.dm_move(db, zilvra, 11, 10)  # its own move does
    db.commit()
    assert _side(db, fight, "Zilvra") == "left" and zilvra.turned == ""
    movement.dm_undo(db, zilvra)  # undo gives the square and the choice back
    db.commit()
    assert _side(db, fight, "Zilvra") == "right" and zilvra.turned == "right"
    assert _post(dm, url, side="auto").status_code == 204
    assert _side(db, fight, "Zilvra") == "left"
    # off the map the choice is forgotten
    _post(dm, url, side="right")
    movement.take_off_map(_token(db, fight, "Zilvra"))
    assert (zilvra.turned, zilvra.facing) == ("", None)


def test_a_hidden_enemy_never_turns_a_character(
    client: TestClient, other_client: TestClient, db: Session, fight: Battle
) -> None:
    login(client, "maitre")
    login(other_client, "alice")
    place(db, fight, {"Zilvra": (10, 10)})

    def view() -> str:
        return other_client.get("/joueur/combat/vue", headers=HTMX).text

    _board_token(db, fight, (16, 10))
    alone = view()
    assert "data-side=" in alone and "turned" not in alone
    lurker = _board_token(db, fight, (8, 10), hidden=True)
    assert view() == alone  # the whole partial, its poll key included
    movement.dm_move(db, lurker, 9, 10)
    db.commit()
    assert view() == alone
    assert _side(db, fight, "Zilvra") == "right"  # the DM's board says the same
    assert movement.sides_of(fight)[lurker.id] == "right"  # it watches her, for the DM only
    key = re.search(r"vue\?vue=(\w+)", alone)
    assert key is not None
    poll = f"/joueur/combat/vue?vue={key.group(1)}"
    assert other_client.get(poll, headers=HTMX).status_code == 204
    enemies.set_hidden(lurker, False)
    db.commit()
    assert _side(db, fight, "Zilvra") == "left"
    shown = other_client.get(poll, headers=HTMX)
    assert shown.status_code == 200
    assert re.search(r'data-self [^>]*data-side="left"', shown.text)


def test_a_side_that_changes_reaches_both_polls(
    client: TestClient, other_client: TestClient, db: Session, fight: Battle
) -> None:
    """A foe far away moves: only a side near the player differs."""
    login(client, "maitre")
    login(other_client, "alice")
    place(db, fight, {"Zilvra": (0, 0)})
    foe = _board_token(db, fight, (COLS - 1, ROWS - 1))
    ally = _board_token(db, fight, (2, 0), enemy=False)
    phone = other_client.get("/joueur/combat/vue", headers=HTMX).text
    board = client.get("/mj/combat").text
    phone_poll = re.search(r'hx-get="(/joueur/combat/vue[^"]+)"', phone).group(1)
    board_poll = re.search(r'hx-get="(/mj/combat/\d+/etat[^"]+)"', board).group(1)
    assert other_client.get(phone_poll, headers=HTMX).status_code == 204
    assert client.get(board_poll, headers=HTMX).status_code == 204
    movement.dm_move(db, foe, 1, ROWS - 1)
    db.commit()
    assert movement.sides_of(fight)[ally.id] == "left"
    assert other_client.get(phone_poll, headers=HTMX).status_code == 200
    assert client.get(board_poll, headers=HTMX).status_code == 200


def test_both_boards_show_the_same_side_and_undo_restores_it(
    client: TestClient, other_client: TestClient, db: Session, fight: Battle
) -> None:
    login(client, "maitre")
    login(other_client, "alice")
    place(db, fight, {"Zilvra": (10, 10), "Troll": (9, 14)})
    zilvra = _token(db, fight, "Zilvra")

    def sides() -> set[str]:
        board = client.get(f"/mj/combat/{fight.id}").text
        phone = other_client.get("/joueur/combat").text
        assert "data-facing" not in board + phone
        own = rf'data-battle-token="{zilvra.id}"[^>]* data-side="(\w+)"'
        state = rf'data-token-state="{zilvra.id}"[^>]* data-side="(\w+)"'
        found = [re.findall(own, board), re.findall(own, phone), re.findall(state, board)]
        assert all(len(each) == 1 for each in found)
        return {each[0] for each in found}

    assert sides() == {"left"}
    phone = Phone(other_client).open()
    assert phone.step(-2, 0) == "" and sides() == {"right"}  # past the troll
    assert phone.step(0, 1) == "" and sides() == {"right"}
    assert phone.post("deplacement/annuler") == "" and sides() == {"right"}
    assert phone.post("deplacement/annuler") == "" and sides() == {"left"}


def test_dm_undoes_a_player_leg(db: Session, fight: Battle) -> None:
    place(db, fight, {"Zilvra": (10, 10), "Troll": (9, 10)})
    zilvra = tokens(db, fight)["Zilvra"]
    zilvra.trail = [{"c": 9, "r": 10, "f": None, "ft": 5, "by": "p"}]
    db.commit()
    movement.dm_undo(db, zilvra)  # an occupied square never stops the DM
    db.commit()
    assert _cell(db, fight, "Zilvra") == (9, 10)


def test_sync_poll_and_selection(
    db: Session, fight: Battle, dm: TestClient, other_client: TestClient
) -> None:
    place(db, fight, {"Zilvra": (10, 10)})
    zilvra, troll = (tokens(db, fight)[label] for label in ("Zilvra", "Troll"))
    base = f"/mj/combat/{fight.id}"
    page = dm.get(base).text
    url = re.search(r'hx-get="(/mj/combat/\d+/etat\?vue=[^"]+)"', page).group(1)
    assert dm.get(url, headers=HTMX).status_code == 204
    assert 'data-selected-token=""' in page and "battle-move-controls" not in page
    assert 'id="battle-adder"' in page  # nothing selected: the panel is the picker
    assert bare_numbers(page) == []
    login(other_client, "alice")
    assert Phone(other_client).open().step(2, 0) == ""
    answer = dm.get(url, headers=HTMX)
    assert answer.status_code == 200
    states = dict(re.findall(r'<span data-token-state="(\d+)"([^>]*)>', answer.text))
    assert set(states) == {str(token.id) for token in fight.tokens}
    own = states[str(zilvra.id)]
    assert 'data-col="12" data-row="10" data-side="right"' in own and 'data-move-left="6"' in own
    assert "data-col" not in states[str(troll.id)]
    assert "data-move-left" not in states[str(troll.id)]  # no known Speed, no range

    picked = dm.get(f"{base}?pion={zilvra.id}").text
    assert f'data-selected-token="{zilvra.id}"' in picked and "battle-move-controls" in picked
    assert re.search(rf'id="battle-token-{zilvra.id}"[^>]* aria-pressed="true"', picked)
    for unknown in ("999999", "x", "²", ""):
        assert 'data-selected-token=""' in dm.get(f"{base}?pion={unknown}").text
    panel = dm.get(f"{base}/pions/{zilvra.id}/fiche").text
    assert '<aside id="battle-panel"' in panel and "Set Speed" in panel
    assert "from the sheet" in panel


def test_the_sync_carries_a_defeated_token_as_off_the_map(
    db: Session, fight: Battle, dm: TestClient
) -> None:
    """The board reloads when the sync and the grid disagree: both must use the same rule."""
    place(db, fight, {"Troll": (4, 4)})
    troll = tokens(db, fight)["Troll"]
    troll.defeated = True
    db.commit()
    page = dm.get(f"/mj/combat/{fight.id}").text
    assert f'id="battle-token-{troll.id}"' not in page
    state = re.search(rf'<span data-token-state="{troll.id}"[^>]*>', page).group(0)
    assert "data-defeated" in state and "data-col" not in state
    url = f"/mj/combat/{fight.id}/pions/{troll.id}"
    assert _post(dm, url, col="1", row="1").status_code == 404


def test_finished_battle_has_no_timer_nor_round_controls(fight: Battle, dm: TestClient) -> None:
    _post(dm, f"/mj/combat/{fight.id}/terminer")
    page = dm.get(f"/mj/combat/{fight.id}").text
    assert "every 3s" not in page and "Start Rounds" not in page and "Free Move" not in page


def test_dm_movement_guards(
    db: Session,
    fight: Battle,
    battle_map: BattleMap,
    dm: TestClient,
    other_client: TestClient,
) -> None:
    other = create_battle(db, battle_map, "Other", [("noir", "Stranger")])
    mine, foreign = tokens(db, fight)["Troll"].id, tokens(db, other)["Stranger"].id
    base = f"/mj/combat/{fight.id}"
    gets = [f"{base}/etat", f"{base}/pions/{mine}/fiche", f"{base}/pions/{mine}/mouvement"]
    posts = [
        (f"{base}/pions/{mine}/mouvement", {"action": "rendre"}, 200),
        (f"{base}/tour", {"action": "suivant"}, 303),
        (f"{base}/pause", {"valeur": "0"}, 303),
    ]
    for url in gets:
        assert dm.get(url).status_code == 200
        assert other_client.get(url, follow_redirects=False).status_code == 303
    for url, data, expected in posts:
        assert _post(dm, url, **data).status_code == expected
        assert dm.post(url, data=data).status_code == 403
    for path in ("fiche", "mouvement"):
        assert dm.get(f"{base}/pions/{foreign}/{path}").status_code == 404
    assert _post(dm, f"{base}/pions/{foreign}/mouvement", action="rendre").status_code == 404
    assert _post(dm, f"{base}/pions/{foreign}", col="1", row="1").status_code == 404
    assert f'data-selected-token="{foreign}"' not in dm.get(f"{base}?pion={foreign}").text
    login(other_client, "alice")
    for url in gets:
        assert other_client.get(url).status_code == 404
    for url, data, _ in posts:
        assert post_form(other_client, url, data, "/joueur").status_code == 404


def test_a_move_decides_on_the_current_rows(db: Session, fight: Battle) -> None:
    """A session that read the battle earlier sees the other writer's result under the lock."""
    place(db, fight, {"Zilvra": (10, 10)})
    move: dict[str, Any] = {"col": 11, "row": 10, "vision": "", "from_col": 10, "from_row": 10}
    sight = player_sight(fight, _token(db, fight, "Zilvra"))
    assert sight is not None
    move["vision"] = sight.key
    with get_session_factory()() as late:
        player = late.query(User).filter(User.login == "alice").one()
        seen = active_battle(late)
        assert all(token.col is None for token in seen.tokens if token.label == "Troll")
        place(db, fight, {"Troll": (11, 10)})
        with pytest.raises(MoveError) as refused:
            movement.player_move(late, player, **move, double=False)
        assert refused.value.code == "occupied"
        late.rollback()
        seen = active_battle(late)
        assert seen.moves_paused is False
        db.expire_all()
        fight.moves_paused = True
        db.commit()
        with pytest.raises(MoveError) as refused:
            movement.player_move(late, player, **move, double=False)
        assert refused.value.code == "paused"
        late.rollback()


def test_a_move_paints_its_picture_before_it_answers(
    db: Session, fight: Battle, phone: Phone, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page waits for the picture of the new place (battle-stage.js): the answer to a move,
    an undo or a Dash has made it already, and a picture that fails never fails the move."""
    from app.routes import battles as routes

    made: list[str] = []
    paint = routes.sight_picture.player_picture

    def record(battle: Battle, sight: object) -> bytes:
        made.append(sight.key)  # type: ignore[attr-defined]
        return paint(battle, sight)  # type: ignore[arg-type]

    monkeypatch.setattr(routes.sight_picture, "player_picture", record)
    assert phone.step(1, 0) == ""
    assert made == [phone.data("vision")] and _cell(db, fight, "Zilvra") == (11, 10)
    assert phone.post("deplacement/annuler") == "" and len(made) == 2
    _round(db, fight)
    assert phone.post("foncer") == "" and len(made) == 3
    # a refusal answers the fresh map too
    assert phone.post("deplacement", **phone.view(), col="-1", row="0") != "" and len(made) == 4
    # the poll does not paint: the picture's own request does
    phone.client.get("/joueur/combat/vue")
    assert len(made) == 4

    def broken(battle: Battle, sight: object) -> bytes:
        raise OSError("no room left")

    monkeypatch.setattr(routes.sight_picture, "player_picture", broken)
    assert phone.step(1, 0) == "" and _cell(db, fight, "Zilvra") == (11, 10)
    assert 'data-self-col="11"' in phone.html
