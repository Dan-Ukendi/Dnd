"""Names of app places, NPCs and organisations written in prose become links.

Visibility first: a player's text is byte-for-byte what it was without the hidden entities.
"""

import re

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import (
    CharacterProfile,
    CharacterRelation,
    LinkAlias,
    LinkExclusion,
    Npc,
    Organisation,
    Role,
)
from app.models import Place as PlaceRow
from app.services import linking
from app.services.access import dm_render_context, player_render_context
from app.services.places.structure_import import import_structures
from app.worldanvil.bbcode import render_bbcode, render_text_blocks
from app.worldanvil.linking import Matcher, Name, Target
from tests.factories import login, make_article, make_character, make_user

LINK_RE = re.compile(r'<a class="autolink[^"]*" href="([^"]+)"[^>]*>([^<]+)</a>')


def links(html: object) -> list[tuple[str, str]]:
    return LINK_RE.findall(str(html))


def place(
    db: Session,
    key: str,
    name: str,
    *,
    parent: PlaceRow | None = None,
    visibility: str = "mj",
    article: str | None = None,
    owner: Organisation | None = None,
) -> PlaceRow:
    row = PlaceRow(
        key=key,
        name=name,
        kind="lieu",
        parent_id=parent.id if parent else None,
        visibility=visibility,
        wa_article_id=article,
        app_owner_id=owner.id if owner else None,
    )
    db.add(row)
    db.commit()
    return row


def npc(db: Session, key: str, name: str, **values: object) -> Npc:
    row = Npc(key=key, name=name, **values)
    db.add(row)
    db.commit()
    return row


def organisation(db: Session, key: str, name: str, **values: object) -> Organisation:
    row = Organisation(key=key, name=name, **values)
    db.add(row)
    db.commit()
    return row


def dm(db: Session, text: str, current: str | None = None) -> list[tuple[str, str]]:
    return links(render_bbcode(text, dm_render_context(db, current=current)))


# --- the matcher: strict names ---------------------------------------------------------------


def strict_matcher(*names: str) -> Matcher:
    targets = [Target(f"t{index}", name, "lieu", "Place") for index, name in enumerate(names)]
    return Matcher.build(
        targets,
        [Name(target.title, target.wa_id, is_title=False, strict=True) for target in targets],
    )


def found(matcher: Matcher, text: str) -> list[str]:
    return [text[item.start : item.end] for item in matcher.find(text) if item.wa_id]


def test_a_strict_name_needs_its_capitals() -> None:
    matcher = strict_matcher("The Bronze Door", "La chambre de Maelle")
    assert found(matcher, "Behind the Bronze Door, a bronze door.") == ["the Bronze Door"]
    assert found(matcher, "The bronze Door") == []
    assert found(matcher, "Dans la chambre de Maelle.") == ["la chambre de Maelle"]
    assert found(matcher, "dans la chambre de maelle") == []
    assert found(matcher, "LA CHAMBRE DE MAELLE") == ["LA CHAMBRE DE MAELLE"]


def test_a_one_word_name_stored_with_an_article_needs_a_determiner() -> None:
    matcher = strict_matcher("The Ringwell", "L'Gouffre", "Le Nugoon", "Halvard")
    assert found(matcher, "Druid (Ringwell of the Moon)") == []
    assert found(matcher, "They met at the Ringwell.") == ["the Ringwell"]
    assert found(matcher, "au bord de l'Gouffre, près du Nugoon") == ["l'Gouffre", "Nugoon"]
    assert found(matcher, "Halvard waits.") == ["Halvard"]


def test_an_exclusion_blocks_a_strict_name_with_or_without_its_article() -> None:
    targets = [Target("t", "The Bronze Door", "lieu", "Place")]
    names = [Name("The Bronze Door", "t", is_title=False, strict=True)]
    for term in ("Bronze Door", "The Bronze Door"):
        matcher = Matcher.build(targets, names, [term])
        assert found(matcher, "the Bronze Door") == []


# --- the DM ----------------------------------------------------------------------------------


def test_dm_gets_a_link_for_each_kind_of_app_entity(db: Session) -> None:
    place(db, "bronze-door", "The Bronze Door")
    npc(db, "halvard", "Halvard")
    organisation(db, "grey-order", "L'Ordre Gris")
    text = "Halvard, de l'Ordre Gris, garde the Bronze Door. HALVARD dort. halvard l'ordre gris"
    assert dm(db, text) == [
        ("/mj/pnj/halvard", "Halvard"),
        ("/mj/organisations/grey-order", "l'Ordre Gris"),
        ("/mj/lieux/bronze-door", "the Bronze Door"),
    ]
    html = str(render_bbcode(text, dm_render_context(db)))
    assert 'class="autolink autolink--personnage" href="/mj/pnj/halvard"' in html
    assert 'aria-label="Halvard, character entry"' in html
    assert 'class="autolink autolink--lieu" href="/mj/lieux/bronze-door"' in html
    assert 'class="autolink autolink--organisation"' in html


