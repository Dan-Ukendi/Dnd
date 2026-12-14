import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BattleToken, Character, Role, User
from app.security import hash_password
from app.services.battle.battles import GUEST_COLORS, create_battle, import_map
from app.services.characters.charsheet import SheetError, parse_sheet
from tests.factories import PASSWORD, csrf_token, login, make_character, make_user

SOURCE = Path(__file__).resolve().parents[1] / "source" / "media"
FIELDS = [
    ("CharacterName", "Brakka Pied-de-Fer"),
    ("CLASS  LEVEL", "Fighter 2"),
    ("RACE", "Dwarf"),
    ("AC", "18"),
    ("MaxHP", "22"),
    ("Speed", "25 ft. (Walking)"),
    ("Init", "+1"),
    ("Total", "2d10"),
    ("STR", "16"),
    ("STRmod", "+3"),
    ("ST Strength", "+5"),
    ("StrProf", "P"),
    ("CON", "15"),
    ("CONmod", "+2"),
    ("Athletics", "+5"),
    ("AthleticsProf", "P"),
    ("Wpn Name", "Battleaxe"),
    ("Wpn1 AtkBonus", "+5"),
    ("Wpn1 Damage", "1d8+3 Slashing"),
    ("Actions1", "=== BONUS ACTIONS === \nSecond Wind • 2 / Long Rest \n     You regain HP."),
    ("spellHeader0", "=== 1st LEVEL ==="),
    ("spellSlotHeader0", "2 Slots OO"),
    ("spellName0", "Shield [R]"),
    ("spellCastingTime0", "1R"),
    ("spellRange0", "Self"),
]


def sheet_pdf(fields: list[tuple[str, str]] = FIELDS) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    annotations = ArrayObject()
    for name, value in fields:
        widget = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/FT"): NameObject("/Tx"),
                NameObject("/T"): TextStringObject(name),
                NameObject("/V"): TextStringObject(value),
            }
        )
        annotations.append(writer._add_object(widget))
    page[NameObject("/Annots")] = annotations
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def battle_map(db: Session):
    image = io.BytesIO()
    Image.new("RGB", (320, 240), (70, 110, 60)).save(image, "PNG")
    return import_map(db, "Forêt", image.getvalue(), "foret-32x24.png")[0]


def upload(client: TestClient, data: bytes, name: str = "") -> object:
    token = csrf_token(client, "/mj/personnages")
    return client.post(
        "/mj/invites",
        data={"csrf_token": token, "display_name": name},
        files={"sheet": ("fiche.pdf", data, "application/pdf")},
        follow_redirects=False,
    )


def test_parse_synthetic_sheet() -> None:
    sheet = parse_sheet(sheet_pdf())
    assert sheet.name == "Brakka Pied-de-Fer"
    assert sheet.stats["armor_class"] == "18"
    assert sheet.stats["hit_points"] == "22"
    assert sheet.stats["speed"] == "25 ft."
    assert sheet.stats["hit_dice"] == "2d10"
    assert sheet.info["abilities"][0]["save_proficient"] is True
    assert sheet.info["skills"] == [
        {"label": "Athletics", "ability": "", "bonus": "+5", "proficient": True}
    ]
    actions = {action["name"]: action for action in sheet.actions}
    assert actions["Battleaxe"]["hit"] == "+5"
    assert actions["Battleaxe"]["damage"] == "1d8+3 Slashing"
    assert actions["Second Wind"]["kind"] == "bonus"
    assert actions["Shield"]["category"] == "Level 1 Spell, Ritual"
    assert actions["Shield"]["kind"] == "reaction"
    resources = {pool["name"]: pool for pool in sheet.resources}
    assert resources["Spell Slots (Level 1)"]["uses"] == 2
    assert resources["Second Wind"] == {"name": "Second Wind", "uses": 2, "recharge": "Long Rest"}


def test_parse_rejects_non_pdf() -> None:
    with pytest.raises(SheetError):
        parse_sheet(b"not a pdf")


@pytest.mark.parametrize("filename", ["Zilvra.pdf", "Keator.pdf"])
def test_parse_real_sheets(filename: str) -> None:
    path = SOURCE / filename
    if not path.is_file():
        pytest.skip("sample sheet not present")
    sheet = parse_sheet(path.read_bytes())
    actions = {action["name"]: action for action in sheet.actions}
    resources = {pool["name"]: pool["uses"] for pool in sheet.resources}
    if filename == "Zilvra.pdf":
        assert sheet.stats["armor_class"] == "16"
        assert sheet.stats["hit_points"] == "28"
        assert sheet.stats["initiative"] == "+3"
        assert resources["Spell Slots (Level 1)"] == 3
        assert resources["Channel Divinity"] == 2
        assert actions["Unarmed Strike"]["hit"] == "+2"
        assert actions["Command"]["save"] == "WIS 13"
    else:
        assert sheet.stats["armor_class"] == "11"
        assert sheet.stats["hit_points"] == "24"
        assert resources["Pact Magic Slots (Level 2)"] == 2
        assert actions["Fire Bolt"]["damage"] == "1d10 Fire"
        assert actions["Fire Bolt"]["category"] == "Cantrip"
    assert len(sheet.info["abilities"]) == 6


