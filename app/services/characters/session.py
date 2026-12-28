"""View models of the player's Session mode (Rolls, Actions, Sheet) and Profile pages.

Players roll physical dice: these views only say what to roll and what to add, and the play state
records what they spend. Built from a `Dossier` (app/services/characters/dossiers.py) and the play
rules.
"""

import re
from dataclasses import dataclass, field, replace

from markupsafe import Markup

from app.models import Character
from app.services import dice
from app.services.characters import heroics
from app.services.characters import play as play_rules
from app.services.characters import spells as spell_rules
from app.services.characters.dossiers import ActionView, Dossier
from app.services.characters.rolls import SKILLS, Roll, RollSheet
from app.services.units import metric
from app.worldanvil.bbcode import RenderContext, render_bbcode

MINUS = "−"
ECONOMY: tuple[tuple[str, str], ...] = (
    ("action", "Action"),
    ("bonus", "Bonus Action"),
    ("reaction", "Reaction"),
    ("free", "Features"),
)
GROUPS: tuple[tuple[str, str], ...] = (
    ("attack", "Attacks"),
    ("spell", "Spells"),
    ("other", "Other"),
    ("feature", "Features"),
)
# Classes whose turn is mostly spells: their Actions page lists Spells before Attacks.
SPELL_FIRST_CLASSES = ("wizard", "sorcerer", "warlock", "cleric", "druid", "bard")
STRIP_GROUPS: tuple[tuple[str, str], ...] = (
    ("feature", "Limited-Use Features"),
    ("item", "Items"),
)
CHARGE_COST_RE = re.compile(r"^\s*(\d{1,2})\s+charges?\b", re.I)
IDENTITY_SECTIONS = ("Appearance", "Personality", "Themes", "Allies & Organizations")
# A fact is one sentence: it stops at the first full stop followed by a new sentence, another
# bold label or the end. Rules text written on the same line stays rules text (full width).
FACT_RE = re.compile(
    r"\[b\](Casting Time|Components|Duration):\[/b\]\s*(.+?)\.(?=\s+[A-Z\[]|\s*\n|\s*$)"
)
INLINE_HIGHER_RE = re.compile(
    r"(?<=\S)[ \t]+(?=\[b\](?:Using a Higher-Level Spell Slot|Cantrip Upgrade):?\[/b\])", re.I
)
HIGHER_RE = re.compile(
    r"^\[b\](Using a Higher-Level Spell Slot|Cantrip Upgrade):?\[/b\]:?\s*", re.I
)
NOTE_RE = re.compile(r"^\[i\](.*)\[/i\]$", re.S)
ITEM_CATEGORY_RE = re.compile(r"^(?:(?:homebrew|magic)\s+)?item\b", re.I)


def d20(modifier: str | int | None) -> str:
    """« d20 + 5 », « d20 - 1 » (with a real minus sign), « d20 + 0 »."""
    value = modifier if isinstance(modifier, int) else dice.parse_modifier(str(modifier or ""))
    value = value or 0
    return f"d20 {'+' if value >= 0 else MINUS} {abs(value)}"


def save_text(save: str | None) -> str | None:
    """« WIS 14 » -> « WIS, DC 14 »."""
    if not save:
        return None
    match = re.match(r"^\s*([A-Za-z]{3})\s+(\d{1,2})\s*$", save)
    return f"{match.group(1).upper()}, DC {match.group(2)}" if match else save


@dataclass(frozen=True)
class PoolChip:
    key: str
    label: str
    short: str
    left: int
    total: int
    pips: list[bool]
    large: bool
    is_slot: bool
    consumable: bool = False
    count_text: str = ""
    full: bool = False


@dataclass(frozen=True)
class CastChoice:
    value: str
    label: str
    button: str
    pool: PoolChip | None
    available: bool


