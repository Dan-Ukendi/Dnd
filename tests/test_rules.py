"""Rules database: `import-rules`, the catalogue queries and the Actions tab reference.

Every spell, class, subclass, feat and option here is INVENTED (made-up names and numbers in the
2024 shape): the rules books' text never enters git.
"""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import RulesClassLevel, RulesFeature, RulesSpell, RulesSubclass
from app.services.access import dm_render_context
from app.services.characters import rules_reference
from app.services.characters.dossiers import build_dossier, import_dossier
from app.services.rules import catalog
from app.services.rules.rules_import import import_rules
from tests.factories import make_article, make_character, make_user


def _level(level: int) -> dict[str, Any]:
    slots = [0] * 9
    slots[0] = 2 if level < 3 else 3
    if level >= 3:
        slots[1] = 2
    return {
        "level": level,
        "proficiency_bonus": 2 + (level - 1) // 4,
        "features": ["Glyph Casting"] if level == 1 else [],
        "cantrips": 2,
        "prepared_spells": level + 1,
        "spell_slots": slots,
        "counters": {"Glyphs": str(level)},
    }


BOOK: dict[str, Any] = {
    "source": "Test Book",
    "spells": [
        {
            "name": "Moss Spark",
            "level": 0,
            "school": "Evocation",
            "casting_time": "Action",
            "range": "60 feet",
            "components": "V, S",
            "duration": "Instantaneous",
            "classes": ["Runekeeper"],
            "summary": "Résumé condensé à ne jamais afficher",
        },
        {
            "name": "Quiet Lantern",
            "level": 1,
            "school": "Enchantment",
            "casting_time": "Action",
            "range": "30 feet",
            "components": "V",
            "duration": "Concentration, up to 1 minute",
            "concentration": True,
            "ritual": True,
            "classes": ["Runekeeper"],
            "description": "A soft light lulls one creature.",
            "higher_levels": "One more creature per slot level above 1.",
        },
        {
            "name": "Ember Ward",
            "level": 2,
            "school": "Abjuration",
            "classes": ["Runekeeper"],
        },
        {"name": "Far Step", "level": 3, "school": "Conjuration", "classes": ["Runekeeper"]},
    ],
    "classes": [
        {
            "name": "Runekeeper",
            "hit_die": 8,
            "hp_level_1": 8,
            "hp_per_level": 5,
            "primary_ability": "Intelligence",
            "saving_throws": ["Intelligence", "Wisdom"],
            "spellcasting_ability": "Intelligence",
            "caster": "full",
            "counters": ["Glyphs"],
            "preparation": {"list": "Runekeeper", "change": {"when": "long_rest", "count": 1}},
            "levels": [_level(level) for level in range(1, 21)],
            "features": [
                {"name": "Glyph Casting", "level": 1, "position": 0},
                {
                    "name": "Runekeeper Subclass",
                    "level": 3,
                    "choices": [{"key": "subclass", "kind": "subclass", "count": 1}],
                },
                {
                    "name": "Ability Score Improvement",
                    "level": 4,
                    "choices": [{"key": "feat", "kind": "feat", "count": 1}],
                },
                {
                    "name": "Rune Arts",
                    "level": 2,
                    "choices": [{"key": "arts", "kind": "option", "group": "rune_art", "count": 1}],
                },
            ],
        }
    ],
    "subclasses": [
        {
            "class": "Runekeeper",
            "name": "Circle of Ash",
            "feature_levels": [3],
            "always_prepared": [
                {"level": 3, "spells": ["Ember Ward"]},
                {"level": 5, "spells": ["Far Step"]},
            ],
            "features": [
                {"name": "Circle of Ash Spells", "level": 3, "position": 0},
                {
                    "name": "Ash Savant",
                    "level": 3,
                    "position": 1,
                    "grants": {"always_prepared": ["Moss Spark"]},
                },
            ],
        }
    ],
    "feats": [
        {"name": "Keen Reader", "category": "origin"},
        {
            "name": "Rune Adept",
            "category": "general",
            "prerequisite": "level 4+; Intelligence 13+",
            "prerequisites": {
                "min_level": 4,
                "abilities": ["Intelligence"],
                "min_score": 13,
                "satisfaction": "any",
            },
        },
        {
            "name": "Ability Score Improvement",
            "category": "general",
            "prerequisites": {"min_level": 4},
            "repeatable": True,
        },
    ],
    "options": [
        {"group": "rune_art", "name": "Bright Rune", "class": "Runekeeper", "min_level": 2},
        {
            "group": "rune_art",
            "name": "Deep Rune",
            "class": "Runekeeper",
            "min_level": 5,
            "prerequisites": {"option": "Bright Rune"},
        },
    ],
}

