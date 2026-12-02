import re

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Role
from app.services import rules_reference
from app.services.dossiers import import_dossier
from app.services.rolls import build_rolls
from app.services.rules_reference import RulesEntry, entry_key, lookup
from tests.factories import login, make_article, make_character, make_user

# French labels, as parsed from a D&D Beyond PDF.
PDF_SHEET = {
    "proficiency_bonus": "+2",
    "abilities": [
        {"label": "Force", "score": "16", "modifier": "+3", "save": "+3", "save_proficient": False},
        {"label": "Dextérité", "score": "12", "modifier": "+1", "save": "+1"},
        {"label": "Constitution", "score": "14", "modifier": "+2", "save": "+2"},
        {"label": "Intelligence", "score": "9", "modifier": "-1", "save": "-1"},
        {
            "label": "Sagesse",
            "score": "12",
            "modifier": "+1",
            "save": "+3",
            "save_proficient": True,
        },
        {
            "label": "Charisme",
            "score": "16",
            "modifier": "+3",
            "save": "+5",
            "save_proficient": True,
        },
    ],
    "skills": [
        {"label": "Athlétisme", "ability": "FOR", "bonus": "+3", "proficient": False},
        {"label": "Intimidation", "ability": "CHA", "bonus": "+5", "proficient": True},
        {"label": "Dressage", "ability": "SAG", "bonus": "+3", "proficient": False},
        {"label": "Perception", "ability": "SAG", "bonus": "+1", "proficient": False},
        {"label": "Discrétion", "ability": "DEX", "bonus": "+4", "proficient": False},
    ],
}

# English labels, as written in a dossier TOML.
TOML_SHEET = {
    "class_level": "Wizard 3",
    "species": "High Elf",
    "proficiency_bonus": "+2",
    "abilities": [
        {"label": "INT", "score": 16, "modifier": "+3", "save": "+5", "save_proficient": True},
        {"label": "SAG", "score": 12, "modifier": "+1", "save": "+3", "save_proficient": True},
        {"label": "DEX", "score": 18, "modifier": "+4", "save": "+4"},
    ],
    "skills": [
        {"label": "Medicine (Expertise)", "ability": "SAG", "bonus": "+5", "proficient": True},
        {"label": "Arcana", "ability": "INT", "bonus": "+5", "proficient": True},
        {"label": "Insight", "ability": "SAG", "bonus": "+1", "proficient": False},
        {"label": "Investigation", "ability": "INT", "bonus": "+3", "proficient": False},
    ],
}


def _skill(sheet, ability: str, name: str):
    return next(roll for roll in sheet.ability(ability).skills if roll.label == name)


def test_pdf_sheet_gives_every_roll_with_its_proficiency() -> None:
    sheet = build_rolls(PDF_SHEET, {"initiative": "+1"})
    assert [item.abbreviation for item in sheet.abilities] == [
        "FOR",
        "DEX",
        "CON",
        "INT",
        "SAG",
        "CHA",
    ]
    strength = sheet.ability("str")
    assert (strength.modifier, strength.score) == ("+3", "16")
    assert strength.check.modifier == "+3" and strength.check.kind == "check"
    assert (strength.save.modifier, strength.save.level, strength.save.kind) == (
        "+3",
        "none",
        "save",
    )
    assert sheet.ability("cha").save.level == "proficient"
    assert _skill(sheet, "cha", "Intimidation").level == "proficient"
    assert _skill(sheet, "str", "Athlétisme").level == "none"
    # A bonus equal to modifier + proficiency counts as proficiency even when the flag is missing.
    assert _skill(sheet, "wis", "Dressage").level == "proficient"
    # A bonus that matches neither rule is shown as a special bonus.
    assert _skill(sheet, "dex", "Discrétion").level == "other"
    assert _skill(sheet, "dex", "Discrétion").english == "Stealth"
    initiative = sheet.ability("dex").extras[0]
    assert (initiative.label, initiative.modifier, initiative.kind) == (
        "Initiative",
        "+1",
        "initiative",
    )
    assert [(p.label, p.value) for p in sheet.ability("wis").passives] == [
        ("Perception passive", 11)
    ]


def test_toml_sheet_with_english_labels_and_expertise() -> None:
    sheet = build_rolls(TOML_SHEET)
    assert [item.key for item in sheet.abilities] == ["dex", "int", "wis"]
    medicine = _skill(sheet, "wis", "Médecine")
    assert (medicine.modifier, medicine.level, medicine.english) == ("+5", "expertise", "Medicine")
    assert _skill(sheet, "int", "Arcanes").level == "proficient"
    assert sheet.ability("wis").save.level == "proficient"
    assert sheet.ability("dex").extras == []
    assert [(p.label, p.value) for p in sheet.ability("wis").passives] == [
        ("Intuition passive", 11)
    ]
    assert [(p.label, p.value) for p in sheet.ability("int").passives] == [
        ("Investigation passive", 13)
    ]


