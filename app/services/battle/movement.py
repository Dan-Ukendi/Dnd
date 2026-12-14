"""Movement on the battle board: speeds, ranges, rounds, the players' and the DM's moves.

Distances are stored and computed in feet, one square = `SQUARE_FT`; every shown distance is in
metres (`feet_label`). A distance is the length of the shortest route of side-by-side squares,
never diagonal (house rule), around the map's obstacles and the creatures that stop the mover
(`services/battle/battle_paths.py`). All of a turn's movement is the `trail` of the token.
`player_move` is the only place that decides whether a player may move; the DM is
never refused. No function here commits: the route does.
"""

import hashlib
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleToken,
    CharacterProfile,
    Monster,
    MonsterInstance,
    StatBlock,
    User,
)
from app.services.battle import battle_paths
from app.services.battle.battle_paths import Cell
from app.services.battle.battles import (
    ENEMY_SIZES,
    BattleError,
    footprint,
    player_sight,
    player_token,
    squares_of,
    token_mark,
    visible_tokens,
)
from app.services.battle.obstacles import marks_of, terrain_of
from app.services.battle.sight import Sight
from app.services.monsters.monster_rules import SPEED_MODES
from app.services.units import metric

SQUARE_FT = 5
MAX_DASHES = 2
MAX_SPEED_FT = 600
TRAIL_LIMIT = 30
SPEED_STEP_CHOICES = tuple(range(0, 125, 5))

SPEED_PART_RE = re.compile(
    rf"(?:\b({'|'.join(SPEED_MODES)})(?:\s+Speed)?\s+)?(?<!\d)(\d{{1,3}})\s*(?:ft\b|feet\b)", re.I
)
SOURCE_LABELS = {
    "override": "set by you",
    "sheet": "from the sheet",
    "monster": "from the stat block",
    "none": "not set",
}
PAUSED = "The DM has paused movement."
NO_SPEED = "Your Speed is not on your sheet: ask the DM."
ZERO_SPEED = "Your Speed is 0: you cannot move."
NO_MOVEMENT = "No movement left this round."


class MoveError(ValueError):
    """`code` in: stale, paused, no_speed, no_movement, too_far, unseen, occupied, blocked,
    no_route, outside, not_placed, nothing_to_undo, not_yours, dash_limit, dash_spent, bad_value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --- Speeds -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TokenSpeeds:
    """Speeds of one token, in feet. `walk` None = unknown (no range, no limit)."""

    walk: int | None
    modes: tuple[tuple[str, int], ...] = ()
    source: str = "none"  # "override" | "sheet" | "monster" | "none"

    def feet(self, mode: str = "") -> int | None:
        return dict(self.modes).get(mode, self.walk)

    @property
    def has_choice(self) -> bool:
        return bool(self.modes)


def parse_speed_line(text: str | None) -> tuple[int | None, tuple[tuple[str, int], ...]]:
    """`"30 ft., Fly 60 ft. (hover)"` -> (30, (("Fly", 60),)). The plain Speed is the first
    distance without a movement word before it; nothing readable -> (None, ())."""
    walk: int | None = None
    modes: dict[str, int] = {}
    for word, feet in SPEED_PART_RE.findall(text or ""):
        if word:
            modes.setdefault(word.capitalize(), int(feet))
        elif walk is None:
            walk = int(feet)
    return walk, tuple((name, modes[name]) for name in SPEED_MODES if name in modes)


def monster_speed_lines(db: Session, token_ids: Collection[int]) -> dict[int, str]:
    """Token id -> the printed Speed line of the creature it plays: a Monster Manual monster or an
    app stat block (0057). THE ONLY PLACE of this module that knows how a token is tied to one (at
    most one instance per token)."""
    if not token_ids:
        return {}
    rows = db.execute(
        select(
            MonsterInstance.battle_token_id,
            func.coalesce(Monster.data["speed"].astext, StatBlock.speed),
        )
        .outerjoin(Monster, Monster.id == MonsterInstance.monster_id)
        .outerjoin(StatBlock, StatBlock.id == MonsterInstance.stat_block_id)
        .where(MonsterInstance.battle_token_id.in_(token_ids))
    )
    return {token_id: line or "" for token_id, line in rows if token_id is not None}


def _sheet_speed_lines(db: Session, character_ids: Collection[int]) -> dict[int, str]:
    if not character_ids:
        return {}
    rows = db.execute(
        select(
            CharacterProfile.character_id, CharacterProfile.combat["stats"]["speed"].astext
        ).where(CharacterProfile.character_id.in_(character_ids))
    )  # a sheet without Speed gives NULL
    return {character_id: line or "" for character_id, line in rows}


def _speeds(db: Session, tokens: Collection[BattleToken]) -> dict[int, TokenSpeeds]:
    sheets = _sheet_speed_lines(
        db, {token.character_id for token in tokens if token.character_id is not None}
    )
    monsters = monster_speed_lines(db, {token.id for token in tokens if token.character_id is None})
    found: dict[int, TokenSpeeds] = {}
    for token in tokens:
        if token.character_id is not None:
            line, source = sheets.get(token.character_id), "sheet"
        else:
            line, source = monsters.get(token.id), "monster"
        walk, modes = parse_speed_line(line)
        if walk is None and not modes:
            source = "none"
        if token.speed_override is not None:
            walk, source = token.speed_override, "override"
            modes = tuple((name, token.speed_override) for name, _ in modes)
        found[token.id] = TokenSpeeds(walk, modes, source)
    return found


def battle_speeds(db: Session, battle: Battle) -> dict[int, TokenSpeeds]:
    """Speeds of every token of the battle (two queries at most)."""
    return _speeds(db, battle.tokens)


def token_speeds(db: Session, token: BattleToken) -> TokenSpeeds:
    """Speeds of one token, by the same rule as `battle_speeds`."""
    return _speeds(db, [token])[token.id]


# --- Geometry -----------------------------------------------------------------------------------


def clamp_anchor(battle: Battle, token: BattleToken, col: int, row: int) -> tuple[int, int]:
    """Pull the anchor back so that the whole token stays on the map."""
    side = squares_of(token.size)
    return max(min(col, battle.cols - side), 0), max(min(row, battle.rows - side), 0)


def straight_squares(col: int, row: int, to_col: int, to_row: int) -> int:
    """Squares counted side by side with nothing in the way: the DM's count without a route."""
    return abs(to_col - col) + abs(to_row - row)


