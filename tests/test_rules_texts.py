"""Rules texts and the DM rules search: the summaries overlay of `import-rules`, the rules entry
shown on the Spells / Actions / Level Up sheets (official text with its « SRD 5.2.1 » mark, else
« Summary », else facts), `import-rule-chunks`, the search service, `/mj/regles`, the credit.

Every name, text, book and page here is INVENTED: no book text enters git.
"""

import copy
import html
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.credits import CREDITS
from app.models import Role, RulesChunk, RulesFeat, RulesSpell
from app.services.characters import level_up, rules_reference
from app.services.characters.dossiers import import_dossier
from app.services.rules import search
from app.services.rules.chunks_import import import_rule_chunks, read_chunks
from app.services.rules.rules_import import import_rules
from tests.factories import bare_numbers, login, make_character, make_user


def _levels() -> list[dict[str, Any]]:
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
                "prepared_spells": 4,
                "spell_slots": slots,
            }
        )
    return rows


def _spell(name: str, level: int, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "level": level,
        "school": "Evocation",
        "casting_time": "Action",
        "range": "60 feet",
        "components": "V, S",
        "duration": "Instantaneous",
        "classes": ["Runekeeper"],
        "summary": "Notes condensées jamais affichées",
        **extra,
    }


BOOK: dict[str, Any] = {
    "source": "Test Book",
    "spells": [
        _spell("Moss Spark", 0),
        _spell(
            "Zorbel's Quiet Lantern",
            1,
            casting_time="Reaction",
            components="V, M",
        ),
        _spell("Stone Skin", 1),
        _spell("Ember Ward", 1),
    ],
    "classes": [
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
                "max_spell_level": "spell_slots",
            },
            "levels": _levels(),
            "features": [
                {"name": "Glyph Casting", "level": 1},
                {
                    "name": "Rune Lore",
                    "level": 4,
                    "choices": [{"key": "feat", "kind": "feat", "count": 1}],
                },
            ],
        }
    ],
    "subclasses": [
        {
            "class": "Runekeeper",
            "name": "Oath of Vengeance",
            "features": [{"name": "Grim Vow", "level": 3}],
        }
    ],
    "feats": [
        {"name": "Keen Ear", "category": "general"},
        {"name": "Iron Will", "category": "general"},
    ],
}

# What the SRD overlay looks like (invented text)
OVERLAY: dict[str, Any] = {
    "source": "PHB 2024",
    "spells": [
        {
            "name": "Moss Spark",
            "description": "A green spark leaps 60 feet.\n\nIt fizzles in water.",
            "higher_levels": "The spark grows at levels 5 and 11.",
            "data": {"text_source": "SRD 5.2.1", "text_page": 42},
        },
        {
            "name": "Zorbel's Quiet Lantern",
            "description": "A quiet lantern glows.",
            "data": {
                "text_source": "SRD 5.2.1",
                "text_page": 77,
                "srd_name": "Quiet Lantern",
                "casting_time_printed": "Reaction, which you take when a bell rings",
                "components_printed": "V, M (a tin bell)",
                "material": "a tin bell",
            },
        },
    ],
    "feats": [
        {
            "name": "Keen Ear",
            "description": "You hear through doors.",
            "data": {"text_source": "SRD 5.2.1", "text_page": 9},
        }
    ],
}

SUMMARIES = """
source = "PHB 2024"

[[spells]]
name = "Stone Skin"
summary = "Your skin hardens like slate for a while."
higher_levels = "Harder with a higher slot."
reference = "Test Book, chapter 7"

[[spells]]
name = "Ember Ward"
summary = ""

[[feats]]
name = "Iron Will"
summary = "You shrug off fear."

[[subclasses]]
class = "Runekeeper"
name = "Oath of Vengeance"
[[subclasses.features]]
level = 3
name = "Grim Vow"
summary = "You swear an Oath of Vengeance against one foe."
"""


