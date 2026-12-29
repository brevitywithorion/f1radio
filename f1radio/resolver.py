# Copyright 2026 4f4d
# Licensed under the Apache License, Version 2.0

"""Resolve public session selectors to a unique OpenF1 session."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List

from f1radio.exceptions import SessionNotFoundError
from f1radio.utils import fuzzy_match_race, resolve_session_type
from thefuzz import process as fuzz_process


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    plain = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def _meeting_aliases(meeting: Dict[str, Any]) -> List[str]:
    return [
        value
        for key in (
            "meeting_name",
            "meeting_official_name",
            "country_name",
            "circuit_short_name",
        )
        if (value := meeting.get(key))
    ]


def _select_meeting(
    race: str, meetings: Iterable[Dict[str, Any]], year: int
) -> Dict[str, Any]:
    candidates = [
        meeting
        for meeting in meetings
        if not (
            _is_cancelled(meeting)
            or "pre season testing" in _norm(meeting.get("meeting_name"))
        )
    ]
    query = _norm(race)
    if not query:
        raise ValueError("Race name must not be empty.")

    exact = [
        meeting
        for meeting in candidates
        if any(query == _norm(alias) for alias in _meeting_aliases(meeting))
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        names = ", ".join(
            sorted(str(m.get("meeting_name", "Unknown")) for m in exact)
        )
        raise ValueError(
            f"Race name {race!r} is ambiguous across multiple meetings: {names}."
        )

    if len(query) < 4:
        circuits = [m for m in candidates if len(query) >= 3 and
                    query in _norm(m.get("circuit_short_name")).split()]
        if len(circuits) == 1:
            return circuits[0]
        available = ", ".join(str(m.get("meeting_name")) for m in candidates)
        error = SessionNotFoundError(year, race, "meeting")
        error.args = (f"{error} Available meetings: {available}.",)
        raise error

    alias_matches = []
    for meeting in candidates:
        if any(
            len(query) >= 4
            and normalized
            and (query in normalized or normalized in query)
            for normalized in (_norm(alias) for alias in _meeting_aliases(meeting))
        ):
            alias_matches.append(meeting)
    if len(alias_matches) == 1:
        return alias_matches[0]
    if len(alias_matches) > 1:
        names = ", ".join(
            sorted(str(m.get("meeting_name", "Unknown")) for m in alias_matches)
        )
        raise ValueError(f"Race name {race!r} is ambiguous: {names}.")

    names = list(dict.fromkeys(
        str(meeting.get("meeting_name"))
        for meeting in candidates
        if meeting.get("meeting_name")
    ))
    match = fuzzy_match_race(race, names, threshold=82)
    if match:
        ranked = fuzz_process.extract(race, names, limit=len(names))
        top_score = max((score for _, score in ranked), default=0)
        top_names = [name for name, score in ranked if score == top_score]
        if top_score >= 82 and len(top_names) > 1:
            raise ValueError(
                f"Race name {race!r} is ambiguous: {', '.join(top_names)}."
            )
        selected = [
            meeting
            for meeting in candidates
            if _norm(meeting.get("meeting_name")) == _norm(match)
        ]
        if len(selected) == 1:
            return selected[0]
    available = ", ".join(names)
    error = SessionNotFoundError(year, race, "meeting")
    if available:
        error.args = (f"{error} Available meetings: {available}.",)
    raise error


def _is_cancelled(session: Dict[str, Any]) -> bool:
    value = session.get("is_cancelled", False)
    return value is True or str(value).casefold() in {"true", "1", "yes"}


def resolve_from_rows(
    meetings: List[Dict[str, Any]],
    sessions: List[Dict[str, Any]],
    year: int,
    race: str,
    session_abbrev: str,
) -> Dict[str, Any]:
    """Resolve a session from OpenF1 rows, preserving the loader's row shape."""
    full_name = resolve_session_type(session_abbrev)
    year_meetings = [
        meeting for meeting in meetings
        if meeting.get("year") in (None, year)
    ]
    meeting = _select_meeting(race, year_meetings, year)
    meeting_key = meeting.get("meeting_key")
    if meeting_key is None:
        raise SessionNotFoundError(year, race, full_name)

    target = _norm(full_name)
    matching = [
        session
        for session in sessions
        if session.get("meeting_key") == meeting_key
        and target == _norm(session.get("session_name"))
        and not _is_cancelled(session)
    ]
    if not matching and target == "sprint shootout":
        matching = [
            s for s in sessions if s.get("meeting_key") == meeting_key
            and _norm(s.get("session_name")) == "sprint qualifying" and not _is_cancelled(s)
        ]
    if len(matching) != 1:
        if len(matching) > 1:
            details = ", ".join(
                f"{s.get('session_name')} (key {s.get('session_key')})"
                for s in matching
            )
            raise ValueError(
                f"Multiple {full_name} sessions found for "
                f"{meeting.get('meeting_name')}: {details}. Choose an exact session key."
            )
        available = [
            f"{s.get('session_name')} (key {s.get('session_key')})"
            for s in sessions
            if s.get("meeting_key") == meeting_key and not _is_cancelled(s)
        ]
        error = SessionNotFoundError(year, race, full_name)
        if available:
            error.args = (f"{error} Available sessions: {', '.join(available)}.",)
        raise error

    result = dict(matching[0])
    result["_meeting"] = meeting
    result["_race_name"] = meeting.get("meeting_name", race)
    return result


def resolve_session(
    client: Any,
    year: int,
    race: str,
    session_abbrev: str,
) -> Dict[str, Any]:
    """Fetch provider rows and resolve the requested event and session."""
    meetings = client.get_meetings(year=year)
    if not meetings:
        raise SessionNotFoundError(year, race, session_abbrev)
    sessions = client.get_sessions(year=year)
    return resolve_from_rows(meetings, sessions, year, race, session_abbrev)
