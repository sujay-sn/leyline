from __future__ import annotations

import json
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fake_notion import FakeNotion
from gplanner import cli
from gplanner.ambr.client import AmbrError
from gplanner.clock import Clock
from gplanner.config import Settings
from gplanner.hoyolab.client import HoyolabAuthError, HoyolabCaptchaError, HoyolabError
from gplanner.hoyolab.map import MapError
from gplanner.meta import client as meta_client
from gplanner.meta.client import MetaError
from gplanner.meta.schema import parse_meta
from gplanner.models import (
    AppSettings,
    AreaProgress,
    BatchCostResult,
    BatchMaterialSource,
    CharacterSetting,
    CharacterSnapshot,
    ChestCounts,
    CostRequest,
    DailyNotes,
    ExplorationStats,
    MaterialCollection,
    MaterialCost,
    RegionExploration,
    RosterResult,
    Talents,
    TalentTargets,
    TeamSetting,
    WeaponSnapshot,
)
from gplanner.notion.props import decode
from gplanner.planner.recommend import team_key_from_members
from gplanner.web import IngestResult, SettingsResult, WebIngestError

ROOT = Path(__file__).parent.parent
AMBR_FIXTURES = Path(__file__).parent / "fixtures" / "ambr"
MAP_FIXTURES = Path(__file__).parent / "fixtures" / "map"
META_FIXTURE = Path(__file__).parent / "fixtures" / "meta" / "meta_valid.json"
PARITY_FIXTURE = Path(__file__).parent / "fixtures" / "parity" / "notion_run.json"
DAILY_NOW = datetime(2026, 11, 26, 19, 0, tzinfo=UTC)  # Thursday on the server


def snapshot(**overrides: object) -> CharacterSnapshot:
    fields: dict[str, object] = {
        "hoyo_id": 90000001,
        "name": "Fixture A",
        "element": "Pyro",
        "weapon_type": "Sword",
        "rarity": 5,
        "level": 90,
        "ascension": 6,
        "ascension_ambiguous": False,
        "constellation": 1,
        "talents": Talents(9, 8, 10),
        "weapon": WeaponSnapshot(91000001, "Fixture Sword", 5, 90, 6, 1),
    }
    fields.update(overrides)
    return CharacterSnapshot(**fields)  # type: ignore[arg-type]


def test_format_roster_orders_and_marks_ambiguous_ascension() -> None:
    result = RosterResult(
        (
            snapshot(
                hoyo_id=2,
                name="Four Star",
                rarity=4,
                level=80,
                ascension=5,
                ascension_ambiguous=True,
                talents=None,
            ),
            snapshot(),
        )
    )
    lines = cli.format_roster(result).splitlines()

    assert lines[0].split() == [
        "Name",
        "Element",
        "Weapon",
        "type",
        "Rarity",
        "Lv",
        "Asc",
        "C",
        "N/S/B",
        "Weapon",
    ]
    assert lines[2].startswith("Fixture A")
    assert "9/8/10" in lines[2]
    assert "Fixture Sword Lv90 R1" in lines[2]
    assert lines[3].startswith("Four Star")
    assert " 5? " in lines[3]
    assert " - " in lines[3]
    assert "2 characters." in lines
    assert any(line.startswith("Asc with ?") for line in lines)


# Fakes


