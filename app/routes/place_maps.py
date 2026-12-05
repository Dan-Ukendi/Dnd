"""City maps (DM only): `GET /mj/lieux/<key>/plan[?secrets=1]`.

Players have no route (their `/joueur/lieux/<key>/plan` answers 404); a visitor is sent to the
login page by `CurrentDm`. A place without a map answers 404.
"""

import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select

from app.deps import CurrentDm, DbSession
from app.models import Place
from app.services import place_maps
from app.templating import render

KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

dm_router = APIRouter(prefix="/mj")


@dm_router.get("/lieux/{key}/plan")
def city_map(
    request: Request, key: str, db: DbSession, dm: CurrentDm, secrets: str = ""
) -> Response:
    if not KEY_RE.fullmatch(key):
        raise HTTPException(status_code=404)
    place = db.scalar(select(Place).where(Place.key == key))
    if place is None:
        raise HTTPException(status_code=404)
    view = place_maps.build_map(db, place, secrets=secrets == "1")
    if view is None:
        raise HTTPException(status_code=404)
    return render(request, "fiches/place_map.html", {"map": view, "dm": True})
