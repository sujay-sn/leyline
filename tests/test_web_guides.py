"""Reading guides.json from the app (src/gplanner/web/guides.py). Loopback only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp
import aiohttp.web
import pytest

from gplanner import cli
from gplanner.config import ConfigError, Settings
from gplanner.web.access import ACCESS_REFUSED
from gplanner.web.guides import fetch_guides

FIXTURE = Path(__file__).parent / "fixtures" / "guides" / "guides_valid.json"
GOOD: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))


async def no_sleep(seconds: float) -> None:
    return None


Handler = Callable[[aiohttp.web.Request], Awaitable[aiohttp.web.StreamResponse]]


def against(handler: Handler, call: Callable[[Settings], Awaitable[Any]], **env: str) -> Any:
    """Runs ``call`` with GUIDES_URL pointing at a loopback app answering ``handler``."""

    async def exercise() -> Any:
        app = aiohttp.web.Application()
        app.router.add_get("/api/guides/matches", handler)
        runner = aiohttp.web.AppRunner(app)
        await runner.setup()
        site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        assert site._server is not None
        port = site._server.sockets[0].getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        settings = Settings.load(
            {
                "GUIDES_URL": f"{origin}/api/guides/matches",
                "WEB_INGEST_URL": origin,
                "META_TOKEN": "read-secret",
                "CF_ACCESS_CLIENT_ID": "pc.access",
                "CF_ACCESS_CLIENT_SECRET": "pc-secret-value",
                **env,
            }
        )
        try:
            return await call(settings)
        finally:
            await runner.cleanup()

    return asyncio.run(exercise())


def good(seen: list[dict[str, str]] | None = None) -> Handler:
    async def handler(request: aiohttp.web.Request) -> aiohttp.web.Response:
        if seen is not None:
            seen.append(dict(request.headers))
        return aiohttp.web.json_response(GOOD)

    return handler


def failing(status: int, body: str = '{"error":"asleep"}') -> Handler:
    async def handler(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.Response(text=body, status=status, content_type="application/json")

    return handler


def test_guides_url_must_be_http() -> None:
    with pytest.raises(ConfigError, match="GUIDES_URL"):
        Settings.load({"GUIDES_URL": "ftp://example.com/guides.json"})


def test_reads_guides_with_the_meta_token_and_access_headers(tmp_path: Path) -> None:
    seen: list[dict[str, str]] = []
    data, warning = against(good(seen), lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    assert warning is None
    assert data is not None and len(data.videos) == len(GOOD["videos"])
    headers = {k.lower(): v for k, v in seen[0].items()}
    assert headers["authorization"] == "Bearer read-secret"
    assert headers["cf-access-client-id"] == "pc.access"
    assert headers["cf-access-client-secret"] == "pc-secret-value"
    saved = (tmp_path / "latest.json").read_text(encoding="utf-8")
    assert json.loads(saved) == GOOD
    assert "read-secret" not in saved and "pc-secret-value" not in saved


def test_reads_a_file_bigger_than_one_network_chunk(tmp_path: Path) -> None:
    # A real guides.json is tens of KB, so it arrives in several chunks.
    big = json.loads(json.dumps(GOOD))
    template = big["videos"][0]
    big["videos"] = [
        {**template, "video_id": f"v{i:010d}", "title": f"Fixture quest {i} " + "x" * 200}
        for i in range(400)
    ]
    big["stats"] = {**big["stats"], "videos": 400}
    body = json.dumps(big).encode()
    assert len(body) > 128 * 1024

    async def handler(request: aiohttp.web.Request) -> aiohttp.web.StreamResponse:
        response = aiohttp.web.StreamResponse(headers={"Content-Type": "application/json"})
        await response.prepare(request)
        for start in range(0, len(body), 16 * 1024):
            await response.write(body[start : start + 16 * 1024])
            await asyncio.sleep(0)
        await response.write_eof()
        return response

    data, warning = against(handler, lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    assert warning is None
    assert data is not None and len(data.videos) == 400


def test_falls_back_to_the_saved_copy_then_to_nothing(tmp_path: Path) -> None:
    data, warning = against(failing(503), lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    assert data is None
    assert warning is not None and warning.startswith("Guides not read: guides: HTTP 503")

    against(good(), lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    data, warning = against(failing(404), lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    assert data is not None and len(data.videos) == len(GOOD["videos"])
    assert warning is not None and "Used the last saved copy" in warning


def test_a_broken_file_from_the_app_is_not_used(tmp_path: Path) -> None:
    against(good(), lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    broken = {**GOOD, "stats": {**GOOD["stats"], "videos": 999}}

    async def handler(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response(broken)

    data, warning = against(handler, lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    assert data is not None and data.videos  # last good copy
    assert warning is not None and "guides.json $.stats.videos" in warning
    # The broken answer never replaced the saved copy.
    assert json.loads((tmp_path / "latest.json").read_text(encoding="utf-8")) == GOOD


def test_names_access_when_the_token_is_refused(tmp_path: Path) -> None:
    async def redirect(request: aiohttp.web.Request) -> aiohttp.web.Response:
        raise aiohttp.web.HTTPFound("https://team.cloudflareaccess.com/cdn-cgi/access/login")

    data, warning = against(redirect, lambda s: fetch_guides(s, tmp_path, sleep=no_sleep))
    assert data is None
    assert warning is not None and ACCESS_REFUSED in warning
    assert "pc-secret-value" not in warning


def test_a_dry_run_saves_nothing(tmp_path: Path) -> None:
    data, _ = against(good(), lambda s: fetch_guides(s, tmp_path, save=False, sleep=no_sleep))
    assert data is not None
    assert not (tmp_path / "latest.json").exists()


def test_the_run_prefers_guides_url_over_guides_file(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
    data, warning = against(
        good(),
        lambda s: cli._load_guides(s, dry_run=False, cache_dir=tmp_path / "cache"),
        GUIDES_FILE=str(broken),
    )
    assert warning is None
    assert data is not None and len(data.videos) == len(GOOD["videos"])
