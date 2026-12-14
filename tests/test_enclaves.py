from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Place, Role, WorldCategory
from app.services.places.structure_import import import_structures
from tests.factories import login, make_article, make_character, make_user

COUNTRY_RAW = {"articleMetadata": '{ "variant": "country" }'}
ENCLAVE = "Le royaume des drow"
CITY_NAME = "La Vallée"


def _setup(db: Session, enclave_visibility: str = "joueurs"):
    make_user(db, "maitre", Role.DM)
    alice = make_user(db, "alice")
    nation = make_article(db, "Le Khaanat", template_type="organization", raw=COUNTRY_RAW)
    city = make_article(db, CITY_NAME, template_type="settlement")
    for article, category in ((nation, "pays"), (city, "ville")):
        db.add(WorldCategory(wa_id=article.wa_id, category=category))
    db.commit()
    make_character(db, "Khaetar", alice, extras=[nation, city])
    base = {"source": "Le Khaanat", "visibility": "joueurs"}
    import_structures(
        db,
        [
            (
                "t.toml",
                {
                    "places": [
                        {
                            "key": "khaanat",
                            "name": "Le Khaanat",
                            "kind": "territoire",
                            "article": "Le Khaanat",
                            **base,
                        },
                        {
                            "key": "vallee",
                            "name": CITY_NAME,
                            "kind": "ville",
                            "parent": "khaanat",
                            "article": CITY_NAME,
                            **base,
                        },
                        {
                            "key": "royaume-des-drow",
                            "name": ENCLAVE,
                            "kind": "territoire",
                            "parent": "khaanat",
                            "enclave": True,
                            **{**base, "visibility": enclave_visibility},
                        },
                        {
                            "key": "cite-drow",
                            "name": "La cité drow",
                            "kind": "ville",
                            "parent": "royaume-des-drow",
                            **base,
                        },
                    ]
                },
            )
        ],
    )
    db.expire_all()
    return nation, city


def _enclaves_block(html: str) -> str:
    start = html.index('id="monde-enclaves"')
    return html[start : html.index("</section>", start)]


def test_country_lists_enclaves_apart_from_cities(db: Session, client: TestClient) -> None:
    nation, _ = _setup(db)
    assert db.query(Place).filter_by(key="royaume-des-drow").one().is_enclave is True
    login(client, "maitre")
    html = client.get(f"/mj/articles/{nation.wa_id}").text
    block = _enclaves_block(html)
    assert "Enclaves" in block
    assert "Independent territories inside its borders" in block
    assert ENCLAVE in block
    assert "/mj/lieux/royaume-des-drow" in block
    assert "La cité drow" not in block
    assert CITY_NAME not in block


def test_enclave_page_names_host_country(db: Session, client: TestClient) -> None:
    nation, _ = _setup(db)
    login(client, "maitre")
    html = client.get("/mj/lieux/royaume-des-drow").text
    assert "Host country" in html
    assert f"/mj/articles/{nation.wa_id}" in html
    assert "independent territory" in html.lower()
    plain = client.get("/mj/lieux/cite-drow").text
    assert "Host country" not in plain


def test_visible_enclave_for_player_and_hidden_one_absent(
    db: Session, client: TestClient, other_client: TestClient
) -> None:
    nation, _ = _setup(db)
    login(client, "alice")
    html = client.get(f"/joueur/articles/{nation.wa_id}").text
    assert ENCLAVE in _enclaves_block(html)
    page = client.get("/joueur/lieux/royaume-des-drow")
    assert page.status_code == 200
    assert "Host country" in page.text


def test_hidden_enclave_is_absent_for_players(db: Session, client: TestClient) -> None:
    nation, _ = _setup(db, enclave_visibility="mj")
    login(client, "alice")
    html = client.get(f"/joueur/articles/{nation.wa_id}").text
    assert ENCLAVE not in html
    assert client.get("/joueur/lieux/royaume-des-drow").status_code == 404