def test_french_elision_in_labels() -> None:
    sheet = build_rolls(TOML_SHEET)
    assert sheet.ability("int").check.label == "Test d'Intelligence"
    assert sheet.ability("int").save.label == "Sauvegarde d'Intelligence"
    assert sheet.ability("wis").save.label == "Sauvegarde de Sagesse"
    assert sheet.ability("dex").of_name == "de Dextérité"


def test_no_abilities_means_no_rolls() -> None:
    assert build_rolls(None) is None
    assert build_rolls({"class_level": "Paladin 3"}) is None
    assert build_rolls({"abilities": [{"label": "Chance", "score": "12"}]}) is None


def test_rules_reference_is_an_empty_hook_for_now(monkeypatch) -> None:
    assert lookup("Charm Person") is None
    assert entry_key("Charm Person (rituel)") == entry_key("charm-person") == "charm-person"
    entry = RulesEntry("Charm Person", "spell", level=1, casting_time="1 action", range="30 ft.")
    monkeypatch.setitem(rules_reference.REFERENCE, "charm-person", entry)
    assert lookup("Charm Person") is entry
    assert ("Temps d'incantation", "1 action") in entry.facts


DOSSIER = {
    "character": "Lilith Akkadien",
    "sheet": TOML_SHEET,
    "combat": {"armor_class": 14, "hit_points": 17, "hit_dice": "3d6", "initiative": "+4"},
    "actions": [{"type": "action", "name": "Dagger", "category": "Attaque", "hit": "+6"}],
}


def test_player_sees_stats_jets_and_actions_tabs(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    db.commit()
    import_dossier(db, dict(DOSSIER), "lilith.toml")
    login(client, "lilith")
    page = client.get("/joueur").text
    assert re.findall(r'data-tab="([a-z]+)"', page)[:6] == [
        "stats",
        "jets",
        "actions",
        "relations",
        "histoire",
        "inventaire",
    ]
    assert 'data-tab="fiche"' not in page
    assert page.count('<details class="jet"') == 3
    assert 'data-roll="+5" data-roll-kind="check" data-roll-label="Médecine"' in page
    assert "jet-roll__level--expertise" in page
    assert 'data-roll="+5" data-roll-kind="save"' in page
    # Only rolls that differ from the plain modifier are listed, plus an "any other roll" line.
    assert 'data-roll-label="Intuition"' not in page
    assert 'data-roll-label="Sauvegarde de Dextérité"' not in page
    assert page.count("Tout autre jet ") == 3
    assert "Tout autre jet d&#39;Intelligence" in page and "Tout autre jet de Sagesse" in page
    assert "Aucune maîtrise en Dextérité." in page
    assert f'id="play-{character.id}"' in page and f'id="play-{character.id}-ressources"' in page
    assert "Bonus de maîtrise" in page and "Investigation passive" in page
    client.cookies.clear()
    login(client, "maitre")
    dm_page = client.get(f"/mj/personnages/{character.id}").text
    assert 'data-tab="fiche"' in dm_page and 'data-tab="jets"' not in dm_page


def test_world_anvil_character_loses_the_fiche_tab_for_its_player(
    client: TestClient, db: Session
) -> None:
    article = make_article(db, "Zilvra Vhaelor", content="Une paladine drow.")
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zilvra Vhaelor", make_user(db, "zilvra"), article)
    db.commit()
    import_dossier(db, {**DOSSIER, "character": "Zilvra Vhaelor"}, "zilvra.toml")
    login(client, "zilvra")
    page = client.get("/joueur").text
    assert 'data-tab="fiche"' not in page and 'data-tab="jets"' in page
    assert "Une paladine drow." not in page
    archive = client.get(f"/joueur/articles/{article.wa_id}").text
    assert 'data-tab="fiche"' in archive and 'data-tab="jets"' in archive
    assert "Une paladine drow." in archive
    client.cookies.clear()
    login(client, "maitre")
    dm_page = client.get(f"/mj/articles/{article.wa_id}").text
    assert 'data-tab="fiche"' in dm_page and "Une paladine drow." in dm_page


def test_player_without_sheet_gets_a_clear_empty_state(client: TestClient, db: Session) -> None:
    make_character(db, "Bob", make_user(db, "bob"))
    db.commit()
    import_dossier(db, {"character": "Bob"}, "bob.toml")
    login(client, "bob")
    page = client.get("/joueur").text
    assert "Jets à venir" in page and 'data-tab="jets"' in page
