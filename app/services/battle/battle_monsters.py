"""Enemies of a battle: monsters and NPC stat blocks played by tokens of the board.

A battle OWNS one encounter (`battles.encounter_id`, created with its first monster): its
instances are the enemies with a stat block, each tied to exactly one enemy token
(`monster_instances.battle_token_id`, unique). This module is the only writer of that pair: it
creates, names and removes both together. An enemy without stat block is a plain token. All play
state (Hit Points, uses, defeat) stays on the instance (`services/monsters/monsters.py`). Nothing
commits here: the route does.
"""

import re
from dataclasses import dataclass, field, replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Battle,
    BattleToken,
    Encounter,
    Monster,
    MonsterInstance,
    Npc,
    NpcRole,
    StatBlock,
)
from app.services.battle import movement
from app.services.battle.battles import (
    ENEMY_COLOR_BY_KEY,
    ENEMY_COLORS,
    ENEMY_MARKS,
    ENEMY_SIZES,
    LABEL_LENGTH,
    MAX_ENEMIES_PER_COLOR,
    BattleError,
    TokenColor,
    enemy_token,
    player_mark,
    unique_label,
)
from app.services.monsters import monster_rules as rules
from app.services.monsters import monsters
from app.services.monsters.monsters import InstanceView

MAX_ENEMIES = MAX_ENEMIES_PER_COLOR * len(ENEMY_COLORS)
SEARCH_LIMIT = 12
SEARCH_MIN = 2
COPY_NUMBER_RE = re.compile(r" \d+$")


@dataclass(frozen=True)
class Creature:
    """What can be put on the map: a stat block, and the name it plays under (empty = printed)."""

    source: Monster | StatBlock
    name: str = ""

    @property
    def label(self) -> str:
        return self.name or self.source.name


@dataclass(frozen=True)
class Added:
    tokens: list[BattleToken]
    message: str


# --- The pair token / instance --------------------------------------------------------------


def battle_of(db: Session, encounter: Encounter) -> Battle | None:
    return monsters.owning_battle(db, encounter.id)


def ensure_encounter(db: Session, battle: Battle) -> Encounter:
    """The encounter of the battle, created the first time under the battle's name."""
    if battle.encounter is None:
        battle.encounter = monsters.create_encounter(db, battle.name)
        db.flush()
    return battle.encounter


def instance_of(db: Session, token: BattleToken) -> MonsterInstance | None:
    return db.scalar(select(MonsterInstance).where(MonsterInstance.battle_token_id == token.id))


def instances_by_token(db: Session, battle: Battle) -> dict[int, MonsterInstance]:
    rows = db.scalars(
        select(MonsterInstance)
        .join(BattleToken, BattleToken.id == MonsterInstance.battle_token_id)
        .where(BattleToken.battle_id == battle.id)
    )
    return {row.battle_token_id: row for row in rows if row.battle_token_id is not None}


def size_of(printed: str) -> str:
    """Token size of a printed size: the first size word (`Medium or Small` -> medium)."""
    words = (word.lower() for word in re.findall(r"[A-Za-z]+", printed or ""))
    return next((word for word in words if word in ENEMY_SIZES), "medium")


def base_name(label: str) -> str:
    """`Goblin Warrior 3` -> `Goblin Warrior`."""
    return COPY_NUMBER_RE.sub("", label) or label


def _kind(instance: MonsterInstance) -> tuple[int | None, int | None]:
    return instance.monster_id, instance.stat_block_id


def _kind_name(token: BattleToken, instance: MonsterInstance | None) -> str:
    """What a token is, for the headings: the monster's name, else the DM's name for it."""
    if instance is not None and instance.monster is not None:
        return instance.monster.name
    return base_name(instance.label if instance is not None else token.label)


def _enemies(battle: Battle) -> list[BattleToken]:
    return [token for token in battle.tokens if token.character_id is None]


def _check_room(battle: Battle, count: int) -> None:
    if battle.ended_at is not None:
        raise BattleError("This battle is finished: resume it to add enemies.")
    if len(_enemies(battle)) + count > MAX_ENEMIES:
        raise BattleError(f"A battle holds {MAX_ENEMIES} enemies at most.")


def _check_count(count: int) -> None:
    if not 1 <= count <= MAX_ENEMIES_PER_COLOR:
        raise BattleError(f"Add from 1 to {MAX_ENEMIES_PER_COLOR} at a time.")


