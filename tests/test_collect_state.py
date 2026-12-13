"""`collect --auto` reads HoYoLAB once a day and for a Refresh, and never hammers it."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pytest

from gplanner import cli, collect_state
from gplanner.collect_state import CollectState, decide, record_attempt, retry_after
from gplanner.collection import Collection
from gplanner.config import Settings
from gplanner.web.account import AccountPushResult
from gplanner.web.client import WebIngestError

UTC = datetime.UTC
NOW = datetime.datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
TODAY = datetime.date(2026, 12, 13)


def ago(**delta: float) -> str:
    return (NOW - datetime.timedelta(**delta)).isoformat()


def never_asked() -> str | None:
    raise AssertionError("the app needn't be asked")


def run(state: CollectState, *, env: datetime.datetime | None = None, refresh: Any = None) -> Any:
    return decide(
        state,
        now=NOW,
        today=TODAY,
        env_changed_at=env,
        refresh_asked=refresh or never_asked,
    )


def collected_today(**changes: Any) -> CollectState:
    values: dict[str, Any] = {
        "server_day": "2026-12-13",
        "collected_at": ago(hours=2),
        "last_attempt_at": ago(hours=2),
        "day": "2026-12-13",
        "attempts": 1,
    }
    values.update(changes)
    return CollectState(**values)


def test_collects_once_a_new_server_day_starts() -> None:
    assert run(CollectState()) == ("collect", "no collection yet")
    yesterday = collected_today(server_day="2026-12-12", day="2026-12-12", attempts=5)
    assert run(yesterday) == ("collect", "new server day")


def test_after_that_only_a_refresh_collects_and_only_the_app_is_asked() -> None:
    assert run(collected_today(), refresh=lambda: None) == (None, "nothing to do")
    asked = run(collected_today(), refresh=lambda: "2026-12-13T09:58:00Z")
    assert asked == ("collect", "Refresh asked for at 2026-12-13T09:58:00Z")


def test_never_more_than_once_every_15_minutes() -> None:
    recent = collected_today(last_attempt_at=ago(minutes=10))
    assert run(recent)[0] is None
    # Not even for a new server day.
    assert run(collected_today(server_day="2026-12-12", last_attempt_at=ago(minutes=5)))[0] is None


def test_never_more_than_six_times_a_server_day() -> None:
    assert run(collected_today(attempts=6))[1] == "already asked HoYoLAB 6 times this server day"
    assert run(collected_today(attempts=5), refresh=lambda: "t")[0] == "collect"


def test_refused_cookies_wait_for_env_to_change() -> None:
    expired = CollectState(last_attempt_at=ago(hours=30), cookies_expired=True, failures=3)
    # A new day, hours later: still nothing until .env is saved again.
    assert run(expired)[1] == "HoYoLAB refused the cookies; waiting for .env to change"
    assert run(expired, env=NOW - datetime.timedelta(hours=31))[0] is None
    assert run(expired, env=NOW - datetime.timedelta(hours=1)) == ("collect", "no collection yet")


def test_other_failures_back_off() -> None:
    assert [retry_after(n).total_seconds() / 60 for n in (1, 2, 3, 4, 5, 9)] == [
        30,
        60,
        120,
        240,
        360,
        360,
    ]
    failing = CollectState(last_attempt_at=ago(minutes=50), failures=2)
    assert run(failing)[1] == "backing off after 2 failed collection(s)"
    assert run(CollectState(last_attempt_at=ago(minutes=61), failures=2))[0] == "collect"


def test_an_unpushed_collection_is_pushed_without_reading_hoyolab() -> None:
    assert run(collected_today(unpushed=True, last_attempt_at=ago(minutes=1)))[0] == "push"
    # Yesterday's unpushed collection isn't worth pushing: today's is collected instead.
    stale = collected_today(server_day="2026-12-12", unpushed=True)
    assert run(stale)[0] == "collect"


def test_recording_counts_attempts_per_server_day() -> None:
    state = record_attempt(
        collected_today(attempts=3, failures=2),
        now=NOW,
        today=TODAY,
        server_day="2026-12-13",
        collected_at=NOW.isoformat(),
        read_account=True,
        cookies_expired=False,
        pushed=False,
    )
    assert (state.attempts, state.failures, state.unpushed) == (4, 0, True)
    failed = record_attempt(
        state,
        now=NOW,
        today=datetime.date(2026, 12, 14),
        server_day="2026-12-14",
        collected_at=NOW.isoformat(),
        read_account=False,
        cookies_expired=True,
        pushed=True,
    )
    assert (failed.attempts, failed.failures, failed.cookies_expired) == (1, 1, True)
    # A failed read keeps the last good day.
    assert failed.server_day == "2026-12-13"


def test_state_survives_a_broken_file(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    assert collect_state.load(path) == CollectState()
    path.write_text("{not json")
    assert collect_state.load(path) == CollectState()
    collect_state.save(path, collected_today())
    assert collect_state.load(path) == collected_today()


# The command, end to end with fakes: count how often HoYoLAB would be read.


@pytest.fixture
def auto(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    monkeypatch.setenv("GPLANNER_HOME", str(tmp_path))
    settings = Settings.load({"WEB_INGEST_URL": "https://app.invalid", "WEB_INGEST_TOKEN": "t"})
    monkeypatch.setattr(cli.Settings, "load", classmethod(lambda cls: settings))
    state: dict[str, Any] = {"reads": 0, "pushes": 0, "expired": False, "push_fails": False}

    async def gather(settings: Any, *, clock: Any, now: Any, dry_run: bool = False) -> Collection:
        state["reads"] += 1
        expired = state["expired"]
        return Collection(
            collected_at=clock.now_utc(now).isoformat(timespec="seconds"),
            server_day=clock.server_day(now).isoformat(),
            roster=None if expired else from_fixture_roster(),
            cookies_expired=expired,
            failures=("Roster not read: rejected",) if expired else (),
        )

    async def push(settings: Any, body: str) -> AccountPushResult:
        state["pushes"] += 1
        if state["push_fails"]:
            raise WebIngestError("account data: HTTP 503")
        return AccountPushResult("id", "", "")

    async def no_refresh(settings: Any) -> str | None:
        return None

    monkeypatch.setattr(cli, "_gather", gather)
    monkeypatch.setattr(cli, "push_account_data", push)
    monkeypatch.setattr(cli, "refresh_requested", no_refresh)
    state["tmp"] = tmp_path
    return state


def from_fixture_roster() -> Any:
    from gplanner.models import RosterResult

    return RosterResult(())


def collect_auto() -> int:
    return cli.main(["collect", "--auto", "--no-log", "--no-notion"])


def age_last_attempt(tmp: Path, minutes: float) -> None:
    path = tmp / ".cache" / "collect" / "state.json"
    state = collect_state.load(path)
    last = datetime.datetime.fromisoformat(state.last_attempt_at or "")
    state.last_attempt_at = (last - datetime.timedelta(minutes=minutes)).isoformat()
    collect_state.save(path, state)


def test_every_five_minutes_reads_hoyolab_once(auto: dict[str, Any]) -> None:
    for _ in range(12):  # an hour of scheduler calls
        collect_auto()
    assert (auto["reads"], auto["pushes"]) == (1, 1)


def test_refused_cookies_are_not_retried_all_day(auto: dict[str, Any]) -> None:
    auto["expired"] = True
    assert collect_auto() == cli.EXIT_FAILED
    for _ in range(5):
        age_last_attempt(auto["tmp"], 120)  # hours pass
        collect_auto()
    assert auto["reads"] == 1
    # Saving .env (new cookies) lets the next call try again.
    age_last_attempt(auto["tmp"], 120)
    (auto["tmp"] / ".env").write_text("# edited\n")
    auto["expired"] = False
    collect_auto()
    assert auto["reads"] == 2


def test_a_failed_push_is_retried_without_reading_hoyolab(auto: dict[str, Any]) -> None:
    auto["push_fails"] = True
    assert collect_auto() == cli.EXIT_FAILED
    assert collect_auto() == cli.EXIT_FAILED  # push only
    auto["push_fails"] = False
    assert collect_auto() == cli.EXIT_OK
    assert (auto["reads"], auto["pushes"]) == (1, 3)
    collect_auto()
    assert (auto["reads"], auto["pushes"]) == (1, 3)


def test_by_hand_always_collects_but_still_counts(auto: dict[str, Any]) -> None:
    cli.main(["collect", "--no-log", "--no-notion"])
    cli.main(["collect", "--no-log", "--no-notion"])
    assert auto["reads"] == 2
    state = collect_state.load(auto["tmp"] / ".cache" / "collect" / "state.json")
    assert state.attempts == 2
    collect_auto()  # within 15 minutes: nothing
    assert auto["reads"] == 2
