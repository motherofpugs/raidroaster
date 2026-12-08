from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class Role(str, Enum):
    TANK = "tank"
    HEALER = "healer"
    DPS = "dps"


class BenchReason(str, Enum):
    LOW_ITEM_LEVEL = "low_item_level"
    ROLE_FULL = "role_full"


@dataclass(frozen=True)
class Requirements:
    tanks: int
    healers: int
    dps: int
    min_item_level: int

    def needed(self, role: Role) -> int:
        """Hány embert kell a raidre az adott rolera"""
        return {Role.TANK: self.tanks, Role.HEALER: self.healers, Role.DPS: self.dps}[
            role
        ]


@dataclass(frozen=True)
class Candidate:
    character_id: int
    player_id: int
    role: Role
    item_level: int
    signed_up_at: datetime
    benched_count: int = 0


@dataclass(frozen=True)
class BenchedCandidate:
    candidate: Candidate
    reason: BenchReason


@dataclass(frozen=True)
class RosterResult:
    selected: tuple[Candidate, ...]
    benched: tuple[BenchedCandidate, ...]
    missing: dict[Role, int]

    @property
    def can_start(self) -> bool:
        """Akkor indítható a raid, ha minden roleból van elég"""
        return not any(self.missing.values())


def validate_requirements(requirements: Requirements) -> None:
    """ValueError, ha az igények nem jók"""
    counts = [requirements.needed(role) for role in Role]
    if any(count < 0 for count in counts):
        raise ValueError("A létszám nem lehet negatív")
    if sum(counts) == 0:
        raise ValueError("Legalább egy szerepre kell igény")
    if requirements.min_item_level < 0:
        raise ValueError("A minimum item level nem lehet negatív")


def split_by_item_level(
    candidates: list[Candidate], min_item_level: int
) -> tuple[list[Candidate], list[Candidate]]:
    """jelentkezők válogatása"""
    eligible = [c for c in candidates if c.item_level >= min_item_level]
    rejected = [c for c in candidates if c.item_level < min_item_level]
    return eligible, rejected


def rank_key(candidate: Candidate) -> tuple[int, int, datetime, int]:
    """kisebb kulcsú kerül előrébb"""
    return (
        -candidate.benched_count,
        -candidate.item_level,
        candidate.signed_up_at,
        candidate.character_id,
    )


def build_roster(
    requirements: Requirements, candidates: list[Candidate]
) -> RosterResult:
    """minimum item level alattiak kiesnek, az kap előnyt, aki többször volt padon, utána magasabb item level, korábbi jelentkezés és kisebb azonosító dönti el"""
    validate_requirements(requirements)
    eligible, rejected = split_by_item_level(candidates, requirements.min_item_level)

    selected: list[Candidate] = []
    benched = [BenchedCandidate(c, BenchReason.LOW_ITEM_LEVEL) for c in rejected]
    missing: dict[Role, int] = {}
    for role in Role:
        needed = requirements.needed(role)
        ranked = sorted((c for c in eligible if c.role == role), key=rank_key)
        selected.extend(ranked[:needed])
        benched.extend(
            BenchedCandidate(c, BenchReason.ROLE_FULL) for c in ranked[needed:]
        )
        missing[role] = max(0, needed - len(ranked))

    return RosterResult(tuple(selected), tuple(benched), missing)
