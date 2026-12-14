"""Scene images, lot B: prompt, Gemini client, job, display state. Never calls Google."""

import base64
import io
import json
from datetime import timedelta

import httpx
import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import (
    CharacterVisual,
    Monster,
    Npc,
    NpcVisual,
    Place,
    PlaceOccupant,
    PlaceVisual,
    Role,
    SceneImage,
    SceneSettings,
    utcnow,
)
from app.services.media import attach_media
from app.services.scenes import scene_images as si
from app.services.scenes.scene_images import (
    GeminiImageClient,
    GeneratedImage,
    SceneGenerationError,
    ScenePrompt,
    build_prompt,
)
from tests.factories import make_article, make_character, make_user

SECRET = "TOP-SECRET-GM-TEXT"


def png(color: tuple[int, int, int] = (200, 30, 30), size: tuple[int, int] = (64, 36)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


class FakeSource:
    def __init__(self, data: bytes | None = None, error: Exception | None = None) -> None:
        self.data = data if data is not None else png(size=(1280, 720))
        self.error = error
        self.prompts: list[ScenePrompt] = []

    def generate(self, prompt: ScenePrompt) -> GeneratedImage:
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return GeneratedImage(self.data, "image/png")


INSIDE = si.SceneOptions.parse({"view": "inside"})  # a building is seen from outside by default


def _world(db: Session) -> dict:
    country = Place(key="land", name="Land of Test", kind="territoire")
    db.add(country)
    db.flush()
    city = Place(key="town", name="Town of Test", kind="ville", parent_id=country.id)
    db.add(city)
    db.flush()
    hall = Place(
        key="hall",
        name="Test Hall",
        kind="batiment",
        parent_id=city.id,
        description=f"description {SECRET}",
    )
    db.add(hall)
    db.flush()
    room = Place(key="vault", name="The Vault", kind="piece", parent_id=hall.id)
    db.add(room)
    db.flush()
    db.add(SceneSettings(id=1, art_direction="Painterly dark fantasy."))
    db.add(PlaceVisual(place_id=country.id, style="Salt flats and basalt."))
    db.add(PlaceVisual(place_id=city.id, style="Black timber city."))
    db.add(
        PlaceVisual(
            place_id=hall.id,
            style="Brass fittings.",
            interior="A long room with a counter.",
            exterior="A squat hall.",
            atmosphere="Smoke and murmurs.",
        )
    )
    db.add(PlaceVisual(place_id=room.id, interior="A cold cellar. Damp walls."))
    npc = Npc(key="clerk", name="Clerk Orm", gm_notes=f"gm {SECRET}", description=f"d {SECRET}")
    db.add(npc)
    db.flush()
    db.add(NpcVisual(npc_id=npc.id, appearance="A thin man with ink-stained cuffs."))
    own = PlaceOccupant(
        place_id=hall.id,
        position=1,
        label="Two porters",
        appearance="Broad men in aprons.",
        spot="by the door",
        activity="hauling crates",
    )
    fallback = PlaceOccupant(
        place_id=hall.id, position=2, npc_id=npc.id, spot="at the counter", activity="stamping"
    )
    db.add_all([own, fallback])
    db.commit()
    return {
        "country": country,
        "city": city,
        "hall": hall,
        "room": room,
        "npc": npc,
        "own": own,
        "fallback": fallback,
    }


def _player(db: Session, login: str, name: str, portrait: bool = True):
    character = make_character(db, name, make_user(db, login, Role.PLAYER))
    if portrait:
        attach_media(
            db, character=character, role="portrait", data=png((10, 20, 30)), filename="p.png"
        )
        db.expire(character)
    return character


# --- prompt ---


def test_prompt_sections_order_and_inheritance(db: Session) -> None:
    w = _world(db)
    prompt = build_prompt(
        db,
        w["hall"],
        "You stand at the counter.",
        [],
        [w["own"], w["fallback"]],
        options=si.SceneOptions.parse({"view": "inside"}),
    )
    text = prompt.text
    assert text.startswith("Create one photorealistic cinematic film still")
    assert "a single wide 16:9 view" in text
    positions = [
        text.index(h)
        for h in (
            "Create one photorealistic cinematic film still",
            "MOMENT (written by the game master in French",
            "LOCATION: Test Hall",
            "WIDER SETTING (context for materials",
            "OTHER PEOPLE PRESENT (inhabitants of the place",
            "COMPOSITION\n",
            "ART DIRECTION\n",
            "RULES\n",
        )
    ]
    assert positions == sorted(positions)
    assert "PLAYER CHARACTERS" not in text
    # nearest ancestor first
    assert text.index("Town of Test: Black timber") < text.index("Land of Test: Salt flats")
    assert "Painterly dark fantasy." in text
    # one of interior / exterior (« Inside » chosen here), never the place's own style line with it
    assert "What is seen: A long room with a counter." in text
    assert "A squat hall." not in text and "Brass fittings." not in text
    assert "Light and mood: Smoke and murmurs." in text
    assert "You stand at the counter." in text
    # occupant: own appearance, then fallback to the NPC visual
    assert "- Two porters: Broad men in aprons. Where: by the door. Doing: hauling crates." in text
    assert "- Clerk Orm: A thin man with ink-stained cuffs. Where: at the counter." in text
    assert si.COMPOSITION_CAMERA in text and si.COMPOSITION_REST in text
    for rule in (si.RULE_ONE_IMAGE, si.RULE_PEOPLE, si.RULE_NO_WRITING, si.RULE_PERIOD):
        assert rule in text
    assert si.RULE_RESEMBLANCE not in text
    assert prompt.images == []


def test_empty_message_means_a_plain_view(db: Session) -> None:
    w = _world(db)
    text = build_prompt(db, w["hall"], "   ", [], []).text
    assert "The player characters have just arrived and are looking at the place." in text
    assert "Nobody is in view: the place is empty." in text


def test_children_only_for_big_places_and_only_described_ones(db: Session) -> None:
    w = _world(db)
    db.add(Place(key="closet", name="Bare Closet", kind="piece", parent_id=w["hall"].id))
    db.commit()
    text = build_prompt(db, w["hall"], "x", [], [], options=INSIDE).text
    assert si.CHILDREN_HEADER in text
    assert "- The Vault: A cold cellar." in text
    assert "Bare Closet" not in text  # no description: noise
    assert "OTHER PEOPLE PRESENT" in text  # « Nobody is in view »
    # a room lists no children; a building seen from the street does not show its rooms
    db.add(Place(key="nook", name="Nook", kind="piece", parent_id=w["room"].id))
    db.add(
        PlaceVisual(place_id=db.scalar(select(Place.id).where(Place.key == "closet")), style="s")
    )
    db.commit()
    assert si.CHILDREN_HEADER not in build_prompt(db, w["room"], "x", [], []).text
    outside = build_prompt(
        db, w["hall"], "x", [], [], options=si.SceneOptions.parse({"view": "outside"})
    ).text
    assert si.CHILDREN_HEADER not in outside
    assert "What is seen: A squat hall." in outside and "A long room" not in outside
    assert si.OUTSIDE_PHRASE in outside


def test_a_building_is_seen_from_outside_unless_inside_is_chosen(db: Session) -> None:
    """DM rule: a scene made from a building's page shows the building from the street; a
    scene inside it is made from one of its rooms (or with « Inside » chosen)."""
    w = _world(db)
    plain = build_prompt(db, w["hall"], "x", [], []).text
    assert "What is seen: A squat hall." in plain and "A long room" not in plain
    assert si.OUTSIDE_PHRASE in plain and si.CHILDREN_HEADER not in plain
    inside = build_prompt(
        db, w["hall"], "x", [], [], options=si.SceneOptions.parse({"view": "inside"})
    ).text
    assert "What is seen: A long room with a counter." in inside
    assert si.OUTSIDE_PHRASE not in inside
    # A building with no outside text is still seen from the street.
    visual = db.get(PlaceVisual, w["hall"].id)
    visual.exterior = ""
    db.commit()
    bare = build_prompt(db, w["hall"], "x", [], []).text
    assert "A long room" not in bare and si.OUTSIDE_PHRASE in bare
    # A room keeps its inside.
    room = build_prompt(db, w["room"], "x", [], []).text
    assert "What is seen: A cold cellar." in room and si.OUTSIDE_PHRASE not in room


def test_at_most_six_children(db: Session) -> None:
    w = _world(db)
    for index in range(8):
        child = Place(key=f"c{index}", name=f"Child{index}", kind="piece", parent_id=w["hall"].id)
        db.add(child)
        db.flush()
        db.add(PlaceVisual(place_id=child.id, style=f"Look {index}."))
    db.commit()
    text = build_prompt(db, w["hall"], "x", [], [], options=INSIDE).text
    assert sum(1 for line in text.splitlines() if line.startswith("- Child")) <= 6
    assert text.count("\n- ") >= 6


def test_place_without_visual_still_gives_a_prompt(db: Session) -> None:
    w = _world(db)
    bare = Place(key="bare", name="Bare Yard", kind="lieu", parent_id=w["city"].id)
    db.add(bare)
    db.commit()
    text = build_prompt(db, bare, "Hello", [], []).text
    assert "LOCATION: Bare Yard" in text
    assert "- Town of Test: Black timber city." in text
    assert si.CHILDREN_HEADER not in text
    # a place with a style line only sends that line
    styled = Place(key="styled", name="Styled", kind="lieu")
    db.add(styled)
    db.flush()
    db.add(PlaceVisual(place_id=styled.id, style="Only a style."))
    db.commit()
    assert "Style: Only a style." in build_prompt(db, styled, "x", [], []).text


def test_ancestor_without_style_is_skipped_and_no_art_direction(db: Session) -> None:
    top = Place(key="top", name="Bare Top", kind="territoire")
    db.add(top)
    db.flush()
    place = Place(key="x", name="Plain", kind="lieu", parent_id=top.id)
    db.add(place)
    db.commit()
    text = build_prompt(db, place, "Hi", [], []).text
    assert "ART DIRECTION" not in text
    assert "WIDER SETTING" not in text and "Bare Top" not in text


def test_unticked_people_are_absent(db: Session) -> None:
    w = _world(db)
    text = build_prompt(db, w["hall"], "x", [], [w["own"]]).text
    assert "Two porters" in text
    assert "Clerk Orm" not in text
    zil = _player(db, "zil", "Zilvra", portrait=False)
    lil = _player(db, "lil", "Lilith Akkadien", portrait=False)
    text = build_prompt(db, w["hall"], "x", [zil], []).text
    assert "Zilvra" in text
    assert "Lilith" not in text
    assert "Nobody is in view" not in text
    assert lil.id


def test_secrets_never_reach_the_prompt(db: Session) -> None:
    w = _world(db)
    w["hall"].gm_notes = f"gm {SECRET}"
    w["fallback"].npc.gm_notes = f"gm {SECRET}"
    zil = _player(db, "zil", "Zilvra")
    db.commit()
    for options in (
        {},
        {"view": "outside", "distance": "close", "angle": "low", "mood": "tense", "light": "dim"},
        {"show_characters": False, "hour": "busy"},
    ):
        prompt = build_prompt(
            db,
            w["hall"],
            "x",
            [zil],
            [w["own"], w["fallback"]],
            options=si.SceneOptions.parse(options),
            states={zil.id: si.CharacterState.parse(["weapon"], "limping")},
        )
        assert SECRET not in prompt.text
        assert "description" not in prompt.text.lower()


def test_character_reference_images_and_wording(db: Session) -> None:
    w = _world(db)
    zil = _player(db, "zil", "Zilvra")
    lil = _player(db, "lil", "Lilith Akkadien")
    db.add(CharacterVisual(character_id=zil.id, appearance="Tall, silver braid"))
    db.commit()
    prompt = build_prompt(db, w["hall"], "x", [lil, zil], [w["own"]])
    assert [i.caption for i in prompt.images] == ["Lilith Akkadien", "Zilvra"]
    assert all(i.role == "character" and i.data for i in prompt.images)
    assert (
        "PLAYER CHARACTERS (the heroes of the scene: place them as the MOMENT says" in prompt.text
    )
    assert "in three-quarter view, faces visible" in prompt.text
    assert "seen from behind" not in prompt.text
    # The portrait gives the face; where it differs from the written sheet, the text wins.
    assert "the written text wins" in si.CHARACTER_REFERENCE
    assert "match the text written about them" in si.RULE_RESEMBLANCE
    assert (
        "- Zilvra: Tall, silver braid. " + si.CHARACTER_REFERENCE.format(n=2, name="Zilvra")
    ) in prompt.text
    assert "- Lilith Akkadien: Reference image 1 is Lilith Akkadien: use it for" in prompt.text
    assert si.RULE_RESEMBLANCE in prompt.text and si.RULE_REFERENCES in prompt.text
    assert prompt.text.index("PLAYER CHARACTERS") < prompt.text.index("OTHER PEOPLE PRESENT")


def test_character_without_portrait_has_no_reference(db: Session) -> None:
    w = _world(db)
    zil = _player(db, "zil", "Zilvra", portrait=False)
    prompt = build_prompt(db, w["hall"], "x", [zil], [])
    assert prompt.images == []
    assert "Reference image 1" not in prompt.text
    assert si.RULE_RESEMBLANCE not in prompt.text
    assert "- Zilvra" in prompt.text


def test_character_portrait_through_main_article(db: Session) -> None:
    w = _world(db)
    article = make_article(db, "Keator Voss")
    attach_media(db, article=article, role="portrait", data=png(), filename="a.png")
    character = make_character(db, "Khaetar", make_user(db, "kea", Role.PLAYER), main=article)
    prompt = build_prompt(db, w["hall"], "x", [character], [])
    assert len(prompt.images) == 1


def test_image_order_pinned_place_then_npc_and_caps(db: Session) -> None:
    w = _world(db)
    # NPC portrait through its WA article
    article = make_article(db, "Clerk Orm WA")
    attach_media(db, article=article, role="portrait", data=png((1, 2, 3)), filename="n.png")
    w["npc"].wa_article_id = article.wa_id
    # pinned place look
    scene = SceneImage(place_id=w["hall"].id, status="done", image=b"WEBPBYTES")
    db.add(scene)
    db.flush()
    db.get(PlaceVisual, w["hall"].id).reference_image_id = scene.id
    db.commit()
    zil = _player(db, "zil", "Zilvra")
    prompt = build_prompt(db, w["hall"], "x", [zil], [w["fallback"]])
    assert [i.role for i in prompt.images] == ["character", "place", "npc"]
    assert prompt.images[1].data == b"WEBPBYTES"
    assert (
        "Reference image 2 is an earlier picture of this place: keep its architecture, layout, "
        "furniture and colours; the people, the camera position and the moment may change."
    ) in prompt.text
    assert (
        "Reference image 3 shows Clerk Orm: use it for the face, hair and clothing only; ignore "
        "its rendering style, its background and any writing or frame on it."
    ) in prompt.text


def test_cap_of_14_and_five_resemblance_characters(db: Session) -> None:
    w = _world(db)
    people = [_player(db, f"p{i}", f"Hero{i}") for i in range(16)]
    prompt = build_prompt(db, w["hall"], "x", people, [])
    assert len(prompt.images) == 14
    assert prompt.text.count("use it for the face, the features and the horns or ears") == 5
    assert "Reference image 6 is Hero5 (loose reference)." in prompt.text
    assert "Reference image" not in prompt.text.split("- Hero14")[1].split("COMPOSITION")[0]


def test_pending_or_failed_pin_is_ignored(db: Session) -> None:
    w = _world(db)
    scene = SceneImage(place_id=w["hall"].id, status="failed")
    db.add(scene)
    db.flush()
    db.get(PlaceVisual, w["hall"].id).reference_image_id = scene.id
    db.commit()
    assert build_prompt(db, w["hall"], "x", [], []).images == []


# --- per-generation controls ---


def _composition(text: str) -> str:
    return text.split("COMPOSITION\n")[1].split("\n\nART DIRECTION")[0]


def test_every_control_adds_its_exact_phrase(db: Session) -> None:
    w = _world(db)
    db.get(PlaceVisual, w["hall"].id).open_air = True
    db.commit()
    plain = _composition(build_prompt(db, w["hall"], "x", [], []).text)
    for control in (si.DISTANCE, si.ANGLE, si.MOOD, si.LIGHT, si.HOUR, si.WEATHER):
        for choice in control.choices:
            options = si.SceneOptions.parse({control.key: choice.key})
            assert options.to_json() == {control.key: choice.key}
            text = _composition(build_prompt(db, w["hall"], "x", [], [], options=options).text)
            assert choice.phrase in text, choice.key
            assert choice.phrase not in plain
            # a camera choice replaces the first sentence of the default composition
            camera = control in (si.DISTANCE, si.ANGLE)
            assert (si.COMPOSITION_CAMERA not in text) is camera, choice.key
            assert si.COMPOSITION_REST in text
    assert si.MOOD.get("tense").phrase == (
        "Mood: tense; people have stopped what they were doing and are watching; harder shadows."
    )
    assert si.WEATHER.get("rain").phrase == "Weather: steady rain, wet stone, reflections."
    assert si.HOUR.get("busy").phrase == "The busy hours: every lantern lit, the place full."
    assert si.ANGLE.get("low").phrase == (
        "Low camera, looking slightly up, so the architecture towers."
    )
    both = si.SceneOptions.parse({"distance": "establishing", "angle": "high"})
    text = _composition(build_prompt(db, w["hall"], "x", [], [], options=both).text)
    assert si.DISTANCE.get("establishing").phrase in text and si.ANGLE.get("high").phrase in text


def test_no_weather_and_no_sky_under_a_roof(db: Session) -> None:
    w = _world(db)  # the hall is not open to the sky
    options = si.SceneOptions.parse({"weather": "rain", "hour": "dusk"})
    text = build_prompt(db, w["hall"], "x", [], [], options=options).text
    assert "Weather:" not in text and "Dusk:" not in text
    lanterns = si.SceneOptions.parse({"hour": "night_hours"})
    assert "The night hours:" in build_prompt(db, w["hall"], "x", [], [], options=lanterns).text


def test_unknown_choices_are_dropped() -> None:
    options = si.SceneOptions.parse({"mood": "silly", "view": 3, "angle": "low", "extra": "x"})
    assert options.to_json() == {"angle": "low"}
    assert si.SceneOptions.parse(None) == si.SceneOptions()
    assert si.SceneOptions.parse({"show_characters": False}).to_json() == {"show_characters": False}
    assert ("Camera angle", "Low") in options.labels()


def test_view_falls_back_when_the_place_has_only_one_text(db: Session) -> None:
    w = _world(db)  # the vault has an interior only
    options = si.SceneOptions.parse({"view": "outside"})
    text = build_prompt(db, w["room"], "x", [], [], options=options).text
    assert "What is seen: A cold cellar. Damp walls." in text
    assert si.OUTSIDE_PHRASE not in text


def test_hidden_player_characters(db: Session) -> None:
    w = _world(db)
    zil = _player(db, "zil", "Zilvra")
    options = si.SceneOptions.parse({"show_characters": False})
    prompt = build_prompt(db, w["hall"], "x", [zil], [w["own"]], options=options)
    assert prompt.images == []
    assert "PLAYER CHARACTERS" not in prompt.text and "Zilvra" not in prompt.text
    assert si.HIDDEN_CHARACTERS_PHRASE in prompt.text
    assert si.RULE_RESEMBLANCE not in prompt.text


def test_right_now_state_of_a_character(db: Session) -> None:
    w = _world(db)
    zil = _player(db, "zil", "Zilvra", portrait=False)
    state = si.CharacterState.parse(
        ["hood", "weapon", "nonsense"], "  carrying   the wounded guard. "
    )
    assert state.keys == ("weapon", "hood")
    text = build_prompt(db, w["hall"], "x", [zil], [], states={zil.id: state}).text
    assert (
        "- Zilvra: Right now: weapon drawn and held ready; hood up, the face partly in shadow; "
        "carrying the wounded guard."
    ) in text
    assert si.CharacterState.parse([], "").empty


def test_held_item_is_sent_only_with_the_weapon_state(db: Session) -> None:
    w = _world(db)
    kha = _player(db, "kha", "Khaetar", portrait=False)
    zil = _player(db, "zil", "Zilvra", portrait=False)
    db.add(
        CharacterVisual(
            character_id=kha.id,
            appearance="A red tiefling",
            held_item="a greataxe,  the blade wet with blood",
        )
    )
    db.add(CharacterVisual(character_id=zil.id, appearance="A drow with a whip at her belt"))
    db.commit()
    held = si.HELD_ITEM_LINE.format(name="Khaetar", item="a greataxe, the blade wet with blood")
    assert held == (
        "In this scene Khaetar holds, drawn and ready, a greataxe, the blade wet with blood"
    )
    empty = si.EMPTY_HANDS_LINE.format(name="Khaetar")
    assert empty == "Khaetar's hands are empty: no weapon in hand."

    def text(*keys: str, **extra: object) -> str:
        states = {kha.id: si.CharacterState.parse(keys), zil.id: si.CharacterState.parse(keys)}
        return build_prompt(db, w["hall"], "x", [kha, zil], [], states=states, **extra).text

    for unarmed in (text(), text("hood", "wounded")):
        assert "greataxe" not in unarmed and "holds, drawn" not in unarmed
        # Someone who has such an item and does not hold it is said empty-handed; others are not.
        assert f"- Khaetar: A red tiefling. {empty}" in unarmed
        assert unarmed.count("hands are empty") == 1
    assert f"{empty} Right now: hood up" in text("hood", "wounded")
    armed = text("weapon")
    # One sentence about the character; it replaces the generic « weapon drawn » phrase.
    assert f"- Khaetar: A red tiefling. {held}.\n" in armed
    assert "hands are empty" not in armed
    both = text("weapon", "hood")
    assert f"{held}. Right now: hood up, the face partly in shadow." in both
    # Someone without a held item only gets the state.
    assert (
        "- Zilvra: A drow with a whip at her belt. Right now: weapon drawn and held ready." in armed
    )
    assert armed.count("holds, drawn and ready") == 1
    hidden = text("weapon", options=si.SceneOptions(show_characters=False))
    assert "greataxe" not in hidden
    assert si.held_items(db, [kha, zil]) == {
        kha.id: si.HeldItem("Weapon drawn", "a greataxe,  the blade wet with blood")
    }
    db.get(CharacterVisual, kha.id).held_label = "Axe in hand"
    db.commit()
    assert si.held_items(db, [kha])[kha.id].label == "Axe in hand"


def _monster(db: Session, name: str = "Test Lurker", **extra: object) -> Monster:
    """An invented stat block (never Monster Manual text)."""
    values = {"size": "Small", "creature_type": "Fey (Testkind)", "cr": "1/4", "cr_value": 0.25}
    monster = Monster(
        key=name.lower().replace(" ", "-"),
        name=name,
        alignment=f"a {SECRET}",
        treasure=f"t {SECRET}",
        data={"traits": [{"name": "Trait", "text": f"data {SECRET}"}]},
        **{**values, **extra},
    )
    db.add(monster)
    db.commit()
    return monster


def test_added_npcs_and_monsters_in_the_prompt(db: Session) -> None:
    w = _world(db)
    smith = Npc(
        key="smith",
        name="Dara the Smith",
        race="Dwarf",
        gender="woman",
        age="60",
        title="Master smith",
        standing=f"s {SECRET}",
        gm_notes=f"gm {SECRET}",
        description=f"d {SECRET}",
    )
    nameless = Npc(key="shade", name="The Shade")
    db.add_all([smith, nameless])
    db.commit()
    lurker = _monster(db)
    extras = [
        si.SceneExtra("npc", w["npc"].id, note="leaning on the door"),
        si.SceneExtra("npc", smith.id),
        si.SceneExtra("npc", nameless.id),
        si.SceneExtra("npc", 9999),
        si.SceneExtra("monster", lurker.id, 3, "crouched on the beams"),
        si.SceneExtra("monster", 9999, 2),
    ]
    text = build_prompt(db, w["hall"], "x", [], [w["own"]], extras=extras).text
    people = text.split(si.PEOPLE_HEADER)[1].split("\n\n")[0]
    assert "- Two porters:" in people
    # A visual sheet when there is one, else race, gender and age (never the title); then
    # the DM's note as its own sentence. The added people come first, marked as central.
    mark = si.EXTRA_NPC_MARK
    note = si.EXTRA_NOTE_LINE.format(note="leaning on the door")
    assert note == "In this scene: leaning on the door"
    assert f"- Clerk Orm{mark}: A thin man with ink-stained cuffs. {note}." in people
    assert f"- Dara the Smith{mark}: Dwarf, woman, 60." in people
    assert "Master smith" not in text
    assert f"- The Shade{mark}\n" in people
    assert people.index("- The Shade") < people.index("- Two porters:")
    creatures = text.split(si.CREATURES_HEADER)[1].split("\n\n")[0].strip()
    assert creatures == (
        "- Test Lurker (Small Fey (Testkind)), three of them. In this scene: crouched on the beams."
    )
    assert si.RULE_CREATURES in text and si.NOBODY not in text
    assert (
        text.index(si.PEOPLE_HEADER) < text.index(si.CREATURES_HEADER) < text.index("COMPOSITION")
    )
    assert SECRET not in text

    # One creature, no note: the printed name, size and type, nothing else.
    alone = build_prompt(
        db, w["hall"], "x", [], [], extras=[si.SceneExtra("monster", lurker.id)]
    ).text
    assert f"{si.CREATURES_HEADER}\n- Test Lurker (Small Fey (Testkind))\n" in alone
    assert si.PEOPLE_HEADER not in alone and si.NOBODY not in alone
    # Without any creature the section and its rule are absent.
    plain = build_prompt(db, w["hall"], "x", [], [w["own"]]).text
    assert si.CREATURES_HEADER not in plain and si.RULE_CREATURES not in plain
    # An NPC already listed as an occupant of the place is drawn once.
    twice = build_prompt(
        db, w["hall"], "x", [], [w["fallback"]], extras=[si.SceneExtra("npc", w["npc"].id)]
    ).text
    assert twice.count("- Clerk Orm") == 1

    assert si.SceneExtra.parse("monster", "7", "99", "  in   the dark ") == si.SceneExtra(
        "monster", 7, si.MONSTER_MAX, "in the dark"
    )
    assert si.SceneExtra.parse("monster", "7", "", "").count == 1
    assert si.SceneExtra.parse("npc", "7", "5", "").count == 1
    assert si.SceneExtra.parse("npc", "abc") is None and si.SceneExtra.parse("ghost", 1) is None


def test_added_npc_portrait_is_a_reference_image(db: Session) -> None:
    w = _world(db)
    article = make_article(db, "Clerk Orm")
    w["npc"].wa_article_id = article.wa_id
    db.commit()
    attach_media(db, article=article, role="portrait", data=png((1, 2, 3)), filename="c.png")
    prompt = build_prompt(db, w["hall"], "x", [], [], extras=[si.SceneExtra("npc", w["npc"].id)])
    assert [image.role for image in prompt.images] == ["npc"]
    assert si.NPC_REFERENCE.format(n=1, label="Clerk Orm") in prompt.text


def test_extras_are_stored_guarded_and_regenerated(db: Session) -> None:
    w = _world(db)
    lurker = _monster(db)
    extras = [
        si.SceneExtra("monster", lurker.id, 2, "on the roof"),
        si.SceneExtra("npc", w["npc"].id),
        si.SceneExtra("monster", lurker.id, 5),  # the same monster twice: the first row wins
        si.SceneExtra("npc", 9999),
    ]
    scene = si.start_scene(db, w["hall"], "x", [], [], extras=extras)
    assert scene.extras == [
        {
            "kind": "monster",
            "id": lurker.id,
            "name": "Test Lurker",
            "count": 2,
            "note": "on the roof",
        },
        {"kind": "npc", "id": w["npc"].id, "name": "Clerk Orm"},
    ]
    assert "two of them. In this scene: on the roof." in scene.prompt
    assert f"- Clerk Orm{si.EXTRA_NPC_MARK}:" in scene.prompt
    assert si.extra_labels(scene) == ["Test Lurker × 2 (on the roof)", "Clerk Orm"]
    # The duplicate guard reads the extras: the same request is the same row, another is not.
    assert si.start_scene(db, w["hall"], "x", [], [], extras=extras).id == scene.id
    other = si.start_scene(db, w["hall"], "x", [], [], extras=extras[:1])
    assert other.id != scene.id and si.start_scene(db, w["hall"], "x", [], []).id != scene.id

    source = FakeSource()
    si.run_scene_job(scene.id, source)
    assert "two of them. In this scene: on the roof." in source.prompts[-1].text
    db.refresh(scene)
    fresh = si.regenerate(db, scene)
    assert fresh.id != scene.id and fresh.extras == scene.extras
    rows = si.extra_rows(db, si.extras_of(fresh))
    assert [(row.kind, row.name, row.count, row.note) for row in rows] == [
        ("monster", "Test Lurker", 2, "on the roof"),
        ("npc", "Clerk Orm", 1, ""),
    ]
    assert rows[0].meta == "Small Fey (Testkind)" and rows[1].meta == "Visual sheet stored"


def test_search_of_npcs_and_monsters(db: Session) -> None:
    _world(db)
    db.add(Npc(key="elodie", name="Élodie de Brume", race="Elfe", title="la Veilleuse"))
    db.commit()
    _monster(db)
    _monster(db, "Lurker Chief", size="Medium")
    assert [row.name for row in si.search_npcs(db, "ELODIE brume")] == ["Élodie de Brume"]
    assert si.search_npcs(db, "elo")[0].meta == "Elfe"  # the title is never sent
    assert [row.name for row in si.search_npcs(db, "clerk")] == ["Clerk Orm"]
    assert si.search_npcs(db, "  ") == [] and si.search_npcs(db, "zzz") == []
    found = si.search_monsters(db, "lurker")
    assert [row.name for row in found] == ["Lurker Chief", "Test Lurker"]  # starts with it first
    assert found[0].meta == "Medium Fey (Testkind)" and SECRET not in repr(found)
    assert si.search_monsters(db, "") == []


def test_next_beat_uses_the_previous_image_instead_of_the_pinned_look(db: Session) -> None:
    w = _world(db)
    pinned = SceneImage(place_id=w["hall"].id, status="done", image=b"PINNED")
    previous = SceneImage(place_id=w["hall"].id, status="done", image=b"PREVIOUS")
    db.add_all([pinned, previous])
    db.flush()
    db.get(PlaceVisual, w["hall"].id).reference_image_id = pinned.id
    db.commit()
    prompt = build_prompt(db, w["hall"], "x", [], [], parent=previous)
    assert [i.data for i in prompt.images] == [b"PREVIOUS"]
    assert (
        "Reference image 1 is the previous moment of this same scene: keep this room and these "
        "people as shown; only the moment changes."
    ) in prompt.text
    assert "earlier picture of this place" not in prompt.text


def test_helpers(db: Session) -> None:
    w = _world(db)
    assert [p.key for p in si.ancestors_of(db, w["room"])] == ["land", "town", "hall"]
    assert [o.id for o in si.occupants_of(db, w["hall"])] == [w["own"].id, w["fallback"].id]
    guest = _player(db, "gst", "Guest One", portrait=False)
    guest.is_guest = True
    gone = _player(db, "off", "Gone", portrait=False)
    gone.player.is_active = False
    db.commit()
    assert {c.name for c in si.candidate_characters(db)} == {"Guest One"}
    view = si.preview(db, w["hall"])
    assert view.art_direction == "Painterly dark fantasy."
    assert view.ancestors == [
        ("Land of Test", "Salt flats and basalt."),
        ("Town of Test", "Black timber city."),
    ]
    assert view.interior == "A long room with a counter."
    assert view.children[0].name == "The Vault"
    assert view.occupants[1].appearance == "A thin man with ink-stained cuffs."
    assert view.has_reference_image is False and view.open_air is False
    assert SECRET not in repr(view)


# --- jobs ---


def test_start_scene_and_successful_job(db: Session) -> None:
    w = _world(db)
    zil = _player(db, "zil", "Zilvra")
    scene = si.start_scene(db, w["hall"], "  You enter.  ", [zil.id, 9999], [w["own"].id, 9999])
    assert scene.status == "pending"
    assert scene.message == "You enter."
    assert scene.place_name == "Test Hall"
    assert scene.model == get_settings().gemini_image_model
    assert scene.characters == [{"id": zil.id, "name": "Zilvra"}]
    assert scene.occupants == [{"id": w["own"].id, "label": "Two porters"}]
    assert "You enter." in scene.prompt
    source = FakeSource()
    si.run_scene_job(scene.id, source)
    db.expire_all()
    done = db.get(SceneImage, scene.id)
    assert done.status == "done" and done.error == ""
    assert (done.width, done.height) == (1280, 720)
    assert Image.open(io.BytesIO(done.image)).format == "WEBP"
    thumb = Image.open(io.BytesIO(done.thumbnail))
    assert thumb.width == 480 and thumb.height == 270
    assert len(source.prompts) == 1
    assert source.prompts[0].text == done.prompt
    assert len(source.prompts[0].images) == 1  # portrait recomputed at run time


def test_an_empty_message_is_allowed(db: Session) -> None:
    w = _world(db)
    scene = si.start_scene(db, w["hall"], "   ", [], [])
    assert scene.status == "pending" and scene.message == ""
    assert si.EMPTY_MOMENT in scene.prompt


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (SceneGenerationError("timeout"), "did not answer in time"),
        (SceneGenerationError("http_error", "HTTP 429 quota"), "HTTP 429 quota"),
        (SceneGenerationError("blocked"), "safety"),
        (SceneGenerationError("no_image"), "no image"),
        (RuntimeError("boom"), "could not be processed"),
    ],
)
def test_job_failures(db: Session, error: Exception, expected: str) -> None:
    w = _world(db)
    scene = si.start_scene(db, w["hall"], "Go", [], [])
    si.run_scene_job(scene.id, FakeSource(error=error))
    db.expire_all()
    row = db.get(SceneImage, scene.id)
    assert row.status == "failed"
    assert expected in row.error
    assert row.image is None


