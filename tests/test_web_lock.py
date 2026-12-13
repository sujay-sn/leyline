"""Reading the teams the last plan was building (``GET /api/plan/lock``). Synthetic data."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from gplanner.config import Settings
from gplanner.web.client import WebIngestError
from gplanner.web.lock import fetch_locked_teams, parse_lock, resolve_lock_url


def _slot(character: str, role: str, subs: list[str] | None = None) -> dict[str, Any]:
    return {
        "slot_index": 0,
        "requested_character": character,
        "role": role,
        "required": not subs,
        # The stand-in the plan used doesn't change which team this is.
        "assigned_character": "Someone Else",
        "assigned_hoyo_id": 1,
        "is_substitute": True,
        "substitutes_listed": subs or [],
        "in_meta": True,
    }


def _planned(name: str, key: str, mode: str | None = "abyss") -> dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "archetype": "Freeze",
        "mode": mode,
        "meta_rank": 4,
        "usage_pct": 2.75,
        "active": True,
        "state": "building",
        "slots": [
            _slot("Skirk", "On-Field DPS"),
            _slot("Escoffier", "Support"),
            _slot("Mona", "Sub-DPS", ["Yelan"]),
            _slot("Furina", "Sub-DPS", ["Mona", "Fischl"]),
        ],
    }


def test_locked_teams_are_keyed_by_their_members() -> None:
    # A plan made before member keys still has the model's key.
    teams, warnings = parse_lock(
        {"generated_at": "2026-12-13T19:00:29+00:00", "teams": [_planned("Skirk Freeze", "old")]}
    )
    assert warnings == ()
    (team,) = teams
    assert team.key == "skirk-escoffier-furina-mona"
    assert team.name == "Skirk Freeze"
    assert (team.rank, team.usage_pct, team.mode) == (4, 2.75, "abyss")
    # The meta's characters, not the stand-ins the plan used.
    assert [s.character for s in team.slots] == ["Skirk", "Escoffier", "Mona", "Furina"]
    assert team.slots[3].substitutes == ("Mona", "Fischl")
    assert team.slots[3].required is False


def test_unreadable_and_repeated_teams_are_left_out() -> None:
    broken = {**_planned("Broken", "b"), "slots": [_slot("Skirk", "On-Field DPS")]}
    no_mode = _planned("Skirk Again", "c", mode=None)
    teams, warnings = parse_lock({"teams": [_planned("Skirk", "a"), broken, no_mode, "nope"]})
    assert [t.name for t in teams] == ["Skirk"]
    assert len(warnings) == 2
    with pytest.raises(WebIngestError):
        parse_lock({"generated_at": None})


def test_no_app_means_no_lock() -> None:
    settings = Settings.load({})
    assert asyncio.run(fetch_locked_teams(settings)) == ((), ())
    assert resolve_lock_url("https://app.example.com/api/ingest") == (
        "https://app.example.com/api/plan/lock"
    )