def test_plain_toml_texts_and_accents_link_too(db: Session) -> None:
    place(db, "khogno", "Khögnö Üs (La Vieille Cendre)")
    html = render_text_blocks(
        "On monte vers Khogno Us.\n\nPuis vers la Vieille Cendre.", dm_render_context(db)
    )
    assert links(html) == [("/mj/lieux/khogno", "Khogno Us")]


def test_a_gloss_name_links_whole_without_its_gloss_and_by_its_gloss(db: Session) -> None:
    place(db, "yasny", "Yasny Teerem (the Bone Mills)")
    place(db, "agui", "Agui (the Caves)")
    assert dm(db, "At Yasny Teerem (the Bone Mills).") == [
        ("/mj/lieux/yasny", "Yasny Teerem (the Bone Mills)")
    ]
    assert dm(db, "At Yasny Teerem.") == [("/mj/lieux/yasny", "Yasny Teerem")]
    assert dm(db, "At the Bone Mills.") == [("/mj/lieux/yasny", "the Bone Mills")]
    # A one-word gloss and a short one-word name never link alone; the whole name does.
    assert dm(db, "Down in the Caves, in Agui.") == []
    assert dm(db, "Agui (the Caves) is cold.") == [("/mj/lieux/agui", "Agui (the Caves)")]


def test_ordinary_names_do_not_link(db: Session) -> None:
    place(db, "cave", "La cave")
    place(db, "hall", "La grande salle")
    place(db, "wall", "The Wall")
    npc(db, "bob", "Bob")
    npc(db, "dorj", "Dorj")
    assert dm(db, "Bob descend à la cave, passe la grande salle, sees the Wall. Dorj.") == [
        ("/mj/pnj/dorj", "Dorj")
    ]
    index = linking.link_index(db)
    reasons = {item.entity.key: item.reason for item in index.skipped}
    assert reasons == {
        "cave": linking.SKIP_COMMON,
        "hall": linking.SKIP_COMMON,
        "wall": linking.SKIP_SHORT,
        "bob": linking.SKIP_SHORT,
    }


def test_first_occurrence_only_and_never_the_current_fiche(db: Session) -> None:
    place(db, "bronze-door", "The Bronze Door")
    npc(db, "halvard", "Halvard")
    text = "Halvard opens the Bronze Door. Halvard shuts the Bronze Door."
    assert dm(db, text) == [
        ("/mj/pnj/halvard", "Halvard"),
        ("/mj/lieux/bronze-door", "the Bronze Door"),
    ]
    assert dm(db, text, current=linking.app_token(linking.PLACE, "bronze-door")) == [
        ("/mj/pnj/halvard", "Halvard")
    ]
    assert dm(db, text, current=linking.app_token(linking.NPC, "halvard")) == [
        ("/mj/lieux/bronze-door", "the Bronze Door")
    ]


def test_no_link_in_headings_links_or_code(db: Session) -> None:
    npc(db, "halvard", "Halvard")
    text = "[h2]Halvard[/h2][url=https://example.org]Halvard[/url] [code]Halvard[/code]"
    assert dm(db, text) == []


def test_same_name_twice_is_a_conflict_listed_for_the_dm(db: Session, client: TestClient) -> None:
    place(db, "shed-a", "The Drying Shed")
    place(db, "shed-b", "The Drying Shed")
    place(db, "cave", "La cave")
    assert dm(db, "In the Drying Shed.") == []
    index = linking.link_index(db)
    assert index.matcher.conflicts == {"drying shed": ("place:shed-a", "place:shed-b")}
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    page = client.get("/mj/liens").text
    assert 'href="/mj/lieux/shed-a"' in page and 'href="/mj/lieux/shed-b"' in page
    assert "Names Left as Plain Text" in page and 'href="/mj/lieux/cave"' in page
    assert "<details open" not in page


def test_a_place_and_the_organisation_seated_there_share_a_name_the_place_wins(
    db: Session,
) -> None:
    house = organisation(db, "fire-house", "Galyn Test (Fire House)")
    place(db, "fire-house-place", "Galyn Test (Fire House)", owner=house)
    organisation(db, "twin", "Lone Twin")
    place(db, "twin-place", "Lone Twin")
    assert dm(db, "The Galyn Test and its Fire House.") == [
        ("/mj/lieux/fire-house-place", "Galyn Test")
    ]
    assert dm(db, "Lone Twin.") == []