class FakeAmbrApi:
    """Stands in for ambr.client.AmbrApi, serving the Project Amber fixtures."""

    calls: list[str] = []
    fail = False

    async def __aenter__(self) -> FakeAmbrApi:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def __call__(self, name: str) -> Any:
        FakeAmbrApi.calls.append(name)
        if FakeAmbrApi.fail:
            raise AmbrError(f"{name}: HTTP 503")
        return json.loads((AMBR_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class FakeMapApi:
    """Stands in for hoyolab.map.MapApi, serving the map fixtures."""

    calls: list[str] = []
    fail = False

    async def __aenter__(self) -> FakeMapApi:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def __call__(self, name: str) -> Any:
        FakeMapApi.calls.append(name)
        if FakeMapApi.fail:
            raise MapError(f"{name}: HTTP 503")
        return json.loads((MAP_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class FakeMetaApi:
    """Stands in for gplanner.meta.client.MetaApi, serving meta_valid.json."""

    calls: list[tuple[str, str | None]] = []
    fail: Exception | None = None
    payload: dict[str, Any] | None = None

    def __init__(self, url: str, *, token: str | None = None, **_: Any) -> None:
        self.url = url
        self.token = token

    async def __aenter__(self) -> FakeMetaApi:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def __call__(self) -> Any:
        FakeMetaApi.calls.append((self.url, self.token))
        if FakeMetaApi.fail is not None:
            raise FakeMetaApi.fail
        if FakeMetaApi.payload is not None:
            return FakeMetaApi.payload
        return json.loads(META_FIXTURE.read_text(encoding="utf-8"))


class FakeCalculator:
    def __init__(self) -> None:
        self.requests: list[CostRequest] = []

    async def fetch_cost(self, request: CostRequest) -> tuple[MaterialCost, ...]:
        self.requests.append(request)
        return (
            MaterialCost(202, "Mora", 1000 * (request.level_target - request.level_current)),
            MaterialCost(100030, "Glaze Lily", 168),
            MaterialCost(90000001, "Teachings of Freedom", 9),
            MaterialCost(90000002, "Fixture Drop", 18),
        )


class FixedClock(Clock):
    def now_utc(self, now: datetime | None = None) -> datetime:
        return super().now_utc(now or DAILY_NOW)


EXPLORATION_FIXTURE = ExplorationStats(
    regions=(
        RegionExploration(
            901, 0, "Fixture Northland", 87.2, areas=(AreaProgress("Fixture Valley", 74.5),)
        ),
    ),
    oculi=(("cryoculus", 180),),
    chests=ChestCounts(common=10, exquisite=5),
    achievements=100,
)

NOTES_FIXTURE = DailyNotes(
    current_resin=120,
    max_resin=200,
    resin_full_in_seconds=38400,
    completed_commissions=2,
    max_commissions=4,
    commission_reward_claimed=False,
    weekly_discounts_left=2,
    max_weekly_discounts=3,
    expeditions_finished=1,
    expeditions_out=3,
    max_expeditions=5,
    realm_currency=1800,
    max_realm_currency=2400,
    transformer_ready_in_seconds=None,
)

# Fixture A at level 70, set by hand in the app to build to 90.
BUILD_FIXTURE_A = AppSettings(
    characters=(CharacterSetting(90000001, manual_override=True, building=True, target_level=90),)
)


async def no_sleep(seconds: float) -> None:
    return None


def _recommend_roster() -> RosterResult:
    return RosterResult(
        (
            snapshot(
                hoyo_id=10000073,
                name="Nahida",
                element="Dendro",
                weapon_type="Catalyst",
                rarity=5,
                level=80,
                ascension=5,
                constellation=0,
                talents=Talents(1, 6, 6),
                weapon=WeaponSnapshot(14511, "A Thousand Floating Dreams", 5, 80, 5, 1),
                icon="https://example.invalid/nahida.png",
            ),
            snapshot(
                hoyo_id=10000025,
                name="Xingqiu",
                element="Hydro",
                weapon_type="Sword",
                rarity=4,
                level=80,
                ascension=5,
                constellation=6,
                talents=Talents(1, 6, 6),
                weapon=WeaponSnapshot(11403, "Sacrificial Sword", 4, 80, 5, 5),
            ),
            snapshot(
                hoyo_id=10000089,
                name="Furina",
                element="Hydro",
                weapon_type="Sword",
                rarity=5,
                level=80,
                ascension=5,
                constellation=0,
                talents=Talents(1, 6, 6),
                weapon=WeaponSnapshot(11426, "Fleuve Cendre Ferryman", 4, 80, 5, 5),
            ),
            snapshot(
                hoyo_id=10000065,
                name="Kuki Shinobu",
                element="Electro",
                weapon_type="Sword",
                rarity=4,
                level=80,
                ascension=5,
                constellation=2,
                talents=Talents(1, 6, 1),
                weapon=WeaponSnapshot(11407, "Iron Sting", 4, 80, 5, 1),
            ),
        )
    )


# init-notion


@pytest.fixture
def notion_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """init-notion wired to a fake Notion and an in-memory .env."""
    fake = FakeNotion()
    env: dict[str, str] = {"NOTION_TOKEN": "fake", "NOTION_PARENT_PAGE_ID": "parent-page"}
    real_load = Settings.load
    monkeypatch.setenv("GPLANNER_HOME", str(tmp_path))
    monkeypatch.setattr(cli.Settings, "load", classmethod(lambda cls: real_load(dict(env))))
    monkeypatch.setattr(cli, "make_client", lambda settings: fake)
    monkeypatch.setattr(cli, "save_env_values", lambda values: env.update(values))
    return {"fake": fake, "env": env}


def test_init_notion_creates_then_checks_the_databases(
    notion_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init-notion"]) == cli.EXIT_OK
    assert "All five databases match the expected schema." in capsys.readouterr().out
    assert "NOTION_DS_CHARACTERS" in notion_workspace["env"]
    assert "NOTION_DS_TEAMS" in notion_workspace["env"]
    assert cli.main(["init-notion", "--check"]) == cli.EXIT_OK
    assert notion_workspace["fake"].closed


def test_init_notion_check_reports_problems(
    notion_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["init-notion"])
    fake: FakeNotion = notion_workspace["fake"]
    props = fake.sources[notion_workspace["env"]["NOTION_DS_CHARACTERS"]]["properties"]
    props["Lvl"] = props.pop("Level")
    capsys.readouterr()

    assert cli.main(["init-notion", "--check"]) == cli.EXIT_FAILED
    err = capsys.readouterr().err
    assert "problem: Characters: property 'Level' is missing (renamed or deleted?)" in err


def test_init_notion_dry_run_writes_nothing(
    notion_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init-notion", "--dry-run"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Would create Characters with 28 properties" in out
    assert "Would create Teams with 9 properties" in out
    assert "Dry run: nothing was written." in out
    assert notion_workspace["fake"].calls == []
    assert "NOTION_DS_CHARACTERS" not in notion_workspace["env"]


def test_missing_notion_token_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli.Settings, "load", classmethod(lambda cls: Settings()))
    assert cli.main(["init-notion", "--check"]) == cli.EXIT_FAILED
    assert "Missing in .env: NOTION_TOKEN" in capsys.readouterr().err


# run


@pytest.fixture
def run_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """``run`` wired to fake HoYoLAB, map, Amber and app settings. No Notion at all."""
    env: dict[str, str] = {}
    calculator = FakeCalculator()
    state: dict[str, Any] = {
        "env": env,
        "roster": RosterResult((snapshot(level=70, ascension=4),)),
        "notes": NOTES_FIXTURE,
        "exploration": EXPLORATION_FIXTURE,
        "app": BUILD_FIXTURE_A,
        "settings_source": "fetched",
        "settings_warnings": (),
        "locked": (),
        "calls": [],
        "calculator": calculator,
        "snapshot_file": tmp_path / "out" / "snapshot.json",
    }

    class Everything:
        async def fetch_roster(self) -> RosterResult:
            state["calls"].append("roster")
            if isinstance(state["roster"], Exception):
                raise state["roster"]
            return state["roster"]

        async def fetch_cost(self, request: CostRequest) -> tuple[MaterialCost, ...]:
            state["calls"].append("cost")
            return await calculator.fetch_cost(request)

        async def fetch_notes(self) -> DailyNotes:
            state["calls"].append("notes")
            if isinstance(state["notes"], Exception):
                raise state["notes"]
            return state["notes"]

        async def fetch_exploration(self) -> ExplorationStats:
            state["calls"].append("exploration")
            if isinstance(state["exploration"], Exception):
                raise state["exploration"]
            return state["exploration"]

    async def fake_fetch_settings(settings: Settings, cache_dir: Path, **_: Any) -> SettingsResult:
        state["calls"].append("settings")
        return SettingsResult(state["app"], state["settings_source"], state["settings_warnings"])

    async def fake_fetch_locked_teams(settings: Settings, **_: Any) -> Any:
        return state["locked"], ()

    def no_notion(settings: Settings) -> Any:
        raise AssertionError("run must not talk to Notion")

    real_load = Settings.load
    monkeypatch.setenv("GPLANNER_HOME", str(tmp_path))
    monkeypatch.setattr(cli.Settings, "load", classmethod(lambda cls: real_load(dict(env))))
    monkeypatch.setattr(
        cli.HoyolabClient, "from_settings", classmethod(lambda cls, s: Everything())
    )
    monkeypatch.setattr(cli, "fetch_settings", fake_fetch_settings)
    monkeypatch.setattr(cli, "fetch_locked_teams", fake_fetch_locked_teams)
    monkeypatch.setattr(cli, "make_client", no_notion)
    monkeypatch.setattr(cli.notion_mirror, "make_client", no_notion)
    monkeypatch.setattr(cli, "MapApi", FakeMapApi)
    monkeypatch.setattr(cli, "AmbrApi", FakeAmbrApi)
    monkeypatch.setattr(cli, "Clock", FixedClock)
    monkeypatch.setattr(cli, "default_snapshot_file", lambda: state["snapshot_file"])
    monkeypatch.setattr(cli.classify, "default_data_dir", lambda: ROOT / "data")
    monkeypatch.setattr(cli.hoyomap, "default_cache_dir", lambda: tmp_path / "map")
    monkeypatch.setattr(cli.ambr_client, "default_cache_dir", lambda: tmp_path / "ambr")
    monkeypatch.setattr(cli.cost_cache, "default_cache_dir", lambda: tmp_path / "calculator")
    monkeypatch.setattr(cli.meta_client, "default_cache_dir", lambda: tmp_path / "meta")
    monkeypatch.setattr(meta_client, "MetaApi", FakeMetaApi)
    for fake in (FakeMapApi, FakeAmbrApi):
        fake.calls = []
        fake.fail = False
    FakeMetaApi.calls = []
    FakeMetaApi.fail = None
    FakeMetaApi.payload = None
    return state


def _snapshot(state: dict[str, Any]) -> dict[str, Any]:
    return json.loads(state["snapshot_file"].read_text(encoding="utf-8"))


def test_run_plans_from_app_settings_without_notion(
    run_workspace: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "logs" / "run.log"
    snap_path: Path = run_workspace["snapshot_file"]
    capsys.readouterr()

    assert cli.main(["run", "--log-file", str(log)]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert out.startswith(
        "== run at 2026-11-26T14:00-05:00 (2026-11-26T19:00+00:00), server day Thu 26 Nov\n"
    )
    sections = ["-- map", "-- roster", "-- settings", "-- recommend", "-- needs", "-- plan"]
    assert [out.index(s) for s in sections] == sorted(out.index(s) for s in sections)
    assert "Settings: from the app (1 characters, 0 teams, 0 gathered)." in out
    assert "Skipped: no meta data configured." in out
    assert "Calculator: 1 building, 1 asked" in out
    assert "Materials: 4 needed, 4 short." in out
    assert "Server day: Thu 26 Nov." in out
    assert "Checklist:\n  Commissions: 2/4 done" in out
    assert "  Glaze Lily: 168 short, for Fixture A. Liyue." in out
    assert f"Snapshot: {snap_path}." in out
    assert out.rstrip().endswith("== run finished.")
    assert err.count("Unclassified: Fixture Drop (item 90000002)") == 1

    snap = _snapshot(run_workspace)
    assert snap["server_day"] == "2026-11-26"
    fixture_a = next(c for c in snap["characters"] if c["hoyo_id"] == 90000001)
    assert fixture_a["building"] is True
    assert {n["item_key"]: n["quantity"] for n in fixture_a["needs"]} == {
        "item:202": 20000,
        "item:100030": 168,
        "item:90000001": 9,
        "item:90000002": 18,
    }
    lily = next(m for m in snap["materials"] if m["item_key"] == "item:100030")
    assert lily["short_by"] == 168
    # Nothing in the snapshot points at a Notion page any more.
    for entry in [*snap["characters"], *snap["materials"], *snap["resin_plan"]["overworld_tasks"]]:
        assert entry["page_id"] is None

    # Same targets next time: the calculator isn't asked again.
    assert cli.main(["run", "--log-file", str(log)]) == cli.EXIT_OK
    assert "Calculator: 1 building, 0 asked, 1 unchanged since last time" in capsys.readouterr().out
    assert len(run_workspace["calculator"].requests) == 1
    logged = log.read_text(encoding="utf-8")
    assert logged.count("== run at ") == 2
    assert logged.count("== run finished.") == 2


def test_run_without_settings_or_meta_builds_nothing(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["app"] = AppSettings()
    run_workspace["settings_source"] = "none"
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Settings: none, so auto-pilot decides everything." in out
    assert "Calculator: 0 building" in out
    assert "Materials: 0 needed, 0 short." in out
    assert run_workspace["calculator"].requests == []


def test_run_names_a_character_with_no_targets(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["app"] = AppSettings(
        characters=(CharacterSetting(90000001, manual_override=True, building=True),)
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "1 at target" in out
    assert "note: Fixture A: no target above the current levels" in out
    assert run_workspace["calculator"].requests == []


def test_run_with_expired_cookies_skips_needs_but_still_plans(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["roster"] = HoyolabAuthError(
        "Character list: HoYoLAB rejected the cookies. Refresh them in .env."
    )
    capsys.readouterr()

    assert cli.main(["run", "--no-log"]) == cli.EXIT_FAILED
    out, err = capsys.readouterr()
    assert "-- needs\nSkipped: the cookies were rejected." in out
    assert "Server day: Thu 26 Nov." in out
    assert "== run finished with problems: 1 failed or skipped." in out
    # Notes would fail the same way, so they aren't asked for again.
    assert run_workspace["calls"] == ["roster", "settings"]
    warning = (
        "Roster and needs not planned: Character list: HoYoLAB rejected the cookies. "
        "Refresh them in .env."
    )
    assert _snapshot(run_workspace)["warnings"].count(warning) == 1
    assert err.count(warning) == 1


def test_run_with_a_captcha_stops_that_step_only(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["roster"] = HoyolabCaptchaError("Character list: HoYoLAB asked for a captcha.")
    capsys.readouterr()

    assert cli.main(["run", "--no-log"]) == cli.EXIT_FAILED
    out = capsys.readouterr().out
    assert "-- roster\nFailed: Character list: HoYoLAB asked for a captcha." in out
    assert run_workspace["calls"] == ["roster", "settings", "notes", "exploration"]
    snap = _snapshot(run_workspace)
    assert "Roster not read: Character list: HoYoLAB asked for a captcha." in snap["warnings"]
    assert snap["notes"]["current_resin"] == 120


def test_run_records_exploration_and_what_changed_since_the_last_run(
    run_workspace: dict[str, Any], tmp_path: Path
) -> None:
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    first = _snapshot(run_workspace)["exploration"]
    assert first["regions"][0]["areas"] == [{"name": "Fixture Valley", "explored": 74.5}]
    assert first["changes"] is None  # nothing to compare against yet
    assert (tmp_path / ".cache" / "exploration" / "latest.json").is_file()

    region = EXPLORATION_FIXTURE.regions[0]
    run_workspace["exploration"] = replace(
        EXPLORATION_FIXTURE,
        regions=(replace(region, areas=(AreaProgress("Fixture Valley", 100.0),)),),
        oculi=(("cryoculus", 183),),
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    changes = _snapshot(run_workspace)["exploration"]["changes"]
    assert changes["oculi"] == [{"kind": "cryoculus", "gained": 3}]
    assert changes["percents"] == [
        {"region": "Fixture Northland", "area": "Fixture Valley", "before": 74.5, "after": 100.0}
    ]


def test_run_exploration_failure_is_only_a_warning(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["exploration"] = HoyolabError("Exploration: data is not public")
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    snap = _snapshot(run_workspace)
    assert snap["exploration"] is None
    assert "Exploration not read: Exploration: data is not public" in snap["warnings"]


GUIDES_FIXTURE = Path(__file__).parent / "fixtures" / "guides" / "guides_valid.json"


def test_run_adds_matched_guides_from_the_workflow_output(
    run_workspace: dict[str, Any], tmp_path: Path
) -> None:
    # Nothing there yet: no guides and no warning.
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    snap = _snapshot(run_workspace)
    assert snap["guides"] is None
    assert not any("Guides" in w for w in snap["warnings"])

    out = tmp_path / "meta-n8n" / "output"
    out.mkdir(parents=True)
    (out / "guides.json").write_text(GUIDES_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    guides = _snapshot(run_workspace)["guides"]
    assert len(guides["videos"]) == 17
    assert guides["videos"][3]["series"] == "In the Dwelling of Life"


def test_run_named_guides_file_that_fails_is_a_warning(
    run_workspace: dict[str, Any], tmp_path: Path
) -> None:
    run_workspace["env"]["GUIDES_FILE"] = str(tmp_path / "nowhere" / "guides.json")
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    snap = _snapshot(run_workspace)
    assert snap["guides"] is None
    assert any(w.startswith("Guides not read: guides.json not found") for w in snap["warnings"])

    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
    run_workspace["env"]["GUIDES_FILE"] = str(broken)
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert any("Guides not read" in w for w in _snapshot(run_workspace)["warnings"])


def test_run_dry_run_keeps_the_exploration_history(
    run_workspace: dict[str, Any], tmp_path: Path
) -> None:
    assert cli.main(["run", "--dry-run", "--no-log"]) == cli.EXIT_OK
    assert not (tmp_path / ".cache" / "exploration" / "latest.json").exists()


def test_run_dry_run_and_no_snapshot_write_nothing(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    snap_path: Path = run_workspace["snapshot_file"]
    capsys.readouterr()
    assert cli.main(["run", "--dry-run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "server day Thu 26 Nov, dry run" in out
    assert f"Snapshot: {snap_path} (dry run, not written)." in out
    assert "Dry run: no snapshot was written or pushed." in out
    assert not snap_path.exists()

    assert cli.main(["run", "--no-log", "--no-snapshot"]) == cli.EXIT_OK
    assert "Snapshot:" not in capsys.readouterr().out
    assert not snap_path.exists()


def test_run_snapshot_path_from_settings_and_flag(
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "project_root", lambda: tmp_path)
    run_workspace["env"]["SNAPSHOT_FILE"] = "custom/from-env.json"
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    env_snap = tmp_path / "custom" / "from-env.json"
    assert f"Snapshot: {env_snap}." in capsys.readouterr().out
    assert env_snap.is_file()

    cwd_dir = tmp_path / "workdir"
    cwd_dir.mkdir()
    monkeypatch.chdir(cwd_dir)
    assert cli.main(["run", "--no-log", "--snapshot-file", "cli-out/snap.json"]) == cli.EXIT_OK
    assert (cwd_dir / "cli-out" / "snap.json").is_file()


def test_run_reports_bad_data_files_before_any_request(
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad_data = tmp_path / "bad_data"
    bad_data.mkdir()
    (bad_data / "domain_schedule.yaml").write_text("", encoding="utf-8")
    (bad_data / "material_overrides.yaml").write_text("", encoding="utf-8")
    (bad_data / "artifact_domains.yaml").write_text("domains: 123\n", encoding="utf-8")
    monkeypatch.setattr(cli.classify, "default_data_dir", lambda: bad_data)

    assert cli.main(["run", "--no-log"]) == cli.EXIT_FAILED
    out, err = capsys.readouterr()
    assert "error: artifact_domains.yaml: domains must be a list" in err
    assert "== run failed: no plan was made." in out
    assert run_workspace["calls"] == []

    shutil.copy(ROOT / "data" / "artifact_domains.yaml", bad_data / "artifact_domains.yaml")
    (bad_data / "domain_schedule.yaml").write_text("talent_books: 3\n", encoding="utf-8")
    assert cli.main(["run", "--no-log"]) == cli.EXIT_FAILED
    assert "error: domain_schedule.yaml: talent_books must be a list" in capsys.readouterr().err


def test_run_without_the_map_still_plans(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    FakeMapApi.fail = True
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Map: no data." in out
    assert "warning: Map: info: HTTP 503" in err
    assert "Calculator: 1 building, 1 asked" in out


def test_run_uses_old_ambr_cache_and_warns_once(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["refresh-ambr"]) == cli.EXIT_OK
    FakeAmbrApi.fail = True
    capsys.readouterr()

    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    _, err = capsys.readouterr()
    assert err.count("warning: Ambr: version: HTTP 503") == 1
    assert err.count("Using Project Amber data from an older cache (version 72f1).") == 1
    warnings = _snapshot(run_workspace)["warnings"]
    assert warnings.count("Ambr: version: HTTP 503") == 1
    assert warnings.count("Using Project Amber data from an older cache (version 72f1).") == 1


def test_run_puts_app_settings_problems_on_the_plan(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["settings_source"] = "cached"
    run_workspace["settings_warnings"] = (
        "Couldn't read your app settings (app settings: HTTP 503). Used the last saved copy.",
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Settings: last saved copy (1 characters, 0 teams, 0 gathered)." in out
    assert run_workspace["settings_warnings"][0] in _snapshot(run_workspace)["warnings"]


def test_run_counts_ascended_at_cap_only_at_a_cap(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["app"] = AppSettings(
        characters=(
            CharacterSetting(
                90000001,
                manual_override=True,
                building=True,
                target_level=90,
                ascended_at_cap=True,
            ),
        )
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert run_workspace["calculator"].requests[-1].level_current == 71

    run_workspace["roster"] = RosterResult((snapshot(level=72, ascension=5),))
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    _, err = capsys.readouterr()
    assert "Fixture A: 'Already ascended' is on but level 72 isn't a cap." in err
    assert run_workspace["calculator"].requests[-1].level_current == 72


def test_run_works_out_when_a_gathered_specialty_is_back(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    gathered = DAILY_NOW - timedelta(hours=1)
    run_workspace["app"] = AppSettings(
        characters=BUILD_FIXTURE_A.characters,
        collections=(MaterialCollection("item:100030", gathered.isoformat()),),
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert "1 gathered" in capsys.readouterr().out
    snap = _snapshot(run_workspace)
    (task,) = [t for t in snap["resin_plan"]["overworld_tasks"] if t["item_key"] == "item:100030"]
    assert task["back_at_utc"] == (gathered + timedelta(hours=48)).isoformat(timespec="seconds")


def test_run_uses_batch_compute_with_live_inventory(
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class BatchFake:
        async def fetch_roster(self) -> RosterResult:
            return run_workspace["roster"]

        async def fetch_notes(self) -> DailyNotes:
            return NOTES_FIXTURE

        async def fetch_exploration(self) -> ExplorationStats:
            return EXPLORATION_FIXTURE

        async def fetch_batch_costs(self, requests: Any) -> BatchCostResult:
            return BatchCostResult(
                per_character={90000001: (MaterialCost(90200001, "Teachings of Contention", 9),)},
                overall=(MaterialCost(90200001, "Teachings of Contention", 9, lacking=4),),
                available={},
                sources={
                    90200001: BatchMaterialSource(
                        90200001,
                        "MT_DUNGEON",
                        domain_name="Blazing Ruins",
                        drop_days=("Mon", "Thu", "Sun"),
                    )
                },
                has_user_info=True,
            )

    monkeypatch.setattr(cli.HoyolabClient, "from_settings", classmethod(lambda cls, s: BatchFake()))
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "1 in batch (live inventory synced)" in out
    (mat,) = _snapshot(run_workspace)["materials"]
    assert mat["type"] == "Talent book"
    assert mat["region"] == "Natlan"
    assert mat["short_by"] == 4  # 9 needed, 5 owned


def test_run_falls_back_to_v2_compute_when_batch_fails(
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calculator: FakeCalculator = run_workspace["calculator"]

    class FailingBatch:
        async def fetch_roster(self) -> RosterResult:
            return run_workspace["roster"]

        async def fetch_notes(self) -> DailyNotes:
            return NOTES_FIXTURE

        async def fetch_exploration(self) -> ExplorationStats:
            return EXPLORATION_FIXTURE

        async def fetch_batch_costs(self, requests: Any) -> BatchCostResult:
            raise HoyolabError("Batch calculator: temporarily unavailable")

        async def fetch_cost(self, request: CostRequest) -> tuple[MaterialCost, ...]:
            return await calculator.fetch_cost(request)

    monkeypatch.setattr(
        cli.HoyolabClient, "from_settings", classmethod(lambda cls, s: FailingBatch())
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Calculator: 1 building, 1 asked" in out
    assert "Batch calculator failed" in err


def test_run_notes_a_placeholder_weapon(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["roster"] = RosterResult(
        (snapshot(level=70, ascension=4, weapon=WeaponSnapshot(11101, "Dull Blade", 1, 1, 0, 1)),)
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "note: Fixture A: equipped weapon Dull Blade (1★) is a placeholder" in out
    assert run_workspace["calculator"].requests[-1].weapon_id is None


def test_run_auto_pilot_builds_the_meta_team(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["roster"] = _recommend_roster()
    run_workspace["app"] = AppSettings()
    run_workspace["env"]["META_FILE"] = str(META_FIXTURE)
    run_workspace["env"]["GENSHIN_UID"] = "999999999"
    run_workspace["env"]["WEB_INGEST_TOKEN"] = "secret-token-value"
    capsys.readouterr()

    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Active teams: Nahida Double Hydro Hyperbloom." in out
    assert "Calculator: 4 building, 4 asked" in out
    assert run_workspace["calls"].count("roster") == 1
    assert run_workspace["calls"].count("notes") == 1
    assert FakeAmbrApi.calls.count("version") == 1

    raw = run_workspace["snapshot_file"].read_text(encoding="utf-8")
    assert "999999999" not in raw
    assert "secret-token-value" not in raw
    snap = json.loads(raw)
    assert snap["meta"]["version"] == "5.3-2026w49"
    assert snap["teams"] and "slots" in snap["teams"][0]
    nahida = next(c for c in snap["characters"] if c["hoyo_id"] == 10000073)
    assert nahida["roster"] is not None
    assert nahida["recommendation"] is not None


def test_run_matches_the_recorded_notion_based_run(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """The in-memory plan gives the same builds, teams, needs and materials as the
    Notion-based run did on the same inputs (recorded in fixtures/parity)."""
    recorded = json.loads(PARITY_FIXTURE.read_text(encoding="utf-8"))
    run_workspace["roster"] = _recommend_roster()
    run_workspace["app"] = AppSettings()
    run_workspace["env"]["META_FILE"] = str(META_FIXTURE)
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    snap = _snapshot(run_workspace)

    characters = sorted(
        (
            {
                "hoyo_id": c["hoyo_id"],
                "building": c["building"],
                "priority": c["priority"],
                "target_level": c["recommendation"]["target_level"],
                "target_talents": [
                    c["recommendation"]["target_talents"][slot]
                    for slot in ("normal", "skill", "burst")
                ],
                "build_status": c["build_status"],
            }
            for c in snap["characters"]
        ),
        key=lambda c: c["hoyo_id"],
    )
    assert characters == recorded["characters"]

    teams = sorted(
        (
            {"key": t["key"], "active": t["active"], "readiness_pct": t["readiness_pct"]}
            for t in snap["teams"]
        ),
        key=lambda t: t["key"],
    )
    # The recording has the meta's own team keys; teams are now keyed by their members.
    meta = parse_meta(json.loads(META_FIXTURE.read_text(encoding="utf-8")))
    member_key = {t.key: team_key_from_members(t.slots, t.mode) for t in meta.teams}
    recorded_teams = sorted(
        ({**t, "key": member_key[t["key"]]} for t in recorded["teams"]), key=lambda t: t["key"]
    )
    assert teams == recorded_teams

    needs = sorted(
        (
            {"hoyo_id": c["hoyo_id"], "item_id": n["item_id"], "quantity": n["quantity"]}
            for c in snap["characters"]
            for n in c["needs"]
        ),
        key=lambda n: (n["hoyo_id"], n["item_id"]),
    )
    # Notion kept a row for a need of 0, which changes nothing.
    assert needs == [n for n in recorded["needs"] if n["quantity"] > 0]

    materials = sorted(
        (
            {
                "item_id": m["item_id"],
                "type": m["type"],
                "source": m["source"],
                "region": m["region"],
                "farm_days": sorted(m["farm_days"]),
            }
            for m in snap["materials"]
        ),
        key=lambda m: m["item_id"],
    )
    assert materials == recorded["materials"]


def test_run_honours_manual_builds_and_team_pins_from_the_app(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["roster"] = _recommend_roster()
    run_workspace["env"]["META_FILE"] = str(META_FIXTURE)
    run_workspace["app"] = AppSettings(
        characters=(
            CharacterSetting(
                10000073,
                manual_override=True,
                building=False,
                target_level=80,
                target_talents=TalentTargets(),
            ),
            # Not overridden: these values are ignored.
            CharacterSetting(10000025, building=False, priority=9),
        ),
        teams=(
            TeamSetting("nahida-furina-kuki-shinobu-xingqiu", manual_override=True, active=False),
        ),
    )
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert "Active teams: none." in capsys.readouterr().out
    snap = _snapshot(run_workspace)
    by_id = {c["hoyo_id"]: c for c in snap["characters"]}
    assert by_id[10000073]["building"] is False
    assert by_id[10000073]["recommendation"]["manual_override"] is True
    assert all(not t["active"] for t in snap["teams"])


def test_run_falls_back_to_the_local_meta_file(
    run_workspace: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "meta-n8n" / "output" / "meta.json"
    dest.parent.mkdir(parents=True)
    shutil.copy(META_FIXTURE, dest)
    run_workspace["roster"] = _recommend_roster()
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Skipped: no meta data configured." not in out
    assert "Active teams: Nahida Double Hydro Hyperbloom." in out

    shutil.rmtree(tmp_path / "meta", ignore_errors=True)
    dest.write_text("{broken-json", encoding="utf-8")
    assert cli.main(["run", "--no-log"]) == cli.EXIT_FAILED
    out = capsys.readouterr().out
    assert "Skipped: no meta data configured." not in out
    assert "Failed:" in out.split("-- recommend", 1)[1].split("-- needs", 1)[0]


def test_run_with_old_meta_cache_warns_on_the_plan_and_exits_ok(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["roster"] = _recommend_roster()
    run_workspace["env"]["META_URL"] = "https://meta.example.invalid/meta.json"
    assert cli.main(["sync-meta"]) == cli.EXIT_OK

    FakeMetaApi.fail = MetaError("HTTP 503")
    capsys.readouterr()
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Meta: version 5.3-2026w49 (game 5.3, old cache)." in out
    assert "warning: Meta: HTTP 503" in err
    assert "== run finished." in out
    warnings = _snapshot(run_workspace)["warnings"]
    assert any("Meta: HTTP 503" in line for line in warnings)
    assert any("older cache" in line for line in warnings)


def test_run_with_failing_configured_meta_records_failure_and_continues(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    FakeMetaApi.fail = MetaError("HTTP 503")
    run_workspace["env"]["META_URL"] = "https://meta.example.invalid/meta.json"
    capsys.readouterr()

    assert cli.main(["run", "--no-log"]) == cli.EXIT_FAILED
    out = capsys.readouterr().out
    assert "Failed:" in out.split("-- recommend", 1)[1].split("-- needs", 1)[0]
    assert "Server day: Thu 26 Nov." in out
    assert any(
        line.startswith("Recommendations not made:")
        for line in _snapshot(run_workspace)["warnings"]
    )


def test_run_pushes_to_the_web_app_and_warns_without_failing(
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pushed: list[str] = []
    outcome: dict[str, Any] = {"fail": False}

    async def fake_push_snapshot(settings: Settings, payload: Any, **_: Any) -> IngestResult:
        pushed.append(payload["server_day"])
        if outcome["fail"]:
            raise WebIngestError("connection refused")
        return IngestResult(
            snapshot_id="snap-run-1", server_day=payload["server_day"], schema_version=1
        )

    monkeypatch.setattr(cli, "push_snapshot", fake_push_snapshot)
    run_workspace["env"]["WEB_INGEST_URL"] = "http://127.0.0.1:8787"
    run_workspace["env"]["WEB_INGEST_TOKEN"] = "run-secret"
    capsys.readouterr()

    assert cli.main(["run", "--no-log", "--dry-run"]) == cli.EXIT_OK
    assert "Web ingest: dry run, not pushed." in capsys.readouterr().out
    assert cli.main(["run", "--no-log", "--no-ingest"]) == cli.EXIT_OK
    assert pushed == []
    capsys.readouterr()

    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert "Web ingest: pushed (snapshot snap-run-1)." in capsys.readouterr().out
    assert pushed == ["2026-11-26"]

    outcome["fail"] = True
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "== run finished." in out
    assert "warning: Web ingest failed: connection refused" in err

    del run_workspace["env"]["WEB_INGEST_TOKEN"]
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert "warning: Web ingest skipped: WEB_INGEST_TOKEN is not set." in capsys.readouterr().err


# run, copying into Notion


@pytest.fixture
def notion_copy(
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> FakeNotion:
    """``run`` with the five databases made by init-notion in a fake Notion."""
    fake = FakeNotion()
    env = run_workspace["env"]
    env.update({"NOTION_TOKEN": "fake", "NOTION_PARENT_PAGE_ID": "parent-page"})
    monkeypatch.setattr(cli, "make_client", lambda settings: fake)
    monkeypatch.setattr(cli, "save_env_values", lambda values: env.update(values))
    monkeypatch.setattr(cli.notion_mirror, "make_client", lambda settings: fake)
    monkeypatch.setattr(cli.notion_mirror, "pace_writes", no_sleep)
    assert cli.main(["init-notion"]) == cli.EXIT_OK
    capsys.readouterr()
    fake.calls.clear()
    return fake


def _pages_in(fake: FakeNotion, ds_id: str) -> list[dict[str, Any]]:
    return [p for p in fake.pages_by_id.values() if p["data_source_id"] == ds_id]


def _text(block: dict[str, Any]) -> str:
    return "".join(part["plain_text"] for part in block[block["type"]].get("rich_text", []))


def _prop(page: dict[str, Any], name: str) -> Any:
    return decode(page["properties"][name])


def test_run_copies_the_plan_into_notion_and_overwrites_edits_made_there(
    run_workspace: dict[str, Any],
    notion_copy: FakeNotion,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = run_workspace["env"]
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "-- notion" in out
    assert "Characters: 1 created" in out
    assert "Daily page " in out and ": created." in out
    assert "Notion copy not updated" not in err
    assert notion_copy.closed

    (char_page,) = _pages_in(notion_copy, env["NOTION_DS_CHARACTERS"])
    assert _prop(char_page, "HoYo ID") == 90000001
    assert _prop(char_page, "Building") is True
    assert _prop(char_page, "Manual override") is True
    assert _prop(char_page, "Target level") == 90
    assert _pages_in(notion_copy, env["NOTION_DS_NEEDS"])

    (daily_page,) = _pages_in(notion_copy, env["NOTION_DS_DAILY"])
    first = notion_copy.visible_blocks(daily_page["id"])[0]
    assert first["type"] == "callout"
    assert _text(first) == cli.notion_mirror.COPY_NOTE

    # Nothing new: the copy makes no writes.
    notion_copy.calls.clear()
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert ": unchanged." in capsys.readouterr().out
    assert notion_copy.writes() == []

    # An edit made in Notion is put back by the next run.
    notion_copy.set_property(char_page["id"], "Building", {"checkbox": False})
    notion_copy.set_property(char_page["id"], "Target level", {"number": 80})
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    capsys.readouterr()
    assert _prop(char_page, "Building") is True
    assert _prop(char_page, "Target level") == 90


def test_run_ticks_the_daily_to_dos_done_in_the_app(
    notion_copy: FakeNotion,
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    done: dict[str, Any] = {"ticks": frozenset({"pickup:item:100030"})}
    days: list[str] = []

    async def fake_fetch_ticks(settings: Settings, day: str, **_: Any) -> Any:
        days.append(day)
        return done["ticks"], ()

    monkeypatch.setattr(cli, "fetch_ticks", fake_fetch_ticks)

    def lily() -> dict[str, Any]:
        (page,) = _pages_in(notion_copy, run_workspace["env"]["NOTION_DS_DAILY"])
        blocks = notion_copy.visible_blocks(page["id"])
        (todo,) = [b for b in blocks if b["type"] == "to_do" and "Glaze Lily" in _text(b)]
        return todo

    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert days == ["2026-11-26"]
    assert lily()["to_do"]["checked"] is True

    done["ticks"] = frozenset()
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    assert lily()["to_do"]["checked"] is False

    # Ticks that couldn't be read leave Notion's as they are.
    lily_id = lily()["id"]
    notion_copy.block(lily_id)["to_do"]["checked"] = True
    done["ticks"] = None
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    capsys.readouterr()
    assert lily()["to_do"]["checked"] is True


def test_run_dry_run_and_no_notion_write_nothing_to_notion(
    notion_copy: FakeNotion, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--no-log", "--dry-run"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Characters: 1 to create" in out
    assert ": to create." in out
    assert notion_copy.writes() == []

    notion_copy.calls.clear()
    assert cli.main(["run", "--no-log", "--no-notion"]) == cli.EXIT_OK
    assert "-- notion" not in capsys.readouterr().out
    assert notion_copy.calls == []


def test_a_notion_failure_is_only_a_warning(
    notion_copy: FakeNotion,
    run_workspace: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    props = notion_copy.sources[run_workspace["env"]["NOTION_DS_CHARACTERS"]]["properties"]
    props["Lvl"] = props.pop("Level")

    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert out.rstrip().endswith("== run finished.")
    assert "warning: Notion copy not updated: " in err
    assert "'Level'" in err
    assert _snapshot(run_workspace)["server_day"] == "2026-11-26"
    assert notion_copy.writes() == []


def test_run_with_a_token_but_no_databases_says_to_run_init_notion(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    run_workspace["env"]["NOTION_TOKEN"] = "fake"
    assert cli.main(["run", "--no-log"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "-- notion" in out
    assert "Run init-notion." in err


def test_removed_commands_are_gone() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["daily"])
    for name in ("sync-roster", "recommend", "sync-needs"):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args([name])


def test_tee_skips_a_missing_console() -> None:
    import io

    log = io.StringIO()
    tee = cli._Tee(None, log)
    print("hello", file=tee)
    assert log.getvalue() == "hello\n"


# refresh-map, refresh-ambr


def test_refresh_map_fetches_then_reuses_the_cache(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert cli.main(["refresh-map", "--dry-run"]) == cli.EXIT_OK
    assert "would be fetched" in capsys.readouterr().out
    assert FakeMapApi.calls == ["info"]

    assert cli.main(["refresh-map"]) == cli.EXIT_OK
    assert "(fetched)" in capsys.readouterr().out
    assert cli.main(["refresh-map", "--dry-run"]) == cli.EXIT_OK
    assert "already cached" in capsys.readouterr().out


def test_refresh_ambr_fetches_then_reuses_the_cache(
    run_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert cli.main(["refresh-ambr", "--dry-run"]) == cli.EXIT_OK
    assert "would be fetched" in capsys.readouterr().out
    assert FakeAmbrApi.calls == ["version"]

    assert cli.main(["refresh-ambr"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Ambr: version 72f1 (fetched)." in out
    assert "3 characters, 2 weapons, 5 domain items." in out
    assert cli.main(["refresh-ambr", "--dry-run"]) == cli.EXIT_OK
    assert "already cached" in capsys.readouterr().out


# sync-meta


@pytest.fixture
def meta_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    env: dict[str, str] = {}
    real_load = Settings.load
    monkeypatch.setenv("GPLANNER_HOME", str(tmp_path))
    monkeypatch.setattr(cli.Settings, "load", classmethod(lambda cls: real_load(dict(env))))
    monkeypatch.setattr(meta_client, "MetaApi", FakeMetaApi)
    FakeMetaApi.calls = []
    FakeMetaApi.fail = None
    FakeMetaApi.payload = None
    return {"env": env, "cache_dir": tmp_path / ".cache" / "meta"}


def test_sync_meta_file_dry_run_then_caches(
    meta_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    cache_dir: Path = meta_workspace["cache_dir"]

    assert cli.main(["sync-meta", "--dry-run", "--file", str(META_FIXTURE)]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Meta: version 5.3-2026w49 (game 5.3, file)." in out
    assert "5 characters, 2 teams, 4 sources." in out
    assert "would be cached" in out
    assert "Dry run: nothing was cached." in out
    assert err == ""
    assert not cache_dir.exists()

    assert cli.main(["sync-meta", "--file", str(META_FIXTURE)]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Meta: version 5.3-2026w49 (game 5.3, file)." in out
    assert "Dry run" not in out
    assert err == ""
    assert (cache_dir / "5.3-2026w49" / "meta.json").is_file()

    assert cli.main(["sync-meta", "--dry-run", "--file", str(META_FIXTURE)]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "already cached" in out
    assert "would be cached" not in out
    assert err == ""


def test_sync_meta_remote_fetches_reuses_cache_and_falls_back(
    meta_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    meta_workspace["env"]["META_URL"] = "https://meta.example.invalid/meta.json"
    meta_workspace["env"]["META_TOKEN"] = "cli-secret-token"

    assert cli.main(["sync-meta"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Meta: version 5.3-2026w49 (game 5.3, fetched)." in out
    assert FakeMetaApi.calls == [("https://meta.example.invalid/meta.json", "cli-secret-token")]
    assert err == ""

    assert cli.main(["sync-meta"]) == cli.EXIT_OK
    out, _ = capsys.readouterr()
    assert "Meta: version 5.3-2026w49 (game 5.3, cached)." in out

    FakeMetaApi.fail = MetaError("HTTP 503")
    assert cli.main(["sync-meta"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Meta: version 5.3-2026w49 (game 5.3, old cache)." in out
    assert "warning: Meta: HTTP 503" in err

    # On old cache, --dry-run must not report "already cached" or "would be cached".
    assert cli.main(["sync-meta", "--dry-run"]) == cli.EXIT_OK
    out, err = capsys.readouterr()
    assert "Meta: version 5.3-2026w49 (game 5.3, old cache)." in out
    assert "already cached" not in out
    assert "would be cached" not in out
    assert "Dry run: nothing was cached." in out
    assert "warning: Meta: HTTP 503" in err


def test_sync_meta_missing_source_without_cache_exits_failed(
    meta_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["sync-meta"]) == cli.EXIT_FAILED
    out, err = capsys.readouterr()
    assert "Meta: no data." in out
    assert "warning: Meta: neither META_FILE nor META_URL is configured." in err


def test_sync_meta_invalid_config_exits_failed(
    meta_workspace: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    meta_workspace["env"]["META_URL"] = "ftp://invalid.example/meta.json"
    assert cli.main(["sync-meta"]) == cli.EXIT_FAILED
    assert "error: META_URL" in capsys.readouterr().err


def test_sync_meta_strict_checks_cache_dry_run_and_semantic_errors(
    meta_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "AmbrApi", FakeAmbrApi)
    FakeAmbrApi.calls = []
    FakeAmbrApi.fail = False

    # 1. Default sync-meta without --strict keeps err == "" on meta_valid.json.
    assert cli.main(["sync-meta", "--dry-run", "--file", str(META_FIXTURE)]) == cli.EXIT_OK
    _, err = capsys.readouterr()
    assert err == ""
    assert FakeAmbrApi.calls == []

    # 2. --dry-run --strict without Ambr cache emits warning and does NOT call AmbrApi.
    #    Use a single-team meta whose slots all exist in characters[].
    clean_meta = json.loads(META_FIXTURE.read_text(encoding="utf-8"))
    clean_meta["teams"] = [clean_meta["teams"][0]]
    clean_file = tmp_path / "clean_meta.json"
    clean_file.write_text(json.dumps(clean_meta), encoding="utf-8")
    assert (
        cli.main(["sync-meta", "--dry-run", "--strict", "--file", str(clean_file)]) == cli.EXIT_OK
    )
    _, err = capsys.readouterr()
    assert "no cached Project Amber data available for --dry-run --strict" in err
    assert FakeAmbrApi.calls == []

    # 3. --dry-run --strict catches meta-only semantic issues even without Ambr cache.
    bad_meta = json.loads(META_FIXTURE.read_text(encoding="utf-8"))
    bad_meta["teams"][0]["slots"][3]["character"] = "Unknown Member"
    bad_file = tmp_path / "bad_semantic.json"
    bad_file.write_text(json.dumps(bad_meta), encoding="utf-8")
    assert (
        cli.main(["sync-meta", "--dry-run", "--strict", "--file", str(bad_file)]) == cli.EXIT_FAILED
    )
    _, err = capsys.readouterr()
    assert "Unknown Member" in err
    assert FakeAmbrApi.calls == []

    # 4. Non-dry-run --strict fetches AmbrData when no cache exists and checks against it.
    assert cli.main(["sync-meta", "--strict", "--file", str(META_FIXTURE)]) == cli.EXIT_FAILED
    _, err = capsys.readouterr()
    assert FakeAmbrApi.calls == [
        "version",
        "avatar",
        "weapon",
        "reliquary",
        "daily_dungeon",
        "namecard",
    ]
    assert "not in AmbrData" in err

    # 5. Subsequent --strict uses cached AmbrData without calling AmbrApi again.
    FakeAmbrApi.calls = []
    mismatch = json.loads(META_FIXTURE.read_text(encoding="utf-8"))
    mismatch["characters"] = [
        {
            "name": "Nahida",
            "hoyo_id": 10000073,
            "tier": "S+",
            "role": "Sub-DPS",
            "key_constellations": [2],
            "stop_points": {
                "target_level": 90,
                "talent_priority": ["skill", "burst", "normal"],
                "talent_targets": {"normal": 1, "skill": 9, "burst": 9},
                "er_target": 140,
                "substat_targets": ["EM", "CRIT Rate"],
            },
            "recommended_sets": [{"pieces": [{"set_name": "Deepwood Memories", "count": 4}]}],
            "main_stats": {"sands": ["EM"], "goblet": ["Dendro DMG"], "circlet": ["CRIT Rate"]},
            "ranked_weapons": [{"name": "A Thousand Floating Dreams", "rarity": 5, "rank": 1}],
        },
        {
            "name": "Xingqiu",
            "hoyo_id": 10000025,
            "tier": "S",
            "role": "Sub-DPS",
            "key_constellations": [6],
            "stop_points": {
                "target_level": 80,
                "talent_priority": ["burst", "skill", "normal"],
                "talent_targets": {"normal": 1, "skill": 8, "burst": 9},
                "er_target": 180,
                "substat_targets": ["ER", "CRIT Rate"],
            },
            "recommended_sets": [{"pieces": [{"set_name": "Emblem of Severed Fate", "count": 4}]}],
            "main_stats": {"sands": ["ER"], "goblet": ["Hydro DMG"], "circlet": ["CRIT Rate"]},
            "ranked_weapons": [{"name": "Dull Blade", "rarity": 3, "rank": 1}],
        },
        {
            "name": "Traveler",
            "hoyo_id": 10000005,
            "tier": "A",
            "role": "Support",
            "key_constellations": [],
            "stop_points": {
                "target_level": 80,
                "talent_priority": ["burst", "skill", "normal"],
                "talent_targets": {"normal": 1, "skill": 8, "burst": 8},
                "er_target": 180,
                "substat_targets": ["ER"],
            },
            "recommended_sets": [{"pieces": [{"set_name": "Deepwood Memories", "count": 4}]}],
            "main_stats": {"sands": ["ER"], "goblet": ["Dendro DMG"], "circlet": ["CRIT Rate"]},
            "ranked_weapons": [{"name": "Dull Blade", "rarity": 3, "rank": 1}],
        },
    ]
    mismatch_file = tmp_path / "ambr_mismatch.json"
    mismatch_file.write_text(json.dumps(mismatch), encoding="utf-8")
    assert cli.main(["sync-meta", "--strict", "--file", str(mismatch_file)]) == cli.EXIT_FAILED
    _, err = capsys.readouterr()
    assert FakeAmbrApi.calls == []
    assert "Dull Blade" in err
    assert "expected 1* in AmbrData" in err


# push-web


def test_push_web_command_handles_validation_dry_run_push_and_errors(
    run_workspace: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    snap_path: Path = run_workspace["snapshot_file"]
    env: dict[str, str] = run_workspace["env"]
    valid_payload = {
        "schema_version": 1,
        "generated_at": "2026-12-06T04:00:00+00:00",
        "server_day": "2026-12-06",
        "title": "Sun 6 Dec",
        "is_server_monday": False,
        "next_reset_utc": "2026-12-06T20:00:00+00:00",
        "local_tz": "America/New_York",
        "notes": None,
        "resin_plan": {"budget": {"total_available": 180}, "steps": [], "overworld_tasks": []},
        "meta": None,
        "teams": [],
        "characters": [],
        "materials": [],
        "warnings": [],
    }
    pushed: list[tuple[str | None, dict[str, Any]]] = []
    fail_push = {"fail": False}

    async def fake_push_snapshot(settings: Settings, payload: Any, **_: Any) -> IngestResult:
        pushed.append((settings.web_ingest_url, dict(payload)))
        if fail_push["fail"]:
            raise WebIngestError("HTTP 401: Unauthorized")
        return IngestResult(
            snapshot_id="snap-cli-99", server_day=payload["server_day"], schema_version=1
        )

    monkeypatch.setattr(cli, "push_snapshot", fake_push_snapshot)

    assert cli.main(["push-web"]) == cli.EXIT_FAILED
    assert "error: WEB_INGEST_URL is not set." in capsys.readouterr().err

    env["WEB_INGEST_URL"] = "http://127.0.0.1:8787"
    assert cli.main(["push-web"]) == cli.EXIT_FAILED
    assert "error: WEB_INGEST_TOKEN is not set." in capsys.readouterr().err

    env["WEB_INGEST_TOKEN"] = "cli-ingest-secret"
    assert cli.main(["push-web"]) == cli.EXIT_FAILED
    assert "error: cannot read snapshot file" in capsys.readouterr().err

    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text('{"schema_version": 99}', encoding="utf-8")
    assert cli.main(["push-web"]) == cli.EXIT_FAILED
    assert "error: snapshot schema_version must be 1" in capsys.readouterr().err

    snap_path.write_text(json.dumps(valid_payload), encoding="utf-8")
    assert cli.main(["push-web", "--dry-run"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert f"Web ingest: {snap_path} -> http://127.0.0.1:8787/api/ingest" in out
    assert "dry run, not pushed" in out
    assert "Dry run: nothing was pushed." in out
    assert pushed == []

    assert cli.main(["push-web"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert (
        f"Web ingest: pushed {snap_path} -> http://127.0.0.1:8787/api/ingest "
        "(snapshot snap-cli-99, 2026-12-06)."
    ) in out
    assert len(pushed) == 1

    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    rel_snap = cwd_dir / "custom.json"
    rel_snap.write_text(json.dumps(valid_payload), encoding="utf-8")
    monkeypatch.chdir(cwd_dir)
    assert cli.main(["push-web", "--snapshot-file", "custom.json"]) == cli.EXIT_OK
    assert f"Web ingest: pushed {rel_snap}" in capsys.readouterr().out
    assert len(pushed) == 2

    fail_push["fail"] = True
    assert cli.main(["push-web", "--file", str(snap_path)]) == cli.EXIT_FAILED
    assert "error: HTTP 401: Unauthorized" in capsys.readouterr().err

    broken_path = cwd_dir / "broken.json"
    broken_path.write_text("{not-json", encoding="utf-8")
    assert cli.main(["push-web", "--file", "broken.json"]) == cli.EXIT_FAILED
    assert "error: invalid JSON in snapshot file" in capsys.readouterr().err
