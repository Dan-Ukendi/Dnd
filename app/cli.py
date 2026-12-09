import argparse
import getpass
import logging
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine, get_session_factory, wait_for_database
from app.models import Role, SyncStatus
from app.services.accounts import AccountError, create_user
from app.services.battles import import_library, library_size
from app.services.chronology import ChronologyError, load_seed
from app.services.dossiers import (
    DossierError,
    dossier_warnings,
    events_locked,
    import_dossier,
    load_dossier_file,
    relations_locked,
)
from app.services.episode_import import (
    EpisodeFileError,
    episode_files,
    import_episodes,
    load_episode_file,
)
from app.services.imports import (
    DEFAULT_MANIFEST,
    ImportLine,
    ManifestError,
    import_characters,
    import_media,
    load_manifest,
)
from app.services.map_import import MapFileError, import_maps, load_map_file, map_files
from app.services.monsters import import_monsters, monster_files
from app.services.recap_import import (
    SessionFileError,
    import_sessions,
    load_session_file,
    session_files,
)
from app.services.scene_import import SceneError, import_scenes, load_scene_file, scene_files
from app.services.shops import ShopError, import_shops, load_shop_file, shop_files
from app.services.structure_import import (
    StructureError,
    import_structures,
    load_structure_file,
    structure_files,
)
from app.services.sync import SyncAlreadyRunningError, sync_world
from app.worldanvil.client import WorldAnvilClient, WorldAnvilError

logger = logging.getLogger("app.cli")


def cmd_wait_db(args: argparse.Namespace) -> int:
    try:
        wait_for_database(get_engine(), attempts=args.attempts)
    except OperationalError:
        logger.error("Database is still unreachable")
        return 1
    logger.info("Database is reachable")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.world_anvil_configured:
        logger.error("WA_APPLICATION_KEY, WA_AUTH_TOKEN and WA_WORLD_ID must be set")
        return 1
    try:
        client = WorldAnvilClient.from_settings(settings)
    except WorldAnvilError as exc:
        logger.error("%s", exc)
        return 1
    with client, get_session_factory()() as db:
        try:
            run = sync_world(db, client, settings.wa_world_id, full=args.full, trigger="cli")
        except SyncAlreadyRunningError:
            logger.error("A synchronisation is already running")
            return 1
    if run.status != SyncStatus.SUCCESS:
        logger.error("Synchronisation failed: %s", run.error)
        return 1
    print(
        f"Synchronisation succeeded: {run.created_count} created, {run.updated_count} updated, "
        f"{run.unchanged_count} unchanged, {run.removed_count} removed; chronology: "
        f"{run.events_created} created, {run.events_updated} updated, "
        f"{run.events_removed} removed"
    )
    return 0


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Confirm password: "):
        raise AccountError("password_mismatch")
    return password


def cmd_create_dm(args: argparse.Namespace) -> int:
    try:
        password = _read_password(args.password_stdin)
        with get_session_factory()() as db:
            user = create_user(
                db,
                display_name=args.name,
                login=args.login,
                role=Role.DM,
                password=password,
            )
    except AccountError as exc:
        logger.error("Could not create the DM account: %s", exc.code)
        return 1
    print(f"DM account '{user.login}' created")
    return 0


def _print_report(lines: list[ImportLine]) -> int:
    counts: dict[str, int] = {}
    for line in lines:
        counts[line.status] = counts.get(line.status, 0) + 1
        print(f"{line.status:<9} {line.label} {line.detail}")
    summary = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
    print(f"Summary: {summary or 'nothing to import'}")
    return 1 if any(line.failed for line in lines) else 0


def cmd_import_media(args: argparse.Namespace) -> int:
    folder = Path(args.folder)
    if not folder.is_dir():
        logger.error("Folder not found: %s", folder)
        return 1
    try:
        manifest = load_manifest(Path(args.manifest))
    except ManifestError as exc:
        logger.error("%s", exc)
        return 1
    with get_session_factory()() as db:
        return _print_report(import_media(db, folder, manifest))


def cmd_import_characters(args: argparse.Namespace) -> int:
    try:
        manifest = load_manifest(Path(args.manifest))
    except ManifestError as exc:
        logger.error("%s", exc)
        return 1
    with get_session_factory()() as db:
        return _print_report(import_characters(db, manifest))


@contextmanager
def _session(dry_run: bool) -> Iterator[Session]:
    """A database session for an importer. With `dry_run`, everything the importer writes (even
    through its own `commit()`) is undone at the end: the session joins an outer transaction as a
    SAVEPOINT (`create_savepoint`), so `commit()` / `rollback()` inside only release / undo a
    savepoint, and the outer transaction is always rolled back. Without it, a normal session."""
    if not dry_run:
        with get_session_factory()() as db:
            yield db
        return
    connection = get_engine().connect()
    outer = connection.begin()
    try:
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
    finally:
        outer.rollback()
        connection.close()


