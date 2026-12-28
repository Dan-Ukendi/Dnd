"""The Spells page and preparation: seeding from the dossier, limits, allowances per class rule,
rests, DM override, re-imports, the Actions tiles that follow preparation, guards.

Every class and spell here is INVENTED (2024 shapes, made-up names): rules text never enters git.
"""

import copy
import html
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.models import Character, CharacterSpell, Role
from app.services.characters import spells as spell_rules
from app.services.characters.dossiers import import_dossier
from app.services.rules.rules_import import import_rules
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user


def _levels(prepared: int = 4) -> list[dict[str, Any]]:
    rows = []
    for level in range(1, 21):
        slots = [0] * 9
        slots[0] = 3
        if level >= 3:
            slots[1] = 2
        rows.append(
            {
                "level": level,
                "proficiency_bonus": 2,
                "cantrips": 2,
                "prepared_spells": prepared + (level - 3 if level > 3 else 0),
                "spell_slots": slots,
            }
        )
    return rows


def _spell(name: str, level: int, classes: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "level": level,
        "school": "Evocation",
        "casting_time": "Action",
        "range": "60 feet",
        "components": "V, S",
        "duration": "Instantaneous",
        "classes": classes,
        **extra,
    }


BOOK: dict[str, Any] = {
    "source": "Test Book",
    "spells": [
        _spell("Moss Spark", 0, ["Runekeeper", "Glyphwright"]),
        _spell(
            "Quiet Lantern",
            1,
            ["Runekeeper"],
            ritual=True,
            concentration=True,
            duration="Concentration, up to 1 minute",
        ),
        _spell("Bright Bolt", 1, ["Runekeeper"], save_or_attack="Wisdom save"),
        _spell("Stone Skin", 1, ["Runekeeper"], casting_time="Bonus Action"),
        _spell("Ember Ward", 2, ["Runekeeper"]),
        _spell("Far Step", 3, ["Runekeeper"]),
        _spell("Glass Shield", 1, ["Glyphwright"], casting_time="Reaction, when you are hit"),
        _spell("Paper Ward", 1, ["Glyphwright"], ritual=True),
        _spell("Ink Storm", 2, ["Glyphwright"]),
        _spell("Hex Song", 1, ["Hexsinger"]),
        _spell("Dirge", 1, ["Hexsinger"]),
    ],
    "classes": [
        {
            "name": "Runekeeper",
            "hit_die": 8,
            "spellcasting_ability": "Wisdom",
            "caster": "full",
            "preparation": {
                "list": "Runekeeper",
                "source": "class_list",
                "change": {"when": "long_rest", "count": 1},
                "max_spell_level": "spell_slots",
            },
            "levels": _levels(),
        },
        {
            "name": "Glyphwright",
            "hit_die": 6,
            "spellcasting_ability": "Intelligence",
            "caster": "full",
            "preparation": {
                "list": "Glyphwright",
                "source": "spellbook",
                "change": {"when": "long_rest", "count": "any"},
                "also_change": [
                    {
                        "when": "short_rest",
                        "count": 1,
                        "min_level": 5,
                        "feature": "Memorize Glyph",
                    }
                ],
                "ritual_from_spellbook": True,
                "max_spell_level": "spell_slots",
            },
            "levels": _levels(2),
        },
        {
            "name": "Hexsinger",
            "hit_die": 8,
            "spellcasting_ability": "Charisma",
            "caster": "full",
            "preparation": {
                "list": "Hexsinger",
                "source": "class_list",
                "change": {"when": "level_up", "count": 1},
                "max_spell_level": "spell_slots",
            },
            "levels": _levels(1),
        },
        {"name": "Brute", "hit_die": 12, "caster": "none", "levels": _levels()},
    ],
    "subclasses": [
        {
            "class": "Runekeeper",
            "name": "Circle of Ash",
            "always_prepared": [{"level": 3, "spells": ["Ember Ward"]}],
        }
    ],
}

SLOTS = [
    {"name": "Spell Slots (Level 1)", "uses": 3, "recharge": "Long Rest"},
    {"name": "Spell Slots (Level 2)", "uses": 2, "recharge": "Long Rest"},
]


def _dossier(name: str, class_level: str, actions: list[dict[str, Any]], **sheet: Any) -> dict:
    return {
        "character": name,
        "combat": {"hit_points": 20, "spell_save_dc": 13, "spell_attack": "+5", "resources": SLOTS},
        "actions": actions,
        "sheet": {"class_level": class_level, **sheet},
    }


