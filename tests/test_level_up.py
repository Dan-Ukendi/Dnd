"""Level Up: the DM grants a level, the player makes its choices, Confirm applies them to the
profile, the actions and the spells; re-imports replay it, the DM can undo it; guards.

Every class, feat, option and spell here is INVENTED (2024 shapes, made-up names): rules text
never enters git.
"""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Character, CharacterLevelUp, Role
from app.services.characters import level_up
from app.services.characters import spells as spell_rules
from app.services.characters.dossiers import import_dossier
from app.services.rules.rules_import import import_rules
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user


def _slots(level: int) -> list[int]:
    slots = [0] * 9
    slots[0] = 3
    if level >= 3:
        slots[1] = 2
    if level >= 5:
        slots[2] = 2
    return slots


def _caster_levels(cantrips_at_4: int = 3) -> list[dict[str, Any]]:
    return [
        {
            "level": level,
            "proficiency_bonus": 2 if level < 5 else 3,
            "cantrips": 2 if level < 4 else cantrips_at_4,
            "prepared_spells": level + 1,
            "spell_slots": _slots(level),
            "counters": {"Hexes": "2" if level < 4 else "3"},
        }
        for level in range(1, 21)
    ]


def _spell(name: str, level: int, classes: list[str], **extra: Any) -> dict[str, Any]:
    return {"name": name, "level": level, "school": "Evocation", "classes": classes, **extra}


ASI = {
    "name": "Ability Score Improvement",
    "level": 4,
    "choices": [{"key": "feat", "kind": "feat", "count": 1, "categories": ["general"]}],
}

BOOK: dict[str, Any] = {
    "source": "Test Book",
    "spells": [
        _spell("Moss Spark", 0, ["Runekeeper", "Glyphwright"]),
        _spell("Sun Mote", 0, ["Runekeeper", "Glyphwright"]),
        _spell("Quiet Lantern", 1, ["Runekeeper", "Glyphwright"]),
        _spell("Bright Bolt", 1, ["Runekeeper"]),
        _spell("Stone Skin", 1, ["Runekeeper"]),
        _spell("Ember Ward", 2, ["Runekeeper", "Glyphwright"]),
        _spell("Ink Storm", 2, ["Glyphwright"]),
        _spell("Paper Ward", 1, ["Glyphwright"]),
        _spell("Far Step", 3, ["Runekeeper"]),
        _spell("Hex Bolt", 0, ["Hexsinger"]),
        _spell("Wail", 0, ["Hexsinger"]),
        _spell("Hum", 0, ["Hexsinger"]),
        _spell("Hex Song", 1, ["Hexsinger"]),
        _spell("Dirge", 1, ["Hexsinger"]),
        _spell("Lament", 2, ["Hexsinger"]),
    ],
    "classes": [
        {
            "name": "Brute",
            "hit_die": 12,
            "hp_level_1": 12,
            "hp_per_level": 7,
            "saving_throws": ["Strength", "Constitution"],
            "caster": "none",
            "counters": ["Fury"],
            "levels": [
                {
                    "level": level,
                    "proficiency_bonus": 2 if level < 5 else 3,
                    "counters": {"Fury": "3" if level < 5 else "4"},
                }
                for level in range(1, 21)
            ],
            "features": [
                {
                    "name": "Fury",
                    "level": 1,
                    "action_cost": "bonus_action",
                    "recharge": "long_rest",
                },
                {
                    "name": "Old Tongues",
                    "level": 2,
                    "choices": [
                        {"key": "tongue", "kind": "language", "count": 1},
                        {"key": "relic", "kind": "crafted_item", "count": 1},
                    ],
                },
                {
                    "name": "Brute Path",
                    "level": 3,
                    "choices": [{"key": "subclass", "kind": "subclass", "count": 1}],
                },
                ASI,
                {"name": "Extra Swing", "level": 5},
            ],
        },
        {
            "name": "Runekeeper",
            "hit_die": 8,
            "hp_per_level": 5,
            "spellcasting_ability": "Wisdom",
            "caster": "full",
            "preparation": {
                "list": "Runekeeper",
                "source": "class_list",
                "change": {"when": "long_rest", "count": 1},
            },
            "levels": _caster_levels(),
        },
        {
            "name": "Glyphwright",
            "hit_die": 6,
            "hp_per_level": 4,
            "spellcasting_ability": "Intelligence",
            "caster": "full",
            "preparation": {
                "list": "Glyphwright",
                "source": "spellbook",
                "spellbook": {"per_level": 2},
                "cantrips": {"replace": {"when": "level_up", "count": 1}},
                "change": {"when": "long_rest", "count": "any"},
            },
            "levels": _caster_levels(),
        },
        {
            "name": "Hexsinger",
            "hit_die": 8,
            "hp_per_level": 5,
            "spellcasting_ability": "Charisma",
            "caster": "full",
            "counters": ["Hexes"],
            "preparation": {
                "list": "Hexsinger",
                "source": "class_list",
                "cantrips": {"replace": {"when": "level_up", "count": 1}},
                "change": {"when": "level_up", "count": 1},
            },
            "levels": _caster_levels(cantrips_at_4=2),
            "features": [
                {
                    "name": "Hexes",
                    "level": 1,
                    "choices": [
                        {
                            "key": "hexes",
                            "kind": "option",
                            "group": "hex",
                            "count_column": "Hexes",
                            "replace": {"when": "level_up", "count": 1},
                        }
                    ],
                }
            ],
        },
    ],
    "subclasses": [
        {
            "class": "Brute",
            "name": "Path of Stone",
            "feature_levels": [3],
            "features": [{"name": "Stone Hide", "level": 3}],
        },
        {
            "class": "Brute",
            "name": "Path of Ire",
            "display_name": "Path of Wrath",
            "feature_levels": [3],
            "features": [{"name": "Ire Unleashed", "level": 3}],
        },
    ],
    "feats": [
        {
            "name": "Ability Score Improvement",
            "category": "general",
            "prerequisites": {"min_level": 4},
            "repeatable": True,
            "ability_increase": {"mode": "plus_2_one_or_plus_1_two", "cap": 20},
        },
        {"name": "Stout Heart", "category": "general", "prerequisites": {"min_level": 4}},
    ],
    "options": [
        {"group": "hex", "name": "Hex of Ash", "class": "Hexsinger"},
        {"group": "hex", "name": "Hex of Brine", "class": "Hexsinger"},
        {"group": "hex", "name": "Hex of Cinders", "class": "Hexsinger"},
    ],
}