def _write(tmp_path: Path, summaries: str = SUMMARIES) -> list[Path]:
    book = tmp_path / "a-book.json"
    book.write_text(json.dumps(BOOK), encoding="utf-8")
    overlay = tmp_path / "a-book.srd.json"
    overlay.write_text(json.dumps(OVERLAY), encoding="utf-8")
    sums = tmp_path / "phb-summaries.toml"
    sums.write_text(summaries, encoding="utf-8")
    return [book, overlay, sums]


@pytest.fixture
def rules(db: Session, tmp_path: Path) -> None:
    lines = import_rules(db, _write(tmp_path))
    assert not [line for line in lines if line.failed], lines


def _spell_row(db: Session, name: str) -> RulesSpell:
    db.expire_all()
    return db.scalar(select(RulesSpell).where(RulesSpell.name == name))


# ------------------------------------------------------------------------------ summaries import
def test_summaries_fill_their_own_columns_and_never_the_old_notes(db: Session, rules: None) -> None:
    stone = _spell_row(db, "Stone Skin")
    assert stone.english_summary == "Your skin hardens like slate for a while."
    assert stone.english_higher_levels == "Harder with a higher slot."
    assert stone.summary == "Notes condensées jamais affichées"  # the old notes stay
    assert stone.description == ""
    assert stone.source == "Test Book"  # the summaries file does not relabel the entry
    assert stone.data["summary_reference"] == "Test Book, chapter 7"
    ember = _spell_row(db, "Ember Ward")
    assert ember.english_summary == ""  # empty summary: facts only
    feat = db.scalar(select(RulesFeat).where(RulesFeat.name == "Iron Will"))
    assert feat.english_summary == "You shrug off fear."


def test_summaries_import_is_idempotent_and_dry_run_writes_nothing(
    db: Session, tmp_path: Path
) -> None:
    files = _write(tmp_path)
    dry = import_rules(db, files, dry_run=True)
    assert not [line for line in dry if line.failed]
    assert db.scalar(select(func.count()).select_from(RulesSpell)) == 0
    import_rules(db, files)
    again = import_rules(db, files)
    assert {line.status for line in again} == {"unchanged"}


def test_a_summary_naming_nothing_fails_the_whole_run(db: Session, tmp_path: Path) -> None:
    bad = SUMMARIES + '\n[[spells]]\nname = "Stone Skn"\nsummary = "x"\n'
    lines = import_rules(db, _write(tmp_path, bad))
    failed = [line for line in lines if line.failed]
    assert failed and "Stone Skn" in failed[0].detail and "Stone Skin" in failed[0].detail
    assert db.scalar(select(func.count()).select_from(RulesSpell)) == 0
    worse = SUMMARIES.replace('name = "Grim Vow"', 'name = "Grim Vowe"')
    lines = import_rules(db, _write(tmp_path, worse))
    assert any("no such feature" in line.detail for line in lines if line.failed)


# ---------------------------------------------------------------------------------- the entry
def test_entry_prefers_official_text_then_summary_then_facts(db: Session, rules: None) -> None:
    official = rules_reference.entry_of(_spell_row(db, "Zorbel's Quiet Lantern"))
    assert official.text_kind == "official" and official.is_srd
    assert official.mark == "SRD 5.2.1, p. 77"
    assert official.casting_time == "Reaction, which you take when a bell rings"
    assert official.components == "V, M (a tin bell)"
    summary = rules_reference.entry_of(_spell_row(db, "Stone Skin"))
    assert summary.text_kind == "summary" and not summary.mark
    assert summary.higher_text == "Harder with a higher slot."
    facts = rules_reference.entry_of(_spell_row(db, "Ember Ward"))
    assert facts.text_kind == "" and facts.facts
    cantrip = rules_reference.entry_of(_spell_row(db, "Moss Spark"))
    assert cantrip.higher_label == "Cantrip Upgrade"
    assert cantrip.text_paragraphs == ["A green spark leaps 60 feet.", "It fizzles in water."]


