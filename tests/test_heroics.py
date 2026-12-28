"""Heroic Inspiration and Concentration (play state 0066): characters on their pages and on the
battle board, monsters on the board. Spells, classes and creatures are INVENTED."""

import copy
import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Battle, BattleToken, Character, CharacterPlayState, MonsterInstance
from app.services.battle import battle_monsters as enemies
from app.services.characters import heroics
from app.services.characters.dossiers import import_dossier
from tests.factories import csrf_token, login
from tests.test_battles import battle, battle_map, place, tokens  # noqa: F401
from tests.test_monsters import library  # noqa: F401 (fixture)

HTMX = {"HX-Request": "true"}
PANEL = {"HX-Request": "true", "HX-Target": "battle-panel"}

DOSSIER: dict[str, Any] = {
    "character": "Zilvra",
    "combat": {
        "armor_class": 14,
        "hit_points": 30,
        "hit_dice": "3d8",
        "constitution_modifier": "+1",
        "resources": [{"name": "Spell Slots (Level 1)", "uses": 3, "recharge": "Long Rest"}],
    },
    "actions": [
        {
            "type": "action",
            "name": "Gloomveil",
            "category": "Level 1 Spell",
            "concentration": True,
            "text": "A veil of dusk.",
        },
        {"type": "action", "name": "Thornward", "category": "Level 1 Spell", "concentration": True},
        {"type": "action", "name": "Spark Lash", "category": "Cantrip", "uses": "At Will"},
        {
            "type": "action",
            "name": "Glimmer Hum",
            "category": "Cantrip",
            "uses": "At Will",
            "concentration": True,
        },
    ],
    "sheet": {"class_level": "Brute 3", "species": "Elf (Dusk Elf)"},
}


@pytest.fixture
def zilvra(db: Session, battle: Battle) -> Character:  # noqa: F811
    return import_dossier(db, copy.deepcopy(DOSSIER), "zilvra.toml")


def _state(db: Session, character: Character) -> CharacterPlayState:
    db.expire_all()
    state = db.get(CharacterPlayState, character.id)
    assert state is not None
    return state


def _post(client: TestClient, url: str, headers: dict = HTMX, page: str = "/joueur", **data: str):
    token = csrf_token(client, page)
    return client.post(
        url, data=data, headers={**headers, "X-CSRF-Token": token}, follow_redirects=False
    )


def _message(response: Any) -> dict:
    return json.loads(response.headers["HX-Trigger"])["play-message"]


def _action_id(character: Character, name: str) -> int:
    return next(action.id for action in character.actions if action.name == name)


def _other(db: Session, name: str) -> Character:
    return db.query(Character).filter(Character.name == name).one()


# --- Rules ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("damage", "dc"),
    [(1, 10), (20, 10), (21, 10), (22, 11), (40, 20), (60, 30), (61, 30), (999, 30)],
)
def test_the_save_dc_is_half_the_damage_between_10_and_30(damage: int, dc: int) -> None:
    assert heroics.save_dc(damage) == dc


# --- Heroic Inspiration ---------------------------------------------------------------------


