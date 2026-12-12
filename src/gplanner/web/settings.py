"""Reads the settings you made in the web app from ``GET /api/settings``.

The planner asks once per run. A good answer is saved to ``.cache/settings/latest.json``
so a run with the app unreachable can still use your last settings. With no cache
either, the run plans on auto-pilot alone and says so.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import aiohttp

from gplanner.config import Settings, project_root
from gplanner.models import (
    AppSettings,
    CharacterSetting,
    MaterialCollection,
    TalentTargets,
    TeamSetting,
)
from gplanner.planner.resin import RESIN_MODE_BALANCED, RESIN_MODES
from gplanner.web.access import ACCESS_REFUSED, access_headers, is_access_refusal, redact
from gplanner.web.client import HEADERS, WebIngestError

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_CACHE_FORMAT = 1
_MAX_BODY_BYTES = 2_000_000


def default_cache_dir() -> Path:
    return project_root() / ".cache" / "settings"


def resolve_settings_url(ingest_url: str) -> str:
    """The app's ``/api/settings``, on the same host as ``WEB_INGEST_URL``."""
    parsed = urlsplit(ingest_url.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise WebIngestError(
            f"WEB_INGEST_URL must be a valid http:// or https:// URL, got {ingest_url!r}"
        )
    return urlunsplit((parsed.scheme, parsed.netloc, "/api/settings", "", ""))


@dataclass(frozen=True)
class SettingsResult:
    data: AppSettings
    # "fetched", "cached" (the app was unreachable), or "none" (auto-pilot only).
    source: str
    warnings: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def _whole(value: Any, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not float(value).is_integer() or not low <= value <= high:
        return None
    return int(value)


def parse_settings(body: Any) -> tuple[AppSettings, tuple[str, ...]]:
    """Turn the app's JSON into settings. A row that doesn't fit is skipped with a warning."""
    if not isinstance(body, Mapping):
        raise WebIngestError("app settings: the answer isn't a JSON object.")
    warnings: list[str] = []

    def rows(field: str) -> list[Mapping[str, Any]]:
        raw = body.get(field, [])
        if not isinstance(raw, list):
            warnings.append(f"App settings: {field} isn't a list. Ignored.")
            return []
        good = [row for row in raw if isinstance(row, Mapping)]
        if len(good) != len(raw):
            warnings.append(f"App settings: {len(raw) - len(good)} {field} rows aren't objects.")
        return good

    characters: dict[int, CharacterSetting] = {}
    for row in rows("characters"):
        hoyo_id = _whole(row.get("hoyo_id"), 1, 10**12)
        if hoyo_id is None:
            warnings.append("App settings: a character row has no usable HoYo ID. Skipped.")
            continue
        characters[hoyo_id] = CharacterSetting(
            hoyo_id=hoyo_id,
            manual_override=row.get("manual_override") is True,
            building=row.get("building") is True,
            priority=_whole(row.get("priority"), 1, 99),
            target_level=_whole(row.get("target_level"), 1, 90),
            target_talents=TalentTargets(
                normal=_whole(row.get("target_normal"), 1, 10),
                skill=_whole(row.get("target_skill"), 1, 10),
                burst=_whole(row.get("target_burst"), 1, 10),
            ),
            ascended_at_cap=row.get("ascended_at_cap") is True,
        )

    teams: dict[str, TeamSetting] = {}
    for row in rows("teams"):
        key = row.get("team_key")
        if not isinstance(key, str) or not key.strip():
            warnings.append("App settings: a team row has no team key. Skipped.")
            continue
        teams[key.strip()] = TeamSetting(
            team_key=key.strip(),
            manual_override=row.get("manual_override") is True,
            active=row.get("active") is True,
            satisfied=row.get("satisfied") is True,
        )

    collections: dict[str, MaterialCollection] = {}
    for row in rows("collections"):
        key, at = row.get("item_key"), row.get("collected_at")
        if not isinstance(key, str) or not key or not isinstance(at, str) or not at:
            warnings.append("App settings: a collection row is incomplete. Skipped.")
            continue
        collections[key] = MaterialCollection(item_key=key, collected_at=at)

    resin_mode = body.get("resin_mode", RESIN_MODE_BALANCED)
    if resin_mode not in RESIN_MODES:
        warnings.append(f"App settings: resin mode {resin_mode!r} isn't known. Used balanced.")
        resin_mode = RESIN_MODE_BALANCED

    data = AppSettings(
        characters=tuple(characters[k] for k in sorted(characters)),
        teams=tuple(teams[k] for k in sorted(teams)),
        collections=tuple(collections[k] for k in sorted(collections)),
        resin_mode=resin_mode,
    )
    return data, tuple(warnings)


def _read_cache(folder: Path) -> Any | None:
    try:
        raw = json.loads((folder / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, Mapping) or raw.get("format") != _CACHE_FORMAT:
        return None
    return raw.get("settings")


def _write_cache(folder: Path, body: Mapping[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=folder)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"format": _CACHE_FORMAT, "settings": body}, handle, ensure_ascii=False)
        os.replace(tmp_path, folder / "latest.json")
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


async def _read_capped(response: aiohttp.ClientResponse, label: str) -> bytes:
    """The whole body, or an error once it passes _MAX_BODY_BYTES.

    ``content.read(n)`` returns at most n bytes but may return fewer, often just the
    first network chunk, so a body of more than a few KB has to be read in a loop.
    """
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(64 * 1024):
        total += len(chunk)
        if total > _MAX_BODY_BYTES:
            raise WebIngestError(f"{label}: the answer is too large.")
        chunks.append(chunk)
    return b"".join(chunks)


async def _get_json(
    url: str,
    *,
    label: str = "app settings",
    token: str | None,
    timeout_seconds: float,
    max_retries: int,
    sleep: Callable[[float], Awaitable[None]],
    access: Mapping[str, str] | None = None,
) -> Any:
    headers = dict(HEADERS)
    headers.pop("Content-Type", None)
    headers.update(access or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    secrets = (token, *(access or {}).values())

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for attempt in range(max_retries + 1):
            try:
                # Never follow a redirect: from Access it leads to a login page.
                async with session.get(url, allow_redirects=False) as response:
                    if is_access_refusal(response.status):
                        raise WebIngestError(f"{label}: {ACCESS_REFUSED} (HTTP {response.status})")
                    if response.status == 200:
                        raw = await _read_capped(response, label)
                        try:
                            return json.loads(raw.decode("utf-8", errors="replace"))
                        except ValueError:
                            raise WebIngestError(f"{label}: the answer isn't JSON.") from None
                    if response.status in _RETRYABLE_STATUSES and attempt < max_retries:
                        await sleep(0.5 * (2**attempt))
                        continue
                    raise WebIngestError(f"{label}: HTTP {response.status}")
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < max_retries:
                    await sleep(0.5 * (2**attempt))
                    continue
                detail = redact(f"{type(exc).__name__}: {exc}", *secrets)
                raise WebIngestError(f"{label}: {detail}") from None
    raise WebIngestError(f"{label}: exhausted retries")  # pragma: no cover


def resolve_ticks_url(ingest_url: str, day: str) -> str:
    """The app's ``/api/ticks`` for one server day, on the ``WEB_INGEST_URL`` host."""
    base = resolve_settings_url(ingest_url).removesuffix("/api/settings")
    return f"{base}/api/ticks?{urlencode({'day': day})}"


async def fetch_ticks(
    settings: Settings,
    day: str,
    *,
    timeout_seconds: float = 10.0,
    max_retries: int = 2,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[frozenset[str] | None, tuple[str, ...]]:
    """The tick keys done in the app on ``day`` (``YYYY-MM-DD``), or None when unknown."""
    if settings.web_ingest_url is None:
        return None, ()
    try:
        body = await _get_json(
            resolve_ticks_url(settings.web_ingest_url, day),
            label="app ticks",
            token=settings.web_ingest_token,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            sleep=sleep,
            access=access_headers(settings),
        )
        if not isinstance(body, Mapping) or body.get("read_only") is True:
            raise WebIngestError("app ticks: no ticks to read from the read-only demo")
        done = body.get("done")
        if not isinstance(done, list):
            raise WebIngestError("app ticks: the answer has no list of ticks")
    except WebIngestError as exc:
        return None, (f"Couldn't read today's ticks from the app ({exc}). Left them as they are.",)
    return frozenset(key for key in done if isinstance(key, str)), ()


async def fetch_settings(
    settings: Settings,
    cache_dir: Path,
    *,
    timeout_seconds: float = 10.0,
    max_retries: int = 2,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> SettingsResult:
    """Your app settings: fetched, else the last saved copy, else none (auto-pilot only)."""
    if settings.web_ingest_url is None:
        return SettingsResult(
            AppSettings(),
            "none",
            notes=("WEB_INGEST_URL isn't set, so there are no app settings to read.",),
        )

    problem: str
    try:
        url = resolve_settings_url(settings.web_ingest_url)
        body = await _get_json(
            url,
            token=settings.web_ingest_token,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            sleep=sleep,
            access=access_headers(settings),
        )
        if isinstance(body, Mapping) and body.get("read_only") is True:
            raise WebIngestError("app settings: the app is the read-only demo")
        data, warnings = parse_settings(body)
    except WebIngestError as exc:
        problem = str(exc)
    else:
        assert isinstance(body, Mapping)
        try:
            _write_cache(
                cache_dir,
                {
                    **{k: body.get(k, []) for k in ("characters", "teams", "collections")},
                    "resin_mode": data.resin_mode,
                },
            )
        except OSError as exc:
            warnings = (*warnings, f"App settings weren't saved for next time: {exc}")
        return SettingsResult(data, "fetched", warnings)

    cached = _read_cache(cache_dir)
    if cached is not None:
        try:
            data, warnings = parse_settings(cached)
        except WebIngestError:
            pass
        else:
            return SettingsResult(
                data,
                "cached",
                (
                    f"Couldn't read your app settings ({problem}). Used the last saved copy.",
                    *warnings,
                ),
            )
    return SettingsResult(
        AppSettings(),
        "none",
        (
            f"Couldn't read your app settings ({problem}) and none are saved, "
            "so this plan is auto-pilot only.",
        ),
    )