def enemy_type(
    battle: Battle, kin: list[BattleToken], color_key: str = ""
) -> tuple[TokenColor, bool]:
    """The type (colour + letter) of new enemies, and whether other kinds already wear it.

    `kin` = the tokens of the same kind already there: same kind, same type. A new kind takes the
    first free type, then the one with the fewest tokens. `color_key` = the type the DM forces."""
    by_mark: dict[str, list[BattleToken]] = {}
    for token in _enemies(battle):
        by_mark.setdefault(player_mark(token), []).append(token)
    if color_key:
        if color_key not in ENEMY_COLOR_BY_KEY:
            raise BattleError("Unknown enemy type.")
        found = ENEMY_COLOR_BY_KEY[color_key]
    elif kin:
        color = kin[0].color  # an old battle may hold a colour the palette no longer has
        found = TokenColor("", "", color, ENEMY_MARKS.get(color.lower(), ""))
    else:
        found = min(ENEMY_COLORS, key=lambda color: len(by_mark.get(color.mark, [])))
    return found, any(token not in kin for token in by_mark.get(found.mark, []))


def tokens_for_instances(
    db: Session,
    battle: Battle,
    instances: list[MonsterInstance],
    *,
    color_key: str = "",
    hidden: bool = False,
) -> list[BattleToken]:
    """One enemy token, off the map, for each new instance of the battle's encounter."""
    _check_room(battle, len(instances))
    links = instances_by_token(db, battle)
    taken = {token.label.casefold() for token in battle.tokens}
    tokens: list[BattleToken] = []
    for instance in instances:
        kin = [
            token
            for token in _enemies(battle)
            if token.id in links and _kind(links[token.id]) == _kind(instance)
        ]
        color, _ = enemy_type(battle, kin, color_key)
        size = size_of(monsters.source_of(instance).size)
        token = enemy_token(battle, color.color, instance.label, taken, size, hidden=hidden)
        instance.battle_token = token
        db.flush()
        links[token.id] = instance
        tokens.append(token)
    return tokens


def _message(db: Session, battle: Battle, tokens: list[BattleToken], name: str) -> str:
    mark = player_mark(tokens[0])
    text = f"Added {len(tokens)} × {name} as type {mark}."
    links = instances_by_token(db, battle)
    others = {
        _kind_name(token, links.get(token.id)): None
        for token in _enemies(battle)
        if token not in tokens and player_mark(token) == mark
    }
    others.pop(_kind_name(tokens[0], links.get(tokens[0].id)), None)
    text = f"{text[:-1]}, shared with {', '.join(others)}." if others else text
    return _said_hidden(text, tokens[0].hidden)


def _said_hidden(text: str, hidden: bool) -> str:
    return f"{text[:-1]} (hidden)." if hidden else text


def _add(
    db: Session,
    battle: Battle,
    creature: Creature,
    count: int,
    color_key: str = "",
    *,
    hidden: bool = False,
) -> list[BattleToken]:
    _check_room(battle, count)
    encounter = ensure_encounter(db, battle)
    tokens: list[BattleToken] = []
    while count > 0:
        batch = min(count, monsters.MAX_COPIES)
        added = monsters.add_monsters(db, encounter, creature.source, batch, creature.name)
        tokens += tokens_for_instances(db, battle, added, color_key=color_key, hidden=hidden)
        count -= batch
    return tokens


def add_monsters(
    db: Session,
    battle: Battle,
    creature: Creature,
    count: int,
    *,
    color_key: str = "",
    hidden: bool = False,
) -> Added:
    _check_count(count)
    tokens = _add(db, battle, creature, count, color_key, hidden=hidden)
    return Added(tokens, _message(db, battle, tokens, creature.label))


def add_plain(
    db: Session,
    battle: Battle,
    count: int,
    *,
    color_key: str = "",
    name: str = "",
    hidden: bool = False,
) -> Added:
    """Quick tokens without a stat block. Without a name they take their type's colour name."""
    _check_count(count)
    _check_room(battle, count)
    base = " ".join(name.split())[: LABEL_LENGTH - 3].strip()
    links = instances_by_token(db, battle)
    kin = [
        token
        for token in _enemies(battle)
        if base and token.id not in links and base_name(token.label).casefold() == base.casefold()
    ]
    color, _ = enemy_type(battle, kin, color_key)
    base = base or color.label
    taken = {token.label.casefold() for token in battle.tokens}
    tokens = []
    number = len(kin)
    for _ in range(count):
        label = base
        if count > 1 or label.casefold() in taken or kin:
            number += 1
            while f"{base} {number}".casefold() in taken:
                number += 1
            label = f"{base} {number}"
        tokens.append(enemy_token(battle, color.color, label, taken, hidden=hidden))
    db.flush()
    return Added(tokens, _message(db, battle, tokens, base))


