"""Monster Manual: parser of the printed text, import, DM pages, encounters and instance state.

Every stat block here is INVENTED (made-up names and numbers in the 2024 format): the Monster
Manual text never enters git.
"""

import copy
import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import Battle, BattleMap, BattleToken, Encounter, Monster, MonsterInstance, Role
from app.routes.play import get_rng
from app.services import monster_rules as rules
from app.services import monsters
from tests.factories import bare_numbers, csrf_token, login, make_user


def _abilities(**scores: tuple[int, int, int]) -> dict[str, dict[str, int]]:
    base = {key: (10, 0, 0) for key in rules.ABILITY_KEYS}
    base.update(scores)
    return {key: {"score": s, "mod": m, "save": v} for key, (s, m, v) in base.items()}


def _monster(key: str, name: str, **fields: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "key": key,
        "name": name,
        "page": 900,
        "entry": name,
        "habitat": "Swamp",
        "treasure": "Any",
        "description": "",
        "size": "Large",
        "creature_type": "Monstrosity",
        "alignment": "Unaligned",
        "ac": 14,
        "initiative_bonus": 2,
        "initiative_score": 12,
        "hp": 45,
        "hit_dice": "6d10 + 12",
        "speed": "30 ft., Swim 40 ft.",
        "abilities": _abilities(str=(18, 4, 4), dex=(14, 2, 2), con=(15, 2, 4)),
        "skills": "Perception +4, Stealth +6",
        "vulnerabilities": "",
        "resistances": "",
        "immunities": "Poison; Poisoned",
        "gear": "",
        "senses": "Darkvision 60 ft.; Passive Perception 14",
        "languages": "",
        "cr": "3",
        "xp": 700,
        "pb": 2,
        "traits": [],
        "actions": [],
        "bonus_actions": [],
        "reactions": [],
        "legendary_intro": "",
        "legendary_actions": [],
        "unreadable": [],
    }
    data.update(fields)
    return data


LURKER = _monster(
    "murkfen-lurker",
    "Murkfen Lurker",
    description="A paragraph that must not be imported.",
    actions=[
        {"name": "Multiattack", "text": "The lurker makes two Barbed Tail attacks."},
        {
            "name": "Barbed Tail",
            "text": "Melee Attack Roll: +6, reach 10 ft. Hit: 9 (1d10 + 4) Piercing damage "
            "plus 4 (1d8) Poison damage.",
        },
        {
            "name": "Bog Spray (Recharge 5–6)",
            "text": "Constitution Saving Throw: DC 13, each creature in a 15-foot Cone. "
            "Failure: 14 (4d6) Acid damage. Success: Half damage.",
        },
    ],
    bonus_actions=[{"name": "Sink (2/Day)", "text": "The lurker sinks out of sight."}],
    reactions=[
        {
            "name": "Slither Away (Recharge after a Short or Long Rest)",
            "text": "Trigger: A creature hits the lurker. Response: The lurker moves 10 feet.",
        }
    ],
)

SOVEREIGN = _monster(
    "glimmerwing-sovereign",
    "Glimmerwing Sovereign",
    size="Huge",
    creature_type="Dragon (Chromatic)",
    alignment="Chaotic Neutral",
    habitat="Mountain, Planar (Feywild)",
    hp=200,
    hit_dice="16d12 + 96",
    cr="15",
    xp=13000,
    xp_lair=15000,
    pb=5,
    traits=[
        {
            "name": "Legendary Resistance (3/Day, or 4/Day in Lair)",
            "text": "If the sovereign fails a saving throw, it can choose to succeed instead.",
        }
    ],
    actions=[
        {
            "name": "Prism Claw",
            "text": "Melee Attack Roll: +12, reach 10 ft. Hit: 16 (2d8 + 7) Slashing damage.",
        },
        {
            "name": "Spellcasting",
            "text": "The sovereign casts one of the following spells, using Charisma as the "
            "spellcasting ability (spell save DC 18, +10 to hit with spell attacks):\n"
            "At Will: Light, Message\n"
            "2/Day Each: Fog Cloud, Hold Person (level 3 version)\n"
            "1/Day: Prismatic Spray",
        },
    ],
    legendary_intro="Legendary Action Uses: 3 (4 in Lair). Immediately after another "
    "creature's turn, the sovereign can expend a use to take one of the following actions. "
    "The sovereign regains all expended uses at the start of each of its turns.",
    legendary_actions=[
        {"name": "Dazzle", "text": "Wisdom Saving Throw: DC 18, one creature within 60 feet."},
        {"name": "Wing Gust", "text": "The sovereign moves up to half its Speed."},
    ],
)

