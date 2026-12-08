import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.models import Character, Player, Raid, RaidStatus, Signup
from backend.repository import (
    add_roster_entries,
    load_candidates,
    load_saved_result,
    to_requirements,
)
from core.roster import RosterResult, build_roster

logger = logging.getLogger(__name__)


class NotFoundError(Exception):
    """A keresett rekord nem létezik."""


class ConflictError(Exception):
    """A művelet ütközik a jelenlegi állapottal."""


@dataclass(frozen=True)
class RosterView:
    """Egy raid összeállítása a megjelenítéshez szükséges karakterekkel."""

    raid: Raid
    result: RosterResult
    characters: dict[int, Character]


def commit_or_conflict(session: Session, message: str) -> None:
    """Véglegesít, ha az adatbázis elutasítja, visszagörget és ConflictErrort dob."""
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise ConflictError(message) from error


class CharacterService:
    """A karakterek kezelése."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_all(self) -> Sequence[Character]:
        """Az összes karakter név szerint."""
        return self._session.scalars(
            select(Character)
            .options(selectinload(Character.player))
            .order_by(Character.name)
        ).all()

    def create(self, **data) -> Character:
        """Új karaktert vesz fel egy meglévő játékoshoz."""
        if self._session.get(Player, data["player_id"]) is None:
            raise NotFoundError("Nincs ilyen játékos.")
        character = Character(**data)
        self._session.add(character)
        commit_or_conflict(self._session, "Már van ilyen nevű karakter.")
        logger.info("Új karakter: %s", character.id)
        return character

    def update_item_level(self, character_id: int, item_level: int) -> Character:
        """Átírja a karakter item leveljét."""
        character = self._session.get(Character, character_id)
        if character is None:
            raise NotFoundError("Nincs ilyen karakter.")
        character.item_level = item_level
        self._session.commit()
        return character


class RosterService:
    """A raidek, a jelentkezések és az összeállítás kezelése."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_raids(self) -> Sequence[Raid]:
        """Az összes raid, a legkésőbbi elöl."""
        return self._session.scalars(
            select(Raid).order_by(Raid.scheduled_at.desc())
        ).all()

    def create_raid(self, **data) -> Raid:
        """Új, nyitott raidet vesz fel."""
        raid = Raid(**data)
        self._session.add(raid)
        self._session.commit()
        logger.info("Új raid: %s", raid.id)
        return raid

    def signup(self, raid_id: int, character_id: int) -> Signup:
        """Jelentkezést rögzít egy nyitott raidre."""
        raid = self._get_open_raid(raid_id)
        character = self._session.get(Character, character_id)
        if character is None:
            raise NotFoundError("Nincs ilyen karakter.")
        signup = Signup(
            raid_id=raid.id,
            player_id=character.player_id,
            character_id=character.id,
            signed_up_at=datetime.now(timezone.utc),
        )
        self._session.add(signup)
        commit_or_conflict(self._session, "Ez a játékos már jelentkezett erre a raidre")
        logger.info("Jelentkezés: raid=%s karakter=%s", raid_id, character_id)
        return signup

    def preview(self, raid_id: int) -> RosterView:
        """Nyitott raidnél kiszámolja, lezártnál visszaolvassa az összeállítást."""
        raid = self._get_raid(raid_id)
        if raid.status == RaidStatus.LOCKED:
            return self._to_view(raid, load_saved_result(self._session, raid))
        return self._to_view(raid, self._calculate(raid))

    def lock(self, raid_id: int) -> RosterView:
        """Elmenti az összeállítást és lezárja a raidet, egy tranzakcióban."""
        raid = self._get_open_raid(raid_id)
        result = self._calculate(raid)
        if not result.can_start:
            raise ConflictError("A raid nem zárható le, mert hiányzik valamelyik role.")
        add_roster_entries(self._session, raid, result)
        commit_or_conflict(self._session, "A raidet közben már lezárták")
        logger.info("Raid lezárva: %s", raid_id)
        return self._to_view(raid, result)

    def _get_raid(self, raid_id: int, *, for_update: bool = False) -> Raid:
        raid = self._session.get(Raid, raid_id, with_for_update=for_update)
        if raid is None:
            raise NotFoundError("Nincs ilyen raid.")
        return raid

    def _get_open_raid(self, raid_id: int) -> Raid:
        # zárolja a sort, hogy lezárás közben ne jöhessen új jelentkezés
        raid = self._get_raid(raid_id, for_update=True)
        if raid.status == RaidStatus.LOCKED:
            raise ConflictError("Ez a raid már le van zárva.")
        return raid

    def _calculate(self, raid: Raid) -> RosterResult:
        return build_roster(to_requirements(raid), load_candidates(self._session, raid))

    def _to_view(self, raid: Raid, result: RosterResult) -> RosterView:
        characters = self._session.scalars(
            select(Character)
            .join(Signup, Signup.character_id == Character.id)
            .where(Signup.raid_id == raid.id)
            .options(selectinload(Character.player))
        )
        return RosterView(raid, result, {c.id: c for c in characters})