def crosses(mover: BattleToken, other: BattleToken) -> str:
    """What the space of `other` is for `mover` (PHB 2024, « Moving around Other Creatures »):
    `free` (its own side, or a Tiny creature), `slow` (two sizes of difference: Difficult Terrain)
    or `held` (it stops the mover). The two sides are the characters and the others."""
    if (mover.character_id is None) == (other.character_id is None) or other.size == "tiny":
        return "free"
    ranks = [ENEMY_SIZES.index(token.size) for token in (mover, other)]
    return "slow" if abs(ranks[0] - ranks[1]) >= 2 else "held"


def routes_of(
    battle: Battle,
    token: BattleToken,
    others: Collection[BattleToken],
    *,
    seen: frozenset[Cell] | None = None,
    double: bool = False,
) -> battle_paths.Flood:
    """Every route of a token on the map; `seen` = only on these squares (a player's). `others` =
    the creatures that count; one that already shares the token's space does not."""
    terrain = terrain_of(battle.map)
    own = footprint(token)
    spaces: dict[str, set[Cell]] = {"free": set(), "slow": set(), "held": set()}
    for other in others:
        space = footprint(other)
        if other.id != token.id and not space & own:
            spaces[crosses(token, other)] |= space
    return battle_paths.flood(
        terrain if seen is None else terrain.closed_outside(seen),
        (token.col or 0, token.row or 0),
        squares_of(token.size),
        held=frozenset(spaces["held"]),
        slow=frozenset(spaces["slow"]),
        double=double,
    )


# A token only looks left or right. `battle_tokens.facing` keeps its old scale (0 = north,
# clockwise, 8 values): these two are written, the others are read by `side_of`.
FACINGS = {"right": 2, "left": 6}


def side_of(facing: int | None) -> str:
    """`left` or `right`: the side both boards show. Right when the value has no side."""
    return "left" if facing is not None and facing > 4 else "right"


def _gap(token: BattleToken, other: BattleToken) -> int:
    """Squares between two footprints, counted side by side; 0 = they touch or overlap."""
    reach, other_reach = squares_of(token.size), squares_of(other.size)
    col, row = token.col or 0, token.row or 0
    other_col, other_row = other.col or 0, other.row or 0
    across = max(other_col - (col + reach), col - (other_col + other_reach), 0)
    down = max(other_row - (row + reach), row - (other_row + other_reach), 0)
    return across + down