def dossier_files(paths: Iterable[Path]) -> list[Path]:
    """Every `.toml` of the folders (sorted) plus the `.toml` files given, in the order given."""
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.toml")))
        elif path.is_file() and path.suffix == ".toml":
            files.append(path)
    return files


def cmd_import_dossiers(args: argparse.Namespace) -> int:
    files = dossier_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml dossier found in %s", ", ".join(args.paths))
        return 1
    lines: list[ImportLine] = []
    with _session(args.dry_run) as db:
        for path in files:
            warnings: list[ImportLine] = []
            try:
                data = load_dossier_file(path)
                warnings = [
                    ImportLine("warning", path.name, text) for text in dossier_warnings(data)
                ]
                character = import_dossier(
                    db,
                    data,
                    path.name,
                    replace_relations=args.replace_relations,
                    replace_events=args.replace_events,
                )
            except DossierError as exc:
                db.rollback()
                lines.append(ImportLine("failed", path.name, str(exc)))
                lines.extend(warnings)
                continue
            lines.append(
                ImportLine(
                    "imported",
                    path.name,
                    f"-> {character.name}: {len(character.events)} events, "
                    f"{len(character.relations)} relations, {len(character.items)} items, "
                    f"{len(character.actions)} actions, {len(character.journal)} journal entries",
                )
            )
            lines.extend(warnings)
            if relations_locked(character):
                logger.warning(
                    "%s: relations were edited in the app and were kept; "
                    "use --replace-relations to overwrite them with the file",
                    path.name,
                )
            if events_locked(character):
                logger.warning(
                    "%s: events were edited in the app and were kept; "
                    "use --replace-events to overwrite them with the file",
                    path.name,
                )
    status = _print_report(lines)
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_import_structures(args: argparse.Namespace) -> int:
    files = structure_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml structure file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [(path.name, load_structure_file(path)) for path in files]
    except StructureError as exc:
        logger.error("%s", exc)
        return 1
    with get_session_factory()() as db:
        status = _print_report(
            import_structures(db, documents, dry_run=args.dry_run, prune=args.prune)
        )
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_import_shops(args: argparse.Namespace) -> int:
    files = shop_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml shop file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [shop for path in files for shop in load_shop_file(path)]
        with get_session_factory()() as db:
            status = _print_report(import_shops(db, documents, dry_run=args.dry_run))
    except ShopError as exc:
        logger.error("%s", exc)
        return 1
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_scene_coverage(args: argparse.Namespace) -> int:
    """What the scene files describe and what is missing (for the DM and the content writers)."""
    from app.services import scene_images

    with get_session_factory()() as db:
        report = scene_images.coverage(db, args.under or "")
        if report is None:
            logger.error("Unknown place key: %s", args.under)
            return 1
        for line in scene_images.coverage_lines(report):
            print(line)
    return 0


def cmd_import_scenes(args: argparse.Namespace) -> int:
    files = scene_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml scene file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [load_scene_file(path) for path in files]
        with get_session_factory()() as db:
            status = _print_report(import_scenes(db, documents, dry_run=args.dry_run))
    except SceneError as exc:
        logger.error("%s", exc)
        return 1
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_import_maps(args: argparse.Namespace) -> int:
    files = map_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml map file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [load_map_file(path) for path in files]
        with get_session_factory()() as db:
            status = _print_report(import_maps(db, documents, dry_run=args.dry_run))
    except MapFileError as exc:
        logger.error("%s", exc)
        return 1
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_import_sessions(args: argparse.Namespace) -> int:
    files = session_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml session file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [load_session_file(path) for path in files]
        with get_session_factory()() as db:
            lines = import_sessions(db, documents, dry_run=args.dry_run, replace=args.replace)
            status = _print_report(lines)
    except SessionFileError as exc:
        logger.error("%s", exc)
        return 1
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_import_episodes(args: argparse.Namespace) -> int:
    files = episode_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml episode file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [load_episode_file(path) for path in files]
        with get_session_factory()() as db:
            lines = import_episodes(
                db,
                documents,
                dry_run=args.dry_run,
                adopt_recap_images=args.adopt_recap_images,
            )
            status = _print_report(lines)
    except EpisodeFileError as exc:
        logger.error("%s", exc)
        return 1
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_export_recaps(args: argparse.Namespace) -> int:
    from app.services.recap_export import default_folder, export_recaps

    folder = Path(args.folder) if args.folder else default_folder()
    with get_session_factory()() as db:
        result = export_recaps(db, folder)
    print(
        f"Exported {result.recaps} recaps, {result.moments} moments, {result.images} pictures "
        f"({result.bytes} bytes) to {result.folder}"
    )
    return 0