def _ability(label: str, score: int, save_proficient: bool = False, pb: int = 2) -> dict:
    modifier = (score - 10) // 2
    save = modifier + (pb if save_proficient else 0)
    return {
        "label": label,
        "score": str(score),
        "modifier": f"{modifier:+d}",
        "save": f"{save:+d}",
        "save_proficient": save_proficient,
    }


def _dossier(
    name: str,
    class_level: str,
    *,
    hit_points: int,
    hit_dice: str,
    scores: dict[str, int],
    saves: tuple[str, ...] = (),
    skills: list[dict[str, Any]] | None = None,
    actions: list[dict[str, Any]] | None = None,
    resources: list[dict[str, Any]] | None = None,
    sections: list[dict[str, Any]] | None = None,
    **combat: Any,
) -> dict[str, Any]:
    return {
        "character": name,
        "combat": {
            "hit_points": hit_points,
            "hit_dice": hit_dice,
            "constitution_modifier": f"{(scores['Constitution'] - 10) // 2:+d}",
            "resources": resources or [],
            **combat,
        },
        "actions": actions or [],
        "sheet": {
            "class_level": class_level,
            "proficiency_bonus": "+2",
            "abilities": [_ability(k, v, k in saves) for k, v in scores.items()],
            "skills": skills or [],
            "sections": sections or [],
        },
    }


SCORES = {
    "Strength": 16,
    "Dexterity": 12,
    "Constitution": 14,
    "Intelligence": 10,
    "Wisdom": 10,
    "Charisma": 8,
}