@dataclass(frozen=True)
class ActionTile:
    id: int | str
    name: str
    category: str
    economy: str
    group: str
    level: int | None
    icon: str
    tone: str
    concentration: bool
    key_line: str
    cost: str
    available: bool
    reason: str | None
    to_hit: str | None
    damage: str | None
    save: str | None
    facts: list[tuple[str, str]]
    choices: list[CastChoice]
    resource: PoolChip | None
    at_will: bool
    rules_html: Markup
    higher_label: str | None
    higher_html: Markup
    note_html: Markup
    reference: object | None = None
    resource_cost: int = 1
    # a prepared spell without a dossier action is cast through its spell row
    cast_url: str | None = None
    # Concentration (`heroics.py`): this tile's spell is the one held; the OTHER spell held now
    # (casting this one asks to confirm dropping it)
    concentrating: bool = False
    drops: str = ""

    @property
    def default_choice(self) -> CastChoice | None:
        return next((choice for choice in self.choices if choice.available), None)


@dataclass(frozen=True)
class StripPower:
    """One way to spend a pool: an action linked to it and what it costs."""

    name: str
    economy: str
    cost: int
    available: bool

    @property
    def cost_label(self) -> str:
        return f"{self.cost} charge{'s' if self.cost != 1 else ''}"


@dataclass(frozen=True)
class StripEntry:
    """A limited-use feature or an item on the Actions page: tap to use, hold to read."""

    pool: PoolChip
    name: str
    kind: str
    recharge: str | None
    description: Markup
    powers: list[StripPower]
    cost: int

    @property
    def direct(self) -> bool:
        """A tap records one use; otherwise it opens the entry's sheet to choose."""
        return not self.pool.large and len(self.powers) <= 1

    @property
    def empty(self) -> bool:
        return self.pool.left < (self.cost if self.direct else 1)


@dataclass(frozen=True)
class TileSubgroup:
    key: str
    label: str
    tiles: list[ActionTile]

    @property
    def count_label(self) -> str:
        return f"{len(self.tiles)} spell{'s' if len(self.tiles) != 1 else ''}"


@dataclass(frozen=True)
class TileGroup:
    key: str
    label: str
    tiles: list[ActionTile]
    subgroups: list[TileSubgroup] = field(default_factory=list)


@dataclass(frozen=True)
class Vitals:
    character_id: int
    hp: int | None
    max_hp: int | None
    temp_hp: int
    hp_percent: int
    armor_class: str | None
    slots: list[PoolChip]
    has_pools: bool = False
    # Heroic Inspiration and Concentration (`heroics.py`)
    inspiration: bool = False
    concentration: str = ""
    concentration_dc: int | None = None
    human: bool = False

    @property
    def down(self) -> bool:
        return self.hp == 0

    @property
    def inspiration_rule(self) -> str:
        return heroics.INSPIRATION_RULE

    @property
    def resourceful_rule(self) -> str:
        return heroics.RESOURCEFUL_RULE if self.human else ""

    @property
    def concentration_rule(self) -> str:
        return heroics.CONCENTRATION_RULE

    @property
    def save_rule(self) -> str:
        return heroics.SAVE_RULE


@dataclass(frozen=True)
class RollEntry:
    name: str
    ability: str
    level: str
    level_label: str | None
    value: str
    kind: str


@dataclass(frozen=True)
class AbilityPanel:
    key: str
    name: str
    abbreviation: str
    score: str | None
    modifier: str
    value: str
    special: list[RollEntry]
    skills: list[RollEntry]
    passives: list[tuple[str, int]]


@dataclass(frozen=True)
class RollsView:
    initiative: str | None
    finder: list[RollEntry]
    proficiencies: list[RollEntry]
    abilities: list[AbilityPanel]
    proficiency_bonus: str | None


