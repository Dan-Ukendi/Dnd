# Campaign Companion

A small web application for running one D&D 5e (2024) campaign among friends.

- **DM area** (`/mj`): places, NPCs, organisations, lore, chronology, character dossiers, battles,
  shops, monsters, scene images for a TV, episodes. The DM sees and edits everything.
- **Player area** (`/joueur`): the player's own character (rolls, actions, sheet, map, shop) and what
  the DM has shared. Anything hidden answers a plain 404, never « forbidden ».

The pages are rendered on the server (FastAPI, Jinja2, HTMX), made for phones first, and installable as
an app. Content comes from TOML files imported from the command line, from edits made in the app, and
from a [World Anvil](https://www.worldanvil.com) world whose articles are copied into the database.

**To find your way in the code, read [docs/architecture.md](docs/architecture.md).**

## Stack

Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Postgres (psycopg 3), Jinja2, HTMX, Pillow. No build
step: the stylesheets and scripts of `app/static/` are served as they are.

## Run it locally

1. Python environment (on Linux and macOS, `.venv/bin/` instead of `.venv/Scripts/`):

   ```bash
   python -m venv .venv
   .venv/Scripts/pip install -r requirements-dev.txt
   ```

2. Two local databases, one for development and one that the tests rebuild at each run:

   ```bash
   docker run -d --name campaign-dev-pg  -p 55433:5432 -e POSTGRES_PASSWORD=<choose one> -e POSTGRES_DB=campaign_dev  postgres:17-alpine
   docker run -d --name campaign-test-pg -p 55432:5432 -e POSTGRES_PASSWORD=<choose one> -e POSTGRES_DB=campaign_test postgres:17-alpine
   ```

3. Copy `.env.example` to `.env` and fill it in: `DATABASE_URL`
   (`postgresql://postgres:<password>@localhost:55433/campaign_dev`), `SECRET_KEY`,
   `APP_ENV=development`. Leave `DATABASE_URL_UNPOOLED` empty.

4. Create the tables and a DM account, then start the server:

   ```bash
   .venv/Scripts/python -m alembic upgrade head
   .venv/Scripts/python -m app.cli load-timeline
   .venv/Scripts/python -m app.cli create-dm --login <login> --name <name>
   .venv/Scripts/python -m uvicorn app.main:app --reload --port 8000
   ```

   In a folder synchronised by OneDrive or Dropbox, set `WATCHFILES_FORCE_POLLING=true` before
   `uvicorn`, otherwise `--reload` misses changes.

Every setting, with its default, is in `app/config.py`. The ones that are not in `.env.example`:

| Variable | What it does |
| --- | --- |
| `PASSWORDLESS_LOGIN` | `true`: whoever opens the site picks the DM or a player, without a code |
| `WA_TIMELINE_ID` | World Anvil timeline that holds the chronology (by default, found by its title) |
| `GEMINI_API_KEY` | paid image generation; empty = the buttons say « not configured » |
| `GEMINI_IMAGE_MODEL`, `SCENE_IMAGE_SIZE`, `SCENE_ASPECT_RATIO` | model and format of the scene images |
| `TOKEN_ICON_MODEL`, `TOKEN_ICON_SIZE`, `TOKEN_ICON_PRICE` | the same for the pictures of battle tokens |

## Test it

```bash
bash scripts/pt.sh                            # the whole suite
bash scripts/pt.sh tests/test_battles.py      # one file, or any pytest argument
.venv/Scripts/ruff check .
.venv/Scripts/ruff format --check .
```

`scripts/pt.sh` runs one suite at a time on the test database. The tests never reach World Anvil or
the image service.

## Commands

`.venv/Scripts/python -m app.cli <command>`; `--help` after a command gives its options.

| Command | What it does |
| --- | --- |
| `wait-db` | waits until the database answers |
| `create-dm` | creates a DM account |
| `sync` | copies the World Anvil articles that changed (`--full`: all) |
| `load-timeline` | loads the chronology kept in `app/data/timeline_events.json` |
| `import-all` | every content importer below marked *, in one all-or-nothing run |
| `import-structures` * | organisations, places, positions, NPCs, roles, stat blocks |
| `import-scenes` * | looks and occupants of places, for the scene images |
| `import-lore` * | legends, books and artefacts |
| `import-groups` * | the DM's groups of people |
| `import-maps` * | City Maps of places |
| `import-map-obstacles` * | obstacles of the battle maps |
| `import-shops` * | shop catalogues |
| `import-dossiers` * | dossiers of the played characters (only with `--with dossiers`) |
| `import-episodes` * | episodes and their scenes |
| `import-threads` * | the DM's threads and clocks for State of Play (`source/threads`; templates skipped) |
| `import-monsters` | Monster Manual stat blocks |
| `import-rules` | rules database: classes and their tables, subclasses, spells, feats, options (`source/rules/data`, then `source/rules/homebrew`) |
| `import-media`, `import-characters` | portraits, maps, sheets, first accounts (`media-manifest.toml`) |
| `import-battle-maps` | library of battle maps, from a folder of downloaded packs |
| `load-tier-images`, `load-token-icons` | pictures already painted: no paid call |
| `scene-coverage` | lists what the scene images still lack |

Imports are safe to repeat: a file already imported reports « unchanged ». Most take `--dry-run`:
always use it first. The content files are not in this repository (`source/` is ignored by git).

## Deploy it

Render builds the web service from `render.yaml` at every push to `main`; the start command waits for
the database, applies the migrations and loads the chronology before serving. The database is a Neon
Postgres: `DATABASE_URL` is its pooled address, `DATABASE_URL_UNPOOLED` the direct one, used by the
migrations. Set both on Render, with `SECRET_KEY` and the World Anvil keys. `/health` must answer 200.

`neon.ts` and `package.json` belong to the Neon command line tool; the application does not use them.