def _brute(level: int = 3, subclass: str = " (Path of Stone)") -> dict[str, Any]:
    return _dossier(
        "Bran",
        f"Brute {level}{subclass if level >= 3 else ''}",
        hit_points=30,
        hit_dice=f"{level}d12",
        scores=SCORES,
        saves=("Strength", "Constitution"),
        skills=[
            {"label": "Athletics", "ability": "STR", "bonus": "+5", "proficient": True},
            {"label": "Stealth", "ability": "DEX", "bonus": "+1", "proficient": False},
        ],
        actions=[
            {
                "type": "action",
                "name": "Greataxe",
                "category": "Attack",
                "hit": "+5",
                "damage": "1d12 + 3 Slashing",
            }
        ],
        resources=[{"name": "Fury", "uses": 3, "recharge": "Long Rest"}],
        sections=[{"title": "Brute", "text": "[ul][li][b]Fury[/b][/li][/ul]"}],
    )


def _caster(name: str, class_level: str, actions: list[dict[str, Any]], **extra: Any) -> dict:
    scores = {**SCORES, "Wisdom": 16, "Intelligence": 16, "Charisma": 16}
    return _dossier(
        name,
        class_level,
        hit_points=20,
        hit_dice="3d8",
        scores=scores,
        actions=actions,
        resources=[
            {"name": "Spell Slots (Level 1)", "uses": 3, "recharge": "Long Rest"},
            {"name": "Spell Slots (Level 2)", "uses": 2, "recharge": "Long Rest"},
        ],
        spell_save_dc=13,
        spell_attack="+5",
        **extra,
    )


def _spell_act(name: str, category: str) -> dict[str, Any]:
    return {"type": "action", "name": name, "category": category}


MIRA = _caster(
    "Mira",
    "Runekeeper 3",
    [
        _spell_act("Moss Spark", "Cantrip"),
        _spell_act("Quiet Lantern", "Level 1 Spell"),
        _spell_act("Bright Bolt", "Level 1 Spell"),
        _spell_act("Ember Ward", "Level 2 Spell"),
    ],
)
HESTER = _caster(
    "Hester",
    "Hexsinger 3",
    [
        _spell_act("Hex Bolt", "Cantrip"),
        _spell_act("Wail", "Cantrip"),
        _spell_act("Hex Song", "Level 1 Spell"),
    ],
    sections=[
        {
            "title": "Hexsinger",
            "text": "[ul][li][b]Hex of Ash[/b][/li][li][b]Hex of Brine[/b][/li][/ul]",
        }
    ],
)
GWEN = _caster(
    "Gwen",
    "Glyphwright 3",
    [
        _spell_act("Moss Spark", "Cantrip"),
        _spell_act("Quiet Lantern", "Level 1 Spell"),
    ],
    sections=[
        {
            "title": "Spellbook",
            "text": "[b]Spellbook, Level 1 (2)[/b]\n[ul][li][b]Quiet Lantern[/b][/li]"
            "[li][b]Paper Ward[/b][/li][/ul]",
        }
    ],
)


@pytest.fixture
def rules(db: Session, tmp_path: Path) -> None:
    path = tmp_path / "book.json"
    path.write_text(json.dumps(BOOK), encoding="utf-8")
    import_rules(db, [path])
    db.commit()


def _make(db: Session, login_name: str, dossier: dict[str, Any]) -> Character:
    character = make_character(db, dossier["character"], make_user(db, login_name))
    import_dossier(db, copy.deepcopy(dossier))
    return character


def _combat(db: Session, character: Character) -> dict[str, Any]:
    db.expire_all()
    return character.profile.combat


def _sheet_ability(combat: dict[str, Any], label: str) -> dict[str, Any]:
    return next(a for a in combat["sheet"]["abilities"] if a["label"] == label)


def _default(step: level_up.Step) -> dict[str, list[str]]:
    if step.form == "hp":
        return {"method": ["fixed"]}
    if step.form == "pick":
        return {"pick": [o.value for o in step.options[: step.count]]}
    if step.form == "asi":
        return {"pick": [step.options[0].value] * step.count}
    if step.form == "text":
        return {"text": [f"Name {n}" for n in range(step.count)]}
    if step.form == "decide":
        return {"note": "A relic agreed at the table"}
    return {}


