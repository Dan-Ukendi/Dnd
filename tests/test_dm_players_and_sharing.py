import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    BattleToken,
    Character,
    CharacterArticle,
    CharacterProfile,
    Invitation,
    Role,
    User,
)
from app.services.accounts import AccountError, create_invitation, delete_player, set_active
from app.services.battle.battles import create_battle, import_map
from tests.factories import login, make_article, make_character, make_user, post_form


def _png() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (320, 240), (70, 110, 60)).save(output, "PNG")
    return output.getvalue()


def _count(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


def test_delete_player_removes_the_account_and_everything_it_owns(db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    nick = make_user(db, "nick")
    keeper = make_user(db, "alice")
    shared = make_article(db, "La Taverne", template_type="landmark")
    doomed = make_character(db, "Nick le test", nick, None, [shared])
    doomed.profile = CharacterProfile(backstory="x", combat={}, aliases=[])
    make_character(db, "Alice", keeper)
    create_invitation(db, nick, 72)
    battle_map, _ = import_map(db, "Forêt", _png(), "foret-32x24.png")
    battle = create_battle(db, battle_map, "Combat 1", [("noir", "Troll")])
    db.commit()
    assert _count(db, BattleToken) == 3
    nick_id, doomed_id = nick.id, doomed.id

    set_active(db, nick, False)
    delete_player(db, nick)

    assert db.get(User, nick_id) is None
    assert db.get(Character, doomed_id) is None
    assert _count(db, CharacterArticle) == 0
    assert _count(db, CharacterProfile) == 0
    assert _count(db, Invitation) == 0
    labels = set(
        db.scalars(select(BattleToken.label).where(BattleToken.battle_id == battle.id)).all()
    )
    assert labels == {"Alice", "Troll"}
    assert db.get(User, keeper.id) is not None
    assert shared.removed_at is None


def test_delete_player_refuses_dm_and_active_accounts(db: Session) -> None:
    dm = make_user(db, "maitre", Role.DM)
    active = make_user(db, "alice")
    with pytest.raises(AccountError) as dm_error:
        delete_player(db, dm)
    assert dm_error.value.code == "not_a_player"
    with pytest.raises(AccountError) as active_error:
        delete_player(db, active)
    assert active_error.value.code == "still_active"
    assert _count(db, User) == 2


def test_dm_deletes_a_deactivated_player_from_the_players_page(
    client: TestClient, db: Session
) -> None:
    dm = make_user(db, "maitre", Role.DM)
    nick = make_user(db, "nick", active=False)
    alice = make_user(db, "alice")
    dm_id, nick_id, alice_id = dm.id, nick.id, alice.id
    login(client, "maitre")

    page = client.get("/mj/joueurs").text
    assert f'action="/mj/joueurs/{nick_id}/supprimer"' in page
    assert "data-confirm=" in page
    assert f'action="/mj/joueurs/{alice_id}/supprimer"' not in page

    refused = post_form(client, f"/mj/joueurs/{alice_id}/supprimer", {}, "/mj/joueurs")
    assert refused.status_code == 303
    assert post_form(client, f"/mj/joueurs/{dm_id}/supprimer", {}, "/mj/joueurs").status_code == 404
    db.expire_all()
    assert db.get(User, alice_id) is not None and db.get(User, dm_id) is not None

    done = post_form(client, f"/mj/joueurs/{nick_id}/supprimer", {}, "/mj/joueurs")
    assert done.status_code == 303
    db.expire_all()
    assert db.get(User, nick_id) is None
    after = client.get("/mj/joueurs").text
    assert "account and everything it owned are deleted" in after
    assert f"/mj/joueurs/{nick_id}/" not in after


def test_player_cannot_delete_accounts(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    make_user(db, "alice")
    nick_id = make_user(db, "nick", active=False).id
    login(client, "alice")
    response = post_form(client, f"/mj/joueurs/{nick_id}/supprimer", {}, "/connexion/mj")
    assert response.status_code == 404
    db.expire_all()
    assert db.get(User, nick_id) is not None


def test_character_page_groups_shared_articles_by_section(client: TestClient, db: Session) -> None:
    make_user(db, "maitre", Role.DM)
    alice = make_user(db, "alice")
    main = make_article(db, "Alice la voleuse")
    tavern = make_article(db, "La Taverne", template_type="landmark")
    guild = make_article(db, "La Guilde", template_type="organization")
    make_article(db, "Le Vieux Mythe", template_type="myth")
    make_article(db, "Bob le barde")
    character = make_character(db, "Alice", alice, main, [tavern, guild])
    login(client, "maitre")
    url = f"/mj/personnages/{character.id}"

    page = client.get(url).text
    assert "Articles Shared with" in page
    assert "2 extra articles shared" in page
    summary = page.split('id="shared-summary"')[1].split("</dl>")[0]
    assert summary.index("World") < summary.index("Organizations")
    assert "La Taverne" in summary and "La Guilde" in summary
    results = page.split('id="candidate-results"')[1].split("</section>")[0]
    assert results.count('class="share-group"') == 4
    assert "Alice la voleuse" not in results
    assert "1 shared" in results

    partial = client.get(
        url,
        params={"section": "lore"},
        headers={"HX-Request": "true", "HX-Target": "candidate-results"},
    ).text
    assert "Le Vieux Mythe" in partial and "La Taverne" not in partial
    assert "<html" not in partial

    only = (
        client.get(url, params={"partage": "1"})
        .text.split('id="candidate-results"')[1]
        .split("</section>")[0]
    )
    assert "La Taverne" in only and "La Guilde" in only and "Bob le barde" not in only

    found = (
        client.get(url, params={"q": "barde"})
        .text.split('id="candidate-results"')[1]
        .split("</section>")[0]
    )
    assert "Bob le barde" in found and "La Guilde" not in found


def test_sharing_toggle_returns_the_row_and_refreshes_the_summary(
    client: TestClient, db: Session
) -> None:
    make_user(db, "maitre", Role.DM)
    alice = make_user(db, "alice")
    tavern = make_article(db, "La Taverne", template_type="landmark")
    character = make_character(db, "Alice", alice, make_article(db, "Alice la voleuse"))
    login(client, "maitre")
    url = f"/mj/personnages/{character.id}"
    token = client.get(url).text.split('name="csrf_token" value="')[1].split('"')[0]

    response = client.post(
        f"{url}/articles",
        data={"article_id": tavern.wa_id, "shared": "1", "csrf_token": token},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "candidate--shared" in response.text and "Unshare" in response.text
    assert 'id="shared-summary" class="shared-summary" hx-swap-oob="true"' in response.text
    assert "1 extra article shared" in response.text

    response = client.post(
        f"{url}/articles",
        data={"article_id": tavern.wa_id, "shared": "0", "csrf_token": token},
        headers={"HX-Request": "true"},
    )
    assert "candidate--shared" not in response.text
    assert "No extra article is shared yet" in response.text