MITES = _monster(
    "swarm-of-pebble-mites",
    "Swarm of Pebble Mites",
    size="Medium",
    creature_type="Swarm of Tiny Beasts",
    habitat="Hill, Planar (Elemental Plane of Earth)",
    hp=9,
    hit_dice="2d8",
    cr="1/8",
    xp=25,
    actions=[
        {
            "name": "Nibble",
            "text": "Melee Attack Roll: +3, reach 5 ft. Hit: 1 Piercing damage, or 3 (1d6) "
            "Piercing damage if the swarm has more than half its Hit Points.",
        }
    ],
)


def _batch(tmp_path: Path, name: str, *items: dict[str, Any]) -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps({"batch": name, "monsters": [copy.deepcopy(item) for item in items]}),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def library(db: Session, tmp_path: Path) -> dict[str, Monster]:
    monsters.import_monsters(db, [_batch(tmp_path, "b01.json", LURKER, SOVEREIGN, MITES)])
    return {monster.key: monster for monster in db.scalars(select(Monster))}


class FixedRng(random.Random):
    def __init__(self, values: list[int]) -> None:
        super().__init__(0)
        self.values = values

    def randint(self, a: int, b: int) -> int:
        value = self.values.pop(0)
        assert a <= value <= b
        return value


@pytest.fixture
def rolls(app: FastAPI) -> Iterator[list[int]]:
    values: list[int] = []
    app.dependency_overrides[get_rng] = lambda: FixedRng(values)
    yield values
    app.dependency_overrides.pop(get_rng, None)


# Parser -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "base", "kind", "uses", "lair", "low"),
    [
        ("Sink (2/Day)", "Sink", "day", 2, None, None),
        (
            "Legendary Resistance (3/Day, or 4/Day in Lair)",
            "Legendary Resistance",
            "day",
            3,
            4,
            None,
        ),
        ("Bog Spray (Recharge 5-6)", "Bog Spray", "recharge", 1, None, 5),
        ("Bog Spray (Recharge 5–6)", "Bog Spray", "recharge", 1, None, 5),
        ("Bog Spray (Recharge 4—6)", "Bog Spray", "recharge", 1, None, 4),
        ("Thunder Hoof (Recharge 6)", "Thunder Hoof", "recharge", 1, None, 6),
        (
            "Slither Away (Recharge after a Short or Long Rest)",
            "Slither Away",
            "rest",
            1,
            None,
            None,
        ),
    ],
)
def test_limits_in_entry_names(
    name: str, base: str, kind: str, uses: int, lair: int | None, low: int | None
) -> None:
    parsed = rules.parse_name(name)
    assert parsed.base == base
    assert parsed.limit is not None
    assert (parsed.limit.kind, parsed.limit.uses, parsed.limit.lair_uses) == (kind, uses, lair)
    assert parsed.limit.recharge_min == low
    assert parsed.printed == name


def test_other_parentheses_are_notes() -> None:
    form = rules.parse_name("Gore (Boar or Hybrid Form Only)")
    assert (form.base, form.limit, form.notes) == ("Gore", None, ("Boar or Hybrid Form Only",))
    both = rules.parse_name("Soul Drain (1/Day; Requires Soul Gem)")
    assert both.base == "Soul Drain"
    assert both.limit is not None and both.limit.uses == 1
    assert both.notes == ("Requires Soul Gem",)
    assert rules.parse_name("Multiattack").limit is None


