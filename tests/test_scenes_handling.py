"""Scene Images, handling pass: scene desk on one screen, slim Display line, held items,
« Add NPC » and « Add Monster ». Never calls Google; invented stat blocks only."""

from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import CharacterVisual, Npc, Place, Role, SceneImage
from app.services.here import present
from app.services.scenes import scene_images as si
from tests.factories import bare_numbers, make_character, make_user
from tests.test_scene_images import SECRET, _monster
from tests.test_scenes_pages import MESSAGE, _dm, _done, _post
from tests.test_scenes_polish import _selected, _ticked, jobs  # noqa: F401

HTMX = {"HX-Request": "true"}


def test_the_desk_holds_every_choice_in_one_form_with_defaults(
    db: Session, client: TestClient
) -> None:
    _dm(db, client)
    zilvra = make_character(db, "Zilvra", make_user(db, "zilvra", Role.PLAYER))
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    desk = page.split('id="scene-form"')[1].split("</form>")[0]
    # Message, characters, people present, added people, framing, Display options, Generate.
    for part in (
        'name="message"',
        'name="personnage"',
        'name="occupant"',
        'id="scene-extras"',
        "Add NPC",
        "Add Monster",
        'name="ambiance"',
        'name="quand_pret"',
        'name="titre"',
        "Generate Scene",
    ):
        assert part in desk, part
    assert "<form" not in desk  # one form, nothing nested
    assert desk.count('class="desk-col') == 3
    # The defaults are set: who was there, the usual occupants, « As stored », the title card.
    assert _ticked(desk, "personnage", zilvra.id) and _ticked(desk, "titre", 1)
    assert _ticked(desk, "montrer", 1) and not _ticked(desk, "rideau", 1)
    for field in ("vue", "distance", "angle", "ambiance", "lumiere", "heure"):
        assert _selected(desk, field, ""), field
    assert desk.count("<select") == 6 and 'type="radio"' not in desk
    # Rare things are folded, and the page has no large « On Display » picture.
    assert desk.count("<details") >= 5 and "<details open" not in desk
    assert "Stored descriptions that can be sent" in desk and "Nearby places" in desk
    assert "page-head" not in page and "/image" not in page
    # The search fields belong to no form: Enter in them can never generate (and pay).
    assert desk.count('form="scene-none"') == 2
    assert bare_numbers(page) == []


def test_weapon_chip_and_held_item_on_the_desk(
    db: Session,
    client: TestClient,
    jobs: list[int],  # noqa: F811
) -> None:
    _dm(db, client)
    khaetar = make_character(db, "Khaetar", make_user(db, "keator", Role.PLAYER))
    db.add(
        CharacterVisual(
            character_id=khaetar.id,
            appearance="A red tiefling",
            held_item="a bloodied greataxe",
            held_label="Axe in hand",
        )
    )
    db.commit()
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    hero = page.split('class="desk-hero"')[1].split("</li>")[0]
    # « Weapon drawn » sits next to the name; the other states and the note are folded.
    weapon, fold = hero.split("<details")
    assert f'name="etat" value="{khaetar.id}:weapon"' in weapon
    assert 'title="Holds, when ticked: a bloodied greataxe"' in weapon
    assert "<span>Axe in hand</span>" in weapon and "Weapon drawn" not in weapon
    assert f'name="etat" value="{khaetar.id}:hood"' in fold and 'name="note"' in fold
    assert "Khaetar holds (only with « Axe in hand »)" in page

    data = {"lieu": "hall", "message": MESSAGE, "personnage": [str(khaetar.id)]}
    _post(client, "/mj/scenes", data)
    _post(client, "/mj/scenes", {**data, "etat": [f"{khaetar.id}:weapon"]})
    without, armed = db.get(SceneImage, 1), db.get(SceneImage, 2)
    assert "greataxe" not in without.prompt
    assert "A red tiefling. Khaetar's hands are empty: no weapon in hand." in without.prompt
    held = si.HELD_ITEM_LINE.format(name="Khaetar", item="a bloodied greataxe")
    assert f"A red tiefling. {held}." in armed.prompt
    assert "weapon drawn and held ready" not in armed.prompt
    retry = client.get("/mj/scenes/nouvelle?lieu=hall&depuis=2").text
    assert _ticked(retry, "etat", f"{khaetar.id}:weapon")


