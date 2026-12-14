"""Monsters on the battle board: the encounter of a battle, types and copy numbers, the panel, the
picker, what players receive, NPC stat blocks. Every stat block is INVENTED."""

import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleMap,
    BattleToken,
    Encounter,
    Monster,
    MonsterInstance,
    Npc,
    NpcRole,
    StatBlock,
)
from app.services.battle import battle_monsters as enemies
from app.services.battle import movement
from app.services.battle.battles import BattleError, create_battle, player_mark, token_mark
from app.services.monsters import monsters
from tests.factories import bare_numbers, csrf_token, login
from tests.test_battles import battle, battle_map, place, post_form, tokens  # noqa: F401
from tests.test_monsters import library, rolls  # noqa: F401 (fixtures)

PANEL = {"HX-Request": "true", "HX-Target": "battle-panel"}
RESULTS = {"HX-Request": "true", "HX-Target": "battle-adder-results"}
SECRETS = ("Murkfen", "Glimmerwing", "Pebble", "msheet", "battle-panel", "battle-roster", "/mj/")


@pytest.fixture
def fight(db: Session, battle: Battle) -> Battle:  # noqa: F811
    """A running battle with two characters and no enemy."""
    for token in [token for token in battle.tokens if token.character_id is None]:
        battle.tokens.remove(token)
    db.commit()
    return battle


@pytest.fixture
def dm(client: TestClient, fight: Battle) -> TestClient:
    login(client, "maitre")
    return client


def _add(db: Session, fight: Battle, monster: Monster, count: int = 1, **kw: str) -> list:
    added = enemies.add_monsters(db, fight, enemies.Creature(monster), count, **kw)
    db.commit()
    return added.tokens


def _post(client: TestClient, url: str, target: dict = PANEL, **data: str):
    return client.post(
        url, data=data, headers={**target, "X-CSRF-Token": csrf_token(client, "/mj/combat")}
    )


def _instance(db: Session, token: BattleToken) -> MonsterInstance:
    found = enemies.instance_of(db, token)
    assert found is not None
    return found


@pytest.fixture
def block(db: Session) -> StatBlock:
    block = StatBlock(
        key="warden",
        name="Reed Warden",
        size="Medium",
        creature_type="Humanoid",
        armor_class=15,
        hit_points=32,
        speed="30 ft., Swim 20 ft.",
        abilities=[14, 12, 13, 10, 16, 9],
        saves="For +4, Sag +5",
        challenge="2",
        actions=[
            {
                "name": "Reed Spear",
                "text": "Melee Attack Roll: +4, reach 5 ft. Hit: 6 (1d8 + 2) Piercing damage.",
            }
        ],
    )
    db.add(block)
    db.flush()
    db.add_all(
        [
            Npc(key="oda", name="Oda Fenn", stat_block_id=block.id),
            NpcRole(key="reed-guard", name="Reed Guard", stat_block_id=block.id),
        ]
    )
    db.commit()
    return block


# --- Service ------------------------------------------------------------------------------------


def test_copies_share_a_type_and_count_on(db: Session, fight: Battle, library: dict) -> None:  # noqa: F811
    lurkers = _add(db, fight, library["murkfen-lurker"], 2)
    mites = _add(db, fight, library["swarm-of-pebble-mites"])
    more = _add(db, fight, library["murkfen-lurker"])
    assert [token_mark(token) for token in [*lurkers, *more]] == ["A1", "A2", "A3"]
    assert token_mark(mites[0]) == "B" and mites[0].number == 1
    assert {player_mark(token) for token in lurkers} == {"A"}
    assert [token.label for token in [*lurkers, *more]] == [
        "Murkfen Lurker 1",
        "Murkfen Lurker 2",
        "Murkfen Lurker 3",
    ]
    assert (lurkers[0].size, mites[0].size) == ("large", "medium")
    assert not any(token.placed for token in fight.tokens)
    assert db.scalars(select(Encounter)).one().id == fight.encounter_id
    assert _instance(db, lurkers[1]).current_hp == 45
    speeds = movement.token_speeds(db, lurkers[0])
    assert movement.move_state(fight, lurkers[0], speeds).speed_ft == 30