def _answer_all(
    db: Session, character: Character, answers: dict[str, dict[str, list[str]]] | None = None
) -> level_up.Plan:
    """Answer every step (the given ones by title, the rest with defaults), nested ones too."""
    answers = answers or {}
    for _round in range(40):
        plan = level_up.build_plan(db, character)
        if not plan.missing:
            return plan
        step = plan.missing[0]  # one at a time: an answer can open or close later steps
        level_up.save_answer(db, character, step.id, answers.get(step.title) or _default(step))
    raise AssertionError("steps never ended")


def _level_up(
    db: Session, character: Character, answers: dict[str, dict[str, list[str]]] | None = None
) -> CharacterLevelUp:
    level_up.grant(db, character)
    _answer_all(db, character, answers)
    record = level_up.complete(db, character, by="player")
    db.commit()
    return record


# ------------------------------------------------------------------------- non-caster / ASI
def test_asi_level_recomputes_the_numbers(db: Session, rules: None) -> None:
    bran = _make(db, "bran", _brute(3))
    level_up.grant(db, bran)
    plan = _answer_all(db, bran, {"Ability Score Increase": {"pick": ["str", "str"]}})
    titles = [step.title for step in plan.steps]
    assert titles[0] == "Hit Points"
    assert "Ability Score Improvement" in titles and "Ability Score Increase" in titles
    feat_step = next(s for s in plan.steps if s.title == "Ability Score Improvement")
    assert [o.value for o in feat_step.options] == ["Ability Score Improvement", "Stout Heart"]
    preview = level_up.preview(db, bran, plan)
    assert ("Hit Point Maximum", "from 30 to 39") in preview.changes
    level_up.complete(db, bran, by="player")
    db.commit()
    combat = _combat(db, bran)
    assert combat["sheet"]["class_level"] == "Brute 4 (Path of Stone)"
    assert combat["stats"]["hit_points"] == "39"  # 30 + fixed 7 + Constitution +2
    assert combat["stats"]["hit_dice"] == "4d12"
    strength = _sheet_ability(combat, "Strength")
    assert (strength["score"], strength["modifier"], strength["save"]) == ("18", "+4", "+6")
    athletics = next(s for s in combat["sheet"]["skills"] if s["label"] == "Athletics")
    assert athletics["bonus"] == "+6"
    axe = next(a for a in bran.actions if a.name == "Greataxe")
    assert axe.hit == "+6" and axe.damage == "1d12 + 4 Slashing"
    record = level_up.last_done(bran)
    assert record is not None and record.status == "done" and record.changes


def test_ability_score_increase_respects_the_cap(db: Session, rules: None) -> None:
    dossier = _brute(3)
    dossier["sheet"]["abilities"][0] = _ability("Strength", 19, True)
    bran = _make(db, "bran", dossier)
    level_up.grant(db, bran)
    plan = _answer_all(db, bran, {"Ability Score Increase": {"pick": ["con", "con"]}})
    asi = next(s for s in plan.steps if s.form == "asi")
    with pytest.raises(level_up.LevelUpError) as error:
        level_up.save_answer(db, bran, asi.id, {"pick": ["str", "str"]})
    assert error.value.code == "cap"  # 19 + 2 would pass 20
    level_up.save_answer(db, bran, asi.id, {"pick": ["str", "con"]})
    level_up.complete(db, bran, by="player")
    db.commit()
    combat = _combat(db, bran)
    assert _sheet_ability(combat, "Strength")["score"] == "20"
    assert _sheet_ability(combat, "Constitution")["modifier"] == "+2"  # 14 -> 15


