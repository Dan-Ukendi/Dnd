"""Every table of the app, in one file. Contents, in file order (search « # --- »):

- Accounts: users, invitations.
- World Anvil articles: wa_articles, article_categories, world_categories, building_types,
  wa_images.
- Played characters: characters, their profile, play state, spell state and spells (0064),
  level ups (0065), events, relations, items, actions, journal entries and shared articles.
- World Anvil sync: sync_runs.
- Hosted media: media_assets, media_variants.
- Chronology: timeline_events, timeline_event_links, timeline_event_fiches, timeline_eras.
- Lore: artefacts, lore_types, lore_groups, lore_stories, lore_entries.
- Organisations, places and people: organisations, places, positions, stat_blocks, npcs, npc_roles,
  fiche_sections, npc_relations.
- Automatic links: link_aliases, link_exclusions.
- Battles: battle_maps, battles, battle_tokens.
- Shops: shops, shop_sections, shop_items, character_purchases.
- Monsters and encounters: monsters, encounters, monster_instances.
- Pictures of battle tokens: token_icons.
- Scene Images: scene_images, scene_showings, place_visuals, place_occupants, npc_visuals,
  character_visuals, scene_settings.
- People groups: person_groups, person_group_members.
- City Maps: place_maps, tier_map_images.
- Episodes: episodes, episode_scenes, episode_scene_people.
- Travel: travel_tables, journeys, journey_legs, journey_steps.
- Here and Now: campaign_present, party_footprints.

Conventions: text columns default to "" rather than NULL; an enumeration is a string with a named
check (`ck_<table>_<what>`) that a Python tuple mirrors; `visibility` holds `mj` (hidden, the
default) or `joueurs`. A number such as « 0056 » in a comment is the migration that added
the column. A change here needs a new file in `migrations/versions/`.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as text_sql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
        }
    )


# --- Accounts ------------------------------------------------------------------------------------


class Role(StrEnum):
    DM = "dm"
    PLAYER = "player"


class SyncStatus(StrEnum):
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"


class MediaRole(StrEnum):
    PORTRAIT = "portrait"
    MAP = "map"
    SHEET = "sheet"


SEARCH_VECTOR_SQL = (
    "setweight(to_tsvector('french'::regconfig, coalesce(title, '')), 'A') || "
    "setweight(to_tsvector('french'::regconfig, coalesce(content_text, '')), 'B')"
)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('dm', 'player')", name="ck_users_role"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100))
    login: Mapped[str] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(10))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    session_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    characters: Mapped[list["Character"]] = relationship(back_populates="player")

    @property
    def is_dm(self) -> bool:
        return self.role == Role.DM

    @property
    def has_password(self) -> bool:
        return self.password_hash is not None


class Invitation(Base):
    __tablename__ = "invitations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    user: Mapped[User] = relationship()


# --- World Anvil articles ------------------------------------------------------------------------


class WaArticle(Base):
    __tablename__ = "wa_articles"
    __table_args__ = (
        Index("ix_wa_articles_search_vector", "search_vector", postgresql_using="gin"),
        Index("ix_wa_articles_template_type", "template_type"),
    )

    wa_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    title: Mapped[str] = mapped_column(String(500))
    template_type: Mapped[str | None] = mapped_column(String(50))
    entity_class: Mapped[str | None] = mapped_column(String(50))
    state: Mapped[str | None] = mapped_column(String(20))
    is_draft: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_wip: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    url: Mapped[str | None] = mapped_column(String(1000), index=True)
    content: Mapped[str] = mapped_column(Text, default="", server_default="")
    content_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB)
    linked_ids: Mapped[list[str]] = mapped_column(
        ARRAY(String(36)), default=list, server_default="{}"
    )
    player_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    visibility_reason: Mapped[str | None] = mapped_column(String(200))
    wa_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed(SEARCH_VECTOR_SQL, persisted=True)
    )

    media: Mapped[list["MediaAsset"]] = relationship(
        lazy="selectin", order_by="MediaAsset.id", viewonly=True
    )
    world_category_row: Mapped["WorldCategory | None"] = relationship(
        lazy="selectin", viewonly=True
    )
    building_type_row: Mapped["BuildingType | None"] = relationship(lazy="selectin", viewonly=True)

    @property
    def world_category(self) -> str | None:
        row = self.world_category_row
        return row.category if row is not None else None

    @property
    def building_type(self) -> str | None:
        row = self.building_type_row
        return row.building_type if row is not None else None


PERSON_CATEGORIES = ("lore", "character", "encounter", "inconnu")


class ArticleCategory(Base):
    __tablename__ = "article_categories"
    __table_args__ = (
        CheckConstraint(
            "category IN ('lore', 'character', 'encounter', 'inconnu')",
            name="ck_article_categories_category",
        ),
    )

    wa_id: Mapped[str] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), primary_key=True
    )
    category: Mapped[str] = mapped_column(String(10))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


WORLD_CATEGORIES = ("pays", "ville", "batiment")


class WorldCategory(Base):
    __tablename__ = "world_categories"
    __table_args__ = (
        CheckConstraint(
            "category IS NULL OR category IN ('pays', 'ville', 'batiment')",
            name="ck_world_categories_category",
        ),
    )

    wa_id: Mapped[str] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), primary_key=True
    )
    category: Mapped[str | None] = mapped_column(String(10))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


BUILDING_TYPES = ("branch", "dwelling")


class BuildingType(Base):
    __tablename__ = "building_types"
    __table_args__ = (
        CheckConstraint(
            "building_type IN ('branch', 'dwelling')", name="ck_building_types_building_type"
        ),
    )

    wa_id: Mapped[str] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), primary_key=True
    )
    building_type: Mapped[str] = mapped_column(String(10))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class WaImage(Base):
    __tablename__ = "wa_images"

    wa_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    title: Mapped[str | None] = mapped_column(String(500))
    url: Mapped[str | None] = mapped_column(String(1000))
    player_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Played characters ---------------------------------------------------------------------------


class Character(Base):
    __tablename__ = "characters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    player_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    main_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )
    is_guest: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    player: Mapped[User] = relationship(back_populates="characters")
    main_article: Mapped[WaArticle | None] = relationship()
    extra_links: Mapped[list["CharacterArticle"]] = relationship(
        back_populates="character", cascade="all, delete-orphan"
    )
    profile: Mapped["CharacterProfile | None"] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )
    events: Mapped[list["CharacterEvent"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterEvent.position",
    )
    relations: Mapped[list["CharacterRelation"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterRelation.position",
    )
    items: Mapped[list["CharacterItem"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterItem.position",
    )
    purchases: Mapped[list["CharacterPurchase"]] = relationship(
        back_populates="character",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterPurchase.id",
    )
    actions: Mapped[list["CharacterAction"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterAction.position",
    )
    journal: Mapped[list["CharacterJournalEntry"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterJournalEntry.episode",
    )
    play_state: Mapped["CharacterPlayState | None"] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )
    spell_state: Mapped["CharacterSpellState | None"] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )
    spells: Mapped[list["CharacterSpell"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterSpell.name",
    )
    level_ups: Mapped[list["CharacterLevelUp"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterLevelUp.to_level",
    )
    media: Mapped[list["MediaAsset"]] = relationship(
        lazy="selectin", order_by="MediaAsset.id", viewonly=True
    )

    @property
    def portrait(self) -> "MediaAsset | None":
        return next((asset for asset in self.media if asset.role == "portrait"), None)


class CharacterProfile(Base):
    __tablename__ = "character_profiles"

    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )
    backstory: Mapped[str] = mapped_column(Text, default="", server_default="")
    combat: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    aliases: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    relations_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    events_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_file: Mapped[str | None] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class CharacterPlayState(Base):
    __tablename__ = "character_play_states"
    __table_args__ = (
        CheckConstraint(
            "current_hp IS NULL OR current_hp >= 0", name="ck_character_play_states_hp"
        ),
        CheckConstraint("temp_hp >= 0", name="ck_character_play_states_temp_hp"),
        CheckConstraint("hit_dice_used >= 0", name="ck_character_play_states_hit_dice"),
        CheckConstraint(
            "concentration_dc IS NULL OR concentration_dc BETWEEN 10 AND 30",
            name="ck_character_play_states_concentration_dc",
        ),
    )

    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )
    current_hp: Mapped[int | None] = mapped_column(Integer)
    temp_hp: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hit_dice_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    slots_used: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    resources_used: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    # 0066: the one Heroic Inspiration a character can hold; when it was spent (Undo gives it back)
    heroic_inspiration: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    inspiration_spent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 0066: the spell held with Concentration ('' = none), the Actions tile it came from, and a
    # Constitution Saving Throw still to answer after damage (NULL = none)
    concentration: Mapped[str] = mapped_column(String(120), default="", server_default="")
    concentration_tile: Mapped[str] = mapped_column(String(40), default="", server_default="")
    concentration_dc: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


SPELL_ORIGINS = ("dossier", "catalogue", "player", "dm", "level_up")
SPELL_ALLOWANCE_SOURCES = ("", "long_rest", "short_rest", "level_up", "dm")


class CharacterSpellState(Base):
    """App-owned preparation state of a spellcaster (imports never touch it).

    The row exists once the character's spells were seeded from the dossier. `allowance_*` is the
    open permission to change prepared spells: `allowance_any` (any number) or `allowance_count`
    new spells; `baseline` = prepared spell keys when it opened (unpreparing is free, a spell
    prepared that was not in the baseline uses one change)."""

    __tablename__ = "character_spell_states"
    __table_args__ = (
        CheckConstraint("allowance_count >= 0", name="ck_character_spell_states_count"),
        CheckConstraint(
            "allowance_source IN ('', 'long_rest', 'short_rest', 'level_up', 'dm')",
            name="ck_character_spell_states_source",
        ),
    )

    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )
    allowance_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    allowance_any: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    allowance_source: Mapped[str] = mapped_column(String(20), default="", server_default="")
    baseline: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    seeded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class CharacterSpell(Base):
    """A spell the character has: cantrip (level 0), Spellbook entry, prepared or Always Prepared.

    `spell_key` = `catalog.spell_lookup_key(name)` (no FK: a spell missing from the rules database
    still shows); `source` = what grants it (« Oathbreaker », « High Elf Lineage »...); `origin` =
    who added it (dossier seed, rules catalogue, player, DM, level up)."""

    __tablename__ = "character_spells"
    __table_args__ = (
        UniqueConstraint("character_id", "spell_key", name="uq_character_spells_spell"),
        CheckConstraint("level BETWEEN 0 AND 9", name="ck_character_spells_level"),
        CheckConstraint(
            "origin IN ('dossier', 'catalogue', 'player', 'dm', 'level_up')",
            name="ck_character_spells_origin",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    spell_key: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(120))
    level: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    prepared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    always_prepared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    in_spellbook: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    source: Mapped[str] = mapped_column(String(80), default="", server_default="")
    origin: Mapped[str] = mapped_column(String(20), default="dossier", server_default="dossier")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


LEVEL_UP_STATUSES = ("pending", "in_progress", "done")


class CharacterLevelUp(Base):
    """One level the DM granted (app-owned: imports never delete it).

    `choices` = the player's answers by step id; once `done`: `patch` = the operations written
    into the profile (replayed by `import_dossier` while the dossier file is below `to_level`),
    `before` = the profile `combat` and the actions just before the patch (undo), `spells` =
    what the level changed in the spells, play state and preparation permission (undo),
    `changes` = the lines the DM copies into the dossier file."""

    __tablename__ = "character_level_ups"
    __table_args__ = (
        UniqueConstraint("character_id", "to_level", name="uq_character_level_ups_level"),
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'done')", name="ck_character_level_ups_status"
        ),
        CheckConstraint("to_level BETWEEN 2 AND 20", name="ck_character_level_ups_level"),
        CheckConstraint("to_level = from_level + 1", name="ck_character_level_ups_step"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    class_name: Mapped[str] = mapped_column(String(60), default="", server_default="")
    from_level: Mapped[int] = mapped_column(Integer)
    to_level: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    choices: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    patch: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    before: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    spells: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    changes: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    completed_by: Mapped[str] = mapped_column(String(10), default="", server_default="")
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class CharacterEvent(Base):
    __tablename__ = "character_events"
    __table_args__ = (CheckConstraint("age IS NULL OR age >= 0", name="ck_character_events_age"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    session: Mapped[str | None] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    world_year: Mapped[int | None] = mapped_column(Integer)
    age: Mapped[int | None] = mapped_column(Integer)
    date_approximate: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    place_name: Mapped[str | None] = mapped_column(String(200))
    place_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )
    consequences: Mapped[str] = mapped_column(Text, default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")

    place_article: Mapped[WaArticle | None] = relationship()
    people: Mapped[list["CharacterEventPerson"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterEventPerson.position",
    )
    organizations: Mapped[list["CharacterEventOrganization"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CharacterEventOrganization.position",
    )


class CharacterEventPerson(Base):
    __tablename__ = "character_event_people"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("character_events.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str | None] = mapped_column(String(200))
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )

    article: Mapped[WaArticle | None] = relationship()


class CharacterEventOrganization(Base):
    __tablename__ = "character_event_organizations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("character_events.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )

    article: Mapped[WaArticle | None] = relationship()


class CharacterRelation(Base):
    __tablename__ = "character_relations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str | None] = mapped_column(String(100))
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    npc_id: Mapped[int | None] = mapped_column(
        ForeignKey("npcs.id", ondelete="SET NULL"), index=True
    )

    article: Mapped[WaArticle | None] = relationship()
    npc: Mapped["Npc | None"] = relationship()


class CharacterItem(Base):
    __tablename__ = "character_items"
    __table_args__ = (CheckConstraint("quantity >= 0", name="ck_character_items_quantity"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    category: Mapped[str | None] = mapped_column(String(60))
    equipped: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")

    article: Mapped[WaArticle | None] = relationship()


class CharacterAction(Base):
    __tablename__ = "character_actions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('action', 'bonus', 'reaction', 'free')", name="ck_character_actions_kind"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str | None] = mapped_column(String(100))
    hit: Mapped[str | None] = mapped_column(String(60))
    damage: Mapped[str | None] = mapped_column(String(200))
    save: Mapped[str | None] = mapped_column(String(60))
    range: Mapped[str | None] = mapped_column(String(100))
    uses: Mapped[str | None] = mapped_column(String(100))
    concentration: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    text: Mapped[str] = mapped_column(Text, default="", server_default="")


class CharacterJournalEntry(Base):
    __tablename__ = "character_journal_entries"
    __table_args__ = (
        UniqueConstraint("character_id", "episode", name="uq_character_journal_entries_episode"),
        CheckConstraint("episode > 0", name="ck_character_journal_entries_episode"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    episode: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    days: Mapped[str | None] = mapped_column(String(100))
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    lists: Mapped[dict[str, list[str]]] = mapped_column(JSONB, default=dict, server_default="{}")


class CharacterArticle(Base):
    __tablename__ = "character_articles"

    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )
    article_id: Mapped[str] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    character: Mapped[Character] = relationship(back_populates="extra_links")
    article: Mapped[WaArticle] = relationship()


# --- World Anvil sync ----------------------------------------------------------------------------


class SyncRun(Base):
    __tablename__ = "sync_runs"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'success', 'failed')", name="ck_sync_runs_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(10))
    full: Mapped[bool] = mapped_column(Boolean, default=False)
    trigger: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, default=0)
    unchanged_count: Mapped[int] = mapped_column(Integer, default=0)
    removed_count: Mapped[int] = mapped_column(Integer, default=0)
    events_created: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    events_updated: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    events_removed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)


# --- Hosted media --------------------------------------------------------------------------------


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        CheckConstraint("role IN ('portrait', 'map', 'sheet')", name="ck_media_assets_role"),
        UniqueConstraint("wa_article_id", "role", name="uq_media_assets_article_role"),
        UniqueConstraint("character_id", "role", name="uq_media_assets_character_role"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), index=True
    )
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(10))
    banner_section: Mapped[str | None] = mapped_column(String(30), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    original_filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    @property
    def version(self) -> str:
        return self.sha256[:12]


class MediaVariant(Base):
    __tablename__ = "media_variants"
    __table_args__ = (CheckConstraint("name IN ('full', 'thumb')", name="ck_media_variants_name"),)

    asset_id: Mapped[int] = mapped_column(
        ForeignKey("media_assets.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(10), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(100))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    gzip_data: Mapped[bytes | None] = mapped_column(LargeBinary)
    size: Mapped[int] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    etag: Mapped[str] = mapped_column(String(64))


# --- Chronology ----------------------------------------------------------------------------------


class TimelineEvent(Base):
    __tablename__ = "timeline_events"
    __table_args__ = (
        CheckConstraint(
            "end_year IS NULL OR end_year >= start_year", name="ck_timeline_events_years"
        ),
        CheckConstraint(
            "importance IN ('majeur', 'notable', 'mineur')", name="ck_timeline_events_importance"
        ),
        CheckConstraint("origin IN ('canon', 'ajout')", name="ck_timeline_events_origin"),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_timeline_events_visibility"),
        CheckConstraint("day IS NULL OR day IN ('J1', 'J2')", name="ck_timeline_events_day"),
        CheckConstraint("session IS NULL OR session >= 1", name="ck_timeline_events_session"),
        Index("ix_timeline_events_start_year_sort_order", "start_year", "sort_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    start_year: Mapped[int] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)
    place: Mapped[str | None] = mapped_column(String(300))
    importance: Mapped[str] = mapped_column(String(10))
    origin: Mapped[str] = mapped_column(String(10))
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    chronicle: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    session: Mapped[int | None] = mapped_column(Integer)
    day: Mapped[str | None] = mapped_column(String(2))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    wa_history_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    wa_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    modified_by_dm: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_range(self) -> bool:
        return self.end_year is not None and self.end_year != self.start_year


class TimelineEventLink(Base):
    __tablename__ = "timeline_event_links"
    __table_args__ = (
        CheckConstraint("source_id <> target_id", name="ck_timeline_event_links_distinct"),
        CheckConstraint("origin IN ('wa', 'mj')", name="ck_timeline_event_links_origin"),
    )

    source_id: Mapped[int] = mapped_column(
        ForeignKey("timeline_events.id", ondelete="CASCADE"), primary_key=True
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("timeline_events.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    origin: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class TimelineEventFiche(Base):
    __tablename__ = "timeline_event_fiches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("timeline_events.id", ondelete="CASCADE"), index=True
    )
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    article: Mapped[WaArticle | None] = relationship()


class TimelineEra(Base):
    __tablename__ = "timeline_eras"

    slug: Mapped[str] = mapped_column(String(30), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(100))
    subtitle: Mapped[str | None] = mapped_column(String(300))
    color: Mapped[str | None] = mapped_column(String(7))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


# --- Lore ----------------------------------------------------------------------------------------


class Artefact(Base):
    __tablename__ = "artefacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # NULL = an app-only artefact (0046), imported from source/lore by `import-lore`.
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), unique=True
    )
    key: Mapped[str | None] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(300), default="", server_default="")
    source_file: Mapped[str] = mapped_column(String(200), default="", server_default="")
    related: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    # App-only artefacts keep their sections here (`[{title, text, placement, gm_only}]`);
    # a World Anvil artefact uses `lore_entries` read live from its article.
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    tagline: Mapped[str] = mapped_column(String(300), default="", server_default="")
    object_type: Mapped[str] = mapped_column(String(300), default="", server_default="")
    other_names: Mapped[str] = mapped_column(String(500), default="", server_default="")
    rarity: Mapped[str] = mapped_column(String(300), default="", server_default="")
    attunement: Mapped[str] = mapped_column(String(300), default="", server_default="")
    properties: Mapped[str] = mapped_column(Text, default="", server_default="")
    bonuses: Mapped[str] = mapped_column(Text, default="", server_default="")
    charges: Mapped[str] = mapped_column(String(100), default="", server_default="")
    recharge: Mapped[str] = mapped_column(String(200), default="", server_default="")
    curse: Mapped[str] = mapped_column(Text, default="", server_default="")
    holder: Mapped[str] = mapped_column(String(200), default="", server_default="")
    location: Mapped[str] = mapped_column(String(300), default="", server_default="")
    status: Mapped[str] = mapped_column(String(200), default="", server_default="")
    gm_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )

    article: Mapped[WaArticle | None] = relationship()

    @property
    def title(self) -> str:
        if self.article is not None:
            return self.article.title
        return self.name


class LoreType(Base):
    __tablename__ = "lore_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(60), unique=True)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class LoreGroup(Base):
    __tablename__ = "lore_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(300), unique=True)
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


LORE_STORY_KINDS = ("legende", "ouvrage")


class LoreStory(Base):
    __tablename__ = "lore_stories"
    __table_args__ = (
        CheckConstraint("kind IN ('legende', 'ouvrage')", name="ck_lore_stories_kind"),
        CheckConstraint(
            "end_year IS NULL OR (start_year IS NOT NULL AND end_year >= start_year)",
            name="ck_lore_stories_years",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    intro_sections: Mapped[str] = mapped_column(Text, default="", server_default="")
    type_id: Mapped[int | None] = mapped_column(
        ForeignKey("lore_types.id", ondelete="SET NULL"), index=True
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("lore_groups.id", ondelete="SET NULL"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    start_year: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)
    era: Mapped[str | None] = mapped_column(String(30))
    approximate: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    artefact_id: Mapped[int | None] = mapped_column(
        ForeignKey("artefacts.id", ondelete="SET NULL"), index=True
    )
    legend_id: Mapped[int | None] = mapped_column(
        ForeignKey("lore_stories.id", ondelete="SET NULL"), index=True
    )
    gm_only: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # 0046: app-only stories imported by `import-lore` carry a stable key; NULL = made in the app.
    key: Mapped[str | None] = mapped_column(String(120), unique=True)
    source_file: Mapped[str] = mapped_column(String(200), default="", server_default="")
    related: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )

    type: Mapped[LoreType | None] = relationship()
    group: Mapped[LoreGroup | None] = relationship()
    article: Mapped[WaArticle | None] = relationship()
    artefact: Mapped[Artefact | None] = relationship()
    legend: Mapped["LoreStory | None"] = relationship(remote_side="LoreStory.id")


LORE_ELEMENT_TYPES = ("artefact", "lieu", "personnage", "organisation", "divinite", "evenement")
LORE_PLACEMENTS = ("part", "physical", "characteristic", "dm_note")


class LoreEntry(Base):
    __tablename__ = "lore_entries"
    __table_args__ = (
        CheckConstraint(
            "element_type IN ('artefact', 'lieu', 'personnage', 'organisation', 'divinite', "
            "'evenement')",
            name="ck_lore_entries_element_type",
        ),
        CheckConstraint(
            "end_year IS NULL OR (start_year IS NOT NULL AND end_year >= start_year)",
            name="ck_lore_entries_years",
        ),
        CheckConstraint(
            "placement IN ('part', 'physical', 'characteristic', 'dm_note')",
            name="ck_lore_entries_placement",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    element_type: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    start_year: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)
    era: Mapped[str | None] = mapped_column(String(30))
    approximate: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    timeline_event_id: Mapped[int | None] = mapped_column(
        ForeignKey("timeline_events.id", ondelete="SET NULL"), index=True
    )
    source_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )
    source_section: Mapped[str | None] = mapped_column(String(300))
    story_id: Mapped[int | None] = mapped_column(
        ForeignKey("lore_stories.id", ondelete="CASCADE"), index=True
    )
    placement: Mapped[str] = mapped_column(String(20), default="part", server_default="part")
    gm_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )

    article: Mapped[WaArticle | None] = relationship(foreign_keys=[wa_article_id])
    source: Mapped[WaArticle | None] = relationship(foreign_keys=[source_article_id])
    event: Mapped[TimelineEvent | None] = relationship()
    story: Mapped[LoreStory | None] = relationship()


# --- Organisations, places and people ------------------------------------------------------------

PLACE_KINDS = (
    "territoire",
    "region",
    "ville",
    "quartier",
    "batiment",
    "terre",
    "niveau",
    "piece",
    "lieu",
)
STRUCTURE_VISIBILITIES = ("mj", "joueurs")
HOUSEHOLD_ROLES = ("owner", "resident", "employee")
# 0047: the menu category of an app organisation, in menu order ('' = none, « Other »).
ORGANISATION_CATEGORIES = (
    "government",
    "noble",
    "religious",
    "military",
    "trade",
    "scholarly",
    "secret",
    "criminal",
)
# 0049: the tab of a place / NPC / role / organisation page that shows a section ('' = default).
SECTION_TABS = ("about", "intrigue")
# 0048: how a group of people is built.
PERSON_GROUP_KINDS = ("arc", "place", "organisation", "backstory", "city", "history")


class Organisation(Base):
    """An organisation owned by the app (0044): no World Anvil article is needed.

    `wa_article_id` is an optional legacy link to a WA organisation article; it is never read to
    build the page. Positions, NPCs, roles and places point here through `app_organisation_id` /
    `app_owner_id`.
    """

    __tablename__ = "organisations"
    __table_args__ = (
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_organisations_parent"),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_organisations_visibility"),
        CheckConstraint(
            "category IN ('', 'government', 'noble', 'religious', 'military', 'trade', "
            "'scholarly', 'secret', 'criminal')",
            name="ck_organisations_category",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(40), default="", server_default="")
    # 0047: menu category (`ORGANISATION_CATEGORIES`, '' = none).
    category: Mapped[str] = mapped_column(String(20), default="", server_default="")
    tagline: Mapped[str] = mapped_column(String(200), default="", server_default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="SET NULL"), index=True
    )
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "places.id", ondelete="SET NULL", name="fk_organisations_place_id", use_alter=True
        ),
        index=True,
    )
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), unique=True
    )
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class Place(Base):
    __tablename__ = "places"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('territoire', 'region', 'ville', 'quartier', 'batiment', 'terre', "
            "'niveau', 'piece', 'lieu')",
            name="ck_places_kind",
        ),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_places_parent"),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_places_visibility"),
        CheckConstraint("num_nonnulls(owner_id, app_owner_id) <= 1", name="ck_places_owner"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), unique=True
    )
    owner_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    # 0044: the owning app organisation (`owner_id` is the legacy World Anvil one).
    app_owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="SET NULL"), index=True
    )
    location: Mapped[str] = mapped_column(String(300), default="", server_default="")
    source_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    source_anchor: Mapped[str] = mapped_column(String(300), default="", server_default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    # 0043: short, secret-free text to read aloud or show on the TV Display (TOML key `display`).
    display_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    is_enclave: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(organisation_id, app_organisation_id, place_id) = 1",
            name="ck_positions_attachment",
        ),
        CheckConstraint("superior_id IS NULL OR superior_id <> id", name="ck_positions_superior"),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_positions_visibility"),
        CheckConstraint(
            "household IN ('', 'owner', 'resident', 'employee')", name="ck_positions_household"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    organisation_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), index=True
    )
    # 0044: the app organisation (`organisation_id` is the legacy World Anvil one).
    app_organisation_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="CASCADE"), index=True
    )
    person_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    title: Mapped[str] = mapped_column(String(300), default="", server_default="")
    scope: Mapped[str] = mapped_column(String(200), default="", server_default="")
    superior_id: Mapped[int | None] = mapped_column(
        ForeignKey("positions.id", ondelete="SET NULL"), index=True
    )
    site_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    is_head: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_group: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    in_hierarchy: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    is_staff: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    household: Mapped[str] = mapped_column(String(10), default="", server_default="")
    source_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    source_anchor: Mapped[str] = mapped_column(String(300), default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    npc_id: Mapped[int | None] = mapped_column(
        ForeignKey("npcs.id", ondelete="SET NULL"), index=True
    )
    npc_role_id: Mapped[int | None] = mapped_column(
        ForeignKey("npc_roles.id", ondelete="SET NULL"), index=True
    )
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class StatBlock(Base):
    __tablename__ = "stat_blocks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    size: Mapped[str] = mapped_column(String(40), default="", server_default="")
    creature_type: Mapped[str] = mapped_column(String(200), default="", server_default="")
    alignment: Mapped[str] = mapped_column(String(200), default="", server_default="")
    armor_class: Mapped[int | None] = mapped_column(Integer)
    armor_desc: Mapped[str] = mapped_column(String(200), default="", server_default="")
    hit_points: Mapped[int | None] = mapped_column(Integer)
    hit_dice: Mapped[str] = mapped_column(String(60), default="", server_default="")
    speed: Mapped[str] = mapped_column(String(200), default="", server_default="")
    abilities: Mapped[list[int]] = mapped_column(JSONB, default=list, server_default="[]")
    saves: Mapped[str] = mapped_column(String(300), default="", server_default="")
    skills: Mapped[str] = mapped_column(String(500), default="", server_default="")
    vulnerabilities: Mapped[str] = mapped_column(String(300), default="", server_default="")
    resistances: Mapped[str] = mapped_column(String(300), default="", server_default="")
    immunities: Mapped[str] = mapped_column(String(300), default="", server_default="")
    condition_immunities: Mapped[str] = mapped_column(String(300), default="", server_default="")
    senses: Mapped[str] = mapped_column(String(300), default="", server_default="")
    languages: Mapped[str] = mapped_column(String(300), default="", server_default="")
    challenge: Mapped[str] = mapped_column(String(20), default="", server_default="")
    traits: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    actions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    bonus_actions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    reactions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    source: Mapped[str] = mapped_column(String(300), default="", server_default="")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class Npc(Base):
    __tablename__ = "npcs"
    __table_args__ = (
        CheckConstraint(
            "category IN ('lore', 'character', 'encounter', 'lien', 'inconnu')",
            name="ck_npcs_category",
        ),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_npcs_visibility"),
        CheckConstraint(
            "num_nonnulls(organisation_id, app_organisation_id) <= 1", name="ck_npcs_organisation"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(300), default="", server_default="")
    gender: Mapped[str] = mapped_column(String(60), default="", server_default="")
    race: Mapped[str] = mapped_column(String(100), default="", server_default="")
    age: Mapped[str] = mapped_column(String(60), default="", server_default="")
    standing: Mapped[str] = mapped_column(String(300), default="", server_default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    category: Mapped[str] = mapped_column(String(10), default="lore", server_default="lore")
    stat_block_id: Mapped[int | None] = mapped_column(
        ForeignKey("stat_blocks.id", ondelete="SET NULL"), index=True
    )
    organisation_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    app_organisation_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="SET NULL"), index=True
    )
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), unique=True
    )
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class NpcRole(Base):
    __tablename__ = "npc_roles"
    __table_args__ = (
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_npc_roles_visibility"),
        CheckConstraint(
            "num_nonnulls(organisation_id, app_organisation_id) <= 1",
            name="ck_npc_roles_organisation",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    headcount: Mapped[str] = mapped_column(String(100), default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    stat_block_id: Mapped[int | None] = mapped_column(
        ForeignKey("stat_blocks.id", ondelete="SET NULL"), index=True
    )
    organisation_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    app_organisation_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="SET NULL"), index=True
    )
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class FicheSection(Base):
    __tablename__ = "fiche_sections"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(place_id, npc_id, npc_role_id, organisation_id) = 1",
            name="ck_fiche_sections_owner",
        ),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_fiche_sections_visibility"),
        CheckConstraint("tab IN ('', 'about', 'intrigue')", name="ck_fiche_sections_tab"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="CASCADE"), index=True
    )
    npc_id: Mapped[int | None] = mapped_column(
        ForeignKey("npcs.id", ondelete="CASCADE"), index=True
    )
    npc_role_id: Mapped[int | None] = mapped_column(
        ForeignKey("npc_roles.id", ondelete="CASCADE"), index=True
    )
    organisation_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(10), default="joueurs", server_default="joueurs")
    # 0049: the page tab that shows it (`SECTION_TABS`, '' = default); independent of visibility.
    tab: Mapped[str] = mapped_column(String(12), default="", server_default="")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class NpcRelation(Base):
    __tablename__ = "npc_relations"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(target_npc_id, target_article_id) = 1", name="ck_npc_relations_target"
        ),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_npc_relations_visibility"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    npc_id: Mapped[int] = mapped_column(ForeignKey("npcs.id", ondelete="CASCADE"), index=True)
    target_npc_id: Mapped[int | None] = mapped_column(
        ForeignKey("npcs.id", ondelete="CASCADE"), index=True
    )
    target_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(200), default="", server_default="")
    reverse_label: Mapped[str] = mapped_column(String(200), default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


# --- Automatic links -----------------------------------------------------------------------------


class LinkAlias(Base):
    __tablename__ = "link_aliases"
    __table_args__ = (
        UniqueConstraint("wa_article_id", "alias", name="uq_link_aliases_article_alias"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alias: Mapped[str] = mapped_column(String(200))
    wa_article_id: Mapped[str] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    article: Mapped[WaArticle] = relationship()


class LinkExclusion(Base):
    __tablename__ = "link_exclusions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    term: Mapped[str] = mapped_column(String(200), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


# --- Battles -------------------------------------------------------------------------------------

MAP_STATUSES = ("pending", "done", "failed")


class BattleMap(Base):
    """A battle map: a library image (printed grid) or one generated for a place (no printed
    grid: `grid_overlay` makes the boards draw one, off until the DM asks)."""

    __tablename__ = "battle_maps"
    __table_args__ = (
        CheckConstraint("cols > 0 AND rows > 0", name="ck_battle_maps_grid"),
        CheckConstraint("status IN ('pending', 'done', 'failed')", name="ck_battle_maps_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    cols: Mapped[int] = mapped_column(Integer)
    rows: Mapped[int] = mapped_column(Integer)
    image: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    image_type: Mapped[str] = mapped_column(String(50))
    image_sha256: Mapped[str] = mapped_column(String(64))
    thumbnail: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    source_sha256: Mapped[str | None] = mapped_column(String(64), unique=True)
    # Generated maps (0040). A pending or failed row holds an empty image.
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    generated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    grid_overlay: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(10), default="done", server_default="done")
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    prompt: Mapped[str] = mapped_column(Text, default="", server_default="")
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    # 0059 (`services/battle/obstacles.py`): blocked squares and thin walls; NULL = the map is open.
    obstacles: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


# What the players of a battle see: what is in their character's line of sight, or the whole map.
SIGHT_MODES = ("line", "all")


class Battle(Base):
    __tablename__ = "battles"
    __table_args__ = (
        CheckConstraint("round_number >= 0", name="ck_battles_round_number"),
        CheckConstraint("sight IN ('line', 'all')", name="ck_battles_sight"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    map_id: Mapped[int | None] = mapped_column(
        ForeignKey("battle_maps.id", ondelete="RESTRICT"), index=True
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 0056 (`services/battle/movement.py`): 0 = free movement, 1 and more = rounds.
    round_number: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    moves_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # 0062 (`battles.player_sight`): one of `SIGHT_MODES`.
    sight: Mapped[str] = mapped_column(String(10), default="line", server_default="line")
    # 0057: the encounter this battle OWNS (`services/battle/battle_monsters.py`): its instances
    # are the enemies with a stat block, one token each.
    encounter_id: Mapped[int | None] = mapped_column(
        ForeignKey("encounters.id", ondelete="SET NULL"), unique=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    map: Mapped[BattleMap | None] = relationship()
    encounter: Mapped["Encounter | None"] = relationship()
    tokens: Mapped[list["BattleToken"]] = relationship(
        back_populates="battle",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="BattleToken.position",
    )

    @property
    def cols(self) -> int:
        return self.map.cols if self.map is not None else 0

    @property
    def rows(self) -> int:
        return self.map.rows if self.map is not None else 0


class BattleToken(Base):
    __tablename__ = "battle_tokens"
    __table_args__ = (
        CheckConstraint(
            "size IN ('tiny', 'small', 'medium', 'large', 'huge', 'gargantuan')",
            name="ck_battle_tokens_size",
        ),
        CheckConstraint("(col IS NULL) = (row IS NULL)", name="ck_battle_tokens_cell"),
        CheckConstraint("col IS NULL OR (col >= 0 AND row >= 0)", name="ck_battle_tokens_range"),
        CheckConstraint(
            "facing IS NULL OR (facing >= 0 AND facing < 8)", name="ck_battle_tokens_facing"
        ),
        CheckConstraint("turned IN ('', 'left', 'right')", name="ck_battle_tokens_turned"),
        CheckConstraint("dashes >= 0 AND dashes <= 2", name="ck_battle_tokens_dashes"),
        CheckConstraint(
            "move_mode IN ('', 'Burrow', 'Climb', 'Fly', 'Swim')",
            name="ck_battle_tokens_move_mode",
        ),
        CheckConstraint(
            "speed_override IS NULL OR (speed_override >= 0 AND speed_override <= 600)",
            name="ck_battle_tokens_speed_override",
        ),
        UniqueConstraint("battle_id", "label", name="uq_battle_tokens_label"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    battle_id: Mapped[int] = mapped_column(ForeignKey("battles.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(60))
    color: Mapped[str] = mapped_column(String(7))
    size: Mapped[str] = mapped_column(String(10), default="medium", server_default="medium")
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="SET NULL"), index=True
    )
    col: Mapped[int | None] = mapped_column(Integer)
    row: Mapped[int | None] = mapped_column(Integer)
    # The last side shown (`movement.side_of`: 2 = right and 6 = left are written). The side of a
    # placed token is computed by `movement.sides_of`; this one serves when nothing decides.
    facing: Mapped[int | None] = mapped_column(Integer)
    # 0061: the side the DM chose, kept until the token moves; "" = automatic.
    turned: Mapped[str] = mapped_column(String(5), default="", server_default="")
    defeated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 0056, one round's movement (`services/battle/movement.py` is the only writer). `trail`: the
    # legs, oldest first, {"c", "r", "f": where the token stood, "ft": cost, "by": "p" | "d"};
    # always assign a new list. `move_mode` "" = the plain Speed.
    # `speed_override`: the DM's Set Speed.
    trail: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    dashes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    move_mode: Mapped[str] = mapped_column(String(10), default="", server_default="")
    speed_override: Mapped[int | None] = mapped_column(Integer)
    # 0057: copy number inside the enemy type (`B3`), shown to the DM only; NULL = a character.
    number: Mapped[int | None] = mapped_column(Integer)
    # 0058: players receive nothing about it (owner of the rule: `battles.visible_tokens`).
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    battle: Mapped[Battle] = relationship(back_populates="tokens")
    character: Mapped[Character | None] = relationship()

    @property
    def placed(self) -> bool:
        return self.col is not None and self.row is not None


# --- Shops ---------------------------------------------------------------------------------------

SHOP_RARITIES = ("", "Common", "Uncommon", "Rare", "Very Rare", "Legendary")
# 0055: what a shop mostly sells (TOML key `type`); "" = not filed (`shops.SHOP_TYPE_LABELS`).
SHOP_TYPES = (
    "",
    "general",
    "gear",
    "arms",
    "alchemist",
    "magic",
    "scrolls",
    "tools",
    "mounts",
    "food",
    "services",
    "black-market",
)


class Shop(Base):
    __tablename__ = "shops"
    __table_args__ = (
        CheckConstraint(
            "shop_type IN ('', 'general', 'gear', 'arms', 'alchemist', 'magic', 'scrolls', "
            "'tools', 'mounts', 'food', 'services', 'black-market')",
            name="ck_shops_shop_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    keeper: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # 0055: where the shop stands (TOML key `place`, a place key) and what it sells.
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    shop_type: Mapped[str] = mapped_column(String(20), default="", server_default="")
    is_open: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    sections: Mapped[list["ShopSection"]] = relationship(
        back_populates="shop",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ShopSection.position",
    )
    place: Mapped["Place | None"] = relationship()


class ShopSection(Base):
    __tablename__ = "shop_sections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")

    shop: Mapped[Shop] = relationship(back_populates="sections")
    items: Mapped[list["ShopItem"]] = relationship(
        back_populates="section",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ShopItem.position",
    )


class ShopItem(Base):
    __tablename__ = "shop_items"
    __table_args__ = (
        CheckConstraint(
            "rarity IN ('', 'Common', 'Uncommon', 'Rare', 'Very Rare', 'Legendary')",
            name="ck_shop_items_rarity",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    section_id: Mapped[int] = mapped_column(
        ForeignKey("shop_sections.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    name: Mapped[str] = mapped_column(String(200))
    price: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(200), default="", server_default="")
    rarity: Mapped[str] = mapped_column(String(20), default="", server_default="")
    attunement: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    stock: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    text: Mapped[str] = mapped_column(Text, default="", server_default="")

    section: Mapped[ShopSection] = relationship(back_populates="items")


class CharacterPurchase(Base):
    """Something a character bought in a shop. App-owned: dossier imports never touch it.

    The purse is the dossier's coins minus `cost_copper` of these rows, and the remaining stock of
    a shop item is its printed stock minus the `quantity` bought under the same name, so deleting a
    row is a full refund.
    """

    __tablename__ = "character_purchases"
    __table_args__ = (
        CheckConstraint("quantity >= 1", name="ck_character_purchases_quantity"),
        CheckConstraint("cost_copper >= 0", name="ck_character_purchases_cost"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    shop_id: Mapped[int | None] = mapped_column(
        ForeignKey("shops.id", ondelete="SET NULL"), index=True
    )
    shop_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    item_name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(200), default="", server_default="")
    rarity: Mapped[str] = mapped_column(String(20), default="", server_default="")
    attunement: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    price: Mapped[str] = mapped_column(String(100), default="", server_default="")
    quantity: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    cost_copper: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    pool_key: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    character: Mapped["Character"] = relationship(back_populates="purchases")


# --- Monsters and encounters ---------------------------------------------------------------------


class Monster(Base):
    """A Monster Manual stat block (2024 layout), imported by `import-monsters`.

    `data` is the transcribed object as printed (without its `description`); the other columns
    are copies for lists, filters and sorting (`search_text` is the folded name, entry and type
    line the browse search reads). To Hit, damage, saves and limited uses are derived
    from the text by `app/services/monsters/monster_rules.py`, never stored.
    """

    __tablename__ = "monsters"
    __table_args__ = (
        CheckConstraint("cr_value >= 0", name="ck_monsters_cr_value"),
        Index("ix_monsters_creature_types", "creature_types", postgresql_using="gin"),
        Index("ix_monsters_habitats", "habitats", postgresql_using="gin"),
        Index("ix_monsters_sizes", "sizes", postgresql_using="gin"),
        Index("ix_monsters_speed_modes", "speed_modes", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    entry: Mapped[str] = mapped_column(String(200), default="", server_default="")
    page: Mapped[int | None] = mapped_column(Integer)
    size: Mapped[str] = mapped_column(String(40), default="", server_default="")
    creature_type: Mapped[str] = mapped_column(String(120), default="", server_default="")
    creature_types: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    alignment: Mapped[str] = mapped_column(String(120), default="", server_default="")
    armor_class: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hit_points: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hit_dice: Mapped[str] = mapped_column(String(60), default="", server_default="")
    cr: Mapped[str] = mapped_column(String(10))
    cr_value: Mapped[float] = mapped_column(Float, index=True)
    xp: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    xp_lair: Mapped[int | None] = mapped_column(Integer)
    proficiency_bonus: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    habitats: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    treasure: Mapped[str] = mapped_column(String(200), default="", server_default="")
    sizes: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    speed_modes: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    is_legendary: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_spellcaster: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    search_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    source: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )


class Encounter(Base):
    """A DM-prepared group of monster instances, played on `/mj/rencontres/{id}`."""

    __tablename__ = "encounters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    instances: Mapped[list["MonsterInstance"]] = relationship(
        back_populates="encounter",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="MonsterInstance.position",
    )


class MonsterInstance(Base):
    """One monster of an encounter (`Goblin Warrior 2`) and its play state. It plays a Monster
    Manual monster or, since 0057, an app stat block (NPCs, roles): `monsters.source_of`.

    `uses` = {pool key: used count} for every counter of `monster_rules.pools_of` (N/Day,
    per-spell N/Day, Recharge and rest abilities as 0/1, `legendary`).
    """

    __tablename__ = "monster_instances"
    __table_args__ = (
        CheckConstraint(
            "max_hp >= 0 AND current_hp >= 0 AND temp_hp >= 0", name="ck_monster_instances_hp"
        ),
        CheckConstraint(
            "num_nonnulls(monster_id, stat_block_id) = 1", name="ck_monster_instances_source"
        ),
        UniqueConstraint("encounter_id", "label", name="uq_monster_instances_label"),
        CheckConstraint(
            "concentration_dc IS NULL OR concentration_dc BETWEEN 10 AND 30",
            name="ck_monster_instances_concentration_dc",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    encounter_id: Mapped[int] = mapped_column(
        ForeignKey("encounters.id", ondelete="CASCADE"), index=True
    )
    monster_id: Mapped[int | None] = mapped_column(
        ForeignKey("monsters.id", ondelete="RESTRICT"), index=True
    )
    stat_block_id: Mapped[int | None] = mapped_column(
        ForeignKey("stat_blocks.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(120))
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_hp: Mapped[int] = mapped_column(Integer)
    current_hp: Mapped[int] = mapped_column(Integer)
    temp_hp: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    uses: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    in_lair: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    defeated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    notes: Mapped[str] = mapped_column(String(300), default="", server_default="")
    # 0066: what it concentrates on ('' = none) and a pending Constitution Saving Throw. DM only.
    concentration: Mapped[str] = mapped_column(String(120), default="", server_default="")
    concentration_dc: Mapped[int | None] = mapped_column(Integer)
    battle_token_id: Mapped[int | None] = mapped_column(
        ForeignKey("battle_tokens.id", ondelete="SET NULL"), unique=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    encounter: Mapped[Encounter] = relationship(back_populates="instances")
    monster: Mapped[Monster | None] = relationship(lazy="joined")
    stat_block: Mapped[StatBlock | None] = relationship(lazy="joined")
    battle_token: Mapped[BattleToken | None] = relationship()


# --- Pictures of battle tokens -------------------------------------------------------------------

ICON_STATUSES = ("pending", "done", "failed")
ICON_SHAPES = ("disc", "figure")


class TokenIcon(Base):
    """The picture of one KIND of token (0058): a played character, a Monster Manual monster or an
    app stat block. `status` is the LATEST job; a failed job keeps the previous picture
    (`image_sha256` empty = no picture). Paid generation only through `battle_icons.submit`."""

    __tablename__ = "token_icons"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(character_id, monster_id, stat_block_id) = 1",
            name="ck_token_icons_subject",
        ),
        CheckConstraint("status IN ('pending', 'done', 'failed')", name="ck_token_icons_status"),
        CheckConstraint("shape IN ('disc', 'figure')", name="ck_token_icons_shape"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), unique=True
    )
    monster_id: Mapped[int | None] = mapped_column(
        ForeignKey("monsters.id", ondelete="CASCADE"), unique=True
    )
    stat_block_id: Mapped[int | None] = mapped_column(
        ForeignKey("stat_blocks.id", ondelete="CASCADE"), unique=True
    )
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    prompt: Mapped[str] = mapped_column(Text, default="", server_default="")
    note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    # 0060: the DM's own wording, sent instead of the app's (empty = the app's).
    appearance: Mapped[str] = mapped_column(Text, default="", server_default="")
    pose: Mapped[str] = mapped_column(Text, default="", server_default="")
    # 0060: `disc` = a round portrait, `figure` = a cut-out standing on its square.
    shape: Mapped[str] = mapped_column(String(10), default="disc", server_default="disc")
    # 0060: what is wrong with the cut-out, for the DM (empty = clean).
    notice: Mapped[str] = mapped_column(Text, default="", server_default="")
    # The model that made the stored picture, « upload » or « file ».
    model: Mapped[str] = mapped_column(String(60), default="", server_default="")
    image: Mapped[bytes] = mapped_column(LargeBinary, default=b"", server_default="", deferred=True)
    image_sha256: Mapped[str] = mapped_column(String(64), default="", server_default="")
    # Start of the latest job (stale test).
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )


# --- Scene Images --------------------------------------------------------------------------------

SCENE_STATUSES = ("pending", "done", "failed")
DISPLAY_ENTRANCES = ("fade", "black", "unblur", "cut")
DISPLAY_FILTERS = ("", "lights_out", "firelight", "alarm", "dream")


class SceneImage(Base):
    """One generated scene illustration (DM only). `image` holds WebP bytes."""

    __tablename__ = "scene_images"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'done', 'failed')", name="ck_scene_images_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    place_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    message: Mapped[str] = mapped_column(Text, default="", server_default="")
    prompt: Mapped[str] = mapped_column(Text, default="", server_default="")
    model: Mapped[str] = mapped_column(String(100), default="", server_default="")
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    thumbnail: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    width: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    height: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    characters: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    occupants: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    # People and creatures added to this scene only: NPCs and Monster Manual monsters.
    extras: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    on_display: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    show_when_ready: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("scene_images.id", ondelete="SET NULL")
    )
    idle_star: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    show_title: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    caption: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class SceneShowing(Base):
    """One time a scene image was sent to the Display (the journey reel reads these)."""

    __tablename__ = "scene_showings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scene_image_id: Mapped[int] = mapped_column(
        ForeignKey("scene_images.id", ondelete="CASCADE"), index=True
    )
    shown_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class PlaceVisual(Base):
    """What a place looks like (app-owned, from source/scenes TOML)."""

    __tablename__ = "place_visuals"

    place_id: Mapped[int] = mapped_column(
        ForeignKey("places.id", ondelete="CASCADE"), primary_key=True
    )
    style: Mapped[str] = mapped_column(String(400), default="", server_default="")
    exterior: Mapped[str] = mapped_column(Text, default="", server_default="")
    interior: Mapped[str] = mapped_column(Text, default="", server_default="")
    atmosphere: Mapped[str] = mapped_column(Text, default="", server_default="")
    open_air: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    reference_image_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "scene_images.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_place_visuals_reference_image_id",
        )
    )

    place: Mapped[Place] = relationship()
    reference_image: Mapped[SceneImage | None] = relationship()


class PlaceOccupant(Base):
    __tablename__ = "place_occupants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    place_id: Mapped[int] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    npc_id: Mapped[int | None] = mapped_column(ForeignKey("npcs.id", ondelete="SET NULL"))
    label: Mapped[str] = mapped_column(String(200), default="", server_default="")
    appearance: Mapped[str] = mapped_column(Text, default="", server_default="")
    spot: Mapped[str] = mapped_column(String(300), default="", server_default="")
    activity: Mapped[str] = mapped_column(String(300), default="", server_default="")
    present: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")

    place: Mapped[Place] = relationship()
    npc: Mapped[Npc | None] = relationship()


class NpcVisual(Base):
    __tablename__ = "npc_visuals"

    npc_id: Mapped[int] = mapped_column(ForeignKey("npcs.id", ondelete="CASCADE"), primary_key=True)
    appearance: Mapped[str] = mapped_column(Text, default="", server_default="")


class CharacterVisual(Base):
    __tablename__ = "character_visuals"

    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )
    appearance: Mapped[str] = mapped_column(Text, default="", server_default="")
    # What the character may hold (weapon, staff…): sent only when the DM ticks « weapon in hand ».
    held_item: Mapped[str] = mapped_column(Text, default="", server_default="")
    # The words of that tick box on the scene form (« Axe in hand »); empty = « Weapon drawn ».
    held_label: Mapped[str] = mapped_column(String(40), default="", server_default="")


class SceneSettings(Base):
    """Single row (id = 1): the world's art direction and the idle Display image."""

    __tablename__ = "scene_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_scene_settings_single"),
        CheckConstraint(
            "display_entrance IN ('fade', 'black', 'unblur', 'cut')",
            name="ck_scene_settings_entrance",
        ),
        CheckConstraint(
            "display_filter IN ('', 'lights_out', 'firelight', 'alarm', 'dream')",
            name="ck_scene_settings_filter",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    art_direction: Mapped[str] = mapped_column(Text, default="", server_default="")
    idle_image_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "scene_images.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_scene_settings_idle_image_id",
        )
    )
    display_curtain: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    display_entrance: Mapped[str] = mapped_column(String(10), default="fade", server_default="fade")
    display_filter: Mapped[str] = mapped_column(String(12), default="", server_default="")
    display_focus_x: Mapped[int | None] = mapped_column(Integer)
    display_focus_y: Mapped[int | None] = mapped_column(Integer)
    display_reel: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # 0043: a place whose Display text the TV shows (NULL = none).
    display_place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL", name="fk_scene_settings_display_place_id")
    )


