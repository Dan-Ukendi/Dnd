"""Self-checking registries: route guards, router order and the one asset version.

Pure introspection of ``create_app()`` (no database rows needed): a new route that forgets its
guard, or that an earlier ``{param}`` route swallows, fails here with its path in the message.
"""

import re
from collections.abc import Callable
from typing import Any

from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.deps import require_dm, require_player
from app.main import create_app
from app.routes.play import require_member
from app.templating import ASSET_VERSION, STATIC_DIR

# Routes open to everybody (or to any visitor, the handler decides). Anything else outside
# /mj, /joueur and /jeu must be listed here on purpose.
PUBLIC_PATHS = {
    "/",  # redirects by role
    "/connexion",
    "/connexion/mj",
    "/connexion/joueurs",
    "/connexion/joueurs/{player_login}",
    "/deconnexion",
    "/invitation/{token}",  # the token is the credential
    "/health",
    "/sw.js",
    "/manifest.webmanifest",
    "/lieux/{key}",  # legacy redirect to the DM or player place page
    "/credits",  # stat block credits, rendered by role
    "/media/{asset_id}/{variant_name}",  # checked per asset by `asset_for_user`
    "/des",  # DM only by an explicit check in the handler (players get 404)
}

# Routes under /mj or /joueur that do NOT depend on the matching guard dependency: named and
# commented so the gap stays visible. Empty today.
UNGUARDED_EXCEPTIONS: set[tuple[str, str]] = set()

# Routes an earlier route of the app shadows for the sample path: (method, path). Empty today.
SHADOWED_EXCEPTIONS: set[tuple[str, str]] = set()


def _calls(dependant: Dependant) -> set[Callable]:
    found: set[Callable] = set()
    for sub in dependant.dependencies:
        if sub.call is not None:
            found.add(sub.call)
        found |= _calls(sub)
    return found


def _routes() -> list[Any]:
    """Every API route in matching order, with include prefixes applied.

    FastAPI keeps included routers lazy (``_IncludedRouter``); its effective route contexts hold
    the final ``path``, ``methods``, ``path_regex`` and ``dependant`` of each route.
    """
    found: list[Any] = []
    for route in create_app().routes:
        if isinstance(route, APIRoute):
            found.append(route)
        elif hasattr(route, "effective_route_contexts"):
            found.extend(
                context
                for context in route.effective_route_contexts()
                if isinstance(context.original_route, APIRoute)
            )
    return found


def _guard_for(path: str) -> Callable | None:
    if path == "/mj" or path.startswith("/mj/"):
        return require_dm
    if path == "/joueur" or path.startswith("/joueur/"):
        return require_player
    if path == "/jeu" or path.startswith("/jeu/"):
        return require_member
    return None


def test_every_route_has_its_guard() -> None:
    problems = []
    for route in _routes():
        guard = _guard_for(route.path)
        if guard is None:
            if route.path not in PUBLIC_PATHS:
                problems.append(f"{route.path}: not under /mj /joueur /jeu and not public")
            continue
        methods = sorted(route.methods or [])
        if guard not in _calls(route.dependant) and not any(
            (method, route.path) in UNGUARDED_EXCEPTIONS for method in methods
        ):
            problems.append(f"{methods} {route.path}: missing {guard.__name__}")
    assert problems == []


def test_the_walk_sees_the_whole_app() -> None:
    assert len(_routes()) > 200


def test_public_allow_list_has_no_stale_entry() -> None:
    paths = {route.path for route in _routes()}
    assert PUBLIC_PATHS - paths == set()


def _sample(path: str, param_types: dict[str, str]) -> str:
    def fill(match: re.Match[str]) -> str:
        name, _, converter = match.group(1).partition(":")
        if converter == "int" or param_types.get(name) == "int":
            return "1"
        return "x"

    return re.sub(r"\{([^}]+)\}", fill, path)


