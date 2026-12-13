"""Reads the teams the last plan was building, from ``GET /api/plan/lock``.

Auto-pilot keeps those teams until both are built (``recommend(locked_teams=...)``). The
answer is the active, building teams of the newest plan in the app, as the plan had them,
so a team the meta has since dropped can still be kept. Each is keyed by its members,
the same way the meta's teams are, so a plan made before member keys still matches.

When the app can't be reached, there's no lock for that run, and the run says so.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from gplanner.config import Settings
from gplanner.meta.schema import MetaTeam, MetaTeamSlot
from gplanner.planner.recommend import team_key_from_members
from gplanner.web.access import access_headers
from gplanner.web.client import WebIngestError
from gplanner.web.settings import _get_json, resolve_settings_url


def resolve_lock_url(ingest_url: str) -> str:
    """The app's ``/api/plan/lock``, on the same host as ``WEB_INGEST_URL``."""
    return resolve_settings_url(ingest_url).removesuffix("/api/settings") + "/api/plan/lock"


def _team_from_plan(raw: Mapping[str, Any]) -> MetaTeam | None:
    """A planned team as a meta team, or None when it can't be read."""
    slots_raw = raw.get("slots")
    name = raw.get("name")
    if not isinstance(slots_raw, list) or len(slots_raw) != 4 or not isinstance(name, str):
        return None
    slots: list[MetaTeamSlot] = []
    for slot in slots_raw:
        if not isinstance(slot, Mapping):
            return None
        character, role = slot.get("requested_character"), slot.get("role")
        if not isinstance(character, str) or not character or not isinstance(role, str):
            return None
        subs = slot.get("substitutes_listed")
        slots.append(
            MetaTeamSlot(
                character=character,
                role=role,
                required=slot.get("required") is True,
                substitutes=tuple(s for s in subs if isinstance(s, str))
                if isinstance(subs, list)
                else (),
            )
        )
    mode = raw.get("mode") if isinstance(raw.get("mode"), str) and raw.get("mode") else "abyss"
    rank = raw.get("meta_rank")
    usage = raw.get("usage_pct")
    archetype = raw.get("archetype")
    return MetaTeam(
        key=team_key_from_members(tuple(slots), mode),
        name=name,
        archetype=archetype if isinstance(archetype, str) else "",
        rank=rank if isinstance(rank, int) and not isinstance(rank, bool) and rank > 0 else 999,
        usage_pct=float(usage)
        if isinstance(usage, int | float) and not isinstance(usage, bool)
        else None,
        mode=mode,
        slots=tuple(slots),
    )


def parse_lock(body: Any) -> tuple[tuple[MetaTeam, ...], tuple[str, ...]]:
    """The locked teams in the app's answer, and a warning for any it couldn't read."""
    if not isinstance(body, Mapping) or not isinstance(body.get("teams"), list):
        raise WebIngestError("plan lock: the answer has no list of teams")
    teams: list[MetaTeam] = []
    warnings: list[str] = []
    for raw in body["teams"]:
        team = _team_from_plan(raw) if isinstance(raw, Mapping) else None
        if team is None:
            warnings.append("Plan lock: a team from the last plan couldn't be read. Left out.")
        elif all(team.key != t.key for t in teams):
            teams.append(team)
    return tuple(teams), tuple(warnings)


async def fetch_locked_teams(
    settings: Settings,
    *,
    timeout_seconds: float = 10.0,
    max_retries: int = 2,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[tuple[MetaTeam, ...], tuple[str, ...]]:
    """The teams the last plan was building, and warnings. Empty when there are none."""
    if settings.web_ingest_url is None:
        return (), ()
    try:
        body = await _get_json(
            resolve_lock_url(settings.web_ingest_url),
            label="plan lock",
            token=settings.web_ingest_token,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            sleep=sleep,
            access=access_headers(settings),
        )
        return parse_lock(body)
    except WebIngestError as exc:
        return (), (
            f"Couldn't read the teams the last plan was building ({exc}), "
            "so auto-pilot picked its teams afresh.",
        )