def test_upload_creates_a_guest_with_actions(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    response = upload(client, sheet_pdf(), "Brakka")
    assert response.status_code == 303
    character = db.scalar(select(Character).where(Character.is_guest.is_(True)))
    assert character is not None and character.name == "Brakka"
    assert response.headers["location"] == f"/mj/personnages/{character.id}"
    assert character.player.login == "brakka"
    assert character.player.role == Role.PLAYER
    assert character.player.must_change_password is True
    assert {action.name for action in character.actions} >= {"Battleaxe", "Second Wind"}
    assert character.profile.combat["stats"]["armor_class"] == "18"
    page = client.get(f"/mj/personnages/{character.id}").text
    assert "Battleaxe" in page and "Ability Scores" in page

    character.player.password_hash = hash_password(PASSWORD)
    character.player.must_change_password = False
    db.commit()
    client.cookies.clear()
    login(client, "brakka")
    assert "My character" in client.get("/joueur/profil").text
    page = client.get("/joueur/actions").text
    assert "Battleaxe" in page and "d20 + 5" in page and "data-roll" not in page
    assert f'action="/jeu/{character.id}/' in page
    assert "2 / 2" in page
    assert client.get("/joueur/profil/relations").status_code == 200
    assert client.get("/joueur/profil/histoire").status_code == 200


def test_second_guest_gets_a_distinct_login(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "brakka")
    login(client, "maitre")
    assert upload(client, sheet_pdf()).status_code == 303
    guest = db.scalar(select(Character).where(Character.is_guest.is_(True)))
    assert guest.name == "Brakka Pied-de-Fer"
    assert guest.player.login == "brakka-pied-de-fer"


def test_unreadable_sheet_creates_nothing(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    response = upload(client, b"%PDF-1.4 broken", "Brakka")
    assert response.status_code == 303
    assert db.scalar(select(User).where(User.login == "brakka")) is None
    assert "readable" in client.get("/mj/personnages").text


def test_guest_routes_need_the_dm_and_csrf(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "alice")
    login(client, "maitre")
    files = {"sheet": ("fiche.pdf", sheet_pdf(), "application/pdf")}
    assert client.post("/mj/invites", data={"display_name": "X"}, files=files).status_code == 403
    client.cookies.clear()
    login(client, "alice")
    token = csrf_token(client, "/joueur")
    data = {"csrf_token": token, "display_name": "X"}
    assert client.post("/mj/invites", data=data, files=files).status_code == 404
    assert db.scalar(select(Character)) is None


def test_guests_join_new_battles_and_can_be_removed(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zilvra", make_user(db, "alice"))
    login(client, "maitre")
    upload(client, sheet_pdf(), "Brakka")
    guest = db.scalar(select(Character).where(Character.is_guest.is_(True)))
    battle = create_battle(db, battle_map(db), "Combat 1", [("noir", "Troll")])
    tokens = {token.label: token for token in battle.tokens}
    assert tokens["Brakka"].character_id == guest.id
    assert tokens["Brakka"].color == GUEST_COLORS[0]
    assert tokens["Zilvra"].color != tokens["Brakka"].color

    db.delete(tokens["Brakka"])
    db.commit()
    assert "Add Brakka to the Battle" in client.get(f"/mj/combat/{battle.id}").text
    token = csrf_token(client, f"/mj/combat/{battle.id}")
    response = client.post(
        f"/mj/combat/{battle.id}/invites/{guest.id}",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    assert db.scalar(select(BattleToken).where(BattleToken.character_id == guest.id))
    again = client.post(f"/mj/combat/{battle.id}/invites/{guest.id}", data={"csrf_token": token})
    assert again.status_code == 404

    response = client.post(
        f"/mj/invites/{guest.id}/retirer", data={"csrf_token": token}, follow_redirects=False
    )
    assert response.status_code == 303
    db.expire_all()
    assert guest.player.is_active is False
    assert db.scalar(select(BattleToken).where(BattleToken.character_id == guest.id)) is None
    later = create_battle(db, battle.map, "Combat 2", [])
    assert [token.label for token in later.tokens] == ["Zilvra"]