def test_job_fails_on_garbage_image_and_missing_place(db: Session) -> None:
    w = _world(db)
    scene = si.start_scene(db, w["hall"], "Go", [], [])
    si.run_scene_job(scene.id, FakeSource(data=b"not an image"))
    db.expire_all()
    assert db.get(SceneImage, scene.id).status == "failed"
    other = si.start_scene(db, w["room"], "Go", [], [])
    db.delete(w["room"])
    db.commit()
    si.run_scene_job(other.id, FakeSource())
    db.expire_all()
    assert "no longer exists" in db.get(SceneImage, other.id).error


def test_not_configured_is_refused_before_any_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _world(db)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    get_settings.cache_clear()
    try:
        assert si.is_configured() is False
        with pytest.raises(SceneGenerationError) as info:
            si.start_scene(db, w["hall"], "Go", [], [])
        assert info.value.code == "not_configured"
        assert db.scalar(select(SceneImage)) is None
        with pytest.raises(SceneGenerationError) as info:
            GeminiImageClient("", model="m", image_size="2K", aspect_ratio="16:9")
        assert info.value.code == "not_configured"
    finally:
        get_settings.cache_clear()


def test_a_job_without_a_source_never_reaches_google(db: Session) -> None:
    """The suite's offline guard: the client built from the settings answers HTTP 503."""
    w = _world(db)
    scene = si.start_scene(db, w["hall"], "Go", [], [])
    si.run_scene_job(scene.id)
    db.expire_all()
    row = db.get(SceneImage, scene.id)
    assert row.status == "failed" and "HTTP 503" in row.error


