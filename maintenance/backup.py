import hashlib
import json
import logging
import os
import secrets
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, func, inspect, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.config import normalize_database_url
from backend.database import make_engine
from backend.models import Base, Raid
from backend.repository import load_candidates, to_requirements
from core.roster import build_roster

logger = logging.getLogger(__name__)

LOCAL_HOST = "127.0.0.1"
TOOL_TIMEOUT = 600


class BackupError(Exception):
    """A mentés, visszaállítás vagy ellenőrzés nem sikerült."""


def prepare_url(database_url: str) -> URL:
    """Előkészíti a címet, távoli adatbázisnál kötelező a titkosított kapcsolat."""
    url = make_url(normalize_database_url(database_url))
    return (
        url if url.host == LOCAL_HOST else url.update_query_dict({"sslmode": "require"})
    )


@contextmanager
def open_engine(database_url: str) -> Iterator[Engine]:
    """Engine, ami a blokk végén lezárja a kapcsolatait."""
    url = prepare_url(database_url)
    engine = make_engine(url.render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()


def docker(*args: str, **options) -> subprocess.CompletedProcess:
    """Docker-parancsot futtat, hiba esetén BackupErrort dob a hibaüzenettel."""
    try:
        return subprocess.run(
            ["docker", *args],
            check=True,
            stderr=subprocess.PIPE,
            timeout=TOOL_TIMEOUT,
            **options,
        )
    except FileNotFoundError as error:
        raise BackupError("Nem található a docker parancs.") from error
    except subprocess.TimeoutExpired as error:
        raise BackupError(f"Időtúllépés: docker {args[0]}") from error
    except subprocess.CalledProcessError as error:
        message = error.stderr.decode("utf-8", errors="replace").strip()
        raise BackupError(f"Sikertelen docker {args[0]}: {message}") from error


def run_postgres_tool(
    version: str, database_url: str, command: list[str], **streams
) -> None:
    """PostgreSQL-eszközt futtat, a jelszót környezeti változóban adja át."""
    url = prepare_url(database_url)
    is_local = url.host == LOCAL_HOST
    connection = {
        # saját gép elérése
        "PGHOST": "host.docker.internal" if is_local else url.host,
        "PGPORT": str(url.port or 5432),
        "PGUSER": url.username,
        "PGPASSWORD": url.password,
        "PGDATABASE": url.database,
        "PGSSLMODE": "disable" if is_local else "require",
    }
    flags = [part for name in connection for part in ("-e", name)]
    image = f"postgres:{version}-alpine"
    docker(
        "run",
        "--rm",
        "-i",
        *flags,
        image,
        *command,
        env=os.environ | connection,
        **streams,
    )


def check_tools(version: str) -> None:
    """Ellenőrzi, hogy fut-e a Docker, és letölthető-e a megfelelő PostgreSQL."""
    docker(
        "run",
        "--rm",
        f"postgres:{version}-alpine",
        "pg_dump",
        "--version",
        stdout=subprocess.PIPE,
    )


def fingerprint(value: object) -> str:
    """Azonos tartalomból azonos ujjlenyomatot készít."""
    content = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(content.encode()).hexdigest()


def describe_schema(engine: Engine) -> dict:
    """Táblánként az oszlopok, kulcsok és megszorítások."""
    inspector = inspect(engine)
    return {
        table: {
            "columns": [
                [c["name"], str(c["type"]), c["nullable"]]
                for c in inspector.get_columns(table)
            ],
            "primary_key": inspector.get_pk_constraint(table)["constrained_columns"],
            "foreign_keys": sorted(
                [
                    fk["constrained_columns"],
                    fk["referred_table"],
                    fk["referred_columns"],
                ]
                for fk in inspector.get_foreign_keys(table)
            ),
            "unique": sorted(
                u["column_names"] for u in inspector.get_unique_constraints(table)
            ),
            "checks": sorted(
                c["sqltext"] for c in inspector.get_check_constraints(table)
            ),
        }
        for table in sorted(inspector.get_table_names())
    }


def find_orphans(tables: dict[str, list[dict]]) -> list[str]:
    """Megkeresi azokat a sorokat, amelyek nem létező rekordra hivatkoznak."""
    orphans = []
    for table in Base.metadata.sorted_tables:
        for key in table.foreign_keys:
            parent_ids = {row[key.column.name] for row in tables[key.column.table.name]}
            orphans += [
                f"{table.name}.{key.parent.name}={row[key.parent.name]}"
                for row in tables[table.name]
                if row[key.parent.name] not in parent_ids
            ]
    return orphans


def describe_rosters(session: Session) -> dict[str, dict]:
    """Minden raidre lefuttatja a szabályt."""
    rosters = {}
    for raid in session.scalars(select(Raid).order_by(Raid.id)):
        result = build_roster(to_requirements(raid), load_candidates(session, raid))
        rosters[str(raid.id)] = {
            "selected": [c.character_id for c in result.selected],
            "benched": [
                [b.candidate.character_id, b.reason.value] for b in result.benched
            ],
            "missing": {role.value: count for role, count in result.missing.items()},
        }
    return rosters


def take_snapshot(engine: Engine) -> dict:
    """Az adatbázis összehasonlítható leírása, séma, tartalom és a szabály eredménye."""
    with Session(engine) as session:
        tables = {
            table.name: [
                dict(row)
                for row in session.execute(
                    select(table).order_by(table.c.id)
                ).mappings()
            ]
            for table in Base.metadata.sorted_tables
        }
        rosters = describe_rosters(session)
    if orphans := find_orphans(tables):
        raise BackupError(f"Hibás kapcsolatok: {', '.join(orphans)}")
    return {
        "schema": fingerprint(describe_schema(engine)),
        "tables": {
            name: {"rows": len(rows), "content": fingerprint(rows)}
            for name, rows in tables.items()
        },
        "rosters": rosters,
    }


def compare_snapshots(expected: dict, actual: dict) -> None:
    """BackupErrort dob, ha a két adatbázis bármiben eltér."""
    different = [key for key in expected if expected[key] != actual.get(key)]
    if different:
        raise BackupError(f"Az adatbázisok eltérnek: {', '.join(different)}")


def check_sequences(engine: Engine) -> None:
    """Ellenőrzi, hogy az új rekordok azonosítója ütközne-e a meglévőkkel."""
    with engine.connect() as connection:
        for table in Base.metadata.sorted_tables:
            last_id = connection.scalar(select(func.max(table.c.id))) or 0
            next_id = connection.scalar(
                text("SELECT nextval(pg_get_serial_sequence(:table, 'id'))"),
                {"table": table.name},
            )
            if next_id <= last_id:
                raise BackupError(f"Azonosítóütközés lenne: {table.name}")


def file_hash(path: Path) -> str:
    """A fájl SHA-256 fingerprintje."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def create_backup(
    database_url: str, source_id: str, version: str, folder: Path
) -> Path:
    """Mentést készít, JSON-fájlba írja az idejét, forrását és tartalmát."""
    folder.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(UTC)
    path = folder / f"{created_at:%Y%m%dT%H%M%SZ}_{source_id}.dump"
    with open_engine(database_url) as engine:
        snapshot = take_snapshot(engine)
        command = ["pg_dump", "-Fc", "--no-owner", "--no-acl", "--table=public.*"]
        with path.open("wb") as file:
            run_postgres_tool(version, database_url, command, stdout=file)
        # ha mentés közben változott valami, a mentés nem végleges
        compare_snapshots(snapshot, take_snapshot(engine))
    metadata = {
        "created_at": created_at.isoformat(),
        "source_id": source_id,
        "postgres_version": version,
        "sha256": file_hash(path),
        "snapshot": snapshot,
    }
    path.with_suffix(".json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def load_backup_metadata(path: Path, source_id: str) -> dict:
    """Beolvassa a mentés adatait, és ellenőrzi, hogy sértetlen-e és jó helyről való."""
    metadata_path = path.with_suffix(".json")
    if not path.is_file() or not metadata_path.is_file():
        raise BackupError(f"Hiányzó mentés: {path.name}")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        is_intact = metadata["sha256"] == file_hash(path)
        is_from_source = metadata["source_id"] == source_id
    except (ValueError, KeyError) as error:
        raise BackupError(
            f"Olvashatatlan mentési adatok: {metadata_path.name}"
        ) from error
    if not is_intact:
        raise BackupError(f"Sérült mentés: {path.name}")
    if not is_from_source:
        raise BackupError(f"A mentés másik adatbázisból készült: {path.name}")
    return metadata


def restore_and_verify(database_url: str, path: Path, source_id: str) -> None:
    """Visszaállítja a mentést egy üres adatbázisba, majd összeveti az eredeti adatokkal.

    Ha a céladatbázisban már vannak táblák, a visszaállítás egy korábbi futáskor
    már sikerült, mert csak teljes egészében mehet végbe. Ilyenkor nem állítja
    vissza újra, csak ellenőriz.
    """
    metadata = load_backup_metadata(path, source_id)
    with open_engine(database_url) as engine:
        wait_until_ready(engine)
        if inspect(engine).get_table_names():
            logger.info("A céladatbázis nem üres, csak ellenőrzés következik.")
        else:
            command = ["pg_restore", "--no-owner", "--no-acl", "--single-transaction"]
            command += ["--exit-on-error", "-d", prepare_url(database_url).database]
            with path.open("rb") as file:
                run_postgres_tool(
                    metadata["postgres_version"], database_url, command, stdin=file
                )
        compare_snapshots(metadata["snapshot"], take_snapshot(engine))
        check_sequences(engine)


def wait_until_ready(engine: Engine, timeout: float = 120) -> None:
    """Megvárja, amíg az adatbázis fogadja a kapcsolatokat."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with engine.connect():
                return
        except OperationalError as error:
            if time.monotonic() >= deadline:
                raise BackupError("Az adatbázis nem fogad kapcsolatot.") from error
            time.sleep(1)


@contextmanager
def local_database(version: str) -> Iterator[str]:
    """Ideiglenes helyi PostgreSQL a próbához, a végén törlődik."""
    name = f"raidroster-proba-{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    docker(
        *("run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD"),
        *("-p", f"{LOCAL_HOST}::5432", f"postgres:{version}-alpine"),
        env=os.environ | {"POSTGRES_PASSWORD": password},
        stdout=subprocess.PIPE,
    )
    try:
        output = docker(
            "port", name, "5432/tcp", stdout=subprocess.PIPE
        ).stdout.decode()
        port = output.strip().rsplit(":", 1)[1]
        yield f"postgresql://postgres:{password}@{LOCAL_HOST}:{port}/postgres"
    finally:
        docker("stop", name, stdout=subprocess.PIPE)
