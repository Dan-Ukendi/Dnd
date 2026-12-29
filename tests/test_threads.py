"""Here and Now, stage 4: threads and clocks, Came Due, State of Play (`/mj/situation`).

Invented names only (the scene test world: Land of Test > Town of Test > Test Hall > The Vault).
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.models import (
    Battle,
    CharacterJournalEntry,
    CharacterLevelUp,
    CharacterPlayState,
    CharacterPurchase,
    Episode,
    Journey,
    Organisation,
    Role,
    SceneShowing,
    TimelineEvent,
    WorldThread,
    WorldThreadStep,
)
from app.services.here import present, situation, threads
from app.services.here.present import Moment
from app.services.here.thread_import import (
    ThreadFileError,
    import_threads,
    load_thread_file,
    thread_files,
)
from app.services.lore.chronology import (
    ChronologyError,
    add_app_event,
    load_seed,
    validate_event_data,
)
from tests.factories import bare_numbers, csrf_token, login, make_character, make_user
from tests.test_scene_images import _world
from tests.test_scenes_pages import _done

THREADS_TOML = """
[[threads]]
key = "gloom-guild-plan"
name = "The Gloom Guild's Plan"
kind = "faction"
organisation = "gloom-guild"
place = "town"
status = "The guild buys every lantern of the town."
as_of_episode = 1

[[threads.steps]]
text = "The guild owns the lantern market. Nobody notices yet."
due = { day = 3, part = "dusk" }

[[threads.steps]]
text = "The guild names a new master."

[[threads]]
key = "bell-festival"
name = "The Bell Festival"
kind = "festival"
place = "vault"

[[threads.steps]]
text = "The bells ring for the festival."
due = { day = 5, part = "dawn" }

[[threads]]
key = "quiet-stance"
name = "The Quiet Stance"
kind = "thread"
status = "Nobody speaks of the old tower."
"""

ROUTES = [
    ("get", "/mj/situation", {}),
    ("post", "/mj/situation/etapes/1", {"quoi": "happened"}),
]


def _write(tmp_path: Path, text: str = THREADS_TOML, name: str = "test-threads.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _world_and_guild(db: Session) -> dict:
    world = _world(db)
    guild = Organisation(key="gloom-guild", name="Gloom Guild")
    db.add(guild)
    db.commit()
    return {**world, "guild": guild}


def _import(db: Session, path: Path, *, dry_run: bool = False) -> list[str]:
    lines = import_threads(db, [load_thread_file(path)], dry_run=dry_run)
    return [f"{line.status} {line.label}" for line in lines]


def _step(db: Session, key: str, position: int = 1) -> WorldThreadStep:
    db.expire_all()
    return db.scalars(
        select(WorldThreadStep)
        .join(WorldThread)
        .where(WorldThread.key == key, WorldThreadStep.position == position)
    ).one()


def _dm(db: Session, client: TestClient, tmp_path: Path) -> dict:
    world = _world_and_guild(db)
    _import(db, _write(tmp_path))
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    return world


def _post(client: TestClient, path: str, data: dict | None = None):
    token = csrf_token(client, "/mj/situation")
    return client.post(path, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


# --- the importer ---


def test_import_created_updated_unchanged_and_deleted(db: Session, tmp_path: Path) -> None:
    _world_and_guild(db)
    path = _write(tmp_path)
    assert _import(db, path, dry_run=True) == [
        "created thread gloom-guild-plan",
        "created thread bell-festival",
        "created thread quiet-stance",
    ]
    assert db.scalar(select(func.count()).select_from(WorldThread)) == 0  # dry run
    _import(db, path)
    plan = db.scalars(select(WorldThread).where(WorldThread.key == "gloom-guild-plan")).one()
    assert plan.organisation.key == "gloom-guild" and plan.place.key == "town"
    assert [(s.position, s.due_day, s.due_part) for s in plan.steps] == [
        (1, 3, "dusk"),
        (2, None, None),
    ]
    assert plan.source_file == "test-threads.toml" and plan.as_of_episode == 1
    assert set(_import(db, path)) == {
        "unchanged thread gloom-guild-plan",
        "unchanged thread bell-festival",
        "unchanged thread quiet-stance",
    }
    # The DM answered the first step; a re-import keeps the answer (matched by position).
    first = _step(db, "gloom-guild-plan")
    threads.settle(db, first, "file")
    event_id = _step(db, "gloom-guild-plan").event_id
    changed = THREADS_TOML.replace("Nobody notices yet.", "Nobody notices.").replace(
        '[[threads.steps]]\ntext = "The guild names a new master."\n', ""
    )
    changed = changed.split('[[threads]]\nkey = "quiet-stance"')[0]
    lines = _import(db, _write(tmp_path, changed))
    assert "updated thread gloom-guild-plan" in lines
    assert "deleted thread quiet-stance" in lines  # its key left its file
    kept = _step(db, "gloom-guild-plan")
    assert kept.text == "The guild owns the lantern market. Nobody notices."
    assert (kept.state, kept.event_id) == ("happened", event_id)
    assert len(kept.thread.steps) == 1  # the removed step is deleted
    assert db.get(TimelineEvent, event_id) is not None  # its event stays
    # Another file never deletes the threads of this one.
    other = _write(
        tmp_path, '[[threads]]\nkey = "other-one"\nname = "Other"\nkind = "thread"\n', "b.toml"
    )
    assert _import(db, other) == ["created thread other-one"]
    assert db.scalar(select(func.count()).select_from(WorldThread)) == 3


def test_import_reports_every_problem_with_suggestions(db: Session, tmp_path: Path) -> None:
    _world_and_guild(db)
    bad = """
