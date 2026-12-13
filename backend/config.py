"""Beállítások beolvasása a .env fájlból és a környezeti változókból."""

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass(frozen=True)
class Settings:
    """A backend ellenőrzött beállításai."""

    database_url: str
    log_level: str
    maintenance_mode: bool


def normalize_database_url(url: str) -> str:
    """A Render-féle postgres címet a psycopg illesztőhöz igazítja."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url


def parse_bool(name: str, value: str) -> bool:
    """A "true" vagy "false" szöveget logikai értékké alakítja."""
    match value.strip().lower():
        case "true":
            return True
        case "false":
            return False
        case _:
            raise ValueError(f"A(z) {name} értéke csak true vagy false lehet")


def load_settings() -> Settings:
    """Beolvassa és ellenőrzi a beállításokat."""
    load_dotenv(ROOT_DIR / ".env", override=False)
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise ValueError("Hiányzik a DATABASE_URL beállítás.")
    log_level = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    if log_level not in LOG_LEVELS:
        raise ValueError(f"A LOG_LEVEL ezek egyike lehet: {', '.join(LOG_LEVELS)}.")
    return Settings(
        database_url=normalize_database_url(database_url),
        log_level=log_level,
        maintenance_mode=parse_bool(
            "MAINTENANCE_MODE", os.environ.get("MAINTENANCE_MODE", "false")
        ),
    )


def setup_logging(log_level: str) -> None:
    """Beállítja a naplózást, az app indításakor egyszer kell meghívni."""
    logging.basicConfig(
        level=log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