def test_level_five_raises_the_proficiency_bonus_and_counters(db: Session, rules: None) -> None:
    bran = _make(db, "bran", _brute(4))
    level_up.grant(db, bran)
    plan = _answer_all(db, bran)
    assert [s.title for s in plan.steps] == ["Hit Points"]  # a level with no choice
    gains = {g.label: g.value for g in plan.gains}
    assert gains["Proficiency Bonus"] == "from +2 to +3"
    assert gains["Fury"] == "from 3 to 4"
    level_up.complete(db, bran, by="player")
    db.commit()
    combat = _combat(db, bran)
    assert combat["sheet"]["proficiency_bonus"] == "+3"
    assert _sheet_ability(combat, "Strength")["save"] == "+6"
    assert next(r for r in combat["resources"] if r["name"] == "Fury")["uses"] == "4"
    assert next(a for a in bran.actions if a.name == "Greataxe").hit == "+6"
    assert "Extra Swing" in json.dumps(combat["sheet"]["sections"])


def test_hit_points_typed_or_fixed(db: Session, rules: None) -> None:
    bran = _make(db, "bran", _brute(4))
    level_up.grant(db, bran)
    step = level_up.build_plan(db, bran).steps[0]
    with pytest.raises(level_up.LevelUpError) as error:
        level_up.save_answer(db, bran, step.id, {"method": ["roll"], "roll": ["13"]})
    assert error.value.code == "bad_roll"  # a d12 never shows 13
    level_up.save_answer(db, bran, step.id, {"method": ["roll"], "roll": ["10"]})
    level_up.complete(db, bran, by="player")
    db.commit()
    assert _combat(db, bran)["stats"]["hit_points"] == "42"  # 30 + 10 + 2


def test_subclass_level_text_and_decide_steps(db: Session, rules: None) -> None:
    bran = _make(db, "bran", _brute(1))
    level_up.grant(db, bran)
    plan = level_up.build_plan(db, bran)
    assert sorted(s.form for s in plan.steps) == ["decide", "hp", "text"]
    _answer_all(db, bran)
    level_up.complete(db, bran, by="player")
    db.commit()
    level_up.grant(db, bran)
    plan = level_up.build_plan(db, bran)
    subclass = next(s for s in plan.steps if s.title == "Subclass")
    assert {o.label for o in subclass.options} == {"Path of Wrath", "Path of Stone"}
    level_up.save_answer(db, bran, subclass.id, {"pick": ["Path of Ire"]})
    plan = _answer_all(db, bran)
    assert plan.subclass is not None and plan.subclass.label == "Path of Wrath"
    assert any("Ire Unleashed" in g.value for g in plan.gains)
    level_up.complete(db, bran, by="player")
    db.commit()
    combat = _combat(db, bran)
    assert combat["sheet"]["class_level"] == "Brute 3 (Path of Wrath)"
    text = json.dumps(combat["sheet"]["sections"])
    assert "Name 0" in text and "decided with the DM" in text


# -------------------------------------------------------------------------------- casters
def test_prepared_caster_gets_a_cantrip_and_a_prepared_spell(db: Session, rules: None) -> None:
    mira = _make(db, "mira", MIRA)
    level_up.grant(db, mira)
    plan = level_up.build_plan(db, mira)
    titles = [s.title for s in plan.steps]
    assert titles == ["Hit Points", "New Cantrips", "New Prepared Spells"]
    cantrips = plan.step("class:cantrips")
    assert [o.value for o in cantrips.options] == ["Sun Mote"]
    prepared = plan.step("class:prepared")
    assert "Bright Bolt" not in [o.value for o in prepared.options]  # already prepared
    _answer_all(db, mira, {"New Prepared Spells": {"pick": ["Stone Skin"]}})
    level_up.complete(db, mira, by="player")
    db.commit()
    db.expire_all()
    rows = {row.name: row for row in mira.spells}
    assert rows["Sun Mote"].level == 0 and rows["Sun Mote"].origin == "level_up"
    assert rows["Stone Skin"].prepared
    assert not spell_rules.allowance_of(mira).open  # a Long Rest class opens nothing


