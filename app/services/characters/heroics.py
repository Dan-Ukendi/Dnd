"""Heroic Inspiration and Concentration of a played character (play state, migration 0066).

Rules (PHB 2024, `source/rules/PHB-2024-extraction-complete.md`; see the characters guide):
- Heroic Inspiration: one token at most; spent right after a roll to reroll it, the new roll
  stands; a token received while one is held goes to a player character who has none (l.240,
  l.484, glossary l.13565). Human « Resourceful »: gained on finishing a Long Rest (l.6406).
- Concentration: ends when the caster ends it (no action), when another Concentration effect
  starts, on a failed Constitution Saving Throw after damage, when Incapacitated, or at death
  (l.13123, glossary l.13539); the DC is `min(30, max(10, floor(damage / 2)))` (l.12912).

The app rolls nothing: the player rolls a physical die and answers « Kept » or « Lost ». Services
never commit (the route does).
"""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleToken,
    Character,
    CharacterPlayState,
    MonsterInstance,
    User,
    utcnow,
)
from app.services.characters import play as play_rules

INSPIRATION_RULE = (
    "Right after you roll a die, spend it to reroll that die: the new roll stands. You can hold "
    "only one at a time."
)
RESOURCEFUL_RULE = "Human (Resourceful): you gain Heroic Inspiration when you finish a Long Rest."
CONCENTRATION_RULE = (
    "Ends when you cast another Concentration spell, fail the Constitution Saving Throw after "
    "taking damage, are Incapacitated or die. You can end it at any time, no action required."
)
SAVE_RULE = "DC 10 or half the damage taken, whichever is higher (at most DC 30)."
MAX_SPELL_NAME = 120
MAX_TILE_KEY = 40
UNDO_WINDOW = timedelta(minutes=15)


class HeroicError(ValueError):
    pass