def _act(name: str, category: str, kind: str = "action", **extra: Any) -> dict[str, Any]:
    return {"type": kind, "name": name, "category": category, **extra}


MIRA = _dossier(
    "Mira",
    "Runekeeper 3 (Circle of Ash)",
    [
        _act("Staff", "Attack", hit="+4", damage="1d6 Bludgeoning"),
        _act("Moss Spark", "Cantrip", uses="At Will"),
        _act("Quiet Lantern", "Level 1 Spell, Ritual", text="A lantern hums. [i]Mira's own.[/i]"),
        _act("Bright Bolt", "Level 1 Spell", text="A bolt of hand-written light."),
        _act("Ember Ward", "Level 2 Spell"),
        _act("Sea Song", "Level 1 Spell, Sea Lineage (always prepared)"),
    ],
)
GWEN = _dossier(
    "Gwen",
    "Glyphwright 3",
    [
        _act("Glass Shield", "Level 1 Spell", "reaction"),
        _act("Paper Ward", "Level 1 Spell, Ritual Only"),
    ],
    sections=[
        {
            "title": "Spellbook",
            "text": "[b]Spellbook, Level 1 (3)[/b]\n[ul][li][b]Glass Shield[/b] : notes.[/li]"
            "[li][b]Paper Ward[/b] (Ritual) : notes.[/li][/ul]\n\n"
            "[b]Spellbook, Level 2 (1)[/b]\n[ul][li][b]Ink Storm[/b]: notes.[/li][/ul]",
        }
    ],
)


@pytest.fixture
def rules(db: Session, tmp_path: Path) -> None:
    path = tmp_path / "book.json"
    path.write_text(json.dumps(BOOK), encoding="utf-8")
    import_rules(db, [path])


def _make(db: Session, login_name: str, dossier: dict[str, Any]) -> Character:
    character = make_character(db, dossier["character"], make_user(db, login_name))
    import_dossier(db, copy.deepcopy(dossier))
    return character


def _rows(db: Session, character: Character) -> dict[str, CharacterSpell]:
    db.expire_all()
    return {row.name: row for row in character.spells}


def _post(client: TestClient, path: str, data: dict[str, str], page: str) -> Any:
    token = csrf_token(client, page)
    return client.post(path, data={**data, "csrf_token": token}, follow_redirects=False)


# ------------------------------------------------------------------------------- seeding
def test_first_read_seeds_from_the_dossier_and_the_catalogue(db: Session, rules: None) -> None:
    mira = _make(db, "mira", MIRA)
    assert spell_rules.ensure_spells(db, mira)
    rows = _rows(db, mira)
    assert rows["Moss Spark"].level == 0
    assert rows["Quiet Lantern"].prepared and not rows["Quiet Lantern"].always_prepared
    assert rows["Bright Bolt"].prepared
    # the subclass table makes Ember Ward always prepared even though the dossier says nothing
    assert rows["Ember Ward"].always_prepared and not rows["Ember Ward"].prepared
    assert rows["Ember Ward"].source == "Circle of Ash"
    assert rows["Sea Song"].always_prepared and rows["Sea Song"].source == "Sea Lineage"
    assert spell_rules.prepared_keys(mira) == {"quiet-lantern", "bright-bolt"}
    assert not spell_rules.ensure_spells(db, mira)  # nothing new the second time


def test_wizard_spellbook_section_and_ritual_only(db: Session, rules: None) -> None:
    gwen = _make(db, "gwen", GWEN)
    spell_rules.ensure_spells(db, gwen)
    rows = _rows(db, gwen)
    assert rows["Glass Shield"].prepared and rows["Glass Shield"].in_spellbook
    assert rows["Paper Ward"].in_spellbook and not rows["Paper Ward"].prepared
    assert rows["Ink Storm"].in_spellbook and not rows["Ink Storm"].prepared


