import json
import logging

import httpx

logger = logging.getLogger(__name__)


def sort_content(value):
    """Sorrendtől független alakra hozza a választ."""
    match value:
        case dict():
            return {key: sort_content(item) for key, item in value.items()}
        case list():
            return sorted(
                (sort_content(item) for item in value),
                key=lambda i: json.dumps(i, sort_keys=True),
            )
        case _:
            return value


class BackendClient:
    """A backend állapotát és tartalmát kérdezi le."""

    def __init__(
        self, base_url: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        # az alvó ingyenes szolgáltatás lassan ébred
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=90.0, transport=transport
        )

    async def __aenter__(self) -> "BackendClient":
        return self

    async def __aexit__(self, *_error) -> None:
        await self._http.aclose()

    async def accepts_writes(self) -> bool | None:
        """Megmondja, hogy írható-e a backend, None-t ad, ha nem válaszol rendesen.

        Üres kérést küld egy író végpontra, normál módban 422, karbantartáskor 503 jön,
        tehát egyik esetben sem íródik semmi.
        """
        try:
            health = await self._http.get("/health")
            response = await self._http.post("/raids", json={})
            in_maintenance = health.json()["maintenance"]
            has_detail = "detail" in response.json()
        except (httpx.TransportError, ValueError, KeyError, TypeError) as error:
            logger.info("A backend még nem válaszol: %s", type(error).__name__)
            return None
        match in_maintenance, response.status_code, has_detail:
            case True, 503, True:
                return False
            case False, 422, True:
                return True
            case _:
                return None

    async def _get(self, path: str):
        response = await self._http.get(path)
        response.raise_for_status()
        return response.json()

    async def get_content(self) -> dict:
        """Minden, amit az olvasó végpontok az adatbázisból adnak."""
        raids = await self._get("/raids")
        content = {
            "raids": raids,
            "characters": await self._get("/characters"),
            "attendance": await self._get("/stats/attendance"),
            "rosters": {
                str(raid["id"]): await self._get(f"/raids/{raid['id']}/roster")
                for raid in raids
            },
        }
        return sort_content(content)

    async def has_player(self, name: str) -> bool:
        """Látja-e a backend a megadott playert az adatbázisában."""
        return any(
            row["player_name"] == name for row in await self._get("/stats/attendance")
        )
