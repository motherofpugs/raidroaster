import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import load_settings, setup_logging
from backend.database import SessionLocal, init_db
from backend.models import Character, Player, Raid, RaidStatus, Signup
from backend.repository import add_roster_entries, load_candidates, to_requirements
from core.roster import Role, build_roster

logger = logging.getLogger(__name__)

# játékos, karakter, szerep, item level
MAIN_CHARACTERS = [
    ("Anna", "Ironwall", Role.TANK, 628),
    ("Bence", "Stonehide", Role.TANK, 622),
    ("Csilla", "Oakshield", Role.TANK, 615),
    ("Dani", "Lightwell", Role.HEALER, 625),
    ("Emma", "Mistcaller", Role.HEALER, 619),
    ("Feri", "Moonpetal", Role.HEALER, 612),
    ("Gina", "Dawnsong", Role.HEALER, 608),
    ("Hugo", "Frostbyte", Role.DPS, 635),
    ("Ivett", "Shadowfang", Role.DPS, 632),
    ("Janka", "Emberclaw", Role.DPS, 630),
    ("Kristof", "Windarrow", Role.DPS, 627),
    ("Lili", "Voidwhisper", Role.DPS, 624),
    ("Marci", "Bladedancer", Role.DPS, 621),
    ("Nora", "Starfall", Role.DPS, 618),
    ("Oliver", "Thunderfist", Role.DPS, 616),
    ("Petra", "Hexweaver", Role.DPS, 613),
    ("Robi", "Grimshot", Role.DPS, 610),
    ("Sari", "Flamekiss", Role.DPS, 607),
    ("Tomi", "Nightblade", Role.DPS, 604),
    ("Vera", "Rookiebolt", Role.DPS, 590),
]
ALT_CHARACTERS = [
    ("Anna", "Softpaw", Role.DPS, 606),
    ("Dani", "Sunstrike", Role.DPS, 603),
    ("Hugo", "Coldguard", Role.TANK, 605),
    ("Lili", "Dreamleaf", Role.HEALER, 602),
    ("Petra", "Bonebrew", Role.HEALER, 598),
]
# időpont és a távol maradó playerek
LOCKED_RAIDS = [
    (datetime(2026, 11, 11, 19, 0, tzinfo=UTC), set()),
    (datetime(2026, 11, 18, 19, 0, tzinfo=UTC), set()),
    (datetime(2026, 11, 25, 19, 0, tzinfo=UTC), {"Hugo", "Ivett"}),
]
# két healer hiányzik, így a nyitott raid még nem indítható
OPEN_RAID = (datetime(2027, 1, 13, 19, 0, tzinfo=UTC), {"Feri", "Gina"})


def add_guild(session: Session) -> list[Character]:
    """Felveszi a játékosokat, és visszaadja a fő karaktereket."""
    players = {name: Player(name=name) for name, *_ in MAIN_CHARACTERS}
    characters = [
        Character(player=players[player], name=name, role=role, item_level=item_level)
        for player, name, role, item_level in MAIN_CHARACTERS + ALT_CHARACTERS
    ]
    session.add_all(characters)
    session.flush()
    return characters[: len(MAIN_CHARACTERS)]


def add_raid(
    session: Session,
    name: str,
    scheduled_at: datetime,
    absent: set[str],
    characters: list[Character],
) -> Raid:
    """Nyitott raidet vesz fel, a távol maradókon kívül mindenkit jelentkeztet."""
    raid = Raid(
        name=name,
        scheduled_at=scheduled_at,
        tanks=2,
        healers=3,
        dps=8,
        min_item_level=600,
    )
    session.add(raid)
    session.flush()
    first_signup = scheduled_at - timedelta(days=60)
    session.add_all(
        Signup(
            raid_id=raid.id,
            player_id=character.player_id,
            character_id=character.id,
            signed_up_at=first_signup + timedelta(minutes=index),
        )
        for index, character in enumerate(characters)
        if character.player.name not in absent
    )
    session.flush()
    return raid


def seed(session: Session) -> bool:
    """Betölti a mintaadatot; ha már van játékos, nem csinál semmit."""
    if session.scalar(select(Player.id).limit(1)) is not None:
        logger.info("Már van adat, a mintaadat betöltése kimarad.")
        return False

    characters = add_guild(session)
    for number, (scheduled_at, absent) in enumerate(LOCKED_RAIDS, start=1):
        raid = add_raid(
            session, f"Guild raid #{number}", scheduled_at, absent, characters
        )
        result = build_roster(to_requirements(raid), load_candidates(session, raid))
        add_roster_entries(session, raid, result)
        session.flush()

    add_raid(session, "Guild raid #4", *OPEN_RAID, characters)
    session.commit()
    logger.info("A mintaadat betöltve.")
    return True


def print_open_raids(session: Session) -> None:
    """Kiírja a nyitott raidek várható összeállítását."""
    names = {c.id: c.name for c in session.scalars(select(Character))}
    for raid in session.scalars(select(Raid).where(Raid.status == RaidStatus.OPEN)):
        result = build_roster(to_requirements(raid), load_candidates(session, raid))
        print(f"\n{raid.name} (indítható: {'igen' if result.can_start else 'nem'})")
        for c in result.selected:
            name = names[c.character_id]
            print(f"  + {name:<12} {c.item_level}  pad: {c.benched_count}")
        for b in result.benched:
            c = b.candidate
            print(
                f"  - {names[c.character_id]:<12} {c.item_level}  "
                f"pad: {c.benched_count}  {b.reason.value}"
            )
        print("  hiány:", {role.value: n for role, n in result.missing.items() if n})


def main() -> None:
    """Táblák létrehozása, betöltés és gyors ellenőrzés."""
    setup_logging(load_settings().log_level)
    init_db()
    with SessionLocal() as session:
        seed(session)
        print_open_raids(session)


if __name__ == "__main__":
    main()