def test_attack_rolls_damage_and_saves() -> None:
    text = (
        "Melee or Ranged Attack Roll: +5, reach 5 ft. or range 120 ft. Hit: 7 (1d8 + 3) "
        "Bludgeoning damage plus 11 (2d10) Lightning damage."
    )
    assert rules.parse_attacks(text) == [rules.Attack("Melee or Ranged", 5)]
    damage = rules.parse_damage(text)
    assert [(d.average, d.expression, d.type) for d in damage] == [
        (7, "1d8+3", "Bludgeoning"),
        (11, "2d10", "Lightning"),
    ]
    assert rules.parse_attacks("Ranged Attack Roll: −2, range 30 ft.")[0].bonus == -2
    minus = rules.parse_damage("Hit: 3 (1d6 – 1) Slashing damage.")
    assert minus[0].expression == "1d6-1"
    flat = rules.parse_damage("Hit: 1 Piercing damage, or 3 (1d6) Piercing damage.")
    assert [(d.average, d.expression) for d in flat] == [(1, ""), (3, "1d6")]
    saves = rules.parse_saves(
        "Wisdom Saving Throw: DC 16, one creature. Failure: it must succeed on a DC 12 "
        "Constitution saving throw. Strength or Dexterity Saving Throw: DC 14, each creature."
    )
    assert [(s.abilities, s.dc) for s in saves] == [
        (("Wisdom",), 16),
        (("Constitution",), 12),
        (("Strength", "Dexterity"), 14),
    ]
    assert saves[2].short == "STR or DEX DC 14"


def test_spellcasting_lines() -> None:
    text = (
        "The mite queen casts one of the following spells (spell save DC 13, +5 to hit with "
        "spell attacks):\nAt Will: Mage Hand, Shapechange (Beast form only, no Concentration)\n"
        "2/Day Each: Fog Cloud, Hold Person (level 3 version)\n1/Day: Fireball\n"
        "1/Day Each (Sage Only): Sunburst"
    )
    caster = rules.parse_spellcasting(text)
    assert caster is not None
    assert (caster.save_dc, caster.attack_bonus) == (13, 5)
    at_will, twice, once, sage = caster.groups
    assert at_will.at_will
    assert [spell.printed for spell in at_will.spells] == [
        "Mage Hand",
        "Shapechange (Beast form only, no Concentration)",
    ]
    assert twice.per_day == 2
    assert [spell.base for spell in twice.spells] == ["Fog Cloud", "Hold Person"]
    assert (once.per_day, once.spells[0].base) == (1, "Fireball")
    assert (sage.per_day, sage.note) == (1, "Sage Only")
    no_list = rules.parse_spellcasting("It casts Fireball (spell save DC 21).")
    assert no_list is not None and no_list.groups == () and no_list.save_dc == 21
    assert rules.parse_spellcasting("The lurker sinks.") is None


def test_legendary_action_uses() -> None:
    lair = rules.parse_legendary("Legendary Action Uses: 3 (4 in Lair). Immediately after...")
    assert lair == rules.Legendary(3, 4)
    assert lair.total(in_lair=True) == 4
    assert rules.parse_legendary("Legendary Action Uses: 2. Immediately...") == rules.Legendary(
        2, None
    )
    assert rules.parse_legendary("") is None


def test_segments_turn_rolls_into_buttons_and_keep_the_text() -> None:
    text = "Melee Attack Roll: +6, reach 10 ft. Hit: 9 (1d10 + 4) Piercing damage (roll 1d4)."
    pieces = rules.segments(text)
    assert "".join(piece.text for piece in pieces) == text
    rolls = [(piece.text, piece.roll, piece.kind) for piece in pieces if piece.roll]
    assert rolls == [
        ("+6", "+6", "attack"),
        ("9 (1d10 + 4)", "1d10+4", "damage"),
        ("1d4", "1d4", "damage"),
    ]
    spell = rules.segments("spell save DC 18, +10 to hit with spell attacks")
    assert [piece.roll for piece in spell if piece.roll] == ["+10"]


def test_types_habitats_and_challenge() -> None:
    assert rules.creature_types("Fiend (Demon)") == ["Fiend"]
    assert rules.creature_types("Swarm of Tiny Monstrosities") == ["Monstrosity"]
    assert rules.creature_types("Swarm of Medium Fiends (Devil)") == ["Fiend"]
    assert rules.creature_types("Celestial or Fiend (Titan)") == ["Celestial", "Fiend"]
    assert rules.habitats("Planar (Abyss, Limbo), Underdark") == ["Planar", "Underdark"]
    assert rules.habitats("Planar (Lower Planes) Underdark") == ["Planar", "Underdark"]
    assert rules.habitats("") == []
    assert rules.cr_value("1/8") == 0.125
    assert rules.cr_value("17") == 17
    with pytest.raises(ValueError, match="Challenge Rating"):
        rules.cr_value("CR 3")