@dataclass(frozen=True)
class SessionView:
    character: Character
    dossier: Dossier
    vitals: Vitals
    tiles: list[ActionTile]
    groups: list[TileGroup]
    economy_counts: list[tuple[str, str, int]]
    strip: list[StripEntry]
    rolls: RollsView | None
    combat_cells: list[tuple[str, str]]
    sheet_sections: list[tuple[str, Markup]]
    identity_sections: list[tuple[str, Markup]]
    identity_rows: list[tuple[str, str]]
    items: list = field(default_factory=list)
    # a spellcaster: the Actions and Sheet pages link to the Spells page
    has_spells: bool = False

    @property
    def strip_groups(self) -> list[tuple[str, str, list[StripEntry]]]:
        """Non-empty groups of the Actions strip: limited-use features, then items."""
        groups = []
        for key, label in STRIP_GROUPS:
            entries = [entry for entry in self.strip if entry.kind == key]
            if entries:
                groups.append((key, label, entries))
        return groups


def _chip(pool: play_rules.PoolView) -> PoolChip:
    if pool.label.startswith("Pact"):
        short = "Pact"
    elif pool.label.startswith("Level "):
        short = "L" + pool.label.split(" ", 1)[1]
    else:
        short = pool.label
    return PoolChip(
        pool.key,
        pool.label,
        short,
        pool.left,
        pool.total,
        pool.pips,
        pool.large,
        pool.is_slot,
        pool.consumable,
        pool.count_text,
        pool.full,
    )


def vitals_of(dossier: Dossier) -> Vitals:
    play = dossier.play
    armor = next((stat.value for stat in dossier.combat_stats if stat.key == "armor_class"), None)
    return Vitals(
        dossier.character.id,
        play.hp if play else None,
        play.max_hp if play else None,
        play.temp_hp if play else 0,
        play.hp_percent if play else 0,
        armor,
        [_chip(pool) for pool in (play.slots if play else [])],
        bool(play and (play.slots or play.resources)),
        bool(play and play.heroic_inspiration),
        play.concentration if play else "",
        play.concentration_dc if play else None,
        heroics.is_human(dossier.character),
    )


def _split_text(
    text: str, context: RenderContext
) -> tuple[list[tuple[str, str]], Markup, str | None, Markup, Markup]:
    """Facts (Casting Time, Components, Duration), rules text, higher-level text, DM's note."""
    facts: list[tuple[str, str]] = []
    rules: list[str] = []
    higher_label: str | None = None
    higher: list[str] = []
    notes: list[str] = []
    for paragraph in re.split(r"\n\s*\n", INLINE_HIGHER_RE.sub("\n\n", text or "")):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        found = FACT_RE.findall(paragraph)
        if found and paragraph.startswith("[b]"):
            facts.extend((label, metric(value)) for label, value in found)
            rest = FACT_RE.sub("", paragraph).strip()
            if rest:
                rules.append(rest)
            continue
        higher_match = HIGHER_RE.match(paragraph)
        if higher_match:
            higher_label = (
                "Cantrip Upgrade"
                if "cantrip" in higher_match.group(1).lower()
                else "Using a Higher-Level Spell Slot"
            )
            higher.append(paragraph[higher_match.end() :])
            continue
        note = NOTE_RE.match(paragraph)
        if note and "[i]" not in note.group(1):
            notes.append(note.group(1))
            continue
        rules.append(paragraph)

    def html(parts: list[str]) -> Markup:
        return render_bbcode(metric("\n\n".join(parts)), context) if parts else Markup("")

    return facts, html(rules), higher_label, html(higher), html(notes)


def _icon(action: ActionView, level: int | None) -> tuple[str, str]:
    if action.family == "attack":
        return "sword", "crimson"
    if action.kind == "reaction":
        return "shield", "teal"
    if level == 0:
        return "spark", "gold"
    if level:
        return "star", "gold"
    if ITEM_CATEGORY_RE.match(action.category or ""):
        return "flask", "bronze"
    if action.kind == "free":
        return "sigil", "indigo"
    return "sigil", "indigo"


def _group(action: ActionView, level: int | None) -> str:
    if action.kind == "free" and level is None:
        return "feature"
    if action.family == "attack":
        return "attack"
    if action.family == "spell" or level is not None:
        return "spell"
    return "other"


