"""Every page touched by the rules features renders while the rules tables are EMPTY.

Production runs the migrations minutes before the rules imports: until then `rules_spells`,
`rules_classes`, `rules_chunks` and `travel_tables` hold nothing. Invented characters only.
"""

import copy
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Character, Role, RulesClass, RulesSpell
from app.services.characters.dossiers import import_dossier
from app.services.monsters import monsters
from tests.factories import csrf_token, login, make_character, make_user

DOSSIER: dict[str, Any] = {
    "character": "Tamsin Reed",
    "combat": {
        "hit_points": 24,
        "spell_save_dc": 13,
        "resources": [{"name": "Spell Slots (Level 1)", "uses": 3, "recharge": "Long Rest"}],
    },
    "actions": [
        {"type": "action", "name": "Glaive", "category": "Attack", "hit": "+5"},
        {"type": "action", "name": "Glow Mote", "category": "Cantrip"},
        {"type": "action", "name": "Mild Ward", "category": "Level 1 Spell"},
        {
            "type": "bonus",
            "name": "Hum of Focus",
            "category": "Level 1 Spell, Oathbreaker (always prepared)",
            "concentration": True,
        },
        {"type": "action", "name": "Vow of Ash", "category": "Oathbreaker"},
    ],
    "sheet": {"class_level": "Paladin 3 (Oathbreaker)", "species": "Human"},
}


@pytest.fixture
def party(db: Session) -> dict[str, int]:
    assert db.scalar(select(func.count()).select_from(RulesSpell)) == 0
    assert db.scalar(select(func.count()).select_from(RulesClass)) == 0
    make_user(db, "maitre", Role.DM)
    character = make_character(db, DOSSIER["character"], make_user(db, "tamsin"))
    import_dossier(db, copy.deepcopy(DOSSIER))
    encounter = monsters.create_encounter(db, "Empty Road")
    db.commit()
    return {"character": character.id, "encounter": encounter.id}


PLAYER_PAGES = ("/joueur/actions", "/joueur/fiche", "/joueur/sorts", "/joueur/profil")


def test_player_pages_render_with_empty_rules(
    db: Session, client: TestClient, party: dict[str, int]
) -> None:
    login(client, "tamsin")
    for path in PLAYER_PAGES:
        response = client.get(path)
        assert response.status_code == 200, path
        assert "Oath of Vengeance" not in response.text
    # no Level Up is waiting: the flow is absent, not broken
    assert client.get("/joueur/niveau").status_code == 404
    assert client.get("/joueur/combat").status_code in (200, 404)


def test_player_actions_still_cast_with_empty_rules(
    db: Session, client: TestClient, party: dict[str, int]
) -> None:
    login(client, "tamsin")
    character = db.get(Character, party["character"])
    db.refresh(character)
    actions = client.get("/joueur/actions").text
    assert "Mild Ward" in actions
    assert "Hum of Focus" in actions
    token = csrf_token(client, "/joueur/actions")
    response = client.post(
        f"/jeu/{party['character']}/repos-long",
        data={"csrf_token": token},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200


DM_PAGES = (
    "/mj/personnages",
    "/mj/personnages/{character}",
    "/mj/personnages/{character}/sorts",
    "/mj/personnages/{character}/niveau",
    "/mj/regles",
    "/mj/regles?q=fire",
    "/mj/voyages",
    "/mj/voyages/nouveau",
    "/mj/rencontres/{encounter}",
)


def test_dm_pages_render_with_empty_rules(
    db: Session, client: TestClient, party: dict[str, int]
) -> None:
    login(client, "maitre")
    for path in DM_PAGES:
        response = client.get(path.format(**party))
        assert response.status_code == 200, path
        assert "Oath of Vengeance" not in response.text


def test_granting_a_level_with_empty_rules_is_refused_cleanly(
    db: Session, client: TestClient, party: dict[str, int]
) -> None:
    login(client, "maitre")
    page = f"/mj/personnages/{party['character']}/niveau"
    response = client.post(
        f"{page}/accorder", data={"csrf_token": csrf_token(client, page)}, follow_redirects=False
    )
    assert response.status_code == 303
    follow = client.get(page)
    assert follow.status_code == 200
    assert "not in the rules database" in follow.text
    party_page = "/mj/personnages"
    response = client.post(
        "/mj/niveaux/groupe",
        data={"csrf_token": csrf_token(client, party_page)},
        follow_redirects=False,
    )
    assert response.status_code == 303