def add_roster(db: Session, battle: Battle, encounter: Encounter, *, hidden: bool = False) -> Added:
    """Copy a prepared encounter into the battle, every creature at full Hit Points; the
    prepared one is left as it is."""
    groups: dict[tuple[object, str], list[MonsterInstance]] = {}
    for instance in encounter.instances:
        # A name given by the DM (or an NPC's) is kept; `Goblin Warrior 3` is numbered again.
        base = base_name(instance.label)
        groups.setdefault((_kind(instance), base), []).append(instance)
    if not groups:
        raise BattleError(f"{encounter.name} holds no monster.")
    _check_room(battle, len(encounter.instances))
    tokens: list[BattleToken] = []
    for (_, base), instances in groups.items():
        first = instances[0]
        source = first.monster or first.stat_block
        if source is None:
            continue
        name = "" if base == source.name else base
        tokens += _add(db, battle, Creature(source, name), len(instances), hidden=hidden)
        in_lair = any(instance.in_lair for instance in instances)
        for token in tokens[-len(instances) :]:
            copy = instance_of(db, token)
            if copy is not None:
                copy.in_lair = in_lair
    text = f"Added {len(tokens)} enemies from {encounter.name}."
    return Added(tokens, _said_hidden(text, hidden))


def attach(db: Session, token: BattleToken, creature: Creature) -> MonsterInstance:
    """Give a stat block to a plain enemy token. It keeps the name the DM gave it; a token that
    only has its colour's name takes the creature's."""
    if token.character_id is not None or instance_of(db, token) is not None:
        raise BattleError("This token already has a stat block.")
    battle = token.battle
    unnamed = base_name(token.label) in {color.label for color in ENEMY_COLORS}
    name = creature.label if unnamed else token.label
    encounter = ensure_encounter(db, battle)
    instance = monsters.add_monsters(db, encounter, creature.source, 1, name)[0]
    if unnamed:
        taken = {other.label.casefold() for other in battle.tokens if other is not token}
        token.label = unique_label(instance.label[:LABEL_LENGTH], taken)
    instance.battle_token = token
    movement.set_size(db, token, size_of(monsters.source_of(instance).size))
    if token.defeated:
        monsters.set_defeated(instance, defeated=True)
    db.flush()
    return instance


def rename(db: Session, token: BattleToken, name: str) -> None:
    """The same name on the token and on its instance."""
    wanted = " ".join(name.split())[:LABEL_LENGTH]
    if not wanted:
        raise BattleError("Enter a name.")
    others = [other.label.casefold() for other in token.battle.tokens if other is not token]
    token.label = unique_label(wanted, set(others))
    instance = instance_of(db, token)
    if instance is not None:
        taken = {
            other.label.casefold()
            for other in instance.encounter.instances
            if other is not instance
        }
        instance.label = unique_label(token.label, taken, monsters.LABEL_LENGTH)
    db.flush()


def set_size(db: Session, token: BattleToken, size: str) -> None:
    if size not in ENEMY_SIZES:
        raise BattleError("Unknown size.")
    movement.set_size(db, token, size)


def set_hidden(token: BattleToken, hidden: bool) -> str:
    """Hide an enemy from the players, or reveal it. A hidden creature never blocks a move, so a
    character may stand on its square: the answer of the reveal says so, the DM sorts it out."""
    movement.remember_sides(token.battle)
    token.hidden = hidden
    if hidden:
        return f"{token.label} is hidden from players."
    text = f"{token.label} is revealed to players."
    squares = movement.footprint(token)
    sharing = [
        other.label
        for other in token.battle.tokens
        if other is not token and movement.footprint(other) & squares
    ]
    if sharing:
        text += f" It shares a square with {', '.join(sharing)}: move one of them."
    return text


def kill(db: Session, token: BattleToken) -> str:
    """Defeated and off the map, with its instance when it has one."""
    instance = instance_of(db, token)
    if instance is not None:
        return monsters.set_defeated(instance, defeated=True)
    movement.take_off_map(token)
    token.defeated = True
    return f"{token.label} is defeated."


def revive(db: Session, token: BattleToken) -> str:
    """Back in the fight, off the map; a creature at 0 Hit Points gets 1."""
    instance = instance_of(db, token)
    if instance is not None:
        instance.current_hp = max(instance.current_hp, min(1, instance.max_hp))
        return monsters.set_defeated(instance, defeated=False)
    token.defeated = False
    return f"{token.label} is back in the fight."


