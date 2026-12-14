"""Voice dictation on the scene form: a hidden « Dictate » button next to the message field,
revealed by scenes.js only when the browser has speech recognition. Never calls Google."""

import re
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import SceneImage
from tests.test_scenes_handling import _Forms
from tests.test_scenes_pages import _dm

ROOT = Path(__file__).resolve().parent.parent


def _button(page: str) -> str:
    match = re.search(r"<button[^>]*data-dictate=\"scene-message\"[^>]*>", page)
    assert match, "no dictation button"
    return match.group(0)


def test_dictate_button_is_hidden_inside_the_form_and_never_submits(
    db: Session, client: TestClient
) -> None:
    _dm(db, client)
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    button = _button(page)
    # Hidden until scenes.js finds the API; a plain button that cannot submit.
    assert " hidden" in button and 'type="button"' in button
    assert 'aria-controls="scene-message"' in button and 'aria-pressed="false"' in button
    assert "Dictate" in page.split(button)[1].split("</button>")[0]
    # The status line for errors is there and empty, hidden.
    status = re.search(r"<p[^>]*data-dictate-status=\"scene-message\"[^>]*></p>", page)
    assert status and " hidden" in status.group(0) and 'role="status"' in status.group(0)

    forms = _Forms()
    forms.feed(page)
    assert forms.nested == 0
    desk = forms.inside["scene-form"]
    assert any(c.get("data-dictate") == "scene-message" for c in desk)
    submits = [c for c in desk if c.get("type") == "submit"]
    assert len(submits) == 1 and "data-generate" in submits[0]
    # The field it fills is the message of the scene form.
    assert any(c.get("id") == "scene-message" and c.get("name") == "message" for c in desk)


def test_dictation_markup_respects_the_csp(db: Session, client: TestClient) -> None:
    _dm(db, client)
    page = client.get("/mj/scenes/nouvelle?lieu=hall").text
    assert "style=" not in page
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", page) is None
    assert re.search(r"\son[a-z]+=", page) is None
    # Showing the form buys nothing.
    assert db.query(SceneImage).count() == 0


def test_the_page_script_has_the_voice_dictation_block() -> None:
    script = (ROOT / "app" / "static" / "js" / "scenes.js").read_text(encoding="utf-8")
    block = script.split("// Voice dictation (DM scene form)")[1]
    assert "window.SpeechRecognition || window.webkitSpeechRecognition" in block
    assert 'recognition.lang = "fr-FR"' in block
    assert "recognition.interimResults = true" in block
    assert "recognition.continuous = true" in block
    assert "Listening… · Stop" in block and '"Dictate"' in block
    for code in ("not-allowed", "no-speech", "network"):
        assert f'"{code}"' in block or f"{code}:" in block, code
    # It stops on submit and when the page is hidden, and never submits by itself.
    assert '"submit"' in block and "visibilitychange" in block
    assert "requestSubmit" not in block and ".submit()" not in block
    css = (ROOT / "app" / "static" / "css" / "dictation.css").read_text(encoding="utf-8")
    assert "Voice dictation" in css and ".dictate.is-listening" in css