def test_oath_of_vengeance_reads_oathbreaker(db: Session, rules: None) -> None:
    entries = rules_reference.lookup_many(db, [("Grim Vow", "Channel Divinity")], ["Runekeeper"])
    entry = entries[rules_reference.entry_key("Grim Vow")]
    assert "Oathbreaker" in entry.summary and "Vengeance" not in entry.summary


# ----------------------------------------------------------------------------------- the sheets
def _dossier() -> dict[str, Any]:
    def act(name: str, category: str, **extra: Any) -> dict[str, Any]:
        return {"type": "action", "name": name, "category": category, **extra}

    return {
        "character": "Mira",
        "combat": {"hit_points": 20, "spell_save_dc": 13, "spell_attack": "+5"},
        "actions": [
            act("Moss Spark", "Cantrip"),
            act("Zorbel's Quiet Lantern", "Level 1 Spell", text="Mira's own lantern words."),
            act("Stone Skin", "Level 1 Spell"),
            act("Ember Ward", "Level 1 Spell"),
            act("Grim Vow", "Channel Divinity, Oathbreaker"),
        ],
        "sheet": {"class_level": "Runekeeper 3 (Oathbreaker)"},
    }


def _mira(db: Session) -> Any:
    character = make_character(db, "Mira", make_user(db, "mira"))
    import_dossier(db, copy.deepcopy(_dossier()))
    return character


def test_spells_page_shows_srd_text_summary_and_facts(
    db: Session, client: TestClient, rules: None
) -> None:
    _mira(db)
    login(client, "mira")
    page = client.get("/joueur/sorts")
    assert page.status_code == 200
    text = html.unescape(page.text)
    assert "A green spark leaps" in text and "SRD 5.2.1, p. 42" in text
    assert 'href="/credits#credit-srd-5-2-1"' in page.text
    assert "Your skin hardens like slate" in text and ">Summary<" in text
    # the dossier's own text wins; the SRD text waits in a closed fold under it
    assert "Mira's own lantern words." in text and "Official text · SRD 5.2.1" in text
    assert "Reaction, which you take when a bell rings" in text
    assert "Notes condensées" not in text
    assert "<details open" not in page.text
    assert bare_numbers(page.text) == []


def test_actions_and_dossier_show_the_rules_text(
    db: Session, client: TestClient, rules: None
) -> None:
    _mira(db)
    login(client, "mira")
    actions = html.unescape(client.get("/joueur/actions").text)
    assert "A green spark leaps" in actions
    assert "You swear an Oathbreaker against one foe." in actions
    assert "Oath of Vengeance" not in actions
    assert "Notes condensées" not in actions


def test_level_up_offers_option_rules(db: Session, client: TestClient, rules: None) -> None:
    mira = _mira(db)
    for _ in range(3):  # to level 4: Rune Lore offers a feat
        level_up.grant(db, mira)
        plan = level_up.build_plan(db, mira)
        if plan.level == 4:
            break
        for step in plan.steps:
            level_up.save_answer(db, mira, step.id, _default(step))
        level_up.complete(db, mira, by="dm")
    plan = level_up.build_plan(db, mira)
    feat_step = next(step for step in plan.steps if step.data.get("kind") == "feat")
    by_name = {choice.value: choice.entry for choice in feat_step.options}
    assert by_name["Keen Ear"] is not None and by_name["Keen Ear"].is_srd
    assert by_name["Iron Will"] is not None and by_name["Iron Will"].text_kind == "summary"
    db.commit()
    login(client, "mira")
    index = plan.steps.index(feat_step) + 1
    page = client.get(f"/joueur/niveau?etape={index}")
    assert page.status_code == 200
    assert "You hear through doors." in html.unescape(page.text)
    assert 'data-sheet-open="levelup-option-' in page.text
    assert "<details open" not in page.text