def _auto_side(token: BattleToken, foes: list[BattleToken]) -> str:
    """Toward the nearest of `foes` that is clearly left or right, else ""."""
    middle = 2 * (token.col or 0) + squares_of(token.size)
    for foe in sorted(foes, key=lambda other: (_gap(token, other), other.id)):
        foe_middle = 2 * (foe.col or 0) + squares_of(foe.size)
        if foe_middle != middle:
            return "left" if foe_middle < middle else "right"
    return ""


def sides_of(battle: Battle) -> dict[int, str]:
    """THE OWNER of the side each token looks to: token id -> left | right. The DM's board shows
    it; a player's page goes through `player_sides`.

    The DM's choice (`turned`) wins; else a character looks toward its nearest enemy and an enemy
    toward its nearest character; with nobody to look at, the last side shown (`facing`) stays.
    A HIDDEN token is never looked at: nothing a player receives may depend on it (it looks at the
    characters itself, which only the DM sees)."""
    standing = [token for token in battle.tokens if token.placed and not token.defeated]
    seen = [token for token in standing if not token.hidden]
    camps = {
        enemy: [token for token in seen if (token.character_id is None) == enemy]
        for enemy in (True, False)
    }
    sides = {token.id: side_of(token.facing) for token in battle.tokens}
    for token in standing:
        foes = camps[token.character_id is not None]
        sides[token.id] = token.turned or _auto_side(token, foes) or sides[token.id]
    return sides


def _last_heading(token: BattleToken, seen: Collection[Cell] | None) -> str:
    """The side of its last move across, "" when there is none. `seen`: a move that began on
    another square does not count."""
    to_col = token.col or 0
    for leg in reversed(token.trail):
        if leg["c"] != to_col and (seen is None or (leg["c"], leg["r"]) in seen):
            return "left" if to_col < leg["c"] else "right"
        to_col = leg["c"]
    return ""


def player_sides(viewer: BattleToken, tokens: list[BattleToken], sight: Sight) -> dict[int, str]:
    """THE OWNER of the side each token shows to ONE player: the rule of `sides_of` among `tokens`
    (his `visible_tokens`) alone. Neither the stored side nor a move that began in the dark is
    used: they could tell where somebody he does not see stands."""
    standing = [token for token in tokens if not token.defeated]
    return {
        token.id: token.turned
        or _auto_side(
            token,
            [foe for foe in standing if (foe.character_id is None) != (token.character_id is None)],
        )
        or _last_heading(token, None if token.id == viewer.id else sight.seen)
        or "right"
        for token in tokens
    }


def remember_sides(battle: Battle) -> None:
    """Keep the sides shown now as the last ones. Called BEFORE any change of who stands where
    (`_lock` does it): a token left without enemy keeps looking where it looked."""
    sides = sides_of(battle)
    for token in battle.tokens:
        if token.placed and side_of(token.facing) != sides[token.id]:
            token.facing = FACINGS[sides[token.id]]


def turn(db: Session, token: BattleToken, side: str) -> None:
    """The DM turns a token: `left`, `right`, or "" = back to automatic."""
    _lock(db, token.battle)
    token.turned = side


def feet_label(feet: int) -> str:
    return metric(f"{feet} ft.")