def test_job_ignores_non_pending(db: Session) -> None:
    w = _world(db)
    scene = si.start_scene(db, w["hall"], "Go", [], [])
    scene.status = "failed"
    db.commit()
    source = FakeSource()
    si.run_scene_job(scene.id, source)
    assert source.prompts == []


def test_regenerate_makes_a_new_row_with_same_inputs(db: Session) -> None:
    w = _world(db)
    zil = _player(db, "zil", "Zilvra")
    first = si.start_scene(db, w["hall"], "Go", [zil.id], [w["own"].id])
    assert si.regenerate(db, first).id == first.id  # still pending: no second paid image
    si.run_scene_job(first.id, FakeSource())
    db.refresh(first)
    again = si.regenerate(db, first)
    assert again.id != first.id and again.status == "pending"
    assert again.characters == first.characters and again.occupants == first.occupants
    assert again.message == "Go"
    db.delete(w["hall"])
    db.commit()
    db.expire_all()
    with pytest.raises(SceneGenerationError) as info:
        si.regenerate(db, db.get(SceneImage, first.id))
    assert info.value.code == "place_missing"


def test_stale_rule(db: Session) -> None:
    w = _world(db)
    scene = si.start_scene(db, w["hall"], "Go", [], [])
    assert si.is_stale(scene) is False and si.effective_status(scene) == "pending"
    scene.created_at = utcnow() - timedelta(minutes=6)
    assert si.is_stale(scene) is True and si.effective_status(scene) == "failed"
    scene.status = "done"
    assert si.is_stale(scene) is False


