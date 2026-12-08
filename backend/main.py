import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import load_settings, setup_logging
from backend.database import engine, get_session, init_db
from backend.repository import load_attendance
from backend.schemas import (
    AttendanceOut,
    CharacterCreate,
    CharacterOut,
    CharacterUpdate,
    RaidCreate,
    RaidOut,
    RosterMemberOut,
    RosterOut,
    SignupCreate,
    SignupOut,
)
from backend.services import (
    CharacterService,
    ConflictError,
    NotFoundError,
    RosterService,
    RosterView,
)
from core.roster import BenchReason, Candidate

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """Induláskor létrehozza a hiányzó táblákat, leálláskor lezárja a kapcsolatokat."""
    setup_logging(load_settings().log_level)
    init_db()
    logger.info("A backend elindult.")
    yield
    engine.dispose()


app = FastAPI(title="RaidRoster API", lifespan=lifespan)


def require_writable() -> None:
    """Karbantartás alatt minden írást elutasít."""
    if load_settings().maintenance_mode:
        raise HTTPException(503, "Karbantartás miatt most nem lehet módosítani.")


def get_character_service(
    session: Annotated[Session, Depends(get_session)],
) -> CharacterService:
    """Kérésenként új szolgáltatást ad."""
    return CharacterService(session)


def get_roster_service(
    session: Annotated[Session, Depends(get_session)],
) -> RosterService:
    """Kérésenként új szolgáltatást ad."""
    return RosterService(session)


Characters = Annotated[CharacterService, Depends(get_character_service)]
Rosters = Annotated[RosterService, Depends(get_roster_service)]
WRITE = [Depends(require_writable)]


@app.exception_handler(NotFoundError)
def handle_not_found(_request: Request, error: NotFoundError) -> JSONResponse:
    """Hiányzó rekord: 404."""
    return JSONResponse({"detail": str(error)}, status_code=404)


@app.exception_handler(ConflictError)
def handle_conflict(request: Request, error: ConflictError) -> JSONResponse:
    """Ütközés: 409."""
    logger.warning("Ütközés: %s %s: %s", request.method, request.url.path, error)
    return JSONResponse({"detail": str(error)}, status_code=409)


@app.exception_handler(SQLAlchemyError)
def handle_database_error(request: Request, error: SQLAlchemyError) -> JSONResponse:
    """Váratlan adatbázishiba: 500, a részletek csak a naplóba kerülnek."""
    logger.error(
        "Adatbázishiba: %s %s", request.method, request.url.path, exc_info=error
    )
    return JSONResponse({"detail": "Adatbázishiba történt."}, status_code=500)


def to_roster_out(view: RosterView) -> RosterOut:
    """A szabály eredményét API-válasszá alakítja."""

    def member(
        candidate: Candidate, reason: BenchReason | None = None
    ) -> RosterMemberOut:
        character = view.characters[candidate.character_id]
        return RosterMemberOut(
            character_id=character.id,
            character_name=character.name,
            player_name=character.player.name,
            role=candidate.role,
            item_level=candidate.item_level,
            benched_count=candidate.benched_count,
            bench_reason=reason,
        )

    return RosterOut(
        raid=RaidOut.model_validate(view.raid),
        can_start=view.result.can_start,
        selected=[member(c) for c in view.result.selected],
        benched=[member(b.candidate, b.reason) for b in view.result.benched],
        missing=view.result.missing,
    )


@app.get("/health")
def health() -> dict[str, str | bool]:
    """Állapotjelzés az üzemeltetéshez."""
    return {"status": "ok", "maintenance": load_settings().maintenance_mode}


@app.get("/characters", response_model=list[CharacterOut])
def list_characters(service: Characters):
    """Az összes karakter."""
    return service.list_all()


@app.post(
    "/characters", response_model=CharacterOut, status_code=201, dependencies=WRITE
)
def create_character(payload: CharacterCreate, service: Characters):
    """Új karakter felvétele."""
    return service.create(**payload.model_dump())


@app.patch(
    "/characters/{character_id}", response_model=CharacterOut, dependencies=WRITE
)
def update_character(character_id: int, payload: CharacterUpdate, service: Characters):
    """Item level módosítása."""
    return service.update_item_level(character_id, payload.item_level)


@app.get("/raids", response_model=list[RaidOut])
def list_raids(service: Rosters):
    """Az összes raid."""
    return service.list_raids()


@app.post("/raids", response_model=RaidOut, status_code=201, dependencies=WRITE)
def create_raid(payload: RaidCreate, service: Rosters):
    """Új raid felvétele."""
    return service.create_raid(**payload.model_dump())


@app.post(
    "/raids/{raid_id}/signups",
    response_model=SignupOut,
    status_code=201,
    dependencies=WRITE,
)
def create_signup(raid_id: int, payload: SignupCreate, service: Rosters):
    """Jelentkezés egy raidre."""
    return service.signup(raid_id, payload.character_id)


@app.get("/raids/{raid_id}/roster")
def get_roster(raid_id: int, service: Rosters) -> RosterOut:
    """A raid várható vagy végleges összeállítása."""
    return to_roster_out(service.preview(raid_id))


@app.post("/raids/{raid_id}/lock", dependencies=WRITE)
def lock_raid(raid_id: int, service: Rosters) -> RosterOut:
    """Az összeállítás véglegesítése."""
    return to_roster_out(service.lock(raid_id))


@app.get("/stats/attendance", response_model=list[AttendanceOut])
def get_attendance(session: Annotated[Session, Depends(get_session)]):
    """Részvételi statisztika játékosonként."""
    return load_attendance(session)
