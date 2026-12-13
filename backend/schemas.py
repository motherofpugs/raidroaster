from typing import Annotated

from pydantic import (
    AliasPath,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from backend.models import RaidStatus
from core.roster import BenchReason, Requirements, Role, validate_requirements

ItemLevel = Annotated[int, Field(ge=0, le=10_000)]
Headcount = Annotated[int, Field(ge=0, le=40)]


class InputModel(BaseModel):
    """Közös beállítások, levágja a szóközöket, és elutasítja az ismeretlen mezőket."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class CharacterCreate(InputModel):
    """Új karakter adatai."""

    player_id: int
    name: str = Field(min_length=1, max_length=50)
    role: Role
    item_level: ItemLevel


class CharacterUpdate(InputModel):
    """Csak az item level módosítható."""

    item_level: ItemLevel


class RaidCreate(InputModel):
    """Új raid adatai, az időpontnak időzónát is tartalmaznia kell."""

    name: str = Field(min_length=1, max_length=100)
    scheduled_at: AwareDatetime
    tanks: Headcount
    healers: Headcount
    dps: Headcount
    min_item_level: ItemLevel

    @model_validator(mode="after")
    def check_requirements(self):
        """Ugyanazt az ellenőrzést használja, mint a szabály."""
        validate_requirements(
            Requirements(self.tanks, self.healers, self.dps, self.min_item_level)
        )
        return self


class SignupCreate(InputModel):
    """Jelentkezés egy karakterrel."""

    character_id: int


class OutputModel(BaseModel):
    """ORM-objektumból is felépíthető válasz."""

    model_config = ConfigDict(from_attributes=True)


class CharacterOut(OutputModel):
    """Egy karakter a játékosa nevével."""

    id: int
    player_id: int
    player_name: str = Field(validation_alias=AliasPath("player", "name"))
    name: str
    role: Role
    item_level: int


class RaidOut(OutputModel):
    """Egy raid adatai."""

    id: int
    name: str
    scheduled_at: AwareDatetime
    tanks: int
    healers: int
    dps: int
    min_item_level: int
    status: RaidStatus


class SignupOut(OutputModel):
    """Egy rögzített jelentkezés."""

    id: int
    raid_id: int
    player_id: int
    character_id: int
    signed_up_at: AwareDatetime


class RosterMemberOut(BaseModel):
    """Egy jelentkező az összeállításban.

    A bench_reason csak a padon lévőknél van kitöltve.
    """

    character_id: int
    character_name: str
    player_name: str
    role: Role
    item_level: int
    benched_count: int
    bench_reason: BenchReason | None = None


class RosterOut(BaseModel):
    """Egy raid összeállítása."""

    raid: RaidOut
    can_start: bool
    selected: list[RosterMemberOut]
    benched: list[RosterMemberOut]
    missing: dict[Role, int]


class AttendanceOut(OutputModel):
    """Egy játékos részvétele a lezárt raideken."""

    player_id: int
    player_name: str
    selected: int
    benched_role_full: int
    benched_low_item_level: int