def test_level_up_change_caster_replaces_and_opens_the_swap(db: Session, rules: None) -> None:
    hester = _make(db, "hester", HESTER)
    level_up.grant(db, hester)
    plan = level_up.build_plan(db, hester)
    more = next(s for s in plan.steps if s.id.endswith(":more"))
    assert [o.value for o in more.options] == ["Hex of Cinders"]
    replace = next(s for s in plan.steps if s.id.endswith("hexes:replace"))
    assert {o.value for o in replace.drops} == {"Hex of Ash", "Hex of Brine"}
    cantrip_swap = plan.step("class:cantrip-replace")
    assert {o.value for o in cantrip_swap.drops} == {"Hex Bolt", "Wail"}
    assert [o.value for o in cantrip_swap.options] == ["Hum"]
    with pytest.raises(level_up.LevelUpError):
        level_up.save_answer(db, hester, cantrip_swap.id, {"drop": ["Wail"], "take": ["Nope"]})
    _answer_all(
        db,
        hester,
        {
            "Replace a Cantrip": {"drop": ["Wail"], "take": ["Hum"]},
            "New Prepared Spells": {"pick": ["Dirge"]},
        },
    )
    assert any(g.label == "Spell Swap" for g in level_up.build_plan(db, hester).gains)
    level_up.complete(db, hester, by="player")
    db.commit()
    db.expire_all()
    names = {row.name for row in hester.spells}
    assert "Hum" in names and "Wail" not in names and "Dirge" in names
    allowance = spell_rules.allowance_of(hester)
    assert allowance.open and allowance.source == "level_up"
    assert "Hex of Cinders" in json.dumps(hester.profile.combat["sheet"]["sections"])


def test_spellbook_level_adds_two_spells(db: Session, rules: None) -> None:
    gwen = _make(db, "gwen", GWEN)
    level_up.grant(db, gwen)
    plan = level_up.build_plan(db, gwen)
    book = plan.step("class:spellbook")
    assert book is not None and book.count == 2
    values = [o.value for o in book.options]
    assert "Quiet Lantern" not in values and "Ink Storm" in values and "Far Step" not in values
    level_up.save_answer(db, gwen, book.id, {"pick": ["Ink Storm", "Ember Ward"]})
    prepared = level_up.build_plan(db, gwen).step("class:prepared")
    assert {"Ink Storm", "Ember Ward", "Paper Ward"} <= {o.value for o in prepared.options}
    _answer_all(db, gwen, {"New Prepared Spells": {"pick": ["Ink Storm"]}})
    level_up.complete(db, gwen, by="dm")
    db.commit()
    db.expire_all()
    rows = {row.name: row for row in gwen.spells}
    assert rows["Ink Storm"].in_spellbook and rows["Ink Storm"].prepared
    assert rows["Ember Ward"].in_spellbook and not rows["Ember Ward"].prepared


# --------------------------------------------------------------------------- flow and undo
def test_resume_mid_flow_and_complete_needs_every_step(db: Session, rules: None) -> None:
    mira = _make(db, "mira", MIRA)
    record = level_up.grant(db, mira)
    assert record.status == "pending"
    plan = level_up.build_plan(db, mira)
    level_up.save_answer(db, mira, plan.steps[0].id, {"method": ["fixed"]})
    db.commit()
    db.expire_all()
    plan = level_up.build_plan(db, mira)
    assert plan.record.status == "in_progress"
    assert plan.steps[0].done and len(plan.missing) == 2
    with pytest.raises(level_up.LevelUpError) as error:
        level_up.complete(db, mira, by="player")
    assert error.value.code == "incomplete"
    with pytest.raises(level_up.LevelUpError) as error:
        level_up.grant(db, mira)
    assert error.value.code == "open"


def test_undo_puts_everything_back(db: Session, rules: None) -> None:
    hester = _make(db, "hester", HESTER)
    spell_rules.ensure_spells(db, hester)
    db.commit()
    before_combat = copy.deepcopy(hester.profile.combat)
    before_actions = sorted(a.name for a in hester.actions)
    before_spells = {(r.name, r.prepared) for r in hester.spells}
    _level_up(db, hester, {"Replace a Cantrip": {"drop": ["Wail"], "take": ["Hum"]}})
    db.expire_all()
    assert spell_rules.allowance_of(hester).open
    level_up.undo_last(db, hester)
    db.commit()
    db.expire_all()
    assert hester.profile.combat == before_combat
    assert sorted(a.name for a in hester.actions) == before_actions  # « Wail » is back
    assert {(r.name, r.prepared) for r in hester.spells} == before_spells
    assert not spell_rules.allowance_of(hester).open
    assert hester.level_ups == []
    with pytest.raises(level_up.LevelUpError) as error:
        level_up.undo_last(db, hester)
    assert error.value.code == "nothing_done"


