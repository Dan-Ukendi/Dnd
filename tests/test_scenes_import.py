"""Scene images, lot A: models and the import-scenes TOML import (invented data only)."""

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import (
    CharacterVisual,
    Npc,
    NpcVisual,
    Place,
    PlaceOccupant,
    PlaceVisual,
    Role,
    SceneImage,
    SceneSettings,
)
from app.services.scenes.scene_import import (
    SceneError,
    import_scenes,
    load_scene_file,
    scene_files,
)
from tests.factories import make_character, make_user

SCENE_TOML = """
[style]
art_direction = "Painterly dark fantasy, warm lamplight."

[[places]]
key = "test-hall"
style = "Soot-black timber and brass."
exterior = "A squat hall under a slate roof."
interior = "A long room with a counter and a fire."
atmosphere = "Smoke, murmurs, smell of tallow."

[[places.occupants]]
npc = "test-clerk"
spot = "behind the counter"
activity = "stamping papers"

[[places.occupants]]
label = "Two porters"
appearance = "Broad men in leather aprons."
present = false

[[npcs]]
key = "test-clerk"
appearance = "A thin man with ink-stained cuffs."

[[characters]]
name = "Testa Hero"
appearance = "Tall, silver braid, green cloak."
"""


def _seed(db: Session) -> Place:
    place = Place(key="test-hall", name="Test Hall", kind="batiment")
    db.add(place)
    db.add(Npc(key="test-clerk", name="Clerk Orm"))
    make_character(db, "Testa Hero", make_user(db, "testa", Role.PLAYER))
    db.commit()
    return place


def _load(tmp_path: Path, text: str = SCENE_TOML, name: str = "scenes.toml") -> list:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return [load_scene_file(path)]


def _occupants(db: Session, place: Place) -> list[PlaceOccupant]:
    return list(
        db.scalars(
            select(PlaceOccupant)
            .where(PlaceOccupant.place_id == place.id)
            .order_by(PlaceOccupant.position)
        )
    )


def test_import_creates_everything(db: Session, tmp_path: Path) -> None:
    place = _seed(db)
    lines = import_scenes(db, _load(tmp_path))
    assert [line.status for line in lines] == ["created"] * 4
    assert db.get(SceneSettings, 1).art_direction.startswith("Painterly")
    visual = db.get(PlaceVisual, place.id)
    assert visual.style == "Soot-black timber and brass."
    assert visual.reference_image_id is None
    occupants = _occupants(db, place)
    assert [o.position for o in occupants] == [1, 2]
    assert occupants[0].npc_id is not None
    assert occupants[0].label == "Clerk Orm"
    assert occupants[0].present is True
    assert occupants[1].npc_id is None
    assert occupants[1].present is False
    assert db.scalar(select(NpcVisual.appearance)).startswith("A thin man")
    assert db.scalar(select(CharacterVisual.appearance)).startswith("Tall")


def test_import_is_idempotent_and_updates(db: Session, tmp_path: Path) -> None:
    _seed(db)
    import_scenes(db, _load(tmp_path))
    lines = import_scenes(db, _load(tmp_path))
    assert [line.status for line in lines] == ["unchanged"] * 4
    changed = SCENE_TOML.replace("A squat hall", "A tall hall")
    lines = import_scenes(db, _load(tmp_path, changed))
    assert [line.status for line in lines] == ["unchanged", "updated", "unchanged", "unchanged"]
    assert db.scalar(select(PlaceVisual.exterior)).startswith("A tall hall")
    assert db.query(PlaceOccupant).count() == 2


def test_dry_run_writes_nothing(db: Session, tmp_path: Path) -> None:
    _seed(db)
    lines = import_scenes(db, _load(tmp_path), dry_run=True)
    assert len(lines) == 4
    assert db.query(PlaceVisual).count() == 0
    assert db.query(PlaceOccupant).count() == 0
    assert db.get(SceneSettings, 1) is None


def test_occupant_list_is_replaced_and_other_places_untouched(db: Session, tmp_path: Path) -> None:
    hall = _seed(db)
    other = Place(key="test-yard", name="Yard", kind="lieu")
    db.add(other)
    db.commit()
    other_file = """
[[places]]
key = "test-yard"
interior = "Cobbles."
[[places.occupants]]
label = "Dog"
appearance = "A mangy dog."
"""
    import_scenes(db, _load(tmp_path, other_file, "yard.toml"))
    import_scenes(db, _load(tmp_path))
    shorter = """
[[places]]
key = "test-hall"
interior = "Empty now."
"""
    import_scenes(db, _load(tmp_path, shorter, "hall.toml"))
    assert _occupants(db, hall) == []
    assert [o.label for o in _occupants(db, other)] == ["Dog"]
    assert db.get(PlaceVisual, hall.id).exterior == ""
    assert db.get(SceneSettings, 1).art_direction.startswith("Painterly")


def test_pinned_images_survive_reimport(db: Session, tmp_path: Path) -> None:
    place = _seed(db)
    import_scenes(db, _load(tmp_path))
    image = SceneImage(place_id=place.id, place_name="Test Hall", status="done")
    db.add(image)
    db.flush()
    db.get(PlaceVisual, place.id).reference_image_id = image.id
    db.get(SceneSettings, 1).idle_image_id = image.id
    db.commit()
    import_scenes(db, _load(tmp_path, SCENE_TOML.replace("squat", "wide")))
    db.expire_all()
    assert db.get(PlaceVisual, place.id).reference_image_id == image.id
    assert db.get(SceneSettings, 1).idle_image_id == image.id
    assert db.query(SceneImage).count() == 1