# --- People groups -------------------------------------------------------------------------------


class PersonGroup(Base):
    """A DM-only group of people (0048): an arc, a place, an organisation, a backstory...

    Members are listed in `person_group_members`; a group with `derive` also takes the people
    of its source (place, organisation, character's relations of `relation_categories`)
    at render time, minus the members marked `excluded`.
    """

    __tablename__ = "person_groups"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('arc', 'place', 'organisation', 'backstory', 'city', 'history')",
            name="ck_person_groups_kind",
        ),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_person_groups_visibility"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    organisation_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="SET NULL"), index=True
    )
    wa_organisation_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL"), index=True
    )
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="SET NULL"), index=True
    )
    derive: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    relation_categories: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    source_file: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )

    members: Mapped[list["PersonGroupMember"]] = relationship(
        back_populates="group",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="PersonGroupMember.position",
    )


class PersonGroupMember(Base):
    """One person of a group: an app NPC or a World Anvil person article (exactly one)."""

    __tablename__ = "person_group_members"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(npc_id, wa_article_id) = 1", name="ck_person_group_members_target"
        ),
        UniqueConstraint("group_id", "npc_id", name="uq_person_group_members_npc"),
        UniqueConstraint("group_id", "wa_article_id", name="uq_person_group_members_article"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("person_groups.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    npc_id: Mapped[int | None] = mapped_column(
        ForeignKey("npcs.id", ondelete="CASCADE"), index=True
    )
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="CASCADE"), index=True
    )
    note: Mapped[str] = mapped_column(String(200), default="", server_default="")
    excluded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    group: Mapped[PersonGroup] = relationship(back_populates="members")
    npc: Mapped["Npc | None"] = relationship()
    article: Mapped["WaArticle | None"] = relationship()


