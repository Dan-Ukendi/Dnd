"""DM rules search: `/mj/regles` (page) and the header search field (results in a bottom sheet).

DM ONLY (`CurrentDm`; players 404, visitors 303): the passages hold private book text (Tasha's
Cauldron of Everything). Search logic: `app/services/rules/search.py`.
"""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.deps import CurrentDm, DbSession
from app.services.rules import search as rules_search
from app.templating import is_htmx, render

dm_router = APIRouter(prefix="/mj")

SHEET_TARGET = "rules-sheet-body"
RESULTS_TARGET = "rules-results"
LONG_PASSAGE = 700


@dm_router.get("/regles")
def rules_page(
    request: Request,
    db: DbSession,
    dm: CurrentDm,
    q: Annotated[str, Query(max_length=200)] = "",
    book: Annotated[str, Query(max_length=60)] = "",
    kind: Annotated[str, Query(max_length=40)] = "",
) -> Response:
    del dm
    query = q.strip()
    passages = (
        rules_search.search(
            db,
            query,
            books=[book] if book else (),
            kinds=[kind] if kind else (),
            limit=30,
        )
        if query
        else []
    )
    context = {
        "q": query,
        "book": book,
        "kind": kind,
        "passages": passages,
        "books": rules_search.book_choices(db),
        "kinds": rules_search.kind_choices(db),
        "long_passage": LONG_PASSAGE,
    }
    target = request.headers.get("hx-target") if is_htmx(request) else None
    if target == SHEET_TARGET:
        context["passages"] = passages[:8]
        return render(request, "rules/_sheet.html", context)
    if target == RESULTS_TARGET:
        return render(request, "rules/_results.html", context)
    return render(request, "rules/search.html", context)