# --- State --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MoveState:
    """Where a token stands in its movement. Rounds: counted against the trail; free movement:
    one Speed per move, nothing spent."""

    counted: bool
    round_number: int
    paused: bool
    speed_ft: int | None
    budget_ft: int | None
    spent_ft: int
    left_ft: int | None
    over_ft: int
    dashes: int
    mode: str
    speeds: TokenSpeeds
    can_undo_dm: bool
    can_undo_player: bool
    can_cancel_dash: bool

    @property
    def left_squares(self) -> int | None:
        return None if self.left_ft is None else self.left_ft // SQUARE_FT

    @property
    def budget_squares(self) -> int | None:
        return None if self.budget_ft is None else self.budget_ft // SQUARE_FT

    @property
    def can_dash(self) -> bool:
        return self.counted and bool(self.speed_ft) and self.dashes < MAX_DASHES

    @property
    def dash_label(self) -> str:
        return f"Dash (+{feet_label(self.speed_ft or 0)})"

    @property
    def mode_choices(self) -> tuple[tuple[str, str], ...]:
        """(value, « Fly 18 m ») for the chooser; empty when there is only one speed."""
        if not self.speeds.has_choice:
            return ()
        walk = [] if self.speeds.walk is None else [("", f"Walk {feet_label(self.speeds.walk)}")]
        return (*walk, *((name, f"{name} {feet_label(feet)}") for name, feet in self.speeds.modes))

    @property
    def speed_choices(self) -> tuple[tuple[int, str], ...]:
        """(feet, « 9 m ») of the DM's Set Speed list."""
        return tuple((feet, feet_label(feet)) for feet in SPEED_STEP_CHOICES)

    @property
    def source_label(self) -> str:
        return SOURCE_LABELS[self.speeds.source]

    @property
    def speed_label(self) -> str:
        if self.speed_ft is None:
            return "Speed not set"
        name = f"{self.mode} Speed" if self.mode else "Speed"
        return f"{name} {feet_label(self.speed_ft)}"

    @property
    def readout(self) -> str:
        """The DM's one-line figure, tray and panel."""
        if not self.counted or self.budget_ft is None or self.left_ft is None:
            return self.speed_label
        budget = feet_label(self.budget_ft)
        if self.over_ft:
            return f"{feet_label(self.over_ft)} over ({feet_label(self.spent_ft)} of {budget})"
        return f"{feet_label(self.left_ft)} left of {budget}"

    @property
    def key(self) -> str:
        """Digest of everything the DM's movement controls show."""
        return _digest((self, self.can_undo_dm))


def _digest(value: object) -> str:
    """`value` holds plain values and frozen dataclasses of plain values only."""
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()[:16]


def spent_ft(token: BattleToken) -> int:
    """Feet spent this round. The trail of a token off the map does not count."""
    return sum(int(leg["ft"]) for leg in token.trail) if token.placed else 0


def move_state(battle: Battle, token: BattleToken, speeds: TokenSpeeds) -> MoveState:
    counted = battle.round_number >= 1
    mode = token.move_mode if token.move_mode in dict(speeds.modes) else ""
    speed = speeds.feet(mode)
    spent = spent_ft(token) if counted else 0
    budget = speed
    if speed is not None and counted:
        budget = speed * (1 + token.dashes)
    moved = token.placed and bool(token.trail)
    return MoveState(
        counted=counted,
        round_number=battle.round_number,
        paused=battle.moves_paused,
        speed_ft=speed,
        budget_ft=budget,
        spent_ft=spent,
        left_ft=None if budget is None else max(budget - spent, 0),
        over_ft=0 if budget is None else max(spent - budget, 0),
        dashes=token.dashes,
        mode=mode,
        speeds=speeds,
        can_undo_dm=moved,
        can_undo_player=moved and token.trail[-1]["by"] == "p",
        can_cancel_dash=counted
        and token.dashes > 0
        and speed is not None
        and spent <= speed * token.dashes,
    )


# --- Writes -------------------------------------------------------------------------------------


def _lock(db: Session, battle: Battle) -> None:
    """Serialise the writes of one battle: the second mover reads the first one's result."""
    fresh = {"populate_existing": True}
    db.scalars(
        select(Battle).where(Battle.id == battle.id).with_for_update().execution_options(**fresh)
    ).all()
    db.scalars(
        select(BattleToken)
        .where(BattleToken.battle_id == battle.id)
        .order_by(BattleToken.id)
        .with_for_update()
        .execution_options(**fresh)
    ).all()
    remember_sides(battle)


def clear_token(token: BattleToken) -> None:
    """Forget the round's movement (new round, token taken off the map)."""
    token.trail = []
    token.dashes = 0


def take_off_map(token: BattleToken) -> None:
    """The token is on no square any more; its movement is forgotten. Call it before the token is
    marked defeated: the others remember the side they had because of it."""
    remember_sides(token.battle)
    token.col = token.row = token.facing = None
    token.turned = ""
    clear_token(token)


def _add_leg(token: BattleToken, col: int, row: int, *, feet: int, by: str) -> None:
    legs: list[dict[str, Any]] = [
        *token.trail,
        {
            "c": token.col,
            "r": token.row,
            "f": token.facing,
            "t": token.turned,
            "ft": feet,
            "by": by,
        },
    ]
    while len(legs) > TRAIL_LIMIT:
        oldest, following, *rest = legs
        legs = [{**oldest, "ft": oldest["ft"] + following["ft"]}, *rest]
    token.trail = legs
    token.turned = ""  # its own move ends the DM's choice
    token.col, token.row = col, row


