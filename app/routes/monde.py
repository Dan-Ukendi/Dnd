from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.deps import CurrentDm, DbSession
from app.models import WaArticle
from app.presentation import natural_title_key
from app.services import world as service
from app.templating import flash, is_htmx, render

dm_router = APIRouter(prefix="/mj")

WORLD_SECTION = service.WORLD_KEY
RESULTS_TARGET = "monde-results"
CATEGORY_ERRORS = {
    "article": "Only articles of the World and Organizations sections have a World category.",
    "category": "Choose Country, City, Building or no category.",
    "building": "Only articles of the Buildings category have a building type.",
    "building_type": "Choose Organization Branch, Dwelling or the automatic type.",
}


def page_context(
    articles: list[WaArticle],
    base: str,
    slug: str,
    query: str,
    *,
    dm: bool,
    places: list[service.PlaceEntry] | None = None,
    cities: list[service.PlaceEntry] | None = None,
) -> dict[str, Any]:
    """`places` = every app place the viewer may reach (`service.place_entries`).

    Without a category, a query searches the whole section: countries, cities and buildings by
    title, and every place by name, key or ancestor (`service.search_place_entries`). The Places
    tile (`lieux`) is the dropdown tree, or the matching places when a query is typed.
    `cities` is the former argument (app-only cities only), kept for older callers.
    """
    if slug and slug not in service.CATEGORY_BY_SLUG:
        raise HTTPException(status_code=404)
    category = service.CATEGORY_BY_SLUG.get(slug)
    legacy_cities = (cities or []) if places is None else []
    tiles = service.tiles(articles, base, player_mode=not dm, cities=legacy_cities, places=places)
    context: dict[str, Any] = {
        "dm": dm,
        "base": base,
        "tiles": tiles,
        "current": next((tile for tile in tiles if tile.key == category), None),
        "q": query,
        "section_href": f"{base}/articles?section={WORLD_SECTION}",
        "slug": "",
    }
    if category == service.PLACES:
        everything = places or []
        context["slug"] = service.SLUGS[category]
        context["category_total"] = len(everything)
        if query:
            context["entries"] = [
                service.Relation(None, entry.href, entry)
                for entry in service.search_place_entries(everything, query)
            ]
        else:
            context["tree"] = service.place_tree(everything)
        return context
    if category is not None:
        extra = (
            service.tile_places(places, category, articles)
            if places is not None
            else (legacy_cities if category == service.CITY else [])
        )
        members = service.merged(
            [
                service.Relation(article, f"{base}/articles/{article.wa_id}")
                for article in service.categorised(articles, category)
            ],
            extra,
        )
        context["entries"] = [entry for entry in members if service.matches_name(entry, query)]
        context["category_total"] = len(members)
        context["slug"] = service.SLUGS[category]
    elif query:
        found = [
            service.Relation(article, f"{base}/articles/{article.wa_id}")
            for category_key in service.WORLD_CATEGORIES
            for article in service.categorised(articles, category_key)
            if service.matches_name(article, query)
        ]
        shown = {relation.article.wa_id for relation in found if relation.article}
        matching = [
            entry
            for entry in service.search_place_entries(places or [], query)
            if entry.wa_id not in shown
        ]
        context["entries"] = [
            *sorted(found, key=lambda relation: natural_title_key(relation.title)),
            *(service.Relation(None, entry.href, entry) for entry in matching),
        ]
        context["searching"] = True
    return context


def render_page(request: Request, context: dict[str, Any]) -> Response:
    if is_htmx(request) and request.headers.get("hx-target") == RESULTS_TARGET:
        return render(request, "monde/_results.html", context)
    return render(request, "monde/page.html", context)


@dm_router.post("/articles/{wa_id}/categorie-monde")
def update_category(
    request: Request,
    wa_id: str,
    db: DbSession,
    dm: CurrentDm,
    category: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    article = db.get(WaArticle, wa_id)
    if article is None:
        raise HTTPException(status_code=404)
    try:
        service.set_category(db, article, category)
    except service.WorldCategoryError as exc:
        db.rollback()
        flash(request, CATEGORY_ERRORS.get(str(exc), "Category not saved."), "error")
    else:
        label = service.category_label(category) or "no category"
        flash(request, f"World category saved: {label}.")
    return RedirectResponse(f"/mj/articles/{wa_id}", status_code=303)


@dm_router.post("/articles/{wa_id}/type-batiment")
def update_building_type(
    request: Request,
    wa_id: str,
    db: DbSession,
    dm: CurrentDm,
    building_type: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    article = db.get(WaArticle, wa_id)
    if article is None:
        raise HTTPException(status_code=404)
    try:
        service.set_building_type(db, article, building_type)
    except service.WorldCategoryError as exc:
        db.rollback()
        flash(request, CATEGORY_ERRORS.get(str(exc), "Building type not saved."), "error")
    else:
        label = service.building_type_label(building_type) or "automatic"
        flash(request, f"Building type saved: {label}.")
    return RedirectResponse(f"/mj/articles/{wa_id}", status_code=303)