def test_a_forced_type_is_shared_and_said(db: Session, fight: Battle, library: dict) -> None:  # noqa: F811
    _add(db, fight, library["murkfen-lurker"], 2)
    added = enemies.add_monsters(
        db, fight, enemies.Creature(library["swarm-of-pebble-mites"]), 1, color_key="noir"
    )
    assert token_mark(added.tokens[0]) == "A3"
    assert added.message == (
        "Added 1 × Swarm of Pebble Mites as type A, shared with Murkfen Lurker."
    )
    for count, key in ((0, ""), (13, ""), (1, "rose")):
        with pytest.raises(BattleError):
            enemies.add_monsters(
                db, fight, enemies.Creature(library["murkfen-lurker"]), count, color_key=key
            )


def test_a_battle_holds_a_limit_and_must_run(db: Session, fight: Battle, library: dict) -> None:  # noqa: F811
    for _ in range(6):
        enemies.add_plain(db, fight, 12)
    with pytest.raises(BattleError):
        enemies.add_plain(db, fight, 1)
    other = create_battle(db, fight.map, "Over", [])
    other.ended_at = other.started_at
    with pytest.raises(BattleError):
        _add(db, other, library["murkfen-lurker"])


def test_printed_sizes() -> None:
    sizes = ["Medium or Small", "Gargantuan", "Tiny", "Huge", "", "Colossal"]
    assert [enemies.size_of(size) for size in sizes] == [
        "medium",
        "gargantuan",
        "tiny",
        "huge",
        "medium",
        "medium",
    ]


def test_prepared_encounters_are_copied(db: Session, fight: Battle, library: dict) -> None:  # noqa: F811
    ambush = monsters.create_encounter(db, "Ambush")
    monsters.add_monsters(db, ambush, library["murkfen-lurker"], 2)
    boss = monsters.add_monsters(db, ambush, library["glimmerwing-sovereign"], 1, "Queen Ith")[0]
    monsters.take_damage(boss, 50)
    boss.in_lair = True
    db.commit()
    added = enemies.add_roster(db, fight, ambush)
    db.commit()
    assert added.message == "Added 3 enemies from Ambush."
    assert [token.label for token in added.tokens] == [
        "Murkfen Lurker 1",
        "Murkfen Lurker 2",
        "Queen Ith",
    ]
    copy = _instance(db, added.tokens[2])
    assert copy.current_hp == 200 and copy.in_lair and boss.current_hp == 150
    assert len(ambush.instances) == 3 and fight.encounter_id != ambush.id
    assert ambush in monsters.prepared_encounters(db)
    assert fight.encounter not in monsters.prepared_encounters(db)
    with pytest.raises(BattleError):
        enemies.add_roster(db, fight, monsters.create_encounter(db, "Empty"))


def test_attach_rename_resize_and_remove(db: Session, fight: Battle, library: dict) -> None:  # noqa: F811
    named, unnamed = (
        enemies.add_plain(db, fight, 1, name="Captain").tokens
        + enemies.add_plain(db, fight, 1).tokens
    )
    place(db, fight, {"Captain": (31, 23)})
    creature = enemies.Creature(library["murkfen-lurker"])
    assert enemies.attach(db, named, creature).label == "Captain"
    assert (named.col, named.row, named.size) == (30, 22, "large")  # kept inside the map
    enemies.attach(db, unnamed, creature)
    assert unnamed.label.startswith("Murkfen Lurker")
    for token in (named, next(token for token in fight.tokens if token.character_id)):
        with pytest.raises(BattleError):
            enemies.attach(db, token, creature)
    enemies.rename(db, named, unnamed.label)
    assert named.label != unnamed.label and named.label == _instance(db, named).label
    enemies.set_size(db, named, "gargantuan")
    assert (named.col, named.row) == (28, 20)
    with pytest.raises(BattleError):
        enemies.set_size(db, named, "colossal")
    with pytest.raises(BattleError):
        enemies.rename(db, named, "  ")
    enemies.remove(db, named)
    db.commit()
    assert db.query(MonsterInstance).count() == 1 and named not in fight.tokens
    enemies.remove_instance(db, _instance(db, unnamed))
    db.commit()
    assert db.query(MonsterInstance).count() == 0
    assert all(token.character_id for token in fight.tokens)


def test_kill_revive_and_reset(db: Session, fight: Battle, library: dict) -> None:  # noqa: F811
    lurker = _add(db, fight, library["murkfen-lurker"])[0]
    plain = enemies.add_plain(db, fight, 1, name="Guard").tokens[0]
    place(db, fight, {"Murkfen Lurker 1": (4, 4), "Guard": (8, 8)})
    instance = _instance(db, lurker)
    monsters.take_damage(instance, 99)
    enemies.kill(db, plain)
    assert all(token.defeated and not token.placed for token in (lurker, plain))
    enemies.revive(db, lurker)
    enemies.revive(db, plain)
    assert (lurker.defeated, plain.defeated, instance.current_hp) == (False, False, 1)
    place(db, fight, {"Zilvra": (3, 3)})
    enemies.reset(db, fight)
    assert instance.current_hp == 45 and not any(token.placed for token in fight.tokens)


