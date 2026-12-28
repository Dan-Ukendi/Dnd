"""Shops: the DM's catalogue pages and the player's Shop tab with its purchases."""

import json
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.deps import CurrentDm, CurrentPlayer, DbSession
from app.models import Character, CharacterPurchase, Role, Shop, ShopItem, ShopSection, User
from app.routes.play import Member, _character
from app.services import shops as shop_rules
from app.templating import flash, is_htmx, render

dm_router = APIRouter(prefix="/mj/boutiques")
player_router = APIRouter(prefix="/joueur")
play_router = APIRouter(prefix="/jeu")

Origin = Annotated[str, Form(max_length=100)]


def _shop(db: DbSession, shop_id: int) -> Shop:
    shop = shop_rules.get_shop(db, shop_id)
    if shop is None:
        raise HTTPException(status_code=404)
    return shop


def _back(origin: str) -> RedirectResponse:
    """Back to the page the button was on: a shop page (`retour=<shop id>`), a location page
    (`retour=<place key>`, with `?par=type` kept), the Here page (`retour=ici`) or the list."""
    key, _, view = origin.partition("?")
    if origin == "ici":
        target = "/mj/ici"
    elif origin.isdigit():
        target = f"/mj/boutiques/{origin}"
    elif shop_rules.KEY_RE.match(key) and view in ("", "par=type"):
        target = f"/mj/boutiques/lieux/{origin}"
    else:
        target = "/mj/boutiques"
    return RedirectResponse(target, status_code=303)


@dm_router.get("")
def shop_list(request: Request, db: DbSession, dm: CurrentDm) -> Response:
    """The Shops tab: the locations that have shops, then the shops filed nowhere."""
    locations, unplaced = shop_rules.shop_locations(db)
    context = {
        "locations": locations,
        "unplaced": unplaced,
        "open_now": shop_rules.open_shop(db),
        "logs": shop_rules.purchase_log(db),
    }
    return render(request, "shop/dm_list.html", context)


@dm_router.get("/lieux/{place_key}")
def shop_location(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    place_key: Annotated[str, Path(max_length=80)],
    par: Annotated[str, Query(max_length=20)] = "",
) -> Response:
    """The shops of one location, folded by level / district or (`?par=type`) by type."""
    view = shop_rules.location_view(db, place_key, par)
    if view is None:
        raise HTTPException(status_code=404)
    return render(request, "shop/dm_location.html", {"view": view})


@dm_router.get("/{shop_id}")
def shop_detail(request: Request, db: DbSession, dm: CurrentDm, shop_id: int) -> Response:
    shop = _shop(db, shop_id)
    context = {
        "view": shop_rules.build_shop_view(db, shop),
        "card": shop_rules.shop_card(db, shop),
        "logs": shop_rules.purchase_log(db, shop.id),
    }
    return render(request, "shop/dm_shop.html", context)


@dm_router.post("/{shop_id}/ouvrir")
def shop_open(
    request: Request, db: DbSession, dm: CurrentDm, shop_id: int, retour: Origin = ""
) -> Response:
    shop = _shop(db, shop_id)
    shop_rules.set_open(db, shop, is_open=True)
    flash(request, f"{shop.name} is now open for the players.", "success")
    return _back(retour)


@dm_router.post("/{shop_id}/fermer")
def shop_close(
    request: Request, db: DbSession, dm: CurrentDm, shop_id: int, retour: Origin = ""
) -> Response:
    shop = _shop(db, shop_id)
    shop_rules.set_open(db, shop, is_open=False)
    flash(request, f"{shop.name} is closed.", "success")
    return _back(retour)


def _purchase(db: DbSession, purchase_id: int) -> CharacterPurchase:
    purchase = db.get(CharacterPurchase, purchase_id)
    if purchase is None:
        raise HTTPException(status_code=404)
    return purchase


@dm_router.post("/achats/{purchase_id}/rembourser")
def purchase_refund(
    request: Request, db: DbSession, dm: CurrentDm, purchase_id: int, retour: Origin = ""
) -> Response:
    message = shop_rules.refund(db, _purchase(db, purchase_id), strict=False)
    db.commit()
    flash(request, message, "success")
    return _back(retour)


