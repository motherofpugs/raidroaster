import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.exc import SQLAlchemyError

from maintenance.backend_client import BackendClient
from maintenance.backup import BackupError
from maintenance.config import (
    BACKUP_DIR,
    STATE_DIR,
    MaintenanceSettings,
    load_maintenance_settings,
    setup_maintenance_logging,
)
from maintenance.decisions import Action, Decision, decide
from maintenance.render_client import RenderClient, RenderError
from maintenance.state import (
    AlreadyRunningError,
    State,
    StateStore,
    SwapRun,
    single_instance,
)
from maintenance.swap import (
    SwapContext,
    SwapError,
    execute_swap,
    new_run,
    prepare_resume,
)

logger = logging.getLogger("maintenance")

EXPECTED_ERRORS = (
    SwapError,
    BackupError,
    RenderError,
    AlreadyRunningError,
    httpx.HTTPError,
    SQLAlchemyError,
)


def due_request(settings: MaintenanceSettings, now: datetime) -> str | None:
    """Az esedékes tervezett karbantartás azonosítója, vagyis az időpontja UTC-ben."""
    time = settings.maintenance_at
    return (
        time.astimezone(UTC).isoformat() if time is not None and time <= now else None
    )


def open_store(settings: MaintenanceSettings) -> StateStore:
    """A helyi állapotfájl."""
    return StateStore(STATE_DIR / "state.json", settings.database_id)


async def check(
    settings: MaintenanceSettings, render: RenderClient, state: State
) -> Decision:
    """Lekérdezi az aktív példányt, és eldönti, van-e teendő."""
    database_id = state.active_database_id
    database = await render.get_database(database_id)
    if database is None:
        decision = Decision(Action.ERROR, "az adatbázis nem létezik")
    else:
        expires_at = database.get("expiresAt")
        logger.info(
            "Ellenőrzés: %s, állapot: %s, lejárat: %s, munkaterület: %s",
            *(database_id, database["status"], expires_at, database["owner"]["id"]),
        )
        now = datetime.now(UTC)
        decision = decide(
            status=database["status"],
            expires_at=datetime.fromisoformat(expires_at) if expires_at else None,
            maintenance_at=settings.maintenance_at,
            request_completed=due_request(settings, now) in state.completed_requests,
            now=now,
            renew_before=settings.renew_before,
        )
    level = logging.ERROR if decision.action is Action.ERROR else logging.INFO
    logger.log(level, "Döntés: %s (%s)", decision.action.value, decision.reason)
    return decision


async def swap(
    settings: MaintenanceSettings,
    render: RenderClient,
    store: StateStore,
    state: State,
    run: SwapRun,
    arguments: argparse.Namespace,
) -> None:
    """Összeállítja a környezetet, és lefuttatja a cserét."""
    state.run = run
    service = await render.get_service(settings.service_id)
    async with BackendClient(service["serviceDetails"]["url"]) as backend:
        await execute_swap(
            SwapContext(
                render=render,
                backend=backend,
                store=store,
                state=state,
                run=run,
                owner_id=settings.owner_id,
                service_id=settings.service_id,
                backup_dir=BACKUP_DIR,
                approved_delete=arguments.approve_delete,
                confirmed_not_created=getattr(arguments, "confirm_not_created", False),
            )
        )


async def scheduled_check(
    settings: MaintenanceSettings, arguments: argparse.Namespace
) -> None:
    """Egy időzített ellenőrzés, cserét csak előzetes engedéllyel indít."""
    try:
        with single_instance(STATE_DIR / "swap.lock"):
            store = open_store(settings)
            state = store.load()
            if state.run is not None:
                logger.error(
                    "Félbemaradt csere: %s. Folytatás: resume", state.run.run_id
                )
                return
            async with RenderClient(settings.api_key) as render:
                decision = await check(settings, render, state)
                if decision.action is not Action.SWAP:
                    return
                if arguments.approve_delete != state.active_database_id:
                    logger.warning("A cseréhez nincs engedély, ezért nem indul el.")
                    return
                run = new_run(
                    state, decision.reason, due_request(settings, datetime.now(UTC))
                )
                await swap(settings, render, store, state, run, arguments)
    except EXPECTED_ERRORS as error:
        logger.error("Az ellenőrzés vagy a csere megállt: %s", error)


async def check_command(
    settings: MaintenanceSettings, _arguments: argparse.Namespace
) -> None:
    """Egyszeri ellenőrzés, sosem cserél."""
    state = open_store(settings).load()
    if state.run is not None:
        logger.warning("Félbemaradt csere: %s. Folytatás: resume", state.run.run_id)
    async with RenderClient(settings.api_key) as render:
        await check(settings, render, state)


async def run_command(
    settings: MaintenanceSettings, arguments: argparse.Namespace
) -> None:
    """Időzített ellenőrzés Ctrl+C-ig, egyszerre csak egy ütemező futhat."""
    with single_instance(STATE_DIR / "scheduler.lock"):
        scheduler = AsyncIOScheduler(timezone=UTC)
        scheduler.add_job(
            scheduled_check,
            "interval",
            seconds=settings.check_interval.total_seconds(),
            args=(settings, arguments),
            next_run_time=datetime.now(UTC),
            misfire_grace_time=None,
            max_instances=1,
            coalesce=True,
        )
        scheduler.start()
        logger.info("Az ütemező elindult, időköz: %s", settings.check_interval)
        try:
            await asyncio.Event().wait()
        finally:
            scheduler.shutdown(wait=False)


async def resume_command(
    settings: MaintenanceSettings, arguments: argparse.Namespace
) -> None:
    """Folytatja a félbemaradt cserét."""
    with single_instance(STATE_DIR / "swap.lock"):
        store = open_store(settings)
        state = store.load()
        if state.run is None:
            logger.info("Nincs félbemaradt csere.")
            return
        prepare_resume(state.run)
        async with RenderClient(settings.api_key) as render:
            await swap(settings, render, store, state, state.run, arguments)


def parse_arguments() -> argparse.Namespace:
    """A parancssor feldolgozása."""
    parser = argparse.ArgumentParser(
        prog="python -m maintenance", description="RaidRoster karbantartó program"
    )
    commands = parser.add_subparsers(required=True)
    commands.add_parser("check", help="egyszeri ellenőrzés").set_defaults(
        command=check_command
    )
    run = commands.add_parser("run", help="időzített ellenőrzés")
    run.set_defaults(command=run_command)
    resume = commands.add_parser("resume", help="félbemaradt csere folytatása")
    resume.set_defaults(command=resume_command)
    resume.add_argument(
        "--confirm-not-created",
        action="store_true",
        help="a Render felületén ellenőrizted, hogy nem jött létre az új példány",
    )
    for command in (run, resume):
        command.add_argument(
            "--approve-delete",
            metavar="DPG_ID",
            help="ez az adatbázis törölhető a csere során",
        )
    return parser.parse_args()


def main() -> int:
    """Beállítások betöltése és a kért parancs futtatása."""
    arguments = parse_arguments()
    setup_maintenance_logging()
    try:
        asyncio.run(arguments.command(load_maintenance_settings(), arguments))
    except KeyboardInterrupt:
        logger.info("A karbantartó program leállt.")
    except (ValueError, *EXPECTED_ERRORS) as error:
        logger.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
