"""Pages of places, NPCs, roles and app organisations, for the DM and for the players."""

import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.credits import CATALOGUE_NAME, CATALOGUE_URL, CREDITS
from app.deps import CurrentDm, CurrentPlayer, DbSession, OptionalUser
from app.services import linking
from app.services.access import accessible_article_ids, dm_render_context, player_render_context
from app.services.characters.characters import characters_of
from app.services.places import organisations
from app.services.places.fiches import FicheBuilder
from app.services.places.structures import Viewer
from app.templating import render

KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
KINDS = {"lieux": "place", "pnj": "npc", "roles": "role"}
# The fiche being read is never auto-linked to itself (roles are not link targets).
TOKEN_KINDS = {"place": linking.PLACE, "npc": linking.NPC}
TEMPLATES = {"place": "fiches/place.html", "npc": "fiches/npc.html", "role": "fiches/role.html"}

router = APIRouter()
dm_router = APIRouter(prefix="/mj")
player_router = APIRouter(prefix="/joueur")


def _check_key(key: str) -> None:
    if len(key) > 80 or not KEY_RE.match(key):
        raise HTTPException(status_code=404)


def _page(request: Request, builder: FicheBuilder, kind: str, key: str, dm: bool) -> Response:
    _check_key(key)
    page = getattr(builder, kind)(key)
    if page is None:
        raise HTTPException(status_code=404)
    context: dict[str, Any] = {"page": page, "dm": dm, "home": "/mj" if dm else "/joueur"}
    return render(request, TEMPLATES[kind], context)


def _current(kind: str, key: str) -> str | None:
    return linking.app_token(TOKEN_KINDS[kind], key) if kind in TOKEN_KINDS else None


def _dm_builder(db: DbSession, kind: str, key: str) -> FicheBuilder:
    return FicheBuilder(db, Viewer(dm=True), dm_render_context(db, current=_current(kind, key)))


def player_viewer(db: DbSession, player: CurrentPlayer) -> Viewer:
    return Viewer(
        dm=False,
        accessible=frozenset(accessible_article_ids(db, player)),
        linked_npcs=frozenset(
            relation.npc_id
            for character in characters_of(db, player)
            for relation in character.relations
            if relation.npc_id is not None
        ),
    )


def _player_builder(db: DbSession, player: CurrentPlayer, kind: str, key: str) -> FicheBuilder:
    context = player_render_context(db, player, current=_current(kind, key))
    return FicheBuilder(db, player_viewer(db, player), context)


def _organisation(
    request: Request, page: organisations.OrganisationPage | None, dm: bool
) -> Response:
    if page is None:
        raise HTTPException(status_code=404)
    context: dict[str, Any] = {
        "page": page,
        "structure": page.structure,
        "dm": dm,
        "player_mode": not dm,
        "home": "/mj" if dm else "/joueur",
    }
    return render(request, "fiches/organisation.html", context)


@dm_router.get("/organisations/{key}")
def dm_organisation(request: Request, key: str, db: DbSession, dm: CurrentDm) -> Response:
    _check_key(key)
    context = dm_render_context(db, current=linking.app_token(linking.ORGANISATION, key))
    page = organisations.build_page(db, key, Viewer(dm=True), context)
    return _organisation(request, page, True)


@player_router.get("/organisations/{key}")
def player_organisation(
    request: Request, key: str, db: DbSession, player: CurrentPlayer
) -> Response:
    _check_key(key)
    context = player_render_context(
        db, player, current=linking.app_token(linking.ORGANISATION, key)
    )
    page = organisations.build_page(db, key, player_viewer(db, player), context)
    return _organisation(request, page, False)


@dm_router.get("/lieux/{key}")
def dm_place(request: Request, key: str, db: DbSession, dm: CurrentDm) -> Response:
    return _page(request, _dm_builder(db, "place", key), "place", key, True)


@dm_router.get("/pnj/{key}")
def dm_npc(request: Request, key: str, db: DbSession, dm: CurrentDm) -> Response:
    return _page(request, _dm_builder(db, "npc", key), "npc", key, True)


@dm_router.get("/roles/{key}")
def dm_role(request: Request, key: str, db: DbSession, dm: CurrentDm) -> Response:
    return _page(request, _dm_builder(db, "role", key), "role", key, True)


@player_router.get("/lieux/{key}")
def player_place(request: Request, key: str, db: DbSession, player: CurrentPlayer) -> Response:
    return _page(request, _player_builder(db, player, "place", key), "place", key, False)


@player_router.get("/pnj/{key}")
def player_npc(request: Request, key: str, db: DbSession, player: CurrentPlayer) -> Response:
    return _page(request, _player_builder(db, player, "npc", key), "npc", key, False)


@player_router.get("/roles/{key}")
def player_role(request: Request, key: str, db: DbSession, player: CurrentPlayer) -> Response:
    return _page(request, _player_builder(db, player, "role", key), "role", key, False)


@router.get("/lieux/{key}")
def place_redirect(key: str, user: OptionalUser) -> Response:
    _check_key(key)
    if user is None:
        return RedirectResponse("/", status_code=303)
    prefix = "/mj" if user.is_dm else "/joueur"
    return RedirectResponse(f"{prefix}/lieux/{key}", status_code=303)


@router.get("/credits")
def credits_page(request: Request, user: OptionalUser) -> Response:
    if user is None:
        return RedirectResponse("/", status_code=303)
    return render(
        request,
        "fiches/credits.html",
        {
            "credits": CREDITS,
            "catalogue_name": CATALOGUE_NAME,
            "catalogue_url": CATALOGUE_URL,
            "home": "/mj" if user.is_dm else "/joueur",
        },
    )
