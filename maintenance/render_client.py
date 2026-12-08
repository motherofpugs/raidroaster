import asyncio
import logging
from collections.abc import Awaitable, Callable

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://api.render.com/v1"
MAX_ATTEMPTS = 4
MAX_DELAY = 60.0
RATE_LIMITED = 429
SERVER_ERRORS = {500, 502, 503, 504}


class RenderError(Exception):
    """A Render elutasította a kérést, vagy nem elérhető."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class UncertainResultError(RenderError):
    """Nem tudni, hogy a kérés végrehajtódott-e."""


def retry_delay(attempt: int, retry_after: str | None) -> float:
    """Várakozás a következő próbálkozásig: a Render kérése vagy 1, 2, 4... mp."""
    if retry_after is not None and retry_after.isdigit():
        return min(float(retry_after), MAX_DELAY)
    return min(2.0 ** (attempt - 1), MAX_DELAY)


def error_text(response: httpx.Response) -> str:
    """A Render hibaüzenete, ha van."""
    try:
        return str(response.json()["message"])
    except (ValueError, KeyError, TypeError):
        return "nincs részletes hibaüzenet"


class RenderClient:
    """A cseréhez szükséges Render-műveletek."""

    def __init__(
        self,
        api_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30.0,
            transport=transport,
        )
        self._sleep = sleep

    async def __aenter__(self) -> "RenderClient":
        return self

    async def __aexit__(self, *_error) -> None:
        await self._http.aclose()

    async def _request(
        self, method: str, path: str, *, repeatable: bool = True, **options
    ) -> httpx.Response:
        """Elküldi a kérést; átmeneti hibánál legfeljebb MAX_ATTEMPTS-szer próbálja.

        A nem ismételhető kérésnél (létrehozás) időtúllépés vagy szerverhiba után nem
        tudni, mi történt, ezért ott UncertainResultError jön.
        """
        for attempt in range(1, MAX_ATTEMPTS + 1):
            retry_after = None
            try:
                response = await self._http.request(method, path, **options)
            except httpx.TransportError as error:
                problem, status_code = type(error).__name__, None
            else:
                if response.is_success:
                    return response
                status_code = response.status_code
                problem = f"HTTP {status_code}: {error_text(response)}"
                if status_code != RATE_LIMITED and status_code not in SERVER_ERRORS:
                    raise RenderError(f"{method} {path}: {problem}", status_code)
                retry_after = response.headers.get("Retry-After")

            # a 429-es kérést a Render biztosan nem hajtotta végre
            if not repeatable and status_code != RATE_LIMITED:
                raise UncertainResultError(f"{method} {path}: {problem}", status_code)
            logger.warning(
                "Átmeneti hiba (%s/%s): %s %s: %s",
                attempt,
                MAX_ATTEMPTS,
                method,
                path,
                problem,
            )
            if attempt < MAX_ATTEMPTS:
                await self._sleep(retry_delay(attempt, retry_after))
        raise RenderError(
            f"{method} {path}: {MAX_ATTEMPTS} próba után is hibás", status_code
        )

    async def get_database(self, database_id: str) -> dict | None:
        """Egy példány adatai, vagy None, ha nem létezik."""
        try:
            return (await self._request("GET", f"/postgres/{database_id}")).json()
        except RenderError as error:
            if error.status_code == httpx.codes.NOT_FOUND:
                return None
            raise

    async def list_databases(self, owner_id: str) -> list[dict]:
        """A munkaterület összes példánya."""
        params = {"ownerId": owner_id, "limit": 100}
        response = await self._request("GET", "/postgres", params=params)
        return [item["postgres"] for item in response.json()]

    async def create_database(self, payload: dict) -> dict:
        """Új példányt hoz létre; bizonytalan eredménynél nem próbálja újra."""
        return (
            await self._request("POST", "/postgres", json=payload, repeatable=False)
        ).json()

    async def delete_database(self, database_id: str) -> None:
        """Törli a példányt; ha már nincs meg, az is siker."""
        try:
            await self._request("DELETE", f"/postgres/{database_id}")
        except RenderError as error:
            if error.status_code != httpx.codes.NOT_FOUND:
                raise

    async def get_connection_info(self, database_id: str) -> dict:
        """A példány belső és külső kapcsolati címe; titok, nem naplózható."""
        return (
            await self._request("GET", f"/postgres/{database_id}/connection-info")
        ).json()

    async def get_service(self, service_id: str) -> dict:
        """A backend szolgáltatás adatai."""
        return (await self._request("GET", f"/services/{service_id}")).json()

    async def get_env_var(self, service_id: str, name: str) -> str:
        """Egy környezeti változó értéke."""
        response = await self._request("GET", f"/services/{service_id}/env-vars/{name}")
        return response.json()["value"]

    async def set_env_var(self, service_id: str, name: str, value: str) -> None:
        """Egyetlen környezeti változót ír át, a többi megmarad."""
        path = f"/services/{service_id}/env-vars/{name}"
        await self._request("PUT", path, json={"value": value})

    async def start_deploy(self, service_id: str) -> str:
        """Új telepítést indít, és visszaadja az azonosítóját."""
        path = f"/services/{service_id}/deploys"
        response = await self._request("POST", path, json={})
        if response.content and (deploy_id := response.json().get("id")):
            return deploy_id
        # sorba állított telepítésnél nem jön azonosító, a legújabbat keressük
        latest = await self._request("GET", path, params={"limit": 1})
        return latest.json()[0]["deploy"]["id"]

    async def get_deploy_status(self, service_id: str, deploy_id: str) -> str:
        """Egy telepítés állapota."""
        response = await self._request(
            "GET", f"/services/{service_id}/deploys/{deploy_id}"
        )
        return response.json()["status"]
