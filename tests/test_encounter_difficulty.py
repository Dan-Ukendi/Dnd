"""Encounter difficulty: the DMG 2024 XP budget of the party and where an encounter stands.

Invented monsters (tests/test_monsters.py) and invented characters only.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Character, CharacterProfile, Monster, Role
from app.services.monsters import difficulty, monsters
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user
from tests.test_monsters import LURKER, MITES, SOVEREIGN, _batch


def _hero(db: Session, name: str, login_name: str, class_level: str) -> Character:
    character = make_character(db, name, make_user(db, login_name))
    db.add(
        CharacterProfile(character_id=character.id, combat={"sheet": {"class_level": class_level}})
    )
    db.commit()
    return character


# Budget -------------------------------------------------------------------------------------


def test_printed_budget_examples() -> None:
    # dmg:2949: 4 characters level 1 low = 200; 5 level 3 moderate = 1,125; 6 level 15 high.
    assert difficulty.budget([1] * 4, "low") == 200
    assert difficulty.budget([3] * 5, "moderate") == 1125
    assert difficulty.budget([15] * 6, "high") == 46800


def test_mixed_levels_sum_each_character() -> None:
    assert difficulty.budget([3, 3, 4], "low") == 150 + 150 + 250
    assert difficulty.budget([], "high") == 0
    with pytest.raises(ValueError):
        difficulty.budget([3], "deadly")


def test_table_has_twenty_levels_in_rising_order() -> None:
    assert sorted(difficulty.XP_BUDGET) == list(range(1, 21))
    for low, moderate, high in difficulty.XP_BUDGET.values():
        assert low < moderate < high


def _members(*levels: int | None) -> list[difficulty.Member]:
    return [difficulty.Member(i, f"Hero {i}", level) for i, level in enumerate(levels, 1)]


def test_standing_and_warnings() -> None:
    members = _members(3, 3, 3)
    low = difficulty.assess(members, [difficulty.Creature("Bog Mite", 25, "1/8", 4)])
    assert [band.xp for band in low.bands] == [450, 675, 1200]
    assert low.standing == "low"
    assert low.total_xp == 100
    assert low.warnings == []
    above = difficulty.assess(members, [difficulty.Creature("Old Tyrant", 13000, "15")])
    assert above.standing == "above"
    assert any("CR 15 is above the party level" in w for w in above.warnings)
    assert any("above the High budget" in w for w in above.warnings)
    many = difficulty.assess(members, [difficulty.Creature("Bog Mite", 25, "1/8", 7)])
    assert any("7 creatures for 3 characters" in w for w in many.warnings)
    zero = difficulty.assess(members, [difficulty.Creature("Dust Puff", 0, "0")])
    assert any("Dust Puff: CR 0" in w for w in zero.warnings)
    blocks = difficulty.assess(
        members, [difficulty.Creature(name, 25, "1/8") for name in ("A", "B", "C", "D")]
    )
    assert any("4 different stat blocks" in w for w in blocks.warnings)


def test_absent_and_unknown_levels_are_not_counted() -> None:
    members = [
        difficulty.Member(1, "Present", 3),
        difficulty.Member(2, "Away", 3, present=False),
        difficulty.Member(3, "Blank", None),
    ]
    readout = difficulty.assess(members, [])
    assert readout.levels == [3]
    assert readout.bands[0].xp == 150
    assert readout.standing_label == "No creature yet"
    assert any("No level found for Blank" in w for w in readout.warnings)


def test_party_reads_level_like_level_up(db: Session) -> None:
    _hero(db, "Wren Ashdown", "wren", "Runekeeper 3 (Circle of Ash)")
    _hero(db, "Odo Fallow", "odo", "Brute 4")
    gone = make_user(db, "gone", active=False)
    make_character(db, "Ghost Rider", gone)
    make_user(db, "maitre", Role.DM)
    members = difficulty.party(db)
    assert [(m.name, m.level) for m in members] == [("Odo Fallow", 4), ("Wren Ashdown", 3)]


# Encounter page -----------------------------------------------------------------------------


@pytest.fixture
def table(db: Session, tmp_path: Path) -> dict[str, int]:
    make_user(db, "maitre", Role.DM)
    wren = _hero(db, "Wren Ashdown", "wren", "Runekeeper 3")
    odo = _hero(db, "Odo Fallow", "odo", "Brute 3")
    monsters.import_monsters(db, [_batch(tmp_path, "b01.json", LURKER, SOVEREIGN, MITES)])
    lurker = db.scalars(select(Monster).where(Monster.key == "murkfen-lurker")).one()
    encounter = monsters.create_encounter(db, "Fen Ambush")
    monsters.add_monsters(db, encounter, lurker, 1)
    db.commit()
    return {"encounter": encounter.id, "wren": wren.id, "odo": odo.id}


def test_encounter_page_shows_the_budget(client: TestClient, table: dict[str, int]) -> None:
    login(client, "maitre")
    page = client.get(f"/mj/rencontres/{table['encounter']}")
    assert page.status_code == 200
    html = page.text
    assert 'id="difficulty"' in html
    # 2 characters level 3: low 300, moderate 450, high 800; the lurker is 700 XP.
    assert "Low budget: 300 XP" in html
    assert "High budget: 800 XP" in html
    assert "Within the High budget · Total: 700 XP" in html
    assert "Party · 2 of 2 characters · level 3" in html
    assert "<details open" not in html
    assert bare_numbers(html) == []


def test_party_form_unticks_a_character(client: TestClient, table: dict[str, int]) -> None:
    login(client, "maitre")
    path = f"/mj/rencontres/{table['encounter']}"
    response = client.post(
        f"{path}/groupe",
        data={"present": [str(table["wren"])], "csrf_token": csrf_token(client, path)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    html = client.get(path).text
    assert "Party · 1 of 2 characters" in html
    assert "Low budget: 150 XP" in html
    assert "Above the High budget" in html


def test_party_route_is_dm_only(
    client: TestClient, other_client: TestClient, table: dict[str, int]
) -> None:
    path = f"/mj/rencontres/{table['encounter']}/groupe"
    assert client.post(path, follow_redirects=False).status_code in (303, 403)
    login(other_client, "wren")
    token = csrf_token(other_client, "/joueur/jets")
    response = other_client.post(path, data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 404