def test_two_first_reads_at_once_do_not_fail(db: Session, engine: Engine, rules: None) -> None:
    """Two pages of the same player load at once (Actions + the battle poll): both seed. The
    second commit meets the rows of the first and must answer, not raise."""
    mira = _make(db, "mira", MIRA)
    assert list(mira.spells) == [] and mira.spell_state is None  # loaded empty in this request
    with Session(engine) as other:
        first = other.get(Character, mira.id)
        assert first is not None
        assert spell_rules.seed_spells(other, first)
    spell_rules.seed_spells(db, mira)  # the second request: same seed, rows already there
    rows = _rows(db, mira)
    assert rows["Bright Bolt"].prepared
    assert len([row for row in mira.spells if row.name == "Bright Bolt"]) == 1


def test_reimport_keeps_choices_adds_new_actions_and_drops_removed_ones(
    db: Session, rules: None
) -> None:
    mira = _make(db, "mira", MIRA)
    spell_rules.ensure_spells(db, mira)
    spell_rules.grant_allowance(mira, count=1, source="dm")
    spell_rules.unprepare(db, mira, "bright-bolt")
    spell_rules.prepare(db, mira, "stone-skin")
    db.commit()
    changed = copy.deepcopy(MIRA)
    changed["actions"] = [a for a in changed["actions"] if a["name"] != "Quiet Lantern"]
    changed["actions"].append(_act("Far Step", "Level 3 Spell"))
    import_dossier(db, changed)
    spell_rules.ensure_spells(db, mira)
    rows = _rows(db, mira)
    assert rows["Stone Skin"].prepared  # the player's choice stays
    assert not rows["Bright Bolt"].prepared
    assert "Quiet Lantern" not in rows  # its action left the dossier
    assert rows["Far Step"].prepared  # a new action of the dossier


# ----------------------------------------------------------------------- limits and allowances
def test_long_rest_opens_one_change_for_a_long_rest_count_class(db: Session, rules: None) -> None:
    mira = _make(db, "mira", MIRA)
    spell_rules.ensure_spells(db, mira)
    with pytest.raises(spell_rules.SpellError) as closed:
        spell_rules.prepare(db, mira, "stone-skin")
    assert closed.value.code == "closed"
    assert spell_rules.on_long_rest(db, mira)
    allowance = spell_rules.allowance_of(mira)
    assert allowance.open and not allowance.any and allowance.left == 1
    spell_rules.prepare(db, mira, "stone-skin")  # 3 / 4 prepared: room left, one change used
    with pytest.raises(spell_rules.SpellError) as used:
        spell_rules.prepare(db, mira, "far-step")
    assert used.value.code in {"no_changes", "not_available"}
    spell_rules.unprepare(db, mira, "stone-skin")  # giving it back gives the change back
    assert spell_rules.allowance_of(mira).left == 1


def test_limit_is_the_class_table(db: Session, rules: None) -> None:
    hexa = _make(db, "hexa", _dossier("Hexa", "Hexsinger 1", [_act("Hex Song", "Level 1 Spell")]))
    spell_rules.ensure_spells(db, hexa)
    spell_rules.grant_allowance(hexa, any_number=True)
    with pytest.raises(spell_rules.SpellError) as full:
        spell_rules.prepare(db, hexa, "dirge")  # Prepared Spells 1 at level 1
    assert full.value.code == "full"
    with pytest.raises(spell_rules.SpellError) as level:
        spell_rules.prepare(db, hexa, "far-step")  # not on the list, no Level 3 slot
    assert level.value.code == "not_available"
    spell_rules.prepare(db, hexa, "dirge", dm=True)  # the DM is never limited
    assert spell_rules.prepared_keys(hexa) == {"hex-song", "dirge"}


def test_any_change_and_short_rest_rule_for_a_spellbook_class(db: Session, rules: None) -> None:
    gwen = _make(db, "gwen", GWEN)
    spell_rules.ensure_spells(db, gwen)
    with pytest.raises(spell_rules.SpellError) as outside:
        spell_rules.grant_allowance(gwen, any_number=True)
        spell_rules.prepare(db, gwen, "bright-bolt")  # not in her Spellbook
    assert outside.value.code == "not_available"
    spell_rules.close_allowance(gwen)
    assert spell_rules.on_short_rest(db, gwen) is None  # Memorize Glyph needs level 5
    spell_rules.on_long_rest(db, gwen)
    assert spell_rules.allowance_of(gwen).any
    spell_rules.prepare(db, gwen, "ink-storm")  # 2 / 2
    with pytest.raises(spell_rules.SpellError) as full:
        spell_rules.prepare(db, gwen, "paper-ward")
    assert full.value.code == "full"
    gwen.profile.combat = {**gwen.profile.combat, "sheet": {"class_level": "Glyphwright 5"}}
    spell_rules.close_allowance(gwen)
    assert spell_rules.on_short_rest(db, gwen)
    assert spell_rules.allowance_of(gwen).left == 1


