from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Role
from app.services.characters import rules_reference
from app.services.characters.dossiers import import_dossier
from app.services.characters.rolls import build_rolls
from app.services.characters.rules_reference import RulesEntry, entry_key, lookup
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
        "STR",
        "DEX",
        "CON",
        "INT",
        "WIS",
        "CHA",
    ]
    strength = sheet.ability("str")
    assert (strength.name, strength.modifier, strength.score) == ("Strength", "+3", "16")
    assert strength.check.label == "Strength Check" and strength.check.kind == "check"
    assert (strength.save.label, strength.save.modifier, strength.save.level) == (
        "Strength Saving Throw",
        "+3",
        "none",
    )
    assert sheet.ability("cha").save.level == "proficient"
    assert _skill(sheet, "cha", "Intimidation").level == "proficient"
    assert _skill(sheet, "str", "Athletics").level == "none"
    # A bonus equal to modifier + proficiency counts as proficiency even when the flag is missing.
    assert _skill(sheet, "wis", "Animal Handling").level == "proficient"
    # A bonus that matches neither rule is shown as a special bonus.
    stealth = _skill(sheet, "dex", "Stealth")
    assert (stealth.level, stealth.level_label) == ("other", "Bonus")
    initiative = sheet.ability("dex").extras[0]
    assert (initiative.label, initiative.modifier, initiative.kind) == (
        "Initiative",
        "+1",
        "initiative",
    )
    assert [(p.label, p.value) for p in sheet.ability("wis").passives] == [
        ("Passive Perception", 11)
    ]


def test_toml_sheet_with_english_labels_and_expertise() -> None:
    sheet = build_rolls(TOML_SHEET)
    assert [item.key for item in sheet.abilities] == ["dex", "int", "wis"]
    medicine = _skill(sheet, "wis", "Medicine")
    assert (medicine.modifier, medicine.level, medicine.level_label) == (
        "+5",
        "expertise",
        "Expertise",
    )
    assert _skill(sheet, "int", "Arcana").level == "proficient"
    assert sheet.ability("wis").save.level == "proficient"
    assert sheet.ability("dex").extras == []
    assert [(p.label, p.value) for p in sheet.ability("wis").passives] == [("Passive Insight", 11)]
    assert [(p.label, p.value) for p in sheet.ability("int").passives] == [
        ("Passive Investigation", 13)
    ]


def test_no_abilities_means_no_rolls() -> None:
    assert build_rolls(None) is None
    assert build_rolls({"class_level": "Paladin 3"}) is None
    assert build_rolls({"abilities": [{"label": "Chance", "score": "12"}]}) is None


def test_rules_reference_reads_the_rules_database(db: Session) -> None:
    # The rules tables are empty here (as in production before import-rules): no entry, no error.
    assert lookup(db, "Charm Person") is None
    assert rules_reference.lookup_many(db, [("Charm Person", "Level 1 Spell")]) == {}
    assert entry_key("Charm Person (rituel)") == entry_key("charm-person") == "charm-person"
    entry = RulesEntry("Charm Person", "spell", level=1, casting_time="1 action", range="30 ft.")
    assert ("Casting Time", "1 action") in entry.facts


DOSSIER = {
    "character": "Lilith Akkadien",
    "sheet": TOML_SHEET,
    "combat": {"armor_class": 14, "hit_points": 17, "hit_dice": "3d6", "initiative": "+4"},
    "actions": [{"type": "action", "name": "Dagger", "category": "Attaque", "hit": "+6"}],
}


def test_player_rolls_page_lists_only_proficient_rolls_per_ability(
    client: TestClient, db: Session
) -> None:
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    db.commit()
    import_dossier(db, dict(DOSSIER), "lilith.toml")
    login(client, "lilith")
    page = client.get("/joueur/jets").text
    assert page.count('<details class="jet"') == 3
    assert "jet-roll__level--expertise" in page
    assert "data-roll" not in page
    # Only rolls that differ from the plain modifier are listed, plus an "any other roll" line,
    # once in the wide accordion and once in the phone ability sheet.
    assert page.count("Any other ") == 6
    assert "Any other Intelligence roll" in page and "Any other Wisdom roll" in page
    assert "No Dexterity proficiencies." in page
    sheet = client.get("/joueur/fiche").text
    assert f'id="pl-hp-{character.id}"' in sheet and f'id="pl-res-{character.id}-sheet"' in sheet
    assert "Proficiency Bonus" in sheet and "Passive Investigation" in sheet
    client.cookies.clear()
    login(client, "maitre")
    dm_page = client.get(f"/mj/personnages/{character.id}").text
    assert 'data-tab="fiche"' in dm_page and 'data-tab="jets"' not in dm_page


def test_world_anvil_character_keeps_its_article_for_its_player(
    client: TestClient, db: Session
) -> None:
    article = make_article(db, "Zilvra Vhaelor", content="Une paladine drow.")
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zilvra Vhaelor", make_user(db, "zilvra"), article)
    db.commit()
    import_dossier(db, {**DOSSIER, "character": "Zilvra Vhaelor"}, "zilvra.toml")
    login(client, "zilvra")
    page = client.get("/joueur/jets").text
    assert "Une paladine drow." not in page and "Any other Wisdom roll" in page
    archive = client.get(f"/joueur/articles/{article.wa_id}").text
    assert "Une paladine drow." in archive and 'data-tab="jets"' not in archive
    assert f'href="/joueur/articles/{article.wa_id}"' in client.get("/joueur/profil").text
    client.cookies.clear()
    login(client, "maitre")
    dm_page = client.get(f"/mj/articles/{article.wa_id}").text
    assert 'data-tab="fiche"' in dm_page and "Une paladine drow." in dm_page


def test_player_without_sheet_gets_a_clear_empty_state(client: TestClient, db: Session) -> None:
    make_character(db, "Bob", make_user(db, "bob"))
    db.commit()
    import_dossier(db, {"character": "Bob"}, "bob.toml")
    login(client, "bob")
    page = client.get("/joueur/jets").text
    assert "Rolls coming soon" in page
