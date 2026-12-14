"""Schema of migrations 0047 to 0050: organisation category, people groups, section tab, place maps.

Every name here is invented for the tests.
"""

import copy
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    ORGANISATION_CATEGORIES,
    SECTION_TABS,
    FicheSection,
    Npc,
    Organisation,
    PersonGroup,
    PersonGroupMember,
    Place,
    PlaceMap,
)
from app.services.places.structure_import import import_structures
from tests.factories import make_article

DATA: dict[str, Any] = {
    "organisations": [
        {"key": "guilde-test", "name": "Guild of the Test", "category": "trade"},
        {
            "key": "ordre-test",
            "name": "Order of the Test",
            "sections": [
                {"title": "Customs", "text": "They bow.", "tab": "about"},
                {"title": "Plots", "text": "They plot.", "tab": "intrigue", "visibility": "mj"},
                {"title": "Plain", "text": "Nothing special."},
            ],
        },
    ],
    "places": [
        {
            "key": "ville-test",
            "name": "Testville",
            "kind": "ville",
            "sections": [{"title": "Rumours", "text": "A rumour.", "tab": "intrigue"}],
        },
    ],
    "npcs": [
        {
            "key": "pnj-test",
            "name": "Tester Bold",
            "sections": [{"title": "Secrets", "text": "Hidden.", "tab": "about"}],
        },
    ],
    "roles": [
        {
            "key": "role-test",
            "name": "Test Clerks",
            "sections": [{"title": "Duties", "text": "Ledgers.", "tab": "about"}],
        },
    ],
}


def documents(change: dict[str, Any] | None = None) -> list[tuple[str, dict[str, Any]]]:
    data = copy.deepcopy(DATA)
    if change:
        data["organisations"][0].update(change)
    return [("team3.toml", data)]


def run_import(db: Session, docs: list[tuple[str, dict[str, Any]]] | None = None) -> list[Any]:
    lines = import_structures(db, docs if docs is not None else documents())
    db.expire_all()
    return lines


def statuses(lines: list[Any]) -> dict[str, str]:
    return {line.label: line.status for line in lines if line.status != "warning"}


def organisation(db: Session, key: str) -> Organisation:
    return db.scalar(select(Organisation).where(Organisation.key == key))


# --- organisation category ----------------------------------------------------------------


def test_category_menu_order() -> None:
    assert ORGANISATION_CATEGORIES == (
        "government",
        "noble",
        "religious",
        "military",
        "trade",
        "scholarly",
        "secret",
        "criminal",
    )
    assert SECTION_TABS == ("about", "intrigue")


def test_category_is_imported_and_absent_means_empty(db: Session) -> None:
    lines = run_import(db)
    assert not any(line.failed for line in lines), lines
    assert organisation(db, "guilde-test").category == "trade"
    assert organisation(db, "ordre-test").category == ""


def test_category_reimport_is_idempotent_and_updates(db: Session) -> None:
    run_import(db)
    again = statuses(run_import(db))
    assert set(again.values()) == {"unchanged"}, again
    changed = statuses(run_import(db, documents({"category": "criminal"})))
    assert changed["organisation guilde-test"] == "updated"
    assert organisation(db, "guilde-test").category == "criminal"
    cleared = documents()
    del cleared[0][1]["organisations"][0]["category"]
    run_import(db, cleared)
    assert organisation(db, "guilde-test").category == ""


def test_unknown_category_is_refused_with_the_allowed_values(db: Session) -> None:
    lines = run_import(db, documents({"category": "pirates"}))
    failed = [line for line in lines if line.failed]
    assert failed
    assert any("category must be one of government, noble" in line.detail for line in failed)
    assert db.scalar(select(func.count()).select_from(Organisation)) == 0


def test_category_must_be_a_string(db: Session) -> None:
    lines = run_import(db, documents({"category": 3}))
    assert any(line.failed and "'category' must be a string" in line.detail for line in lines)


