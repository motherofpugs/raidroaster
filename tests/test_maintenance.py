import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from backend.models import Character, Player
from core.roster import Role
from maintenance.backup import BackupError, compare_snapshots, file_hash, take_snapshot
from maintenance.decisions import Action, decide
from maintenance.render_client import MAX_ATTEMPTS, RenderClient, RenderError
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
    Timing,
    create_target,
    delete_source,
    prepare_resume,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
SOURCE_ID = "dpg-regi"
SOURCE = {"id": SOURCE_ID, "status": "available"}
NEW_ID = "dpg-uj"
RUN_ID = "20261210-120000"
NEW_DATABASE = {"id": NEW_ID, "name": f"raidroster-{RUN_ID}", "status": "available"}
TARGET = {"region": "frankfurt", "version": "18", "ipAllowList": []}


async def no_sleep(_seconds: float) -> None:
    """A tesztek nem várnak."""


class FakeRender:
    """Előre megadott válaszokat ad, és feljegyzi a kéréseket."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self._responses = list(responses)
        self.requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path.removeprefix('/v1')}")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def client(self) -> RenderClient:
        """Valódi kliens, ami ezeket a válaszokat kapja."""
        return RenderClient(
            "teszt", transport=httpx.MockTransport(self), sleep=no_sleep
        )


def make_context(tmp_path, render: FakeRender, **run_fields) -> SwapContext:
    """Csere közbeni állapot, valódi állapotfájllal."""
    run = SwapRun(RUN_ID, SOURCE_ID, "teszt", source=TARGET, **run_fields)
    return SwapContext(
        render=render.client(),
        backend=None,
        store=StateStore(tmp_path / "state.json", SOURCE_ID),
        state=State(SOURCE_ID, run=run),
        run=run,
        owner_id="tea-teszt",
        service_id="srv-teszt",
        backup_dir=tmp_path,
        approved_delete=SOURCE_ID,
        timing=Timing(poll=0, timeout=1, drain=0),
    )


@pytest.mark.parametrize(
    "changes, action",
    [
        pytest.param({}, Action.NONE, id="nincs-teendo"),
        pytest.param({"maintenance_at": NOW}, Action.SWAP, id="pont-most-esedekes"),
        pytest.param(
            {"maintenance_at": NOW + timedelta(seconds=1)},
            Action.NONE,
            id="meg-nem-esedekes",
        ),
        pytest.param(
            {"maintenance_at": NOW, "request_completed": True},
            Action.NONE,
            id="mar-teljesitve",
        ),
        pytest.param(
            {"expires_at": NOW + timedelta(days=5)}, Action.SWAP, id="kozeli-lejarat"
        ),
        pytest.param({"expires_at": NOW}, Action.ERROR, id="mar-lejart"),
        pytest.param(
            {"status": "unavailable", "maintenance_at": NOW},
            Action.ERROR,
            id="nem-elerheto",
        ),
    ],
)
def test_decide(changes, action):
    situation = {
        "status": "available",
        "expires_at": NOW + timedelta(days=20),
        "maintenance_at": None,
        "request_completed": False,
        "now": NOW,
        "renew_before": timedelta(days=5),
    }
    assert decide(**situation | changes).action is action


@pytest.mark.parametrize(
    "problem",
    [httpx.Response(503), httpx.Response(429), httpx.ConnectTimeout("időtúllépés")],
    ids=["szerverhiba", "hivaskorlat", "idotullepes"],
)
def test_temporary_error_is_retried(problem):
    render = FakeRender(problem, httpx.Response(200, json=SOURCE))

    assert asyncio.run(render.client().get_database(SOURCE_ID)) == SOURCE
    assert len(render.requests) == 2


@pytest.mark.parametrize("status, attempts", [(503, MAX_ATTEMPTS), (401, 1), (402, 1)])
def test_retries_are_limited(status, attempts):
    render = FakeRender(*[httpx.Response(status)] * 10)

    with pytest.raises(RenderError):
        asyncio.run(render.client().get_database(SOURCE_ID))
    assert len(render.requests) == attempts


@pytest.mark.parametrize("problem", ["hianyzo", "serult", "masik-forras"])
def test_bad_backup_prevents_delete(tmp_path, problem):
    backup = tmp_path / "mentes.dump"
    if problem != "hianyzo":
        backup.write_bytes(b"eredeti")
        source_id = "dpg-masik" if problem == "masik-forras" else SOURCE_ID
        metadata = {"sha256": file_hash(backup), "source_id": source_id, "snapshot": {}}
        backup.with_suffix(".json").write_text(json.dumps(metadata), encoding="utf-8")
    if problem == "serult":
        backup.write_bytes(b"megvaltozott")
    render = FakeRender(httpx.Response(200, json=SOURCE))
    context = make_context(tmp_path, render, backup_file=backup.name)

    with pytest.raises(BackupError):
        asyncio.run(delete_source(context))
    assert render.requests == [f"GET /postgres/{SOURCE_ID}"]
    assert context.run.delete_requested is False


def test_delete_needs_approval_for_the_exact_database(tmp_path):
    render = FakeRender(httpx.Response(200, json=SOURCE))
    context = make_context(tmp_path, render, backup_file="mentes.dump")
    context.approved_delete = "dpg-masik"

    with pytest.raises(SwapError, match="engedély"):
        asyncio.run(delete_source(context))
    assert render.requests == [f"GET /postgres/{SOURCE_ID}"]


def test_interrupted_create_reuses_existing_database(tmp_path):
    render = FakeRender(
        httpx.Response(200, json=[{"postgres": NEW_DATABASE, "cursor": "x"}]),
        httpx.Response(200, json=NEW_DATABASE),
    )
    context = make_context(tmp_path, render, create_requested=True)

    asyncio.run(create_target(context))

    assert context.store.load().run.new_database_id == NEW_ID
    assert render.requests == ["GET /postgres", f"GET /postgres/{NEW_ID}"]


def test_uncertain_create_never_sends_a_second_request(tmp_path):
    render = FakeRender(
        httpx.Response(200, json=[]),
        httpx.ReadTimeout("időtúllépés"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json=[]),
    )
    context = make_context(tmp_path, render)

    with pytest.raises(SwapError, match="Nem tudni"):
        asyncio.run(create_target(context))
    # újrafuttatás a fájlba mentett állapotból
    context.state = context.store.load()
    context.run = context.state.run
    with pytest.raises(SwapError, match="Bizonytalan"):
        asyncio.run(create_target(context))
    assert render.requests.count("POST /postgres") == 1


def test_resume_repeats_backup_only_before_delete():
    def interrupted_run(*, delete_requested: bool) -> SwapRun:
        run = SwapRun(RUN_ID, SOURCE_ID, "teszt", delete_requested=delete_requested)
        run.completed_steps = [
            "check_preconditions",
            "stop_writes",
            "make_final_backup",
        ]
        run.backup_file = "mentes.dump"
        prepare_resume(run)
        return run

    before = interrupted_run(delete_requested=False)
    after = interrupted_run(delete_requested=True)

    assert (before.completed_steps, before.backup_file) == ([], None)
    assert len(after.completed_steps) == 3
    assert after.backup_file == "mentes.dump"


def test_snapshot_detects_changed_content_with_same_row_count(session_factory):
    with session_factory() as session:
        character = Character(
            player=Player(name="Anna"), name="Ironwall", role=Role.TANK, item_level=610
        )
        session.add(character)
        session.commit()
        before = take_snapshot(session.get_bind())
        character.item_level = 611
        session.commit()
        after = take_snapshot(session.get_bind())

    compare_snapshots(before, before)
    assert (
        before["tables"]["characters"]["rows"] == after["tables"]["characters"]["rows"]
    )
    with pytest.raises(BackupError, match="tables"):
        compare_snapshots(before, after)


def test_only_one_instance_can_run(tmp_path):
    lock = tmp_path / "swap.lock"
    with (
        single_instance(lock),
        pytest.raises(AlreadyRunningError),
        single_instance(lock),
    ):
        pass
    with single_instance(lock):
        pass
