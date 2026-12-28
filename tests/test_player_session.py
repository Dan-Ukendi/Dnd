"""Player Session mode (Rolls, Actions, Sheet, Map) and Profile pages: players roll physical dice,
the app shows what to add and records what they spend."""

import copy
import html
import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Character, CharacterArticle, CharacterPlayState, Role
from app.services.characters.dossiers import import_dossier
from app.services.characters.session import d20, save_text
from tests.factories import bare_numbers, csrf_token, login, make_article, make_character, make_user

SHEET = {
    "class_level": "Wizard 3",
    "species": "High Elf",
    "proficiency_bonus": "+2",
    "senses": "Darkvision 60 ft.",
    "identity": [{"label": "Background", "value": "Sage"}],
    "abilities": [
        {"label": "STR", "score": 10, "modifier": "+0", "save": "+0"},
        {"label": "DEX", "score": 14, "modifier": "+2", "save": "+2"},
        {"label": "CON", "score": 14, "modifier": "+2", "save": "+2"},
        {"label": "INT", "score": 18, "modifier": "+4", "save": "+6", "save_proficient": True},
        {"label": "WIS", "score": 12, "modifier": "+1", "save": "+3", "save_proficient": True},
        {"label": "CHA", "score": 13, "modifier": "+1", "save": "+1"},
    ],
    "skills": [
        {"label": "Arcana", "ability": "INT", "bonus": "+6", "proficient": True},
        {"label": "Medicine (Expertise)", "ability": "WIS", "bonus": "+5", "proficient": True},
    ],
    "sections": [
        {"title": "Languages", "text": "Common, Elvish."},
        {"title": "Appearance", "text": "Silver hair, ember eyes."},
    ],
}

LILITH: dict[str, Any] = {
    "character": "Lilith Akkadien",
    "history": {"backstory": "Born under the ash."},
    "relations": [{"category": "famille", "name": "Thalen", "role": "Mentor"}],
    "combat": {
        "armor_class": 12,
        "hit_points": 20,
        "hit_dice": "3d6",
        "constitution_modifier": "+2",
        "speed": "30 ft.",
        "initiative": "+2",
        "spell_save_dc": 14,
        "spell_attack": "+6",
        "resources": [
            {"name": "Spell Slots (Level 1)", "uses": 2, "recharge": "Long Rest"},
            {"name": "Lay On Hands", "uses": 15, "recharge": "Long Rest"},
            {"name": "Arcane Recovery", "uses": 1, "recharge": "Long Rest"},
        ],
    },
    "actions": [
        {
            "type": "action",
            "name": "Dagger",
            "category": "Attack",
            "hit": "+4",
            "damage": "1d4 + 2 Piercing",
            "range": "20 ft.",
        },
        {
            "type": "action",
            "name": "Mind Sliver",
            "category": "Cantrip",
            "save": "INT 14",
            "range": "60 ft.",
            "uses": "At Will",
        },
        {
            "type": "action",
            "name": "Sleep",
            "category": "Level 1 Spell",
            "save": "WIS 14",
            "range": "60 ft.",
            "concentration": True,
            "text": "[b]Casting Time:[/b] Action. [b]Duration:[/b] 1 minute.\n\n"
            "Each creature of your choice must succeed.\n\n[i]Lilith hums.[/i]",
        },
        {"type": "free", "name": "Arcane Recovery", "category": "Feature, Wizard"},
        {"type": "bonus", "name": "Lay On Hands", "category": "Feature"},
    ],
    "inventory": [
        {"name": "Dagger", "category": "Simple Weapon"},
        {"name": "Gold Pieces", "category": "Money", "quantity": 12},
    ],
    "sheet": SHEET,
}

HX = {"HX-Request": "true"}
SESSION_PAGES = ("/joueur/jets", "/joueur/actions", "/joueur/fiche", "/joueur/combat")
PROFILE_PAGES = (
    "/joueur/profil",
    "/joueur/profil/histoire",
    "/joueur/profil/relations",
    "/joueur/profil/identite",
)


@pytest.fixture
def lilith(db: Session) -> Character:
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    import_dossier(db, copy.deepcopy(LILITH))
    db.refresh(character)
    return character


def _post(client: TestClient, path: str, data: dict[str, Any]) -> Any:
    token = csrf_token(client, "/joueur/fiche")
    return client.post(
        path, data=data, headers={**HX, "X-CSRF-Token": token}, follow_redirects=False
    )


def _message(response: Any) -> dict[str, Any]:
    return json.loads(response.headers["HX-Trigger"])["play-message"]


