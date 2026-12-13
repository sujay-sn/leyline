"""Collections: the format, the collector and the push (DESIGN.md, M11b phase 3 plan)."""

from __future__ import annotations

import asyncio
import datetime
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp
import aiohttp.web
import pytest

from gplanner import cli
from gplanner.clock import Clock
from gplanner.collection import (
    Collection,
    CollectionError,
    OwnedMaterial,
    dumps,
    from_jsonable,
    loads,
    to_jsonable,
)
from gplanner.config import Settings
from gplanner.hoyolab.client import (
    HoyolabAuthError,
    HoyolabError,
    batch_item,
    talent_groups_from_skill_list,
)
from gplanner.hoyolab.talent_cache import TalentGroupCache
from gplanner.models import (
    BatchCostResult,
    BuildTarget,
    CostRequest,
    MaterialCost,
    TalentStep,
    TalentTargets,
)
from gplanner.web.access import ACCESS_REFUSED
from gplanner.web.account import push_account_data, resolve_account_url
from gplanner.web.client import WebIngestError

FIXTURE = Path(__file__).parent / "fixtures" / "collection" / "collection_valid.json"
RAW: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
NOW = datetime.datetime(2026, 12, 13, 0, 48, 5, tzinfo=datetime.UTC)


# Format


def test_fixture_loads_and_round_trips() -> None:
    collection = from_jsonable(RAW)
    assert collection.roster is not None
    assert [c.name for c in collection.roster.characters] == ["Furina", "Traveler"]
    assert collection.roster.characters[1].talents is None
    assert collection.exploration is not None
    assert collection.exploration.oculus("geoculus") == 131
    assert collection.notes is not None and collection.notes.transformer_ready_in_seconds is None
    assert collection.owned_by_item() == {104319: 3, 113054: 42}
    assert collection.inventory_for[0].talents[0] == TalentStep("skill", 6, 9)
    assert loads(dumps(collection)) == collection
    assert to_jsonable(collection) == RAW


def test_a_collection_without_inventory_says_so() -> None:
    bare = Collection(collected_at="2026-12-13T00:48:05+00:00", server_day="2026-12-13")
    assert bare.owned_by_item() is None
    assert loads(dumps(bare)) == bare


def _with(path: list[str | int], value: Any) -> dict[str, Any]:
    raw = json.loads(json.dumps(RAW))
    target = raw
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return raw


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (_with(["schema_version"], 2), "schema_version"),
        (_with(["uid"], "800000000"), "unknown field 'uid'"),
        (_with(["roster", "characters", 0, "nickname"], "x"), "nickname"),
        (_with(["roster", "characters", 0, "level"], True), r"characters\[0\]\.level"),
        (_with(["roster", "characters", 0, "level"], "80"), "whole number"),
        (_with(["notes"], []), "notes: must be an object"),
        (_with(["exploration", "oculi", 0], ["anemoculus"]), "must have 2 items"),
        (_with(["owned", 0, "covered"], None), r"owned\[0\]\.covered: must be a whole number"),
        (_with(["roster"], None) | {"notes": None}, None),
        (_with(["failures"], "none"), "must be a list"),
        ([], "must be an object"),
    ],
)
def test_bad_collections_name_the_field(raw: Any, message: str | None) -> None:
    if message is None:  # null parts are allowed where the model says so
        from_jsonable(raw)
        return
    with pytest.raises(CollectionError, match=message):
        from_jsonable(raw)


def test_a_missing_required_field_is_refused() -> None:
    raw = dict(RAW)
    del raw["server_day"]
    with pytest.raises(CollectionError, match="missing 'server_day'"):
        from_jsonable(raw)
    with pytest.raises(CollectionError, match="not JSON"):
        loads("{nope")


def test_numbers_accept_whole_floats_only_where_the_model_has_floats() -> None:
    raw = _with(["exploration", "regions", 0, "explored"], 100)
    assert from_jsonable(raw).exploration.regions[0].explored == 100.0  # type: ignore[union-attr]


# Talent groups


def test_talent_groups_skip_passives_and_the_alternate_sprint() -> None:
    rows = [
        {"group_id": 231, "max_level": 10},
        {"group_id": 232, "max_level": 10},
        {"group_id": 233, "max_level": 1},
        {"group_id": 239, "max_level": 10},
        {"group_id": 221, "max_level": 1},
    ]
    assert talent_groups_from_skill_list(rows) == {"normal": 231, "skill": 232, "burst": 239}


def test_talent_groups_refuse_an_unexpected_count() -> None:
    with pytest.raises(HoyolabError, match="got 2"):
        talent_groups_from_skill_list([{"group_id": 1, "max_level": 10}] * 2)