def _planned_actions(
    dossier: Dossier, plan: spell_rules.TilePlan | None
) -> list[tuple[ActionView, str | None]]:
    """The dossier's actions as the spell state wants them (an unprepared spell is left out, a
    Spellbook ritual becomes « Ritual Only »), then the prepared spells the dossier has no action
    for, built from the rules database and cast through `/jeu/<cid>/grimoire/lancer/<row id>`."""
    character = dossier.character
    sources = {action.id: action for action in character.actions}
    sheet = play_rules.sheet_of(character) if plan is not None else None
    planned: list[tuple[ActionView, str | None]] = []
    for group in dossier.action_groups:
        for action in group.actions:
            if action.id is None:
                continue
            source = sources.get(action.id)
            if plan is not None and source is not None and sheet is not None:
                effective = spell_rules.effective_action(plan, source)
                if effective is None:
                    continue
                if effective is not source:
                    action = replace(
                        action,
                        category=effective.category,
                        spell=play_rules.spell_info(sheet, effective),
                    )
            planned.append((action, None))
    if plan is None or sheet is None:
        return planned
    stats = {stat.key: stat.value for stat in dossier.combat_stats}
    for row in plan.extra_rows:
        made = spell_rules.catalogue_action(
            row, plan.spells[row.spell_key], stats, ritual_only=plan.ritual_only(row)
        )
        view = ActionView(
            made.name,
            made.category,
            made.hit,
            None,
            made.save,
            metric(made.range) if made.range else None,
            None,
            made.concentration,
            Markup(""),
            "spell",
            f"spell-{row.id}",
            spell=play_rules.spell_info(sheet, made),
            kind=made.kind,
            text_source=made.text,
        )
        planned.append((view, f"/jeu/{character.id}/grimoire/lancer/{row.id}"))
    return planned


def build_tiles(
    dossier: Dossier, context: RenderContext, plan: spell_rules.TilePlan | None = None
) -> list[ActionTile]:
    play = dossier.play
    pools = {pool.key: _chip(pool) for pool in ((play.slots + play.resources) if play else [])}
    tiles = []
    for action, cast_url in _planned_actions(dossier, plan):
        level = play_rules.spell_level(action.category)
        spell = action.spell
        at_will = bool(spell and spell.at_will) or level == 0
        choices: list[CastChoice] = []
        if spell and not spell.at_will:
            for option in spell.options:
                if option.value == "ritual":
                    choices.append(
                        CastChoice("ritual", "As a Ritual", "Cast — As a Ritual", None, True)
                    )
                    continue
                pool = pools.get(option.value.split(":", 1)[1])
                if option.value.startswith("free:"):
                    label, button = "Free", "Cast — Free"
                else:
                    label, button = option.label, f"Cast {option.label}"
                choices.append(
                    CastChoice(option.value, label, button, pool, bool(pool and pool.left))
                )
        resource = pools.get(action.resource.key) if action.resource else None
        cost_match = CHARGE_COST_RE.match(action.uses or "")
        resource_cost = max(int(cost_match.group(1)), 1) if cost_match else 1
        to_hit = (
            d20(action.hit)
            if action.hit and dice.parse_modifier(action.hit) is not None
            else action.hit
        )
        damage = metric(action.damage) if action.damage else None
        save = save_text(action.save)
        reach = metric(action.range) if action.range else None
        facts, rules_html, higher_label, higher_html, note_html = _split_text(
            action.text_source, context
        )
        facts = ([("Range", reach)] if reach else []) + facts
        if action.uses:
            facts.append(("Uses", action.uses))

        available, reason = True, None
        if choices and not any(choice.available for choice in choices):
            available = False
            if any(choice.pool and choice.pool.short == "Pact" for choice in choices):
                reason = "No Pact Magic Slot left"
            else:
                reason = f"No Level {level} Spell Slot left" if level else "No Spell Slot left"
        elif resource is not None and resource.left < resource_cost:
            available, reason = (
                False,
                (
                    f"No {resource.label} left"
                    if not resource.left
                    else f"Not enough {resource.label} left"
                ),
            )

        if at_will:
            cost = "At Will"
        elif choices:
            slot = next(
                (choice.pool for choice in choices if choice.pool and choice.pool.is_slot), None
            )
            if slot is None:
                cost = (
                    "As a Ritual"
                    if any(choice.value == "ritual" for choice in choices)
                    else (action.uses or "")
                )
            elif slot.short == "Pact":
                cost = "Pact Slot"
            else:
                cost = f"Level {level} Slot" if level else "Spell Slot"
        elif resource is not None:
            cost = resource.count_text
        else:
            cost = action.uses or ""

        if to_hit and damage:
            key_line = f"{to_hit} · {damage}"
        elif save:
            key_line = f"Save {action.save}" + (f" · {reach}" if reach else "")
        elif damage:
            key_line = damage
        else:
            key_line = reach or ""
        icon, tone = _icon(action, level)
        tiles.append(
            ActionTile(
                id=action.id,
                name=action.name,
                category=action.category or "",
                economy=action.kind,
                group=_group(action, level),
                level=level,
                icon=icon,
                tone=tone,
                concentration=action.concentration,
                key_line=key_line,
                cost=cost,
                available=available,
                reason=reason,
                to_hit=to_hit,
                damage=damage,
                save=save,
                facts=facts,
                choices=choices,
                resource=resource,
                resource_cost=resource_cost,
                at_will=at_will or (not choices and resource is None),
                rules_html=rules_html,
                higher_label=higher_label,
                higher_html=higher_html,
                note_html=note_html,
                # the tile shows its own facts: the reference only adds rules text
                reference=action.definition
                if action.definition and action.definition.description
                else None,
                cast_url=cast_url,
                **_concentration_of(play, action),
            )
        )
    return tiles