def test_add_npc_and_add_monster(
    db: Session,
    client: TestClient,
    jobs: list[int],  # noqa: F811
) -> None:
    world = _dm(db, client)
    smith = Npc(key="smith", name="Dara the Smith", race="Dwarf", gm_notes=f"gm {SECRET}")
    db.add(smith)
    db.commit()
    lurker = _monster(db)

    # Search (HTMX fragments): accents and case ignored, one button per result.
    found = client.get("/mj/scenes/ajout/pnj", params={"q": "DARA"}, headers=HTMX).text
    assert "<html" not in found and 'id="scene-pnj-results"' in found
    assert f'hx-get="/mj/scenes/ajout/pnj/{smith.id}"' in found and "Dwarf" in found
    assert 'hx-target="#scene-extras"' in found and 'type="button"' in found
    assert "Nothing found for « zzz »" in client.get("/mj/scenes/ajout/pnj?q=zzz").text
    assert "<li" not in client.get("/mj/scenes/ajout/pnj?q=").text
    beasts = client.get("/mj/scenes/ajout/monstre", params={"q": "lurk"}, headers=HTMX).text
    assert 'id="scene-monstre-results"' in beasts and "Small Fey (Testkind)" in beasts
    assert f'hx-get="/mj/scenes/ajout/monstre/{lurker.id}"' in beasts
    assert SECRET not in found + beasts

    # Adding returns the row of the form and empties the result list.
    row = client.get(f"/mj/scenes/ajout/pnj/{smith.id}", headers=HTMX).text
    assert f'name="pnj" value="{smith.id}" checked' in row and 'name="pnj_note"' in row
    assert f'name="pnj_id" value="{smith.id}"' in row
    assert 'id="scene-pnj-results" class="desk-results" hx-swap-oob="true"' in row
    beast = client.get(f"/mj/scenes/ajout/monstre/{lurker.id}", headers=HTMX).text
    assert f'name="monstre" value="{lurker.id}" checked' in beast
    assert 'name="monstre_nombre" min="1" max="12" value="1"' in beast
    assert 'name="monstre_note"' in beast and "Test Lurker" in beast
    assert SECRET not in row + beast and bare_numbers(row + beast) == []

    # The scene keeps them: prompt, facts of the scene page, Edit and Retry, Regenerate.
    data = {
        "lieu": "hall",
        "message": MESSAGE,
        "pnj": [str(smith.id)],
        "pnj_id": [str(world["npc"].id), str(smith.id)],  # the first row was unticked
        "pnj_note": ["ignored", "at the anvil"],
        "monstre": [str(lurker.id)],
        "monstre_id": [str(lurker.id)],
        "monstre_nombre": ["3"],
        "monstre_note": ["crouched on the beams"],
    }
    assert _post(client, "/mj/scenes", data).headers["location"] == "/mj/scenes/1"
    assert _post(client, "/mj/scenes", data).headers["location"] == "/mj/scenes/1"  # same request
    changed = {**data, "monstre_nombre": ["4"]}
    assert _post(client, "/mj/scenes", changed).headers["location"] == "/mj/scenes/2"
    assert jobs == [1, 2]
    scene = db.get(SceneImage, 1)
    assert scene.extras == [
        {"kind": "npc", "id": smith.id, "name": "Dara the Smith", "note": "at the anvil"},
        {
            "kind": "monster",
            "id": lurker.id,
            "name": "Test Lurker",
            "count": 3,
            "note": "crouched on the beams",
        },
    ]
    assert (
        f"- Dara the Smith{si.EXTRA_NPC_MARK}: Dwarf. In this scene: at the anvil." in scene.prompt
    )
    assert (
        "- Test Lurker (Small Fey (Testkind)), three of them. In this scene: crouched on"
        in scene.prompt
    )
    assert "Clerk Orm" not in scene.prompt and SECRET not in scene.prompt

    page = client.get("/mj/scenes/1").text
    assert "Added to this scene" in page
    assert "Dara the Smith (at the anvil), Test Lurker × 3 (crouched on the beams)" in page
    retry = client.get("/mj/scenes/nouvelle?lieu=hall&depuis=1").text
    assert f'name="pnj" value="{smith.id}" checked' in retry and 'value="at the anvil"' in retry
    assert f'name="monstre" value="{lurker.id}" checked' in retry
    assert 'name="monstre_nombre" min="1" max="12" value="3"' in retry
    assert retry.count("data-extra-add-box") == 2 and "data-extra-add-box open" not in retry
    elsewhere = client.get("/mj/scenes/nouvelle?lieu=vault&depuis=1").text
    assert f'name="monstre" value="{lurker.id}" checked' in elsewhere  # not tied to the place

    again = _post(client, "/mj/scenes/2/regenerer")
    assert again.headers["location"] == "/mj/scenes/2"  # still pending: the same row
    db.expire_all()
    for old in db.query(SceneImage):
        old.status = "failed"
    db.commit()
    fresh = _post(client, "/mj/scenes/1/regenerer").headers["location"]
    made = db.get(SceneImage, int(fresh.rsplit("/", 1)[1]))
    assert made.id == 3 and made.extras == scene.extras
    # Nothing was added to the stored occupants of the place.
    assert len(si.occupants_of(db, world["hall"])) == 2


