"""The planner's queue and Refresh requests in the app (DESIGN.md, M11b phase 3 plan).

``gplanner plan --serve`` claims runs and reports how they ended; ``gplanner
collect --auto`` asks whether a Refresh is waiting.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from gplanner.config import Settings
from gplanner.web.access import ACCESS_REFUSED, access_headers, is_access_refusal, redact
from gplanner.web.client import HEADERS, WebIngestError

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class PlanRun:
    id: str
    reason: str
    requested_at: str


async def _call(
    settings: Settings,
    method: str,
    path: str,
    body: Any = None,
    *,
    label: str,
    timeout_seconds: float = 15.0,
    max_retries: int = 2,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[int, Any]:
    """One call to the app: (status, parsed JSON or None). Errors name ``label``."""
    if settings.web_ingest_url is None:
        raise WebIngestError(f"{label}: WEB_INGEST_URL is not set.")
    token = (settings.web_ingest_token or "").strip()
    if not token:
        raise WebIngestError(f"{label}: WEB_INGEST_TOKEN is not set.")
    parsed_url = urlsplit(settings.web_ingest_url.strip())
    url = urlunsplit((parsed_url.scheme, parsed_url.netloc, path, "", ""))
    access = access_headers(settings)
    secrets = (token, *access.values())
    headers = {**HEADERS, **access, "Authorization": f"Bearer {token}"}
    payload = None if body is None else json.dumps(body)
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for attempt in range(max_retries + 1):
            try:
                async with session.request(
                    method, url, data=payload, allow_redirects=False
                ) as response:
                    status = response.status
                    if is_access_refusal(status):
                        raise WebIngestError(f"{label}: {ACCESS_REFUSED} (HTTP {status})")
                    if status in _RETRYABLE_STATUSES and attempt < max_retries:
                        await sleep(0.5 * (2**attempt))
                        continue
                    text = await response.text(errors="replace")
                    try:
                        return status, json.loads(text) if text.strip() else None
                    except ValueError:
                        return status, None
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < max_retries:
                    await sleep(0.5 * (2**attempt))
                    continue
                raise WebIngestError(
                    f"{label}: {redact(f'{type(exc).__name__}: {exc}', *secrets)}"
                ) from None
    raise WebIngestError(f"{label}: exhausted retries")  # pragma: no cover


def _error(label: str, status: int, parsed: Any) -> WebIngestError:
    detail = parsed.get("error") if isinstance(parsed, Mapping) else None
    return WebIngestError(f"{label}: HTTP {status}" + (f": {detail}" if detail else ""))


async def claim_plan_run(settings: Settings, **kwargs: Any) -> PlanRun | None:
    """The next run to do, leased to this planner, or None when the queue is empty."""
    status, parsed = await _call(settings, "POST", "/api/plan/claim", label="plan queue", **kwargs)
    if status == 204:
        return None
    run = parsed.get("run") if isinstance(parsed, Mapping) else None
    if status != 200 or not isinstance(run, Mapping) or not isinstance(run.get("id"), str):
        raise _error("plan queue", status, parsed)
    return PlanRun(run["id"], str(run.get("reason") or ""), str(run.get("requested_at") or ""))


async def finish_plan_run(
    settings: Settings, run_id: str, *, ok: bool, message: str, **kwargs: Any
) -> None:
    body = {"status": "done" if ok else "failed", "message": message[:500]}
    status, parsed = await _call(
        settings, "POST", f"/api/plan/runs/{run_id}/finish", body, label="plan queue", **kwargs
    )
    if status != 200:
        raise _error("plan queue", status, parsed)


async def refresh_requested(settings: Settings, **kwargs: Any) -> str | None:
    """When a Refresh from HoYoLAB was asked for in the app, or None."""
    status, parsed = await _call(
        settings, "GET", "/api/account-data/refresh", label="refresh check", **kwargs
    )
    if status != 200 or not isinstance(parsed, Mapping):
        raise _error("refresh check", status, parsed)
    at = parsed.get("refresh_requested_at")
    return at if isinstance(at, str) else None
