from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from core.roster import BenchReason, Role


class RaidStatus(StrEnum):
    """Nyitott raidre lehet jelentkezni, lezártra nem."""

    OPEN = "open"
    LOCKED = "locked"


class UtcDateTime(TypeDecorator):
    """UTC-ben tárol, és időzónás értéket ad vissza SQLite-ból is."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """Mentés előtt UTC-re váltja az időpontot."""
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Az időpontnak időzónát is tartalmaznia kell")
        return value.astimezone(UTC)

    def process_result_value(self, value, dialect):
        """Olvasáskor időzónás UTC időpontot ad vissza."""
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class Base(DeclarativeBase):
    """A modellek közös őse."""


class Player(Base):
    """Guildtag, több karaktere is lehet."""

    __tablename__ = "players"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    characters: Mapped[list["Character"]] = relationship(back_populates="player")


class Character(Base):
    """Egy játékos karaktere."""

    __tablename__ = "characters"
    __table_args__ = (
        CheckConstraint("item_level >= 0", name="ck_character_item_level"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    name: Mapped[str] = mapped_column(String(50), unique=True)
    role: Mapped[Role] = mapped_column(SqlEnum(Role, native_enum=False))
    item_level: Mapped[int]
    player: Mapped[Player] = relationship(back_populates="characters")


class Raid(Base):
    """Egy raid az igényeivel és az állapotával."""

    __tablename__ = "raids"
    __table_args__ = (
        CheckConstraint(
            "tanks >= 0 AND healers >= 0 AND dps >= 0 AND tanks + healers + dps > 0",
            name="ck_raid_counts",
        ),
        CheckConstraint("min_item_level >= 0", name="ck_raid_min_item_level"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    scheduled_at: Mapped[datetime] = mapped_column(UtcDateTime)
    tanks: Mapped[int]
    healers: Mapped[int]
    dps: Mapped[int]
    min_item_level: Mapped[int]
    status: Mapped[RaidStatus] = mapped_column(
        SqlEnum(RaidStatus, native_enum=False), default=RaidStatus.OPEN
    )
    signups: Mapped[list["Signup"]] = relationship(back_populates="raid")
    entries: Mapped[list["RosterEntry"]] = relationship(back_populates="raid")


class Signup(Base):
    """Jelentkezés egy raidre, játékosonként raidenként csak egy."""

    __tablename__ = "signups"
    __table_args__ = (
        UniqueConstraint("raid_id", "player_id", name="uq_signup_raid_player"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raid_id: Mapped[int] = mapped_column(ForeignKey("raids.id"))
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id"))
    signed_up_at: Mapped[datetime] = mapped_column(UtcDateTime)
    raid: Mapped[Raid] = relationship(back_populates="signups")
    character: Mapped[Character] = relationship()


class RosterEntry(Base):
    """A lezárt raid végleges döntése egy jelentkezőről."""

    __tablename__ = "roster_entries"
    __table_args__ = (
        UniqueConstraint("raid_id", "player_id", name="uq_entry_raid_player"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raid_id: Mapped[int] = mapped_column(ForeignKey("raids.id"))
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id"))
    # None = bekerült, különben a kimaradás oka
    bench_reason: Mapped[BenchReason | None] = mapped_column(
        SqlEnum(BenchReason, native_enum=False)
    )
    raid: Mapped[Raid] = relationship(back_populates="entries")
    character: Mapped[Character] = relationship()
