"""Shops: TOML import, DM open/close (one at a time), catalogue, purses and purchases."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Character, CharacterPurchase, Place, Role, Shop, ShopItem
from app.services import shops as shop_rules
from app.services.characters import play as play_rules
from app.services.characters.dossiers import import_dossier
from app.services.shops import ShopError, import_shops, load_shop_file
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user

SHOP_TOML = """
[[shops]]
key = "guilde"
name = "Adventurers' Guild Counter"
description = "A busy counter."
keeper = "Maren"
[[shops.sections]]
name = "Weapons"
[[shops.sections.items]]
name = "Longsword"
price = "15 GP"
category = "Martial Melee Weapon"
text = "1d8 Slashing, Range 30 ft."
[[shops.sections.items]]
name = "Moon Blade"
price = "1,500 GP"
rarity = "Rare"
attunement = true
stock = 3
[[shops.sections]]
name = "Potions"
[[shops.sections.items]]
name = "Potion of Healing"
price = "50 GP"
"""

OTHER_TOML = """
[[shops]]
key = "forge"
name = "The Forge"
[[shops.sections]]
name = "Armor"
[[shops.sections.items]]
name = "Shield"
price = "10 GP"
"""


def _load(tmp_path: Path, text: str) -> list:
    path = tmp_path / "shops.toml"
    path.write_text(text, encoding="utf-8")
    return load_shop_file(path)


def _import(db: Session, tmp_path: Path, text: str = SHOP_TOML) -> None:
    import_shops(db, _load(tmp_path, text))


def test_import_valid_and_idempotent_keeps_open_state(db: Session, tmp_path: Path) -> None:
    lines = import_shops(db, _load(tmp_path, SHOP_TOML))
    assert [line.status for line in lines] == ["created"]
    shop = db.scalars(select(Shop)).one()
    assert [len(s.items) for s in shop.sections] == [2, 1]
    assert shop.sections[0].items[1].attunement is True
    shop.is_open = True
    db.commit()
    lines = import_shops(db, _load(tmp_path, SHOP_TOML.replace("Longsword", "Greatsword")))
    assert [line.status for line in lines] == ["updated"]
    db.expire_all()
    shop = db.scalars(select(Shop)).one()
    assert shop.is_open is True
    assert db.scalars(select(Shop)).all().__len__() == 1
    assert shop.sections[0].items[0].name == "Greatsword"
    assert sum(len(s.items) for s in shop.sections) == 3


@pytest.mark.parametrize(
    "text",
    [
        SHOP_TOML.replace('keeper = "Maren"', 'keeper = "Maren"\nmood = "x"'),
        SHOP_TOML.replace('price = "15 GP"', ""),
        SHOP_TOML.replace('rarity = "Rare"', 'rarity = "Mythic"'),
        SHOP_TOML.replace("stock = 3", 'stock = "3"'),
        SHOP_TOML.replace('key = "guilde"', 'key = "Guilde Shop"'),
        SHOP_TOML.replace("attunement = true", 'attunement = "yes"'),
        SHOP_TOML.replace('keeper = "Maren"', 'keeper = "Maren"\ntype = "bazaar"'),
        SHOP_TOML.replace('keeper = "Maren"', 'keeper = "Maren"\nplace = "Not A Key"'),
    ],
)
def test_import_rejects_bad_files(tmp_path: Path, text: str) -> None:
    with pytest.raises(ShopError):
        _load(tmp_path, text)


def test_dry_run_writes_nothing(db: Session, tmp_path: Path) -> None:
    import_shops(db, _load(tmp_path, SHOP_TOML), dry_run=True)
    assert db.scalars(select(Shop)).all() == []


def _players(db: Session, client: TestClient) -> None:
    make_user(db, "maitre", Role.DM)
    player = make_user(db, "zilvra")
    make_character(db, "Zilvra", player)


def test_dm_opens_one_shop_at_a_time(db: Session, client: TestClient, tmp_path: Path) -> None:
    _import(db, tmp_path)
    _import(db, tmp_path, OTHER_TOML)
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    page = client.get("/mj/boutiques")
    assert page.status_code == 200
    assert "Open for the Players" in page.text
    assert "Open for the players" not in page.text
    ids = {s.key: s.id for s in db.scalars(select(Shop))}
    token = csrf_token(client, "/mj/boutiques")
    for key in ("guilde", "forge"):
        response = client.post(
            f"/mj/boutiques/{ids[key]}/ouvrir", data={"csrf_token": token}, follow_redirects=False
        )
        assert response.status_code == 303
    db.expire_all()
    assert {s.key: s.is_open for s in db.scalars(select(Shop))} == {"guilde": False, "forge": True}
    assert "Open for the players" in client.get("/mj/boutiques").text
    assert "Longsword" in client.get(f"/mj/boutiques/{ids['guilde']}").text
    client.post(
        f"/mj/boutiques/{ids['forge']}/fermer", data={"csrf_token": token}, follow_redirects=False
    )
    db.expire_all()
    assert not any(s.is_open for s in db.scalars(select(Shop)))
    assert client.get("/mj/boutiques/9999").status_code == 404


def test_dm_list_empty_state(db: Session, client: TestClient) -> None:
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    assert "import-shops" in client.get("/mj/boutiques").text


def test_player_sees_open_shop_and_nav(db: Session, client: TestClient, tmp_path: Path) -> None:
    _import(db, tmp_path)
    _players(db, client)
    login(client, "zilvra")
    closed = client.get("/joueur/boutique")
    assert closed.status_code == 200
    assert "No shop is open. Your DM opens one" in closed.text
    assert "/joueur/boutique" not in client.get("/joueur/jets").text
    shop = db.scalars(select(Shop)).one()
    shop.is_open = True
    db.commit()
    page = client.get("/joueur/boutique")
    assert "Adventurers&#39; Guild Counter" in page.text
    assert "Shopkeeper: Maren" in page.text
    for text in ("Longsword", "Moon Blade", "Potions", "1,500 GP", "Requires Attunement"):
        assert text in page.text
    assert "3 in stock" in page.text
    assert "9 m" in page.text
    # One section tile per section, the Rare item in the showcase, no purse without coins.
    assert page.text.count('class="action-tile action-tile--') == 2
    assert 'data-shop-show="shop-item-' in page.text
    assert "No coins are listed in your inventory." in page.text
    assert "data-shop-buy" in page.text
    assert "bottom-nav--six" in page.text
    assert 'href="/joueur/boutique"' in client.get("/joueur/jets").text
    assert bare_numbers(page.text) == []
    assert bare_numbers(closed.text) == []


def test_player_cannot_reach_dm_pages_and_csrf(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    _import(db, tmp_path)
    _players(db, client)
    shop = db.scalars(select(Shop)).one()
    login(client, "zilvra")
    assert client.get("/mj/boutiques").status_code == 404
    assert client.get(f"/mj/boutiques/{shop.id}").status_code == 404
    token = csrf_token(client, "/joueur/boutique")
    denied = client.post(
        f"/mj/boutiques/{shop.id}/ouvrir", data={"csrf_token": token}, follow_redirects=False
    )
    assert denied.status_code == 404


def test_post_needs_csrf(db: Session, client: TestClient, tmp_path: Path) -> None:
    _import(db, tmp_path)
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    shop = db.scalars(select(Shop)).one()
    assert client.post(f"/mj/boutiques/{shop.id}/ouvrir", follow_redirects=False).status_code == 403
    assert client.post(f"/mj/boutiques/{shop.id}/fermer", follow_redirects=False).status_code == 403
    db.expire_all()
    assert db.scalars(select(Shop)).one().is_open is False


# --- Purses and purchases ---

DOSSIER = {
    "character": "Zilvra",
    "inventory": [
        {"name": "Gold Pieces", "quantity": 60, "category": "Money"},
        {"name": "Silver Pieces", "quantity": 5},
        {"name": "Potion of Healing", "quantity": 1, "category": "Consumable"},
    ],
    "combat": {"resources": [{"name": "Potion of Healing", "uses": 1, "recharge": "Consumable"}]},
}


def _party(db: Session, tmp_path: Path, *, is_open: bool = True) -> Character:
    """The guild shop (open), the DM, Zilvra with 60 GP 5 SP and one tracked Potion of Healing."""
    _import(db, tmp_path)
    make_user(db, "maitre", Role.DM)
    character = make_character(db, "Zilvra", make_user(db, "zilvra"))
    import_dossier(db, dict(DOSSIER), "zilvra.toml")
    shop = db.scalars(select(Shop)).one()
    shop.is_open = is_open
    db.commit()
    return character


def _item(db: Session, name: str) -> ShopItem:
    return db.scalars(select(ShopItem).where(ShopItem.name == name)).one()


def _buy(client: TestClient, character: Character, item: ShopItem, quantity: int = 1) -> object:
    token = csrf_token(client, "/joueur/boutique")
    return client.post(
        f"/jeu/{character.id}/boutique/{item.id}/acheter",
        data={"csrf_token": token, "quantity": str(quantity)},
        headers={"HX-Request": "true"},
    )


def _purse(db: Session, character: Character) -> str:
    db.expire_all()
    return shop_rules.purse_of(db.get(Character, character.id)).label


def test_prices_and_change() -> None:
    assert shop_rules.price_copper("1,500 GP") == 150000
    assert shop_rules.price_copper("5 CP") == 5
    assert shop_rules.price_copper("2 SP") == 20
    assert shop_rules.price_copper("ask the keeper") is None
    assert shop_rules.coins_label(6045) == "60 GP, 4 SP, 5 CP"
    assert shop_rules.coins_label(0) == "0 GP"
    assert shop_rules.section_style("Adventuring Gear")[0] == "compass"
    assert shop_rules.section_style("Magic Wondrous Items")[0] == "gem"


def test_purchase_takes_the_coins_and_fills_the_inventory(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    character = _party(db, tmp_path)
    login(client, "zilvra")
    page = client.get("/joueur/boutique")
    assert "60 GP, 5 SP" in page.text
    assert page.text.count('data-afford="no"') == 1  # the Moon Blade
    response = _buy(client, character, _item(db, "Longsword"))
    assert response.status_code == 200
    assert "Bought Longsword for 15 GP. Purse: 45 GP, 5 SP." in response.headers["HX-Trigger"]
    assert "/annuler" in response.headers["HX-Trigger"]
    assert 'id="shop-purse"' in response.text and "45 GP, 5 SP" in response.text
    assert _purse(db, character) == "45 GP, 5 SP"
    sheet = client.get("/joueur/fiche").text
    assert "Longsword" in sheet and "Bought" in sheet
    assert "Gold Pieces" in sheet and "× 45" in sheet
    assert "× 60" not in sheet
    assert bare_numbers(client.get("/joueur/boutique").text) == []
    # The DM sees the bought item in the dossier and the purchase in the log.
    other = TestClient(client.app, base_url="http://testserver")
    login(other, "maitre")
    assert "Longsword" in other.get(f"/mj/personnages/{character.id}").text
    log = other.get("/mj/boutiques").text
    assert "Longsword" in log and "Listed at 15 GP" in log and "Purse: <strong>45 GP, 5 SP" in log


def test_purchase_refused_without_enough_coins(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    character = _party(db, tmp_path)
    login(client, "zilvra")
    response = _buy(client, character, _item(db, "Moon Blade"))
    assert response.status_code == 200
    assert "Not enough coins" in response.headers["HX-Trigger"]
    assert '"kind": "error"' in response.headers["HX-Trigger"]
    assert db.scalars(select(CharacterPurchase)).all() == []
    assert _purse(db, character) == "60 GP, 5 SP"
    # Five Longswords cost 75 GP: too much for 60 GP 5 SP; four pass, with change.
    assert (
        "Not enough coins"
        in _buy(client, character, _item(db, "Longsword"), 5).headers["HX-Trigger"]
    )
    assert (
        "Bought 4 \\u00d7 Longsword"
        in _buy(client, character, _item(db, "Longsword"), 4).headers["HX-Trigger"]
    )
    assert _purse(db, character) == "5 SP"


def test_stock_goes_down_and_sells_out(db: Session, client: TestClient, tmp_path: Path) -> None:
    character = _party(db, tmp_path)
    blade = _item(db, "Moon Blade")
    blade.price = "10 GP"
    db.commit()
    login(client, "zilvra")
    assert "Only 2 Moon Blade left" not in _buy(client, character, blade, 2).headers["HX-Trigger"]
    page = client.get("/joueur/boutique").text
    assert "Only 1 left" in page
    assert (
        "Only 1 Moon Blade left in stock" in _buy(client, character, blade, 2).headers["HX-Trigger"]
    )
    response = _buy(client, character, blade)
    assert "Sold out" in response.text and "data-sold" in response.text
    assert "Moon Blade is sold out." in _buy(client, character, blade).headers["HX-Trigger"]
    assert _purse(db, character) == "30 GP, 5 SP"
    # Unlimited stock stays unlimited, and a shop re-import keeps what was sold.
    import_shops(db, _load(tmp_path, SHOP_TOML.replace("1,500 GP", "10 GP")))
    assert "Sold out" in client.get("/joueur/boutique").text
    sword = _item(db, "Longsword")
    assert "Bought 2 \\u00d7 Longsword" in _buy(client, character, sword, 2).headers["HX-Trigger"]
    assert "in stock" not in _buy(client, character, sword).text


def test_undo_refunds_and_restores_stock(db: Session, client: TestClient, tmp_path: Path) -> None:
    character = _party(db, tmp_path)
    blade = _item(db, "Moon Blade")
    blade.price = "10 GP"
    db.commit()
    login(client, "zilvra")
    _buy(client, character, _item(db, "Longsword"))
    _buy(client, character, blade)
    first, last = db.scalars(select(CharacterPurchase).order_by(CharacterPurchase.id)).all()
    token = csrf_token(client, "/joueur/boutique")
    headers = {"HX-Request": "true"}
    url = f"/jeu/{character.id}/boutique/achats/{{}}/annuler"
    # Only the latest purchase can be undone by the player.
    late = client.post(url.format(first.id), data={"csrf_token": token}, headers=headers)
    assert "Too late to undo" in late.headers["HX-Trigger"]
    done = client.post(url.format(last.id), data={"csrf_token": token}, headers=headers)
    assert "Moon Blade returned, 10 GP refunded. Purse: 45 GP, 5 SP." in done.headers["HX-Trigger"]
    assert "3 in stock" in done.text
    assert [p.item_name for p in db.scalars(select(CharacterPurchase))] == ["Longsword"]
    again = client.post(url.format(last.id), data={"csrf_token": token}, headers=headers)
    assert "already cancelled" in again.headers["HX-Trigger"]
    assert "Moon Blade" not in client.get("/joueur/fiche").text


def test_other_players_character_closed_shop_and_foreign_item(
    db: Session, client: TestClient, other_client: TestClient, tmp_path: Path
) -> None:
    character = _party(db, tmp_path)
    make_character(db, "Khaetar", make_user(db, "keator"))
    sword = _item(db, "Longsword")
    login(other_client, "keator")
    assert _buy(other_client, character, sword).status_code == 404
    login(client, "zilvra")
    token = csrf_token(client, "/joueur/boutique")
    no_csrf = client.post(f"/jeu/{character.id}/boutique/{sword.id}/acheter")
    assert no_csrf.status_code == 403
    assert (
        "no longer for sale"
        in client.post(
            f"/jeu/{character.id}/boutique/99999/acheter",
            data={"csrf_token": token},
            headers={"HX-Request": "true"},
        ).headers["HX-Trigger"]
    )
    _buy(client, character, sword)
    purchase = db.scalars(select(CharacterPurchase)).one()
    stolen = other_client.post(
        f"/jeu/{character.id}/boutique/achats/{purchase.id}/annuler",
        data={"csrf_token": csrf_token(other_client, "/joueur/boutique")},
    )
    assert stolen.status_code == 404
    shop = db.scalars(select(Shop)).one()
    shop.is_open = False
    db.commit()
    assert "The shop is closed." in _buy(client, character, sword).headers["HX-Trigger"]
    # An item of a shop that is not the open one cannot be bought either.
    _import(db, tmp_path, OTHER_TOML)
    assert (
        "The shop is closed." in _buy(client, character, _item(db, "Shield")).headers["HX-Trigger"]
    )
    assert db.scalars(select(CharacterPurchase)).all().__len__() == 1


def test_purchases_survive_a_dossier_reimport(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    character = _party(db, tmp_path)
    login(client, "zilvra")
    _buy(client, character, _item(db, "Longsword"))
    import_dossier(db, dict(DOSSIER), "zilvra.toml")
    assert _purse(db, character) == "45 GP, 5 SP"
    sheet = client.get("/joueur/fiche").text
    assert "Longsword" in sheet and "× 45" in sheet
    # Folding into the dossier: the file now holds the sword and the purse, the DM clears the log.
    folded = dict(DOSSIER)
    folded["inventory"] = [
        {"name": "Gold Pieces", "quantity": 45},
        {"name": "Silver Pieces", "quantity": 5},
        {"name": "Longsword", "quantity": 1},
    ]
    import_dossier(db, folded, "zilvra.toml")
    other = TestClient(client.app, base_url="http://testserver")
    login(other, "maitre")
    token = csrf_token(other, "/mj/boutiques")
    cleared = other.post(
        f"/mj/boutiques/achats/personnage/{character.id}/solder",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert cleared.status_code == 303
    assert _purse(db, character) == "45 GP, 5 SP"
    assert db.scalars(select(CharacterPurchase)).all() == []


def test_consumable_purchase_raises_the_tracked_count(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    character = _party(db, tmp_path)
    login(client, "zilvra")
    response = _buy(client, character, _item(db, "Potion of Healing"))
    assert "Bought Potion of Healing for 50 GP" in response.headers["HX-Trigger"]
    purchase = db.scalars(select(CharacterPurchase)).one()
    assert purchase.pool_key
    db.expire_all()
    pool = play_rules.play_view(db.get(Character, character.id)).resources[0]
    assert pool.left == 2
    sheet = client.get("/joueur/fiche").text
    assert sheet.count("Potion of Healing") >= 1 and "Bought" not in sheet
    # The count survives a dossier re-import, and the Undo takes the potion back.
    import_dossier(db, dict(DOSSIER), "zilvra.toml")
    db.expire_all()
    assert play_rules.play_view(db.get(Character, character.id)).resources[0].left == 2
    token = csrf_token(client, "/joueur/boutique")
    client.post(
        f"/jeu/{character.id}/boutique/achats/{purchase.id}/annuler",
        data={"csrf_token": token},
        headers={"HX-Request": "true"},
    )
    db.expire_all()
    assert play_rules.play_view(db.get(Character, character.id)).resources[0].left == 1
    assert _purse(db, character) == "60 GP, 5 SP"
    # A potion already drunk cannot be undone by the player.
    _buy(client, character, _item(db, "Potion of Healing"))
    purchase = db.scalars(select(CharacterPurchase)).one()
    reloaded = db.get(Character, character.id)
    play_rules.spend(reloaded, purchase.pool_key, 2)
    db.commit()
    refused = client.post(
        f"/jeu/{character.id}/boutique/achats/{purchase.id}/annuler",
        data={"csrf_token": token},
        headers={"HX-Request": "true"},
    )
    assert "already used" in refused.headers["HX-Trigger"]


def test_dm_refunds_and_sets_the_price_paid(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    character = _party(db, tmp_path)
    login(client, "zilvra")
    _buy(client, character, _item(db, "Longsword"))
    purchase = db.scalars(select(CharacterPurchase)).one()
    token = csrf_token(client, "/joueur/boutique")
    for path in ("rembourser", "prix"):
        denied = client.post(
            f"/mj/boutiques/achats/{purchase.id}/{path}", data={"csrf_token": token}
        )
        assert denied.status_code == 404
    other = TestClient(client.app, base_url="http://testserver")
    login(other, "maitre")
    shop = db.scalars(select(Shop)).one()
    page = other.get(f"/mj/boutiques/{shop.id}")
    assert "Purses and Purchases" in page.text and "Refund" in page.text
    assert "data-shop-buy" not in page.text
    token = csrf_token(other, "/mj/boutiques")
    haggled = other.post(
        f"/mj/boutiques/achats/{purchase.id}/prix",
        data={"csrf_token": token, "price": "12 GP", "retour": str(shop.id)},
        follow_redirects=False,
    )
    assert haggled.headers["location"] == f"/mj/boutiques/{shop.id}"
    assert _purse(db, character) == "48 GP, 5 SP"
    bad = other.post(
        f"/mj/boutiques/achats/{purchase.id}/prix",
        data={"csrf_token": token, "price": "cheap"},
        follow_redirects=False,
    )
    assert bad.status_code == 303
    assert _purse(db, character) == "48 GP, 5 SP"
    refunded = other.post(
        f"/mj/boutiques/achats/{purchase.id}/rembourser",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert refunded.headers["location"] == "/mj/boutiques"
    assert _purse(db, character) == "60 GP, 5 SP"
    assert db.scalars(select(CharacterPurchase)).all() == []


def test_a_second_identical_import_says_unchanged(db: Session, tmp_path: Path) -> None:
    import_shops(db, _load(tmp_path, SHOP_TOML))
    shop = db.scalars(select(Shop)).one()
    shop.is_open = True
    db.commit()
    item_ids = sorted(item.id for section in shop.sections for item in section.items)
    lines = import_shops(db, _load(tmp_path, SHOP_TOML))
    assert [line.status for line in lines] == ["unchanged"]
    db.expire_all()
    shop = db.scalars(select(Shop)).one()
    assert shop.is_open is True
    assert sorted(item.id for section in shop.sections for item in section.items) == item_ids
    lines = import_shops(db, _load(tmp_path, SHOP_TOML.replace("Longsword", "Greatsword")))
    assert [line.status for line in lines] == ["updated"]


# --- Shops by location: `place` and `type` (0055), the DM tab by city, district and type ---

PLACED = 'keeper = "Maren"\nplace = "counter"\ntype = "gear"'


def _city(db: Session) -> dict[str, Place]:
    """Town of Test (ville) > Low Quarter (quartier) > The Counter (batiment); a lone Mill."""
    town = Place(key="town", name="Town of Test", kind="ville")
    db.add(town)
    db.flush()
    quarter = Place(key="low", name="Low Quarter", kind="quartier", parent_id=town.id, position=2)
    db.add(quarter)
    db.flush()
    counter = Place(key="counter", name="The Counter", kind="batiment", parent_id=quarter.id)
    mill = Place(key="mill", name="The Lone Mill", kind="lieu")
    db.add_all([counter, mill])
    db.commit()
    return {"town": town, "low": quarter, "counter": counter, "mill": mill}


def test_import_files_a_shop_under_a_place_and_a_type(db: Session, tmp_path: Path) -> None:
    places = _city(db)
    lines = import_shops(db, _load(tmp_path, SHOP_TOML.replace('keeper = "Maren"', PLACED)))
    assert [line.status for line in lines] == ["created"]
    shop = db.scalars(select(Shop)).one()
    assert (shop.place_id, shop.shop_type) == (places["counter"].id, "gear")
    item_ids = sorted(item.id for section in shop.sections for item in section.items)
    again = import_shops(db, _load(tmp_path, SHOP_TOML.replace('keeper = "Maren"', PLACED)))
    assert [line.status for line in again] == ["unchanged"]
    # Moving the shop is an update that keeps the items (and their ids).
    moved = PLACED.replace('"counter"', '"mill"').replace('"gear"', '"tools"')
    lines = import_shops(db, _load(tmp_path, SHOP_TOML.replace('keeper = "Maren"', moved)))
    assert [line.status for line in lines] == ["updated"]
    db.expire_all()
    shop = db.scalars(select(Shop)).one()
    assert (shop.place_id, shop.shop_type) == (places["mill"].id, "tools")
    assert sorted(item.id for section in shop.sections for item in section.items) == item_ids
    # A file without `place` / `type` clears them.
    import_shops(db, _load(tmp_path, SHOP_TOML))
    db.expire_all()
    shop = db.scalars(select(Shop)).one()
    assert (shop.place_id, shop.shop_type) == (None, "")


def test_import_names_an_unknown_place_and_writes_nothing(db: Session, tmp_path: Path) -> None:
    _city(db)
    text = SHOP_TOML.replace('keeper = "Maren"', PLACED.replace('"counter"', '"countr"'))
    with pytest.raises(ShopError) as error:
        import_shops(db, _load(tmp_path, text))
    assert "unknown place 'countr'" in str(error.value)
    assert "did you mean 'counter'" in str(error.value)
    db.rollback()
    assert db.scalars(select(Shop)).all() == []


def test_dm_shops_tab_by_location_district_and_type(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    _city(db)
    _import(db, tmp_path, SHOP_TOML.replace('keeper = "Maren"', PLACED))
    lone = OTHER_TOML.replace('name = "The Forge"', 'name = "The Forge"\nplace = "mill"')
    _import(db, tmp_path, lone)
    _import(db, tmp_path, OTHER_TOML.replace("forge", "cellar").replace("Forge", "Cellar"))
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    ids = {s.key: s.id for s in db.scalars(select(Shop))}

    page = client.get("/mj/boutiques").text
    assert 'href="/mj/boutiques/lieux/town"' in page
    assert 'href="/mj/boutiques/lieux/mill"' in page  # a place under no city is its own location
    assert "Town of Test" in page and "Gear" in page
    assert "No Location" in page and "The Cellar" in page  # a shop filed nowhere stays listed
    assert "<details open" not in page
    assert bare_numbers(page) == []

    town = client.get("/mj/boutiques/lieux/town")
    assert town.status_code == 200
    assert '<details class="shop-fold" id="district-low">' in town.text
    assert "Low Quarter" in town.text and "Adventuring Gear" in town.text
    assert f'href="/mj/boutiques/{ids["guilde"]}"' in town.text
    assert 'href="/mj/lieux/counter"' in town.text
    assert "The Forge" not in town.text
    assert "<details open" not in town.text
    assert bare_numbers(town.text) == []
    by_type = client.get("/mj/boutiques/lieux/town?par=type").text
    assert '<details class="shop-fold" id="type-gear">' in by_type
    assert "<details open" not in by_type
    assert client.get("/mj/boutiques/lieux/low").status_code == 404  # a district is not a location
    assert client.get("/mj/boutiques/lieux/nowhere").status_code == 404

    # The shop page says where it stands; the place pages link back (DM only).
    shop_page = client.get(f"/mj/boutiques/{ids['guilde']}").text
    assert 'href="/mj/boutiques/lieux/town"' in shop_page
    assert 'href="/mj/lieux/counter"' in shop_page and "Adventuring Gear" in shop_page
    counter = client.get("/mj/lieux/counter").text
    assert f'href="/mj/boutiques/{ids["guilde"]}"' in counter
    district = client.get("/mj/lieux/low").text
    assert 'href="/mj/boutiques/lieux/town#district-low"' in district

    # Open / Close from a location page comes back to it.
    token = csrf_token(client, "/mj/boutiques")
    response = client.post(
        f"/mj/boutiques/{ids['guilde']}/ouvrir",
        data={"csrf_token": token, "retour": "town?par=type"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/mj/boutiques/lieux/town?par=type"
    assert "one is open" in client.get("/mj/boutiques/lieux/town").text
    response = client.post(
        f"/mj/boutiques/{ids['guilde']}/fermer",
        data={"csrf_token": token, "retour": "//evil.example"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/mj/boutiques"


def test_players_never_see_where_a_shop_stands(
    db: Session, client: TestClient, other_client: TestClient, tmp_path: Path
) -> None:
    places = _city(db)
    _import(db, tmp_path, SHOP_TOML.replace('keeper = "Maren"', PLACED))
    _players(db, client)
    shop = db.scalars(select(Shop)).one()
    shop_rules.set_open(db, shop, is_open=True)
    # Even a place the players may read gives no link to the DM's Shops tab.
    places["counter"].visibility = "joueurs"
    places["low"].visibility = "joueurs"
    places["town"].visibility = "joueurs"
    db.commit()
    login(client, "zilvra")
    page = client.get("/joueur/boutique")
    assert page.status_code == 200 and "Adventurers&#39; Guild Counter" in page.text
    for hidden in ("The Counter", "Low Quarter", "Town of Test", "/mj/", "Adventuring Gear"):
        assert hidden not in page.text
    assert client.get("/mj/boutiques/lieux/town").status_code == 404
    place_page = client.get("/joueur/lieux/counter")
    if place_page.status_code == 200:
        assert "/mj/boutiques" not in place_page.text and 'id="shops"' not in place_page.text
    assert other_client.get("/mj/boutiques/lieux/town", follow_redirects=False).status_code == 303