def test_scene_page_folds_the_rare_actions(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    scene = _done(db, world["hall"])
    page = client.get(f"/mj/scenes/{scene.id}").text
    main, more = page.split('class="desk-fold scene-view__more"')
    more = more.split("</details>")[0]
    for label in ("Send to Display", "Edit and Retry", "Next Beat", "Regenerate"):
        assert label in main, label
    for label in ("Pin as This Place", "Idle Background", "Download", "Delete", "Title Card"):
        assert label in more and label not in main.split('id="scene-view"')[1], label
    assert 'href="/mj/scenes/archives?lieu=hall"' in page


def test_second_round_search_reaches_parents_and_people(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    yard = Place(key="yard", name="Back Yard", kind="lieu", parent_id=world["city"].id)
    far = Place(key="far-hall", name="Far Hall", kind="batiment")
    db.add_all([yard, far])
    db.commit()
    # A word may belong to a parent: « vault town » finds The Vault of the Town of Test.
    assert [row.place.key for row in si.search_places(db, "vault town")] == ["vault"]
    assert si.search_places(db, "vault nowhere") == []
    # Someone usually present finds the place (label or NPC name).
    assert [row.place.key for row in si.search_places(db, "porters")] == ["hall"]
    assert [row.place.key for row in si.search_places(db, "clerk orm")] == ["hall"]
    # Own-name matches first, then what is under a matching parent, nearest to the top first.
    assert [row.place.key for row in si.search_places(db, "test")] == [
        "land",
        "town",
        "hall",
        "yard",
        "vault",
    ]
    # Once the party is somewhere, the places of its city come before the rest of the world.
    assert [row.place.key for row in si.search_places(db, "hall")] == [
        "far-hall",
        "hall",
        "vault",
    ]
    _done(db, world["room"])  # a scene alone moves nothing: the present does
    assert next(row.place.key for row in si.search_places(db, "hall")) == "far-hall"
    present.move_to(db, world["room"])
    assert [row.place.key for row in si.search_places(db, "hall")] == [
        "hall",
        "vault",
        "far-hall",
    ]
    page = client.get("/mj/scenes", params={"q": "vault town"}).text
    assert "1 place found" in page and "Enter opens the first" in page
    assert 'data-first-result=".place-found__row"' in page and 'data-q="vault town"' in page


def test_tree_is_quiet_and_leads_to_the_party(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    city = world["city"]
    db.add_all(
        [
            Place(key="aaa", name="Aaa Quarter", kind="quartier", parent_id=city.id, position=0),
            Place(key="zzz", name="Zzz Quarter", kind="quartier", parent_id=city.id, position=9),
            Place(key="well", name="Old Well", kind="lieu", parent_id=city.id),
        ]
    )
    db.commit()
    zzz = si._Tree(db).by_key("zzz")
    deep = Place(key="deep", name="Deep Room", kind="piece", parent_id=zzz.id)
    db.add(deep)
    db.commit()
    _done(db, deep)
    present.move_to(db, deep)
    roots = si.place_tree(db)
    town = roots[0].children[0]
    # Inside a place, the order of `place_sort_key`; nothing is unfolded (DM rule: closed).
    assert [node.row.place.key for node in town.children] == ["aaa", "well", "hall", "zzz"]
    assert not town.open and not town.children[3].open and not town.children[0].open
    assert town.children[3].children[0].here
    page = client.get("/mj/scenes").text
    tree = page.split('id="place-tree"')[1].split("scene-home__foot")[0]
    assert tree.index("lieu=aaa") < tree.index("lieu=hall") < tree.index("lieu=zzz")
    # No warning text on the rows: an undescribed place is only dimmed, the reason in a tooltip.
    assert "No description<" not in tree and "place-mark--gap" not in tree
    well = tree.split('data-place="well"')[1].split("</a>")[0]
    assert "place-node__name--bare" in well and 'aria-label="New scene: Old Well' in well
    assert 'title="No description stored for scene images"' in well
    hall = tree.split('data-place="hall"')[1].split("</summary>")[0]
    assert "place-node__name--bare" not in hall
    assert 'class="place-card__meta">City</span>' in page  # the kind, quietly
    assert 'class="place-card__count">4 places</span>' in tree
    # Recent chips carry the place name only (the path is in the tooltip).
    chip = page.split('class="scene-recent"')[1].split("</p>")[0]
    assert "Deep Room</a>" in chip and 'title="Deep Room · Zzz Quarter"' in chip
    assert "desk-head__trail" in page
    assert bare_numbers(page) == []


def test_second_round_add_fragments(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    for index in range(si.SEARCH_LIMIT + 2):
        _monster(db, f"Lurker {index:02d}")
    many = client.get("/mj/scenes/ajout/monstre?q=lurker&lieu=hall").text
    assert many.count('class="desk-result"') == si.SEARCH_LIMIT
    assert "More match: keep typing." in many
    assert "?lieu=hall" in many and 'data-extra-add="scene-extra-monster-' in many
    few = client.get("/mj/scenes/ajout/monstre", params={"q": "lurker 00"}).text
    assert few.count('class="desk-result"') == 1 and "More match" not in few
    # A row: visible « × » before the count, no second line unless there is something to read.
    row = client.get("/mj/scenes/ajout/monstre/1").text
    assert 'aria-hidden="true">×</span>' in row and "desk-extra__meta" not in row
    assert 'id="scene-extra-monster-1"' in row
    # An NPC who is already among the people of this place says so (he is drawn once).
    clerk = world["npc"].id
    listed = client.get(f"/mj/scenes/ajout/pnj/{clerk}?lieu=hall").text
    assert si.EXTRA_ALREADY_LISTED in listed and 'class="desk-extra__meta"' in listed
    elsewhere = client.get(f"/mj/scenes/ajout/pnj/{clerk}?lieu=vault").text
    assert si.EXTRA_ALREADY_LISTED not in elsewhere
    db.add(Npc(key="shade", name="The Shade"))
    db.commit()
    shade = client.get("/mj/scenes/ajout/pnj", params={"q": "shade"}).text
    assert si.EXTRA_NAME_ONLY in shade


def test_second_round_refused_form_keeps_everything(
    db: Session,
    client: TestClient,
    jobs: list[int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _dm(db, client)
    hero = make_character(db, "Zilvra", make_user(db, "zilvra", Role.PLAYER))
    other = make_character(db, "Khaetar", make_user(db, "keator", Role.PLAYER))
    lurker = _monster(db)
    monkeypatch.setattr(si, "is_configured", lambda settings=None: False)
    data = {
        "lieu": "hall",
        "message": "Un message tapé pendant la partie",
        "personnage": [str(hero.id)],
        "etat": [f"{hero.id}:hood"],
        "note_id": [str(hero.id), str(other.id)],
        "note": ["limping", ""],
        "ambiance": "tense",
        "rideau": ["0", "1"],
        "quand_pret": ["0"],
        "legende": "Plus tard",
        "monstre": [str(lurker.id)],
        "monstre_id": [str(lurker.id)],
        "monstre_nombre": ["4"],
        "monstre_note": ["on the beams"],
    }
    refused = _post(client, "/mj/scenes", data)
    assert refused.status_code == 400 and jobs == [] and db.query(SceneImage).count() == 0
    form = refused.text
    assert "what you typed is still here" in form
    assert ">Un message tapé pendant la partie</textarea>" in form
    assert _ticked(form, "personnage", hero.id) and not _ticked(form, "personnage", other.id)
    assert _ticked(form, "etat", f"{hero.id}:hood") and 'value="limping"' in form
    assert _selected(form, "ambiance", "tense") and _ticked(form, "rideau", 1)
    assert not _ticked(form, "quand_pret", 1) and 'value="Plus tard"' in form
    assert f'name="monstre" value="{lurker.id}" checked' in form and 'value="on the beams"' in form
    assert 'name="monstre_nombre" min="1" max="12" value="4"' in form
    assert not _ticked(form, "occupant", si.occupants_of(db, world["hall"])[0].id)


def test_second_round_generate_bar_and_scene_page(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    desk = page.split('id="scene-form"')[1].split("</form>")[0]
    # The Generate bar is the last thing of the form, outside the columns (sticky, full width).
    assert desk.rstrip().endswith("</div>")
    last_column = desk.rindex('class="desk-col')
    assert desk.index('class="scene-actions scene-actions--sticky"') > last_column
    assert desk.index("On the Display") < desk.index("Player characters")
    assert 'rows="4"' in desk and "desk-head__trail" in page
    scene = _done(db, world["hall"])
    view = client.get(f"/mj/scenes/{scene.id}").text
    assert "New Scene Here" in view.split("scene-view__more")[0]


class _Forms(HTMLParser):
    """Which form each control really belongs to, as a browser nests them."""

    def __init__(self) -> None:
        super().__init__()
        self.open: str | None = None
        self.nested = 0
        self.forms: dict[str, str] = {}  # id -> action
        self.inside: dict[str, list[dict[str, str]]] = {}
        self.bound: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "form":
            if self.open is not None:
                self.nested += 1
                return
            self.open = values.get("id", "")
            self.forms[self.open] = values.get("action", "")
            return
        if tag in ("button", "input", "select", "textarea", "details"):
            if "form" in values:
                self.bound.append(values)
            elif self.open is not None:
                self.inside.setdefault(self.open, []).append(values)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.open = None


def test_no_form_is_nested_in_the_scene_form(db: Session, client: TestClient) -> None:
    world = _dm(db, client)
    first, second = _done(db, world["hall"]), _done(db, world["hall"], (10, 90, 200))
    for shown in (None, second):  # nothing on display, then one of the two
        if shown is not None:
            si.set_display(db, shown)
        waiting = [first.id] if shown is not None else [first.id, second.id]
        for query in ("", f"&suite={first.id}", f"&depuis={second.id}"):
            page = client.get(f"/mj/scenes/nouvelle?lieu=hall{query}").text
            assert 'id="scene-earlier"' in page, query
            forms = _Forms()
            forms.feed(page)
            assert forms.nested == 0, query
            desk = forms.inside["scene-form"]
            # Generate, the framing selects and the add drawers are all inside the scene form.
            assert any("data-generate" in control for control in desk), query
            names = {control.get("name") for control in desk}
            assert {"message", "vue", "ambiance", "occupant", "quand_pret"} <= names, query
            assert sum("data-extra-add-box" in control for control in desk) == 2, query
            # The only submit button of the scene form is Generate.
            submits = [c for c in desk if c.get("type") == "submit"]
            assert len(submits) == 1 and "data-generate" in submits[0], query
            # Each « Send to Display » of the strip is bound to its own small form.
            sends = [c for c in forms.bound if c["form"].startswith("scene-send-")]
            assert sorted(c["form"] for c in sends) == [f"scene-send-{i}" for i in waiting], query
            for control in sends:
                scene_id = control["form"].removeprefix("scene-send-")
                assert forms.forms[control["form"]] == f"/mj/scenes/{scene_id}/afficher"
            # Their forms carry the token and the way back, and nothing of the scene.
            for scene_id in waiting:
                held = {c.get("name") for c in forms.inside[f"scene-send-{scene_id}"]}
                assert held == {"csrf_token", "retour"}, query

    # The button really shows the earlier image and buys nothing.
    before = db.query(SceneImage).count()
    sent = _post(
        client, f"/mj/scenes/{first.id}/afficher", {"retour": "/mj/scenes/nouvelle?lieu=hall"}
    )
    assert sent.headers["location"] == "/mj/scenes/nouvelle?lieu=hall"
    db.expire_all()
    assert si.displayed(db).id == first.id and db.query(SceneImage).count() == before
