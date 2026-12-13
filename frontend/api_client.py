import logging
import os
from pathlib import Path

import requests
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
TIMEOUT = (10, 90)


class ApiError(Exception):
    """A felhasználónak is megmutatható hibaüzenet."""


def error_message(response: requests.Response) -> str:
    """Érthető üzenetet készít a hibás válaszból."""
    try:
        detail = response.json()["detail"]
    except (ValueError, KeyError, TypeError):
        return (
            f"A backend most nem elérhető (HTTP {response.status_code}). "
            "Próbáld újra később."
        )
    if isinstance(detail, list):
        return "Hibás adat: " + "; ".join(item["msg"] for item in detail)
    return str(detail)


def _request(method: str, path: str, expected: type, payload: dict | None = None):
    """Elküldi a kérést, és ellenőrzi a választ."""
    base_url = os.environ.get("API_URL", "").rstrip("/")
    if not base_url:
        raise ApiError("Hiányzik az API_URL beállítás.")
    try:
        response = requests.request(
            method, base_url + path, json=payload, timeout=TIMEOUT
        )
        response.raise_for_status()
        data = response.json()
    except requests.Timeout as error:
        logger.warning("Időtúllépés: %s %s", method, path)
        raise ApiError(
            "A backend nem válaszolt időben. Próbáld újra egy perc múlva."
        ) from error
    except requests.ConnectionError as error:
        logger.warning("Nem elérhető a backend: %s %s", method, path)
        raise ApiError("Nem sikerült elérni a backendet.") from error
    except requests.HTTPError as error:
        logger.warning("HTTP %s: %s %s", error.response.status_code, method, path)
        raise ApiError(error_message(error.response)) from error
    except requests.RequestException as error:
        logger.exception("Sikertelen kérés: %s %s", method, path)
        raise ApiError("Váratlan hiba történt a kérés közben.") from error
    if not isinstance(data, expected):
        logger.error("Váratlan válasz: %s %s", method, path)
        raise ApiError("A backend váratlan választ adott.")
    return data


def get_raids() -> list[dict]:
    """Az összes raid."""
    return _request("GET", "/raids", list)


def get_characters() -> list[dict]:
    """Az összes karakter."""
    return _request("GET", "/characters", list)


def get_roster(raid_id: int) -> dict:
    """Egy raid összeállítása."""
    return _request("GET", f"/raids/{raid_id}/roster", dict)


def get_attendance() -> list[dict]:
    """Részvételi statisztika játékosonként."""
    return _request("GET", "/stats/attendance", list)


def create_raid(payload: dict) -> dict:
    """Új raid felvétele."""
    return _request("POST", "/raids", dict, payload)


def create_signup(raid_id: int, character_id: int) -> dict:
    """Jelentkezés egy raidre."""
    return _request(
        "POST", f"/raids/{raid_id}/signups", dict, {"character_id": character_id}
    )


def lock_raid(raid_id: int) -> dict:
    """A raid lezárása."""
    return _request("POST", f"/raids/{raid_id}/lock", dict)