def _done(db: Session, place: Place) -> SceneImage:
    scene = si.start_scene(db, place, "Go", [], [])
    si.run_scene_job(scene.id, FakeSource())
    db.expire_all()
    return db.get(SceneImage, scene.id)


def test_display_is_unique(db: Session) -> None:
    w = _world(db)
    a, b = _done(db, w["hall"]), _done(db, w["hall"])
    assert si.displayed(db) is None
    si.set_display(db, a)
    si.set_display(db, b)
    db.expire_all()
    assert si.displayed(db).id == b.id
    assert db.scalars(select(SceneImage).where(SceneImage.on_display.is_(True))).all() == [b]
    si.clear_display(db)
    assert si.displayed(db) is None
    pending = si.start_scene(db, w["hall"], "Go", [], [])
    with pytest.raises(SceneGenerationError):
        si.set_display(db, pending)


def test_pin_idle_and_delete_clear_references(db: Session) -> None:
    w = _world(db)
    scene = _done(db, w["hall"])
    si.pin_as_place_look(db, scene)
    si.set_idle(db, scene)
    assert db.get(PlaceVisual, w["hall"].id).reference_image_id == scene.id
    assert si.idle_image(db).id == scene.id
    # a pinned image now travels as the place reference
    assert [i.role for i in build_prompt(db, w["hall"], "x", [], []).images] == ["place"]
    # pinning a place with no visual row creates one
    other = Place(key="o", name="Other", kind="lieu")
    db.add(other)
    db.commit()
    other_scene = _done(db, other)
    si.pin_as_place_look(db, other_scene)
    assert db.get(PlaceVisual, other.id).reference_image_id == other_scene.id
    si.delete_scene(db, scene)
    assert db.get(SceneImage, scene.id) is None
    assert db.get(PlaceVisual, w["hall"].id).reference_image_id is None
    assert db.get(SceneSettings, 1).idle_image_id is None
    assert si.idle_image(db) is None