def remove(db: Session, token: BattleToken) -> None:
    """Delete an enemy token with its instance; a link to a prepared encounter is only cut."""
    instance = instance_of(db, token)
    battle = token.battle
    movement.remember_sides(battle)
    if instance is not None:
        if instance.encounter_id == battle.encounter_id:
            instance.encounter.instances.remove(instance)
        else:
            instance.battle_token = None
        db.flush()
    battle.tokens.remove(token)
    db.flush()


def remove_instance(db: Session, instance: MonsterInstance) -> None:
    """Delete an instance; its token goes with it when its battle owns the encounter."""
    token = instance.battle_token
    if token is not None and token.battle.encounter_id == instance.encounter_id:
        remove(db, token)
        return
    instance.encounter.instances.remove(instance)
    db.flush()


def reset(db: Session, battle: Battle) -> None:
    """« Reset the Map »: nobody on the map, nobody defeated, every linked creature at full Hit
    Points with every use back, free movement."""
    for instance in instances_by_token(db, battle).values():
        monsters.long_rest(instance)
    movement.reset_movement(db, battle)
    for token in battle.tokens:
        token.defeated = False
        movement.take_off_map(token)


# --- The picker -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Pick:
    """One creature of the picker. `field` / `key` = the form field that adds it."""

    field: str  # "monstre" | "pnj" | "role" | "bloc"
    key: str
    name: str
    kind: str = ""
    cr: str = ""
    size: str = ""
    hit_points: int = 0
    present: int = 0  # copies in this battle
    label: str = ""  # sent back as `nom`: one more of a creature with its own name


def _monster_pick(monster: Monster, present: int = 0) -> Pick:
    return Pick(
        "monstre",
        monster.key,
        monster.name,
        "",
        monster.cr,
        monster.size,
        monster.hit_points,
        present,
    )


def _app_picks(db: Session, q: str) -> list[tuple[int, Pick]]:
    """App stat blocks by name, and the NPCs and roles that have one, best match first."""
    folded = rules.fold(q)
    words = folded.split()

    def rank(name: str) -> int | None:
        text = rules.fold(name)
        if not all(word in text for word in words):
            return None
        return 0 if text == folded else 1 if text.startswith(folded) else 2

    found: list[tuple[int, Pick]] = []
    named: set[tuple[int, str]] = set()
    columns = (StatBlock.id, StatBlock.challenge, StatBlock.size, StatBlock.hit_points)
    for model, form_field, kind in ((Npc, "pnj", "NPC"), (NpcRole, "role", "Role")):
        rows = db.execute(
            select(model.key, model.name, *columns)
            .join(StatBlock, StatBlock.id == model.stat_block_id)
            .order_by(model.name, model.id)
        )
        for key, name, block_id, cr, size, hit_points in rows:
            position = rank(name)
            if position is not None:
                pick = Pick(form_field, key, name, kind, cr, size, hit_points or 1)
                found.append((position, pick))
                named.add((block_id, rules.fold(name)))
    for key, name, block_id, cr, size, hit_points in db.execute(
        select(StatBlock.key, StatBlock.name, *columns).order_by(StatBlock.name, StatBlock.id)
    ):
        position = rank(name)
        if position is not None and (block_id, rules.fold(name)) not in named:
            pick = Pick("bloc", key, name, "Stat Block", cr, size, hit_points or 1)
            found.append((position, pick))
    return sorted(found, key=lambda item: item[0])


def search(db: Session, q: str) -> list[Pick] | None:
    """The creatures of a few typed letters (None: too few letters). The Monster Manual comes
    before the campaign's own stat blocks at equal match."""
    q = " ".join((q or "").split())[:100]
    if len(q) < SEARCH_MIN:
        return None
    ranked = [(rank, _monster_pick(m)) for rank, m in monsters.quick_search(db, q, SEARCH_LIMIT)]
    ranked += _app_picks(db, q)
    ranked.sort(key=lambda item: item[0])  # stable: monsters first
    return [pick for _, pick in ranked[:SEARCH_LIMIT]]


