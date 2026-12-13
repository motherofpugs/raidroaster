import argparse
import logging
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
STOP_TIMEOUT = 15

logger = logging.getLogger("start")


def build_commands(maintenance: str) -> dict[str, list[str]]:
    """Az elindítandó komponensek parancsai."""
    python = sys.executable
    commands = {
        "backend": [python, "-m", "uvicorn", "backend.main:app"],
        "frontend": [
            *(python, "-m", "streamlit", "run", "frontend/app.py"),
            *("--server.headless", "true"),
        ],
    }
    if maintenance != "off":
        # --approve-delete szándékosan nincs itt, a start.py sosem töröl és cserél
        commands["maintenance"] = [python, "-m", "maintenance", maintenance]
    return commands


def start_all(commands: dict[str, list[str]]) -> dict[str, subprocess.Popen]:
    """Külön folyamatban elindítja a komponenseket."""
    processes = {}
    for name, command in commands.items():
        processes[name] = subprocess.Popen(command, cwd=ROOT_DIR)
        logger.info("Elindult: %s (pid %s)", name, processes[name].pid)
    return processes


def watch(processes: dict[str, subprocess.Popen]) -> None:
    """Addig vár, amíg a backend és a frontend fut."""
    reported = set()
    while True:
        for name, process in processes.items():
            code = process.poll()
            if code is None or name in reported:
                continue
            if name != "maintenance":
                logger.error("A(z) %s leállt (kód: %s), minden leáll.", name, code)
                return
            # a check egyszer fut le, utána nyugodtan kiléphet
            level = logging.INFO if code == 0 else logging.ERROR
            logger.log(level, "A karbantartó ellenőrzés véget ért (kód: %s).", code)
            reported.add(name)
        time.sleep(1)


def stop_all(processes: dict[str, subprocess.Popen]) -> None:
    """Megvárja a szabályos leállást, ami nem áll le, azt kilövi."""
    deadline = time.monotonic() + STOP_TIMEOUT
    for name, process in processes.items():
        try:
            process.wait(timeout=max(deadline - time.monotonic(), 0))
        except subprocess.TimeoutExpired:
            logger.warning("A(z) %s nem állt le időben, leállítás.", name)
            process.terminate()
            process.wait()
        logger.info("Leállt: %s (kód: %s)", name, process.returncode)


def parse_arguments() -> argparse.Namespace:
    """A parancssor feldolgozása."""
    parser = argparse.ArgumentParser(
        description="A RaidRoster backendje, frontendje és karbantartó ellenőrzése."
    )
    parser.add_argument(
        "--maintenance",
        choices=("check", "run", "off"),
        default="check",
        help="check: egyszeri ellenőrzés, run: időzített ellenőrzés, off: nincs",
    )
    return parser.parse_args()


def main() -> int:
    """Indítás, figyelés és leállítás Ctrl+C-re vagy egy komponens hibájára."""
    arguments = parse_arguments()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    processes = start_all(build_commands(arguments.maintenance))
    logger.info("Felület: http://localhost:8501, leállítás: Ctrl+C")
    exit_code = 0
    try:
        watch(processes)
        exit_code = 1
        # egy komponens elszállt, a többit le kell lőni
        for process in processes.values():
            if process.poll() is None:
                process.terminate()
    except KeyboardInterrupt:
        # a Ctrl+C a gyerekfolyamatokhoz is eljut, azok maguktól leállnak
        logger.info("Leállítás...")
    try:
        stop_all(processes)
    except KeyboardInterrupt:
        logger.warning("Második Ctrl+C, azonnali leállítás.")
        for process in processes.values():
            process.kill()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