def test_a_battle_encounter_is_not_linked_by_hand(
    db: Session,
    fight: Battle,
    library: dict,  # noqa: F811
) -> None:
    lurker = _add(db, fight, library["murkfen-lurker"])[0]
    guard = enemies.add_plain(db, fight, 1, name="Guard").tokens[0]
    with pytest.raises(monsters.MonsterError):
        monsters.link_token(db, _instance(db, lurker), guard.id)
    other = monsters.create_encounter(db, "Prepared")
    stranger = monsters.add_monsters(db, other, library["murkfen-lurker"], 1)[0]
    with pytest.raises(monsters.MonsterError):
        monsters.link_token(db, stranger, lurker.id)  # already plays another one


# --- App stat blocks ----------------------------------------------------------------------------


def test_npcs_and_roles_fight_with_their_stat_block(
    db: Session, fight: Battle, dm: TestClient, block: StatBlock
) -> None:
    base = f"/mj/combat/{fight.id}"
    found = dm.get(f"{base}/ennemis", params={"q": "oda"}, headers=RESULTS).text
    assert "Oda Fenn" in found and 'name="pnj" value="oda"' in found
    _post(dm, f"{base}/ennemis", pnj="oda", nombre="1")
    _post(dm, f"{base}/ennemis", role="reed-guard", nombre="2")
    db.expire_all()
    enemy = tokens(db, fight)
    oda = next(token for label, token in enemy.items() if label.startswith("Oda Fenn"))
    assert sum(label.startswith("Reed Guard") for label in enemy) == 2
    instance = _instance(db, oda)
    assert (instance.monster_id, instance.stat_block_id) == (None, block.id)
    assert (instance.max_hp, oda.size) == (32, "medium")
    panel = dm.get(f"{base}/pions/{oda.id}/fiche", headers=PANEL).text
    assert "Reed Spear" in panel and 'data-roll="+5"' in panel  # « Sag +5 » read as Wisdom
    assert "Swim 6 m" in panel and bare_numbers(panel) == []
    sheet = dm.get(f"/mj/rencontres/{fight.encounter_id}?creature={instance.id}")
    assert sheet.status_code == 200 and "Reed Spear" in sheet.text and "/mj/pnj/oda" in sheet.text
    db.delete(block)
    db.commit()
    assert db.query(MonsterInstance).count() == 0


# --- The board ----------------------------------------------------------------------------------


def test_picker_add_and_panel(
    db: Session,
    fight: Battle,
    dm: TestClient,
    library: dict,  # noqa: F811
    rolls: list[int],  # noqa: F811
) -> None:
    base = f"/mj/combat/{fight.id}"
    page = dm.get(base).text
    assert 'id="battle-adder"' in page and "No enemies yet." in page
    assert "<p" not in dm.get(f"{base}/ennemis?q=m", headers=RESULTS).text  # one letter
    assert "No creature" in dm.get(f"{base}/ennemis?q=zzz", headers=RESULTS).text
    assert 'value="murkfen-lurker"' in dm.get(f"{base}/ennemis?q=murk", headers=RESULTS).text

    added = _post(dm, f"{base}/ennemis", monstre="murkfen-lurker", nombre="2")
    assert "Added 2 × Murkfen Lurker as type A." in added.text
    assert 'id="battle-panel"' in added.text and added.text.count('hx-swap-oob="true"') == 2
    assert added.headers["HX-Trigger-After-Swap"] == "battle-sync"
    assert "HX-Trigger" not in added.headers  # no dice, no dice tray
    assert 'data-mark="A2"' in added.text and "data-mark-long" in added.text
    wrong = _post(dm, f"{base}/ennemis", monstre="nobody", nombre="1")
    assert wrong.status_code == 200 and 'role="alert"' in wrong.text

    place(db, fight, {"Murkfen Lurker 1": (4, 4)})
    token = tokens(db, fight)["Murkfen Lurker 1"]
    instance = _instance(db, token)
    board = dm.get(f"{base}?pion={token.id}").text
    for shown in ("Full sheet", "Barbed Tail", "Set Speed", "Saving Throws", "Swim 12 m", "AC"):
        assert shown in board
    assert "Speed</dt><dd>9 m, Swim 12 m<" in board
    assert bare_numbers(board) == [] and not re.search(r"<details[^>]* open", board)
    assert re.search(rf'id="battle-token-{token.id}"[^>]* data-mark="A1"', board)

    play = f"/mj/rencontres/{instance.encounter_id}/creatures/{instance.id}"
    hurt = _post(dm, f"{play}/pv", amount="30", operation="degats").text
    assert f'data-selected-token="{token.id}"' in hurt and "HP 15 / 45" in hurt
    assert "Bloodied" in hurt and 'hx-swap-oob="delete"' not in hurt
    fallen = _post(dm, f"{play}/pv", amount="30", operation="degats").text
    assert f'<div id="battle-token-{token.id}" hx-swap-oob="delete">' in fallen
    assert "Back in the Fight" in fallen
    back = _post(dm, f"{base}/pions/{token.id}/relever").text
    assert "HP 1 / 45" in back and f'data-battle-token="{token.id}"' in back  # in the strip

    spray = monsters.instance_view(instance).pools[0]
    _post(dm, f"{play}/usages/{spray.key}/utiliser")
    rolls.append(6)
    turn = _post(dm, f"{play}/debut-tour")
    assert "play-message" in turn.headers["HX-Trigger"]  # a recharge was rolled

    gone = _post(dm, f"{base}/pions/{token.id}/retirer").text
    assert 'data-selected-token=""' in gone and "removed from the battle" in gone
    assert dm.get(f"{base}/pions/{token.id}/fiche", headers=PANEL).status_code == 404