def test_idle_creates_settings_row(db: Session) -> None:
    place = Place(key="p", name="P", kind="lieu")
    db.add(place)
    db.commit()
    scene = _done(db, place)
    assert db.get(SceneSettings, 1) is None
    si.set_idle(db, scene)
    assert db.get(SceneSettings, 1).idle_image_id == scene.id


def test_gallery_newest_first_and_limit(db: Session) -> None:
    w = _world(db)
    ids = [si.start_scene(db, w["hall"], f"m{i}", [], []).id for i in range(3)]
    assert [s.id for s in si.gallery(db)] == ids[::-1]
    assert len(si.gallery(db, 2)) == 2


# --- Gemini client ---


def _settings(**extra: str) -> Settings:
    base = {
        "database_url": "postgresql://x/y",
        "secret_key": "k" * 40,
        "gemini_api_key": "KEY-123",
    }
    return Settings(**{**base, **extra})  # type: ignore[arg-type]


def _client(handler, **extra: str) -> GeminiImageClient:
    settings = _settings(**extra)
    return GeminiImageClient(
        settings.gemini_api_key.get_secret_value(),
        model=settings.gemini_image_model,
        image_size=settings.scene_image_size,
        aspect_ratio=settings.scene_aspect_ratio,
        transport=httpx.MockTransport(handler),
    )


