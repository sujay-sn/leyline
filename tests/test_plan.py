"""`gplanner plan`: planning from a collection, with no cookies (DESIGN.md, M11b phase 3 plan)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import aiohttp
import aiohttp.web
import pytest

from gplanner import cli
from gplanner.collection import Collection, OwnedMaterial, dumps, notes_as_of
from gplanner.config import Settings
from gplanner.hoyolab.talent_cache import TalentGroupCache
from gplanner.models import BatchCostResult, CostRequest, TalentStep
from gplanner.web.access import ACCESS_REFUSED
from gplanner.web.client import WebIngestError
from gplanner.web.queue import PlanRun, claim_plan_run, finish_plan_run, refresh_requested
from gplanner.web.relay import CalculatorRelay, RelayError, fetch_account_data, relay_costs
from test_cli import EXPLORATION_FIXTURE, NOTES_FIXTURE, run_workspace  # noqa: F401

FIXTURE = Path(__file__).parent / "fixtures" / "collection" / "collection_valid.json"


# Notes as time passes


def test_notes_regain_resin_and_count_down_the_transformer() -> None:
    notes = NOTES_FIXTURE.__class__(
        **{**NOTES_FIXTURE.__dict__, "transformer_ready_in_seconds": 3600}
    )
    # 120/200 with 38400 s to full: 80 resin at 8 minutes each.
    later = notes_as_of(notes, 8 * 60 * 10 + 1, new_day=False, new_week=False)
    assert later.current_resin == 130
    assert later.resin_full_in_seconds == 38400 - 4801
    assert later.transformer_ready_in_seconds == 0
    assert later.completed_commissions == 2
    full = notes_as_of(notes, 10**6, new_day=False, new_week=False)
    assert (full.current_resin, full.resin_full_in_seconds) == (200, 0)


def test_notes_start_commissions_and_discounts_over_after_resets() -> None:
    day = notes_as_of(NOTES_FIXTURE, 3600, new_day=True, new_week=False)
    assert (day.completed_commissions, day.commission_reward_claimed) == (0, False)
    assert day.weekly_discounts_left == 2
    week = notes_as_of(NOTES_FIXTURE, 3600, new_day=True, new_week=True)
    assert week.weekly_discounts_left == 3
    # Expeditions can't be worked out, so they stay as collected.
    assert week.expeditions_out == NOTES_FIXTURE.expeditions_out


def test_resin_over_the_cap_stays_put() -> None:
    over = NOTES_FIXTURE.__class__(
        **{**NOTES_FIXTURE.__dict__, "current_resin": 230, "resin_full_in_seconds": 0}
    )
    assert notes_as_of(over, 3600, new_day=False, new_week=False).current_resin == 230


# plan, end to end with fakes


def _collection(state: dict[str, Any], **changes: Any) -> Collection:
    values: dict[str, Any] = {
        "collected_at": "2026-11-26T18:00:00+00:00",
        "server_day": "2026-11-26",
        "roster": state["roster"],
        "notes": NOTES_FIXTURE,
        "exploration": EXPLORATION_FIXTURE,
        "owned": (OwnedMaterial(100030, 100),),
    }
    values.update(changes)
    return Collection(**values)


@pytest.fixture
def plan_workspace(run_workspace: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """``plan`` on the run workspace: HoYoLAB is off limits, the relay prices with the fake."""
    asked: list[CostRequest] = []

    def no_hoyolab(cls: Any, settings: Settings) -> Any:
        raise AssertionError("plan must not talk to HoYoLAB")

    async def fake_relay_costs(
        relay: Any, requests: Sequence[CostRequest], cache: TalentGroupCache
    ) -> tuple[BatchCostResult, list[str]]:
        asked.extend(requests)
        per_character = {
            request.hoyo_id: await run_workspace["calculator"].fetch_cost(request)
            for request in requests
        }
        return BatchCostResult(per_character, (), {}, {}, False), []

    monkeypatch.setattr(cli.HoyolabClient, "from_settings", classmethod(no_hoyolab))
    monkeypatch.setattr(cli, "CalculatorRelay", lambda settings: object())
    monkeypatch.setattr(cli, "relay_costs", fake_relay_costs)

    def plan(collection: Collection, tmp: Path, *extra: str) -> int:
        path = tmp / "collection.json"
        path.write_text(dumps(collection), encoding="utf-8")
        return cli.main(["plan", "--collection", str(path), "--no-log", *extra])

    return run_workspace, plan, asked


def test_plan_uses_the_collection_and_prices_through_the_relay(
    plan_workspace: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state, plan, asked = plan_workspace
    capsys.readouterr()
    # Inventory read for an older target: the plan says shortages are estimated.
    assert plan(_collection(state), tmp_path) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert out.startswith("== plan at 2026-11-26T14:00-05:00")
    assert "Account data: collected 2026-11-26T18:00:00+00:00" in out
    assert "Calculator: 1 building, 1 priced through the app (inventory from the collection)" in out
    assert "  Glaze Lily: 68 short, for Fixture A. Liyue." in out
    assert "Shortages for Fixture A are estimated" in err
    snap = json.loads(state["snapshot_file"].read_text(encoding="utf-8"))
    assert any("are estimated" in w for w in snap["warnings"])
    # An hour after collection, resin has moved on: 120 + 7 regained.
    assert snap["notes"]["current_resin"] == 127

    # Inventory read for exactly these targets: no estimate.
    assert plan(_collection(state, inventory_for=tuple(asked)), tmp_path) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "estimated" not in out + err
    assert state["calls"] == ["settings", "settings"]


def test_plan_from_yesterdays_collection_resets_commissions_and_warns(
    plan_workspace: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state, plan, _ = plan_workspace
    capsys.readouterr()
    old = _collection(state, collected_at="2026-11-25T18:00:00+00:00", server_day="2026-11-25")
    assert plan(old, tmp_path) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Commissions: 0/4 done" in out
    assert "Account data is from Wed 25 Nov" in err


def test_plan_without_a_roster_reports_the_collection_failures(
    plan_workspace: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state, plan, asked = plan_workspace
    expired = _collection(
        state,
        roster=None,
        notes=None,
        exploration=None,
        owned=None,
        failures=("Roster not read: HoYoLAB rejected the cookies",),
        cookies_expired=True,
    )
    assert plan(expired, tmp_path) == cli.EXIT_FAILED
    out = capsys.readouterr().out
    assert "Skipped: the collection has no roster." in out
    assert "== plan finished with problems" in out
    assert asked == []


def test_plan_names_a_broken_collection_file(
    plan_workspace: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "broken.json"
    path.write_text('{"schema_version": 1}', encoding="utf-8")
    assert cli.main(["plan", "--collection", str(path), "--no-log"]) == cli.EXIT_FAILED
    assert "missing 'collected_at'" in capsys.readouterr().err


# The relay client against a loopback app


def serve(routes: dict[tuple[str, str], Any], call: Any) -> Any:
    async def exercise() -> Any:
        app = aiohttp.web.Application()
        for (method, path), handler in routes.items():
            app.router.add_route(method, path, handler)
        runner = aiohttp.web.AppRunner(app)
        await runner.setup()
        site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        assert site._server is not None
        port = site._server.sockets[0].getsockname()[1]
        settings = Settings.load(
            {
                "WEB_INGEST_URL": f"http://127.0.0.1:{port}",
                "WEB_INGEST_TOKEN": "ingest-secret",
                "CF_ACCESS_CLIENT_ID": "planner.access",
                "CF_ACCESS_CLIENT_SECRET": "planner-secret-value",
            }
        )
        try:
            return await call(settings)
        finally:
            await runner.cleanup()

    return asyncio.run(exercise())


async def no_sleep(seconds: float) -> None:
    return None


SKILLS = {
    "list": [
        {"group_id": 8931, "max_level": 10},
        {"group_id": 8932, "max_level": 10},
        {"group_id": 8939, "max_level": 10},
        {"group_id": 8921, "max_level": 1},
    ]
}
REQUEST = CostRequest(
    hoyo_id=10000089,
    element="Hydro",
    level_current=80,
    level_target=90,
    talents=(TalentStep("skill", 6, 9),),
)
BATCH = {
    "items": [
        {
            "avatar_consume": [{"id": 104319, "name": "Gem", "num": 3}],
            "skills_consume": [
                {
                    "skill_info": {"id": 8932, "level_current": 6, "level_target": 9},
                    "consume_list": [{"id": 104341, "name": "Book", "num": 6}],
                }
            ],
        }
    ],
    "overall_consume": [],
}


def test_relay_costs_reads_talent_groups_once_and_prices_in_one_batch(tmp_path: Path) -> None:
    seen: list[Any] = []

    async def skills(request: aiohttp.web.Request) -> aiohttp.web.Response:
        seen.append(("skills", dict(request.query), request.headers.get("Authorization")))
        return aiohttp.web.json_response({"retcode": 0, "message": "OK", "data": SKILLS})

    async def batch(request: aiohttp.web.Request) -> aiohttp.web.Response:
        seen.append(("batch", await request.json(), request.headers.get("CF-Access-Client-Id")))
        return aiohttp.web.json_response({"retcode": 0, "message": "OK", "data": BATCH})

    async def call(settings: Settings) -> Any:
        relay = CalculatorRelay(settings, sleep=no_sleep)
        cache = TalentGroupCache(tmp_path)
        first = await relay_costs(relay, [REQUEST], cache)
        again = await relay_costs(relay, [REQUEST], TalentGroupCache(tmp_path))
        return first, again

    routes = {
        ("GET", "/api/calculator/avatar-skills"): skills,
        ("POST", "/api/calculator/batch-compute"): batch,
    }
    (result, warnings), _ = serve(routes, call)
    assert warnings == []
    costs = {c.item_id: c.quantity for c in result.per_character[10000089]}
    assert costs == {104319: 3, 104341: 6}
    book = next(c for c in result.per_character[10000089] if c.item_id == 104341)
    assert book.purposes[0].kind == "skill"
    # The talent list was asked once, then came from the cache.
    assert [s[0] for s in seen] == ["skills", "batch", "batch"]
    assert seen[0][1] == {"avatar_id": "10000089"}
    assert seen[0][2] == "Bearer ingest-secret"
    assert seen[1][1]["items"][0]["skill_list"] == [
        {"id": 8932, "level_current": 6, "level_target": 9}
    ]
    assert "uid" not in seen[1][1] and seen[1][2] == "planner.access"


def test_relay_reports_calculator_errors_and_access_refusals(tmp_path: Path) -> None:
    async def refused(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response({"error": "Forbidden"}, status=403)

    async def calc_error(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response({"retcode": -502, "message": "retry later", "data": None})

    async def call(settings: Settings) -> Any:
        relay = CalculatorRelay(settings, sleep=no_sleep)
        return await relay.batch([{"avatar_id": 1}])

    with pytest.raises(RelayError, match=ACCESS_REFUSED):
        serve({("POST", "/api/calculator/batch-compute"): refused}, call)
    with pytest.raises(RelayError, match=r"answered -502 \(retry later\)"):
        serve({("POST", "/api/calculator/batch-compute"): calc_error}, call)


def test_a_talent_list_that_fails_prices_without_talents(tmp_path: Path) -> None:
    async def skills(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response({"retcode": -1, "message": "nope", "data": None})

    sent: list[Any] = []

    async def batch(request: aiohttp.web.Request) -> aiohttp.web.Response:
        sent.append(await request.json())
        return aiohttp.web.json_response({"retcode": 0, "message": "OK", "data": BATCH})

    async def call(settings: Settings) -> Any:
        return await relay_costs(
            CalculatorRelay(settings, sleep=no_sleep), [REQUEST], TalentGroupCache(tmp_path)
        )

    routes = {
        ("GET", "/api/calculator/avatar-skills"): skills,
        ("POST", "/api/calculator/batch-compute"): batch,
    }
    _, warnings = serve(routes, call)
    assert warnings and "talent list not read" in warnings[0]
    assert "skill_list" not in sent[0]["items"][0]


def test_fetch_account_data_checks_the_collection() -> None:
    good = json.loads(FIXTURE.read_text(encoding="utf-8"))

    async def latest(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response(good)

    async def broken(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response({**good, "uid": "800000000"})

    async def call(settings: Settings) -> Any:
        return await fetch_account_data(settings, sleep=no_sleep)

    collection = serve({("GET", "/api/account-data/latest"): latest}, call)
    assert collection.server_day == "2026-12-13"
    with pytest.raises(RelayError, match="unknown field 'uid'"):
        serve({("GET", "/api/account-data/latest"): broken}, call)


# The queue and --auto


def test_serve_plans_each_claimed_run_and_reports_how_it_ended(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    queue = [PlanRun("a", "replan", "t1"), PlanRun("b", "reset", "t2")]
    finished: list[tuple[str, bool, str]] = []
    outcomes = [(True, "Plan pushed"), (False, "Web ingest failed: HTTP 500")]

    async def claim(settings: Any) -> PlanRun | None:
        return queue.pop(0) if queue else None

    async def finish(settings: Any, run_id: str, *, ok: bool, message: str) -> None:
        finished.append((run_id, ok, message))

    async def plan_once(settings: Any, snapshot_path: Any) -> tuple[bool, str]:
        return outcomes.pop(0)

    monkeypatch.setattr(cli, "claim_plan_run", claim)
    monkeypatch.setattr(cli, "finish_plan_run", finish)
    monkeypatch.setattr(cli, "_plan_once", plan_once)
    handled = asyncio.run(cli._serve(Settings(), snapshot_path=None, poll_seconds=0, once=True))
    assert handled == 2
    assert finished == [("a", True, "Plan pushed"), ("b", False, "Web ingest failed: HTTP 500")]
    assert "== plan run a (replan" in capsys.readouterr().out


def test_serve_keeps_going_when_the_app_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    naps: list[float] = []

    async def claim(settings: Any) -> PlanRun | None:
        calls.append("claim")
        if len(calls) == 1:
            raise WebIngestError("plan queue: HTTP 503")
        raise KeyboardInterrupt

    async def nap(seconds: float) -> None:
        naps.append(seconds)

    monkeypatch.setattr(cli, "claim_plan_run", claim)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(cli._serve(Settings(), snapshot_path=None, poll_seconds=30, sleep=nap))
    assert naps == [30]


def test_a_run_that_cant_read_the_collection_fails_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_account(settings: Any) -> Any:
        raise RelayError("account data: HTTP 404")

    monkeypatch.setattr(cli, "fetch_account_data", no_account)
    assert asyncio.run(cli._plan_once(Settings(), None)) == (False, "account data: HTTP 404")


def test_collect_auto_runs_once_a_day_and_for_a_refresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import datetime as dt

    monkeypatch.setenv("GPLANNER_HOME", str(tmp_path))
    asked: list[str | None] = [None]

    async def fake_refresh(settings: Any) -> str | None:
        return asked[0]

    monkeypatch.setattr(cli, "refresh_requested", fake_refresh)
    today = dt.date(2026, 12, 13)
    assert cli._collect_due(Settings(), today) == "no collection yet"
    cli._remember_collection(
        Collection(collected_at="2026-12-13T00:48:05+00:00", server_day="2026-12-13")
    )
    assert cli._collect_due(Settings(), today) is None
    asked[0] = "2026-12-13T02:00:00Z"
    assert cli._collect_due(Settings(), today) == "Refresh asked for at 2026-12-13T02:00:00Z"
    assert cli._collect_due(Settings(), dt.date(2026, 12, 14)) == "new server day"


def test_queue_client_claims_finishes_and_checks_refresh() -> None:
    seen: list[Any] = []
    state = {"claims": 0}

    async def claim(request: aiohttp.web.Request) -> aiohttp.web.Response:
        state["claims"] += 1
        if state["claims"] > 1:
            return aiohttp.web.Response(status=204)
        run = {"id": "r1", "reason": "collected", "requested_at": "t", "status": "running"}
        return aiohttp.web.json_response({"run": run})

    async def finish(request: aiohttp.web.Request) -> aiohttp.web.Response:
        seen.append((request.match_info["run_id"], await request.json()))
        return aiohttp.web.json_response({"ok": True})

    async def refresh(request: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response({"refresh_requested_at": "2026-12-13T02:00:00Z"})

    async def call(settings: Settings) -> Any:
        first = await claim_plan_run(settings, sleep=no_sleep)
        empty = await claim_plan_run(settings, sleep=no_sleep)
        await finish_plan_run(settings, "r1", ok=False, message="x" * 600, sleep=no_sleep)
        return first, empty, await refresh_requested(settings, sleep=no_sleep)

    routes = {
        ("POST", "/api/plan/claim"): claim,
        ("POST", "/api/plan/runs/{run_id}/finish"): finish,
        ("GET", "/api/account-data/refresh"): refresh,
    }
    first, empty, refresh_at = serve(routes, call)
    assert first == PlanRun("r1", "collected", "t")
    assert empty is None
    assert seen[0][0] == "r1"
    assert seen[0][1]["status"] == "failed" and len(seen[0][1]["message"]) == 500
    assert refresh_at == "2026-12-13T02:00:00Z"


def test_the_vm_planner_refuses_to_hold_cookies_or_a_notion_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held = Settings.load({"NOTION_TOKEN": "ntn_x", "HOYOLAB_LTOKEN_V2": "v2_x"})
    monkeypatch.setattr(cli.Settings, "load", classmethod(lambda cls: held))
    monkeypatch.setenv(cli.PLANNER_ONLY_ENV, "1")

    async def never(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("must not start serving")

    monkeypatch.setattr(cli, "_serve", never)
    assert cli.main(["plan", "--serve", "--no-log"]) == cli.EXIT_FAILED
    err = capsys.readouterr().err
    assert "HOYOLAB_LTOKEN_V2, NOTION_TOKEN are set" in err
    assert "v2_x" not in err and "ntn_x" not in err
