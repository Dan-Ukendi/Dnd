"""`import-all`: every importer in one run, one outer transaction, all-or-nothing.

Invented names only. The source tree is built in `tmp_path`.
"""

from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import IMPORT_ALL_STEPS
from app.cli import main as cli_main
from app.models import (
    Character,
    CharacterJournalEntry,
    Episode,
    LoreStory,
    Npc,
    PersonGroup,
    Place,
    PlaceMap,
    PlaceOccupant,
    Shop,
)
from tests.factories import make_character, make_user
from tests.test_place_map import MAP_TOML
from tests.test_shops import SHOP_TOML

PLACES = [
    ("far-harbour", "Far Harbour", "ville", None),
    ("salt-flats", "The Salt Flats", "region", None),
    ("tower-town", "Tower Town", "ville", None),
    ("low-ward", "Low Ward", "quartier", "tower-town"),
    ("high-ward", "High Ward", "quartier", "tower-town"),
    ("undercroft", "Undercroft", "quartier", "tower-town"),
    ("lantern-stair", "The Lantern Stair", "lieu", "tower-town"),
    ("ferry-gate", "The Ferry Gate", "lieu", "low-ward"),
    ("ferry-gate-tollbooth", "The Tollbooth", "batiment", "ferry-gate"),
    ("bell-hall", "The Bell Hall", "batiment", "high-ward"),
    ("bell-hall-heart", "The Heart Bell", "piece", "bell-hall"),
    ("bell-hall-outer", "The Outer Gallery", "piece", "bell-hall"),
    ("whisper-vault", "The Whisper Vault", "lieu", "undercroft"),
]

NPCS = """
[[npcs]]
key = "bell-clerk"
name = "Orm Tallow"
place = "bell-hall"
"""

SCENES = """
[style]
art_direction = "Painterly dark fantasy, warm lamplight."

[[places]]
key = "bell-hall"
style = "Soot-black timber and brass."
interior = "A round room full of bells."

[[places.occupants]]
npc = "bell-clerk"
spot = "by the rope"
activity = "tuning"

[[npcs]]
key = "bell-clerk"
appearance = "A thin man with ink-stained cuffs."
"""

LORE = """
[[stories]]
key = "the-first-bell"
kind = "legende"
title = "The First Bell"
type = "History"
group = "Essai"
related = [{ place = "tower-town" }, { npc = "bell-clerk" }]

[[stories.parts]]
title = "The casting"
text = "The first bell was cast in the dark."
"""

GROUPS = """
[[groups]]
key = "bell-people"
name = "The bell people"
kind = "place"
position = 20
place = "bell-hall"
derive = true
"""

JOURNAL = "Le matin, nous sommes entrées dans la salle d'essai. Le greffier tamponnait sans fin."

EPISODE = """
number = 1
title = "The test hall"
days = "Day 1"
journal = "The party enters the test hall."

[[scenes]]
title = "The clerk"
quote = "Le greffier tamponnait sans fin."
pov = "Aster Vale"
place_key = "bell-hall"
people = [{ npc = "bell-clerk" }]
"""

DOSSIER = """
character = "Bram Holt"

[history]
backstory = "A rope maker from the harbour."
"""


def _tree(tmp_path: Path, *, only: tuple[str, ...] | None = None) -> Path:
    """A small source tree; `only` keeps just those top-level folders."""
    places = "".join(
        f'\n[[places]]\nkey = "{key}"\nname = "{name}"\nkind = "{kind}"\n'
        + (f'parent = "{parent}"\n' if parent else "")
        for key, name, kind, parent in PLACES
    )
    files = {
        "structures/town.toml": places,
        "npcs/npcs.toml": NPCS,
        "scenes/bells.toml": SCENES,
        "lore/bells.toml": LORE,
        "people/groups.toml": GROUPS,
        "maps/tower-town.toml": MAP_TOML,
        "shops/guild.toml": SHOP_TOML,
        "episodes/episode-1.toml": EPISODE,
        "dossiers/bram.toml": DOSSIER,
    }
    for name, text in files.items():
        if only is not None and name.split("/")[0] not in only:
            continue
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _people(db: Session) -> None:
    """The characters and the journal the episode quotes (they are not part of the import)."""
    aster = make_character(db, "Aster Vale", make_user(db, "aster"))
    make_character(db, "Bram Holt", make_user(db, "bram"))
    db.add(CharacterJournalEntry(character_id=aster.id, episode=1, title="Essai", text=JOURNAL))
    db.commit()


def _count(db: Session, model: type) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model)) or 0


def _run(tmp_path: Path, *args: str) -> int:
    return cli_main(["import-all", "--source", str(tmp_path), *args])


def test_step_order_is_written_once() -> None:
    assert [step.name for step in IMPORT_ALL_STEPS] == [
        "structures",
        "scenes",
        "lore",
        "groups",
        "maps",
        "obstacles",
        "shops",
        "travel",
        "dossiers",
        "episodes",
        "threads",
    ]


