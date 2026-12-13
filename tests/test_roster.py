from datetime import UTC, datetime, timedelta

import pytest

from core.roster import BenchReason, Candidate, Requirements, Role, build_roster

START = datetime(2026, 1, 1, 18, 0, tzinfo=UTC)
TANK, HEALER, DPS = Role.TANK, Role.HEALER, Role.DPS
LOW, FULL = BenchReason.LOW_ITEM_LEVEL, BenchReason.ROLE_FULL


def cand(
    id: int, role: Role, ilvl: int, benched: int = 0, minute: int = 0
) -> Candidate:
    """A minute a jelentkezés ideje percben a START után."""
    return Candidate(id, id, role, ilvl, START + timedelta(minutes=minute), benched)


@pytest.mark.parametrize(
    "requirements, candidates, selected, benched, missing",
    [
        pytest.param(
            Requirements(1, 1, 2, 600),
            [
                cand(1, TANK, 610),
                cand(2, HEALER, 610),
                cand(3, DPS, 605),
                cand(4, DPS, 620),
                cand(5, DPS, 615),
            ],
            [1, 2, 4, 5],
            {3: FULL},
            {TANK: 0, HEALER: 0, DPS: 0},
            id="normal",
        ),
        pytest.param(
            Requirements(0, 0, 1, 600),
            [cand(1, DPS, 630), cand(2, DPS, 605, benched=1)],
            [2],
            {1: FULL},
            {TANK: 0, HEALER: 0, DPS: 0},
            id="igazsagossag",
        ),
        pytest.param(
            Requirements(0, 0, 2, 600),
            [cand(1, DPS, 600), cand(2, DPS, 599)],
            [1],
            {2: LOW},
            {TANK: 0, HEALER: 0, DPS: 1},
            id="item-level-hatar",
        ),
        pytest.param(
            Requirements(1, 1, 1, 600),
            [cand(1, TANK, 610), cand(2, DPS, 610)],
            [1, 2],
            {},
            {TANK: 0, HEALER: 1, DPS: 0},
            id="nincs-healer",
        ),
        pytest.param(
            Requirements(0, 0, 1, 600),
            [cand(1, DPS, 610, minute=10), cand(2, DPS, 610, minute=5)],
            [2],
            {1: FULL},
            {TANK: 0, HEALER: 0, DPS: 0},
            id="holtverseny",
        ),
        pytest.param(
            Requirements(1, 1, 2, 600),
            [],
            [],
            {},
            {TANK: 1, HEALER: 1, DPS: 2},
            id="nincs-jelentkezo",
        ),
    ],
)
def test_build_roster(requirements, candidates, selected, benched, missing):
    result = build_roster(requirements, candidates)

    assert [c.character_id for c in result.selected] == selected
    assert {b.candidate.character_id: b.reason for b in result.benched} == benched
    assert result.missing == missing
    assert result.can_start == (sum(missing.values()) == 0)


@pytest.mark.parametrize(
    "requirements, message",
    [
        (Requirements(-1, 1, 2, 600), "létszám"),
        (Requirements(0, 0, 0, 600), "Legalább egy"),
        (Requirements(1, 1, 2, -1), "item level"),
    ],
)
def test_invalid_requirements(requirements, message):
    with pytest.raises(ValueError, match=message):
        build_roster(requirements, [])


def test_input_is_not_modified():
    candidates = [cand(1, DPS, 600), cand(2, DPS, 620), cand(3, DPS, 590)]
    original = candidates.copy()

    build_roster(Requirements(0, 0, 1, 600), candidates)

    assert candidates == original