def _undo_leg(token: BattleToken) -> None:
    *legs, last = token.trail
    token.trail = legs
    # Clamped: the token may have been given a bigger size since that leg.
    token.col, token.row = clamp_anchor(token.battle, token, last["c"], last["r"])
    token.facing = last["f"]
    token.turned = last.get("t", "")


def _occupied(tokens: list[BattleToken], mover: BattleToken, squares: set[Cell]) -> bool:
    """Is one of the squares held by one of `tokens`, always those THE PLAYER SEES? One he does not
    see never blocks: a refusal would tell him it is there."""
    return any(footprint(other) & squares for other in tokens if other.id != mover.id)


def _own_token(db: Session, player: User) -> tuple[Battle, BattleToken]:
    """The player's token on the map of the running battle, locked."""
    token = player_token(db, player)
    if token is None:
        raise MoveError("not_placed")
    battle = token.battle
    _lock(db, battle)
    if token.defeated or not token.placed:
        raise MoveError("not_placed")
    return battle, token


def player_move(
    db: Session,
    player: User,
    *,
    col: int,
    row: int,
    vision: str,
    from_col: int,
    from_row: int,
    double: bool,
) -> BattleToken:
    """One leg of the player's own token, onto and through squares he sees. `vision` = the key of
    the sight his page shows. A square out of sight answers `unseen` before anything is said of
    it, and the route knows only the squares and creatures in sight: what the dark holds neither
    blocks nor lengthens a move."""
    battle, token = _own_token(db, player)
    sight = player_sight(battle, token)
    if sight is None:
        raise MoveError("not_placed")
    if sight.key != vision or (token.col, token.row) != (from_col, from_row):
        raise MoveError("stale")
    if battle.moves_paused:
        raise MoveError("paused")
    side = squares_of(token.size)
    target = (col, row)
    if not (0 <= col <= battle.cols - side and 0 <= row <= battle.rows - side) or (
        target == (token.col, token.row)
    ):
        raise MoveError("outside")
    state = move_state(battle, token, token_speeds(db, token))
    if state.left_ft is None:
        raise MoveError("no_speed")
    if state.left_ft == 0:
        raise MoveError("no_movement")
    squares = battle_paths.squares_at(target, side)
    if not squares <= sight.lit:
        raise MoveError("unseen")
    others = visible_tokens(battle, sight, token)
    if _occupied(others, token, squares):
        raise MoveError("occupied")
    routes = routes_of(battle, token, others, seen=sight.seen, double=double and state.counted)
    if target not in routes.open:
        raise MoveError("blocked")
    if target not in routes.costs:
        raise MoveError("no_route")
    cost = routes.costs[target] * SQUARE_FT
    if cost > state.left_ft:
        raise MoveError("too_far")
    _add_leg(token, *target, feet=cost if state.counted else 0, by="p")
    return token


def player_undo(db: Session, player: User) -> BattleToken:
    """Take back the player's last leg (never one of the DM's). Somebody he does not see on the
    square he goes back to stops nothing: the refusal would tell."""
    battle, token = _own_token(db, player)
    if battle.moves_paused:
        raise MoveError("paused")
    if not token.trail:
        raise MoveError("nothing_to_undo")
    last = token.trail[-1]
    if last["by"] != "p":
        raise MoveError("not_yours")
    back = battle_paths.squares_at((last["c"], last["r"]), squares_of(token.size))
    sight = player_sight(battle, token)
    if sight is not None and _occupied(visible_tokens(battle, sight, token), token, back):
        raise MoveError("occupied")
    _undo_leg(token)
    return token


def _dash(db: Session, battle: Battle, token: BattleToken, *, cancel: bool) -> None:
    state = move_state(battle, token, token_speeds(db, token))
    if not state.counted:
        raise MoveError("bad_value")
    if not state.speed_ft:
        raise MoveError("no_speed")
    if cancel:
        if not state.can_cancel_dash:
            raise MoveError("dash_spent")
        token.dashes -= 1
    elif token.dashes >= MAX_DASHES:
        raise MoveError("dash_limit")
    else:
        token.dashes += 1


