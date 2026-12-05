"""People groups (migration 0048, `import-groups`): import, derivations, order, DM menu.

Invented names only. Groups are DM only: players never see a group, its name or its members.
"""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import (
    Character,
    CharacterRelation,
    Npc,
    PersonGroup,
    PersonGroupMember,
    RecapMoment,
    RecapMomentPerson,
    Role,
    SessionRecap,
    WaArticle,
)
from app.services import person_groups
from app.services.group_import import GroupFileError, import_groups, load_group_file
from app.services.structure_import import import_structures
from tests.factories import login, make_article, make_character, make_user


def _structures() -> list[tuple[str, dict[str, Any]]]:
    return [
        (
            "monde.toml",
            {
                "organisations": [
                    {"key": "ordre-du-givre", "name": "L'Ordre du Givre", "kind": "Order"}
                ],
                "places": [
                    {"key": "val-brumeux", "name": "Val Brumeux", "kind": "ville"},
                    {
                        "key": "taverne-du-pic",
                        "name": "La Taverne du Pic",
                        "kind": "batiment",
                        "parent": "val-brumeux",
                    },
                    {
                        "key": "cave-du-pic",
                        "name": "La cave du Pic",
                        "kind": "piece",
                        "parent": "taverne-du-pic",
                    },
                ],
                "npcs": [
                    {"key": "hobb", "name": "Hobb", "title": "Tenancier", "tag": "encounter"},
                    {"key": "corbin", "name": "Corbin", "title": "Caviste", "tag": "inconnu"},
                    {
                        "key": "anouk",
                        "name": "Anouk",
                        "title": "Serveuse",
                        "place": "taverne-du-pic",
                        "tag": "inconnu",
                    },
                    {
                        "key": "selva",
                        "name": "Selva",
                        "title": "Grande prêtresse",
                        "organisation_key": "ordre-du-givre",
                    },
                    {
                        "key": "garm",
                        "name": "Garm",
                        "title": "Capitaine",
                        "organisation": "Les Lames Grises",
                    },
                    {"key": "veyra", "name": "Veyra", "tag": "lien"},
                    {"key": "zeph", "name": "Zeph", "tag": "lien"},
                    {"key": "mirelle", "name": "Mirelle", "article": "Mirelle"},
                ],
                "positions": [
                    {
                        "key": "cave-gardien",
                        "place": "cave-du-pic",
                        "npc": "corbin",
                        "head": True,
                    },
                    {
                        "key": "taverne-tenancier",
                        "place": "taverne-du-pic",
                        "npc": "hobb",
                        "head": True,
                    },
                    {
                        "key": "ordre-novice",
                        "organisation_key": "ordre-du-givre",
                        "person": "Tobias",
                        "superior": "ordre-chef",
                    },
                    {
                        "key": "ordre-chef",
                        "organisation_key": "ordre-du-givre",
                        "npc": "selva",
                        "head": True,
                    },
                ],
            },
        )
    ]


@pytest.fixture
def world(db: Session) -> dict[str, Any]:
    make_user(db, "maitre", Role.DM)
    alice = make_user(db, "alice")
    bruno = make_user(db, "bruno")
    alice_article = make_article(db, "Alice la voleuse")
    bruno_article = make_article(db, "Bruno le Rouge")
    tobias = make_article(db, "Tobias")
    make_article(db, "Mirelle")
    make_article(db, "Les Lames Grises", template_type="organization")
    alice_character = make_character(db, "Alice", alice, alice_article)
    make_character(db, "Bruno", bruno, bruno_article)
    lines = import_structures(db, _structures())
    assert not [line for line in lines if line.status == "failed"], lines
    npc = {row.key: row for row in db.scalars(select(Npc))}
    relations = [
        ("ennemis", "Tobias", None, tobias.wa_id),
        ("famille", "Veyra", npc["veyra"].id, None),
        ("connaissances", "Mirelle", None, npc["mirelle"].wa_article_id),
        ("allies", "Bruno", None, bruno_article.wa_id),
        ("amis", "Zeph", npc["zeph"].id, None),
    ]
    for position, (category, name, npc_id, wa_id) in enumerate(relations):
        db.add(
            CharacterRelation(
                character_id=alice_character.id,
                position=position,
                category=category,
                name=name,
                npc_id=npc_id,
                wa_article_id=wa_id,
            )
        )
    recaps = {
        1: [
            [("character", alice_character.id), ("npc", npc["mirelle"].id)],
            [("wa", tobias.wa_id)],
        ],
        2: [
            [("wa", tobias.wa_id), ("npc", npc["hobb"].id)],
            [("wa", npc["mirelle"].wa_article_id), ("character", alice_character.id)],
            [("npc", npc["anouk"].id)],
        ],
    }
    for number, moments in recaps.items():
        recap = SessionRecap(number=number, title=f"Séance {number}")
        db.add(recap)
        db.flush()
        for position, people in enumerate(moments, start=1):
            moment = RecapMoment(recap_id=recap.id, position=position, title=f"Scène {position}")
            db.add(moment)
            db.flush()
            for rank, (kind, value) in enumerate(people):
                db.add(
                    RecapMomentPerson(
                        moment_id=moment.id,
                        position=rank,
                        character_id=value if kind == "character" else None,
                        npc_id=value if kind == "npc" else None,
                        wa_article_id=value if kind == "wa" else None,
                    )
                )
    db.commit()
    db.expire_all()
    return {"alice": alice_character}