[[threads]]
key = "one-thread"
nam = "Typo"
kind = "factoin"

[[threads.steps]]
text = "  "

[[threads.steps]]
text = "Half a date."
due = { day = 4 }

[[threads.steps]]
text = "Wrong part."
due = { day = 4, part = "dusc" }
"""
    with pytest.raises(ThreadFileError) as error:
        load_thread_file(_write(tmp_path, bad))
    text = str(error.value)
    assert "unknown key 'nam' (did you mean 'name'?)" in text
    assert "name is required" in text
    assert "kind must be one of" in text and "(did you mean 'faction'?)" in text
    assert "text is required and cannot be empty" in text
    assert "due needs both a day and a part" in text
    assert "(did you mean 'dusk'?)" in text
    unknown = """
[[threads]]
key = "one-thread"
name = "One"
kind = "thread"
organisation = "glom-guild"
place = "hal"

[[threads]]
key = "one-thread"
name = "Twice"
kind = "thread"
"""
    with pytest.raises(ThreadFileError) as error:
        import_threads(db, [load_thread_file(_write(tmp_path, unknown))])
    text = str(error.value)
    assert "unknown organisation « glom-guild » (did you mean 'gloom-guild'?)" in text
    assert "unknown place « hal » (did you mean 'hall'?)" in text
    assert "also used in" in text
    assert db.scalar(select(func.count()).select_from(WorldThread)) == 0


def test_templates_are_never_read(
    db: Session, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _world_and_guild(db)
    folder = tmp_path / "threads"
    folder.mkdir()
    _write(folder, THREADS_TOML, "threads.template.toml")
    assert thread_files([folder]) == []
    assert thread_files([folder / "threads.template.toml"]) == []
    assert cli_main(["import-threads", str(folder)]) == 1
    assert cli_main(["import-all", "--source", str(tmp_path), "--only", "threads"]) == 0
    assert "Summary: nothing to import" in capsys.readouterr().out
    assert db.scalar(select(func.count()).select_from(WorldThread)) == 0
    _write(folder, THREADS_TOML, "real.toml")
    assert cli_main(["import-all", "--source", str(tmp_path), "--only", "threads"]) == 0
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(WorldThread)) == 3


# --- came due: computed from the clock ---


def test_came_due_follows_the_clock(db: Session, tmp_path: Path) -> None:
    _world_and_guild(db)
    _import(db, _write(tmp_path))
    assert threads.came_due(db) == []  # Day 1 · Morning
    present.set_clock(db, 3, "evening")
    due = threads.came_due(db)
    assert [(d.thread.key, d.step.position) for d in due] == [("gloom-guild-plan", 1)]
    assert due[0].due_label == "Day 3 · Dusk, today"
    present.set_clock(db, 3, "afternoon")  # the clock goes back: not due any more
    assert threads.came_due(db) == []
    present.set_clock(db, 9, "night")
    due = threads.came_due(db)
    assert [d.thread.key for d in due] == ["gloom-guild-plan", "bell-festival"]
    assert due[0].due_label == "Day 3 · Dusk, 6 days ago"
    # The undated step and the status-only thread never come due.
    assert all(d.step.due_day is not None for d in due)
    assert threads.came_due(db, Moment(10_000, "night"))[-1].thread.key == "bell-festival"
    assert threads.relative_label(Moment(5, "dawn"), Moment(4, "night")) == "in 1 day"
    plan = _step(db, "gloom-guild-plan").thread
    assert threads.progress(plan) == "0 of 2 steps happened"
    assert threads.fold_label(plan) == "2 steps · 0 happened"


# --- the DM's answers ---


def test_file_creates_one_hidden_chronicle_event(db: Session, tmp_path: Path) -> None:
    world = _world_and_guild(db)
    _import(db, _write(tmp_path))
    present.move_to(db, world["hall"])
    present.set_episode(db, 3)
    step = _step(db, "gloom-guild-plan")
    threads.settle(db, step, "file", "notable")
    step = _step(db, "gloom-guild-plan")
    event = db.get(TimelineEvent, step.event_id)
    assert event.code == f"CLK-{step.id}"
    assert event.title == "The Gloom Guild's Plan: The guild owns the lantern market."
    assert event.summary == step.text
    assert (event.visibility, event.chronicle, event.session) == ("mj", True, 3)
    assert (event.importance, event.origin, event.modified_by_dm) == ("notable", "ajout", True)
    assert event.place == "Town of Test"  # the thread's place, before the party's
    assert step.state == "happened" and step.settled_at is not None
    # The seed loader leaves it alone (never deletes, skips DM-modified rows).
    load_seed(
        db,
        [
            validate_event_data(
                {
                    "code": "SEED-1",
                    "title": "Seed",
                    "start_year": 1,
                    "importance": "mineur",
                    "origin": "canon",
                }
            )
        ],
    )
    db.expire_all()
    assert db.get(TimelineEvent, step.event_id).title.startswith("The Gloom Guild's Plan")
    # Reopen keeps the event; filing again links the same event (one step, one event).
    threads.settle(db, _step(db, "gloom-guild-plan"), "reopen")
    assert _step(db, "gloom-guild-plan").state == "waiting"
    threads.settle(db, _step(db, "gloom-guild-plan"), "file")
    assert _step(db, "gloom-guild-plan").event_id == event.id
    assert (
        db.scalar(
            select(func.count()).select_from(TimelineEvent).where(TimelineEvent.code.like("CLK-%"))
        )
        == 1
    )
    with pytest.raises(ChronologyError):  # the code is taken
        add_app_event(db, code=event.code, title="Again")


def test_happened_dismiss_reopen_and_refusals(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    _dm(db, client, tmp_path)
    step = _step(db, "gloom-guild-plan")
    path = f"/mj/situation/etapes/{step.id}"
    assert _post(client, path, {"quoi": "happened"}).headers["location"] == "/mj/situation"
    assert _step(db, "gloom-guild-plan").state == "happened"
    answer = _post(client, path, {"quoi": "skip"})  # already answered: flash, nothing changed
    assert answer.status_code == 303
    assert "already answered" in client.get("/mj/situation").text
    assert _step(db, "gloom-guild-plan").state == "happened"
    _post(client, path, {"quoi": "reopen", "retour": "/mj/ici"})
    assert _step(db, "gloom-guild-plan").state == "waiting"
    assert (
        _post(client, path, {"quoi": "skip", "retour": "https://evil.test/"}).headers["location"]
        == "/mj/situation"
    )
    assert _step(db, "gloom-guild-plan").state == "skipped"
    assert _post(client, path, {"quoi": "later"}).status_code == 400
    assert _post(client, path, {"quoi": "file", "importance": "huge"}).status_code == 303
    assert _step(db, "gloom-guild-plan").event_id is None  # dismissed / bad importance: no event
    assert _post(client, "/mj/situation/etapes/999999", {"quoi": "happened"}).status_code == 404


# --- pages and players ---


def test_routes_are_dm_only(
    db: Session, client: TestClient, other_client: TestClient, tmp_path: Path
) -> None:
    _world_and_guild(db)
    _import(db, _write(tmp_path))
    make_user(db, "maitre", Role.DM)
    make_character(db, "Zed Test", make_user(db, "zed", Role.PLAYER))
    sid = _step(db, "gloom-guild-plan").id
    for method, path, data in ROUTES:
        path = path.replace("/1", f"/{sid}")
        answer = (
            client.get(path, follow_redirects=False)
            if method == "get"
            else client.post(path, data=data, follow_redirects=False)
        )
        assert answer.status_code in (303, 403), path
    login(other_client, "zed")
    for method, path, data in ROUTES:
        path = path.replace("/1", f"/{sid}")
        if method == "get":
            assert other_client.get(path).status_code == 404, path
        else:
            token = csrf_token(other_client, "/joueur/jets")
            answer = other_client.post(
                path, data={**data, "csrf_token": token}, follow_redirects=False
            )
            assert answer.status_code == 404, path
    assert _step(db, "gloom-guild-plan").state == "waiting"


def _feed_seed(db: Session, world: dict) -> None:
    """One row of each kind the feed reads, a party member with a journal and a chronicle."""
    zed = make_character(db, "Zed Test", make_user(db, "zed", Role.PLAYER))
    present.move_to(db, world["hall"])
    scene = _done(db, world["hall"])
    db.add(SceneShowing(scene_image_id=scene.id))
    db.add(Battle(name="Cellar Brawl"))
    db.add(CharacterPurchase(character_id=zed.id, item_name="Lantern", shop_name="Test Shop"))
    db.add(CharacterLevelUp(character_id=zed.id, from_level=1, to_level=2))
    db.add(Journey(name="Road of Test"))
    db.add(CharacterPlayState(character_id=zed.id, heroic_inspiration=True, concentration="Bless"))
    db.add(
        CharacterJournalEntry(
            character_id=zed.id,
            episode=2,
            title="The Fog",
            lists={"quests": ["Find the lamplighter"], "leads": ["Who sold the oil?"]},
        )
    )
    db.add(Episode(number=2, title="The Fog Episode"))
    db.commit()
    add_app_event(db, code="TEST-1", title="A hidden happening", session=2)
    db.commit()


def test_state_of_play_page(db: Session, client: TestClient, tmp_path: Path) -> None:
    world = _dm(db, client, tmp_path)
    _feed_seed(db, world)
    present.set_clock(db, 4, "night")
    threads.settle(db, _step(db, "gloom-guild-plan", 2), "happened")
    page = client.get("/mj/situation")
    assert page.status_code == 200
    html = page.text
    for words in (
        "State of Play",
        "Day 4 · Night",
        "Test Hall · Town of Test",
        "Came Due",
        "The guild owns the lantern market. Nobody notices yet.",
        "came due Day 3 · Dusk, 1 day ago",
        "Faction Plan",
        "Festival",
        "Plot Thread",
        "The guild buys every lantern of the town.",
        "as of Episode 1",
        "1 of 2 steps happened",
        "due Day 5 · Dawn, in 1 day",
        "2 steps · 1 happened",
        "Moved to Test Hall · Town of Test · Day 1 · Morning",
        "Shown on the Display: Test Hall · Town of Test",
        "Battle « Cellar Brawl » started",
        "Zed Test bought Lantern at Test Shop",
        "Level 2 granted to Zed Test",
        "Journey « Road of Test » planned",
        "« The Gloom Guild&#39;s Plan »: a step happened",
        "Level Up waiting",
        "Heroic Inspiration",
        "Concentration: Bless",
        "Find the lamplighter",
        "Who sold the oil?",
        "Zed Test · Episode 2 · 1 quest · 1 lead",
        "A hidden happening",
        "DM Only",
        "Last Episode: The Fog Episode",
        'id="fil-gloom-guild-plan"',
        "Expand all",
    ):
        assert words in html, words
    assert "<details open" not in html and " open>" not in html
    assert bare_numbers(html) == []
    # The Here page: Came Due first, Threads Here (the party is in the hall, under the town).
    here = client.get("/mj/ici").text
    assert "Came Due" in here and "Threads Here" in here and "/mj/situation" in here
    assert here.index("Came Due") < here.index("What the Players See")
    assert (
        "The Gloom Guild&#39;s Plan" in here
        and "The Bell Festival" not in here.split("Threads Here")[1]
    )
    assert bare_numbers(here) == []
    # The dashboard: the count and the State of Play button.
    home = client.get("/mj").text
    assert "1 thing came due" in home and 'href="/mj/situation"' in home


def test_state_of_play_empty(db: Session, client: TestClient) -> None:
    _world(db)
    make_user(db, "maitre", Role.DM)
    login(client, "maitre")
    html = client.get("/mj/situation").text
    assert "No thread yet" in html and "Nothing came due" in html
    assert "came due" not in client.get("/mj").text
    assert bare_numbers(html) == []
    assert db.scalar(select(func.count()).select_from(WorldThread)) == 0


def test_players_never_see_threads(
    db: Session, client: TestClient, other_client: TestClient, tmp_path: Path
) -> None:
    world = _dm(db, client, tmp_path)
    _feed_seed(db, world)
    present.set_clock(db, 9, "night")
    present.set_show_players(db, True)
    threads.settle(db, _step(db, "gloom-guild-plan"), "file")
    login(other_client, "zed")
    for path in (
        "/joueur/jets",
        "/joueur/actions",
        "/joueur/fiche",
        "/joueur/profil",
        "/joueur/chronologie",
        "/joueur/chronologie?vue=chronique",
    ):
        html = other_client.get(path).text
        for text in (
            "Gloom Guild",
            "lantern market",
            "The Bell Festival",
            "Nobody speaks of the old tower",
            "Came Due",
            "State of Play",
            "/mj/situation",
        ):
            assert text not in html, (path, text)
    filed = db.get(TimelineEvent, _step(db, "gloom-guild-plan").event_id)
    assert other_client.get(f"/joueur/chronologie/evenements/{filed.id}").status_code == 404
    # The player line never carries thread text.
    line = present.player_line(db)
    assert line is not None and "Gloom" not in line.text


def test_situation_reads_only(db: Session, tmp_path: Path) -> None:
    """The page view never writes: no present row is created by a GET-side build."""
    _world_and_guild(db)
    _import(db, _write(tmp_path))
    page = situation.build(db)
    assert page.now.moment == Moment(1, "morning") and page.came_due == []
    assert page.thread_count == 3 and not db.new and not db.dirty


def test_every_step_form_carries_the_csrf_token(
    db: Session, client: TestClient, tmp_path: Path
) -> None:
    _dm(db, client, tmp_path)
    present.set_clock(db, 9, "night")
    for path in ("/mj/situation", "/mj/ici"):
        html = client.get(path).text
        assert "/mj/situation/etapes/" in html
        assert 'name="csrf_token" value=""' not in html