def _concentration_of(play: play_rules.PlayView | None, action: ActionView) -> dict[str, object]:
    """`concentrating` / `drops` of a tile: the tile key stored by the cast decides, else the
    spell's name (a Concentration started by hand, or a tile whose id changed)."""
    if play is None or not play.concentration or not action.concentration:
        return {}
    if play.concentration_tile:
        held = play.concentration_tile == str(action.id)
    else:
        held = play.concentration == action.name
    return {"concentrating": True} if held else {"drops": play.concentration}


def spells_first(dossier: Dossier) -> bool:
    """Spellcasting classes read Spells before Attacks (class taken from the sheet)."""
    class_level = str((dossier.sheet or {}).get("class_level") or "").strip().casefold()
    return class_level.startswith(SPELL_FIRST_CLASSES)


def group_tiles(tiles: list[ActionTile], spell_first: bool = False) -> list[TileGroup]:
    groups = []
    order = sorted(GROUPS, key=lambda group: group[0] != "spell") if spell_first else GROUPS
    for key, label in order:
        members = [tile for tile in tiles if tile.group == key]
        subgroups: list[TileSubgroup] = []
        if key == "spell":
            members.sort(key=lambda tile: tile.level if tile.level is not None else 10)
            subgroups = spell_subgroups(members)
        if members:
            groups.append(TileGroup(key, label, members, subgroups))
    return groups


def is_ritual_only(tile: ActionTile) -> bool:
    return "ritual-only" in play_rules.slug(tile.category)