GROUPS = """
[[groups]]
key = "gens-de-la-taverne"
name = "Les gens de la taverne"
kind = "place"
position = 20
description = "Ceux du Pic."
place = "taverne-du-pic"
derive = true
members = [{ article = "Tobias", note = "Client fidèle" }]

[[groups]]
key = "ordre"
name = "L'Ordre du Givre"
kind = "organisation"
position = 50
organisation_key = "ordre-du-givre"
derive = true

[[groups]]
key = "lames"
name = "Les Lames Grises"
kind = "organisation"
position = 51
organisation = "Les Lames Grises"
derive = true

[[groups]]
key = "passe-d-alice"
name = "Le passé d'Alice"
kind = "backstory"
position = 40
character = "Alice"
derive = true
exclude = [{ npc = "zeph" }]

[[groups]]
key = "seance-2"
name = "Rencontrés à la séance 2"
kind = "arc"
position = 11
session = 2
derive = true

[[groups]]
key = "anciens"
name = "Les Anciens"
kind = "history"
position = 90
members = [{ npc = "veyra" }, { npc = "garm" }, { npc = "corbin" }]
"""


def _write(tmp_path: Path, text: str = GROUPS, name: str = "groups.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _import(db: Session, path: Path, **kwargs: Any) -> list[Any]:
    return import_groups(db, [load_group_file(path)], **kwargs)


def _members(db: Session) -> dict[str, list[str]]:
    menu = person_groups.dm_menu(db)
    return {group.key: [entry.name for entry in group.entries] for b in menu for group in b.groups}


def test_import_is_idempotent_and_dry_run_writes_nothing(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    path = _write(tmp_path)
    lines = _import(db, path, dry_run=True)
    assert {line.status for line in lines} == {"created"}
    assert db.scalar(select(func.count(PersonGroup.id))) == 0
    assert {line.status for line in _import(db, path)} == {"created"}
    assert {line.status for line in _import(db, path)} == {"unchanged"}
    group = db.scalar(select(PersonGroup).where(PersonGroup.key == "gens-de-la-taverne"))
    assert group.visibility == "mj" and group.derive and group.place_id is not None
    assert [member.note for member in group.members] == ["Client fidèle"]
    changed = _write(tmp_path, GROUPS.replace("Client fidèle", "Habitué"))
    statuses = {line.label: line.status for line in _import(db, changed)}
    assert statuses["group gens-de-la-taverne"] == "updated"
    assert statuses["group ordre"] == "unchanged"


def test_every_unknown_reference_is_reported_at_once(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    text = """
[[groups]]
key = "groupe-un"
name = "Un"
kind = "place"
place = "nulle-part"
derive = true
members = [{ npc = "fantome" }, { article = "Personne" }]

[[groups]]
key = "groupe-deux"
name = "Deux"
kind = "arc"
session = 9
derive = true
exclude = [{ npc = "spectre" }]

[[groups]]
key = "groupe-trois"
name = "Trois"
kind = "backstory"
character = "Inconnue"
derive = true
"""
    with pytest.raises(GroupFileError) as error:
        _import(db, _write(tmp_path, text))
    message = str(error.value)
    for part in (
        "unknown place « nulle-part »",
        "unknown npc « fantome »",
        "unknown article « Personne »",
        "no Session Recap number 9",
        "unknown npc « spectre »",
        "unknown character « Inconnue »",
    ):
        assert part in message
    assert db.scalar(select(func.count(PersonGroup.id))) == 0


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('kind = "arc"\nmembers = [{ npc = "hobb" }]\ncolor = "red"', "unknown key.s. color"),
        ('kind = "secte"\nmembers = [{ npc = "hobb" }]', "kind must be one of"),
        ('kind = "arc"\nsession = 1\nplace = "val-brumeux"\nderive = true', "at most one of"),
        ('kind = "arc"\nderive = true', "derive needs a source"),
        ('kind = "arc"', "give members"),
        ('kind = "arc"\nmembers = [{ npc = "hobb", article = "Tobias" }]', "exactly one of"),
        (
            'kind = "arc"\nmembers = [{ npc = "hobb" }]\nrelation_categories = ["famille"]',
            "needs a character",
        ),
        ('kind = "arc"\nmembers = [{ npc = "hobb" }]\nvisibility = "tous"', "visibility"),
    ],
)
def test_file_errors(tmp_path: Path, body: str, expected: str) -> None:
    path = _write(tmp_path, f'[[groups]]\nkey = "groupe"\nname = "Groupe"\n{body}\n')
    with pytest.raises(GroupFileError, match=expected):
        load_group_file(path)


def test_player_characters_and_doubles_are_refused(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    text = """
[[groups]]
key = "groupe-un"
name = "Un"
kind = "arc"
members = [{ article = "Bruno le Rouge" }, { npc = "mirelle" }, { article = "Mirelle" }]
"""
    with pytest.raises(GroupFileError) as error:
        _import(db, _write(tmp_path, text))
    assert "is a player character" in str(error.value)
    assert "same person as npc « mirelle »" in str(error.value)


def test_place_derivation_orders_heads_of_the_place_first(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    _import(db, _write(tmp_path))
    members = _members(db)
    # Hobb heads the tavern itself, Corbin a room inside it, Anouk only lives there;
    # then the explicit member, in file order.
    assert members["gens-de-la-taverne"] == ["Hobb", "Corbin", "Anouk", "Tobias"]


def test_organisation_derivation_app_and_world_anvil(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    _import(db, _write(tmp_path))
    members = _members(db)
    assert members["ordre"] == ["Selva", "Tobias"]
    assert members["lames"] == ["Garm"]


def test_character_derivation_by_category_without_player_characters_or_excluded(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    _import(db, _write(tmp_path))
    # Family, then Acquaintances, then Enemies; Bruno is a player character, Zeph excluded.
    assert _members(db)["passe-d-alice"] == ["Veyra", "Mirelle", "Tobias"]
    only_family = GROUPS.replace(
        'exclude = [{ npc = "zeph" }]', 'relation_categories = ["famille", "amis"]'
    )
    _import(db, _write(tmp_path, only_family))
    assert _members(db)["passe-d-alice"] == ["Veyra", "Zeph"]


def test_session_derivation_keeps_first_appearances_only(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    _import(db, _write(tmp_path))
    # Tobias and Mirelle (NPC sheet of a WA person: one person) were already in session 1.
    assert _members(db)["seance-2"] == ["Hobb", "Anouk"]


def test_explicit_members_keep_the_file_order_and_wa_person_with_sheet_is_one_card(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    text = GROUPS + '\n[[groups]]\nkey = "mix"\nname = "Mix"\nkind = "city"\n'
    text += 'members = [{ npc = "selva" }, { article = "Mirelle" }, { npc = "anouk" }]\n'
    _import(db, _write(tmp_path, text))
    members = _members(db)
    assert members["anciens"] == ["Veyra", "Garm", "Corbin"]
    assert members["mix"] == ["Selva", "Mirelle", "Anouk"]
    menu = person_groups.dm_menu(db)
    mix = next(group for block in menu for group in block.groups if group.key == "mix")
    assert mix.entries[1].article is not None  # the WA card, not a second NPC card


def test_removed_group_is_deleted_and_previous_keys_renames(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    _import(db, _write(tmp_path))
    old = db.scalar(select(PersonGroup.id).where(PersonGroup.key == "anciens"))
    other = _write(
        tmp_path,
        '[[groups]]\nkey = "autre"\nname = "Autre"\nkind = "arc"\nmembers = [{ npc = "hobb" }]\n',
        "other.toml",
    )
    import_groups(db, [load_group_file(other)])
    lames = GROUPS[
        GROUPS.index('[[groups]]\nkey = "lames"') : GROUPS.index('[[groups]]\nkey = "passe')
    ]
    without = GROUPS.replace(lames, "").replace(
        'key = "anciens"', 'key = "les-anciens"\nprevious_keys = ["anciens"]'
    )
    lines = {line.label: line.status for line in _import(db, _write(tmp_path, without))}
    assert lines["group lames"] == "deleted"
    assert db.scalar(select(PersonGroup.id).where(PersonGroup.key == "les-anciens")) == old
    assert db.scalar(select(PersonGroup.id).where(PersonGroup.key == "autre")) is not None
    assert db.scalar(select(func.count(PersonGroupMember.id))) > 0


def test_cli_dry_run_and_import(
    db: Session, world: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path)
    assert cli_main(["import-groups", str(tmp_path), "--dry-run"]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert cli_main(["import-groups", str(tmp_path)]) == 0
    assert "6 created" in capsys.readouterr().out
    assert cli_main(["import-groups", str(tmp_path / "absent")]) == 1
    bad = _write(
        tmp_path,
        '[[groups]]\nkey = "x-y"\nname = "X"\nkind = "arc"\nmembers = [{ npc = "nobody" }]\n',
        "bad.toml",
    )
    assert cli_main(["import-groups", str(bad)]) == 1


def test_dm_menu_is_closed_grouped_and_hides_empty_groups(
    db: Session, client: TestClient, world: dict[str, Any], tmp_path: Path
) -> None:
    text = GROUPS + '\n[[groups]]\nkey = "vide"\nname = "Groupe vide"\nkind = "city"\n'
    text += 'organisation = "Les Lames Grises"\nderive = true\nexclude = [{ npc = "garm" }]\n'
    _import(db, _write(tmp_path, text))
    login(client, "maitre")
    page = client.get("/mj/articles?section=personnage")
    assert page.status_code == 200
    html = page.text
    assert "People by Connection" in html
    assert 'id="groupe-gens-de-la-taverne"' in html
    assert "Groupe vide" not in html
    assert "<details open" not in html and " open>" not in html.split("people-groups")[1]
    headings = ["Party&#39;s Story", "Places", "Backstories", "Organizations", "World History"]
    positions = [html.index(f'people-groups__heading">{label}<') for label in headings]
    assert positions == sorted(positions)
    assert "Cities and Realms" not in html
    assert "4 people" in html and "1 person" in html
    assert "Ceux du Pic." in html and 'href="/mj/lieux/taverne-du-pic"' in html
    assert "Client fidèle" in html
    assert "style=" not in html.split('id="people-groups"')[1].split("</section>")[0]
    tag_page = client.get("/mj/articles?section=personnage&tag=lore").text
    assert "People by Connection" not in tag_page


def test_players_and_visitors_never_see_groups(
    db: Session, client: TestClient, world: dict[str, Any], tmp_path: Path
) -> None:
    _import(db, _write(tmp_path))
    assert client.get("/mj/articles?section=personnage", follow_redirects=False).status_code == 303
    login(client, "alice")
    for url in (
        "/joueur/articles?section=personnage",
        "/joueur/articles?section=personnage&tag=liens",
        "/joueur/articles?section=personnage&tag=character",
    ):
        html = client.get(url).text
        for secret in ("People by Connection", "groupe-", "Les gens de la taverne", "Le passé"):
            assert secret not in html
    assert client.get("/mj/articles?section=personnage").status_code == 404


def test_character_without_article_links_to_its_page(
    db: Session, world: dict[str, Any], tmp_path: Path
) -> None:
    _import(db, _write(tmp_path))
    menu = person_groups.dm_menu(db)
    backstory = next(
        group for block in menu for group in block.groups if group.key == "passe-d-alice"
    )
    alice = db.get(Character, world["alice"].id)
    assert backstory.source_label == "Alice"
    assert backstory.source_href == f"/mj/articles/{alice.main_article_id}#relations"
    session = next(group for block in menu for group in block.groups if group.key == "seance-2")
    assert session.source_href == "/mj/aventure/sessions/2"
    assert db.scalar(select(WaArticle).where(WaArticle.title == "Tobias")) is not None