def _action_id(character: Character, name: str) -> int:
    return next(action.id for action in character.actions if action.name == name)


def _state(db: Session, character: Character) -> CharacterPlayState:
    db.expire_all()
    return db.get(CharacterPlayState, character.id)


def test_roll_values_use_a_real_minus_sign() -> None:
    assert d20("+5") == "d20 + 5"
    assert d20("-1") == "d20 − 1"
    assert d20(None) == "d20 + 0"
    assert save_text("WIS 14") == "WIS, DC 14"


def test_landing_opens_rolls_or_actions_during_a_battle(
    client: TestClient, lilith: Character, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(client, "lilith")
    response = client.get("/joueur", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/joueur/jets"
    monkeypatch.setattr("app.routes.player.player_token", lambda db, player: object())
    response = client.get("/joueur", follow_redirects=False)
    assert response.headers["location"] == "/joueur/actions"


def test_no_player_page_rolls_dice(client: TestClient, lilith: Character) -> None:
    login(client, "lilith")
    for path in (*SESSION_PAGES, *PROFILE_PAGES):
        page = client.get(path)
        assert page.status_code == 200, path
        assert "data-roll" not in page.text and "dice-roll" not in page.text, path
        assert "data-dice-scope" not in page.text and "dice-tray" not in page.text, path
    token = csrf_token(client, "/joueur/jets")
    response = client.post("/des", data={"expression": "1d20"}, headers={"X-CSRF-Token": token})
    assert response.status_code == 404


def test_dm_keeps_the_roll_endpoint(client: TestClient, lilith: Character) -> None:
    login(client, "maitre")
    token = csrf_token(client, "/mj")
    response = client.post("/des", data={"expression": "1d20"}, headers={"X-CSRF-Token": token})
    assert response.status_code == 200


def test_shell_marks_the_current_item_and_the_battle(
    client: TestClient, lilith: Character, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(client, "lilith")
    page = client.get("/joueur/actions").text
    nav = re.search(r'<nav class="bottom-nav" aria-label="Player">(.*?)</nav>', page, re.S).group(1)
    labels = re.findall(r'<span class="bottom-nav__label">(\w+)', nav)
    assert labels == ["Rolls", "Actions", "Sheet", "Map", "Profile"]
    assert re.search(r'href="/joueur/actions" aria-current="page"', nav)
    assert "bottom-nav__dot" not in nav
    assert 'role="status"' in page and "data-toast" in page
    assert f'id="vitals-{lilith.id}"' in page and "player--session" in page
    monkeypatch.setattr("app.services.battle.battles.player_token", lambda db, player: object())
    profile = client.get("/joueur/profil").text
    assert "bottom-nav__dot" in profile and "player--session" not in profile
    assert re.search(r'href="/joueur/profil" aria-current="page"', profile)


def test_rolls_show_what_to_add_for_every_skill_and_save(
    client: TestClient, lilith: Character
) -> None:
    login(client, "lilith")
    page = client.get("/joueur/jets").text
    finder = re.findall(r'data-finder-name="([^"]+)"', page)
    assert len(finder) == 18 + 6 + 1
    assert "arcana int" in finder and "initiative dex" in finder
    assert "Roll your own d20 and add the number shown." in page
    assert '<span class="roll-value">d20 + 6</span>' in page
    assert re.search(r"Initiative</span><span class=\"roll-value\">d20 \+ 2</span>", page)
    assert 'data-sheet-open="sheet-ability-int"' in page
    assert "Any other Strength roll" in page and "No Strength proficiencies." in page
    proficiencies = re.search(r'<ul class="prof-grid">(.*?)</ul>', page, re.S).group(1)
    assert "Medicine" in proficiencies and "WIS · Expertise" in proficiencies
    assert "Athletics" not in proficiencies
    assert "hx-post" not in page.split('<main id="contenu"')[1].split("<dialog")[0]
    assert bare_numbers(page) == []
    # Abilities and proficiencies first; the complete list is folded at the bottom.
    folded = re.search(r'<details class="all-rolls" data-finder>(.*?)</details>', page, re.S)
    assert folded and "open" not in page[folded.start() : folded.start() + 60]
    assert (
        "data-finder-input" in folded.group(1) and folded.group(1).count("data-finder-name") == 25
    )
    assert "data-finder-results hidden" not in page
    assert page.index("Abilities</h2>") < page.index("Your proficiencies") < folded.start()
    assert page.index('class="roll-row roll-row--wide"') < page.index("Abilities</h2>")


def test_actions_show_tiles_with_roll_information(client: TestClient, lilith: Character) -> None:
    login(client, "lilith")
    page = client.get("/joueur/actions").text
    tiles = re.findall(r'<li class="tile-cell" id="tile-(\d+)" data-economy="(\w+)"', page)
    assert len(tiles) == len(LILITH["actions"])
    assert 'aria-pressed="true">All <span class="filter-chip__count">5<' in page
    assert "d20 + 4 · 1d4 + 2 Piercing" in page
    assert "Save INT 14 · 18 m" in page
    assert "Conc." in page and "Level 1 Slot" in page
    sleep = re.search(rf'id="sheet-action-{_action_id(lilith, "Sleep")}".*?</dialog>', page, re.S)
    sheet = sleep.group(0)
    assert "WIS, DC 14" in sheet and "The target rolls" in sheet
    assert "Casting Time" in sheet and "Cast Level 1" in sheet
    assert "DM's note" in sheet and "Lilith hums." in sheet
    # The effect is readable as soon as the sheet opens: nothing is folded, the control comes first.
    assert "<details" not in sheet and "Rules text" not in sheet
    assert "Each creature of your choice must succeed." in sheet
    assert sheet.index('class="record"') < sheet.index('class="sheet-text"')
    dagger = re.search(
        rf'id="sheet-action-{_action_id(lilith, "Dagger")}".*?</dialog>', page, re.S
    ).group(0)
    assert "At Will — nothing to record" in dagger and "<form" not in dagger
    lay = re.search(
        rf'id="sheet-action-{_action_id(lilith, "Lay On Hands")}".*?</dialog>', page, re.S
    ).group(0)
    assert 'name="amount"' in lay and "Use Lay On Hands" in lay
    assert bare_numbers(page) == []


def test_cast_updates_every_place_and_undo_restores_it(
    client: TestClient, db: Session, lilith: Character
) -> None:
    login(client, "lilith")
    sleep = _action_id(lilith, "Sleep")
    path = f"/jeu/{lilith.id}/sorts/{sleep}"
    response = _post(client, path, {"option": "slot:sort-1"})
    message = _message(response)
    assert message["kind"] == "success" and message["close"] is True
    # Sleep is a Concentration spell: the cast also starts Concentration (0066).
    assert message["text"] == (
        "Sleep cast — Level 1 Spell Slot used (1 / 2 left). Concentrating on Sleep."
    )
    assert message["undo"] == {"url": f"/jeu/{lilith.id}/ressources/sort-1/rendre", "amount": 1}
    for fragment in (
        f'id="vitals-{lilith.id}"',
        f'id="tile-{sleep}"',
        f'id="record-{sleep}"',
        f'id="pl-strip-{lilith.id}"',
        f'id="pl-res-{lilith.id}-dialog"',
        f'id="pl-hp-{lilith.id}"',
    ):
        assert re.search(fragment + r'[^>]* hx-swap-oob="true"', response.text), fragment
    assert _state(db, lilith).slots_used == {"sort-1": 1}
    undo = _post(client, message["undo"]["url"], {"amount": message["undo"]["amount"]})
    assert "undo" not in _message(undo)
    assert _state(db, lilith).slots_used == {"sort-1": 0}


def test_an_empty_pool_dims_the_tile_and_refuses_the_cast(
    client: TestClient, db: Session, lilith: Character
) -> None:
    login(client, "lilith")
    sleep = _action_id(lilith, "Sleep")
    path = f"/jeu/{lilith.id}/sorts/{sleep}"
    for _ in range(2):
        assert _message(_post(client, path, {"option": "slot:sort-1"}))["kind"] == "success"
    refused = _post(client, path, {"option": "slot:sort-1"})
    assert _message(refused)["kind"] == "error" and "undo" not in _message(refused)
    assert _state(db, lilith).slots_used == {"sort-1": 2}
    tile = re.search(rf'id="tile-{sleep}".*?</li>', refused.text, re.S).group(0)
    assert "action-tile--unavailable" in tile and "No Level 1 Spell Slot left" in tile


def test_use_offers_undo_of_the_exact_amount(
    client: TestClient, db: Session, lilith: Character
) -> None:
    login(client, "lilith")
    response = _post(client, f"/jeu/{lilith.id}/ressources/lay-on-hands/utiliser", {"amount": "4"})
    assert _message(response)["undo"]["amount"] == 4
    assert _state(db, lilith).resources_used == {"lay-on-hands": 4}
    restore = _post(client, f"/jeu/{lilith.id}/ressources/lay-on-hands/rendre", {"amount": "4"})
    assert "undo" not in _message(restore)
    assert _state(db, lilith).resources_used == {"lay-on-hands": 0}


def test_short_rest_heals_by_the_typed_total(
    client: TestClient, db: Session, lilith: Character
) -> None:
    login(client, "lilith")
    _post(client, f"/jeu/{lilith.id}/pv", {"operation": "degats", "amount": "10"})
    path = f"/jeu/{lilith.id}/repos-court"
    missing = _post(client, path, {"hit_dice": "2", "regained": ""})
    assert _message(missing)["kind"] == "error"
    assert _state(db, lilith).hit_dice_used == 0
    healed = _post(client, path, {"hit_dice": "2", "regained": "7"})
    assert _message(healed)["kind"] == "success"
    state = _state(db, lilith)
    assert (state.current_hp, state.hit_dice_used) == (17, 2)
    capped = _post(client, path, {"hit_dice": "1", "regained": "50"})
    assert _message(capped)["kind"] == "success"
    assert _state(db, lilith).current_hp == 20
    ignored = _post(client, path, {"hit_dice": "0", "regained": "9"})
    assert _message(ignored)["kind"] == "success"
    assert _state(db, lilith).hit_dice_used == 3


def test_sheet_has_stats_and_inventory_and_identity_moved_to_profile(
    client: TestClient, lilith: Character
) -> None:
    login(client, "lilith")
    page = client.get("/joueur/fiche").text
    assert 'data-tab="stats"' in page and 'data-tab="inventaire"' in page
    assert "Spell Save DC" in page and "Darkvision 18 m" in page
    assert "Silver hair" not in page and "Background" not in page
    assert page.index("Gold Pieces") < page.index('<span class="inventory__name">Dagger')
    assert "Roll <span" in page and 'name="regained"' in page
    body = page.split('<main id="contenu"')[1].split("<dialog")[0]
    # Hit Points first, key numbers, a read-only recap, Rests last; no abilities grid, no sections.
    recap = re.search(rf'id="pl-res-{lilith.id}-sheet".*?</section>', body, re.S).group(0)
    assert "Level 1" in recap and "Lay On Hands" in recap and "15 / 15" in recap
    assert "<form" not in recap and "Restore</button>" not in recap
    assert f'data-sheet-open="sheet-resources-{lilith.id}"' in recap
    assert body.index(f'id="pl-hp-{lilith.id}"') < body.index('class="stat-cells"')
    assert body.index('class="stat-cells"') < body.index(f'id="pl-res-{lilith.id}-sheet"')
    assert body.index(f'id="pl-res-{lilith.id}-sheet"') < body.index(f'id="pl-rests-{lilith.id}"')
    assert "ability-grid" not in body and "sheet-section" not in body
    assert "Common, Elvish." not in body and 'href="/joueur/profil/aptitudes"' in body
    # Every pool can still be used or restored by hand in the Resources sheet.
    for path in ("/joueur/fiche", "/joueur/actions"):
        dialog = re.search(
            rf'id="sheet-resources-{lilith.id}".*?</dialog>', client.get(path).text, re.S
        ).group(0)
        for key in ("sort-1", "lay-on-hands", "arcane-recovery"):
            assert f"/ressources/{key}/utiliser" in dialog and f"/ressources/{key}/rendre" in dialog
    identity = client.get("/joueur/profil/identite").text
    assert "Silver hair" in identity and "Sage" in identity
    features = client.get("/joueur/profil/aptitudes").text
    assert "Features &amp; Proficiencies" in features
    assert (
        "Languages" in features and "Common, Elvish." in features and "Silver hair" not in features
    )


def test_profile_hub_and_reading_pages(client: TestClient, lilith: Character) -> None:
    login(client, "lilith")
    hub = client.get("/joueur/profil").text
    for href in (
        "/joueur/profil/histoire",
        "/joueur/profil/relations",
        "/joueur/profil/identite",
        "/joueur/profil/aptitudes",
    ):
        assert f'href="{href}"' in hub
    assert "Wizard 3 · High Elf" in hub and 'action="/deconnexion"' in hub
    story = client.get("/joueur/profil/histoire").text
    assert "Born under the ash." in story and "Key Events" in story
    assert 'href="/joueur/profil">Profile</a>' in story
    relations = client.get("/joueur/profil/relations").text
    assert "Thalen" in relations and "Family" in relations
    assert client.get("/joueur/profil/inconnu").status_code == 404


def test_guests_get_the_full_profile_with_clean_empty_states(
    client: TestClient, db: Session
) -> None:
    guest = make_user(db, "ska")
    character = make_character(db, "Ska", guest)
    character.is_guest = True
    db.commit()
    data = {
        "character": "Ska",
        "combat": copy.deepcopy(LILITH["combat"]),
        "actions": copy.deepcopy(LILITH["actions"]),
    }
    import_dossier(db, data)
    login(client, "ska")
    hub = client.get("/joueur/profil").text
    assert "My character" in hub and "Guest character" not in hub
    for page in ("histoire", "relations", "identite", "aptitudes"):
        assert f'href="/joueur/profil/{page}"' in hub
        assert client.get(f"/joueur/profil/{page}").status_code == 200
    assert "Story Not Yet Written" in client.get("/joueur/profil/histoire").text
    assert "No Relationships Recorded" in client.get("/joueur/profil/relations").text
    assert "Identity Not Recorded" in client.get("/joueur/profil/identite").text
    assert "Nothing Recorded Yet" in client.get("/joueur/profil/aptitudes").text
    assert client.get("/joueur/actions").status_code == 200


def test_other_players_cannot_record_for_a_character(
    client: TestClient, db: Session, lilith: Character
) -> None:
    make_character(db, "Zilvra", make_user(db, "zilvra"), make_article(db, "Zilvra"))
    login(client, "zilvra")
    response = _post(client, f"/jeu/{lilith.id}/ressources/sort-1/rendre", {"amount": "1"})
    assert response.status_code == 404
    page = client.get("/joueur/actions").text
    assert f"/jeu/{lilith.id}" not in page


def test_magic_item_actions_are_tiles_with_their_own_charges(
    client: TestClient, db: Session
) -> None:
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    data = copy.deepcopy(LILITH)
    data["combat"]["resources"].append(
        {
            "name": "Anneau d'argent des Akkadien (charges)",
            "uses": 3,
            "recharge": "Dawn, 1d3 regained",
        }
    )
    data["combat"]["resources"].append(
        {"name": "Le Joug de Malvaar (Murmure)", "uses": 1, "recharge": "Dawn"}
    )
    data["actions"] += [
        {
            "type": "action",
            "name": "Command",
            "category": "Level 1 Spell",
            "save": "WIS 14",
            "range": "60 ft.",
        },
        {
            "type": "action",
            "name": "Command (Anneau des Akkadien)",
            "category": "Magic Item, Voix du sang",
            "save": "WIS 14",
            "range": "60 ft.",
            "uses": "1 charge (Anneau d'argent des Akkadien)",
        },
    ]
    import_dossier(db, data)
    db.refresh(character)
    login(client, "lilith")
    page = client.get("/joueur/actions").text
    item_id = _action_id(character, "Command (Anneau des Akkadien)")
    spell_id = _action_id(character, "Command")
    item = re.search(rf'id="sheet-action-{item_id}".*?</dialog>', page, re.S).group(0)
    spell = re.search(rf'id="sheet-action-{spell_id}".*?</dialog>', page, re.S).group(0)
    assert "ressources/anneau-d-argent-des-akkadien-charges/utiliser" in item
    assert "Cast Level 1" not in item
    assert "Cast Level 1" in spell and "anneau-d-argent" not in spell
    tile = re.search(rf'id="tile-{item_id}".*?</li>', page, re.S).group(0)
    assert "tile--bronze" in tile or "bronze" in tile

    used = _post(
        client,
        f"/jeu/{character.id}/ressources/anneau-d-argent-des-akkadien-charges/utiliser",
        {"amount": 1},
    )
    assert used.status_code == 200
    assert _state(db, character).resources_used == {"anneau-d-argent-des-akkadien-charges": 1}
    _post(client, f"/jeu/{character.id}/ressources/le-joug-de-malvaar-murmure/utiliser", {})
    assert _state(db, character).resources_used["le-joug-de-malvaar-murmure"] == 1
    # A Long Rest ends at dawn: whole pools come back; rolled charges are the player's dice.
    rest = _message(_post(client, f"/jeu/{character.id}/repos-long", {}))
    after_rest = _state(db, character).resources_used
    assert after_rest["le-joug-de-malvaar-murmure"] == 0
    assert after_rest["anneau-d-argent-des-akkadien-charges"] == 1
    assert (
        "At dawn, roll 1d3 for Anneau d'argent des Akkadien (charges) and restore that many."
        in rest["text"]
    )
    full = _message(_post(client, f"/jeu/{character.id}/repos-long", {}))
    assert "roll 1d3" in full["text"]
    _post(
        client,
        f"/jeu/{character.id}/ressources/anneau-d-argent-des-akkadien-charges/rendre",
        {"amount": 1},
    )
    assert "roll" not in _message(_post(client, f"/jeu/{character.id}/repos-long", {}))["text"]


def test_every_player_page_keeps_the_bottom_bar(
    client: TestClient, db: Session, lilith: Character
) -> None:
    shared = make_article(db, "La Taverne", template_type="landmark", content="[p]Un lieu.[/p]")
    db.add(CharacterArticle(character_id=lilith.id, article_id=shared.wa_id))
    db.commit()
    login(client, "lilith")
    pages = (
        *SESSION_PAGES,
        *PROFILE_PAGES,
        "/joueur/profil/aptitudes",
        "/joueur/articles",
        "/joueur/articles?section=aventure",
        "/joueur/articles?section=personnage",
        "/joueur/articles?section=lore",
        f"/joueur/articles/{shared.wa_id}",
        "/joueur/chronologie",
        "/joueur/mot-de-passe",
        "/credits",
        "/joueur/page-inconnue",
    )
    for path in pages:
        page = client.get(path).text
        assert '<nav class="bottom-nav" aria-label="Player">' in page, path
        bar = page.split('<nav class="bottom-nav"')[1].split("</nav>")[0]
        for href in ("/joueur/jets", "/joueur/actions", "/joueur/fiche", "/joueur/combat"):
            assert f'href="{href}"' in bar, path
        assert 'href="/joueur/profil"' in bar, path
    assert '<nav class="bottom-nav"' not in client.get("/static/offline.html").text


def test_sheets_are_plain_dialogs_that_leave_the_bar_usable(
    client: TestClient, lilith: Character
) -> None:
    login(client, "lilith")
    page = client.get("/joueur/actions").text
    assert '<dialog class="sheet"' in page and "data-sheet-open=" in page
    script = client.get("/static/js/session.js").text
    assert "dialog.show();" in script and "sheetBackdrop" in script
    sheets = script.split("function openSheet")[1].split("let toastTimer")[0]
    assert "showModal" not in sheets and ".bottom-nav__item" in sheets
    styles = client.get("/static/css/session.css").text
    assert "inset: auto 0 calc(var(--bottom-nav-height) + env(safe-area-inset-bottom)) 0;" in styles


def test_rules_text_written_after_the_facts_stays_full_width_text(
    client: TestClient, db: Session
) -> None:
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    data = copy.deepcopy(LILITH)
    data["actions"].append(
        {
            "type": "bonus",
            "name": "Hunter's Mark",
            "category": "Level 1 Spell",
            "damage": "+1d6 Force",
            "range": "90 ft.",
            "text": "[b]Components:[/b] V. [b]Duration:[/b] Concentration, up to 1 hour. She marks "
            "one creature within 90 ft. of her. It takes extra damage. [b]Using a Higher-Level "
            "Spell Slot:[/b] up to 8 hours with a level 3-4 slot.",
        }
    )
    import_dossier(db, data)
    db.refresh(character)
    login(client, "lilith")
    page = client.get("/joueur/actions").text
    mark = _action_id(character, "Hunter's Mark")
    sheet = re.search(rf'id="sheet-action-{mark}".*?</dialog>', page, re.S).group(0)
    facts = re.search(r'<dl class="sheet-facts">(.*?)</dl>', sheet, re.S).group(1)
    assert "<dd>Concentration, up to 1 hour</dd>" in facts and "She marks" not in facts
    assert 'class="sheet-facts__wide"><dt>Duration' in facts
    effect = sheet.split('class="sheet-text"')[1]
    assert "She marks one creature within 27 m of her. It takes extra damage." in effect
    assert "Using a Higher-Level Spell Slot</h3>" in sheet and "up to 8 hours" in sheet


def test_actions_strip_has_features_and_items_without_spell_slots(
    client: TestClient, db: Session
) -> None:
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    data = copy.deepcopy(LILITH)
    data["combat"]["resources"] += [
        {"name": "Anneau d'Akkadien", "uses": 3, "recharge": "Dawn, 1d3 regained"},
        {"name": "Potion of Healing", "uses": 2},
        {"name": "Sleep without a Spell Slot", "uses": 1, "recharge": "Long Rest"},
    ]
    data["inventory"].append(
        {"name": "Anneau d'Akkadien", "category": "Magic Item, Ring", "text": "Silver anklet."}
    )
    data["actions"] += [
        {
            "type": "action",
            "name": "Command",
            "category": "Magic Item, Anneau d'Akkadien",
            "uses": "1 charge, Anneau d'Akkadien",
        },
        {
            "type": "action",
            "name": "Calm Emotions",
            "category": "Magic Item, Anneau d'Akkadien",
            "uses": "2 charges, Anneau d'Akkadien",
        },
        {"type": "bonus", "name": "Potion of Healing", "category": "Item"},
    ]
    import_dossier(db, data)
    db.refresh(character)
    cid = character.id
    login(client, "lilith")
    page = html.unescape(client.get("/joueur/actions").text)
    strip = re.search(rf'id="pl-strip-{cid}".*?</div>\s*</section>\s*<p', page, re.S).group(0)
    assert strip.index("Limited-Use Features") < strip.index("Items")
    features, items = strip.split("Items</h2>")
    assert "Lay On Hands" in features and "Arcane Recovery" in features
    assert "Anneau d'Akkadien" in items and "Potion of Healing" in items
    assert "Level 1" not in strip and "without a Spell Slot" not in strip and "(" not in strip
    assert "Use or restore" not in page
    # One tap records a single-use entry; an amount pool or an item with several powers opens
    # its sheet; holding (or the Details button) opens the description.
    assert f'hx-post="/jeu/{cid}/ressources/arcane-recovery/utiliser"' in features
    assert f'data-sheet-open="sheet-pool-{cid}-lay-on-hands" data-hold-sheet' in features
    assert f'hx-post="/jeu/{cid}/ressources/potion-of-healing/utiliser"' in items
    assert f'data-sheet-open="sheet-pool-{cid}-anneau-d-akkadien" data-hold-sheet' in items
    assert strip.count("data-hold-sheet=") == 4 and strip.count('class="chip-details"') == 4
    ring = re.search(rf'id="sheet-pool-{cid}-anneau-d-akkadien".*?</dialog>', page, re.S).group(0)
    assert "Recharge: Dawn, 1d3 regained" in ring and "Silver anklet." in ring
    assert ring.count('name="amount" value="1"') == 2  # Command, Restore
    assert 'name="amount" value="2"' in ring and "Action · 2 charges" in ring
    assert f"/jeu/{cid}/ressources/anneau-d-akkadien/rendre" in ring
    # The Calm Emotions tile spends its two charges too, and is refused with one charge left.
    used = _post(client, f"/jeu/{cid}/ressources/anneau-d-akkadien/utiliser", {"amount": 2})
    assert _message(used)["undo"]["amount"] == 2
    assert re.search(rf'id="pool-detail-{cid}-anneau-d-akkadien"[^>]* hx-swap-oob', used.text)
    after = html.unescape(client.get("/joueur/actions").text)
    calm = _action_id(character, "Calm Emotions")
    record = re.search(rf'id="record-{calm}".*?</div>', after, re.S).group(0)
    assert "disabled" in record and "Not enough Anneau d'Akkadien left" in record
    _post(client, f"/jeu/{cid}/ressources/arcane-recovery/utiliser", {"amount": 1})
    empty = client.get("/joueur/actions").text
    assert 'data-empty-toast="No Arcane Recovery left."' in empty
    assert bare_numbers(empty) == []


def test_spellcasters_get_spells_first_in_collapsible_levels(
    client: TestClient, db: Session, lilith: Character
) -> None:
    login(client, "lilith")
    page = client.get("/joueur/actions").text
    assert page.index('id="group-spell"') < page.index('id="group-attack"')
    subgroups = re.findall(
        r'<details class="tile-subgroup" data-subgroup="([\w-]+)"( open)?>', page
    )
    # every sub-group starts closed (DM rule 2026-12-05: no « first one open »)
    assert subgroups == [("level-0", ""), ("level-1", "")]
    assert "1 spell</span>" in page
    assert len(re.findall(r'<li class="tile-cell" id="tile-\d+"', page)) == len(LILITH["actions"])

    make_character(db, "Brakka", make_user(db, "brakka"))
    fighter = copy.deepcopy(LILITH)
    fighter["character"] = "Brakka"
    fighter["sheet"]["class_level"] = "Paladin 3"
    fighter["actions"].append(
        {"type": "action", "name": "Alarm", "category": "Level 1 Spell, Ritual Only"}
    )
    import_dossier(db, fighter)
    client.cookies.clear()
    login(client, "brakka")
    page = client.get("/joueur/actions").text
    assert page.index('id="group-attack"') < page.index('id="group-spell"')
    keys = re.findall(r'data-subgroup="([\w-]+)"', page)
    assert keys == ["level-0", "level-1", "rituals"]
    rituals = page.split('data-subgroup="rituals"')[1].split("</details>")[0]
    assert "Alarm" in rituals and "Sleep" not in rituals


def test_consumables_show_how_many_are_left_and_can_grow(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    data = copy.deepcopy(LILITH)
    data["combat"]["resources"].append({"name": "Potion of Healing", "uses": 3})
    data["inventory"].append({"name": "Potion of Healing", "quantity": 3})
    data["actions"].append({"type": "bonus", "name": "Potion of Healing", "category": "Item"})
    import_dossier(db, data)
    db.refresh(character)
    cid = character.id
    login(client, "lilith")
    use = f"/jeu/{cid}/ressources/potion-of-healing/utiliser"
    add = f"/jeu/{cid}/ressources/potion-of-healing/rendre"

    drunk = _message(_post(client, use, {"amount": 1}))
    assert drunk["text"] == "Potion of Healing: 2 left." and drunk["undo"]["url"] == add
    page = html.unescape(client.get("/joueur/actions").text)
    chip = page.split("Items</h2>")[1].split("</section>")[0]
    assert "× 2" in chip and "/ 3" not in chip and 'class="pips"' not in chip
    sheet = re.search(rf'id="sheet-pool-{cid}-potion-of-healing".*?</dialog>', page, re.S)
    assert "You have <strong>2</strong>" in sheet.group(0) and ">Add 1</button>" in sheet.group(0)
    assert "Recharge" not in sheet.group(0)
    tile = re.search(
        rf'id="tile-{_action_id(character, "Potion of Healing")}".*?</li>', page, re.S
    ).group(0)
    assert "× 2" in tile and "2 / 3" not in tile
    fiche = html.unescape(client.get("/joueur/fiche").text)
    recap = re.search(rf'id="pl-res-{cid}-sheet".*?</section>', fiche, re.S).group(0)
    assert "× 2" in recap and "2 / 3" not in recap
    inventory = fiche.split('<span class="inventory__name">Potion of Healing')[1][:200]
    assert "× 2" in inventory
    resources = re.search(rf'id="sheet-resources-{cid}".*?</dialog>', fiche, re.S).group(0)
    potion = resources.split("Potion of Healing")[1][:900]
    assert "× 2" in potion and "Add 1" in potion

    # No rest refills a consumable; a found potion can take the count past the starting stock.
    _post(client, f"/jeu/{cid}/repos-long", {})
    _post(client, f"/jeu/{cid}/repos-court", {"hit_dice": 0})
    assert _state(db, character).resources_used["potion-of-healing"] == 1
    for expected in (3, 4, 5):
        assert _message(_post(client, add, {"amount": 1}))["text"] == (
            f"Potion of Healing: {expected} left."
        )
    assert _state(db, character).resources_used["potion-of-healing"] == -2
    assert "× 5" in html.unescape(client.get("/joueur/actions").text)
    _post(client, use, {"amount": 5})
    refused = _message(_post(client, use, {"amount": 1}))
    assert refused["kind"] == "error" and refused["text"] == "No Potion of Healing left."
    empty = html.unescape(client.get("/joueur/actions").text)
    assert 'data-empty-toast="No Potion of Healing left."' in empty and "× 0" in empty
    # A pool that recharges keeps « left / total ».
    assert "1 / 1" in empty.split("Limited-Use Features</h2>")[1].split("</section>")[0]


def test_armor_class_cases_show_on_actions_and_sheet(db: Session, client: TestClient) -> None:
    make_user(db, "maitre", Role.DM)
    make_character(db, "Lilith Akkadien", make_user(db, "lilith"))
    data = copy.deepcopy(LILITH)
    data["combat"]["armor_cases"] = [
        {"label": "With the test shield", "value": "15"},
        {"label": "Without the shield", "value": "13"},
    ]
    import_dossier(db, data)
    login(client, "lilith")
    for path in ("/joueur/actions", "/joueur/fiche"):
        page = client.get(path).text
        assert "Armor Class: With the test shield" in page, path
        assert "Armor Class: Without the shield" in page, path
        assert bare_numbers(page) == [], path


def test_no_armor_class_cases_by_default(lilith: Character, client: TestClient) -> None:
    login(client, "lilith")
    assert "armor-cases" not in client.get("/joueur/actions").text