def test_unsupported_characters_get_a_clear_refusal(db: Session, rules: None) -> None:
    odd = _make(db, "odd", _brute(3) | {"character": "Odd"})
    odd.profile.combat = {
        **odd.profile.combat,
        "sheet": {**odd.profile.combat["sheet"], "class_level": "Brute 2 / Runekeeper 1"},
    }
    db.commit()
    assert level_up.problem(db, odd) == "multiclass"
    odd.profile.combat = {
        **odd.profile.combat,
        "sheet": {**odd.profile.combat["sheet"], "class_level": "Bard 3"},
    }
    db.commit()
    with pytest.raises(level_up.LevelUpError) as error:
        level_up.grant(db, odd)
    assert error.value.code == "no_class"


# ------------------------------------------------------------------------------ re-imports
def test_import_after_a_level_up_keeps_the_level(db: Session, rules: None) -> None:
    bran = _make(db, "bran", _brute(3))
    _level_up(db, bran, {"Ability Score Increase": {"pick": ["str", "str"]}})
    import_dossier(db, _brute(3))  # the file still says level 3
    combat = _combat(db, bran)
    assert combat["sheet"]["class_level"] == "Brute 4 (Path of Stone)"
    assert combat["stats"]["hit_points"] == "39"
    assert _sheet_ability(combat, "Strength")["score"] == "18"
    assert next(a for a in bran.actions if a.name == "Greataxe").hit == "+6"
    assert not level_up.last_done(bran).spells["caught_up"]


def test_caught_up_file_is_not_applied_twice(db: Session, rules: None) -> None:
    bran = _make(db, "bran", _brute(3))
    _level_up(db, bran, {"Ability Score Increase": {"pick": ["str", "str"]}})
    caught = _brute(4)
    caught["combat"]["hit_points"] = 39
    caught["sheet"]["abilities"][0] = _ability("Strength", 18, True)
    import_dossier(db, caught)
    combat = _combat(db, bran)
    assert combat["sheet"]["class_level"] == "Brute 4 (Path of Stone)"
    assert combat["stats"]["hit_points"] == "39"
    assert _sheet_ability(combat, "Strength")["score"] == "18"  # not 20
    record = level_up.last_done(bran)
    assert record.spells["caught_up"]
    with pytest.raises(level_up.LevelUpError) as error:
        level_up.undo_last(db, bran)
    assert error.value.code == "caught_up"


# ---------------------------------------------------------------------------------- pages
def _post(client: TestClient, path: str, data: dict[str, Any], page: str) -> Any:
    token = csrf_token(client, page)
    return client.post(path, data={**data, "csrf_token": token}, follow_redirects=False)