def test_pools_of_a_stat_block() -> None:
    pools = {pool.key: pool for pool in rules.pools_of(SOVEREIGN)}
    assert set(pools) == {
        "traits.legendary-resistance",
        "actions.spellcasting.fog-cloud",
        "actions.spellcasting.hold-person",
        "actions.spellcasting.prismatic-spray",
        "legendary",
    }
    assert pools["traits.legendary-resistance"].total(in_lair=True) == 4
    assert pools["actions.spellcasting.hold-person"].uses == 2
    assert (pools["legendary"].uses, pools["legendary"].lair_uses) == (3, 4)
    lurker = {pool.key: pool.kind for pool in rules.pools_of(LURKER)}
    assert lurker == {
        "actions.bog-spray": "recharge",
        "bonus_actions.sink": "day",
        "reactions.slither-away": "rest",
    }


# Import -------------------------------------------------------------------------------------


def test_import_is_idempotent_by_key(db: Session, tmp_path: Path) -> None:
    path = _batch(tmp_path, "b01.json", LURKER, MITES)
    first = monsters.import_monsters(db, [path])
    assert [line.status for line in first] == ["created", "created"]
    lurker = db.scalars(select(Monster).where(Monster.key == "murkfen-lurker")).one()
    assert "description" not in lurker.data
    assert (lurker.cr_value, lurker.creature_types, lurker.habitats) == (
        3.0,
        ["Monstrosity"],
        ["Swamp"],
    )
    assert lurker.source == "b01.json"
    again = monsters.import_monsters(db, [path])
    assert [line.status for line in again] == ["unchanged", "unchanged"]
    changed = _batch(tmp_path, "b01.json", {**LURKER, "hp": 52}, MITES)
    third = monsters.import_monsters(db, [changed])
    assert [line.status for line in third] == ["updated", "unchanged"]
    db.expire_all()
    assert db.scalars(select(Monster).where(Monster.key == "murkfen-lurker")).one().hit_points == 52
    assert db.query(Monster).count() == 2


def test_import_dry_run_and_failures(db: Session, tmp_path: Path) -> None:
    good = _batch(tmp_path, "b01.json", LURKER)
    dry = monsters.import_monsters(db, [good], dry_run=True)
    assert [line.status for line in dry] == ["created"]
    assert db.query(Monster).count() == 0
    bad = {**MITES, "cr": "a lot"}
    broken = tmp_path / "b02.json"
    broken.write_text("{not json", encoding="utf-8")
    lines = monsters.import_monsters(
        db, [good, _batch(tmp_path, "b03.json", bad, LURKER, SOVEREIGN), broken]
    )
    assert [line.status for line in lines] == ["created", "failed", "failed", "created", "failed"]
    assert "already in b01.json" in lines[2].detail
    assert {monster.key for monster in db.scalars(select(Monster))} == {
        "murkfen-lurker",
        "glimmerwing-sovereign",
    }