# --- City Maps -----------------------------------------------------------------------------------


class PlaceMap(Base):
    """The interactive map of a place (0050): one per place, its content as JSON.

    0051: `visibility` (`mj` = DM only, `joueurs` = given to the players; the import never
    writes it) and `given_at` (set when given, cleared when taken back).
    """

    __tablename__ = "place_maps"
    __table_args__ = (
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_place_maps_visibility"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    place_id: Mapped[int] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), unique=True)
    title: Mapped[str] = mapped_column(String(200), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    source_file: Mapped[str] = mapped_column(String(200), default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    given_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )

    place: Mapped[Place] = relationship()


MAP_VISIBILITIES = ("mj", "joueurs")

TIER_MAP_VERSIONS = ("dm", "player")
TIER_MAP_STATUSES = ("pending", "done", "failed")


class TierMapImage(Base):
    """An illustrated picture of one tier of a City Map (0053): one row per tier and version.

    `version` `dm` (the whole DM map, served on `/mj/` only) or `player` (built only from the
    player map's allow-list). `status` is the LATEST job; a failed regeneration keeps the
    previous picture (`image_sha256` empty = no picture yet). `nudges` = the DM's marker moves,
    `{"<marker id>": [x, y]}` in 0..1, cleared by a new picture.
    """

    __tablename__ = "tier_map_images"
    __table_args__ = (
        UniqueConstraint("map_id", "tier_key", "version", name="uq_tier_map_images_map_id"),
        CheckConstraint("version IN ('dm', 'player')", name="ck_tier_map_images_version"),
        CheckConstraint(
            "status IN ('pending', 'done', 'failed')", name="ck_tier_map_images_status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    map_id: Mapped[int] = mapped_column(ForeignKey("place_maps.id", ondelete="CASCADE"), index=True)
    tier_key: Mapped[str] = mapped_column(String(80))
    version: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    image: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    thumbnail: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    width: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    height: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    image_sha256: Mapped[str] = mapped_column(String(64), default="", server_default="")
    prompt: Mapped[str] = mapped_column(Text, default="", server_default="")
    ratio: Mapped[str] = mapped_column(String(10), default="", server_default="")
    model: Mapped[str] = mapped_column(String(80), default="", server_default="")
    nudges: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


# --- Episodes ------------------------------------------------------------------------------------

EPISODE_SCENE_LIMIT = 5


class Episode(Base):
    """One played episode (0052): the DM-POV « Journal de session » and up to 5 scenes.

    Imported by `import-episodes` from `source/episodes/episode-<n>.toml`; the texts are
    always rewritten from the file (no in-app text editing). DM only for now.
    """

    __tablename__ = "episodes"
    __table_args__ = (
        UniqueConstraint("number", name="uq_episodes_number"),
        CheckConstraint("number >= 1", name="ck_episodes_number"),
        CheckConstraint("visibility IN ('mj', 'joueurs')", name="ck_episodes_visibility"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200), default="", server_default="")
    days: Mapped[str] = mapped_column(String(100), default="", server_default="")
    journal: Mapped[str] = mapped_column(Text, default="", server_default="")
    gm_notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(10), default="mj", server_default="mj")
    source_file: Mapped[str] = mapped_column(String(255), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    scenes: Mapped[list["EpisodeScene"]] = relationship(
        back_populates="episode",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="EpisodeScene.position",
    )


class EpisodeScene(Base):
    """One illustrated scene of an episode: an exact journal quote and THE picture."""

    __tablename__ = "episode_scenes"
    __table_args__ = (
        UniqueConstraint("episode_id", "position", name="uq_episode_scenes_episode_id_position"),
        CheckConstraint("position BETWEEN 1 AND 5", name="ck_episode_scenes_position"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    episode_id: Mapped[int] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    title: Mapped[str] = mapped_column(String(200), default="", server_default="")
    quote: Mapped[str] = mapped_column(Text, default="", server_default="")
    pov_character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="SET NULL")
    )
    place_id: Mapped[int | None] = mapped_column(ForeignKey("places.id", ondelete="SET NULL"))
    # The picture (app-owned: the import never writes it).
    scene_image_id: Mapped[int | None] = mapped_column(
        ForeignKey("scene_images.id", ondelete="SET NULL", name="fk_episode_scenes_scene_image_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    episode: Mapped[Episode] = relationship(back_populates="scenes")
    pov_character: Mapped["Character | None"] = relationship()
    place: Mapped["Place | None"] = relationship()
    scene_image: Mapped["SceneImage | None"] = relationship()
    people: Mapped[list["EpisodeScenePerson"]] = relationship(
        back_populates="scene",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="EpisodeScenePerson.position",
    )


class EpisodeScenePerson(Base):
    """Someone in a scene: a played character, an app NPC, a WA person, a monster or a name."""

    __tablename__ = "episode_scene_people"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(character_id, npc_id, wa_article_id, monster_id) <= 1",
            name="ck_episode_scene_people_target",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scene_id: Mapped[int] = mapped_column(
        ForeignKey("episode_scenes.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    label: Mapped[str] = mapped_column(String(100), default="", server_default="")
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="SET NULL")
    )
    npc_id: Mapped[int | None] = mapped_column(ForeignKey("npcs.id", ondelete="SET NULL"))
    wa_article_id: Mapped[str | None] = mapped_column(
        ForeignKey("wa_articles.wa_id", ondelete="SET NULL")
    )
    monster_id: Mapped[int | None] = mapped_column(ForeignKey("monsters.id", ondelete="SET NULL"))

    scene: Mapped[EpisodeScene] = relationship(back_populates="people")
    character: Mapped["Character | None"] = relationship()
    npc: Mapped["Npc | None"] = relationship()
    article: Mapped["WaArticle | None"] = relationship()
    monster: Mapped["Monster | None"] = relationship()

    @property
    def name(self) -> str:
        if self.label:
            return self.label
        for target, attr in (
            (self.character, "name"),
            (self.npc, "name"),
            (self.article, "title"),
            (self.monster, "name"),
        ):
            if target is not None:
                return getattr(target, attr)
        return ""


# --------------------------------------------------------------------------------- rules database
# PHB 2024 rules data (and the DM's homebrew), imported by `import-rules` from source/rules/
# (git-ignored); read through app/services/rules/catalog.py. `summary` / `higher_levels_summary`
# hold the condensed extraction notes (partly French): NEVER rendered. `description` and
# `higher_levels` hold official text (SRD 5.2.1, `data.text_source`) or homebrew English text;
# `english_summary` / `english_higher_levels` hold an original English summary (the summaries file
# `source/rules/homebrew/phb-summaries.toml`) for entries without official text, shown under
# « Summary ».

RULES_CASTERS = ("full", "half", "pact", "none")
RULES_FEAT_CATEGORIES = ("origin", "general", "fighting_style", "epic_boon")


class RulesSpell(Base):
    """One spell (printed name = join key; `key` = slug of the name)."""

    __tablename__ = "rules_spells"
    __table_args__ = (
        CheckConstraint("level BETWEEN 0 AND 9", name="ck_rules_spells_level"),
        Index("ix_rules_spells_classes", "classes", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    level: Mapped[int] = mapped_column(Integer, index=True)
    school: Mapped[str] = mapped_column(String(40), default="", server_default="")
    casting_time: Mapped[str] = mapped_column(String(300), default="", server_default="")
    range: Mapped[str] = mapped_column(String(200), default="", server_default="")
    components: Mapped[str] = mapped_column(Text, default="", server_default="")
    duration: Mapped[str] = mapped_column(String(200), default="", server_default="")
    concentration: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    ritual: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    classes: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    area: Mapped[str] = mapped_column(Text, default="", server_default="")
    save_or_attack: Mapped[str] = mapped_column(Text, default="", server_default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    higher_levels: Mapped[str] = mapped_column(Text, default="", server_default="")
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    higher_levels_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    english_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    english_higher_levels: Mapped[str] = mapped_column(Text, default="", server_default="")
    source: Mapped[str] = mapped_column(String(80), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )


class RulesClass(Base):
    """A class: Hit Point Die, spellcasting, preparation rules; levels and features as children."""

    __tablename__ = "rules_classes"
    __table_args__ = (
        CheckConstraint(
            "caster IN ('full', 'half', 'pact', 'none')", name="ck_rules_classes_caster"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(60), unique=True)
    name: Mapped[str] = mapped_column(String(60))
    hit_die: Mapped[int] = mapped_column(Integer)
    hp_level_1: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hp_per_level: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    primary_ability: Mapped[str] = mapped_column(String(80), default="", server_default="")
    saving_throws: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    skill_choice: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    subclass_level: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    spellcasting_ability: Mapped[str] = mapped_column(String(20), default="", server_default="")
    caster: Mapped[str] = mapped_column(String(10), default="none", server_default="none")
    counters: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    preparation: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    source: Mapped[str] = mapped_column(String(80), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    levels: Mapped[list["RulesClassLevel"]] = relationship(
        back_populates="rules_class",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="RulesClassLevel.level",
    )
    subclasses: Mapped[list["RulesSubclass"]] = relationship(
        back_populates="rules_class",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="RulesSubclass.name",
    )


class RulesClassLevel(Base):
    """A class table row: Proficiency Bonus, features, cantrips, prepared, slots, counters."""

    __tablename__ = "rules_class_levels"
    __table_args__ = (
        UniqueConstraint("class_id", "level", name="uq_rules_class_levels_level"),
        CheckConstraint("level BETWEEN 1 AND 20", name="ck_rules_class_levels_level"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    class_id: Mapped[int] = mapped_column(
        ForeignKey("rules_classes.id", ondelete="CASCADE"), index=True
    )
    level: Mapped[int] = mapped_column(Integer)
    proficiency_bonus: Mapped[int] = mapped_column(Integer)
    features: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    cantrips: Mapped[int | None] = mapped_column(Integer)
    prepared_spells: Mapped[int | None] = mapped_column(Integer)
    spell_slots: Mapped[list[int]] = mapped_column(JSONB, default=list, server_default="[]")
    pact_slots: Mapped[int | None] = mapped_column(Integer)
    pact_slot_level: Mapped[int | None] = mapped_column(Integer)
    counters: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict, server_default="{}")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")

    rules_class: Mapped[RulesClass] = relationship(back_populates="levels")


class RulesSubclass(Base):
    """A subclass; `display_name` (homebrew) is what users read when set (« Oathbreaker »)."""

    __tablename__ = "rules_subclasses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(160), unique=True)
    class_id: Mapped[int] = mapped_column(
        ForeignKey("rules_classes.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    display_name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    feature_levels: Mapped[list[int]] = mapped_column(JSONB, default=list, server_default="[]")
    always_prepared: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    spellcasting: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    english_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    source: Mapped[str] = mapped_column(String(80), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    rules_class: Mapped[RulesClass] = relationship(back_populates="subclasses")

    @property
    def label(self) -> str:
        return self.display_name or self.name


class RulesFeature(Base):
    """A class or subclass feature gained at a level, with the choices it opens (`choices`)."""

    __tablename__ = "rules_features"
    __table_args__ = (CheckConstraint("level BETWEEN 1 AND 20", name="ck_rules_features_level"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(260), unique=True)
    class_id: Mapped[int] = mapped_column(
        ForeignKey("rules_classes.id", ondelete="CASCADE"), index=True
    )
    subclass_id: Mapped[int | None] = mapped_column(
        ForeignKey("rules_subclasses.id", ondelete="CASCADE"), index=True
    )
    level: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    name: Mapped[str] = mapped_column(String(160))
    display_name: Mapped[str] = mapped_column(String(160), default="", server_default="")
    action_cost: Mapped[str] = mapped_column(String(80), default="", server_default="")
    resource: Mapped[str] = mapped_column(String(120), default="", server_default="")
    recharge: Mapped[str] = mapped_column(String(120), default="", server_default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    english_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    choices: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    grants: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    source: Mapped[str] = mapped_column(String(80), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")

    rules_class: Mapped[RulesClass] = relationship()
    subclass: Mapped[RulesSubclass | None] = relationship()

    @property
    def label(self) -> str:
        return self.display_name or self.name


class RulesFeat(Base):
    """A feat: category, prerequisites, Ability Score Increase, benefits and choices."""

    __tablename__ = "rules_feats"
    __table_args__ = (
        CheckConstraint(
            "category IN ('origin', 'general', 'fighting_style', 'epic_boon')",
            name="ck_rules_feats_category",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(20))
    prerequisite: Mapped[str] = mapped_column(String(200), default="", server_default="")
    prerequisites: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    repeatable: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    repeatable_note: Mapped[str] = mapped_column(String(200), default="", server_default="")
    ability_increase: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    benefits: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    choices: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    resources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    english_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    source: Mapped[str] = mapped_column(String(80), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )


class RulesOption(Base):
    """An option a feature lets the character pick (Eldritch Invocation, Metamagic, Maneuver...)."""

    __tablename__ = "rules_options"
    __table_args__ = (UniqueConstraint("group", "name", name="uq_rules_options_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(200), unique=True)
    group: Mapped[str] = mapped_column(String(60), index=True)
    name: Mapped[str] = mapped_column(String(120))
    class_name: Mapped[str] = mapped_column(String(60), default="", server_default="")
    parent_feature: Mapped[str] = mapped_column(String(120), default="", server_default="")
    min_level: Mapped[int | None] = mapped_column(Integer)
    prerequisites: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    repeatable: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    english_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    choices: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    grants: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    source: Mapped[str] = mapped_column(String(80), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")


# ------------------------------------------------------------------------------- rules passages
# Searchable passages of the rules books (`import-rule-chunks`, from
# source/rules/books/*/chunks.jsonl, git-ignored). DM only: Tasha's Cauldron text is private
# book text and never reaches a player page.
RULES_CHUNK_SEARCH_SQL = (
    "setweight(to_tsvector('english'::regconfig, coalesce(name, '')), 'A') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(path_text, '') || ' ' || "
    "coalesce(subtitle, '') || ' ' || coalesce(\"group\", '')), 'B') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(text, '')), 'C')"
)


class RulesChunk(Base):
    """One rules passage of a book (a spell, feat, feature, rule section, table or stat block)."""

    __tablename__ = "rules_chunks"
    __table_args__ = (
        Index("ix_rules_chunks_search", "search", postgresql_using="gin"),
        Index("ix_rules_chunks_name_lower", func.lower(text_sql("name"))),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_id: Mapped[str] = mapped_column(String(200), unique=True)
    book: Mapped[str] = mapped_column(String(60), index=True)
    source: Mapped[str] = mapped_column(String(120), default="", server_default="")
    edition: Mapped[str] = mapped_column(String(80), default="", server_default="")
    chapter: Mapped[str] = mapped_column(String(200), default="", server_default="")
    path: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    path_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    kind: Mapped[str] = mapped_column(String(40), default="", server_default="", index=True)
    group: Mapped[str] = mapped_column(String(60), default="", server_default="")
    subtitle: Mapped[str] = mapped_column(String(300), default="", server_default="")
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    part: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    parts: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    player_safe: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    ref: Mapped[str | None] = mapped_column(String(200))
    # room for a future embedding (no extension, provider or API today)
    embedding: Mapped[list[float] | None] = mapped_column(JSONB)
    search: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed(RULES_CHUNK_SEARCH_SQL, persisted=True)
    )


# ---------------------------------------------------------------------------------------------
# Travel system (0068): book and campaign travel tables, journeys, their legs and steps. DM only.
TRAVEL_TABLE_KINDS = ("book", "campaign")
TRAVEL_TERRAINS = (
    "arctic",
    "coastal",
    "desert",
    "forest",
    "grassland",
    "hill",
    "mountain",
    "swamp",
    "underdark",
    "urban",
    "waterborne",
)
TRAVEL_PACES = ("slow", "normal", "fast")
JOURNEY_STATUSES = ("active", "arrived", "abandoned")
JOURNEY_LEG_STATUSES = ("planned", "current", "done")
JOURNEY_STEP_KINDS = (
    "morning",
    "navigation",
    "foraging",
    "encounter",
    "obstacle",
    "discovery",
    "event",
    "nothing",
    "arrival",
    "end_of_march",
    "forced_march",
    "exposure",
    "camp",
    "night",
    "rest",
    "summary",
    "tracking",
    "note",
    "supplies",
    "exhaustion",
)
JOURNEY_STEP_STATUSES = ("open", "done", "skipped")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


class TravelTable(Base):
    """One imported travel file (`import-travel`): book rules data or the DM's own tables."""

    __tablename__ = "travel_tables"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_in(TRAVEL_TABLE_KINDS)})", name="ck_travel_tables_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    source_file: Mapped[str] = mapped_column(String(255), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )


class Journey(Base):
    """A journey the DM plays day by day on `/mj/voyages/{id}`."""

    __tablename__ = "journeys"
    __table_args__ = (
        CheckConstraint(f"status IN ({_in(JOURNEY_STATUSES)})", name="ck_journeys_status"),
        CheckConstraint("day >= 1", name="ck_journeys_day"),
        CheckConstraint(
            "world_day_start IS NULL OR world_day_start >= 1", name="ck_journeys_world_day_start"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(10), default="active", server_default="active")
    origin_place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    destination_place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    origin_text: Mapped[str] = mapped_column(String(200), default="", server_default="")
    destination_text: Mapped[str] = mapped_column(String(200), default="", server_default="")
    day: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    miles_done: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    party: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    supplies: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 0070: the campaign day (Here and Now clock) on which journey day 1 dawned; set when the
    # present first follows this journey (`present.follow_journey`).
    world_day_start: Mapped[int | None] = mapped_column(Integer)

    origin_place: Mapped["Place | None"] = relationship(foreign_keys=[origin_place_id])
    destination_place: Mapped["Place | None"] = relationship(foreign_keys=[destination_place_id])
    legs: Mapped[list["JourneyLeg"]] = relationship(
        back_populates="journey",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="JourneyLeg.position",
    )
    steps: Mapped[list["JourneyStep"]] = relationship(
        back_populates="journey",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="JourneyStep.position",
    )


class JourneyLeg(Base):
    __tablename__ = "journey_legs"
    __table_args__ = (
        UniqueConstraint("journey_id", "position", name="uq_journey_legs_position"),
        CheckConstraint(f"terrain IN ({_in(TRAVEL_TERRAINS)})", name="ck_journey_legs_terrain"),
        CheckConstraint("miles > 0", name="ck_journey_legs_miles"),
        CheckConstraint(f"pace IN ({_in(TRAVEL_PACES)})", name="ck_journey_legs_pace"),
        CheckConstraint(f"status IN ({_in(JOURNEY_LEG_STATUSES)})", name="ck_journey_legs_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    journey_id: Mapped[int] = mapped_column(
        ForeignKey("journeys.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(120), default="", server_default="")
    terrain: Mapped[str] = mapped_column(String(12))
    miles: Mapped[float] = mapped_column(Float)
    pace: Mapped[str] = mapped_column(String(6), default="normal", server_default="normal")
    road: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    altitude_high: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    hidden_destination: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    downstream: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    water_available: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    vehicle: Mapped[str] = mapped_column(String(40), default="", server_default="")
    region_place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    end_place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL"), index=True
    )
    end_text: Mapped[str] = mapped_column(String(200), default="", server_default="")
    delay_percent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    miles_done: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    status: Mapped[str] = mapped_column(String(8), default="planned", server_default="planned")
    forage: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    navigated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    journey: Mapped[Journey] = relationship(back_populates="legs")
    region_place: Mapped["Place | None"] = relationship(foreign_keys=[region_place_id])
    end_place: Mapped["Place | None"] = relationship(foreign_keys=[end_place_id])

    @property
    def length(self) -> float:
        """Miles to cover: the planned miles lengthened by the navigation delays."""
        return self.miles * (1 + self.delay_percent / 100)


class JourneyStep(Base):
    __tablename__ = "journey_steps"
    __table_args__ = (
        UniqueConstraint("journey_id", "position", name="uq_journey_steps_position"),
        CheckConstraint(f"kind IN ({_in(JOURNEY_STEP_KINDS)})", name="ck_journey_steps_kind"),
        CheckConstraint(
            f"status IN ({_in(JOURNEY_STEP_STATUSES)})", name="ck_journey_steps_status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    journey_id: Mapped[int] = mapped_column(
        ForeignKey("journeys.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    day: Mapped[int] = mapped_column(Integer)
    hour: Mapped[float | None] = mapped_column(Float)
    leg_id: Mapped[int | None] = mapped_column(
        ForeignKey("journey_legs.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    status: Mapped[str] = mapped_column(String(8), default="done", server_default="done")
    outcome: Mapped[str] = mapped_column(String(10), default="", server_default="")
    rolled_by: Mapped[str] = mapped_column(String(8), default="", server_default="")
    encounter_id: Mapped[int | None] = mapped_column(
        ForeignKey("encounters.id", ondelete="SET NULL"), index=True
    )
    undo: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    journey: Mapped[Journey] = relationship(back_populates="steps")


# --- Here and Now: the party's present and its footprints ----------------------------------------

# 0069 (`app/services/here/present.py`): the seven parts of a campaign day, in order.
DAY_PARTS = ("dawn", "morning", "midday", "afternoon", "dusk", "evening", "night")
# What put the party at a place: the DM's « Move To », or a confirmed suggestion (0070) from the
# Display, a scene sent to it, a battle started or a journey's arrival.
FOOTPRINT_SOURCES = ("move", "display", "scene", "battle", "journey")
SUGGESTION_SOURCES = FOOTPRINT_SOURCES[1:]


class CampaignPresent(Base):
    """Single row (id = 1, 0069): where and when the party is now. DM only."""

    __tablename__ = "campaign_present"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_campaign_present_single"),
        CheckConstraint("day >= 1", name="ck_campaign_present_day"),
        CheckConstraint(f"part IN ({_in(DAY_PARTS)})", name="ck_campaign_present_part"),
        CheckConstraint("episode IS NULL OR episode >= 1", name="ck_campaign_present_episode"),
        CheckConstraint(
            f"suggested_source IN ('', {_in(SUGGESTION_SOURCES)})",
            name="ck_campaign_present_suggested_source",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL", name="fk_campaign_present_place_id")
    )
    place_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    day: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    part: Mapped[str] = mapped_column(String(10), default="morning", server_default="morning")
    clock_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # « Episode in Play », set by the DM on `/mj/ici`; copied on every footprint.
    episode: Mapped[int | None] = mapped_column(Integer)
    # 0070: a move an action proposed (« We Are Here / Not Now » bar), never applied by itself.
    suggested_place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL", name="fk_campaign_present_suggested_place_id")
    )
    suggested_source: Mapped[str] = mapped_column(String(10), default="", server_default="")
    suggested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 0070: the journey whose days the clock follows (Travel drives the clock while linked).
    journey_id: Mapped[int | None] = mapped_column(
        ForeignKey("journeys.id", ondelete="SET NULL", name="fk_campaign_present_journey_id")
    )
    # 0071: the DM switch « Show the time and place to players » (phones and the idle TV); OFF
    # by default. The label they get is owned by `present.player_line`.
    show_players: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )


class PartyFootprint(Base):
    """One place the party stood in (0069), with the campaign moment it arrived."""

    __tablename__ = "party_footprints"
    __table_args__ = (
        CheckConstraint(f"part IN ({_in(DAY_PARTS)})", name="ck_party_footprints_part"),
        CheckConstraint(f"source IN ({_in(FOOTPRINT_SOURCES)})", name="ck_party_footprints_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL", name="fk_party_footprints_place_id"),
        index=True,
    )
    # A snapshot: a deleted place still reads.
    place_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    day: Mapped[int] = mapped_column(Integer)
    part: Mapped[str] = mapped_column(String(10))
    episode: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(10), default="move", server_default="move")
    arrived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), index=True
    )


# --- Here and Now: threads and clocks (0072, `app/services/here/threads.py`) ----------------------

# What a thread is (labels in `threads.KIND_LABELS`): a faction's plan, a deadline, a festival or a
# plot thread. A clock is a thread with steps; a thread may be a status line alone.
THREAD_KINDS = ("faction", "deadline", "festival", "thread")
# The DM's answer to a step (the only thing stored about it): « came due » is never stored, it is
# computed at render time from the campaign clock.
THREAD_STEP_STATES = ("waiting", "happened", "skipped")


class WorldThread(Base):
    """A background plot the DM keeps in view on State of Play (0072). Imported only
    (`import-threads`, `source/threads/*.toml`); DM only for good: no visibility column."""

    __tablename__ = "world_threads"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_in(THREAD_KINDS)})", name="ck_world_threads_kind"),
        CheckConstraint(
            "as_of_episode IS NULL OR as_of_episode >= 1", name="ck_world_threads_as_of_episode"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(12))
    # The DM's status line and the episode it was written for (« as of Episode 2 »).
    status: Mapped[str] = mapped_column(Text, default="", server_default="")
    as_of_episode: Mapped[int | None] = mapped_column(Integer)
    organisation_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "organisations.id", ondelete="SET NULL", name="fk_world_threads_organisation_id"
        ),
        index=True,
    )
    place_id: Mapped[int | None] = mapped_column(
        ForeignKey("places.id", ondelete="SET NULL", name="fk_world_threads_place_id"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_file: Mapped[str] = mapped_column(String(255), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )

    organisation: Mapped[Organisation | None] = relationship()
    place: Mapped[Place | None] = relationship()
    steps: Mapped[list["WorldThreadStep"]] = relationship(
        back_populates="thread",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="WorldThreadStep.position",
    )


class WorldThreadStep(Base):
    """One step of a thread (0072): its text is the DM's (required: a step with no text cannot
    exist, so it can never fire). A dated step comes due when the clock reaches `due_day` /
    `due_part`; an undated one is counted, the DM ticks it. `state`, `settled_at` and `event_id`
    are the DM's answer, kept by every re-import."""

    __tablename__ = "world_thread_steps"
    __table_args__ = (
        UniqueConstraint("thread_id", "position", name="uq_world_thread_steps_thread_id_position"),
        CheckConstraint(
            "(due_day IS NULL) = (due_part IS NULL) AND (due_day IS NULL OR due_day >= 1)",
            name="ck_world_thread_steps_due",
        ),
        CheckConstraint(
            f"due_part IS NULL OR due_part IN ({_in(DAY_PARTS)})",
            name="ck_world_thread_steps_due_part",
        ),
        CheckConstraint(
            f"state IN ({_in(THREAD_STEP_STATES)})", name="ck_world_thread_steps_state"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    thread_id: Mapped[int] = mapped_column(
        ForeignKey("world_threads.id", ondelete="CASCADE", name="fk_world_thread_steps_thread_id"),
        index=True,
    )
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    due_day: Mapped[int | None] = mapped_column(Integer)
    due_part: Mapped[str | None] = mapped_column(String(10))
    state: Mapped[str] = mapped_column(String(10), default="waiting", server_default="waiting")
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The chronology event this step was filed as (`CLK-<id>`); the event outlives the step.
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("timeline_events.id", ondelete="SET NULL", name="fk_world_thread_steps_event_id")
    )

    thread: Mapped[WorldThread] = relationship(back_populates="steps")
