# Architecture

The map of the code, for somebody who opens the repository by hand. How to run and test it is in the
[README](../README.md).

## The tree

```
app/
  main.py          create_app(): middlewares, routers in order, /health, /sw.js, error pages
  config.py        settings, from the environment and .env
  db.py            engine and sessions
  deps.py          who is logged in; the guards CurrentDm and CurrentPlayer
  security.py      passwords, CSRF check, login rate limit
  models.py        every table (its first lines are the table of contents)
  templating.py    render(), template filters, ASSET_VERSION
  cli.py           python -m app.cli <command>
  text.py          comparing names: accents, case, articles, « did you mean »
  sections.py      the five sections of the site
  presentation.py  pictures, taglines and natural order in templates
  chronology.py    the calendar: eras and how a year is written
  branding.py, credits.py   names of the app, licences of stat blocks
  routes/          one file per feature: reads the request, calls a service, renders
  services/        all the logic, one folder per feature
  worldanvil/      World Anvil: API client, BBCode to HTML, automatic links, visibility of an article
  templates/       Jinja: base.html, components/ (shared macros), one folder per feature
  static/          css/, js/, fonts/, icons/, vendor/ (HTMX), sw.js, offline.html
  data/            the chronology loaded at each start
migrations/        Alembic, one numbered file per schema change
tests/             one file per feature; conftest.py (database), factories.py (users, articles…)
scripts/pt.sh      runs the tests
source/            not in the repository: the content files that the importers read
```

## Where does a feature live?

Services are under `app/services/`, templates under `app/templates/`, styles and scripts under
`app/static/css/` and `app/static/js/`. `base.css` and `core.js` serve every page.

| Feature | Routes | Services | Templates | Style and script | Tests |
| --- | --- | --- | --- | --- | --- |
| Battles: board, tokens, movement, obstacles, maps | `battles.py` | `battle/` | `battle/` | `battle.css`, `battle.js`, `battle-stage.js`, `battle-obstacles.js` | `test_battle*`, `test_map_obstacles` |
| The player's character: rolls, actions, sheet, profile | `player.py`, `play.py` | `characters/`, `dice.py`, `units.py` | `player/`, `components/play_panel.html` | `session.css`, `sheet.css`, `dice.css`, `session.js`, `dice.js` | `test_player_session`, `test_play`, `test_rolls`, `test_guests` |
| Character dossiers and journals | `dm.py`, `player.py` | `characters/dossiers.py` | `dm/`, `player/`, `journal/`, `components/` | `dossier.css` | `test_dossier*`, `test_journal`, `test_character_events` |
| Places, NPCs, roles, organisations | `fiches.py`, `structures.py` | `places/` | `fiches/`, `components/territory.html` | `structure.css`, `fiches.css` | `test_fiches`, `test_structures`, `test_organisations`, `test_place_*` |
| World section | `monde.py` | `places/world.py` | `monde/` | `monde.css` | `test_monde`, `test_villes`, `test_batiments`, `test_enclaves` |
| City Maps and painted tier maps | `place_maps.py` | `maps/` | `fiches/` | `monde.css` | `test_place_map`, `test_tier_maps` |
| Characters section: tags, groups of people | `personnage.py` | `people/` | `personnage/` | `people.css`, `late.css` | `test_person*` |
| Lore | `lore.py` | `lore/` | `lore/` | `lore.css`, `lore-entries.css` | `test_lore*` |
| Chronology | `chronology.py` | `lore/chronology.py`, `lore/chronology_sync.py` | `chronology/` | `chronology.css` | `test_chronology*` |
| Scene Images and the TV Display | `scenes.py` | `scenes/` | `scenes/` | `scenes.css`, `dictation.css`, `scenes.js` | `test_scene*`, `test_place_display` |
| Episodes | `episodes.py` | `scenes/episodes.py`, `scenes/episode_import.py` | `episodes/` | `episodes.css` | `test_episodes` |
| Shops | `shops.py` | `shops.py` | `shop/` | `shop.css`, `shop.js` | `test_shops` |
| Monsters and encounters | `monsters.py` | `monsters/` | `monsters/` | `monsters.css` | `test_monsters` |
| Rules database (PHB 2024 classes, spells, feats) | | `rules/`, `characters/rules_reference.py` | `components/rules_entry.html` | | `test_rules` |
| Articles and sync with World Anvil | `dm.py` | `sync.py`, `articles.py`, `access.py` | `dm/` | `base.css` | `test_sync`, `test_bbcode`, `test_visibility` |
| Automatic links | `links.py` | `linking.py` | `dm/` | `autolinks.css`, `links.js` | `test_linking`, `test_autolink_app` |
| Hosted pictures and sheets | `media.py`, `dm.py` | `media.py`, `media_processing.py` | `dm/` | `dm-admin.css` | `test_media` |
| Accounts and login | `auth.py`, `dm.py` | `accounts.py` | `login*.html`, `dm/` | `base.css` | `test_player_login`, `test_invitations`, `test_passwordless` |