def test_cli_import_monsters(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "batches"
    folder.mkdir()
    _batch(folder, "b01.json", LURKER, SOVEREIGN)
    assert cli_main(["import-monsters", str(folder), "--dry-run"]) == 0
    assert "Dry run: nothing was written" in capsys.readouterr().out
    assert db.query(Monster).count() == 0
    assert cli_main(["import-monsters", str(folder)]) == 0
    assert "Summary: 2 created" in capsys.readouterr().out
    (folder / "b02.json").write_text("[]", encoding="utf-8")
    assert cli_main(["import-monsters", str(folder)]) == 1


# Pages and access ---------------------------------------------------------------------------


def _dm(db: Session, client: TestClient) -> str:
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    return csrf_token(client, "/mj/rencontres")


def test_dm_browse_and_stat_block(db: Session, client: TestClient, library: dict) -> None:
    _dm(db, client)
    page = client.get("/mj/monstres")
    assert page.status_code == 200
    assert "Murkfen Lurker" in page.text and "Glimmerwing Sovereign" in page.text
    assert 'href="/mj/monstres"' in page.text  # nav link
    by_type = client.get("/mj/monstres?type=Beast")
    assert "Swarm of Pebble Mites" in by_type.text and "Murkfen Lurker" not in by_type.text
    by_cr = client.get("/mj/monstres?cr_min=1/2&cr_max=5&tri=cr")
    assert "Murkfen Lurker" in by_cr.text
    assert "Glimmerwing Sovereign" not in by_cr.text and "Pebble Mites" not in by_cr.text
    by_habitat = client.get("/mj/monstres?habitat=Planar&q=glimmer")
    assert "Glimmerwing Sovereign" in by_habitat.text and "Pebble Mites" not in by_habitat.text
    sheet = client.get("/mj/monstres/glimmerwing-sovereign")
    assert sheet.status_code == 200
    html = sheet.text
    assert 'data-roll="+12" data-roll-kind="attack"' in html
    assert 'data-roll-damage="2d8+7"' in html
    assert 'data-roll="2d8+7" data-roll-kind="damage"' in html
    assert 'data-roll="+2" data-roll-kind="initiative"' in html
    assert 'data-roll-kind="save"' in html and 'data-roll-kind="check"' in html
    assert 'data-roll="16d12+96"' in html
    assert "XP 13,000, or 15,000 in lair; PB +5" in html
    assert "must not be imported" not in client.get("/mj/monstres/murkfen-lurker").text
    assert bare_numbers(html) == []
    assert client.get("/mj/monstres/no-such-thing").status_code == 404


def test_players_and_visitors_never_reach_monster_pages(
    db: Session, client: TestClient, library: dict
) -> None:
    encounter = monsters.create_encounter(db, "Bog Ambush")
    instance = monsters.add_monsters(db, encounter, library["murkfen-lurker"], 1)[0]
    db.commit()
    base = f"/mj/rencontres/{encounter.id}"
    creature = f"{base}/creatures/{instance.id}"
    gets = ["/mj/monstres", "/mj/monstres/murkfen-lurker", "/mj/rencontres", base]
    posts = [
        "/mj/monstres/murkfen-lurker/rencontre",
        "/mj/rencontres",
        f"{base}/renommer",
        f"{base}/supprimer",
        f"{base}/monstres",
        f"{creature}/pv",
        f"{creature}/usages/actions.bog-spray/utiliser",
        f"{creature}/usages/actions.bog-spray/recharger",
        f"{creature}/debut-tour",
        f"{creature}/repos-long",
        f"{creature}/retirer",
    ]
    for path in gets:
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/connexion")
    make_user(db, "zilvra")
    login(client, "zilvra")
    token = csrf_token(client, "/joueur/boutique")
    for path in gets:
        assert client.get(path).status_code == 404, path
    data = {"csrf_token": token, "operation": "degats", "amount": "5", "nom": "x", "monstre": "x"}
    for path in posts:
        assert client.post(path, data=data, follow_redirects=False).status_code == 404, path
    db.expire_all()
    assert db.get(MonsterInstance, instance.id).current_hp == 45
    assert db.get(Encounter, encounter.id).name == "Bog Ambush"


def test_encounter_pages_and_management(db: Session, client: TestClient, library: dict) -> None:
    token = _dm(db, client)
    created = client.post(
        "/mj/monstres/murkfen-lurker/rencontre",
        data={"csrf_token": token, "rencontre": "", "nom": "Bog Ambush", "nombre": "3"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    encounter = db.scalars(select(Encounter)).one()
    assert [i.label for i in encounter.instances] == [f"Murkfen Lurker {n}" for n in (1, 2, 3)]
    more = client.post(
        f"/mj/rencontres/{encounter.id}/monstres",
        data={"csrf_token": token, "monstre": "murkfen lurker", "nombre": "2"},
        follow_redirects=False,
    )
    assert more.status_code == 303
    client.post(
        f"/mj/rencontres/{encounter.id}/monstres",
        data={"csrf_token": token, "monstre": "Glimmerwing Sovereign", "nombre": "1"},
    )
    db.expire_all()
    labels = [i.label for i in db.get(Encounter, encounter.id).instances]
    assert labels[3:] == ["Murkfen Lurker 4", "Murkfen Lurker 5", "Glimmerwing Sovereign 1"]
    unknown = client.post(
        f"/mj/rencontres/{encounter.id}/monstres",
        data={"csrf_token": token, "monstre": "Nobody", "nombre": "1"},
    )
    assert "No monster of that name" in unknown.text
    page = client.get(f"/mj/rencontres/{encounter.id}")
    assert page.status_code == 200
    assert "Murkfen Lurker 5" in page.text and "Start of Turn" in page.text
    assert bare_numbers(page.text) == []
    sovereign = db.get(Encounter, encounter.id).instances[-1]
    partial = client.get(
        f"/mj/rencontres/{encounter.id}?creature={sovereign.id}",
        headers={"HX-Request": "true", "HX-Target": "encounter-play"},
    )
    assert partial.text.lstrip().startswith('<div class="mplay" id="encounter-play">')
    assert "Legendary Action Uses: 3 (4 in Lair)" in partial.text
    assert "Prismatic Spray" in partial.text and "In its Lair" in partial.text
    assert client.get("/mj/rencontres").status_code == 200
    client.post(
        f"/mj/rencontres/{encounter.id}/renommer", data={"csrf_token": token, "nom": "Mire"}
    )
    db.expire_all()
    assert db.get(Encounter, encounter.id).name == "Mire"
    client.post(f"/mj/rencontres/{encounter.id}/supprimer", data={"csrf_token": token})
    db.expire_all()
    assert db.query(Encounter).count() == 0
    assert db.query(MonsterInstance).count() == 0
    assert db.query(Monster).count() == 3


# Instance state -----------------------------------------------------------------------------


def _instance(db: Session, library: dict, key: str) -> MonsterInstance:
    encounter = monsters.create_encounter(db, "Test")
    instance = monsters.add_monsters(db, encounter, library[key], 1)[0]
    db.commit()
    return instance


def test_hit_points_and_defeat(db: Session, library: dict) -> None:
    lurker = _instance(db, library, "murkfen-lurker")
    monsters.set_temp_hp(lurker, 5)
    message = monsters.take_damage(lurker, 12)
    assert "5 absorbed" in message
    assert (lurker.current_hp, lurker.temp_hp, lurker.defeated) == (38, 0, False)
    assert "is defeated" in monsters.take_damage(lurker, 99)
    assert (lurker.current_hp, lurker.defeated) == (0, True)
    assert "back in the fight" in monsters.heal(lurker, 10)
    assert (lurker.current_hp, lurker.defeated) == (10, False)
    monsters.heal(lurker, 500)
    assert lurker.current_hp == 45
    with pytest.raises(monsters.MonsterError):
        monsters.take_damage(lurker, 0)


def test_uses_recharge_and_long_rest(db: Session, library: dict) -> None:
    lurker = _instance(db, library, "murkfen-lurker")
    monsters.spend(lurker, "bonus_actions.sink")
    monsters.spend(lurker, "bonus_actions.sink")
    with pytest.raises(monsters.MonsterError, match="no use left"):
        monsters.spend(lurker, "bonus_actions.sink")
    monsters.restore(lurker, "bonus_actions.sink")
    assert lurker.uses["bonus_actions.sink"] == 1
    with pytest.raises(monsters.MonsterError, match="nothing to roll"):
        monsters.roll_recharge(lurker, "actions.bog-spray", FixedRng([6]))
    monsters.spend(lurker, "actions.bog-spray")
    assert "still spent" in monsters.roll_recharge(lurker, "actions.bog-spray", FixedRng([4]))
    assert lurker.uses["actions.bog-spray"] == 1
    assert "recharged" in monsters.roll_recharge(lurker, "actions.bog-spray", FixedRng([5]))
    assert "actions.bog-spray" not in lurker.uses
    monsters.spend(lurker, "reactions.slither-away")
    with pytest.raises(monsters.MonsterError, match="does not recharge on a die"):
        monsters.roll_recharge(lurker, "reactions.slither-away", FixedRng([6]))
    with pytest.raises(monsters.MonsterError, match="no limited uses"):
        monsters.spend(lurker, "actions.multiattack")
    monsters.take_damage(lurker, 30)
    monsters.long_rest(lurker)
    assert (lurker.current_hp, lurker.uses, lurker.defeated) == (45, {}, False)


def test_legendary_lair_and_start_of_turn(db: Session, library: dict) -> None:
    sovereign = _instance(db, library, "glimmerwing-sovereign")
    states = {state.key: state for state in monsters.pool_states(sovereign)}
    assert states["legendary"].total == 3
    for _ in range(3):
        monsters.spend(sovereign, "legendary")
    with pytest.raises(monsters.MonsterError):
        monsters.spend(sovereign, "legendary")
    monsters.set_lair(sovereign, in_lair=True)
    assert monsters.spend(sovereign, "legendary").endswith("0 / 4 left.")
    monsters.spend(sovereign, "actions.spellcasting.prismatic-spray")
    report = monsters.start_turn(sovereign, FixedRng([]))
    assert report.details == ["Legendary Action Uses: all 4 regained."]
    assert "legendary" not in sovereign.uses
    assert sovereign.uses["actions.spellcasting.prismatic-spray"] == 1
    lurker = _instance(db, library, "murkfen-lurker")
    monsters.spend(lurker, "actions.bog-spray")
    turn = monsters.start_turn(lurker, FixedRng([6]))
    assert turn.details == ["Bog Spray (Recharge 5-6): rolled 6, recharged."]


def test_htmx_play_routes(db: Session, client: TestClient, library: dict, rolls: list[int]) -> None:
    token = _dm(db, client)
    lurker = _instance(db, library, "murkfen-lurker")
    base = f"/mj/rencontres/{lurker.encounter_id}/creatures/{lurker.id}"
    headers = {"HX-Request": "true", "HX-Target": "encounter-play"}

    def post(path: str, **data: str) -> Any:
        response = client.post(
            f"{base}/{path}",
            data={"csrf_token": token, "vue": str(lurker.id), **data},
            headers=headers,
        )
        assert response.status_code == 200
        assert 'id="encounter-play"' in response.text
        return json.loads(response.headers["hx-trigger"])["play-message"]

    assert "took 10 damage" in post("pv", operation="degats", amount="10")["text"]
    assert post("usages/actions.bog-spray/utiliser")["kind"] == "success"
    rolls.extend([2])
    assert "rolled 2, still spent" in post("usages/actions.bog-spray/recharger")["text"]
    rolls.extend([5])
    turn = post("debut-tour")
    assert turn["details"] == ["Bog Spray (Recharge 5-6): rolled 5, recharged."]
    refused = post("usages/bonus_actions.sink/rendre")
    assert refused["kind"] == "error"
    assert "saved" in post("notes", valeur="Poisoned")["text"]
    db.expire_all()
    instance = db.get(MonsterInstance, lurker.id)
    assert (instance.current_hp, instance.uses, instance.notes) == (35, {}, "Poisoned")
    assert (
        client.post(
            f"{base}/usages/actions.bog-spray/voler", data={"csrf_token": token}
        ).status_code
        == 404
    )
    assert (
        client.post(f"{base}/pv", data={"csrf_token": token, "operation": "x"}).status_code == 400
    )
    plain = client.post(f"{base}/repos-long", data={"csrf_token": token}, follow_redirects=False)
    assert plain.status_code == 303
    assert plain.headers["location"].endswith(f"?creature={lurker.id}")
    gone = client.post(f"{base}/retirer", data={"csrf_token": token}, headers=headers)
    assert gone.status_code == 200
    assert db.query(MonsterInstance).count() == 0
    other = _instance(db, library, "murkfen-lurker")
    wrong = f"/mj/rencontres/{lurker.encounter_id}/creatures/{other.id}/pv"
    response = client.post(wrong, data={"csrf_token": token, "operation": "degats", "amount": "1"})
    assert response.status_code == 404


def test_defeat_marks_the_linked_battle_token(db: Session, library: dict) -> None:
    battle_map = BattleMap(
        name="Bog", cols=10, rows=10, image=b"", image_type="image/webp", image_sha256="0"
    )
    battle = Battle(name="Bog fight", map=battle_map)
    token = BattleToken(label="Vert 1", color="#2f9e44", col=2, row=3)
    hero = BattleToken(label="Hero", color="#ffffff", col=1, row=1)
    battle.tokens = [token, hero]
    db.add(battle)
    lurker = _instance(db, library, "murkfen-lurker")
    _, tokens = monsters.enemy_tokens(db)
    assert token in tokens
    monsters.link_token(db, lurker, token.id)
    monsters.take_damage(lurker, 99)
    assert (token.defeated, token.col, token.row) == (True, None, None)
    monsters.heal(lurker, 5)
    assert token.defeated is False
    with pytest.raises(monsters.MonsterError):
        monsters.link_token(db, lurker, 99999)
    monsters.link_token(db, lurker, None)
    assert lurker.battle_token is None
