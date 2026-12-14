"""Guest characters: created from a sheet PDF for one game, removed with their account."""

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    BattleToken,
    Character,
    CharacterAction,
    CharacterProfile,
    Role,
    User,
)
from app.security import hash_password
from app.services.accounts import LOGIN_RE, set_active
from app.services.characters.charsheet import ParsedSheet, SheetError, parse_sheet
from app.services.characters.dossiers import normalize_action_kind
from app.services.characters.play import slug

MAX_SHEET_BYTES = 15 * 1024 * 1024
LOGIN_LENGTH = 40


class GuestError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def guest_login(db: Session, name: str) -> str:
    base = slug(name)[:LOGIN_LENGTH].strip("-")
    if len(base) < 3:
        base = f"invite-{base}".strip("-")
    taken = set(db.scalars(select(User.login).where(User.login.startswith(base))))
    login, number = base, 2
    while login in taken:
        login = f"{base}-{number}"
        number += 1
    if not LOGIN_RE.match(login):
        raise GuestError("invalid_name")
    return login


def _actions(sheet: ParsedSheet) -> list[CharacterAction]:
    return [
        CharacterAction(
            position=index,
            kind=normalize_action_kind(entry["kind"]),
            name=entry["name"],
            category=entry.get("category"),
            hit=entry.get("hit"),
            damage=entry.get("damage"),
            save=entry.get("save"),
            range=entry.get("range"),
            uses=(entry.get("uses") or "")[:100] or None,
            concentration=bool(entry.get("concentration")),
            text=(entry.get("text") or "")[:50_000],
        )
        for index, entry in enumerate(sheet.actions)
        if entry.get("name")
    ]


def create_guest(db: Session, display_name: str, data: bytes, filename: str = "") -> Character:
    if not data:
        raise GuestError("missing_file")
    if len(data) > MAX_SHEET_BYTES:
        raise GuestError("file_too_large")
    try:
        sheet = parse_sheet(data)
    except SheetError as exc:
        raise GuestError("invalid_pdf") from exc
    if sheet.is_empty:
        raise GuestError("empty_sheet")
    name = " ".join(display_name.split()) or sheet.name
    if not name or len(name) > 100:
        raise GuestError("invalid_name")
    user = User(display_name=name, login=guest_login(db, name), role=Role.PLAYER, is_active=True)
    initial = get_settings().player_initial_password.get_secret_value()
    if initial:
        user.password_hash = hash_password(initial)
        user.must_change_password = True
    character = Character(name=name, player=user, is_guest=True)
    character.profile = CharacterProfile(
        backstory="", combat=sheet.combat, aliases=[], source_file=filename[:255] or None
    )
    character.actions = _actions(sheet)
    db.add(character)
    db.commit()
    return character


def remove_guest(db: Session, character: Character) -> None:
    if not character.is_guest:
        raise GuestError("not_a_guest")
    db.execute(delete(BattleToken).where(BattleToken.character_id == character.id))
    set_active(db, character.player, False)