HOMEBREW = """
source = "Homebrew"

[[subclasses]]
class = "Runekeeper"
name = "Circle of Ash"
display_name = "Circle of Cinders"

[[subclasses]]
class = "Runekeeper"
name = "Hollow Choir"
feature_levels = [3]

[[subclasses.features]]
name = "Choir Savant"
level = 3

[[subclasses.features.choices]]
key = "spells"
kind = "spell"
lists = ["Runekeeper"]
schools = ["Enchantment"]
max_level = 2
count = 2
then = { count = 1, on = "new_spell_slot_level" }
"""


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    book = tmp_path / "book.json"
    book.write_text(json.dumps(BOOK), encoding="utf-8")
    homebrew = tmp_path / "homebrew.toml"
    homebrew.write_text(HOMEBREW, encoding="utf-8")
    return [book, homebrew]


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "changed.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_import_creates_then_reports_unchanged(db: Session, files: list[Path]) -> None:
    lines = import_rules(db, files)
    assert {line.status for line in lines} == {"created"}
    assert len(lines) == 4 + 1 + 2 + 3 + 2
    assert db.scalar(select(func.count(RulesClassLevel.id))) == 20
    again = import_rules(db, files)
    assert {line.status for line in again} == {"unchanged"}


def test_dry_run_writes_nothing(db: Session, files: list[Path]) -> None:
    lines = import_rules(db, files, dry_run=True)
    assert lines and all(line.status == "created" for line in lines)
    assert db.scalar(select(func.count(RulesSpell.id))) == 0


def test_a_changed_entry_is_updated_and_a_dropped_feature_deleted(
    db: Session, files: list[Path], tmp_path: Path
) -> None:
    import_rules(db, files)
    changed = copy.deepcopy(BOOK)
    changed["spells"][0]["range"] = "90 feet"
    changed["classes"][0]["features"] = changed["classes"][0]["features"][:1]
    lines = import_rules(db, [_write(tmp_path, changed), files[1]])
    status = {line.label: line.status for line in lines}
    assert status["spell « Moss Spark »"] == "updated"
    assert status["class « Runekeeper »"] == "updated"
    assert status["spell « Quiet Lantern »"] == "unchanged"
    assert catalog.get_spell(db, "moss spark").range == "90 feet"
    assert [f.name for f in catalog.features_up_to(db, "Runekeeper", 20)] == ["Glyph Casting"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda b: b["spells"][0].update(level=12), "'level' must be 0 to 9"),
        (lambda b: b["classes"][0]["levels"].pop(), "levels 1 to 20"),
        (lambda b: b["feats"][0].update(category="heroic"), "'category' must be one of"),
        (lambda b: b["subclasses"][0].update({"class": "Runekeper"}), "did you mean"),
        (
            lambda b: b["classes"][0]["features"][1]["choices"][0].update(kind="spel"),
            "unknown kind",
        ),
    ],
)
def test_an_invalid_entry_fails_the_whole_run(
    db: Session, tmp_path: Path, change: Any, message: str
) -> None:
    broken = copy.deepcopy(BOOK)
    change(broken)
    lines = import_rules(db, [_write(tmp_path, broken)])
    assert all(line.status == "failed" for line in lines)
    assert any(message in line.detail for line in lines)
    assert db.scalar(select(func.count(RulesSpell.id))) == 0


def test_an_unknown_spell_in_a_grant_is_a_warning(db: Session, tmp_path: Path) -> None:
    data = copy.deepcopy(BOOK)
    data["subclasses"][0]["features"][1]["grants"]["always_prepared"] = ["Nowhere Bolt"]
    lines = import_rules(db, [_write(tmp_path, data)])
    warnings = [line for line in lines if line.status == "warning"]
    assert len(warnings) == 1 and "Nowhere Bolt" in warnings[0].detail
    assert not any(line.failed for line in lines)


def test_homebrew_display_name_renames_subclass_and_its_features(
    db: Session, files: list[Path]
) -> None:
    import_rules(db, files)
    sub = catalog.get_subclass(db, "Runekeeper", "Circle of Cinders")
    assert sub is not None and sub.name == "Circle of Ash" and sub.label == "Circle of Cinders"
    assert catalog.get_subclass(db, "Runekeeper", "Circle of Ash") == sub
    labels = [f.label for f in catalog.features_at(db, "Runekeeper", 3, "Circle of Cinders")]
    assert labels == ["Runekeeper Subclass", "Circle of Cinders Spells", "Ash Savant"]
    assert sub.source == "Test Book"
    choir = catalog.get_subclass(db, "Runekeeper", "Hollow Choir")
    assert choir is not None and choir.source == "Homebrew"
    feature = db.scalar(select(RulesFeature).where(RulesFeature.subclass_id == choir.id))
    assert feature.choices[0]["then"] == {"count": 1, "on": "new_spell_slot_level"}


def test_a_display_name_alone_renames_stored_features(
    db: Session, files: list[Path], tmp_path: Path
) -> None:
    import_rules(db, files[:1])
    rename = tmp_path / "rename.toml"
    rename.write_text(
        '[[subclasses]]\nclass = "Runekeeper"\nname = "Circle of Ash"\ndisplay_name = "Embers"\n',
        encoding="utf-8",
    )
    import_rules(db, [rename])
    sub = db.scalar(select(RulesSubclass))
    assert [f.label for f in catalog.features_at(db, "Runekeeper", 3, sub.name)][1] == (
        "Embers Spells"
    )
    assert len(catalog.features_up_to(db, "Runekeeper", 20, "Embers")) == 6