def test_batch_item_sends_element_talents_and_weapon() -> None:
    request = CostRequest(
        hoyo_id=10000007,
        element="Dendro",
        level_current=70,
        level_target=80,
        talents=(TalentStep("normal", 1, 6), TalentStep("burst", 2, 6)),
        weapon_id=11401,
        weapon_level_current=80,
        weapon_level_target=90,
    )
    item = batch_item(request, {"normal": 1131, "skill": 1132, "burst": 1139})
    assert item["element_attr_id"] == 4  # Dendro, as the live talent list answered
    assert item["skill_list"] == [
        {"id": 1131, "level_current": 1, "level_target": 6},
        {"id": 1139, "level_current": 2, "level_target": 6},
    ]
    assert item["weapon"] == {"id": 11401, "level_current": 80, "level_target": 90}
    # Without group IDs the talents are left out rather than guessed.
    assert "skill_list" not in batch_item(request, {})


def test_talent_cache_keeps_groups_between_runs(tmp_path: Path) -> None:
    cache = TalentGroupCache(tmp_path)
    assert cache.get(10000002, None) is None
    cache.put(10000002, None, {"normal": 231, "skill": 232, "burst": 239})
    cache.put(10000007, "Dendro", {"normal": 1131, "skill": 1132, "burst": 1139})
    cache.save()
    again = TalentGroupCache(tmp_path)
    assert again.get(10000002, None) == {"normal": 231, "skill": 232, "burst": 239}
    assert again.get(10000007, "Dendro") == {"normal": 1131, "skill": 1132, "burst": 1139}
    assert again.get(10000007, "Anemo") is None


def test_talent_cache_ignores_a_broken_file(tmp_path: Path) -> None:
    (tmp_path / "groups.json").write_text('{"format": 1, "groups": {"1": {"normal": "x"}}}')
    assert TalentGroupCache(tmp_path).get(1, None) is None
    (tmp_path / "groups.json").write_text("not json")
    assert TalentGroupCache(tmp_path).get(1, None) is None


# Collector


def target(**changes: Any) -> BuildTarget:
    values: dict[str, Any] = {
        "page_id": "char:10000089",
        "hoyo_id": 10000089,
        "name": "Furina",
        "element": "Hydro",
        "priority": 1,
        "level": 80,
        "ascended_at_cap": False,
        "talents": from_jsonable(RAW).roster.characters[0].talents,  # type: ignore[union-attr]
        "target_level": 90,
        "target_talents": TalentTargets(skill=9, burst=9),
    }
    values.update(changes)
    return BuildTarget(**values)


class FakeHoyolab:
    def __init__(self, *, fail: dict[str, BaseException] | None = None, linked: bool = True):
        self.fail = fail or {}
        self.linked = linked
        self.calls: list[str] = []
        self.batch_requests: list[CostRequest] = []

    async def _step(self, name: str, value: Any) -> Any:
        self.calls.append(name)
        if name in self.fail:
            raise self.fail[name]
        return value

    async def fetch_roster(self) -> Any:
        return await self._step("roster", from_jsonable(RAW).roster)

    async def fetch_notes(self) -> Any:
        return await self._step("notes", from_jsonable(RAW).notes)

    async def fetch_exploration(self) -> Any:
        return await self._step("exploration", from_jsonable(RAW).exploration)

    async def fetch_batch_costs(self, requests: Any) -> BatchCostResult:
        self.batch_requests = list(requests)
        overall = (
            MaterialCost(104319, "Gem", 9, lacking=6),
            MaterialCost(113054, "Boss drop", 46, lacking=0),
            MaterialCost(202, "Mora", 100, lacking=None),
        )
        return await self._step(
            "batch", BatchCostResult({}, overall, {}, {}, has_user_info=self.linked)
        )


def gather(
    monkeypatch: pytest.MonkeyPatch, hoyolab: FakeHoyolab, targets: list[BuildTarget]
) -> Collection:
    async def fake_targets(settings: Any, characters: Any, *, dry_run: bool) -> Any:
        return targets, ["App settings: last saved copy."]

    monkeypatch.setattr(cli, "_current_targets", fake_targets)
    settings = Settings()
    return asyncio.run(cli._gather(settings, clock=Clock(settings), now=NOW, hoyolab=hoyolab))


def test_collector_reads_everything_and_inventory_for_the_current_targets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hoyolab = FakeHoyolab()
    collected = gather(monkeypatch, hoyolab, [target()])
    assert hoyolab.calls == ["roster", "notes", "exploration", "batch"]
    assert collected.collected_at == "2026-12-13T00:48:05+00:00"
    assert collected.roster is not None and collected.notes is not None
    assert collected.owned == (OwnedMaterial(104319, 3), OwnedMaterial(113054, 46))
    assert collected.inventory_for == tuple(hoyolab.batch_requests)
    assert collected.inventory_for[0].level_target == 90
    assert collected.failures == ()
    assert not collected.cookies_expired
    # Settings warnings are printed, not failures: the collection itself is whole.
    assert "last saved copy" in capsys.readouterr().err


