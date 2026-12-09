import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.models import Player
from maintenance.backend_client import BackendClient
from maintenance.backup import (
    check_tools,
    compare_snapshots,
    create_backup,
    load_backup_metadata,
    local_database,
    open_engine,
    restore_and_verify,
    take_snapshot,
)
from maintenance.render_client import RenderClient, RenderError, UncertainResultError
from maintenance.state import State, StateStore, SwapRun

logger = logging.getLogger(__name__)

PLAN = "free"
FAILED_DEPLOYS = {
    "build_failed",
    "update_failed",
    "pre_deploy_failed",
    "canceled",
    "deactivated",
}


class SwapError(Exception):
    """A csere biztonságosan megállt, a hiba javítása után folytatható."""


@dataclass(frozen=True)
class Timing:
    """Várakozási idők másodpercben."""

    poll: float = 10
    timeout: float = 1200
    # ennyi idő alatt a leváltott backend befejezi a megkezdett írásokat
    drain: float = 60


@dataclass
class SwapContext:
    """Minden, amire a lépéseknek szükségük van."""

    render: RenderClient
    backend: BackendClient
    store: StateStore
    state: State
    run: SwapRun
    owner_id: str
    service_id: str
    backup_dir: Path
    # csak az itt megadott azonosítójú adatbázis törölhető
    approved_delete: str | None = None
    # a felhasználó a Render felületén ellenőrizte, hogy nem jött létre új példány
    confirmed_not_created: bool = False
    timing: Timing = Timing()

    def save(self) -> None:
        """Tartósan rögzíti az állapotot."""
        self.store.save(self.state)

    @property
    def backup_path(self) -> Path:
        """A futás végső mentése."""
        if self.run.backup_file is None:
            raise SwapError("Ehhez a futáshoz nincs mentés.")
        return self.backup_dir / self.run.backup_file

    async def external_url(self, database_id: str) -> str:
        """A vezérlő a saját gépről, a külső címen éri el az adatbázist."""
        return (await self.render.get_connection_info(database_id))[
            "externalConnectionString"
        ]


async def wait_for(
    description: str, check: Callable[[], Awaitable[bool]], timing: Timing
) -> None:
    """Időkorláttal várja, hogy a feltétel teljesüljön."""
    logger.info("Várakozás: %s", description)
    clock = asyncio.get_running_loop()
    deadline = clock.time() + timing.timeout
    while not await check():
        if clock.time() >= deadline:
            raise SwapError(f"Időtúllépés: {description}")
        await asyncio.sleep(timing.poll)


async def deploy_backend(context: SwapContext, *, accepts_writes: bool) -> None:
    """Újratelepíti a backendet, és megvárja, hogy a várt módban működjön."""
    deploy_id = await context.render.start_deploy(context.service_id)
    logger.info("Telepítés elindítva: %s", deploy_id)

    async def is_live() -> bool:
        status = await context.render.get_deploy_status(context.service_id, deploy_id)
        if status in FAILED_DEPLOYS:
            raise SwapError(f"A telepítés nem sikerült: {status}")
        return status == "live"

    async def has_expected_mode() -> bool:
        return await context.backend.accepts_writes() is accepts_writes

    await wait_for("a telepítés befejezése", is_live, context.timing)
    mode = "fogadja" if accepts_writes else "elutasítja"
    await wait_for(f"a backend {mode} az írásokat", has_expected_mode, context.timing)


async def check_preconditions(context: SwapContext) -> None:
    """Azonosítók, jogosultság, kvóta és eszközök ellenőrzése."""
    run = context.run
    if context.approved_delete != run.source_id:
        raise SwapError(f"Nincs törlési engedély erre az adatbázisra: {run.source_id}")
    source = await context.render.get_database(run.source_id)
    if source is None or source["status"] != "available":
        raise SwapError("A forrásadatbázis nem elérhető.")
    service = await context.render.get_service(context.service_id)
    if not context.owner_id == source["owner"]["id"] == service["ownerId"]:
        raise SwapError("A forrás vagy a backend nem a beállított munkaterületen van.")
    if service["suspended"] != "not_suspended":
        raise SwapError("A backend fel van függesztve.")
    if source["plan"] != PLAN:
        raise SwapError(f"Csak {PLAN} csomagú adatbázis cserélhető.")
    if run.source_id not in await context.render.get_env_var(
        context.service_id, "DATABASE_URL"
    ):
        raise SwapError("A backend nem a megadott forrásadatbázist használja.")
    databases = await context.render.list_databases(context.owner_id)
    if others := [
        d["id"] for d in databases if d["plan"] == PLAN and d["id"] != run.source_id
    ]:
        raise SwapError(f"Már van másik ingyenes példány, nem férne el az új: {others}")
    await asyncio.to_thread(check_tools, source["version"])
    context.backup_dir.mkdir(parents=True, exist_ok=True)

    run.source = {key: source[key] for key in ("region", "version", "ipAllowList")}
    if environment_id := source.get("environmentId"):
        run.source["environmentId"] = environment_id