def cmd_import_monsters(args: argparse.Namespace) -> int:
    files = monster_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .json monster file found in %s", ", ".join(args.paths))
        return 1
    with get_session_factory()() as db:
        status = _print_report(import_monsters(db, files, dry_run=args.dry_run))
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_load_timeline(args: argparse.Namespace) -> int:
    with get_session_factory()() as db:
        try:
            report = load_seed(db)
        except ChronologyError as exc:
            logger.error("Invalid timeline dataset: %s", exc.code)
            return 1
    print(
        f"Timeline loaded: {report.created} created, {report.updated} updated, "
        f"{report.unchanged} unchanged, {report.skipped} kept as edited in the app"
    )
    return 0


def cmd_import_battle_maps(args: argparse.Namespace) -> int:
    root = Path(args.folder)
    if not root.is_dir():
        logger.error("Folder not found: %s", root)
        return 1
    status = 0
    with get_session_factory()() as db:
        for entry, battle_map, result in import_library(db, root):
            if battle_map is None:
                print(f"{entry.title}: {result} ({entry.path})")
                status = status or int(result != "missing")
                continue
            size = len(battle_map.image) + len(battle_map.thumbnail or b"")
            print(
                f"{battle_map.name}: {result}, {battle_map.cols}x{battle_map.rows} cells, "
                f"{size / 1024:.0f} KB"
            )
        print(f"Library size: {library_size(db) / 1024 / 1024:.1f} MB")
    return status