def test_a_real_run_writes_everything_then_is_all_unchanged(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _people(db)
    _tree(tmp_path)
    assert _run(tmp_path) == 0
    out = capsys.readouterr().out
    assert "Done: everything was written" in out
    assert _count(db, Place) == len(PLACES)
    assert _count(db, Npc) == 1
    assert _count(db, PlaceOccupant) == 1
    assert _count(db, LoreStory) == 1
    assert _count(db, PersonGroup) == 1
    assert _count(db, PlaceMap) == 1
    assert _count(db, Shop) == 1
    assert _count(db, Episode) == 1
    assert "== structures ==" in out
    assert "created   place tower-town" in out
    assert "dossiers" not in out  # only with --with dossiers

    # A second run: nothing changes; the default output hides the unchanged lines but the
    # summaries still count them.
    assert _run(tmp_path) == 0
    out = capsys.readouterr().out
    assert "unchanged place" not in out
    assert "14 unchanged" in out
    assert "created" not in out
    assert _run(tmp_path, "--verbose") == 0
    assert "unchanged place tower-town" in capsys.readouterr().out


def test_dry_run_on_an_empty_database_sees_what_earlier_steps_wrote(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _tree(tmp_path, only=("structures", "npcs", "scenes", "lore", "people", "maps", "shops"))
    assert _run(tmp_path, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Dry run: nothing was written" in out
    assert "episodes: no file, skipped" in out
    for step in ("structures", "scenes", "lore", "groups", "maps", "shops"):
        assert f"== {step} ==" in out
    assert _count(db, Place) == 0
    assert _count(db, Npc) == 0
    assert _count(db, PlaceOccupant) == 0
    assert _count(db, LoreStory) == 0
    assert _count(db, PersonGroup) == 0
    assert _count(db, PlaceMap) == 0
    assert _count(db, Shop) == 0


def test_a_mistake_in_a_later_step_rolls_everything_back(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _tree(tmp_path, only=("structures", "npcs", "scenes", "lore"))
    scenes = tmp_path / "scenes" / "bells.toml"
    scenes.write_text(
        SCENES.replace('key = "bell-hall"', 'key = "no-such-place"'), encoding="utf-8"
    )
    assert _run(tmp_path) == 1
    out = capsys.readouterr().out
    assert "Failed at scenes: nothing was written" in out
    assert "== lore ==" not in out  # the run stopped at the first failing step
    assert _count(db, Place) == 0
    assert _count(db, Npc) == 0


def test_a_failed_line_stops_the_run(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The episode quotes a journal that does not exist in the database.
    _tree(tmp_path, only=("structures", "npcs", "episodes"))
    assert _run(tmp_path) == 1
    assert "Failed at episodes: nothing was written" in capsys.readouterr().out
    assert _count(db, Place) == 0


def test_missing_folders_are_skipped(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _tree(tmp_path, only=("structures", "shops"))
    (tmp_path / "lore").mkdir()
    assert _run(tmp_path) == 0
    out = capsys.readouterr().out
    assert "scenes: no file, skipped" in out
    assert "lore: no file, skipped" in out
    assert "groups: no file, skipped" in out
    assert _count(db, Shop) == 1
    assert _run(tmp_path / "absent") == 1


def test_only_keeps_the_fixed_order_and_refuses_unknown_names(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _tree(tmp_path)
    assert _run(tmp_path, "--only", "scenes,structures") == 0
    out = capsys.readouterr().out
    assert out.index("== structures ==") < out.index("== scenes ==")
    assert "== lore ==" not in out
    assert _count(db, Shop) == 0
    assert _count(db, PlaceOccupant) == 1
    assert _run(tmp_path, "--only", "scenes,towns") == 1
    assert _count(db, Shop) == 0


def test_with_dossiers_runs_them_before_the_episodes(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _people(db)
    _tree(tmp_path)
    assert _run(tmp_path, "--with", "dossiers") == 0
    out = capsys.readouterr().out
    # the episode quotes are checked against journals: the dossiers come first
    assert out.index("== shops ==") < out.index("== dossiers ==") < out.index("== episodes ==")
    assert "bram.toml" in out
    db.expire_all()
    bram = db.scalar(select(Character).where(Character.name == "Bram Holt"))
    assert bram is not None
    assert bram.profile is not None
    assert "rope maker" in bram.profile.backstory


def test_with_dossiers_dry_run_writes_nothing(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _people(db)
    _tree(tmp_path, only=("dossiers",))
    assert _run(tmp_path, "--dry-run", "--with", "dossiers") == 0
    assert "Dry run: nothing was written" in capsys.readouterr().out
    db.expire_all()
    bram = db.scalar(select(Character).where(Character.name == "Bram Holt"))
    assert bram is not None
    assert bram.profile is None