def spell_subgroups(tiles: list[ActionTile]) -> list[TileSubgroup]:
    """Cantrips, Level 1, Level 2…, then Rituals.

    Rituals holds the spells that can ONLY be cast as a Ritual (« Ritual Only »: in the spellbook,
    not prepared). A spell castable both ways stays under its level, where its category says
    « Ritual » and its sheet offers « As a Ritual ».
    """
    rituals = [tile for tile in tiles if is_ritual_only(tile)]
    castable = [tile for tile in tiles if not is_ritual_only(tile)]
    subgroups = []
    for level in sorted({tile.level for tile in castable if tile.level is not None}):
        label = "Cantrips" if level == 0 else f"Level {level}"
        members = [tile for tile in castable if tile.level == level]
        subgroups.append(TileSubgroup(f"level-{level}", label, members))
    other = [tile for tile in castable if tile.level is None]
    if other:
        subgroups.append(TileSubgroup("other", "Other Spells", other))
    if rituals:
        subgroups.append(TileSubgroup("rituals", "Rituals", rituals))
    return subgroups


def _entry(name: str, ability: str, roll: Roll, kind: str | None = None) -> RollEntry:
    level = roll.level if roll is not None else "none"
    label = roll.level_label if roll is not None and level != "none" else None
    return RollEntry(name, ability, level, label, d20(roll.modifier), kind or roll.kind)


def build_rolls(rolls: RollSheet | None, initiative: str | None) -> RollsView | None:
    if rolls is None:
        return None
    finder: list[RollEntry] = []
    panels = []
    for ability in rolls.abilities:
        save = _entry(ability.save.label, ability.abbreviation, ability.save)
        skills = [_entry(skill.label, ability.abbreviation, skill) for skill in ability.skills]
        listed = {skill.label for skill in ability.skills}
        # Skills the sheet does not list use the plain ability modifier (DM's rule).
        missing = [
            RollEntry(name, ability.abbreviation, "none", None, d20(ability.modifier), "check")
            for _, name, key in SKILLS
            if key == ability.key and name not in listed
        ]
        extras = [_entry(extra.label, ability.abbreviation, extra) for extra in ability.extras]
        finder.extend([save, *skills, *missing])
        panels.append(
            AbilityPanel(
                ability.key,
                ability.name,
                ability.abbreviation,
                ability.score,
                ability.modifier,
                d20(ability.modifier),
                [entry for entry in [save, *extras] if entry.level != "none"],
                [entry for entry in skills if entry.level != "none"],
                [(passive.label, passive.value) for passive in ability.passives],
            )
        )
    dex = next((panel for panel in panels if panel.key == "dex"), None)
    initiative_value = d20(initiative) if initiative else (dex.value if dex else None)
    if initiative_value:
        finder.append(RollEntry("Initiative", "DEX", "none", None, initiative_value, "initiative"))
    finder.sort(key=lambda entry: entry.name.lower())
    proficiencies = [entry for entry in finder if entry.level != "none"]
    return RollsView(initiative_value, finder, proficiencies, panels, rolls.proficiency_bonus)


def _power_cost(tile: ActionTile) -> int:
    return tile.resource_cost


def build_strip(
    dossier: Dossier, tiles: list[ActionTile], context: RenderContext
) -> list[StripEntry]:
    """Limited-use features and items shown under the Actions title.

    Spell Slots are in the vitals bar and free casts (« X without a Spell Slot ») on their spell
    tile: neither is listed here. A pool is an item when an action linked to it has an item
    category or when it bears the name of an inventory item; otherwise it is a feature.
    """
    play = dossier.play
    entries = []
    items = {play_rules.base_slug(item.name): item for item in dossier.items}
    for pool in play.resources if play else []:
        full_name = pool.name
        if play_rules.slug(full_name).endswith(play_rules.FREE_SUFFIXES):
            continue
        base = play_rules.base_slug(full_name)
        linked = [tile for tile in tiles if tile.resource and tile.resource.key == pool.key]
        own = next((tile for tile in linked if play_rules.base_slug(tile.name) == base), None)
        acting = [tile for tile in linked if not (tile is own and tile.economy == "free")]
        item = items.get(base)
        is_item = item is not None or any(ITEM_CATEGORY_RE.match(tile.category) for tile in linked)
        chip = _chip(pool)
        powers = [
            StripPower(
                play_rules.display_name(tile.name),
                dict(ECONOMY).get(tile.economy, ""),
                _power_cost(tile),
                pool.left >= _power_cost(tile),
            )
            for tile in acting
            if len(acting) > 1
        ]
        if item is not None and str(item.html).strip():
            description = item.html
        elif own is not None and str(own.rules_html).strip():
            description = own.rules_html
        elif len(linked) == 1 and str(linked[0].rules_html).strip():
            description = linked[0].rules_html
        else:
            hint = full_name.split("(", 1)[1].rsplit(")", 1)[0] if "(" in full_name else ""
            description = render_bbcode(metric(hint), context) if hint else Markup("")
        entries.append(
            StripEntry(
                pool=chip,
                name=chip.label,
                kind="item" if is_item else "feature",
                recharge=pool.recharge,
                description=description,
                powers=powers,
                cost=_power_cost(acting[0]) if len(acting) == 1 else 1,
            )
        )
    return entries


