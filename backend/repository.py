from collections.abc import Sequence

from sqlalchemy import Row, case, func, select
from sqlalchemy.orm import Session, selectinload

from backend.models import Player, Raid, RaidStatus, RosterEntry, Signup
from core.roster import (
    BenchedCandidate,
    BenchReason,
    Candidate,
    Requirements,
    Role,
    RosterResult,
)

BENCH_WINDOW = 3


def to_requirements(raid: Raid) -> Requirements:
    """A raid igényeit a szabály bemenetévé alakítja."""
    return Requirements(raid.tanks, raid.healers, raid.dps, raid.min_item_level)


def count_recent_benches(session: Session, raid: Raid) -> dict[int, int]:
    """Játékosonként megszámolja a padozásokat a raid előtti utolsó lezárt raideken.
    Csak a helyhiány miatti padozás számít, az alacsony item level nem."""
    recent_raids = (
        select(Raid.id)
        .where(Raid.status == RaidStatus.LOCKED, Raid.scheduled_at < raid.scheduled_at)
        .order_by(Raid.scheduled_at.desc(), Raid.id.desc())
        .limit(BENCH_WINDOW)
    )
    rows = session.execute(
        select(RosterEntry.player_id, func.count())
        .where(
            RosterEntry.raid_id.in_(recent_raids),
            RosterEntry.bench_reason == BenchReason.ROLE_FULL,
        )
        .group_by(RosterEntry.player_id)
    )
    return {player_id: count for player_id, count in rows}


def load_candidates(session: Session, raid: Raid) -> list[Candidate]:
    """Betölti a raid jelentkezőit a szabály bemeneteként."""
    benches = count_recent_benches(session, raid)
    signups = session.scalars(
        select(Signup)
        .where(Signup.raid_id == raid.id)
        .options(selectinload(Signup.character))
        .order_by(Signup.id)
    )
    return [
        Candidate(
            character_id=signup.character_id,
            player_id=signup.player_id,
            role=signup.character.role,
            item_level=signup.character.item_level,
            signed_up_at=signup.signed_up_at,
            benched_count=benches.get(signup.player_id, 0),
        )
        for signup in signups
    ]


def add_roster_entries(session: Session, raid: Raid, result: RosterResult) -> None:
    """Rögzíti a döntést és lezárja a raidet."""
    decisions = [(c, None) for c in result.selected]
    decisions += [(b.candidate, b.reason) for b in result.benched]
    session.add_all(
        RosterEntry(
            raid_id=raid.id,
            player_id=candidate.player_id,
            character_id=candidate.character_id,
            bench_reason=reason,
        )
        for candidate, reason in decisions
    )
    raid.status = RaidStatus.LOCKED


def load_saved_result(session: Session, raid: Raid) -> RosterResult:
    """Egy lezárt raid elmentett döntéseit olvassa vissza, újraszámolás nélkül."""
    reasons = {
        entry.character_id: entry.bench_reason
        for entry in session.scalars(
            select(RosterEntry).where(RosterEntry.raid_id == raid.id)
        )
    }
    candidates = load_candidates(session, raid)
    selected = tuple(c for c in candidates if reasons[c.character_id] is None)
    benched = tuple(
        BenchedCandidate(c, reason)
        for c in candidates
        if (reason := reasons[c.character_id]) is not None
    )
    requirements = to_requirements(raid)
    missing = {
        role: requirements.needed(role) - sum(c.role == role for c in selected)
        for role in Role
    }
    return RosterResult(selected, benched, missing)


def load_attendance(session: Session) -> Sequence[Row]:
    """Játékosonként összesíti a lezárt raidek döntéseit."""

    def count_when(condition):
        return func.count(case((condition, 1)))

    return session.execute(
        select(
            Player.id.label("player_id"),
            Player.name.label("player_name"),
            count_when(
                RosterEntry.id.is_not(None) & RosterEntry.bench_reason.is_(None)
            ).label("selected"),
            count_when(RosterEntry.bench_reason == BenchReason.ROLE_FULL).label(
                "benched_role_full"
            ),
            count_when(RosterEntry.bench_reason == BenchReason.LOW_ITEM_LEVEL).label(
                "benched_low_item_level"
            ),
        )
        .outerjoin(RosterEntry, RosterEntry.player_id == Player.id)
        .group_by(Player.id, Player.name)
        .order_by(Player.name)
    ).all()