def _prompt() -> ScenePrompt:
    from app.services.scenes.scene_images import ReferenceImage

    return ScenePrompt("Draw it.", [ReferenceImage(b"\x89PNGdata", "image/png", "character", "Z")])


def test_settings_defaults() -> None:
    settings = _settings()
    assert settings.gemini_image_model == "gemini-3-pro-image"
    assert settings.scene_image_size == "2K" and settings.scene_aspect_ratio == "16:9"
    assert settings.is_configured() is True
    assert _settings(gemini_api_key="").is_configured() is False
    assert "KEY-123" not in repr(settings)


def test_client_builds_the_request() -> None:
    seen: dict = {}
    encoded = base64.b64encode(png()).decode()

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "image", "mime_type": "image/png", "data": encoded}],
                    }
                ],
            },
        )

    result = _client(handler).generate(_prompt())
    assert result.mime_type == "image/png" and result.data == png()
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert seen["headers"]["x-goog-api-key"] == "KEY-123"
    assert seen["headers"]["api-revision"] == "2026-05-20"
    assert seen["body"] == {
        "model": "gemini-3-pro-image",
        "input": [
            {"type": "text", "text": "Draw it."},
            {
                "type": "image",
                "mime_type": "image/png",
                "data": base64.b64encode(b"\x89PNGdata").decode(),
            },
        ],
        "response_format": {"type": "image", "aspect_ratio": "16:9", "image_size": "2K"},
    }