def _default(step: level_up.Step) -> dict[str, list[str]]:
    if step.form == "hp":
        return {"method": ["fixed"]}
    if step.form == "pick":
        return {"pick": [option.value for option in step.options[: step.count]]}
    if step.form == "asi":
        return {"pick": [step.options[0].value] * step.count}
    if step.form == "text":
        return {"text": ["Something"] * step.count}
    return {}


# ------------------------------------------------------------------------------------- chunks
def _chunk(chunk_id: str, book: str, name: str, text: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": chunk_id,
        "book": book,
        "source": {"srd": "SRD 5.2.1", "secret": "Book of Secrets"}[book],
        "edition": "2024",
        "chapter": "Spells",
        "path": ["Spells", "Spell Descriptions"],
        "name": name,
        "kind": "spell",
        "group": "",
        "subtitle": "Level 1 Evocation",
        "page_start": "12",
        "page_end": 12,
        "part": 1,
        "parts": 1,
        "player_safe": True,
        "text": text,
        **extra,
    }


CHUNKS = [
    _chunk("srd:quiet-lantern", "srd", "Quiet Lantern", "A lantern of hushed light."),
    _chunk("srd:moss-spark", "srd", "Moss Spark", "A spark of moss and quiet."),
    _chunk(
        "srd:prone",
        "srd",
        "Prone [Condition]",
        "You lie on the floor.",
        kind="glossary",
        player_safe=False,
    ),
    _chunk(
        "secret:vengeance",
        "secret",
        "Oath of Vengeance",
        "A grim promise kept.",
        kind="subclass",
        page_start=None,
        page_end=None,
    ),
]


def _jsonl(path: Path, chunks: list[dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(chunk) for chunk in chunks) + "\n", encoding="utf-8")
    return path


def test_chunk_import_idempotent_dry_run_and_deletion(db: Session, tmp_path: Path) -> None:
    srd = _jsonl(tmp_path / "srd.jsonl", CHUNKS[:3])
    secret = _jsonl(tmp_path / "secret.jsonl", CHUNKS[3:])
    lines = import_rule_chunks(db, [srd, secret], dry_run=True)
    assert {line.status for line in lines} == {"created"}
    assert db.scalar(select(func.count()).select_from(RulesChunk)) == 0
    import_rule_chunks(db, [srd, secret])
    assert db.scalar(select(func.count()).select_from(RulesChunk)) == 4
    row = db.scalar(select(RulesChunk).where(RulesChunk.chunk_id == "secret:vengeance"))
    assert row.page_start is None and row.path_text == "Spells > Spell Descriptions"
    assert {line.status for line in import_rule_chunks(db, [srd, secret])} == {"unchanged"}
    # a passage left out of its book's file is deleted; another book is never touched
    _jsonl(srd, CHUNKS[:2])
    lines = import_rule_chunks(db, [srd])
    assert [line.detail for line in lines if line.status == "deleted"] == ["1 passage"]
    db.expire_all()
    ids = set(db.scalars(select(RulesChunk.chunk_id)))
    assert ids == {"srd:quiet-lantern", "srd:moss-spark", "secret:vengeance"}


def test_chunk_errors_fail_everything(db: Session, tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "x", "book": "srd"}\nnot json\n', encoding="utf-8")
    _chunks, errors = read_chunks([bad])
    assert len(errors) == 2
    lines = import_rule_chunks(db, [bad])
    assert all(line.failed for line in lines)


def test_cli_import_rule_chunks(db: Session, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    folder = tmp_path / "books" / "srd"
    folder.mkdir(parents=True)
    _jsonl(folder / "chunks.jsonl", CHUNKS[:3])
    _jsonl(folder / "elements.jsonl", [{"kind": "para"}])  # never read
    assert cli_main(["import-rule-chunks", str(tmp_path / "books"), "--dry-run"]) == 0
    assert "Dry run: nothing was written" in capsys.readouterr().out
    assert cli_main(["import-rule-chunks", str(tmp_path / "books")]) == 0
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(RulesChunk)) == 3


