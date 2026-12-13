"""What the cookie-free planner reads from the app: the latest collection, and costs
through the Worker's calculator relay (DESIGN.md, M11b phase 3 plan).

HoYoLAB's public calculator refuses Google Cloud, so the planner on the VM asks the
app's Worker instead. Nothing here sends or needs the HoYoLAB cookies.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import aiohttp

from gplanner.collection import Collection, CollectionError, from_jsonable
from gplanner.config import Settings
from gplanner.hoyolab.client import (
    _ELEMENT_IDS,
    TRAVELER_IDS,
    HoyolabError,
    batch_item,
    parse_batch_result,
    talent_groups_from_skill_list,
)
from gplanner.hoyolab.talent_cache import TalentGroupCache
from gplanner.models import BatchCostResult, CostRequest
from gplanner.web.access import ACCESS_REFUSED, access_headers, is_access_refusal, redact
from gplanner.web.client import HEADERS, WebIngestError
from gplanner.web.settings import _get_json

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_MAX_ANSWER_BYTES = 4_000_000


class RelayError(WebIngestError):
    """The app or the calculator behind it didn't give a usable answer."""


def _origin(settings: Settings) -> str:
    if settings.web_ingest_url is None:
        raise RelayError("WEB_INGEST_URL is not set, so there's no app to plan from.")
    parsed = urlsplit(settings.web_ingest_url.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise RelayError(f"WEB_INGEST_URL must be an http:// or https:// URL, got {parsed!r}")
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


async def fetch_account_data(
    settings: Settings,
    *,
    timeout_seconds: float = 30.0,
    max_retries: int = 2,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Collection:
    """The latest collection the PC pushed, checked field by field."""
    body = await _get_json(
        f"{_origin(settings)}/api/account-data/latest",
        label="account data",
        token=settings.web_ingest_token,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        sleep=sleep,
        access=access_headers(settings),
    )
    try:
        return from_jsonable(body)
    except CollectionError as exc:
        raise RelayError(f"account data: the latest collection doesn't fit ({exc})") from None


class CalculatorRelay:
    """The Worker's calculator relay, for one planning run."""

    def __init__(
        self,
        settings: Settings,
        *,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._origin = _origin(settings)
        token = (settings.web_ingest_token or "").strip()
        if not token:
            raise RelayError("WEB_INGEST_TOKEN is not set.")
        self._access = access_headers(settings)
        self._headers = {**HEADERS, **self._access, "Authorization": f"Bearer {token}"}
        self._secrets = (token, *self._access.values())
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._retries = max_retries
        self._sleep = sleep

    async def _request(self, method: str, path: str, body: Any = None) -> Mapping[str, Any]:
        """The calculator's ``data`` for one relayed call. A non-zero retcode is an error."""
        label = f"calculator relay ({path.rsplit('/', 1)[-1].split('?')[0]})"
        payload = None if body is None else json.dumps(body)
        async with aiohttp.ClientSession(timeout=self._timeout, headers=self._headers) as session:
            for attempt in range(self._retries + 1):
                try:
                    async with session.request(
                        method, f"{self._origin}{path}", data=payload, allow_redirects=False
                    ) as response:
                        status = response.status
                        if is_access_refusal(status):
                            raise RelayError(f"{label}: {ACCESS_REFUSED} (HTTP {status})")
                        text = await response.text(errors="replace")
                        if len(text) > _MAX_ANSWER_BYTES:
                            raise RelayError(f"{label}: the answer is too large.")
                        if status in _RETRYABLE_STATUSES and attempt < self._retries:
                            await self._sleep(0.5 * (2**attempt))
                            continue
                        try:
                            parsed = json.loads(text)
                        except ValueError:
                            raise RelayError(f"{label}: HTTP {status}, not JSON") from None
                        if status != 200 or not isinstance(parsed, Mapping):
                            detail = parsed.get("error") if isinstance(parsed, Mapping) else None
                            raise RelayError(
                                redact(
                                    f"{label}: HTTP {status}: {detail or 'no answer'}",
                                    *self._secrets,
                                )
                            )
                        retcode = parsed.get("retcode")
                        if retcode != 0:
                            message = parsed.get("message") or "no message"
                            raise RelayError(
                                f"{label}: the calculator answered {retcode} ({message})"
                            )
                        data = parsed.get("data")
                        return data if isinstance(data, Mapping) else {}
                except (aiohttp.ClientError, TimeoutError) as exc:
                    if attempt < self._retries:
                        await self._sleep(0.5 * (2**attempt))
                        continue
                    detail = redact(f"{type(exc).__name__}: {exc}", *self._secrets)
                    raise RelayError(f"{label}: {detail}") from None
        raise RelayError(f"{label}: exhausted retries")  # pragma: no cover

    async def talent_groups(self, hoyo_id: int, element: str | None) -> dict[str, int]:
        query: dict[str, Any] = {"avatar_id": hoyo_id}
        if hoyo_id in TRAVELER_IDS:
            element_id = _ELEMENT_IDS.get(element or "")
            if element_id is None:
                raise RelayError(f"the Traveler's element ({element!r}) isn't known")
            query["element_attr_id"] = element_id
        data = await self._request("GET", f"/api/calculator/avatar-skills?{urlencode(query)}")
        try:
            return talent_groups_from_skill_list(data.get("list") or ())
        except HoyolabError as exc:
            raise RelayError(str(exc)) from None

    async def batch(self, items: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        return await self._request("POST", "/api/calculator/batch-compute", {"items": list(items)})


async def relay_costs(
    relay: CalculatorRelay, requests: Sequence[CostRequest], cache: TalentGroupCache
) -> tuple[BatchCostResult, list[str]]:
    """Costs and material sources for ``requests``, through the relay in one batch.

    Talent group IDs come from the cache, else from the relay (and are saved).
    A character whose talent list can't be read is priced without talents, and
    the returned warnings say so.
    """
    warnings: list[str] = []
    active = [request for request in requests if not request.is_empty]
    groups: dict[int, dict[str, int]] = {}
    asked = False
    for request in active:
        if not request.talents:
            continue
        element = request.element if request.hoyo_id in TRAVELER_IDS else None
        found = cache.get(request.hoyo_id, element)
        if found is None:
            try:
                found = await relay.talent_groups(request.hoyo_id, element)
            except RelayError as exc:
                warnings.append(
                    f"Character {request.hoyo_id}: talent list not read ({exc}). "
                    "Their talent materials are left out."
                )
                continue
            cache.put(request.hoyo_id, element, found)
            asked = True
        groups[request.hoyo_id] = found
    if asked:
        try:
            cache.save()
        except OSError as exc:
            warnings.append(f"Talent groups weren't saved for next time: {exc}")
    if not active:
        return BatchCostResult({}, (), {}, {}, False), warnings
    raw = await relay.batch(
        [batch_item(request, groups.get(request.hoyo_id, {})) for request in active]
    )
    by_group = {
        hoyo_id: {g: slot for slot, g in slots.items()} for hoyo_id, slots in groups.items()
    }
    try:
        return parse_batch_result(raw, active, by_group), warnings
    except (HoyolabError, KeyError, TypeError, ValueError) as exc:
        raise RelayError(f"calculator relay: the batch answer doesn't fit ({exc})") from None