def test_collector_with_nothing_to_build_reads_no_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hoyolab = FakeHoyolab()
    collected = gather(
        monkeypatch, hoyolab, [target(target_level=80, target_talents=TalentTargets())]
    )
    assert "batch" not in hoyolab.calls
    assert collected.owned == ()
    assert collected.inventory_for == ()


def test_expired_cookies_stop_the_collector(monkeypatch: pytest.MonkeyPatch) -> None:
    hoyolab = FakeHoyolab(fail={"roster": HoyolabAuthError("rejected")})
    collected = gather(monkeypatch, hoyolab, [target()])
    assert hoyolab.calls == ["roster"]
    assert collected.cookies_expired
    assert collected.roster is None and collected.owned is None
    assert collected.failures == ("Roster not read: rejected",)


def test_a_failed_part_is_left_out_and_named(monkeypatch: pytest.MonkeyPatch) -> None:
    hoyolab = FakeHoyolab(fail={"notes": HoyolabError("Notes are off")})
    collected = gather(monkeypatch, hoyolab, [target()])
    assert collected.notes is None
    assert collected.exploration is not None and collected.owned is not None
    assert collected.failures == ("Real-Time Notes not read: Notes are off",)


def test_unlinked_inventory_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    collected = gather(monkeypatch, FakeHoyolab(linked=False), [target()])
    assert collected.owned is None
    assert len(collected.inventory_for) == 1
    assert collected.failures and "Inventory not read" in collected.failures[0]


# Push


Handler = Callable[[aiohttp.web.Request], Awaitable[aiohttp.web.StreamResponse]]


def against(handler: Handler, body: str) -> Any:
    async def exercise() -> Any:
        app = aiohttp.web.Application()
        app.router.add_post("/api/account-data", handler)
        runner = aiohttp.web.AppRunner(app)
        await runner.setup()
        site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        assert site._server is not None
        port = site._server.sockets[0].getsockname()[1]
        settings = Settings.load(
            {
                "WEB_INGEST_URL": f"http://127.0.0.1:{port}/api/ingest",
                "WEB_INGEST_TOKEN": "ingest-secret",
                "CF_ACCESS_CLIENT_ID": "pc.access",
                "CF_ACCESS_CLIENT_SECRET": "pc-secret-value",
            }
        )

        async def no_sleep(seconds: float) -> None:
            return None

        try:
            return await push_account_data(settings, body, sleep=no_sleep)
        finally:
            await runner.cleanup()

    return asyncio.run(exercise())


def test_push_sends_the_collection_with_both_tokens() -> None:
    seen: list[Any] = []

    async def handler(request: aiohttp.web.Request) -> aiohttp.web.Response:
        seen.append((dict(request.headers), await request.json()))
        return aiohttp.web.json_response(
            {"id": "abc", "collected_at": RAW["collected_at"], "server_day": "2026-12-13"},
            status=201,
        )

    result = against(handler, json.dumps(RAW))
    assert result.id == "abc"
    headers, body = seen[0]
    assert headers["Authorization"] == "Bearer ingest-secret"
    assert headers["CF-Access-Client-Id"] == "pc.access"
    assert body == RAW


def test_push_reports_access_refusals_and_errors_without_secrets() -> None:
    async def refused(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.Response(status=302, headers={"Location": "https://login.invalid"})

    with pytest.raises(WebIngestError, match=ACCESS_REFUSED):
        against(refused, "{}")

    async def bad(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response({"error": "roster: bad ingest-secret"}, status=400)

    with pytest.raises(WebIngestError) as info:
        against(bad, "{}")
    assert "HTTP 400" in str(info.value) and "ingest-secret" not in str(info.value)


def test_push_retries_a_busy_app() -> None:
    attempts: list[int] = []

    async def busy_then_ok(request: aiohttp.web.Request) -> aiohttp.web.Response:
        attempts.append(1)
        if len(attempts) < 2:
            return aiohttp.web.json_response({"error": "busy"}, status=503)
        return aiohttp.web.json_response({"id": "x"}, status=201)

    assert against(busy_then_ok, "{}").id == "x"
    assert len(attempts) == 2


def test_account_url_sits_on_the_ingest_host() -> None:
    assert (
        resolve_account_url("https://genshin.example.com/api/ingest")
        == "https://genshin.example.com/api/account-data"
    )
    with pytest.raises(WebIngestError):
        resolve_account_url("genshin.example.com")