def build_session(
    dossier: Dossier,
    context: RenderContext,
    plan: spell_rules.TilePlan | None = None,
    *,
    has_spells: bool = False,
) -> SessionView:
    tiles = build_tiles(dossier, context, plan)
    stats = {stat.key: stat.value for stat in dossier.combat_stats}
    play = dossier.play
    cells: list[tuple[str, str]] = []
    for key, label in (("armor_class", "Armor Class"), ("speed", "Speed")):
        if stats.get(key):
            cells.append((label, stats[key]))
    if stats.get("initiative"):
        cells.append(("Initiative", d20(stats["initiative"])))
    if stats.get("spell_save_dc"):
        cells.append(("Spell Save DC", stats["spell_save_dc"]))
    if stats.get("spell_attack"):
        cells.append(("Spell Attack", d20(stats["spell_attack"])))
    if dossier.rolls and dossier.rolls.proficiency_bonus:
        cells.append(("Proficiency Bonus", dossier.rolls.proficiency_bonus))
    if play and play.hit_dice and play.hit_die:
        cells.append(("Hit Dice", f"{play.hit_dice_left} / {play.hit_dice} d{play.hit_die}"))
    if dossier.rolls:
        for ability in dossier.rolls.abilities:
            cells.extend((passive.label, str(passive.value)) for passive in ability.passives)
    senses = dossier.sheet.get("senses") if dossier.sheet else None
    if senses:
        cells.append(("Senses", str(senses)))
    sheet_sections = [
        (title, body) for title, body in dossier.sheet_sections if title not in IDENTITY_SECTIONS
    ]
    identity_sections = [
        (title, body) for title, body in dossier.sheet_sections if title in IDENTITY_SECTIONS
    ]
    identity_rows = [
        (str(row.get("label", "")), str(row.get("value", "")))
        for row in (dossier.sheet.get("identity") or [])
        if isinstance(row, dict)
    ]
    economy = [
        (key, label, sum(1 for tile in tiles if tile.economy == key)) for key, label in ECONOMY
    ]
    strip = build_strip(dossier, tiles, context)
    # The inventory shows what is left of a consumable (potions drunk, vials thrown).
    stock = {
        play_rules.base_slug(pool.name): pool.left
        for pool in (play.resources if play else [])
        if pool.consumable
    }
    items = sorted(
        (
            replace(item, quantity=stock[play_rules.base_slug(item.name)])
            if play_rules.base_slug(item.name) in stock
            else item
            for item in dossier.items
        ),
        key=lambda item: 0 if (item.category or "").lower() == "money" else 1,
    )
    return SessionView(
        character=dossier.character,
        dossier=dossier,
        vitals=vitals_of(dossier),
        tiles=tiles,
        groups=group_tiles(tiles, spells_first(dossier)),
        economy_counts=economy,
        strip=strip,
        rolls=build_rolls(dossier.rolls, stats.get("initiative")),
        combat_cells=cells,
        sheet_sections=sheet_sections,
        identity_sections=identity_sections,
        identity_rows=identity_rows,
        items=items,
        has_spells=has_spells,
    )