def _set_mode(db: Session, token: BattleToken, mode: str) -> None:
    if mode and mode not in dict(token_speeds(db, token).modes):
        raise MoveError("bad_value")
    token.move_mode = mode


def player_dash(db: Session, player: User, *, cancel: bool = False) -> BattleToken:
    battle, token = _own_token(db, player)
    if battle.moves_paused:
        raise MoveError("paused")
    _dash(db, battle, token, cancel=cancel)
    return token


def player_set_mode(db: Session, player: User, mode: str) -> BattleToken:
    battle, token = _own_token(db, player)
    if battle.moves_paused:
        raise MoveError("paused")
    _set_mode(db, token, mode)
    return token


def _dm_squares(battle: Battle, token: BattleToken, col: int, row: int) -> int:
    """What a move of the DM costs: the route, or the straight count when there is none. Nobody the
    character does not see lengthens its route: the player reads what was spent."""
    others = list(battle.tokens)
    if token.character_id is not None:
        sight = player_sight(battle, token)
        others = visible_tokens(battle, sight, token) if sight is not None else []
    routes = routes_of(battle, token, others)
    straight = straight_squares(token.col or 0, token.row or 0, col, row)
    return routes.costs.get((col, row), straight)


def dm_move(db: Session, token: BattleToken, col: int, row: int, *, free: bool = False) -> None:
    """The DM's move: never refused for distance, obstacles or occupancy. In rounds it is counted
    unless `free`. A token that was off the map is placed, with a fresh trail."""
    battle = token.battle
    _lock(db, battle)
    if token.defeated:
        raise MoveError("not_placed")
    if not (0 <= col < battle.cols and 0 <= row < battle.rows):
        raise BattleError("cell outside the map")
    col, row = clamp_anchor(battle, token, col, row)
    if token.col is None or token.row is None:
        token.trail = []
        token.col, token.row = col, row
        return
    if (token.col, token.row) == (col, row):
        return
    counted = battle.round_number >= 1 and not free
    squares = _dm_squares(battle, token, col, row) if counted else 0
    _add_leg(token, col, row, feet=squares * SQUARE_FT, by="d")


def dm_undo(db: Session, token: BattleToken) -> None:
    """Take back the last leg, whoever made it."""
    _lock(db, token.battle)
    if not token.placed or not token.trail:
        raise MoveError("nothing_to_undo")
    _undo_leg(token)


def dm_give_back(db: Session, token: BattleToken) -> None:
    """The token has its whole movement again (its position is kept)."""
    _lock(db, token.battle)
    clear_token(token)


def dm_dash(db: Session, token: BattleToken, *, cancel: bool = False) -> None:
    _lock(db, token.battle)
    _dash(db, token.battle, token, cancel=cancel)


def dm_set_mode(db: Session, token: BattleToken, mode: str) -> None:
    _lock(db, token.battle)
    _set_mode(db, token, mode)


def dm_set_speed(db: Session, token: BattleToken, feet: int | None) -> None:
    """The DM's number wins over the sheet and the stat block; None goes back to them."""
    if feet is not None and (not 0 <= feet <= MAX_SPEED_FT or feet % SQUARE_FT):
        raise MoveError("bad_value")
    _lock(db, token.battle)
    token.speed_override = feet


def set_size(db: Session, token: BattleToken, size: str) -> None:
    """Another creature size; a token on the map stays whole on it."""
    _lock(db, token.battle)
    token.size = size
    if token.col is not None and token.row is not None:
        token.col, token.row = clamp_anchor(token.battle, token, token.col, token.row)


def set_sight(db: Session, battle: Battle, mode: str) -> None:
    """What the players see: `line` (of sight) or `all` the map."""
    _lock(db, battle)
    battle.sight = mode


def _set_round(db: Session, battle: Battle, number: int | None) -> None:
    """`None` = the next round. Every token gets its whole movement back."""
    _lock(db, battle)
    battle.round_number = battle.round_number + 1 if number is None else number
    for token in battle.tokens:
        clear_token(token)


def start_rounds(db: Session, battle: Battle) -> None:
    _set_round(db, battle, 1)


def next_round(db: Session, battle: Battle) -> None:
    _set_round(db, battle, None)


def end_rounds(db: Session, battle: Battle) -> None:
    _set_round(db, battle, 0)


def set_paused(db: Session, battle: Battle, paused: bool) -> None:
    _lock(db, battle)
    battle.moves_paused = paused