def test_start_of_turn_gives_movement_back(
    db: Session,
    fight: Battle,
    dm: TestClient,
    library: dict,  # noqa: F811
) -> None:
    token = _add(db, fight, library["murkfen-lurker"])[0]
    movement.start_rounds(db, fight)
    movement.dm_move(db, token, 4, 4)
    movement.dm_move(db, token, 7, 4)
    db.commit()
    assert movement.spent_ft(token) == 15
    instance = _instance(db, token)
    _post(dm, f"/mj/rencontres/{instance.encounter_id}/creatures/{instance.id}/debut-tour")
    db.expire_all()
    assert movement.spent_ft(token) == 0 and (token.col, token.row) == (7, 4)


def test_board_routes_without_htmx_and_refusals(
    db: Session,
    fight: Battle,
    dm: TestClient,
    library: dict,  # noqa: F811
) -> None:
    base = f"/mj/combat/{fight.id}"
    answer = post_form(dm, f"{base}/ennemis", {"nombre": "2", "nom": "Guard"})
    assert answer.status_code == 303 and answer.headers["location"] == base
    guard = tokens(db, fight)["Guard 1"]
    url = f"{base}/pions/{guard.id}"
    attached = post_form(dm, f"{url}/monstre", {"monstre": "murkfen-lurker"})
    assert attached.headers["location"] == f"{base}?pion={guard.id}"
    assert _post(dm, f"{url}/monstre", monstre="murkfen-lurker").status_code == 404
    assert _post(dm, f"{url}/taille", taille="colossal").status_code == 422
    assert 'data-size="huge"' in (_post(dm, f"{url}/taille", taille="huge") and dm.get(base).text)
    assert "Renamed Sergeant" in _post(dm, f"{url}/renommer", nom="Sergeant").text
    hero = tokens(db, fight)["Zilvra"]
    for action in ("monstre", "renommer", "taille", "retirer", "relever", "tuer"):
        data = {"taille": "large"}
        assert _post(dm, f"{base}/pions/{hero.id}/{action}", **data).status_code == 404
    db.expire_all()
    own = fight.encounter_id
    assert _post(dm, f"{base}/ennemis/rencontre", rencontre=str(own)).status_code == 404
    post_form(dm, f"{base}/terminer", {})
    assert _post(dm, f"{base}/ennemis", nombre="1").status_code == 404
    assert "resume it to add" in dm.get(base).text