def test_dossier_alias_and_dm_exclusion_block_an_app_name(db: Session) -> None:
    npc(db, "halvard", "Halvard")
    npc(db, "the-crow", "Le Corbeau Noir")
    place(db, "bronze-door", "The Bronze Door")
    assert len(dm(db, "Halvard, le Corbeau Noir, the Bronze Door")) == 3
    player = make_user(db, "zed", Role.PLAYER)
    character = make_character(db, "Zed Test", player)
    db.add(CharacterProfile(character_id=character.id, aliases=[{"name": "Le Corbeau Noir"}]))
    db.commit()
    linking.add_exclusion(db, "The Bronze Door")
    assert dm(db, "Halvard, le Corbeau Noir, the Bronze Door") == [("/mj/pnj/halvard", "Halvard")]
    reasons = {item.entity.key: item.reason for item in linking.link_index(db).skipped}
    assert reasons == {"the-crow": linking.SKIP_DOSSIER}
    db.delete(db.get(LinkExclusion, db.query(LinkExclusion).one().id))
    db.commit()
    assert ("/mj/lieux/bronze-door", "the Bronze Door") in dm(db, "the Bronze Door")


# --- app entity against World Anvil ----------------------------------------------------------


def test_a_world_anvil_title_keeps_its_name_against_an_unrelated_app_entity(db: Session) -> None:
    article = make_article(db, "Halvard")
    npc(db, "halvard", "Halvard")
    assert dm(db, "Halvard waits.") == [(f"/mj/articles/{article.wa_id}", "Halvard")]
    reasons = {item.entity.key: item.reason for item in linking.link_index(db).skipped}
    assert reasons == {"halvard": linking.SKIP_ARTICLE}


def test_a_dm_alias_keeps_its_name_against_an_app_entity(db: Session) -> None:
    article = make_article(db, "Ser Halvard the Grey")
    db.add(LinkAlias(alias="Halvard", wa_article_id=article.wa_id))
    db.commit()
    npc(db, "halvard", "Halvard")
    assert dm(db, "Halvard waits.") == [(f"/mj/articles/{article.wa_id}", "Halvard")]


def test_an_entity_that_carries_the_article_wins_the_app_fiche(db: Session) -> None:
    article = make_article(db, "Khara Test", template_type="settlement")
    place(db, "khara", "Khara Test (La Lance)", article=article.wa_id)
    assert dm(db, "Vers Khara Test, puis Khara Test (La Lance).") == [
        ("/mj/lieux/khara", "Khara Test")
    ]
    # One page, two ids: neither its fiche nor its article links to itself.
    assert dm(db, "Khara Test", current=linking.app_token(linking.PLACE, "khara")) == []
    assert dm(db, "Khara Test", current=article.wa_id) == []
    # An explicit World Anvil mention still opens the article.
    html = str(render_bbcode(f"@[Khara Test](settlement:{article.wa_id})", dm_render_context(db)))
    assert f"/mj/articles/{article.wa_id}" in html


# --- players ---------------------------------------------------------------------------------


def test_hidden_entities_change_nothing_for_a_player(db: Session) -> None:
    player = make_user(db, "zed", Role.PLAYER)
    shared = make_article(db, "Khara Test", template_type="settlement")
    make_character(db, "Zed Test", player, main=make_article(db, "Zed Test"), extras=[shared])
    text = (
        "La Guilde de Khara Test recrute. Halvard, de l'Ordre Gris, garde the Bronze Door "
        "à Khara Test (La Lance), près de Lone Hall."
    )
    before = str(render_bbcode(text, player_render_context(db, player)))
    assert links(before) == [(f"/joueur/articles/{shared.wa_id}", "Khara Test")]

    place(db, "khara", "Khara Test (La Lance)", article=shared.wa_id)
    place(db, "guild", "La Guilde de Khara Test")
    place(db, "bronze-door", "The Bronze Door")
    place(db, "lone-hall", "Lone Hall", visibility="joueurs", parent=None)
    hidden_parent = place(db, "vault", "Deep Vault")
    place(db, "inner", "Inner Vault", visibility="joueurs", parent=hidden_parent)
    npc(db, "halvard", "Halvard", visibility="joueurs")
    organisation(db, "grey-order", "L'Ordre Gris")

    assert len(dm(db, text)) >= 4
    after = str(render_bbcode(text + " Inner Vault.", player_render_context(db, player)))
    assert after.replace(" Inner Vault.", "") == before
    assert linking.link_index(db).for_tokens(frozenset()) is linking.link_index(db).base