def test_unknown_references_fail_everything(db: Session, tmp_path: Path) -> None:
    _seed(db)
    bad = (
        SCENE_TOML
        + """
[[places]]
key = "nowhere"
[[places.occupants]]
npc = "ghost"
[[npcs]]
key = "phantom"
appearance = "x"
[[characters]]
name = "Nobody"
appearance = "x"
"""
    )
    with pytest.raises(SceneError) as error:
        import_scenes(db, _load(tmp_path, bad))
    message = str(error.value)
    assert "unknown place key 'nowhere'" in message
    assert "unknown NPC key 'ghost'" in message
    assert "unknown NPC key 'phantom'" in message
    assert "unknown character 'Nobody'" in message
    assert db.query(PlaceVisual).count() == 0
    assert db.get(SceneSettings, 1) is None


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ('[[places]]\nkey = "a"\ncolour = "red"\n', "unknown keys"),
        ("[extra]\nx = 1\n", "unknown sections"),
        ('[[places]]\nstyle = "x"\n', "'key' is required"),
        ('[[places]]\nkey = "a"\n[[places.occupants]]\nlabel = "L"\n', "'appearance' is required"),
        ('[[places]]\nkey = "a"\n[[places.occupants]]\nappearance = "A"\n', "'label' is required"),
        ('[[places]]\nkey = "a"\nstyle = "' + "x" * 401 + '"\n', "longer than 400"),
        (
            '[[places]]\nkey = "a"\n[[places.occupants]]\nnpc = "n"\npresent = "yes"\n',
            "true or false",
        ),
        ('[[places]]\nkey = "a"\nopen_air = "yes"\n', "'open_air' must be true or false"),
        ("[style]\n", "'art_direction' is required"),
        ("not toml [", "cannot read"),
    ],
)
def test_malformed_files_fail(tmp_path: Path, text: str, fragment: str) -> None:
    path = tmp_path / "bad.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SceneError, match=fragment):
        load_scene_file(path)


def test_open_air_is_imported_and_defaults_to_false(db: Session, tmp_path: Path) -> None:
    place = _seed(db)
    import_scenes(db, _load(tmp_path))
    assert db.get(PlaceVisual, place.id).open_air is False
    under_the_sky = SCENE_TOML.replace('key = "test-hall"', 'key = "test-hall"\nopen_air = true')
    lines = import_scenes(db, _load(tmp_path, under_the_sky))
    assert "updated" in [line.status for line in lines]
    db.expire_all()
    assert db.get(PlaceVisual, place.id).open_air is True
    import_scenes(db, _load(tmp_path))  # the key left out again: back under a roof
    db.expire_all()
    assert db.get(PlaceVisual, place.id).open_air is False


def test_duplicates_across_files_fail(db: Session, tmp_path: Path) -> None:
    _seed(db)
    first = _load(tmp_path, SCENE_TOML, "a.toml")
    second = _load(tmp_path, SCENE_TOML, "b.toml")
    with pytest.raises(SceneError, match=r"\[style\] appears more than once"):
        import_scenes(db, first + second)
    no_style = _load(tmp_path, '[[places]]\nkey = "test-hall"\n', "c.toml")
    with pytest.raises(SceneError, match="already listed"):
        import_scenes(db, first[:1] + no_style)


def test_scene_files_lists_folder(tmp_path: Path) -> None:
    (tmp_path / "b.toml").write_text("", encoding="utf-8")
    (tmp_path / "a.toml").write_text("", encoding="utf-8")
    (tmp_path / "c.txt").write_text("", encoding="utf-8")
    assert [p.name for p in scene_files([tmp_path])] == ["a.toml", "b.toml"]


def test_cli_import_scenes(db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _seed(db)
    folder = tmp_path / "scenes"
    folder.mkdir()
    (folder / "one.toml").write_text(SCENE_TOML, encoding="utf-8")
    assert cli_main(["import-scenes", str(folder), "--dry-run"]) == 0
    assert "Dry run: nothing was written" in capsys.readouterr().out
    assert db.query(PlaceVisual).count() == 0
    assert cli_main(["import-scenes", str(folder)]) == 0
    assert "Summary: 4 created" in capsys.readouterr().out
    assert cli_main(["import-scenes", str(folder)]) == 0
    assert "Summary: 4 unchanged" in capsys.readouterr().out
    (folder / "two.toml").write_text('[[places]]\nkey = "missing"\n', encoding="utf-8")
    assert cli_main(["import-scenes", str(folder)]) == 1
    assert cli_main(["import-scenes", str(tmp_path / "empty")]) == 1


def test_held_item_of_a_character(db: Session, tmp_path: Path) -> None:
    _seed(db)
    armed = SCENE_TOML + 'held_item = "A long spear with a leaf blade."\n'
    armed += 'held_label = "Spear in hand"\n'
    lines = import_scenes(db, _load(tmp_path, armed))
    assert any(line.detail == "appearance and held item" for line in lines)
    row = db.scalar(select(CharacterVisual))
    assert row.appearance == "Tall, silver braid, green cloak."
    assert row.held_item == "A long spear with a leaf blade."
    assert row.held_label == "Spear in hand"
    again = import_scenes(db, _load(tmp_path, armed))
    assert {line.status for line in again} == {"unchanged"}
    # The key is optional: a file without it empties the held item.
    changed = import_scenes(db, _load(tmp_path))
    assert [line.status for line in changed if line.label.startswith("character")] == ["updated"]
    db.expire_all()
    assert db.scalar(select(CharacterVisual)).held_item == ""
    assert db.scalar(select(CharacterVisual)).held_label == ""
    with pytest.raises(SceneError, match="'held_item' must be text"):
        _load(tmp_path, SCENE_TOML + "held_item = 3\n")