def test_client_parses_output_image_fallback() -> None:
    encoded = base64.b64encode(b"IMG").decode()
    result = _client(
        lambda r: httpx.Response(200, json={"output_image": {"data": encoded}})
    ).generate(_prompt())
    assert result.data == b"IMG" and result.mime_type == "image/png"


def _error(handler_response: httpx.Response) -> SceneGenerationError:
    with pytest.raises(SceneGenerationError) as info:
        _client(lambda r: handler_response).generate(_prompt())
    return info.value


def test_client_http_error_has_status_and_message_but_never_the_key() -> None:
    err = _error(httpx.Response(400, json={"error": {"message": "Bad KEY-123 value", "code": 400}}))
    assert err.code == "http_error"
    assert "HTTP 400" in err.detail and "Bad" in err.detail
    assert "KEY-123" not in err.message


def test_client_blocked_no_image_and_failed() -> None:
    blocked = _error(
        httpx.Response(
            200,
            json={
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": "Blocked: safety"}],
                    }
                ],
            },
        )
    )
    assert blocked.code == "blocked"
    none = _error(httpx.Response(200, json={"status": "completed", "steps": []}))
    assert none.code == "no_image"
    failed = _error(
        httpx.Response(200, json={"status": "failed", "errors": [{"code": "x", "message": "boom"}]})
    )
    assert failed.code == "failed" and "boom" in failed.detail
    assert _error(httpx.Response(200, content=b"<html>")).code == "no_image"


def test_client_timeout_and_network_errors() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(SceneGenerationError) as info:
        _client(timeout).generate(_prompt())
    assert info.value.code == "timeout"
    with pytest.raises(SceneGenerationError) as info:
        _client(network).generate(_prompt())
    assert info.value.code == "network"