@pytest.fixture
def passages(db: Session, tmp_path: Path, rules: None) -> None:
    import_rule_chunks(db, [_jsonl(tmp_path / "all.jsonl", CHUNKS)])


def test_search_exact_name_first_then_ranked(db: Session, passages: None) -> None:
    found = search.search(db, "Moss Spark")
    assert found[0].exact and found[0].name == "Moss Spark"
    assert found[0].where == "SRD 5.2.1, p. 12"
    assert any(not p.exact and p.name == "Quiet Lantern" for p in search.search(db, "quiet"))
    assert search.search(db, "Prone")[0].exact  # « Prone [Condition] » is the entry « Prone »
    assert search.search(db, "lant")[0].name == "Quiet Lantern"  # prefix fallback


def test_search_maps_phb_names_and_oathbreaker(db: Session, passages: None) -> None:
    phb = search.search(db, "Zorbel's Quiet Lantern")
    assert phb[0].exact and phb[0].name == "Quiet Lantern"
    assert phb[0].also_known_as == ["Zorbel's Quiet Lantern"]
    assert "zorbel's quiet lantern" in search.aliases(db, "Quiet Lantern")
    oath = search.search(db, "Oathbreaker")
    assert oath[0].exact and oath[0].title == "Oathbreaker" and oath[0].pages == ""


def test_search_filters(db: Session, passages: None) -> None:
    assert {p.book for p in search.search(db, "quiet", books=["secret"])} <= {"secret"}
    assert search.search(db, "Prone", kinds=["spell"]) == [] or all(
        p.kind == "spell" for p in search.search(db, "Prone", kinds=["spell"])
    )
    assert all(p.player_safe for p in search.search(db, "floor", player_safe=True))
    assert search.search(db, "floor", player_safe=False)[0].name == "Prone [Condition]"
    assert search.search(db, "   ") == []


# ----------------------------------------------------------------------------------- DM pages
def test_dm_rules_page_and_header_sheet(
    db: Session, client: TestClient, other_client: TestClient, passages: None
) -> None:
    make_user(db, "maitre", role=Role.DM)
    make_user(db, "pip")
    login(client, "maitre")
    page = client.get("/mj/regles?q=Oathbreaker")
    assert page.status_code == 200
    assert "A grim promise kept." in page.text and "Book of Secrets" in page.text
    assert "Oath of Vengeance" not in page.text
    assert "<details open" not in page.text
    sheet = client.get(
        "/mj/regles?q=Moss+Spark", headers={"HX-Request": "true", "HX-Target": "rules-sheet-body"}
    )
    assert sheet.status_code == 200 and "<html" not in sheet.text
    assert "A spark of moss and quiet." in sheet.text
    assert 'id="rules-sheet"' in client.get("/mj").text
    assert 'action="/mj/regles"' in client.get("/mj").text
    # players: 404, and nothing of the search in their pages
    login(other_client, "pip")
    assert other_client.get("/mj/regles?q=Moss").status_code == 404
    assert 'id="rules-sheet"' not in other_client.get("/credits").text


def test_visitor_is_redirected(client: TestClient) -> None:
    response = client.get("/mj/regles", follow_redirects=False)
    assert response.status_code == 303


def test_credit_holds_the_exact_srd_statement(client: TestClient, db: Session) -> None:
    credit = next(c for c in CREDITS if c.key == "srd-5-2-1")
    assert credit.anchor == rules_reference.SRD_CREDIT_ANCHOR
    assert credit.statement == (
        "This work includes material from the System Reference Document 5.2.1 (“SRD 5.2.1”) "
        "by Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2.1 "
        "is licensed under the Creative Commons Attribution 4.0 International License, "
        "available at https://creativecommons.org/licenses/by/4.0/legalcode."
    )
    make_user(db, "pip")
    login(client, "pip")
    page = client.get("/credits")
    assert page.status_code == 200 and 'id="credit-srd-5-2-1"' in page.text