def save_dc(damage: int) -> int:
    """DC of the Constitution Saving Throw to keep Concentration after `damage` (PHB l.12912)."""
    return min(30, max(10, damage // 2))


# --------------------------------------------------------------------------- Heroic Inspiration
def holds(character: Character) -> bool:
    return bool(character.play_state and character.play_state.heroic_inspiration)


def is_human(character: Character) -> bool:
    """The Human species (trait Resourceful): `sheet.species` starts with « Human »."""
    combat = (character.profile.combat if character.profile else None) or {}
    sheet = combat.get("sheet") if isinstance(combat, dict) else None
    species = str((sheet or {}).get("species") or "") if isinstance(sheet, dict) else ""
    return play_rules.slug(species).split("-", 1)[0] == "human"


def grant(character: Character) -> str:
    state = play_rules.state_of(character)
    if state.heroic_inspiration:
        raise HeroicError(f"{character.name} already has Heroic Inspiration.")
    state.heroic_inspiration = True
    state.inspiration_spent_at = None
    return f"{character.name} gains Heroic Inspiration."


def spend(character: Character) -> str:
    state = play_rules.state_of(character)
    if not state.heroic_inspiration:
        raise HeroicError("You do not have Heroic Inspiration.")
    state.heroic_inspiration = False
    state.inspiration_spent_at = utcnow()
    return "Heroic Inspiration spent: reroll the die, the new roll stands."


def undo_spend(character: Character) -> str:
    """Give back the token the player just spent (the toast's Undo), once."""
    state = play_rules.state_of(character)
    spent = state.inspiration_spent_at
    if state.heroic_inspiration or spent is None or utcnow() - spent > UNDO_WINDOW:
        raise HeroicError("Nothing to undo.")
    state.heroic_inspiration = True
    state.inspiration_spent_at = None
    return "Heroic Inspiration is back."


def take_away(character: Character) -> str:
    """The DM removes it (spent at the table, given by mistake)."""
    state = play_rules.state_of(character)
    if not state.heroic_inspiration:
        raise HeroicError(f"{character.name} has no Heroic Inspiration.")
    state.heroic_inspiration = False
    state.inspiration_spent_at = None
    return f"{character.name} no longer has Heroic Inspiration."


def candidates(db: Session, character: Character) -> list[Character]:
    """Other characters of active players who hold no Heroic Inspiration: those a token can go
    to when `character` already has one."""
    rows = db.scalars(
        select(Character)
        .join(User, User.id == Character.player_id)
        .outerjoin(CharacterPlayState, CharacterPlayState.character_id == Character.id)
        .where(
            User.is_active.is_(True),
            Character.id != character.id,
            (CharacterPlayState.heroic_inspiration.is_(None))
            | (CharacterPlayState.heroic_inspiration.is_(False)),
        )
        .order_by(Character.name)
    )
    return list(rows)


# --------------------------------------------------------------------------------- Concentration
def start(character: Character, spell: str, tile: str = "") -> str:
    """Concentrate on `spell` (cast through a cast route or « Concentrate »); another
    Concentration spell ends first (PHB l.13123)."""
    name = " ".join((spell or "").split())[:MAX_SPELL_NAME]
    if not name:
        raise HeroicError("Name the spell you concentrate on.")
    state = play_rules.state_of(character)
    previous = state.concentration
    state.concentration = name
    state.concentration_tile = (tile or "")[:MAX_TILE_KEY]
    state.concentration_dc = None
    if previous and previous != name:
        return f"Concentration on {previous} ends. Concentrating on {name}."
    return f"Concentrating on {name}."


def end(character: Character, why: str = "") -> str:
    state = play_rules.state_of(character)
    previous = state.concentration
    if not previous:
        raise HeroicError("You are not concentrating on anything.")
    _clear(state)
    return f"Concentration on {previous} ends{f' ({why})' if why else ''}."


def _clear(state: CharacterPlayState) -> None:
    state.concentration = ""
    state.concentration_tile = ""
    state.concentration_dc = None


def after_damage(character: Character, amount: int) -> str:
    """What damage does to Concentration: at 0 Hit Points it ends (Unconscious is Incapacitated);
    otherwise a Constitution Saving Throw is pending until the player answers."""
    state = character.play_state
    if state is None or not state.concentration or amount <= 0:
        return ""
    if state.current_hp == 0:
        return end(character, "0 Hit Points")
    state.concentration_dc = save_dc(amount)
    return (
        f"Concentration on {state.concentration}: "
        f"Constitution Saving Throw, DC {state.concentration_dc}."
    )


def answer_save(character: Character, *, kept: bool) -> str:
    state = play_rules.state_of(character)
    if not state.concentration:
        raise HeroicError("You are not concentrating on anything.")
    if kept:
        state.concentration_dc = None
        return f"Concentration on {state.concentration} kept."
    return end(character, "failed save")


def on_long_rest(character: Character) -> str:
    """A Long Rest ends Concentration; a Human gains Heroic Inspiration (Resourceful)."""
    state = play_rules.state_of(character)
    parts = []
    if state.concentration:
        parts.append(f"Concentration on {state.concentration} ends.")
        _clear(state)
    if is_human(character) and not state.heroic_inspiration:
        state.heroic_inspiration = True
        state.inspiration_spent_at = None
        parts.append("Heroic Inspiration gained (Resourceful).")
    return " ".join(parts)


def concentrating_tokens(db: Session, battle: Battle) -> dict[int, str]:
    """Token id -> what it concentrates on, for the DM's board (characters and monsters). Never
    used for a player's page: a player sees no one's Concentration on the map."""
    found: dict[int, str] = {}
    rows = db.execute(
        select(BattleToken.id, CharacterPlayState.concentration)
        .join(CharacterPlayState, CharacterPlayState.character_id == BattleToken.character_id)
        .where(BattleToken.battle_id == battle.id, CharacterPlayState.concentration != "")
    )
    found.update({token_id: name for token_id, name in rows})
    rows = db.execute(
        select(BattleToken.id, MonsterInstance.concentration)
        .join(MonsterInstance, MonsterInstance.battle_token_id == BattleToken.id)
        .where(BattleToken.battle_id == battle.id, MonsterInstance.concentration != "")
    )
    found.update({token_id: name for token_id, name in rows})
    return found
