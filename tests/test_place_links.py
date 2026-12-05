"""Places named as text become links where the viewer may open them (invented data only)."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import (
    CharacterEvent,
    CharacterEventOrganization,
    CharacterProfile,
    Npc,
    Organisation,
    PlaceOccupant,
    RecapParticipant,
    Role,
    TimelineEvent,
)
from app.models import Place as PlaceRow
from app.services import dossiers, recaps
from app.services import scene_images as si
from app.services.access import dm_render_context
from app.services.place_links import PlaceResolver
from app.services.structures import Viewer
from tests.factories import login, make_article, make_character, make_user


def _place(
    db: Session,
    key: str,
    name: str,
    *,
    parent: PlaceRow | None = None,
    visibility: str = "mj",
    article: str | None = None,
    kind: str = "lieu",
) -> PlaceRow:
    row = PlaceRow(
        key=key,
        name=name,
        kind=kind,
        parent_id=parent.id if parent else None,
        visibility=visibility,
        wa_article_id=article,
    )
    db.add(row)
    db.commit()
    return row


def test_resolver_matches_names_without_accents_case_or_article(db: Session) -> None:
    _place(db, "marche", "Le Marché Noir")
    resolver = PlaceResolver(db, Viewer(dm=True))
    assert resolver.resolve("marche noir").href == "/mj/lieux/marche"
    assert resolver.resolve("LE MARCHÉ NOIR").href == "/mj/lieux/marche"
    assert resolver.resolve("Nowhere").href is None
    assert resolver.resolve("Nowhere").label == "Nowhere"


def test_ambiguous_name_has_no_link_unless_a_parent_decides(db: Session) -> None:
    north = _place(db, "north", "North Town", kind="ville")
    south = _place(db, "south", "South Town", kind="ville")
    _place(db, "north-inn", "The Inn", parent=north)
    _place(db, "south-inn", "The Inn", parent=south)
    resolver = PlaceResolver(db, Viewer(dm=True))
    assert resolver.resolve("The Inn").href is None
    assert resolver.resolve("The Inn · South Town").href == "/mj/lieux/south-inn"
    assert resolver.resolve("The Inn", parent="north town").href == "/mj/lieux/north-inn"


def test_a_name_without_its_trailing_gloss_matches_as_a_fallback(db: Session) -> None:
    _place(db, "vale", "Stone Vale (The Valley of Will)", kind="ville")
    resolver = PlaceResolver(db, Viewer(dm=True))
    assert resolver.resolve("Stone Vale").href == "/mj/lieux/vale"
    assert resolver.resolve("Stone Vale (The Valley of Will)").href == "/mj/lieux/vale"
    _place(db, "vale-ruin", "Stone Vale")
    resolver = PlaceResolver(db, Viewer(dm=True))
    assert resolver.resolve("Stone Vale").href == "/mj/lieux/vale-ruin"


def test_place_id_wins_and_needs_no_article(db: Session) -> None:
    row = _place(db, "cellar", "The Cellar")
    resolver = PlaceResolver(db, Viewer(dm=True))
    assert resolver.resolve("Something else", place_id=row.id).href == "/mj/lieux/cellar"


def test_player_gets_text_for_a_hidden_place_and_a_link_for_a_reachable_one(db: Session) -> None:
    player = make_user(db, "zed", Role.PLAYER)
    article = make_article(db, "Shared Town", template_type="settlement")
    make_character(db, "Zed Test", player, main=article)
    _place(db, "hidden-spot", "Hidden Spot")
    _place(db, "town", "Shared Town", visibility="joueurs", article=article.wa_id)
    resolver = PlaceResolver.for_user(db, player)
    assert resolver.resolve("Hidden Spot").href is None
    assert resolver.resolve("Shared Town").href == "/joueur/lieux/town"


def _recap_with_place(db: Session, place_name: str, player=None):
    recap = recaps.create_recap(db, 7, "Test")
    moment = recaps.add_moment(db, recap, "Scene")
    moment.place_name = place_name
    if player is not None:
        character = make_character(db, "Zed Test", player)
        recap.participants.append(
            RecapParticipant(position=1, character_id=character.id, label="Zed")
        )
        recaps.set_visibility(db, recap, "joueurs")
    db.commit()
    return recap


def test_recap_page_links_a_moment_place_by_name_for_the_dm(
    db: Session, client: TestClient
) -> None:
    make_user(db, "maitre", Role.DM)
    _place(db, "the-tavern", "The Tavern")
    _recap_with_place(db, "The Tavern")
    login(client, "maitre")
    html = client.get("/mj/aventure/sessions/7").text
    assert '<a href="/mj/lieux/the-tavern">The Tavern</a>' in html


def test_recap_page_for_a_player_keeps_a_hidden_place_as_text(
    db: Session, client: TestClient
) -> None:
    player = make_user(db, "zed", Role.PLAYER)
    _place(db, "the-tavern", "The Tavern")
    _recap_with_place(db, "The Tavern", player)
    login(client, "zed")
    html = client.get("/joueur/aventure/sessions/7").text
    assert "The Tavern" in html
    assert "/lieux/the-tavern" not in html


def test_tv_screen_has_no_link(db: Session, client: TestClient) -> None:
    make_user(db, "maitre", Role.DM)
    _place(db, "the-tavern", "The Tavern")
    recap = _recap_with_place(db, "The Tavern")
    si.show_recap(db, recap, 0)
    login(client, "maitre")
    html = client.get("/mj/display/etat").text
    assert "The Tavern" in html
    assert "<a " not in html
    assert "/lieux/" not in html


def test_dossier_event_place_links_to_the_place_fiche_without_any_article(db: Session) -> None:
    user = make_user(db, "zed", Role.PLAYER)
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Zed Test", user)
    db.add(CharacterProfile(character_id=character.id))
    db.add(
        CharacterEvent(
            character_id=character.id, position=1, title="Arrival", place_name="The Tavern"
        )
    )
    db.commit()
    _place(db, "the-tavern", "The Tavern")
    db.refresh(character)
    context = dm_render_context(db)
    dm_view = dossiers.build_dossier(character, context, lambda _a: None, dm=True)
    assert dm_view.events[0].place.href == "/mj/lieux/the-tavern"
    player_view = dossiers.build_dossier(character, context, lambda _a: None, dm=False)
    assert player_view.events[0].place.href is None


def test_timeline_event_place_links_for_the_dm_only_when_revealed_and_reachable(
    db: Session, client: TestClient, other_client: TestClient
) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "zed", Role.PLAYER)
    _place(db, "old-keep", "Old Keep")
    db.add(
        TimelineEvent(
            code="T1",
            title="A siege",
            start_year=100,
            place="Old Keep",
            importance="notable",
            origin="ajout",
            visibility="joueurs",
        )
    )
    db.commit()
    event = db.query(TimelineEvent).one()
    login(client, "maitre")
    html = client.get(f"/mj/chronologie?evenement={event.id}").text
    assert '<a href="/mj/lieux/old-keep">Old Keep</a>' in html
    login(other_client, "zed")
    page = other_client.get(f"/joueur/chronologie?evenement={event.id}").text
    assert "Old Keep" in page
    assert "/lieux/old-keep" not in page


def _org(db: Session, key: str, name: str, visibility: str = "mj") -> Organisation:
    row = Organisation(key=key, name=name, visibility=visibility)
    db.add(row)
    db.commit()
    return row


def test_organisation_names_link_to_the_app_fiche_without_any_article(db: Session) -> None:
    user = make_user(db, "zed", Role.PLAYER)
    _org(db, "guilde", "Guilde de Khüchniin")
    _org(db, "open-org", "Open Order", "joueurs")
    assert (
        PlaceResolver(db, Viewer(dm=True)).organisation("Guilde de Khuchniin").href
        == "/mj/organisations/guilde"
    )
    player = PlaceResolver.for_user(db, user)
    assert player.organisation("Guilde de Khüchniin").href is None
    assert player.organisation("Open Order").href == "/joueur/organisations/open-org"
    # A name that is neither a place nor an article still falls back to the organisation.
    assert PlaceResolver(db, Viewer(dm=True)).resolve("Guilde de Khüchniin").href == (
        "/mj/organisations/guilde"
    )


def test_dossier_event_organisation_links(db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    user = make_user(db, "zed", Role.PLAYER)
    character = make_character(db, "Zed Test", user)
    db.add(CharacterProfile(character_id=character.id))
    event = CharacterEvent(character_id=character.id, position=1, title="Oath", place_name="")
    event.organizations = [CharacterEventOrganization(position=0, name="Open Order")]
    db.add(event)
    db.commit()
    _org(db, "open-org", "Open Order", "joueurs")
    db.refresh(character)
    view = dossiers.build_dossier(character, dm_render_context(db), lambda _a: None, dm=True)
    assert view.events[0].organizations[0].href == "/mj/organisations/open-org"
    view = dossiers.build_dossier(character, dm_render_context(db), lambda _a: None, dm=False)
    assert view.events[0].organizations[0].href == "/joueur/organisations/open-org"


def test_place_page_lists_occupants_with_npc_links(db: Session, client: TestClient) -> None:
    make_user(db, "maitre", Role.DM)
    place = _place(db, "hall", "The Hall")
    npc = Npc(key="gatekeeper", name="Gatekeeper")
    db.add(npc)
    db.commit()
    db.add(PlaceOccupant(place_id=place.id, position=1, npc_id=npc.id, label="Gatekeeper"))
    db.add(PlaceOccupant(place_id=place.id, position=2, label="A drunk", spot="By the fire"))
    db.commit()
    login(client, "maitre")
    html = client.get("/mj/lieux/hall").text
    assert "People Usually Present" in html
    assert '<a href="/mj/pnj/gatekeeper">Gatekeeper</a>' in html
    assert "A drunk" in html


def test_archive_search_shows_no_empty_section_when_organisations_exist(
    db: Session, client: TestClient
) -> None:
    make_user(db, "maitre", Role.DM)
    _org(db, "guilde", "Guilde Test")
    login(client, "maitre")
    html = client.get("/mj/articles?section=organisation").text
    assert "Empty Section" not in html
    assert "Guilde Test" in html