def find_creature(
    db: Session, *, monstre: str = "", pnj: str = "", role: str = "", bloc: str = ""
) -> Creature | None:
    """The creature a picker form names: a monster (key or exact name), an NPC, a role or an app
    stat block (keys)."""
    if monstre.strip():
        monster = monsters.find_monster(db, monstre)
        return Creature(monster) if monster is not None else None
    for model, key in ((Npc, pnj), (NpcRole, role)):
        if key.strip():
            owner = db.scalar(select(model).where(model.key == key.strip()))
            block = db.get(StatBlock, owner.stat_block_id or 0) if owner is not None else None
            return Creature(block, owner.name) if owner is not None and block else None
    block = db.scalar(select(StatBlock).where(StatBlock.key == bloc.strip()))
    return Creature(block) if block is not None else None


# --- The board ------------------------------------------------------------------------------


@dataclass(frozen=True)
class RosterRow:
    token: BattleToken
    view: InstanceView | None = None


@dataclass(frozen=True)
class RosterGroup:
    mark: str
    names: str
    rows: list[RosterRow]


@dataclass(frozen=True)
class BoardView:
    """The DM's board around the map. The picker's lists are filled only when it is shown."""

    strip: list[BattleToken]
    party: list[BattleToken]
    groups: list[RosterGroup]
    view: InstanceView | None  # the stat block of the selected token
    recent: list[Pick] = field(default_factory=list)
    here: list[Pick] = field(default_factory=list)
    encounters: list[Encounter] = field(default_factory=list)
    has_monsters: bool = True
    types: tuple[TokenColor, ...] = ENEMY_COLORS
    sizes: tuple[str, ...] = ENEMY_SIZES


def _groups(battle: Battle, links: dict[int, MonsterInstance]) -> list[RosterGroup]:
    by_color: dict[str, list[BattleToken]] = {}
    for token in _enemies(battle):
        by_color.setdefault(token.color.lower(), []).append(token)
    groups = []
    for tokens in by_color.values():
        names = dict.fromkeys(_kind_name(token, links.get(token.id)) for token in tokens)
        rows = [
            RosterRow(
                token,
                monsters.instance_view(links[token.id]) if token.id in links else None,
            )
            for token in sorted(tokens, key=lambda token: token.number or 0)
        ]
        groups.append(RosterGroup(player_mark(tokens[0]), ", ".join(names), rows))
    return sorted(groups, key=lambda group: group.mark)


def _present(battle: Battle, links: dict[int, MonsterInstance]) -> list[Pick]:
    """The kinds of creatures of this battle, for « one more »."""
    counts: dict[tuple[object, str], list[MonsterInstance]] = {}
    for token in _enemies(battle):
        instance = links.get(token.id)
        if instance is not None:
            name = "" if instance.monster is not None else base_name(instance.label)
            counts.setdefault((_kind(instance), name), []).append(instance)
    picks = []
    for (_, name), instances in counts.items():
        first = instances[0]
        if first.monster is not None:
            picks.append(_monster_pick(first.monster, len(instances)))
        elif first.stat_block is not None:
            key = first.stat_block.key
            picks.append(Pick("bloc", key, name, present=len(instances), label=name))
    return picks


def board(db: Session, battle: Battle, selected: BattleToken | None) -> BoardView:
    links = instances_by_token(db, battle)
    instance = links.get(selected.id) if selected is not None else None
    view = BoardView(
        strip=[token for token in battle.tokens if not token.placed and not token.defeated],
        party=[token for token in battle.tokens if token.character_id is not None],
        groups=_groups(battle, links),
        view=monsters.instance_view(instance) if instance is not None else None,
    )
    if selected is not None or battle.ended_at is not None:
        return view
    here = _present(battle, links)
    known = {pick.key for pick in here if pick.field == "monstre"}
    return replace(
        view,
        here=here,
        recent=[
            _monster_pick(monster)
            for monster in monsters.recent_monsters(db)
            if monster.key not in known
        ],
        encounters=[row for row in monsters.prepared_encounters(db) if row.instances],
        has_monsters=db.scalar(select(Monster.id).limit(1)) is not None,
    )


def battles_with_encounter(db: Session) -> list[Battle]:
    """The battles that own an encounter, the latest first."""
    return list(
        db.scalars(
            select(Battle)
            .where(Battle.encounter_id.is_not(None))
            .order_by(Battle.started_at.desc(), Battle.id.desc())
        )
    )


def encounter_choices(db: Session) -> list[tuple[Encounter, str]]:
    """Where the Monster Manual pages can add a monster: the prepared encounters, then the
    running battles' own (their copies become tokens)."""
    choices = [(encounter, encounter.name) for encounter in monsters.prepared_encounters(db)]
    choices += [
        (battle.encounter, f"Battle: {battle.name}")
        for battle in battles_with_encounter(db)
        if battle.encounter is not None and battle.ended_at is None
    ]
    return choices