def test_a_player_gets_links_only_for_what_the_fiche_rules_open(db: Session) -> None:
    player = make_user(db, "zed", Role.PLAYER)
    other = make_user(db, "yan", Role.PLAYER)
    town_article = make_article(db, "Shared Town", template_type="settlement")
    make_character(db, "Zed Test", player, main=town_article)
    make_character(db, "Yan Test", other, main=make_article(db, "Yan Test"))
    town = place(db, "town", "Shared Town", visibility="joueurs", article=town_article.wa_id)
    place(db, "forge", "The Ember Forge", visibility="joueurs", parent=town)
    place(db, "cellar", "The Sealed Cellar", parent=town)
    npc(db, "smith", "Orsolya", visibility="joueurs", place_id=town.id)
    npc(db, "spy", "Vesna", place_id=town.id)
    organisation(db, "open-order", "The Open Order", visibility="joueurs")
    organisation(db, "closed-order", "The Closed Order")
    text = (
        "In Shared Town, Orsolya of the Open Order works at the Ember Forge; Vesna of the "
        "Closed Order hides in the Sealed Cellar."
    )
    assert links(render_bbcode(text, player_render_context(db, player))) == [
        ("/joueur/lieux/town", "Shared Town"),
        ("/joueur/pnj/smith", "Orsolya"),
        ("/joueur/organisations/open-order", "the Open Order"),
        ("/joueur/lieux/forge", "the Ember Forge"),
    ]
    # The other player cannot reach the town: only the revealed organisation links.
    assert links(render_bbcode(text, player_render_context(db, other))) == [
        ("/joueur/organisations/open-order", "the Open Order")
    ]


def test_an_npc_opened_only_through_a_relation_is_not_linked_from_prose(db: Session) -> None:
    player = make_user(db, "zed", Role.PLAYER)
    character = make_character(db, "Zed Test", player, main=make_article(db, "Zed Test"))
    row = npc(db, "mother", "Ilsabet")
    db.add(
        CharacterRelation(
            character_id=character.id,
            position=1,
            category="famille",
            name="Ilsabet",
            npc_id=row.id,
        )
    )
    db.commit()
    assert links(render_bbcode("Ilsabet waits.", player_render_context(db, player))) == []


def test_player_pages_serve_no_link_to_a_hidden_entity(db: Session, client: TestClient) -> None:
    player = make_user(db, "zed", Role.PLAYER)
    article = make_article(db, "Zed Test", content="Zed met Halvard at the Bronze Door.")
    make_character(db, "Zed Test", player, main=make_article(db, "Zed Sheet"), extras=[article])
    npc(db, "halvard", "Halvard")
    place(db, "bronze-door", "The Bronze Door")
    login(client, "zed")
    page = client.get(f"/joueur/articles/{article.wa_id}").text
    assert "Zed met Halvard at the Bronze Door." in page
    assert "/pnj/halvard" not in page and "/lieux/bronze-door" not in page
    assert client.get("/joueur/pnj/halvard").status_code == 404


# --- the cache -------------------------------------------------------------------------------


def test_the_matcher_follows_an_import_and_an_edit(db: Session) -> None:
    assert dm(db, "Maelis guards the Amber Gate.") == []
    data = {
        "places": [{"key": "amber-gate", "name": "The Amber Gate", "kind": "lieu"}],
        "npcs": [{"key": "maelis", "name": "Maelis"}],
    }
    import_structures(db, [("test.toml", data)])
    db.expire_all()
    assert dm(db, "Maelis guards the Amber Gate.") == [
        ("/mj/pnj/maelis", "Maelis"),
        ("/mj/lieux/amber-gate", "the Amber Gate"),
    ]
    cached = linking.link_index(db)
    assert linking.link_index(db) is cached
    data["npcs"][0]["name"] = "Maelis Thorn"
    import_structures(db, [("test.toml", data)])
    db.expire_all()
    assert linking.link_index(db) is not cached
    assert dm(db, "Maelis and Maelis Thorn.") == [("/mj/pnj/maelis", "Maelis Thorn")]


def test_fiche_pages_link_other_entities_and_never_themselves(
    db: Session, client: TestClient
) -> None:
    make_user(db, "maitre", Role.DM)
    place(db, "amber-gate", "The Amber Gate")
    row = npc(db, "maelis", "Maelis")
    row.description = "Maelis guards the Amber Gate."
    db.commit()
    login(client, "maitre")
    page = client.get("/mj/pnj/maelis").text
    assert ("/mj/lieux/amber-gate", "the Amber Gate") in links(page)
    assert "/mj/pnj/maelis" not in [href for href, _label in links(page)]
