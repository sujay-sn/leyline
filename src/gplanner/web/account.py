"""Pushes a collection (the account data read with your cookies) to ``POST /api/account-data``.

The planner, which has no cookies, plans from the latest one (DESIGN.md, M11b
phase 3 plan). Same host and tokens as the snapshot push.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from gplanner.config import Settings
from gplanner.web.access import ACCESS_REFUSED, access_headers, is_access_refusal, redact
from gplanner.web.client import HEADERS, WebIngestError

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_DETAIL_LIMIT = 200


def resolve_account_url(ingest_url: str) -> str:
    """The app's ``/api/account-data``, on the same host as ``WEB_INGEST_URL``."""
    parsed = urlsplit(ingest_url.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise WebIngestError(
            f"WEB_INGEST_URL must be a valid http:// or https:// URL, got {ingest_url!r}"
        )
    return urlunsplit((parsed.scheme, parsed.netloc, "/api/account-data", "", ""))


@dataclass(frozen=True)
class AccountPushResult:
    id: str
    collected_at: str
    server_day: str


def _detail(raw: str, secrets: tuple[str | None, ...]) -> str:
    text = raw
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if isinstance(parsed, Mapping) and isinstance(parsed.get("error"), str):
        text = parsed["error"]
    cleaned = redact(" ".join(text.split()), *secrets)
    return cleaned if len(cleaned) <= _DETAIL_LIMIT else cleaned[: _DETAIL_LIMIT - 3] + "..."


async def push_account_data(
    settings: Settings,
    body: str,
    *,
    timeout_seconds: float = 30.0,
    max_retries: int = 2,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AccountPushResult:
    """POST a collection's JSON (``collection.dumps``) to the app."""
    if settings.web_ingest_url is None:
        raise WebIngestError("WEB_INGEST_URL is not set.")
    token = (settings.web_ingest_token or "").strip()
    if not token:
        raise WebIngestError("WEB_INGEST_TOKEN is not set.")
    url = resolve_account_url(settings.web_ingest_url)
    access = access_headers(settings)
    secrets = (token, *access.values())
    headers = {**HEADERS, **access, "Authorization": f"Bearer {token}"}
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for attempt in range(max_retries + 1):
            try:
                # Never follow a redirect: from Access it leads to a login page.
                async with session.post(url, data=body.encode(), allow_redirects=False) as response:
                    status = response.status
                    if is_access_refusal(status):
                        raise WebIngestError(f"account data: {ACCESS_REFUSED} (HTTP {status})")
                    text = await response.text(errors="replace")
                    if status in (200, 201):
                        try:
                            parsed = json.loads(text)
                        except ValueError:
                            raise WebIngestError("account data: the answer isn't JSON.") from None
                        if not isinstance(parsed, Mapping) or not isinstance(parsed.get("id"), str):
                            raise WebIngestError("account data: the answer has no id.")
                        return AccountPushResult(
                            id=parsed["id"],
                            collected_at=str(parsed.get("collected_at") or ""),
                            server_day=str(parsed.get("server_day") or ""),
                        )
                    if status in _RETRYABLE_STATUSES and attempt < max_retries:
                        await sleep(0.5 * (2**attempt))
                        continue
                    detail = _detail(text, secrets)
                    raise WebIngestError(
                        f"account data: HTTP {status}: {detail}"
                        if detail
                        else f"account data: HTTP {status}"
                    )
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < max_retries:
                    await sleep(0.5 * (2**attempt))
                    continue
                raise WebIngestError(
                    f"account data: {redact(f'{type(exc).__name__}: {exc}', *secrets)}"
                ) from None
    raise WebIngestError("account data: exhausted retries")  # pragma: no cover