def test_catalog_queries(db: Session, files: list[Path]) -> None:
    import_rules(db, files)
    row = catalog.class_level(db, "runekeeper", 3)
    assert row.spell_slots[:2] == [3, 2] and row.counters == {"Glyphs": "3"}
    assert catalog.max_spell_level(row) == 2
    assert catalog.max_spell_level(None) == 0
    names = [s.name for s in catalog.spells_for_class(db, "Runekeeper", 1)]
    assert names == ["Moss Spark", "Quiet Lantern"]
    assert [s.name for s in catalog.spells_for_class(db, "Runekeeper", 9, ritual=True)] == [
        "Quiet Lantern"
    ]
    assert catalog.spells_for_class(db, "Runekeeper", 9, schools=["Abjuration"])[0].name == (
        "Ember Ward"
    )
    assert catalog.preparation_rules(db, "Runekeeper")["change"] == {
        "when": "long_rest",
        "count": 1,
    }
    assert catalog.always_prepared(db, "Runekeeper", 3, "Circle of Ash") == [
        "Ember Ward",
        "Moss Spark",
    ]
    assert catalog.always_prepared(db, "Runekeeper", 5, "Circle of Ash")[1] == "Far Step"
    assert [f.name for f in catalog.features_at(db, "Runekeeper", 3)] == ["Runekeeper Subclass"]
    assert [s.name for s in catalog.subclasses_of(db, "Runekeeper")] == [
        "Circle of Ash",
        "Hollow Choir",
    ]


def test_feat_and_option_prerequisites(db: Session, files: list[Path]) -> None:
    import_rules(db, files)
    low = catalog.CharacterFacts(level=3, abilities={"Intelligence": 16})
    assert [f.name for f in catalog.available_feats(db, low)] == ["Keen Reader"]
    high = catalog.CharacterFacts(
        level=4,
        abilities={"Intelligence": 16},
        feats=frozenset({"Keen Reader", "Ability Score Improvement"}),
    )
    assert [f.name for f in catalog.available_feats(db, high)] == [
        "Ability Score Improvement",
        "Rune Adept",
    ]
    weak = catalog.CharacterFacts(level=8, abilities={"Intelligence": 12})
    assert "Rune Adept" not in [f.name for f in catalog.available_feats(db, weak, "general")]
    assert [o.name for o in catalog.options(db, "rune_art", level=4)] == ["Bright Rune"]
    fresh = catalog.CharacterFacts(level=5)
    assert [o.name for o in catalog.available_options(db, "rune_art", fresh)] == ["Bright Rune"]
    taken = catalog.CharacterFacts(level=5, options=frozenset({"Bright Rune"}))
    assert [o.name for o in catalog.available_options(db, "rune_art", taken)] == ["Deep Rune"]


def test_lookup_reads_the_spell_table(db: Session, files: list[Path]) -> None:
    assert rules_reference.lookup(db, "Quiet Lantern") is None
    import_rules(db, files)
    entry = rules_reference.lookup(db, "quiet lantern (ritual)")
    assert entry is not None
    assert entry.facts[0] == ("Level", "1")
    assert ("Properties", "Concentration, Ritual") in entry.facts
    assert entry.description == "A soft light lulls one creature."
    assert entry.source == "Test Book"
    cantrip = rules_reference.lookup(db, "Moss Spark")
    assert cantrip.facts[0] == ("Level", "Cantrip")
    assert "Résumé" not in repr(cantrip)
    found = rules_reference.lookup_many(
        db, [("Moss Spark", "Cantrip"), ("Quiet Lantern", "Weapon"), ("Far Step", None)]
    )
    assert list(found) == ["moss-spark"]


def test_dossier_spell_actions_get_their_rules_entry(db: Session, files: list[Path]) -> None:
    import_rules(db, files)
    player = make_user(db, "keator")
    make_character(db, "Nim Vale", player, make_article(db, "Nim Vale"))
    character = import_dossier(
        db,
        {
            "character": "Nim Vale",
            "actions": [
                {"type": "action", "name": "Quiet Lantern", "category": "Level 1 Spell, Ritual"},
                {"type": "action", "name": "Moss Spark", "category": "Item"},
            ],
        },
    )
    dossier = build_dossier(character, dm_render_context(db), lambda article: None)
    actions = {a.name: a for group in dossier.action_groups for a in group.actions}
    assert actions["Quiet Lantern"].definition.description == "A soft light lulls one creature."
    assert actions["Moss Spark"].definition is None


def test_cli_import_rules(db: Session, files: list[Path], capsys: pytest.CaptureFixture) -> None:
    assert cli_main(["import-rules", str(files[0].parent), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Summary: 12 created" in out and "Dry run: nothing was written" in out
    assert db.scalar(select(func.count(RulesSpell.id))) == 0
    assert cli_main(["import-rules", str(files[0]), str(files[1])]) == 0
    assert cli_main(["import-rules", str(files[0]), str(files[1])]) == 0
    assert "Summary: 12 unchanged" in capsys.readouterr().out
