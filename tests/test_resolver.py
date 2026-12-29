"""Tests for exact OpenF1 meeting and session resolution."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from f1radio.exceptions import SessionNotFoundError
from f1radio.resolver import resolve_from_rows, resolve_session


def meeting(
    key=10, name="Canadian Grand Prix", country="Canada",
    circuit="Montréal", year=2026,
):
    return {
        "meeting_key": key,
        "meeting_name": name,
        "country_name": country,
        "circuit_short_name": circuit,
        "year": year,
    }


def session(key, meeting_key=10, name="Race", kind="Race", cancelled=False):
    return {
        "session_key": key,
        "meeting_key": meeting_key,
        "session_name": name,
        "session_type": kind,
        "is_cancelled": cancelled,
    }


@pytest.mark.parametrize(
    "query", ["Canadian Grand Prix", "Canada", "Montréal"]
)
def test_meeting_exact_names_and_circuit_aliases(query):
    row = resolve_from_rows(
        [meeting()], [session(100)], 2026, query, "R"
    )
    assert row["session_key"] == 100
    assert row["_meeting"]["meeting_key"] == 10
    assert row["_race_name"] == "Canadian Grand Prix"


def test_sprint_weekend_selects_race_by_session_name():
    rows = [
        session(101, name="Sprint", kind="Race"),
        session(102, name="Race", kind="Race"),
    ]
    assert resolve_from_rows([meeting()], rows, 2026, "Canada", "R")[
        "session_key"
    ] == 102
    assert resolve_from_rows([meeting()], rows, 2026, "Canada", "S")[
        "session_key"
    ] == 101


def test_qualifying_weekend_selects_qualifying_not_sprint_qualifying():
    rows = [
        session(101, name="Sprint Qualifying", kind="Qualifying"),
        session(102, name="Qualifying", kind="Qualifying"),
    ]
    assert resolve_from_rows([meeting()], rows, 2026, "Canada", "Q")[
        "session_key"
    ] == 102
    assert resolve_from_rows([meeting()], rows, 2026, "Canada", "SQ")[
        "session_key"
    ] == 101


def test_old_sprint_shootout_is_not_regular_qualifying():
    row = session(102, name="Sprint Shootout", kind="Qualifying")
    race = meeting(year=2023)
    with pytest.raises(SessionNotFoundError):
        resolve_from_rows([race], [row], 2023, "Canada", "Q")
    assert resolve_from_rows([race], [row], 2023, "Canada", "SS")[
        "session_key"
    ] == 102


def test_practice_uses_exact_practice_name():
    rows = [
        session(101, name="Practice 1", kind="Practice"),
        session(102, name="Practice 2", kind="Practice"),
        session(103, name="Practice 3", kind="Practice"),
    ]
    assert [
        resolve_from_rows([meeting()], rows, 2026, "Canada", f"FP{i}")[
            "session_key"
        ]
        for i in range(1, 4)
    ] == [101, 102, 103]


def test_cancelled_race_is_ignored():
    rows = [
        session(101, cancelled=True),
        session(102),
    ]
    assert resolve_from_rows([meeting()], rows, 2026, "Canada", "R")[
        "session_key"
    ] == 102


def test_only_cancelled_session_is_reported_missing():
    with pytest.raises(SessionNotFoundError, match="No session found"):
        resolve_from_rows(
            [meeting()], [session(101, cancelled=True)], 2026, "Canada", "R"
        )


def test_country_ambiguity_does_not_select_a_random_grand_prix():
    meetings = [
        meeting(10, "Emilia Romagna Grand Prix", "Italy", "Imola", year=2025),
        meeting(11, "Italian Grand Prix", "Italy", "Monza", year=2025),
    ]
    rows = [session(100, meeting_key=10), session(101, meeting_key=11)]
    with pytest.raises(ValueError, match="ambiguous"):
        resolve_from_rows(meetings, rows, 2025, "Italy", "R")
    assert resolve_from_rows(meetings, rows, 2025, "Monza", "R")[
        "session_key"
    ] == 101
    assert resolve_from_rows(meetings, rows, 2025, "Imola", "R")[
        "session_key"
    ] == 100


def test_cancelled_meeting_and_preseason_testing_are_excluded():
    meetings = [
        meeting(20, "Pre-Season Testing", "Bahrain", "Sakhir"),
        {
            **meeting(21, "Bahrain Grand Prix", "Bahrain", "Sakhir"),
            "is_cancelled": True,
        },
        meeting(22, "Bahrain Grand Prix", "Bahrain", "Sakhir"),
    ]
    rows = [
        session(201, meeting_key=20, name="Practice 1", kind="Practice"),
        session(202, meeting_key=21, cancelled=True),
        session(203, meeting_key=22),
    ]
    assert resolve_from_rows(meetings, rows, 2026, "Bahrain Grand Prix", "R")[
        "session_key"
    ] == 203
    assert resolve_from_rows(meetings, rows, 2026, "Bahrain", "R")[
        "session_key"
    ] == 203


def test_cancelled_and_duplicate_session_matching_is_not_order_dependent():
    rows = [
        session(101, cancelled=True),
        session(102),
        session(103),
    ]
    with pytest.raises(ValueError, match="Multiple Race sessions"):
        resolve_from_rows([meeting()], rows, 2026, "Canada", "R")


def test_no_fuzzy_guess_for_weak_or_unknown_race_name():
    with pytest.raises(SessionNotFoundError, match="Available meetings"):
        resolve_from_rows(
            [meeting()], [session(101)], 2026, "zz", "R"
        )


def test_fuzzy_tie_is_rejected_as_ambiguous():
    meetings = [
        meeting(20, "Australian Grand Prix", "Australia", "Melbourne"),
        meeting(21, "Austrian Grand Prix", "Austria", "Spielberg"),
    ]
    with pytest.raises(ValueError, match="ambiguous"):
        resolve_from_rows(meetings, [], 2026, "Grand Prx", "R")


def test_meeting_lookup_is_exact_and_does_not_fall_back_to_same_country():
    meetings = [
        meeting(10, "Chinese Grand Prix", "China", "Shanghai"),
        meeting(11, "Miami Grand Prix", "United States", "Miami"),
    ]
    rows = [session(100, meeting_key=10), session(101, meeting_key=11)]
    assert resolve_from_rows(meetings, rows, 2026, "Miami", "R")[
        "session_key"
    ] == 101
    assert resolve_from_rows(meetings, rows, 2026, "China", "R")[
        "session_key"
    ] == 100


def test_client_fetches_unfiltered_session_rows_once():
    client = Mock()
    client.get_meetings.return_value = [meeting()]
    client.get_sessions.return_value = [
        session(101, name="Sprint", kind="Race"),
        session(102, name="Race", kind="Race"),
    ]
    result = resolve_session(client, 2026, "Canada", "R")
    assert result["session_key"] == 102
    client.get_meetings.assert_called_once_with(year=2026)
    client.get_sessions.assert_called_once_with(year=2026)


def test_short_circuit_token_cannot_resolve_to_unrelated_gp():
    meetings = [meeting(2, "Spanish Grand Prix", "Spain", "Catalunya"),
                meeting(3, "Belgian Grand Prix", "Belgium", "Spa-Francorchamps"),
                meeting(4, "Australian Grand Prix", "Australia", "Melbourne")]
    rows = [session(n, n) for n in (2, 3, 4)]
    assert resolve_from_rows(meetings, rows, 2026, "Spa", "R")["session_key"] == 3
    with pytest.raises(SessionNotFoundError):
        resolve_from_rows(meetings, rows, 2026, "us", "R")


def test_historical_shootout_alias_does_not_select_regular_qualifying():
    rows = [session(1, name="Qualifying", kind="Qualifying"),
            session(2, name="Sprint Qualifying", kind="Qualifying")]
    assert resolve_from_rows([meeting()], rows, 2026, "Canada", "SS")["session_key"] == 2


@pytest.mark.parametrize("circuit", ["---", "   ", "鈴鹿"])
def test_alias_that_normalizes_to_empty_does_not_match(circuit):
    rows = [meeting(10, "River Grand Prix", "North", circuit)]
    with pytest.raises(SessionNotFoundError):
        resolve_from_rows(rows, [session(100)], 2026, "Zzzzz", "R")
    for query in ("River", "North"):
        assert resolve_from_rows(rows, [session(100)], 2026, query, "R")["session_key"] == 100

    rows.append(meeting(20, "Harbor Grand Prix", "South", "Coastal"))
    sessions = [session(100), session(200, 20)]
    assert resolve_from_rows(rows, sessions, 2026, "Harbor", "R")["session_key"] == 200


def test_partial_match_still_ignores_null_alias_and_uses_accents():
    rows = [meeting(10, "River Grand Prix", "North", None)]
    rows.append(meeting(20, "Harbor Grand Prix", "South", "Montréal"))
    sessions = [session(100), session(200, 20)]
    assert resolve_from_rows(rows, sessions, 2026, "the Montréal race", "R")["session_key"] == 200
    assert resolve_from_rows(rows, sessions, 2026, "River Grand", "R")["session_key"] == 100
