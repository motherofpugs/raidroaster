import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path


class AlreadyRunningError(Exception):
    """Már fut egy másik példány."""


@dataclass
class SwapRun:
    """Egy csere állapota, kapcsolati cím és jelszó sosem kerül bele."""

    run_id: str
    source_id: str
    reason: str
    request_key: str | None = None
    completed_steps: list[str] = field(default_factory=list)
    source: dict = field(default_factory=dict)
    backup_file: str | None = None
    api_content: dict | None = None
    delete_requested: bool = False
    create_requested: bool = False
    new_database_id: str | None = None


@dataclass
class State:
    """Az aktív példány, a teljesített kérések és a félbehagyott csere."""

    active_database_id: str
    completed_requests: list[str] = field(default_factory=list)
    run: SwapRun | None = None


class StateStore:
    """JSON fileban tárolja az állapotot."""

    def __init__(self, path: Path, initial_database_id: str) -> None:
        self._path = path
        self._initial_database_id = initial_database_id

    def load(self) -> State:
        """Betölti az állapotot, első induláskor a beállított adatbázis az aktív."""
        if not self._path.exists():
            return State(active_database_id=self._initial_database_id)
        data = json.loads(self._path.read_text(encoding="utf-8"))
        run = data.pop("run")
        return State(**data, run=SwapRun(**run) if run else None)

    def save(self, state: State) -> None:
        """Atomi mentés, előbb .tmp fájlba ír, aztán egy lépésben lecseréli."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(asdict(state), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(self._path)


@contextmanager
def single_instance(path: Path) -> Iterator[None]:
    """Zárolja a fájlt, a zárat összeomláskor az operációs rendszer oldja fel."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as file:
        file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise AlreadyRunningError(
                f"Már fut egy másik példány ({path.name})."
            ) from error
        # bezáráskor a zár is megszűnik
        yield
