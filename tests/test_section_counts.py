"""Home counts: what each section lists, from World Anvil articles AND app data, each item once."""

import re

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Npc, Organisation, Place, Role, WorldCategory
from app.sections import section_counts
from tests.factories import login, make_article, make_character, make_user


def _place(db: Session, key: str, **values: object) -> Place:
    place = Place(key=key, name=key, kind=str(values.pop("kind", "ville")), **values)
    db.add(place)
    db.commit()
    return place


def test_app_only_items_count_for_the_dm(db: Session) -> None:
    dm = make_user(db, "maitre", Role.DM)
    before = section_counts(db, dm)
    _place(db, "boo-uul")
    _place(db, "kharkhorin")
    db.add(Npc(key="gerel", name="Gerel", category="lore"))
    db.add(Npc(key="temuge", name="Temuge", category="encounter"))
    db.add(Organisation(key="khar-togoo", name="Khar Togoo"))
    db.commit()
    after = section_counts(db, dm)
    assert after["monde"] == before["monde"] + 2
    assert after["personnage"] == before["personnage"] + 2
    assert after["organisation"] == before["organisation"] + 1
    assert section_counts(db) == after


def test_nothing_is_counted_twice_with_a_wa_article(db: Session) -> None:
    dm = make_user(db, "maitre", Role.DM)
    city = make_article(db, "Alpha", template_type="settlement")
    db.add(WorldCategory(wa_id=city.wa_id, category="ville"))
    person = make_article(db, "Bob", template_type="person")
    guild = make_article(db, "La Guilde", template_type="organization")
    db.commit()
    _place(db, "alpha", wa_article_id=city.wa_id)
    db.add(Npc(key="bob", name="Bob", category="lore", wa_article_id=person.wa_id))
    db.add(Organisation(key="guilde", name="La Guilde", wa_article_id=guild.wa_id))
    db.commit()
    counts = section_counts(db, dm)
    assert counts["monde"] == 1
    assert counts["personnage"] == 1
    assert counts["organisation"] == 1


def test_a_player_counts_only_what_is_revealed_and_reachable(db: Session) -> None:
    dm = make_user(db, "maitre", Role.DM)
    alice = make_user(db, "alice")
    main = make_article(db, "Alice", template_type="person")
    make_character(db, "Alice", alice, main=main)
    _place(db, "hidden-city")
    db.add(Npc(key="secret", name="Secret", category="lore"))
    db.add(Organisation(key="secret-org", name="Secret Org"))
    db.commit()
    hidden = section_counts(db, alice)
    assert hidden["monde"] == 0
    assert hidden["organisation"] == 0
    assert section_counts(db, dm)["monde"] == 1
    assert hidden["personnage"] == 0  # never the hidden NPC

    revealed = Organisation(key="open-org", name="Open Org", visibility="joueurs")
    db.add(revealed)
    db.commit()
    assert section_counts(db, alice)["organisation"] == 1


def test_a_revealed_reachable_place_counts_for_the_player(db: Session) -> None:
    alice = make_user(db, "alice")
    article = make_article(db, "Alpha", template_type="settlement")
    db.add(WorldCategory(wa_id=article.wa_id, category="ville"))
    make_character(db, "Alice", alice, main=None, extras=[article])
    db.commit()
    root = _place(db, "alpha", wa_article_id=article.wa_id, visibility="joueurs")
    _place(db, "alpha-inn", kind="batiment", parent_id=root.id, visibility="joueurs")
    _place(db, "alpha-vault", kind="batiment", parent_id=root.id)
    assert section_counts(db, alice)["monde"] == 2  # the city article and the revealed inn


def test_home_shows_entries(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    _place(db, "boo-uul")
    login(client, "maitre")
    page = client.get("/mj").text
    assert re.search(r'data-section="monde".*?1 entry', page, re.S)
    assert "article" not in re.search(r"hub-card__count\">([^<]+)<", page).group(1)
