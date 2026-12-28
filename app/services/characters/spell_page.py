"""View model of the Spells page (player `/joueur/sorts`, DM `/mj/personnages/<id>/sorts`).

Facts come from `rules_spells` (the printed casting time with its Reaction trigger, range, the
printed components with the material, duration, school, Ritual, Concentration). The text: the
dossier action's own text wins as the « Effect » when there is one (the DM's wording, homebrew
included), and the rules text (SRD 5.2.1 or summary) then sits below it in a closed fold;
without dossier text the rules entry is the effect (official text with its « SRD 5.2.1 » mark,
else the « Summary », else facts only). `summary` columns are never read here.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from markupsafe import Markup
from sqlalchemy.orm import Session

from app.models import Character, CharacterAction, CharacterSpell, RulesSpell
from app.services.characters import rules_reference
from app.services.characters import session as session_view
from app.services.characters import spells as spell_rules
from app.services.rules import catalog
from app.services.units import metric
from app.worldanvil.bbcode import RenderContext


@dataclass(frozen=True)
class SpellEntry:
    key: str
    name: str
    level: int
    row_id: int | None = None
    school: str = ""
    ritual: bool = False
    concentration: bool = False
    prepared: bool = False
    always: bool = False
    in_spellbook: bool = False
    source: str = ""
    origin: str = ""
    facts: list[tuple[str, str]] = field(default_factory=list)
    effect_html: Markup = field(default_factory=Markup)
    higher_label: str | None = None
    higher_html: Markup = field(default_factory=Markup)
    note_html: Markup = field(default_factory=Markup)
    rules: rules_reference.RulesEntry | None = None
    resolved: bool = True
    can_prepare: bool = False
    can_unprepare: bool = False
    reason: str = ""

    @property
    def sheet_id(self) -> str:
        return f"sheet-spell-{self.key}"

    @property
    def level_label(self) -> str:
        if self.level == 0:
            return f"{self.school} Cantrip" if self.school else "Cantrip"
        return f"Level {self.level}" + (f" {self.school}" if self.school else "")


@dataclass(frozen=True)
class SpellGroup:
    key: str
    label: str
    entries: list[SpellEntry]

    @property
    def count_label(self) -> str:
        return f"{len(self.entries)} spell{'s' if len(self.entries) != 1 else ''}"


@dataclass(frozen=True)
class SpellsView:
    character: Character
    caster: spell_rules.Caster
    dm: bool
    ability: str
    save_dc: str
    attack: str
    prepared_count: int
    prepared_limit: int | None
    cantrips: list[SpellEntry]
    always: list[SpellEntry]
    prepared: list[SpellGroup]
    available: list[SpellGroup]
    available_title: str
    allowance: spell_rules.Allowance
    allowance_text: str
    rule_text: str
    notes: list[str]
    entries: list[SpellEntry]
    cantrip_limit: int | None = None

    @property
    def prepared_label(self) -> str:
        if self.prepared_limit is None:
            return f"Prepared {self.prepared_count}"
        return f"Prepared {self.prepared_count} / {self.prepared_limit}"

    @property
    def change_open(self) -> bool:
        return self.dm or self.allowance.open

    @property
    def base_url(self) -> str:
        return f"/jeu/{self.character.id}/grimoire"


def _facts(spell: RulesSpell | None, action: CharacterAction | None) -> list[tuple[str, str]]:
    if spell is None:
        facts = [("Range", metric(action.range))] if action is not None and action.range else []
        return facts
    facts = []
    data = spell.data or {}
    for label, value in (
        ("Casting Time", str(data.get("casting_time_printed") or spell.casting_time)),
        ("Range", metric(spell.range) if spell.range else ""),
        ("Components", metric(str(data.get("components_printed") or spell.components))),
        ("Duration", spell.duration),
    ):
        if value:
            facts.append((label, value))
    ability = spell_rules.save_ability(spell.save_or_attack or "")
    attack = spell_rules.spell_attack_kind(spell.save_or_attack or "")
    if ability:
        facts.append(("Saving Throw", ability))
    elif attack:
        facts.append(("Attack", attack))
    return facts


def _allowance_text(allowance: spell_rules.Allowance) -> str:
    if not allowance.open:
        return ""
    if allowance.any:
        return "You can change any of your prepared spells now."
    if allowance.left:
        plural = "s" if allowance.left != 1 else ""
        return f"You can change {allowance.left} prepared spell{plural} now."
    return "No change left: you can still undo the changes you made."


def build_spells(
    db: Session, character: Character, context: RenderContext, *, dm: bool = False
) -> SpellsView | None:
    """None for a character with no spells and no spellcasting class (no Spells page)."""
    if spell_rules.ensure_spells(db, character):
        db.commit()
    if character.spell_state is None:
        return None
    caster = spell_rules.caster_of(db, character)
    rows = {row.spell_key: row for row in character.spells}
    pool = dict(spell_rules.pool(db, character, caster))
    names = [row.name for row in rows.values()]
    spells = catalog.spells_by_name(db, names)
    if not caster.uses_spellbook and caster.resolved and caster.casts:
        for spell in catalog.spells_for_class(db, caster.spell_list, caster.max_level, min_level=1):
            spells.setdefault(spell.key, spell)
    actions = spell_rules.spell_actions(character)
    allowance = spell_rules.allowance_of(character)
    prepared_now = spell_rules.prepared_keys(character)
    limit = caster.prepared_limit if caster.resolved else None
    baseline = set(character.spell_state.baseline or [])
    full = limit is not None and len(prepared_now) >= limit

    def entry(key: str, row: CharacterSpell | None) -> SpellEntry:
        spell = spells.get(key)
        action = actions.get(key, (None, None))[0]
        effect, higher_label, higher, note = Markup(""), None, Markup(""), Markup("")
        if action is not None and action.text:
            _facts_found, effect, higher_label, higher, note = session_view._split_text(
                action.text, context
            )
        level = row.level if row is not None else (spell.level if spell else 0)
        if spell is not None:
            ritual, concentration = spell.ritual, spell.concentration
        else:
            ritual = action is not None and "ritual" in (action.category or "").casefold()
            concentration = action is not None and action.concentration
        prepared = bool(row and row.prepared and not row.always_prepared)
        always = bool(row and row.always_prepared)
        reason = ""
        can_prepare = can_unprepare = False
        if level > 0 and not always:
            if prepared:
                can_unprepare = dm or allowance.open
            elif dm:
                can_prepare = True
            elif allowance.open and key in pool:
                if full:
                    reason = "Unprepare a spell first"
                elif not allowance.any and key not in baseline and allowance.left <= 0:
                    reason = "No change left"
                else:
                    can_prepare = True
        return SpellEntry(
            key=key,
            name=spell.name if spell else (row.name if row else key),
            level=level,
            row_id=row.id if row else None,
            school=spell.school if spell else "",
            ritual=ritual,
            concentration=concentration,
            prepared=prepared,
            always=always,
            in_spellbook=bool(row and row.in_spellbook),
            source=row.source if row else "",
            origin=row.origin if row else "",
            facts=_facts(spell, action),
            effect_html=effect,
            higher_label=higher_label,
            higher_html=higher,
            note_html=note,
            rules=rules_reference.entry_of(spell) if spell is not None else None,
            resolved=spell is not None,
            can_prepare=can_prepare,
            can_unprepare=can_unprepare,
            reason=reason,
        )

    entries: dict[str, SpellEntry] = {key: entry(key, row) for key, row in rows.items()}
    for key in pool:
        if key not in entries:
            entries[key] = entry(key, None)
    ordered = sorted(entries.values(), key=lambda item: (item.level, item.name.casefold()))
    cantrips = [item for item in ordered if item.level == 0]
    always = [item for item in ordered if item.level > 0 and item.always]
    prepared = [item for item in ordered if item.prepared]
    others = [
        item
        for item in ordered
        if item.level > 0
        and not item.always
        and not item.prepared
        and (item.key in pool or item.in_spellbook or dm)
    ]

    def by_level(items: list[SpellEntry], prefix: str) -> list[SpellGroup]:
        levels = sorted({item.level for item in items})
        return [
            SpellGroup(
                f"{prefix}-{level}",
                f"Level {level}",
                [item for item in items if item.level == level],
            )
            for level in levels
        ]

    stats: dict = {}
    combat = (character.profile.combat if character.profile else None) or {}
    if isinstance(combat, dict):
        stats = combat.get("stats") or {}
    attack = str(stats.get("spell_attack") or "").strip()
    notes = []
    if caster.multiclass:
        notes.append("Multiclass characters: only the first class is read here.")
    if not caster.resolved:
        notes.append("This class is not in the rules database: no preparation limit is checked.")
    if limit is not None and len(prepared_now) > limit:
        notes.append(
            f"More spells are prepared than your class allows ({len(prepared_now)} / {limit}): "
            "unprepare some when you can change your prepared spells."
        )
    if caster.uses_spellbook:
        title = "Spellbook"
    elif caster.resolved:
        title = f"{caster.spell_list} Spells"
    else:
        title = "Other Spells"
    return SpellsView(
        character=character,
        caster=caster,
        dm=dm,
        ability=caster.rules_class.spellcasting_ability if caster.rules_class else "",
        save_dc=str(stats.get("spell_save_dc") or "").strip(),
        attack=session_view.d20(attack) if attack else "",
        prepared_count=len(prepared_now),
        prepared_limit=limit,
        cantrips=cantrips,
        always=always,
        prepared=by_level(prepared, "prepared"),
        available=by_level(others, "available"),
        available_title=title,
        allowance=allowance,
        allowance_text=_allowance_text(allowance),
        rule_text=spell_rules.rule_text(caster),
        notes=notes,
        entries=ordered,
        cantrip_limit=caster.cantrip_limit if caster.resolved else None,
    )