async def stop_writes(context: SwapContext) -> None:
    """Karbantartási mód bekapcsolása, a megkezdett írások megvárása."""
    await context.render.set_env_var(context.service_id, "MAINTENANCE_MODE", "true")
    await deploy_backend(context, accepts_writes=False)
    logger.info("Várakozás a megkezdett írásokra: %s mp", context.timing.drain)
    await asyncio.sleep(context.timing.drain)
    context.run.api_content = await context.backend.get_content()


async def make_final_backup(context: SwapContext) -> None:
    """Végső mentés."""
    run = context.run
    url = await context.external_url(run.source_id)
    path = await asyncio.to_thread(
        create_backup, url, run.source_id, run.source["version"], context.backup_dir
    )
    run.backup_file = path.name
    snapshot = load_backup_metadata(path, run.source_id)["snapshot"]
    rows = {name: table["rows"] for name, table in snapshot["tables"].items()}
    logger.info("Mentés kész: %s, sorok: %s", path.name, rows)


async def rehearse_restore(context: SwapContext) -> None:
    """Próba-visszaállítás egy ideiglenes helyi adatbázisba."""

    def rehearse() -> None:
        with local_database(context.run.source["version"]) as url:
            restore_and_verify(url, context.backup_path, context.run.source_id)

    await asyncio.to_thread(rehearse)
    logger.info(
        "A próba-visszaállítás tartalma, sémája és raidjei megegyeznek a forrással."
    )


async def check_before_delete(context: SwapContext, expected: dict) -> None:
    """Törlés előtt még egyszer összeveti a forrást a mentéssel."""
    if await context.backend.accepts_writes() is not False:
        raise SwapError("A backend nincs karbantartási módban, a törlés elmarad.")
    url = await context.external_url(context.run.source_id)

    def compare() -> None:
        with open_engine(url) as engine:
            compare_snapshots(expected, take_snapshot(engine))

    await asyncio.to_thread(compare)


async def delete_source(context: SwapContext) -> None:
    """A régi példány törlése."""
    run = context.run
    source = await context.render.get_database(run.source_id)
    if source is not None:
        if context.approved_delete != run.source_id:
            raise SwapError(
                f"Nincs törlési engedély erre az adatbázisra: {run.source_id}"
            )
        metadata = load_backup_metadata(context.backup_path, run.source_id)
        # ha a törlés már elindult, a forrás nem biztos, hogy olvasható
        if not run.delete_requested or source["status"] == "available":
            await check_before_delete(context, metadata["snapshot"])
        await request_delete(context)

    async def is_deleted() -> bool:
        databases = await context.render.list_databases(context.owner_id)
        is_listed = run.source_id in {database["id"] for database in databases}
        return (
            not is_listed and await context.render.get_database(run.source_id) is None
        )

    await wait_for("a törlés befejezése", is_deleted, context.timing)


async def request_delete(context: SwapContext) -> None:
    """Elküldi a törlési kérést, de előbb rögzíti, hogy innen nincs visszaút."""
    run = context.run
    run.delete_requested = True
    context.save()
    logger.warning("A régi példány törlése: %s", run.source_id)
    try:
        await context.render.delete_database(run.source_id)
    except RenderError as error:
        if error.status_code is not None and error.status_code < 500:
            # egyértelmű elutasítás, a forrás megmaradt
            run.delete_requested = False
            context.save()
        raise


async def find_created_database(context: SwapContext, name: str) -> str | None:
    """A futás egyedi neve alapján megkeresi, létrejött-e már az új példány."""
    databases = await context.render.list_databases(context.owner_id)
    matches = [database["id"] for database in databases if database["name"] == name]
    if len(matches) > 1:
        raise SwapError(f"Több példány is van ezzel a névvel: {name}")
    return matches[0] if matches else None


async def create_target(context: SwapContext) -> None:
    """Az új példány létrehozása."""
    run = context.run
    name = f"raidroster-{run.run_id}"
    if run.new_database_id is None:
        run.new_database_id = await find_created_database(context, name)
        if run.new_database_id is not None:
            logger.info("Az új példány már létezik: %s", run.new_database_id)
        elif run.create_requested and not context.confirmed_not_created:
            raise SwapError(
                f"Bizonytalan, hogy létrejött-e a(z) {name}. "
                "Ellenőrizd a Render felületén, és ha nincs ott, "
                "folytasd a --confirm-not-created kapcsolóval."
            )
        else:
            run.new_database_id = await request_target(context, name)
        context.save()

    async def is_available() -> bool:
        database = await context.render.get_database(run.new_database_id)
        return database is not None and database["status"] == "available"

    await wait_for("az új példány elérhető", is_available, context.timing)