def test_database_refuses_a_bad_category(db: Session) -> None:
    db.add(Organisation(key="bad-test", name="Bad", category="pirates"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# --- section tab --------------------------------------------------------------------------


def test_section_tab_is_imported_on_every_owner(db: Session) -> None:
    lines = run_import(db)
    assert not any(line.failed for line in lines), lines
    order = organisation(db, "ordre-test")
    rows = db.scalars(
        select(FicheSection)
        .where(FicheSection.organisation_id == order.id)
        .order_by(FicheSection.position)
    ).all()
    assert [(row.title, row.tab, row.visibility) for row in rows] == [
        ("Customs", "about", "joueurs"),
        ("Plots", "intrigue", "mj"),
        ("Plain", "", "joueurs"),
    ]
    place = db.scalar(select(Place).where(Place.key == "ville-test"))
    npc = db.scalar(select(Npc).where(Npc.key == "pnj-test"))
    place_tab = db.scalar(select(FicheSection.tab).where(FicheSection.place_id == place.id))
    assert place_tab == "intrigue"
    # A secret title is still forced to `mj`; the tab stays as written.
    npc_row = db.scalar(select(FicheSection).where(FicheSection.npc_id == npc.id))
    assert (npc_row.tab, npc_row.visibility) == ("about", "mj")
    role_tab = db.scalar(select(FicheSection.tab).where(FicheSection.npc_role_id.is_not(None)))
    assert role_tab == "about"


def test_changing_only_a_tab_updates_the_sections(db: Session) -> None:
    run_import(db)
    docs = documents()
    docs[0][1]["organisations"][1]["sections"][2]["tab"] = "intrigue"
    changed = statuses(run_import(db, docs))
    assert changed["organisation ordre-test"] == "updated"
    tabs = db.scalars(
        select(FicheSection.tab)
        .where(FicheSection.organisation_id == organisation(db, "ordre-test").id)
        .order_by(FicheSection.position)
    ).all()
    assert tabs == ["about", "intrigue", "intrigue"]


def test_unknown_section_tab_is_refused(db: Session) -> None:
    docs = documents()
    docs[0][1]["places"][0]["sections"][0]["tab"] = "secrets"
    lines = run_import(db, docs)
    assert any(
        line.failed and "section 1: tab must be one of about, intrigue" in line.detail
        for line in lines
    )
    assert db.scalar(select(func.count()).select_from(Place)) == 0


def test_database_refuses_a_bad_tab(db: Session) -> None:
    place = Place(key="lieu-test", name="Place", kind="lieu")
    db.add(place)
    db.flush()
    db.add(FicheSection(place_id=place.id, title="X", tab="secrets"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# --- people groups ------------------------------------------------------------------------


def test_person_group_with_members(db: Session) -> None:
    article = make_article(db, "Wanderer of the Test")
    npc = Npc(key="pnj-groupe", name="Grouped Tester")
    db.add(npc)
    db.flush()
    group = PersonGroup(key="arc-test", name="The Test Arc", kind="arc", position=10)
    group.members.append(PersonGroupMember(position=1, wa_article_id=article.wa_id))
    group.members.append(PersonGroupMember(position=0, npc_id=npc.id, note="Leader"))
    db.add(group)
    db.commit()
    db.expire_all()
    stored = db.scalar(select(PersonGroup).where(PersonGroup.key == "arc-test"))
    assert (stored.visibility, stored.derive, stored.relation_categories) == ("mj", False, [])
    assert [(m.npc_id, m.wa_article_id) for m in stored.members] == [
        (npc.id, None),
        (None, article.wa_id),
    ]
    db.delete(npc)
    db.commit()
    db.expire_all()
    assert len(stored.members) == 1  # a deleted NPC leaves its groups
    db.delete(stored)
    db.commit()
    assert db.scalar(select(func.count()).select_from(PersonGroupMember)) == 0


@pytest.mark.parametrize("field", ["kind", "visibility"])
def test_database_refuses_a_bad_group_value(db: Session, field: str) -> None:
    values = {"key": "bad-group", "name": "Bad", "kind": "arc", field: "nonsense"}
    db.add(PersonGroup(**values))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


@pytest.mark.parametrize("target", ["none", "both", "twice"])
def test_member_needs_exactly_one_target_once(db: Session, target: str) -> None:
    article = make_article(db, "Stranger of the Test")
    npc = Npc(key="pnj-cible", name="Target Tester")
    group = PersonGroup(key="lieu-groupe", name="Place Group", kind="place")
    db.add_all([npc, group])
    db.flush()
    if target == "none":
        db.add(PersonGroupMember(group_id=group.id))
    elif target == "both":
        db.add(PersonGroupMember(group_id=group.id, npc_id=npc.id, wa_article_id=article.wa_id))
    else:
        db.add(PersonGroupMember(group_id=group.id, npc_id=npc.id))
        db.add(PersonGroupMember(group_id=group.id, npc_id=npc.id, position=1))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# --- place maps ---------------------------------------------------------------------------


def test_place_map_is_unique_per_place_and_follows_its_place(db: Session) -> None:
    place = Place(key="carte-test", name="Mapped Place", kind="ville")
    db.add(place)
    db.flush()
    db.add(PlaceMap(place_id=place.id, title="Map", data={"pins": []}))
    db.commit()
    assert db.scalar(select(PlaceMap.data)) == {"pins": []}
    db.add(PlaceMap(place_id=place.id))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.delete(db.scalar(select(Place).where(Place.key == "carte-test")))
    db.commit()
    assert db.scalar(select(func.count()).select_from(PlaceMap)) == 0


# --- migrations ---------------------------------------------------------------------------


def test_migrations_0047_to_0050_downgrade_and_upgrade(db: Session) -> None:
    run_import(db)
    config = Config("alembic.ini")
    config.attributes["configure_logger"] = False
    db.rollback()
    db.close()
    bind = db.get_bind()
    command.downgrade(config, "0046")
    try:
        inspector = inspect(bind)
        tables = inspector.get_table_names()
        assert not {"person_groups", "person_group_members", "place_maps"} & set(tables)
        assert "category" not in {c["name"] for c in inspector.get_columns("organisations")}
        assert "tab" not in {c["name"] for c in inspector.get_columns("fiche_sections")}
    finally:
        command.upgrade(config, "head")
    inspector = inspect(bind)
    assert {"person_groups", "person_group_members", "place_maps"} <= set(
        inspector.get_table_names()
    )
    assert "ck_organisations_category" in {
        check["name"] for check in inspector.get_check_constraints("organisations")
    }
    assert "ck_fiche_sections_tab" in {
        check["name"] for check in inspector.get_check_constraints("fiche_sections")
    }
    assert "uq_place_maps_place_id" in {
        item["name"] for item in inspector.get_unique_constraints("place_maps")
    }
