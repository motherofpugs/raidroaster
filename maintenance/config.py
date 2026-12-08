import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from dotenv import load_dotenv

from backend.config import ROOT_DIR

BACKUP_DIR = ROOT_DIR / "backups"
STATE_DIR = ROOT_DIR / "maintenance_state"


@dataclass(frozen=True)
class MaintenanceSettings:
    """A kezelt erőforrások azonosítói és az időzítés."""

    # repr=False, hogy a kulcs véletlenül se kerüljön be
    api_key: str = field(repr=False)
    owner_id: str
    service_id: str
    database_id: str
    maintenance_at: datetime | None
    renew_before: timedelta
    check_interval: timedelta


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Hiányzik a(z) {name} beállítás.")
    return value


def _positive_number(name: str, default: str) -> float:
    value = float(os.environ.get(name, default))
    if value <= 0:
        raise ValueError(f"A(z) {name} csak pozitív szám lehet.")
    return value


def load_maintenance_settings() -> MaintenanceSettings:
    """Beolvassa és ellenőrzi a beállításokat."""
    load_dotenv(ROOT_DIR / ".env", override=False)
    raw_time = os.environ.get("MAINTENANCE_AT", "").strip()
    maintenance_at = datetime.fromisoformat(raw_time) if raw_time else None
    if maintenance_at is not None and maintenance_at.tzinfo is None:
        raise ValueError(
            "A MAINTENANCE_AT időzónát is tartalmazzon, pl. 2026-12-10T18:00:00Z."
        )
    return MaintenanceSettings(
        api_key=_required("RENDER_API_KEY"),
        owner_id=os.environ.get("RENDER_OWNER_ID", "").strip(),
        service_id=_required("RENDER_SERVICE_ID"),
        database_id=_required("RENDER_DATABASE_ID"),
        maintenance_at=maintenance_at,
        renew_before=timedelta(days=_positive_number("RENEW_BEFORE_DAYS", "5")),
        check_interval=timedelta(
            minutes=_positive_number("CHECK_INTERVAL_MINUTES", "60")
        ),
    )


def setup_maintenance_logging() -> None:
    """A képernyőre és fájlba is naplóz."""
    STATE_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(STATE_DIR / "maintenance.log", encoding="utf-8"),
        ],
    )
    for name in ("httpx", "apscheduler"):
        logging.getLogger(name).setLevel(logging.WARNING)