@dm_router.post("/achats/{purchase_id}/prix")
def purchase_price(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    purchase_id: int,
    price: Annotated[str, Form(max_length=40)] = "",
    retour: Origin = "",
) -> Response:
    try:
        message = shop_rules.set_price_paid(_purchase(db, purchase_id), price)
    except shop_rules.PurchaseError as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return _back(retour)
    db.commit()
    flash(request, message, "success")
    return _back(retour)


@dm_router.post("/achats/personnage/{character_id}/solder")
def purchases_clear(
    request: Request, db: DbSession, dm: CurrentDm, character_id: int, retour: Origin = ""
) -> Response:
    character = db.get(Character, character_id)
    if character is None:
        raise HTTPException(status_code=404)
    count = shop_rules.clear_purchases(character)
    db.commit()
    flash(
        request,
        f"Purchase log of {character.name} cleared ({count} entries): "
        "the dossier file now holds the items and coins.",
        "success",
    )
    return _back(retour)


@player_router.get("/boutique")
def player_shop(request: Request, db: DbSession, player: CurrentPlayer) -> Response:
    shop = shop_rules.open_shop(db)
    view = None
    if shop is not None:
        view = shop_rules.build_shop_view(db, shop, shop_rules.player_character(db, player))
    return render(request, "shop/player.html", {"view": view, "nav": "shop", "session_mode": True})


def _shop_item(db: DbSession, shop_id: int | None, name: str) -> ShopItem | None:
    if shop_id is None:
        return None
    return db.scalar(
        select(ShopItem)
        .join(ShopSection, ShopSection.id == ShopItem.section_id)
        .where(ShopSection.shop_id == shop_id, ShopItem.name == name)
        .limit(1)
    )


def _answer(
    request: Request,
    db: DbSession,
    user: User,
    character: Character,
    item: ShopItem | None,
    message: str,
    *,
    error: bool = False,
    undo: int | None = None,
) -> Response:
    """Commit (or roll back) and answer a purchase or an Undo.

    HTMX (the player's Shop page): out-of-band fragments of the purse and of the item (stock,
    Sold out) plus the toast, with an Undo after a purchase. Otherwise flash and redirect.
    """
    if error:
        db.rollback()
    else:
        db.commit()
    db.refresh(character)
    if not is_htmx(request):
        flash(request, message, "error" if error else "success")
        target = "/mj/boutiques" if user.role == Role.DM else "/joueur/boutique"
        return RedirectResponse(target, status_code=303)
    payload: dict[str, object] = {"text": message, "kind": "error" if error else "success"}
    if not error:
        payload["close"] = True
    if undo is not None:
        payload["undo"] = {"url": f"/jeu/{character.id}/boutique/achats/{undo}/annuler"}
    buyer = None if user.role == Role.DM else character
    context = {
        "purse": shop_rules.purse_of(character),
        "item": shop_rules.item_view(db, item, buyer) if item is not None else None,
    }
    headers = {"HX-Trigger": json.dumps({"play-message": payload})}
    return render(request, "shop/_purchase_oob.html", context, headers=headers)


@play_router.post("/{character_id}/boutique/{item_id}/acheter")
def buy_item(
    request: Request,
    character_id: int,
    item_id: int,
    db: DbSession,
    user: Member,
    quantity: Annotated[int, Form(ge=1, le=shop_rules.MAX_QUANTITY)] = 1,
) -> Response:
    character = _character(db, user, character_id)
    item = db.get(ShopItem, item_id)
    try:
        result = shop_rules.buy(db, character, item_id, quantity)
    except shop_rules.PurchaseError as exc:
        return _answer(request, db, user, character, item, str(exc), error=True)
    return _answer(request, db, user, character, item, result.message, undo=result.purchase.id)


@play_router.post("/{character_id}/boutique/achats/{purchase_id}/annuler")
def undo_purchase(
    request: Request, character_id: int, purchase_id: int, db: DbSession, user: Member
) -> Response:
    character = _character(db, user, character_id)
    purchase = db.get(CharacterPurchase, purchase_id)
    item = None
    if purchase is not None and purchase.character_id == character.id:
        item = _shop_item(db, purchase.shop_id, purchase.item_name)
    try:
        if user.role == Role.DM and purchase is not None and purchase.character_id == character.id:
            message = shop_rules.refund(db, purchase, strict=False)
        else:
            message = shop_rules.undo_purchase(db, character, purchase_id)
    except shop_rules.PurchaseError as exc:
        return _answer(request, db, user, character, item, str(exc), error=True)
    return _answer(request, db, user, character, item, message)