def reset_movement(db: Session, battle: Battle) -> None:
    """« Reset the Map »: free movement, nothing spent. Set Speed stays: it describes the
    creature."""
    _set_round(db, battle, 0)
    battle.moves_paused = False
    for token in battle.tokens:
        token.move_mode = ""


# --- Views --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PlayerMoveView:
    """What the player reads about the movement of their OWN token (nobody else's)."""

    can_move: bool
    reason: str
    summary: str
    round_label: str
    left_squares: int
    counted: bool
    can_dash: bool
    dash_label: str
    can_cancel_dash: bool
    can_undo: bool
    mode: str
    mode_choices: tuple[tuple[str, str], ...]

    @property
    def key(self) -> tuple[object, ...]:
        """Plain values for the poll digest."""
        return (
            self.can_move,
            self.reason,
            self.summary,
            self.round_label,
            self.left_squares,
            self.counted,
            self.can_dash,
            self.dash_label,
            self.can_cancel_dash,
            self.can_undo,
            self.mode,
            self.mode_choices,
        )


def _reason(state: MoveState) -> str:
    if state.paused:
        return PAUSED
    if state.speed_ft is None:
        return NO_SPEED
    if state.speed_ft == 0:
        return ZERO_SPEED
    return "" if state.left_squares else NO_MOVEMENT


def player_move_view(db: Session, battle: Battle, token: BattleToken) -> PlayerMoveView:
    state = move_state(battle, token, token_speeds(db, token))
    reason = _reason(state)
    if state.budget_ft is None or state.left_ft is None:
        summary = ""
    elif state.counted:
        left, budget = feet_label(state.left_ft), feet_label(state.budget_ft)
        summary = f"Movement: {left} left of {budget}"
    else:
        summary = f"Free movement: up to {feet_label(state.budget_ft)} per move"
    active = not state.paused
    return PlayerMoveView(
        can_move=token.placed and not reason,
        reason=reason,
        summary=summary,
        round_label=f"Round {state.round_number}" if state.counted else "",
        left_squares=0 if reason else state.left_squares or 0,
        counted=state.counted,
        can_dash=active and state.can_dash,
        dash_label=state.dash_label,
        can_cancel_dash=active and state.can_cancel_dash,
        can_undo=active and state.can_undo_player,
        mode=state.mode,
        mode_choices=state.mode_choices if active else (),
    )


@dataclass(frozen=True)
class DmTokenState:
    """One token of the DM board as the sync poll carries it."""

    id: int
    col: int | None
    row: int | None
    side: str  # `sides_of`
    turned: str  # the DM's choice, "" = automatic
    defeated: bool
    left_squares: int | None
    budget_squares: int | None
    counted: bool
    readout: str
    over: bool
    key: str  # digest of the movement controls (`MoveState.key`)
    mark: str
    label: str
    size: str
    icon: str  # URL of its picture, "" = plain disc
    icon_shape: str  # `models.ICON_SHAPES`, "" without picture
    hidden: bool

    @property
    def squares(self) -> int:
        return squares_of(self.size)


def dm_states(
    db: Session, battle: Battle, icons: Mapping[int, tuple[str, str]] | None = None
) -> list[DmTokenState]:
    """EVERY token of the battle, on the map or not. `icons` = token id -> URL and shape
    of its picture."""
    icons = icons or {}
    speeds = battle_speeds(db, battle)
    sides = sides_of(battle)
    found = []
    for token in battle.tokens:
        state = move_state(battle, token, speeds[token.id])
        icon, icon_shape = icons.get(token.id, ("", ""))
        found.append(
            DmTokenState(
                id=token.id,
                col=token.col,
                row=token.row,
                side=sides[token.id],
                turned=token.turned,
                defeated=token.defeated,
                left_squares=state.left_squares,
                budget_squares=state.budget_squares,
                counted=state.counted,
                readout=state.readout,
                over=state.over_ft > 0,
                key=state.key,
                mark=token_mark(token),
                label=token.label,
                size=token.size,
                icon=icon,
                icon_shape=icon_shape,
                hidden=token.hidden,
            )
        )
    return found


def dm_sync_key(battle: Battle, states: list[DmTokenState]) -> str:
    obstacles = marks_of(terrain_of(battle.map)).key
    return _digest(
        (battle.id, battle.round_number, battle.moves_paused, battle.sight, obstacles, states)
    )