def test_encounter_pages_of_a_battle(
    db: Session,
    fight: Battle,
    dm: TestClient,
    library: dict,  # noqa: F811
) -> None:
    token = _add(db, fight, library["murkfen-lurker"])[0]
    page = dm.get(f"/mj/rencontres/{fight.encounter_id}").text
    assert f"Battle: {fight.name}" in page and "Delete the Encounter" not in page
    listing = dm.get("/mj/rencontres").text
    assert "Encounters of battles · 1" in listing
    kept = post_form(dm, f"/mj/rencontres/{fight.encounter_id}/supprimer", {})
    assert kept.status_code == 303 and db.get(Encounter, fight.encounter_id) is not None
    assert f"Battle: {fight.name}" in dm.get("/mj/monstres/murkfen-lurker").text
    data = {"monstre": "Murkfen Lurker", "nombre": "1"}
    post_form(dm, f"/mj/rencontres/{fight.encounter_id}/monstres", data)
    assert "Murkfen Lurker 2" in tokens(db, fight)  # the copy has its token
    instance = _instance(db, token)
    play = f"/mj/rencontres/{instance.encounter_id}/creatures/{instance.id}"
    _post(dm, f"{play}/retirer", {"HX-Request": "true", "HX-Target": "encounter-play"})
    assert "Murkfen Lurker 1" not in tokens(db, fight)


# --- Players ------------------------------------------------------------------------------------


def test_players_only_get_the_letter(
    db: Session,
    fight: Battle,
    client: TestClient,
    library: dict,  # noqa: F811
) -> None:
    token = _add(db, fight, library["murkfen-lurker"], 2)[0]
    place(db, fight, {"Zilvra": (3, 3), "Murkfen Lurker 1": (5, 5), "Murkfen Lurker 2": (8, 8)})
    login(client, "alice")
    first = client.get("/joueur/combat").text
    assert first.count('data-mark="A"') == 2 and 'data-mark="A1"' not in first
    main = first.split("<main", 1)[1]
    assert not [secret for secret in SECRETS if secret in main]
    key = re.search(r"combat/vue\?vue=([0-9a-f]+)", first).group(1)
    # A change of the creature that a player cannot see changes nothing in his poll.
    monsters.take_damage(_instance(db, token), 10)
    enemies.rename(db, token, "Old Fang")
    db.commit()
    assert client.get(f"/joueur/combat/vue?vue={key}").status_code == 204
    base = f"/mj/combat/{fight.id}"
    for url in (f"{base}/ennemis", f"{base}/ennemis?q=murk", f"{base}/pions/{token.id}/fiche"):
        assert client.get(url, headers=PANEL).status_code == 404
    headers = {"X-CSRF-Token": csrf_token(client, "/joueur")}
    paths = ["ennemis", "ennemis/rencontre"]
    paths += [f"pions/{token.id}/{name}" for name in ("monstre", "renommer", "relever", "retirer")]
    for path in paths:
        data = {"rencontre": "1"}
        assert client.post(f"{base}/{path}", data=data, headers=headers).status_code == 404


# --- Migration ----------------------------------------------------------------------------------


def test_migration_numbers_tokens_and_keeps_one_link(db: Session, tmp_path: Path) -> None:
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    db.rollback()
    command.downgrade(config, "0056")
    try:
        for statement in (
            "INSERT INTO battle_maps (id, name, cols, rows, image, image_type, image_sha256)"
            " VALUES (900, 'Bog', 8, 8, '', 'image/png', 'x')",
            "INSERT INTO battles (id, name, map_id) VALUES (900, 'Old', 900)",
            "INSERT INTO battle_tokens (id, battle_id, label, color, position) VALUES"
            " (901, 900, 'A', '#111111', 2), (902, 900, 'B', '#111111', 1),"
            " (903, 900, 'C', '#1864AB', 3)",
            "INSERT INTO encounters (id, name) VALUES (900, 'Old')",
            "INSERT INTO monsters (id, key, name, hit_points, armor_class, cr, cr_value, data)"
            " VALUES (900, 'm', 'M', 5, 10, '1', 1, '{}')",
            "INSERT INTO monster_instances"
            " (id, encounter_id, monster_id, label, max_hp, current_hp, battle_token_id) VALUES"
            " (901, 900, 900, 'M 1', 5, 5, 901), (902, 900, 900, 'M 2', 5, 5, 901)",
        ):
            db.execute(text(statement))
        db.commit()
        command.upgrade(config, "0057")
        numbers = db.execute(text("SELECT id, number FROM battle_tokens ORDER BY id")).all()
        assert [tuple(row) for row in numbers] == [(901, 2), (902, 1), (903, 1)]
        links = db.execute(text("SELECT battle_token_id FROM monster_instances ORDER BY id"))
        assert list(links.scalars()) == [901, None]
        db.rollback()
        command.downgrade(config, "0056")
    finally:
        db.rollback()
        command.upgrade(config, "head")
        db.execute(text("TRUNCATE monsters, encounters, battles, battle_maps CASCADE"))
        db.commit()
    assert db.query(BattleMap).count() == 0