async def request_target(context: SwapContext, name: str) -> str:
    """Elküldi a létrehozási kérést, és visszaadja az új azonosítót."""
    run = context.run
    run.create_requested = True
    context.save()
    payload = {"name": name, "ownerId": context.owner_id, "plan": PLAN, **run.source}
    logger.info(
        "Új példány: %s, csomag: %s, régió: %s, PostgreSQL %s",
        *(name, PLAN, run.source["region"], run.source["version"]),
    )
    try:
        database_id = (await context.render.create_database(payload))["id"]
    except UncertainResultError as error:
        logger.warning("Bizonytalan létrehozás: %s", error)
        await asyncio.sleep(context.timing.poll)
        database_id = await find_created_database(context, name)
        if database_id is None:
            raise SwapError("Nem tudni, létrejött-e az új példány.") from error
    except RenderError:
        # egyértelmű elutasítás, biztosan nem jött létre
        run.create_requested = False
        context.save()
        raise
    logger.info("Az új példány azonosítója: %s", database_id)
    return database_id


async def restore_target(context: SwapContext) -> None:
    """Visszaállítás és ellenőrzés az új példányon."""
    run = context.run
    url = await context.external_url(run.new_database_id)
    await asyncio.to_thread(restore_and_verify, url, context.backup_path, run.source_id)
    logger.info("Az új példány tartalma, sémája és raidjei megegyeznek a forrással.")


async def switch_backend(context: SwapContext) -> None:
    """A backend átállítása az új példányra, karbantartási módban."""
    info = await context.render.get_connection_info(context.run.new_database_id)
    await context.render.set_env_var(
        context.service_id, "DATABASE_URL", info["internalConnectionString"]
    )
    await deploy_backend(context, accepts_writes=False)
    if await context.backend.get_content() != context.run.api_content:
        raise SwapError("A backend mást ad vissza, mint a csere előtt.")
    logger.info("Az API ugyanazt a tartalmat adja, mint a csere előtt.")


async def probe_write(context: SwapContext) -> None:
    """Próbaírás az új adatbázisba, amit a backendnek is látnia kell."""
    name = f"proba-{context.run.run_id}"
    url = await context.external_url(context.run.new_database_id)

    def remove_probe() -> None:
        with open_engine(url) as engine, Session(engine) as session, session.begin():
            session.execute(delete(Player).where(Player.name == name))

    def add_probe() -> None:
        with open_engine(url) as engine:
            with Session(engine) as session, session.begin():
                session.add(Player(name=name))
            with Session(engine) as session:
                if session.scalar(select(Player.id).where(Player.name == name)) is None:
                    raise SwapError("A próbaírás nem olvasható vissza.")

    # megszakadt futás után maradhatott korábbi próbasor
    await asyncio.to_thread(remove_probe)
    try:
        await asyncio.to_thread(add_probe)
        if not await context.backend.has_player(name):
            raise SwapError("A backend nem az új adatbázist olvassa.")
    finally:
        await asyncio.to_thread(remove_probe)
    if await context.backend.accepts_writes() is not False:
        raise SwapError("A backend a próbaírás alatt nem volt karbantartási módban.")
    logger.info("A próbaírás sikerült, a backend az új adatbázist olvassa.")


async def record_success(context: SwapContext) -> None:
    """Az új aktív példány és a teljesített kérés rögzítése."""
    context.state.active_database_id = context.run.new_database_id
    key = context.run.request_key
    if key is not None and key not in context.state.completed_requests:
        context.state.completed_requests.append(key)
    logger.info("Az új aktív példány: %s", context.state.active_database_id)


async def allow_writes(context: SwapContext) -> None:
    """Karbantartási mód kikapcsolása."""
    await context.render.set_env_var(context.service_id, "MAINTENANCE_MODE", "false")
    await deploy_backend(context, accepts_writes=True)


STEPS = (
    check_preconditions,
    stop_writes,
    make_final_backup,
    rehearse_restore,
    delete_source,
    create_target,
    restore_target,
    switch_backend,
    probe_write,
    record_success,
    allow_writes,
)


def new_run(state: State, reason: str, request_key: str | None) -> SwapRun:
    """Új futást készít egyedi azonosítóval."""
    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}"
    return SwapRun(run_id, state.active_database_id, reason, request_key)


def prepare_resume(run: SwapRun) -> None:
    """Ha a régi példány törlése még nem indult el, az elejéről kezdi a cserét.

    Közben új adat kerülhetett a forrásba, ezért a korábbi mentés már elavult lehet.
    """
    if not run.delete_requested:
        run.completed_steps.clear()
        run.backup_file = None


async def execute_swap(context: SwapContext) -> None:
    """Sorban lefuttatja a hátralévő lépéseket, és mindegyik után menti az állapotot."""
    run = context.run
    logger.info("Csere: %s, forrás: %s, ok: %s", run.run_id, run.source_id, run.reason)
    for number, step in enumerate(STEPS, start=1):
        if step.__name__ in run.completed_steps:
            continue
        logger.info("[%s/%s] %s", number, len(STEPS), step.__doc__)
        await step(context)
        run.completed_steps.append(step.__name__)
        context.save()
    context.state.run = None
    context.save()
    logger.info("A csere sikeresen befejeződött: %s", run.run_id)
