from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum


class Action(Enum):
    """Mit kell tenni az ellenőrzés után."""

    NONE = "nincs teendő"
    SWAP = "csere szükséges"
    ERROR = "hiba"


@dataclass(frozen=True)
class Decision:
    """A döntés és az indoka."""

    action: Action
    reason: str


def decide(
    *,
    status: str,
    expires_at: datetime | None,
    maintenance_at: datetime | None,
    request_completed: bool,
    now: datetime,
    renew_before: timedelta,
) -> Decision:
    """Eldönti, hogy le kell-e cserélni az adatbázist.

    Csere akkor kell, ha eljött a tervezett karbantartás ideje, vagy hamarosan lejár
    az adatbázis. Ha az adatbázis nem érhető el, hibát jelez, és nem cserél, mert
    ilyenkor nem lehet friss mentést készíteni.

    A pontos időt a hívó adja át a now paraméterben, így a függvény könnyen
    tesztelhető. Minden időpontnak tartalmaznia kell az időzónát is.
    """
    if status != "available":
        return Decision(Action.ERROR, f"az adatbázis állapota: {status}")
    if expires_at is not None and expires_at <= now:
        return Decision(Action.ERROR, "az adatbázis már lejárt")
    if maintenance_at is not None and maintenance_at <= now and not request_completed:
        return Decision(Action.SWAP, "elérkezett a tervezett karbantartás ideje")
    if expires_at is not None and expires_at - now <= renew_before:
        return Decision(Action.SWAP, "hamarosan lejár az adatbázis")
    return Decision(Action.NONE, "az adatbázis elérhető, és nem jár le hamarosan")