Three folders hold a module of their own name. Import the module, not the folder:
`from app.services.lore import lore`.

## How a request flows

1. **Middlewares** (`app/main.py`): limit on the size of a request, session cookie, security headers.
   The content policy forbids inline scripts and styles: behaviour goes through `data-*` attributes
   read by the files of `app/static/js/`.
2. **CSRF** (`security.csrf_protect`): every request that writes needs the session's token, sent by HTMX
   from `base.html` or by a hidden `csrf_token` field.
3. **Guard**: a route under `/mj` takes `CurrentDm`, under `/joueur` `CurrentPlayer`, under `/jeu`
   `Member` (the DM or any player; `_character` then checks whose character it is). The wrong role
   gets a 404, a visitor the login page.
4. **Handler** (`app/routes/`): thin. It calls a service; a service refuses with `XxxError(code)`, and
   the handler turns the code into an English message.
5. **Answer**: `render(request, "folder/page.html", {...})`. When HTMX asks (`is_htmx`), only the
   fragment, whose template name starts with `_`. After a form: a flash message and a redirect (303).

A page that refreshes itself sends the key of what it shows and gets an empty 204 while nothing
changed, so that nothing moves under the reader (`tests/test_polling_contract.py`).

## The data

`app/models.py` lists every table by group. Three origins, never mixed:

- **World Anvil copies** (`wa_articles`, `wa_images`): rewritten by each sync; never store anything
  else there.
- **Imported content** (places, NPCs, lore, dossiers, shops, maps…): written by the importers from TOML
  files, found again by a stable `key`.
- **Made in the app** (accounts, battles, play state, purchases, pictures, the DM's choices).

Stored words are part of the data and stay in French where they are (`mj`, `joueurs`, `famille`); the
interface is in English.

## Who decides what a player sees

Each rule has one owner. Change it there, never only in a template.

| What | Owner |
| --- | --- |
| Articles | `access.accessible_article_ids`, `worldanvil/visibility.py` |
| Places, NPCs, roles, organisations | `places/structures.py` (`_World`), `places/fiches.py` (`FicheBuilder`) |
| Dossiers | `characters/dossiers.py` (`build_dossier(dm=False)`) |
| What a character sees on the battle map: ground, tokens, obstacles | `battle/battles.py` (`player_sight`, `visible_tokens`, `player_mark`), `battle/obstacles.py` (`player_marks`) |
| City Maps | `maps/place_maps.py`, `maps/tier_maps.py` (`player_can_open`) |
| Lore and chronology | `lore/lore.py` (`Scope`), `lore/chronology.py` (`visible_query`) |
| Hosted files | `media.asset_for_user` |

New content is hidden (`mj`) until the DM shows it.

## Styles and scripts

- `templates/base.html` links every stylesheet and script, in order, and the order matters: a later
  stylesheet wins, and `late.css` comes after the other shared ones. The TV page
  (`scenes/display.html`) loads the same scripts and only the styles it needs.
- The scripts are plain files sharing one global scope. A file may call at load only what an earlier
  file declares. Listeners are set once on the document, so that they also serve what HTMX brings.
- `ASSET_VERSION` (`app/templating.py`) is in the address of every file: raise it after any change to
  a stylesheet or a script. `static/sw.js` keeps them on the phone under that version.
- Every fold (`<details>`) starts closed (`tests/test_closed_by_default.py`).

## How to add…

**A page.** A handler in `app/routes/<feature>.py` with its guard, the logic in the service, a template
extending `base.html`. A new router is included in `create_app()`. Test that the DM sees it, and that a
player does not see what is hidden. `tests/test_registries.py` checks the guard.

**A stylesheet or a script.** The file, its line in `base.html` (a script: in `scenes/display.html` too)
and in the `PRECACHE` list of `static/sw.js`. The registry tests tell what is missing.

**A column.** The model in `app/models.py`, then `migrations/versions/00NN_<what>.py` with the next
number, the same constraint names and a real `downgrade()`. Migrations speak SQL, never the models,
which keep changing. Then the importer that fills it and the page that shows it.

**A command.** `cmd_<name>` and its parser in `app/cli.py`, the work in a service, `--dry-run` if it
writes. An importer of content is also a step of `IMPORT_ALL_STEPS`.

## Two paths that must not move

Migrations already applied import them: `app.services.artefact_split` (0010) and
`app.sections.section_key` (0011).