def test_no_route_is_shadowed_by_an_earlier_one() -> None:
    routes = _routes()
    problems = []
    for route in routes:
        types = {
            param.name: "int" if param.field_info.annotation is int else "str"
            for param in route.dependant.path_params
        }
        sample = _sample(route.path, types)
        for method in sorted(route.methods or []):
            if (method, route.path) in SHADOWED_EXCEPTIONS:
                continue
            first = next(
                (
                    other
                    for other in routes
                    if method in (other.methods or set()) and other.path_regex.match(sample)
                ),
                None,
            )
            if first is not route:
                problems.append(
                    f"{method} {route.path} is shadowed by "
                    f"{first.path if first else '?'}: register it earlier"
                )
    assert problems == []


# --- the one asset version -------------------------------------------------------------------


def test_service_worker_carries_the_asset_version(client: TestClient) -> None:
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["service-worker-allowed"] == "/"
    assert f'"valhar-static-v{ASSET_VERSION}"' in response.text
    assert "__ASSET_VERSION__" not in response.text


def _precache(text: str) -> list[str]:
    block = text.split("const PRECACHE = [", 1)[1].split("];", 1)[0]
    return re.findall(r'"([^"]+)"', block)


def test_every_versioned_precache_url_carries_the_asset_version(client: TestClient) -> None:
    urls = _precache(client.get("/sw.js").text)
    versioned = [url for url in urls if "?v=" in url and "htmx.min.js" not in url]
    assert versioned
    assert all(url.endswith(f"?v={ASSET_VERSION}") for url in versioned)


def test_every_asset_linked_by_base_is_precached(client: TestClient) -> None:
    base = (STATIC_DIR.parent / "templates" / "base.html").read_text(encoding="utf-8")
    linked = re.findall(r'(?:href|src)="(/static/[^"]+\?v=[^"]+)"', base)
    assert linked
    precached = set(_precache(client.get("/sw.js").text))
    missing = [
        url for url in linked if url.replace("{{ ASSET_VERSION }}", ASSET_VERSION) not in precached
    ]
    assert missing == []


def test_the_offline_page_uses_only_stored_assets(client: TestClient) -> None:
    """It names no version, so no bump leaves it behind: `sw.js` answers with the stored one."""
    page = client.get("/static/offline.html").text
    linked = re.findall(r'(?:href|src)="(/static/[^"]+)"', page)
    assert "/static/css/base.css" in linked
    worker = client.get("/sw.js").text
    assert [url for url in linked if "?" in url] == []
    assert set(linked) <= {url.split("?")[0] for url in _precache(worker)}
    assert 'ignoreSearch: url.search === ""' in worker


def test_every_stylesheet_is_linked_by_base() -> None:
    base = (STATIC_DIR.parent / "templates" / "base.html").read_text(encoding="utf-8")
    linked = re.findall(r'href="/static/css/([^"?]+)\?v=', base)
    files = sorted(path.name for path in (STATIC_DIR / "css").glob("*.css"))
    assert sorted(linked) == files


def _scripts(template: str) -> list[str]:
    text = (STATIC_DIR.parent / "templates" / template).read_text(encoding="utf-8")
    return re.findall(r'src="/static/js/([^"?]+)\?v=', text)


def test_every_page_script_is_loaded_by_base() -> None:
    files = sorted(path.name for path in (STATIC_DIR / "js").glob("*.js"))
    assert sorted(_scripts("base.html")) == files


def test_the_display_page_loads_the_scripts_of_base_in_the_same_order() -> None:
    assert _scripts("scenes/display.html") == _scripts("base.html")


def test_sw_source_holds_only_the_placeholder() -> None:
    source = (STATIC_DIR / "sw.js").read_text(encoding="utf-8")
    assert not re.search(r"\?v=\d", source.replace("htmx.min.js?v=2.0.4", ""))
    assert not re.search(r"valhar-static-v\d", source)