def test_level_up_classes_change_nothing_on_a_long_rest(db: Session, rules: None) -> None:
    hex_ = _make(db, "hexa", _dossier("Hexa", "Hexsinger 1", [_act("Hex Song", "Level 1 Spell")]))
    spell_rules.ensure_spells(db, hex_)
    assert spell_rules.on_long_rest(db, hex_) is None
    assert not spell_rules.allowance_of(hex_).open
    spell_rules.grant_allowance(hex_, count=1, source="level_up")  # what stage 3 calls
    spell_rules.unprepare(db, hex_, "hex-song")
    spell_rules.prepare(db, hex_, "dirge")
    assert spell_rules.prepared_keys(hex_) == {"dirge"}


def test_casting_closes_a_rest_allowance(db: Session, rules: None) -> None:
    mira = _make(db, "mira", MIRA)
    spell_rules.on_long_rest(db, mira)
    spell_rules.on_cast(mira)
    assert not spell_rules.allowance_of(mira).open
    spell_rules.grant_allowance(mira, count=1, source="level_up")
    spell_rules.on_cast(mira)
    assert spell_rules.allowance_of(mira).open


def test_add_spell_for_level_up(db: Session, rules: None) -> None:
    gwen = _make(db, "gwen", GWEN)
    row = spell_rules.add_spell(db, gwen, "Moss Spark", source="Glyphwright")
    assert row.level == 0
    book = spell_rules.add_spell(db, gwen, "Bright Bolt", spellbook=True)
    assert book.in_spellbook and not book.prepared and book.origin == "level_up"
    always = spell_rules.add_spell(db, gwen, "Bright Bolt", always_prepared=True, source="Feat")
    assert always.id == book.id and always.always_prepared and always.in_spellbook
    with pytest.raises(spell_rules.SpellError):
        spell_rules.add_spell(db, gwen, "Nowhere Spell")


def test_non_caster_and_unknown_class(db: Session, rules: None) -> None:
    brute = _make(db, "brute", _dossier("Brute", "Brute 3", [_act("Axe", "Attack", hit="+5")]))
    assert not spell_rules.ensure_spells(db, brute)
    assert brute.spell_state is None
    odd = _make(db, "odd", _dossier("Odd", "Mystic 2 / Brute 1", [_act("Spark", "Cantrip")]))
    assert spell_rules.ensure_spells(db, odd)
    caster = spell_rules.caster_of(db, odd)
    assert not caster.resolved and caster.multiclass


# ---------------------------------------------------------------------------------- pages
def test_player_page_shows_everything_and_changes_after_a_long_rest(
    db: Session, client: TestClient, rules: None
) -> None:
    mira = _make(db, "mira", MIRA)
    login(client, "mira")
    page = client.get("/joueur/sorts")
    assert page.status_code == 200
    text = html.unescape(page.text)
    for word in (
        "Runekeeper 3 · Circle of Ash",
        "Spell Save DC",
        "Prepared Spells",
        "Always Prepared",
        "Sea Lineage",
        "Runekeeper Spells",
        "when you finish a Long Rest",
        "A bolt of hand-written light.",
        "Wisdom",
    ):
        assert word in text, word
    assert "<details open" not in page.text
    assert bare_numbers(page.text) == []
    assert "/grimoire/preparer" not in page.text  # closed: no buttons
    assert "/grimoire/retirer" not in page.text
    assert "/joueur/sorts" in client.get("/joueur/actions").text
    assert "/joueur/sorts" in client.get("/joueur/fiche").text

    response = _post(client, f"/jeu/{mira.id}/repos-long", {}, "/joueur/fiche")
    assert response.status_code == 303
    response = _post(
        client, f"/jeu/{mira.id}/grimoire/preparer", {"spell": "stone-skin"}, "/joueur/sorts"
    )
    assert response.status_code == 303 and response.headers["location"] == "/joueur/sorts"
    db.expire_all()
    assert "stone-skin" in spell_rules.prepared_keys(mira)
    tiles = client.get("/joueur/actions").text
    assert "Stone Skin" in tiles  # no dossier action: built from the rules database
    assert re.search(r"/jeu/\d+/grimoire/lancer/\d+", tiles)
    done = _post(client, f"/jeu/{mira.id}/grimoire/terminer", {}, "/joueur/sorts")
    db.expire_all()
    assert done.status_code == 303 and not spell_rules.allowance_of(mira).open