def cmd_import_lore(args: argparse.Namespace) -> int:
    from app.services.lore_import import LoreFileError, import_lore, load_lore_file, lore_files

    files = lore_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml lore file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [load_lore_file(path) for path in files]
        with get_session_factory()() as db:
            status = _print_report(import_lore(db, documents, dry_run=args.dry_run))
    except LoreFileError as exc:
        logger.error("%s", exc)
        return 1
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_import_groups(args: argparse.Namespace) -> int:
    from app.services.group_import import (
        GroupFileError,
        group_files,
        import_groups,
        load_group_file,
    )

    files = group_files(Path(path) for path in args.paths)
    if not files:
        logger.error("No .toml group file found in %s", ", ".join(args.paths))
        return 1
    try:
        documents = [load_group_file(path) for path in files]
        with get_session_factory()() as db:
            status = _print_report(import_groups(db, documents, dry_run=args.dry_run))
    except GroupFileError as exc:
        logger.error("%s", exc)
        return 1
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def cmd_load_tier_images(args: argparse.Namespace) -> int:
    """Load illustrated tier map pictures made elsewhere (no Google call)."""
    import json

    from sqlalchemy import select

    from app.models import Place, PlaceMap
    from app.services import tier_maps

    folder = Path(args.folder)
    if not folder.is_dir():
        logger.error("%s is not a folder", folder)
        return 1
    positions = None
    if args.markers:
        try:
            raw = json.loads(Path(args.markers).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.error("Cannot read %s: %s", args.markers, exc)
            return 1
        positions = tier_maps.positions_of(raw)
    only = [name for name in (args.only or "").split(",") if name.strip()]
    with get_session_factory()() as db:
        place = db.scalar(select(Place).where(Place.key == args.map))
        row = db.scalar(select(PlaceMap).where(PlaceMap.place_id == place.id)) if place else None
        if row is None:
            logger.error("No City Map for the place '%s' (run import-maps first)", args.map)
            return 1
        lines = tier_maps.load_folder(
            db, row, folder, only=only, positions=positions, dry_run=args.dry_run
        )
        status = _print_report(lines)
    if args.dry_run:
        print("Dry run: nothing was written")
    return status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    wait = commands.add_parser("wait-db", help="Wait until the database accepts connections")
    wait.add_argument("--attempts", type=int, default=8)
    wait.set_defaults(handler=cmd_wait_db)

    sync = commands.add_parser("sync", help="Synchronise World Anvil articles")
    sync.add_argument("--full", action="store_true", help="Refetch every article")
    sync.set_defaults(handler=cmd_sync)

    create_dm = commands.add_parser("create-dm", help="Create a DM account")
    create_dm.add_argument("--login", required=True)
    create_dm.add_argument("--name", required=True)
    create_dm.add_argument(
        "--password-stdin", action="store_true", help="Read the password from standard input"
    )
    create_dm.set_defaults(handler=cmd_create_dm)

    media = commands.add_parser("import-media", help="Import portraits, maps and sheets")
    media.add_argument("folder", help="Folder containing the files listed in the manifest")
    media.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    media.set_defaults(handler=cmd_import_media)

    players = commands.add_parser(
        "import-characters", help="Create the player accounts and characters of the manifest"
    )
    players.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    players.set_defaults(handler=cmd_import_characters)

    dossiers = commands.add_parser(
        "import-dossiers", help="Import character backstories, relations and inventories"
    )
    dossiers.add_argument(
        "paths", nargs="+", help="Folders (every .toml inside) or single .toml dossier files"
    )
    dossiers.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    dossiers.add_argument(
        "--replace-relations",
        action="store_true",
        help="Also replace relations that the DM edited in the app",
    )
    dossiers.add_argument(
        "--replace-events",
        action="store_true",
        help="Also replace events that the DM edited in the app",
    )
    dossiers.set_defaults(handler=cmd_import_dossiers)

    structures = commands.add_parser(
        "import-structures",
        help="Import organisations, places, positions, NPCs, roles and stat blocks (TOML, JSON)",
    )
    structures.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    structures.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    structures.add_argument(
        "--prune",
        action="store_true",
        help="Also delete the rows whose key is no longer in the files",
    )
    structures.set_defaults(handler=cmd_import_structures)

    shops = commands.add_parser("import-shops", help="Import shop catalogues (TOML files)")
    shops.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    shops.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    shops.set_defaults(handler=cmd_import_shops)

    scenes = commands.add_parser(
        "import-scenes", help="Import scene visuals, occupants and looks (TOML files)"
    )
    scenes.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    scenes.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    scenes.set_defaults(handler=cmd_import_scenes)

    maps = commands.add_parser("import-maps", help="Import City Maps of places (TOML files)")
    maps.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    maps.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    maps.set_defaults(handler=cmd_import_maps)

    coverage = commands.add_parser(
        "scene-coverage", help="List the places, characters and occupants without scene data"
    )
    coverage.add_argument("--under", help="Only this place (key) and everything under it")
    coverage.set_defaults(handler=cmd_scene_coverage)

    sessions = commands.add_parser(
        "import-sessions", help="Import Session Recaps: scenes, loot and open threads (TOML files)"
    )
    sessions.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    sessions.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    sessions.add_argument(
        "--replace",
        action="store_true",
        help="Also overwrite the recaps the DM edited in the app with the file",
    )
    sessions.set_defaults(handler=cmd_import_sessions)

    episodes = commands.add_parser(
        "import-episodes", help="Import Episodes: the DM session journal and its scenes (TOML)"
    )
    episodes.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    episodes.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    episodes.add_argument(
        "--adopt-recap-images",
        action="store_true",
        help="Give a scene without picture the picture of its Session Recap moment (once)",
    )
    episodes.set_defaults(handler=cmd_import_episodes)

    export = commands.add_parser(
        "export-recaps", help="Export every Session Recap (TOML, pictures, manifest); read-only"
    )
    export.add_argument(
        "--folder", default="", help="Target folder (default source/export/session-recaps-<date>)"
    )
    export.set_defaults(handler=cmd_export_recaps)

    monsters = commands.add_parser(
        "import-monsters", help="Import Monster Manual stat blocks (JSON batch files)"
    )
    monsters.add_argument("paths", nargs="+", help="Folders or .json batch files to import")
    monsters.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    monsters.set_defaults(handler=cmd_import_monsters)

    timeline = commands.add_parser(
        "load-timeline", help="Insert the chronology events of the versioned dataset"
    )
    timeline.set_defaults(handler=cmd_load_timeline)

    battle_maps = commands.add_parser(
        "import-battle-maps", help="Import the battle map library from a folder of downloaded maps"
    )
    battle_maps.add_argument("folder", help="Folder that holds the downloaded map packs")
    battle_maps.set_defaults(handler=cmd_import_battle_maps)

    lore = commands.add_parser(
        "import-lore", help="Import app-only Lore: tales, books and artifacts (TOML files)"
    )
    lore.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    lore.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    lore.set_defaults(handler=cmd_import_lore)

    groups = commands.add_parser(
        "import-groups", help="Import the DM's people groups of the Characters section (TOML)"
    )
    groups.add_argument("paths", nargs="+", help="Folders or .toml files to import")
    groups.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    groups.set_defaults(handler=cmd_import_groups)
    tier_images = commands.add_parser(
        "load-tier-images",
        help="Load illustrated tier map pictures (<tier key>-<dm|player>.jpg + .prompt.txt)",
    )
    tier_images.add_argument("folder", help="Folder holding the pictures and their prompts")
    tier_images.add_argument("--map", required=True, help="Place key of the City Map")
    tier_images.add_argument(
        "--only", default="", help="Comma-separated picture names (<tier key>-<dm|player>)"
    )
    tier_images.add_argument(
        "--markers", default="", help="markers.json: the positions each picture was painted for"
    )
    tier_images.add_argument(
        "--dry-run", action="store_true", help="Check and report without writing anything"
    )
    tier_images.set_defaults(handler=cmd_load_tier_images)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