def test_the_dm_grants_and_the_player_spends_with_undo(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    login(client, "maitre")
    granted = _post(client, f"/jeu/{zilvra.id}/inspiration/accorder", page="/mj")
    assert granted.status_code == 200 and "Has Heroic Inspiration" in granted.text
    assert _state(db, zilvra).heroic_inspiration
    client.cookies.clear()
    login(client, "alice")
    page = client.get("/joueur/actions").text
    assert "vitals__inspiration" in page and heroics.INSPIRATION_RULE in page
    assert "Spend Heroic Inspiration" in page
    assert _post(client, f"/jeu/{zilvra.id}/inspiration/accorder").status_code == 404
    spent = _post(client, f"/jeu/{zilvra.id}/inspiration/depenser")
    message = _message(spent)
    assert message["kind"] == "success" and "reroll" in message["text"]
    assert message["undo"]["url"] == f"/jeu/{zilvra.id}/inspiration/annuler"
    assert 'id="vitals-' in spent.text and "vitals__inspiration" not in spent.text
    assert not _state(db, zilvra).heroic_inspiration
    assert _message(_post(client, f"/jeu/{zilvra.id}/inspiration/depenser"))["kind"] == "error"
    back = _post(client, f"/jeu/{zilvra.id}/inspiration/annuler")
    assert _message(back)["kind"] == "success" and _state(db, zilvra).heroic_inspiration
    assert _message(_post(client, f"/jeu/{zilvra.id}/inspiration/annuler"))["kind"] == "error"


def test_granting_to_a_holder_offers_another_character(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    khaetar = _other(db, "Khaetar Voss")
    heroics.grant(zilvra)
    db.commit()
    login(client, "maitre")
    again = _post(client, f"/jeu/{zilvra.id}/inspiration/accorder", page="/mj")
    assert "already has Heroic Inspiration" in _message(again)["text"]
    assert "Give it to:" in again.text and f'name="pour" value="{khaetar.id}"' in again.text
    given = _post(
        client, f"/jeu/{zilvra.id}/inspiration/accorder", page="/mj", pour=str(khaetar.id)
    )
    assert "Khaetar Voss gains Heroic Inspiration" in _message(given)["text"]
    assert _state(db, khaetar).heroic_inspiration and _state(db, zilvra).heroic_inspiration
    assert heroics.candidates(db, zilvra) == []
    removed = _post(client, f"/jeu/{zilvra.id}/inspiration/retirer", page="/mj")
    assert _message(removed)["kind"] == "success" and not _state(db, zilvra).heroic_inspiration


def test_a_human_gains_it_on_a_long_rest(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    human = copy.deepcopy(DOSSIER)
    human["sheet"]["species"] = "Human"
    import_dossier(db, human, "zilvra.toml")
    login(client, "alice")
    rested = _post(client, f"/jeu/{zilvra.id}/repos-long")
    assert "Heroic Inspiration gained (Resourceful)" in _message(rested)["text"]
    assert _state(db, zilvra).heroic_inspiration
    assert heroics.RESOURCEFUL_RULE in client.get("/joueur/fiche").text


# --- Concentration of a character -----------------------------------------------------------


def test_casting_sets_concentration_and_a_second_spell_replaces_it(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    gloom, thorn = _action_id(zilvra, "Gloomveil"), _action_id(zilvra, "Thornward")
    login(client, "alice")
    cast = _post(client, f"/jeu/{zilvra.id}/sorts/{gloom}", option="slot:sort-1")
    assert "Concentrating on Gloomveil" in _message(cast)["text"]
    state = _state(db, zilvra)
    assert (state.concentration, state.concentration_tile) == ("Gloomveil", str(gloom))
    tile = cast.text.split(f'id="tile-{gloom}"', 1)[1].split("</li>", 1)[0]
    assert "Concentrating" in tile
    record = cast.text.split(f'id="record-{thorn}"', 1)[1].split('id="record-', 1)[0]
    assert "ends your Concentration on Gloomveil" in record
    assert "vitals__conc" in cast.text
    second = _post(client, f"/jeu/{zilvra.id}/sorts/{thorn}", option="slot:sort-1")
    assert "Concentration on Gloomveil ends. Concentrating on Thornward" in _message(second)["text"]
    assert _state(db, zilvra).concentration == "Thornward"
    spark = _post(client, f"/jeu/{zilvra.id}/concentration", action="fin")
    assert "Concentration on Thornward ends" in _message(spark)["text"]
    assert _state(db, zilvra).concentration == ""
    refused = _post(client, f"/jeu/{zilvra.id}/concentration", action="fin")
    assert _message(refused)["kind"] == "error"


def test_a_cantrip_is_concentrated_on_by_hand(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    hum = _action_id(zilvra, "Glimmer Hum")
    login(client, "alice")
    page = client.get("/joueur/actions").text
    assert "Concentrate on Glimmer Hum" in page and "Concentrate on Spark Lash" not in page
    started = _post(
        client,
        f"/jeu/{zilvra.id}/concentration",
        action="commencer",
        sort="Glimmer Hum",
        tuile=str(hum),
    )
    assert _message(started)["kind"] == "success"
    assert _state(db, zilvra).concentration == "Glimmer Hum"


def test_damage_asks_for_the_save_and_zero_hit_points_end_it(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    heroics.start(zilvra, "Gloomveil")
    db.commit()
    login(client, "alice")
    hit = _post(client, f"/jeu/{zilvra.id}/pv", operation="degats", amount="25")
    assert "Constitution Saving Throw, DC 12" in _message(hit)["text"]
    assert "Constitution Saving Throw, DC 12" in hit.text and ">Kept<" in hit.text
    assert _state(db, zilvra).concentration_dc == 12
    kept = _post(client, f"/jeu/{zilvra.id}/concentration", action="garde")
    assert "kept" in _message(kept)["text"]
    state = _state(db, zilvra)
    assert state.concentration == "Gloomveil" and state.concentration_dc is None
    _post(client, f"/jeu/{zilvra.id}/pv", operation="degats", amount="1")
    assert _state(db, zilvra).concentration_dc == 10
    lost = _post(client, f"/jeu/{zilvra.id}/concentration", action="perdue")
    assert "ends (failed save)" in _message(lost)["text"]
    assert _state(db, zilvra).concentration == ""
    heroics.start(zilvra, "Thornward")
    db.commit()
    down = _post(client, f"/jeu/{zilvra.id}/pv", operation="degats", amount="10")
    assert "ends (0 Hit Points)" in _message(down)["text"]
    assert _state(db, zilvra).concentration == ""


def test_the_dm_damage_and_the_long_rest(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    heroics.start(zilvra, "Gloomveil")
    db.commit()
    login(client, "maitre")
    hit = _post(client, f"/jeu/{zilvra.id}/pv", page="/mj", operation="degats", amount="24")
    assert "Concentrating on Gloomveil" in hit.text
    assert "Constitution Saving Throw, DC 12" in hit.text
    rested = _post(client, f"/jeu/{zilvra.id}/repos-long", page="/mj")
    assert "Concentration on Gloomveil ends" in _message(rested)["text"]
    state = _state(db, zilvra)
    assert state.concentration == "" and state.concentration_dc is None


def test_a_reimport_keeps_inspiration_and_concentration(db: Session, zilvra: Character) -> None:
    heroics.grant(zilvra)
    heroics.start(zilvra, "Gloomveil", "12")
    db.commit()
    import_dossier(db, copy.deepcopy(DOSSIER), "zilvra.toml")
    state = _state(db, zilvra)
    assert state.heroic_inspiration and state.concentration == "Gloomveil"


def test_another_player_cannot_touch_them(
    client: TestClient, db: Session, zilvra: Character
) -> None:
    login(client, "bob")
    for path, data in (
        ("inspiration/depenser", {}),
        ("inspiration/annuler", {}),
        ("concentration", {"action": "fin"}),
    ):
        assert _post(client, f"/jeu/{zilvra.id}/{path}", **data).status_code == 404


# --- The battle board -----------------------------------------------------------------------


def test_the_board_panel_of_a_character(
    client: TestClient,
    db: Session,
    battle: Battle,  # noqa: F811
    zilvra: Character,
) -> None:
    token = tokens(db, battle)["Zilvra"]
    base = f"/mj/combat/{battle.id}/pions/{token.id}"
    login(client, "maitre")
    panel = client.get(f"{base}/fiche", headers=PANEL).text
    assert "Grant Heroic Inspiration" in panel and "Not concentrating" in panel
    granted = _post(client, f"{base}/inspiration/accorder", PANEL, page="/mj/combat")
    assert "Has Heroic Inspiration" in granted.text
    again = _post(client, f"{base}/inspiration/accorder", PANEL, page="/mj/combat")
    assert "Give it to:" in again.text and "Khaetar Voss" in again.text
    heroics.start(zilvra, "Gloomveil")
    db.commit()
    board = client.get(f"/mj/combat/{battle.id}").text
    assert 'data-concentrating="Gloomveil"' in board
    ended = _post(client, f"{base}/concentration", PANEL, page="/mj/combat", action="fin")
    assert "Concentration on Gloomveil ends" in ended.text
    enemy = tokens(db, battle)["Troll"]
    enemy_url = f"/mj/combat/{battle.id}/pions/{enemy.id}/inspiration/accorder"
    assert _post(client, enemy_url, PANEL, page="/mj/combat").status_code == 404
    client.cookies.clear()
    login(client, "alice")
    assert _post(client, f"{base}/inspiration/accorder", PANEL).status_code == 404
    assert _post(client, f"{base}/concentration", PANEL, action="fin").status_code == 404


def test_a_monster_concentrates_and_players_never_know(
    client: TestClient,
    db: Session,
    battle: Battle,  # noqa: F811
    zilvra: Character,
    library: dict,  # noqa: F811
) -> None:
    added = enemies.add_monsters(db, battle, enemies.Creature(library["glimmerwing-sovereign"]), 1)
    db.commit()
    token: BattleToken = added.tokens[0]
    place(db, battle, {"Zilvra": (3, 3), token.label: (6, 6)})
    instance = db.query(MonsterInstance).filter_by(battle_token_id=token.id).one()
    play = f"/mj/rencontres/{instance.encounter_id}/creatures/{instance.id}"
    login(client, "maitre")
    panel = client.get(f"/mj/combat/{battle.id}/pions/{token.id}/fiche", headers=PANEL).text
    assert '<option value="Hold Person">' in panel and "<details" in panel
    set_ = _post(client, f"{play}/concentration", PANEL, page="/mj/combat", valeur="Hold Person")
    assert "is concentrating on Hold Person" in set_.text
    sync = client.get(f"/mj/combat/{battle.id}/etat").text
    assert f'data-token-state="{token.id}"' in sync and 'data-concentrating="Hold Person"' in sync
    hit = _post(client, f"{play}/pv", PANEL, page="/mj/combat", operation="degats", amount="40")
    assert "Constitution Saving Throw, DC 20" in hit.text
    assert 'data-roll-kind="save"' in hit.text and ">Kept<" in hit.text
    kept = _post(client, f"{play}/concentration-gardee", PANEL, page="/mj/combat")
    assert "keeps Concentration on Hold Person" in kept.text
    db.expire_all()
    assert db.get(MonsterInstance, instance.id).concentration_dc is None
    client.cookies.clear()
    login(client, "alice")
    for page in (client.get("/joueur/combat").text, client.get("/joueur/combat/vue").text):
        assert "Hold Person" not in page and "data-concentrating" not in page
    assert _post(client, f"{play}/concentration", PANEL, valeur="x").status_code == 404
    client.cookies.clear()
    login(client, "maitre")
    down = _post(client, f"{play}/pv", PANEL, page="/mj/combat", operation="degats", amount="999")
    assert "Concentration on Hold Person ends (0 Hit Points)" in down.text
    db.expire_all()
    assert db.get(MonsterInstance, instance.id).concentration == ""


def test_the_map_poll_brings_the_grant_to_the_player(
    client: TestClient,
    db: Session,
    battle: Battle,  # noqa: F811
    zilvra: Character,
) -> None:
    place(db, battle, {"Zilvra": (3, 3)})
    login(client, "alice")
    page = client.get("/joueur/combat").text
    key = re.search(r"combat/vue\?vue=([0-9a-f]+)", page).group(1)
    assert client.get(f"/joueur/combat/vue?vue={key}").status_code == 204
    heroics.grant(zilvra)
    db.commit()
    answer = client.get(f"/joueur/combat/vue?vue={key}")
    assert answer.status_code == 200
    assert f'id="vitals-{zilvra.id}" hx-swap-oob="true"' in answer.text
    assert "vitals__inspiration" in answer.text
    assert f'id="pl-insp-{zilvra.id}" hx-swap-oob="true"' in answer.text
    new_key = re.search(r"combat/vue\?vue=([0-9a-f]+)", answer.text).group(1)
    assert client.get(f"/joueur/combat/vue?vue={new_key}").status_code == 204