def test_actions_follow_preparation_and_catalogue_tiles_cast(
    db: Session, client: TestClient, rules: None
) -> None:
    mira = _make(db, "mira", MIRA)
    login(client, "mira")
    client.get("/joueur/sorts")
    spell_rules.grant_allowance(mira, any_number=True)
    spell_rules.unprepare(db, mira, "bright-bolt")
    row = spell_rules.prepare(db, mira, "stone-skin")
    db.commit()
    page = client.get("/joueur/actions").text
    assert "Bright Bolt" not in page
    assert f'id="tile-spell-{row.id}"' in page
    bolt = next(a for a in mira.actions if a.name == "Bright Bolt")
    refused = _post(
        client, f"/jeu/{mira.id}/sorts/{bolt.id}", {"option": "slot:sort-1"}, "/joueur/actions"
    )
    assert refused.status_code == 303
    cast = client.post(
        f"/jeu/{mira.id}/grimoire/lancer/{row.id}",
        data={"option": "slot:sort-1", "csrf_token": csrf_token(client, "/joueur/actions")},
        headers={"HX-Request": "true"},
    )
    assert cast.status_code == 200
    message = json.loads(cast.headers["HX-Trigger"])["play-message"]
    assert message["kind"] == "success" and "Stone Skin" in message["text"]
    db.expire_all()
    assert mira.play_state.slots_used["sort-1"] == 1


def test_spellbook_ritual_stays_castable_as_a_ritual(
    db: Session, client: TestClient, rules: None
) -> None:
    _make(db, "gwen", GWEN)
    login(client, "gwen")
    page = client.get("/joueur/actions").text
    assert "Paper Ward" in page and "Ritual Only" in page
    spells = client.get("/joueur/sorts").text
    assert "Spellbook" in spells and "Ink Storm" in spells


def test_dm_overrides_and_reopens(db: Session, client: TestClient, rules: None) -> None:
    make_user(db, "maitre", Role.DM)
    mira = _make(db, "mira", MIRA)
    login(client, "maitre")
    page = client.get(f"/mj/personnages/{mira.id}/sorts")
    assert page.status_code == 200 and "Player's Changes" in page.text
    assert "<details open" not in page.text
    back = f"/mj/personnages/{mira.id}/sorts"
    response = _post(client, f"/jeu/{mira.id}/grimoire/preparer", {"spell": "far-step"}, back)
    assert response.headers["location"] == back
    db.expire_all()
    assert "far-step" in spell_rules.prepared_keys(mira)  # the DM bypasses limits
    _post(client, f"{back}/ajouter", {"name": "Dirge", "kind": "always", "source": "Boon"}, back)
    rows = _rows(db, mira)
    assert rows["Dirge"].always_prepared and rows["Dirge"].origin == "dm"
    _post(client, f"{back}/{rows['Dirge'].id}/supprimer", {}, back)
    assert "Dirge" not in _rows(db, mira)
    _post(client, f"{back}/permission", {"count": "2"}, back)
    db.expire_all()
    allowance = spell_rules.allowance_of(mira)
    assert allowance.open and allowance.left == 2 and allowance.source == "dm"
    _post(client, f"{back}/permission", {"count": "0"}, back)
    db.expire_all()
    assert not spell_rules.allowance_of(mira).open


def test_guards(db: Session, client: TestClient, other_client: TestClient, rules: None) -> None:
    mira = _make(db, "mira", MIRA)
    _make(db, "brute", _dossier("Brute", "Brute 3", [_act("Axe", "Attack", hit="+5")]))
    login(client, "brute")
    assert client.get("/joueur/sorts").status_code == 404  # non-caster
    assert "/joueur/sorts" not in client.get("/joueur/actions").text
    response = _post(
        client, f"/jeu/{mira.id}/grimoire/preparer", {"spell": "stone-skin"}, "/joueur/fiche"
    )
    assert response.status_code == 404  # another player's character
    assert client.get(f"/mj/personnages/{mira.id}/sorts").status_code == 404
    assert other_client.get("/joueur/sorts", follow_redirects=False).status_code == 303