def test_player_flow_through_the_pages(db: Session, client: TestClient, rules: None) -> None:
    make_user(db, "maitre", Role.DM)
    mira = _make(db, "mira", MIRA)
    db.commit()
    login(client, "mira")
    assert client.get("/joueur/niveau").status_code == 404
    assert "levelup-banner" not in client.get("/joueur/jets").text
    level_up.grant(db, mira)
    db.commit()
    rolls = client.get("/joueur/jets").text
    assert "levelup-banner" in rolls and "Level Up: level 4" in rolls
    assert "levelup-banner" in client.get("/joueur/profil").text
    page = client.get("/joueur/niveau")
    assert page.status_code == 200 and "What level 4 gives you" in page.text
    assert "<details" not in page.text and bare_numbers(page.text) == []
    hp = _post(
        client,
        f"/jeu/{mira.id}/niveau/etape",
        {"step": "hp", "etape": "1", "method": "roll", "roll": "9"},
        "/joueur/niveau",
    )
    assert hp.headers["location"] == "/joueur/niveau?etape=1"  # 9 is not on a d8
    hp = _post(
        client,
        f"/jeu/{mira.id}/niveau/etape",
        {"step": "hp", "etape": "1", "method": "roll", "roll": "6"},
        "/joueur/niveau",
    )
    assert hp.headers["location"] == "/joueur/niveau?etape=2"
    step = client.get("/joueur/niveau?etape=2").text
    assert "New Cantrips" in step and "Sun Mote" in step
    _post(
        client,
        f"/jeu/{mira.id}/niveau/etape",
        {"step": "class:cantrips", "etape": "2", "pick": "Sun Mote"},
        "/joueur/niveau",
    )
    _post(
        client,
        f"/jeu/{mira.id}/niveau/etape",
        {"step": "class:prepared", "etape": "3", "pick": "Stone Skin"},
        "/joueur/niveau",
    )
    review = client.get("/joueur/niveau?etape=4").text
    assert "Confirm level 4" in review and "Hit Point Maximum" in review
    assert "Left for you to check" not in review  # DM notes stay on the DM page
    done = _post(client, f"/jeu/{mira.id}/niveau/confirmer", {}, "/joueur/niveau")
    assert done.headers["location"] == "/joueur/fiche"
    combat = _combat(db, mira)
    assert combat["sheet"]["class_level"] == "Runekeeper 4"
    assert combat["stats"]["hit_points"] == "28"  # 20 + 6 + 2
    assert client.get("/joueur/niveau").status_code == 404


def test_dm_grants_completes_and_undoes(db: Session, client: TestClient, rules: None) -> None:
    make_user(db, "maitre", Role.DM)
    mira = _make(db, "mira", MIRA)
    bran = _make(db, "bran", _brute(3))
    db.commit()
    login(client, "maitre")
    base = f"/mj/personnages/{mira.id}/niveau"
    page = client.get(base)
    assert page.status_code == 200 and "Grant level 4" in page.text
    _post(client, "/mj/niveaux/groupe", {}, "/mj/personnages")
    db.expire_all()
    assert level_up.open_record(mira) is not None and level_up.open_record(bran) is not None
    page = client.get(base).text
    assert "Waiting" in page and "<details" not in page
    steps = level_up.build_plan(db, mira).steps
    db.commit()  # the test session must hold no write while the client posts
    for step in steps:
        response = _post(
            client,
            f"/jeu/{mira.id}/niveau/etape",
            {"step": step.id, "etape": "1", **_default(step)},
            base,
        )
        assert response.headers["location"].startswith(base + "?etape=")
    review = client.get(f"{base}?etape=4").text
    assert "Dossier changes Confirm would write" in review
    done = _post(client, f"/jeu/{mira.id}/niveau/confirmer", {}, base)
    assert done.headers["location"] == base
    db.expire_all()
    assert level_up.last_done(mira).completed_by == "dm"
    page = client.get(base).text
    assert "Completed Level Ups" in page and "Undo level 4" in page
    _post(client, f"{base}/defaire", {}, base)
    db.expire_all()
    assert mira.profile.combat["sheet"]["class_level"] == "Runekeeper 3"
    _post(client, f"/mj/personnages/{bran.id}/niveau/annuler", {}, base)
    db.expire_all()
    assert level_up.open_record(bran) is None


def test_guards(db: Session, client: TestClient, other_client: TestClient, rules: None) -> None:
    mira = _make(db, "mira", MIRA)
    _make(db, "bran", _brute(3))
    level_up.grant(db, mira)
    db.commit()
    login(client, "bran")
    response = _post(
        client,
        f"/jeu/{mira.id}/niveau/etape",
        {"step": "hp", "etape": "1", "method": "fixed"},
        "/joueur/fiche",
    )
    assert response.status_code == 404  # another player's character
    assert _post(client, f"/jeu/{mira.id}/niveau/confirmer", {}, "/joueur/fiche").status_code == 404
    assert client.get(f"/mj/personnages/{mira.id}/niveau").status_code == 404
    assert _post(client, "/mj/niveaux/groupe", {}, "/joueur/fiche").status_code == 404
    assert client.get("/joueur/niveau").status_code == 404  # nothing waiting for Bran
    visitor = other_client.get("/joueur/niveau", follow_redirects=False)
    assert visitor.status_code == 303
