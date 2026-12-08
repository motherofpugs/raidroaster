import pytest
from sqlalchemy import select

from backend.models import Player, Raid, RaidStatus, RosterEntry
from core.roster import BenchReason

RAID = {
    "name": "Teszt raid",
    "scheduled_at": "2026-01-10T19:00:00Z",
    "tanks": 1,
    "healers": 1,
    "dps": 1,
    "min_item_level": 600,
}


@pytest.fixture
def characters(client, session_factory) -> dict[str, int]:
    """Négy játékos egy-egy karakterrel, a karakterek azonosítóit adja vissza."""
    with session_factory() as session:
        players = [Player(name=f"Játékos {number}") for number in range(1, 5)]
        session.add_all(players)
        session.commit()
        player_ids = [player.id for player in players]

    data = [
        ("Tank", "tank", 610),
        ("Healer", "healer", 610),
        ("Eros", "dps", 630),
        ("Gyenge", "dps", 605),
    ]
    ids = {}
    for player_id, (name, role, item_level) in zip(player_ids, data, strict=True):
        payload = {
            "player_id": player_id,
            "name": name,
            "role": role,
            "item_level": item_level,
        }
        response = client.post("/characters", json=payload)
        assert response.status_code == 201
        ids[name] = response.json()["id"]
    return ids


def create_raid(client, character_ids, **changes) -> int:
    """Raidet hoz létre a megadott jelentkezőkkel, az azonosítóját adja vissza."""
    response = client.post("/raids", json=RAID | changes)
    assert response.status_code == 201
    raid_id = response.json()["id"]
    for character_id in character_ids:
        response = client.post(
            f"/raids/{raid_id}/signups", json={"character_id": character_id}
        )
        assert response.status_code == 201
    return raid_id


def names(members) -> set[str]:
    """Az összeállítás tagjainak neve."""
    return {member["character_name"] for member in members}


def test_signup_preview_and_lock(client, session_factory, characters):
    raid_id = create_raid(client, characters.values())

    preview = client.get(f"/raids/{raid_id}/roster")
    assert preview.status_code == 200
    assert preview.json()["can_start"] is True
    assert names(preview.json()["selected"]) == {"Tank", "Healer", "Eros"}
    assert names(preview.json()["benched"]) == {"Gyenge"}
    with session_factory() as session:
        assert session.scalars(select(RosterEntry)).all() == []

    assert client.post(f"/raids/{raid_id}/lock").status_code == 200
    with session_factory() as session:
        assert session.get(Raid, raid_id).status == RaidStatus.LOCKED
        entries = session.scalars(
            select(RosterEntry).where(RosterEntry.raid_id == raid_id)
        )
        assert {entry.character_id: entry.bench_reason for entry in entries} == {
            characters["Tank"]: None,
            characters["Healer"]: None,
            characters["Eros"]: None,
            characters["Gyenge"]: BenchReason.ROLE_FULL,
        }


def test_benched_player_gets_priority_next_time(client, characters):
    first = create_raid(client, characters.values())
    assert client.post(f"/raids/{first}/lock").status_code == 200

    second = create_raid(
        client, characters.values(), scheduled_at="2026-01-17T19:00:00Z"
    )
    roster = client.get(f"/raids/{second}/roster").json()

    assert names(roster["selected"]) == {"Tank", "Healer", "Gyenge"}
    assert names(roster["benched"]) == {"Eros"}


def test_repeated_requests_are_rejected(client, session_factory, characters):
    raid_id = create_raid(client, characters.values())

    signup = {"character_id": characters["Tank"]}
    assert client.post(f"/raids/{raid_id}/signups", json=signup).status_code == 409
    assert client.post(f"/raids/{raid_id}/lock").status_code == 200
    assert client.post(f"/raids/{raid_id}/lock").status_code == 409
    with session_factory() as session:
        assert len(session.scalars(select(RosterEntry)).all()) == 4


def test_incomplete_raid_cannot_be_locked(client, session_factory, characters):
    raid_id = create_raid(client, [characters["Tank"]])

    assert client.get(f"/raids/{raid_id}/roster").json()["missing"] == {
        "tank": 0,
        "healer": 1,
        "dps": 1,
    }
    assert client.post(f"/raids/{raid_id}/lock").status_code == 409
    with session_factory() as session:
        assert session.get(Raid, raid_id).status == RaidStatus.OPEN


@pytest.mark.parametrize(
    "changes",
    [
        {"tanks": -1},
        {"tanks": 0, "healers": 0, "dps": 0},
        {"name": "  "},
        {"scheduled_at": "2026-01-10T19:00:00"},
    ],
    ids=["negativ-letszam", "nincs-igeny", "ures-nev", "nincs-idozona"],
)
def test_invalid_raid_is_rejected(client, changes):
    assert client.post("/raids", json=RAID | changes).status_code == 422
    assert client.get("/raids").json() == []


def test_missing_raid_returns_404(client):
    response = client.get("/raids/999/roster")

    assert response.status_code == 404
    assert response.json() == {"detail": "Nincs ilyen raid."}


def test_maintenance_mode_blocks_only_writes(client, monkeypatch):
    monkeypatch.setenv("MAINTENANCE_MODE", "true")

    assert client.post("/raids", json=RAID).status_code == 503
    response = client.get("/raids")
    assert response.status_code == 200
    assert response.json() == []
