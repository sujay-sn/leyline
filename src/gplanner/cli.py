"""Command line entry point: ``gplanner <command>``."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from gplanner import collect_state, exploration_cache
from gplanner import collection as collection_format
from gplanner.ambr import client as ambr_client
from gplanner.ambr.client import AmbrApi, AmbrError, AmbrResult, load_ambr
from gplanner.clock import Clock, day_title
from gplanner.collection import Collection, OwnedMaterial, notes_as_of
from gplanner.config import ConfigError, Settings, project_root, save_env_values
from gplanner.guides import GuidesData, GuidesError, default_guides_path, load_guides
from gplanner.hoyolab import cost_cache, talent_cache
from gplanner.hoyolab import map as hoyomap
from gplanner.hoyolab.client import HoyolabAuthError, HoyolabClient, HoyolabError
from gplanner.hoyolab.map import MapApi, MapError, MapResult, load_map
from gplanner.meta import client as meta_client
from gplanner.meta.client import MetaError, MetaResult, load_meta_from_settings
from gplanner.meta.schema import MetaData, validate_meta_semantics
from gplanner.models import (
    AmbrData,
    BatchCostResult,
    BatchMaterialSource,
    BuildTarget,
    CharacterSnapshot,
    CostRequest,
    DailyNotes,
    ExplorationStats,
    Material,
    MaterialCost,
    RosterResult,
)
from gplanner.notion import mirror as notion_mirror
from gplanner.notion.client import NotionError, make_client
from gplanner.notion.schema import check_workspace, init_workspace
from gplanner.planner import classify
from gplanner.planner.daily import (
    CHECKLIST_HEADING,
    OVERWORLD_HEADING,
    RESIN_PLAN_HEADING,
    DailyPage,
    build_daily,
)
from gplanner.planner.exploration import ExplorationChanges, exploration_changes
from gplanner.planner.inputs import (
    build_targets,
    farm_characters,
    farm_materials,
    farm_needs,
    farm_teams,
    overrides_from_settings,
    satisfied_teams_from_settings,
)
from gplanner.planner.needs import cost_request
from gplanner.planner.recommend import RecommendationPlan, with_member_keys
from gplanner.planner.recommend import recommend as build_recommendations
from gplanner.planner.snapshot import build_snapshot
from gplanner.web import (
    SettingsResult,
    WebIngestError,
    fetch_settings,
    fetch_ticks,
    load_snapshot_file,
    push_snapshot,
    resolve_ingest_url,
)
from gplanner.web import guides as web_guides
from gplanner.web import settings as web_settings
from gplanner.web.account import push_account_data
from gplanner.web.lock import fetch_locked_teams
from gplanner.web.queue import claim_plan_run, finish_plan_run, refresh_requested
from gplanner.web.relay import CalculatorRelay, fetch_account_data, relay_costs

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

_COLUMNS = ("Name", "Element", "Weapon type", "Rarity", "Lv", "Asc", "C", "N/S/B", "Weapon")


def _row(c: CharacterSnapshot) -> tuple[str, ...]:
    talents = f"{c.talents.normal}/{c.talents.skill}/{c.talents.burst}" if c.talents else "-"
    return (
        c.name,
        c.element,
        c.weapon_type,
        str(c.rarity),
        str(c.level),
        f"{c.ascension}?" if c.ascension_ambiguous else str(c.ascension),
        str(c.constellation),
        talents,
        c.weapon.label,
    )


def format_roster(result: RosterResult) -> str:
    """The roster as a plain-text table, five-stars and high levels first."""
    ordered = sorted(result.characters, key=lambda c: (-c.rarity, -c.level, c.name))
    rows = [_COLUMNS, *(_row(c) for c in ordered)]
    widths = [max(len(row[i]) for row in rows) for i in range(len(_COLUMNS))]
    lines = [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]
    lines.insert(1, "  ".join("-" * width for width in widths))
    lines.append("")
    lines.append(f"{len(ordered)} characters.")
    if any(c.ascension_ambiguous for c in ordered):
        lines.append(
            "Asc with ?: HoYoLAB doesn't report ascension. At a level cap the character "
            "may already have ascended, so the lower value is shown."
        )
    return "\n".join(lines)


def _report(problems: Sequence[str], label: str) -> None:
    for line in problems:
        print(f"{label}: {line}", file=sys.stderr)


# init-notion


async def _init_notion(settings: Settings, *, check: bool, dry_run: bool) -> list[str]:
    notion = make_client(settings)
    try:
        if check:
            return await check_workspace(notion, settings)
        for line in await init_workspace(notion, settings, save_env_values, dry_run=dry_run):
            print(line)
        if dry_run:
            return []
        # Re-read .env for the IDs just written, then confirm the result.
        return await check_workspace(notion, Settings.load())
    finally:
        await notion.aclose()


def cmd_init_notion(args: argparse.Namespace) -> int:
    try:
        settings = Settings.load()
        problems = asyncio.run(_init_notion(settings, check=args.check, dry_run=args.dry_run))
    except (ConfigError, NotionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED

    if problems:
        _report(problems, "problem")
        print(
            "Fix each property in Notion (rename it back or recreate it with that type), "
            "or run init-notion to add anything missing from Materials.",
            file=sys.stderr,
        )
        return EXIT_FAILED
    if args.dry_run:
        print("Dry run: nothing was written.")
    else:
        print("All five databases match the expected schema.")
    return EXIT_OK


# Material costs


@dataclass
class NeedsRun:
    calculator_line: str = ""
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Also shown on the day's plan.
    plan_warnings: list[str] = field(default_factory=list)


# Prices the build targets: costs by character key, the keys that failed, material
# sources, and owned amounts by item (None when unknown).
Pricer = Callable[
    [Settings, Sequence[BuildTarget], NeedsRun],
    Awaitable[
        tuple[
            dict[str, tuple[MaterialCost, ...]],
            set[str],
            Mapping[int, BatchMaterialSource] | None,
            Mapping[int, int] | None,
        ]
    ],
]


_NO_TARGET_NOTE = (
    "{name}: no target above the current levels, so nothing is needed. "
    "Set targets on their Character page in the app."
)


async def _costs(
    settings: Settings,
    targets: Sequence[BuildTarget],
    run: NeedsRun,
    *,
    hoyolab: Any = None,
) -> tuple[dict[str, tuple[MaterialCost, ...]], set[str]]:
    """Each character's materials, from the cache when their request hasn't changed.

    Returns costs by character key, and the keys whose request failed.
    The HoYoLAB client is only built if the calculator is actually needed.
    """
    cache = cost_cache.CostCache(cost_cache.default_cache_dir())
    costs: dict[str, tuple[MaterialCost, ...]] = {}
    failed: set[str] = set()
    asked = cached = at_target = 0
    for target in targets:
        plan = cost_request(target)
        run.warnings.extend(plan.warnings)
        run.notes.extend(plan.notes)
        request = plan.request
        if request.is_empty:
            at_target += 1
            costs[target.page_id] = ()
            run.notes.append(_NO_TARGET_NOTE.format(name=target.name))
            continue
        hit = cache.get(request)
        if hit is not None:
            cached += 1
            costs[target.page_id] = hit
            continue
        if hoyolab is None:
            hoyolab = HoyolabClient.from_settings(settings)
        try:
            result = await hoyolab.fetch_cost(request)
        except HoyolabAuthError:
            raise
        except HoyolabError as exc:
            run.warnings.append(
                f"{target.name}: calculator failed ({exc}). Their materials are left out of "
                "today's plan."
            )
            failed.add(target.page_id)
            continue
        asked += 1
        cache.put(request, result)
        costs[target.page_id] = result
    run.calculator_line = (
        f"Calculator: {len(targets)} building, {asked} asked, {cached} unchanged since last "
        f"time, {at_target} at target, {len(failed)} failed."
    )
    return costs, failed


async def _resolve_costs(
    settings: Settings, targets: Sequence[BuildTarget], run: NeedsRun
) -> tuple[
    dict[str, tuple[MaterialCost, ...]],
    set[str],
    Mapping[int, BatchMaterialSource] | None,
    Mapping[int, int] | None,
]:
    """Use v3/batch_compute when available for live inventory, falling back to v2/compute."""
    active = []
    costs: dict[str, tuple[MaterialCost, ...]] = {}
    notes: list[str] = []
    warnings: list[str] = []
    at_target = 0
    for target in targets:
        plan = cost_request(target)
        warnings.extend(plan.warnings)
        notes.extend(plan.notes)
        if plan.request.is_empty:
            at_target += 1
            costs[target.page_id] = ()
            notes.append(_NO_TARGET_NOTE.format(name=target.name))
        else:
            active.append((target, plan.request))

    if not active:
        run.warnings.extend(warnings)
        run.notes.extend(notes)
        run.calculator_line = (
            f"Calculator: {len(targets)} building, 0 asked, 0 unchanged since last time, "
            f"{at_target} at target, 0 failed."
        )
        return costs, set(), None, None

    hoyolab = HoyolabClient.from_settings(settings)
    fetch_batch = getattr(hoyolab, "fetch_batch_costs", None)
    if fetch_batch is not None:
        try:
            batch: BatchCostResult = await fetch_batch([req for _, req in active])
        except HoyolabAuthError:
            raise
        except HoyolabError as exc:
            run.warnings.append(
                f"Batch calculator failed ({exc}); falling back to per-character costs without "
                "live inventory."
            )
        else:
            run.warnings.extend(warnings)
            run.notes.extend(notes)
            for target, req in active:
                costs[target.page_id] = batch.per_character.get(req.hoyo_id, ())
            owned_by_item: dict[int, int] | None = None
            if batch.has_user_info:
                owned_by_item = {
                    c.item_id: max(c.quantity - c.lacking, 0)
                    for c in batch.overall
                    if c.lacking is not None
                }
            inv_note = "live inventory synced" if batch.has_user_info else "no live inventory"
            run.calculator_line = (
                f"Calculator: {len(targets)} building, {len(active)} in batch ({inv_note}), "
                f"{at_target} at target."
            )
            return costs, set(), batch.sources, owned_by_item

    fallback_costs, failed = await _costs(settings, targets, run, hoyolab=hoyolab)
    return fallback_costs, failed, None, None


def _map_line(result: MapResult) -> str:
    if result.data is None:
        return "Map: no data."
    return f"Map: version {result.data.version} ({result.source})."


def _ambr_line(result: AmbrResult) -> str:
    if result.data is None:
        return "Ambr: no data."
    return f"Ambr: version {result.data.version} ({result.source})."


def _unclassified_warnings(
    materials: Mapping[int, Material],
    targets: Sequence[BuildTarget],
    costs: Mapping[str, tuple[MaterialCost, ...]],
    map_result: MapResult,
) -> list[str]:
    warnings = []
    for material in materials.values():
        if material.classified:
            continue
        users = [
            t
            for t in targets
            if any(cost.item_id == material.item_id for cost in costs.get(t.page_id, ()))
        ]
        names = ", ".join(t.name for t in users)
        line = (
            f"Unclassified: {material.name} (item {material.item_id}), needed by {names}. "
            "Add it to data/material_overrides.yaml."
        )
        hint = classify.map_hint(map_result.data, [t.hoyo_id for t in users])
        if hint:
            line += f" The map links {names} to: {hint}."
        warnings.append(line)
    return warnings


# Snapshot


def default_snapshot_file() -> Path:
    return project_root() / "out" / "snapshot.json"


def _resolve_snapshot_path(
    settings: Settings, *, snapshot_file: Path | None, no_snapshot: bool
) -> Path | None:
    if no_snapshot:
        return None
    if snapshot_file is not None:
        return snapshot_file.expanduser().resolve()
    if settings.snapshot_file is not None:
        raw = Path(settings.snapshot_file).expanduser()
        return raw if raw.is_absolute() else project_root() / raw
    return default_snapshot_file()


def _write_snapshot(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".snapshot-", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


# push-web


async def _push_web(
    settings: Settings,
    *,
    snapshot_path: Path,
    dry_run: bool,
) -> tuple[str, tuple[str, ...]]:
    if settings.web_ingest_url is None:
        raise WebIngestError("WEB_INGEST_URL is not set.")
    resolved_url = resolve_ingest_url(settings.web_ingest_url)
    if not settings.web_ingest_token or not settings.web_ingest_token.strip():
        raise WebIngestError("WEB_INGEST_TOKEN is not set.")
    payload = load_snapshot_file(snapshot_path)
    if dry_run:
        return (
            f"Web ingest: {snapshot_path} -> {resolved_url} "
            f"(server day {payload['server_day']}, dry run, not pushed).",
            (),
        )
    result = await push_snapshot(settings, payload)
    if result.snapshot_id:
        summary = (
            f"Web ingest: pushed {snapshot_path} -> {resolved_url} "
            f"(snapshot {result.snapshot_id}, {result.server_day})."
        )
    else:
        summary = f"Web ingest: pushed {snapshot_path} -> {resolved_url} ({result.server_day})."
    return summary, result.warnings


def cmd_push_web(args: argparse.Namespace) -> int:
    try:
        settings = Settings.load()
        snapshot_path = _resolve_snapshot_path(settings, snapshot_file=args.file, no_snapshot=False)
        assert snapshot_path is not None
        line, warnings = asyncio.run(
            _push_web(settings, snapshot_path=snapshot_path, dry_run=args.dry_run)
        )
    except (ConfigError, WebIngestError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(line)
    if args.dry_run:
        print("Dry run: nothing was pushed.")
    _report(warnings, "warning")
    return EXIT_OK


# refresh-map


async def _refresh_map(*, dry_run: bool) -> tuple[list[str], list[str]]:
    cache_dir = hoyomap.default_cache_dir()
    async with MapApi() as fetch:
        if dry_run:
            version = await hoyomap.current_version(fetch)
            state = "already cached" if (cache_dir / version).is_dir() else "would be fetched"
            return [f"Map: version {version}, {state}."], []
        result = await load_map(fetch, cache_dir)
    lines = [_map_line(result)]
    if result.data is not None:
        lines.append(f"{len(result.data.labels)} map categories.")
    return lines, list(result.warnings)


def cmd_refresh_map(args: argparse.Namespace) -> int:
    try:
        lines, warnings = asyncio.run(_refresh_map(dry_run=args.dry_run))
    except MapError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print("\n".join(lines))
    if args.dry_run:
        print("Dry run: nothing was fetched or cached beyond the version check.")
    _report(warnings, "warning")
    return EXIT_OK


# refresh-ambr


async def _refresh_ambr(*, dry_run: bool) -> tuple[list[str], list[str]]:
    cache_dir = ambr_client.default_cache_dir()
    async with AmbrApi() as fetch:
        if dry_run:
            version = await ambr_client.current_version(fetch)
            state = "already cached" if (cache_dir / version).is_dir() else "would be fetched"
            return [f"Ambr: version {version}, {state}."], []
        result = await load_ambr(fetch, cache_dir)
    lines = [_ambr_line(result)]
    if result.data is not None:
        lines.append(
            f"{len(result.data.avatars)} characters, {len(result.data.weapons)} weapons, "
            f"{len(result.data.domains_by_item)} domain items."
        )
    return lines, list(result.warnings)


def cmd_refresh_ambr(args: argparse.Namespace) -> int:
    try:
        lines, warnings = asyncio.run(_refresh_ambr(dry_run=args.dry_run))
    except AmbrError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print("\n".join(lines))
    if args.dry_run:
        print("Dry run: nothing was fetched or cached beyond the version check.")
    _report(warnings, "warning")
    return EXIT_OK


# sync-meta


def _meta_line(result: MetaResult) -> str:
    if result.data is None:
        return "Meta: no data."
    return (
        f"Meta: version {result.data.version} (game {result.data.game_version}, {result.source})."
    )


async def _load_ambr_for_strict(*, dry_run: bool) -> tuple[AmbrData | None, list[str]]:
    cache_dir = ambr_client.default_cache_dir()
    for folder in ambr_client.cached_versions(cache_dir):
        try:
            return ambr_client._read_cached(folder), []
        except AmbrError:
            continue
    if dry_run:
        return None, [
            "Ambr: no cached Project Amber data available for --dry-run --strict; "
            "skipping AmbrData cross-checks."
        ]
    async with AmbrApi() as fetch:
        ambr_result = await load_ambr(fetch, cache_dir)
    return ambr_result.data, list(ambr_result.warnings)


async def _sync_meta(
    settings: Settings,
    *,
    dry_run: bool,
    file_override: Path | None = None,
    strict: bool = False,
) -> tuple[list[str], list[str], bool]:
    cache_dir = meta_client.default_cache_dir()
    result = await load_meta_from_settings(
        settings, cache_dir, file_override=file_override, dry_run=dry_run
    )
    lines = [_meta_line(result)]
    warnings = list(result.warnings)
    ok = result.data is not None
    if result.data is not None:
        lines.append(
            f"{len(result.data.characters)} characters, {len(result.data.teams)} teams, "
            f"{len(result.data.sources)} sources."
        )
        if dry_run and result.source in ("file", "fetched", "cached"):
            state = (
                "already cached"
                if (cache_dir / result.data.version / "meta.json").is_file()
                else "would be cached"
            )
            lines.append(f"Meta cache: {state}.")
        if strict:
            ambr_data, ambr_warnings = await _load_ambr_for_strict(dry_run=dry_run)
            warnings.extend(ambr_warnings)
            issues = validate_meta_semantics(result.data, ambr_data)
            if issues:
                warnings.extend(issues)
                ok = False
    return lines, warnings, ok


def cmd_sync_meta(args: argparse.Namespace) -> int:
    try:
        settings = Settings.load()
        lines, warnings, ok = asyncio.run(
            _sync_meta(
                settings,
                dry_run=args.dry_run,
                file_override=args.file,
                strict=args.strict,
            )
        )
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print("\n".join(lines))
    if args.dry_run:
        print("Dry run: nothing was cached.")
    _report(warnings, "warning")
    return EXIT_OK if ok else EXIT_FAILED


# run


def default_log_file() -> Path:
    return project_root() / "logs" / "run.log"


class _Tee(io.TextIOBase):
    """Writes to every stream given. A missing console (pythonw) is skipped."""

    def __init__(self, *streams: TextIO | None) -> None:
        self._streams = [s for s in streams if s is not None]

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        for stream in self._streams:
            stream.write(text)
        return len(text)

    def flush(self) -> None:
        for stream in self._streams:
            stream.flush()


@contextlib.contextmanager
def _logging_to(path: Path | None) -> Iterator[None]:
    """Copy stdout and stderr into ``path``, appending. None logs nothing."""
    if path is None:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with (
        path.open("a", encoding="utf-8", errors="replace") as log,
        contextlib.redirect_stdout(_Tee(sys.stdout, log)),
        contextlib.redirect_stderr(_Tee(sys.stderr, log)),
    ):
        yield


@dataclass
class RunResult:
    # Steps that failed or were skipped, worded for the plan's warnings.
    failures: list[str] = field(default_factory=list)
    cookies_expired: bool = False
    page: DailyPage | None = None
    warnings: list[str] = field(default_factory=list)
    snapshot_path: Path | None = None
    snapshot_written: bool = False
    ingest_status: str | None = None
    ingest_snapshot_id: str | None = None


def _section(name: str) -> None:
    print(f"-- {name}")


def _settings_line(result: SettingsResult) -> str:
    data = result.data
    counts = (
        f"{len(data.characters)} characters, {len(data.teams)} teams, "
        f"{len(data.collections)} gathered"
    )
    if result.source == "fetched":
        return f"Settings: from the app ({counts})."
    if result.source == "cached":
        return f"Settings: last saved copy ({counts})."
    return "Settings: none, so auto-pilot decides everything."


def format_plan(result: RunResult, *, dry_run: bool) -> str:
    page = result.page
    lines: list[str] = []
    if page is not None:
        lines.append(f"Server day: {page.title}.")
        heading = ""
        for block in page.blocks:
            if block.kind == "heading_2":
                heading = block.text
                if heading == CHECKLIST_HEADING:
                    lines.append(f"{CHECKLIST_HEADING}:")
                elif heading == RESIN_PLAN_HEADING:
                    steps_count = len(page.resin_plan.steps)
                    step_word = "step" if steps_count == 1 else "steps"
                    lines.append(
                        f"{RESIN_PLAN_HEADING}: {steps_count} {step_word} "
                        f"({page.resin_plan.allocated_resin}/"
                        f"{page.resin_plan.budget.total_available} resin)."
                    )
                elif heading == OVERWORLD_HEADING:
                    tasks_count = len(page.resin_plan.overworld_tasks)
                    task_word = "task" if tasks_count == 1 else "tasks"
                    lines.append(f"{OVERWORLD_HEADING}: {tasks_count} {task_word}.")
            elif block.kind == "to_do" and heading in (
                CHECKLIST_HEADING,
                RESIN_PLAN_HEADING,
                OVERWORLD_HEADING,
            ):
                lines.append(f"  {block.text}")
    if result.snapshot_path is not None:
        if dry_run:
            lines.append(f"Snapshot: {result.snapshot_path} (dry run, not written).")
        else:
            lines.append(f"Snapshot: {result.snapshot_path}.")
    if result.ingest_status == "dry_run":
        lines.append("Web ingest: dry run, not pushed.")
    elif result.ingest_status == "pushed":
        if result.ingest_snapshot_id:
            lines.append(f"Web ingest: pushed (snapshot {result.ingest_snapshot_id}).")
        else:
            lines.append("Web ingest: pushed.")
    return "\n".join(lines)


async def _publish(
    settings: Settings,
    result: RunResult,
    payload: Mapping[str, Any],
    *,
    dry_run: bool,
    no_ingest: bool,
) -> None:
    """Write snapshot.json and push it to the web app."""
    if dry_run:
        if settings.web_ingest_url is not None and not no_ingest:
            result.ingest_status = "dry_run"
        return
    assert result.snapshot_path is not None
    _write_snapshot(result.snapshot_path, payload)
    result.snapshot_written = True
    if settings.web_ingest_url is None:
        return
    if no_ingest:
        result.ingest_status = "skipped"
    elif not settings.web_ingest_token or not settings.web_ingest_token.strip():
        result.warnings.append("Web ingest skipped: WEB_INGEST_TOKEN is not set.")
        result.ingest_status = "failed"
    else:
        try:
            ingest = await push_snapshot(settings, payload)
        except WebIngestError as exc:
            result.warnings.append(f"Web ingest failed: {exc}")
            result.ingest_status = "failed"
        else:
            result.ingest_status = "pushed"
            result.ingest_snapshot_id = ingest.snapshot_id
            result.warnings.extend(f"Web ingest: {item}" for item in ingest.warnings)


def _read_guides(settings: Settings) -> tuple[GuidesData | None, str | None]:
    """guides.json from GUIDES_FILE, or the workflow's output folder if it's there.

    A missing default file is normal (the workflow hasn't run yet) and says
    nothing. A file that was named, or one that's there but broken, is a warning:
    the Explore page then falls back to plain titles.
    """
    path = Path(settings.guides_file) if settings.guides_file else default_guides_path()
    if settings.guides_file is None and not path.is_file():
        return None, None
    try:
        return load_guides(path), None
    except GuidesError as exc:
        return None, f"Guides not read: {exc}"


async def _load_guides(
    settings: Settings, *, dry_run: bool, cache_dir: Path | None = None
) -> tuple[GuidesData | None, str | None]:
    """guides.json from GUIDES_URL (the app) when it's set, else from the file."""
    if settings.guides_url is not None:
        return await web_guides.fetch_guides(
            settings, cache_dir or web_guides.default_cache_dir(), save=not dry_run
        )
    return _read_guides(settings)


async def _run(
    settings: Settings,
    *,
    dry_run: bool,
    snapshot_path: Path | None = None,
    no_ingest: bool = False,
    no_notion: bool = False,
    collection: Collection | None = None,
    pricer: Pricer | None = None,
) -> RunResult:
    """Plan the day in memory and publish it (DESIGN.md sections 8 and 11).

    Roster from HoYoLAB, then your app settings, auto-pilot, material costs and the
    resin plan. Nothing is read from Notion for planning. A failed step is reported
    and the run goes on, so a plan still comes out with a warning saying what's
    missing. Expired cookies skip everything that needs HoYoLAB. When Notion is set
    up, the plan is then copied there; a Notion failure is only a warning.

    With a ``collection`` (``gplanner plan``) nothing is read from HoYoLAB: the
    roster, notes and exploration come from it, and ``pricer`` prices the targets.
    """
    # Bad data files stop the run before any request.
    data_dir = classify.default_data_dir()
    artifact_domains = classify.load_artifact_domains(data_dir / "artifact_domains.yaml")
    schedule = classify.load_domain_schedule(data_dir / "domain_schedule.yaml")
    overrides = classify.load_overrides(data_dir / "material_overrides.yaml")
    clock = Clock(settings)
    now = clock.now_utc()

    result = RunResult(snapshot_path=snapshot_path)
    plan_warnings: list[str] = []
    reported: set[str] = set()

    def warn(items: Sequence[str], *, on_plan: bool = False) -> None:
        """Print each warning once; ``on_plan`` also shows it on the day's plan."""
        for item in items:
            if item not in reported:
                reported.add(item)
                print(f"warning: {item}", file=sys.stderr)
            if on_plan and item not in plan_warnings:
                plan_warnings.append(item)

    # Map
    _section("map")
    map_result: MapResult | None = None
    try:
        async with MapApi() as fetch:
            map_result = await load_map(fetch, hoyomap.default_cache_dir())
    except MapError as exc:
        print(f"Failed: Map: {exc}")
        warn([f"Map: {exc}"], on_plan=True)
    else:
        print(_map_line(map_result))
        if map_result.data is not None:
            print(f"{len(map_result.data.labels)} map categories.")
        warn(map_result.warnings, on_plan=map_result.source not in ("fetched", "cached"))

    # Roster
    _section("roster")
    roster: RosterResult | None = None
    hoyolab: HoyolabClient | None = None
    if collection is not None:
        roster = collection.roster
        result.cookies_expired = collection.cookies_expired
        result.failures.extend(f"Collection: {item}" for item in collection.failures)
        print(
            f"Account data: collected {collection.collected_at} "
            f"(server day {collection.server_day})."
        )
        collected_day = datetime.date.fromisoformat(collection.server_day)
        if collected_day != clock.server_day(now):
            warn(
                [
                    f"Account data is from {day_title(collected_day)}: the PC hasn't collected "
                    "since the reset, so resin, commissions and shortages are estimated."
                ],
                on_plan=True,
            )
        if roster is None:
            print("Skipped: the collection has no roster.")
        else:
            print(f"Roster: {len(roster.characters)} characters (collected).")
    else:
        try:
            hoyolab = HoyolabClient.from_settings(settings)
            roster = await hoyolab.fetch_roster()
        except HoyolabAuthError as exc:
            result.cookies_expired = True
            result.failures.append(f"Roster and needs not planned: {exc}")
            print(f"Skipped: {exc}")
        except (ConfigError, HoyolabError) as exc:
            result.failures.append(f"Roster not read: {exc}")
            print(f"Failed: {exc}")
        else:
            print(f"Roster: {len(roster.characters)} characters.")
            for item in roster.notes:
                print(f"note: {item}")
            warn(roster.warnings)

    ambr_data: AmbrData | None = None
    try:
        async with AmbrApi() as fetch:
            ambr_result = await load_ambr(fetch, ambr_client.default_cache_dir())
    except AmbrError as exc:
        print(f"Ambr: {exc}")
        warn([f"Ambr: {exc}"], on_plan=True)
    else:
        ambr_data = ambr_result.data
        print(_ambr_line(ambr_result))
        warn(ambr_result.warnings, on_plan=True)

    # Settings
    _section("settings")
    app = await fetch_settings(settings, web_settings.default_cache_dir())
    print(_settings_line(app))
    for item in app.notes:
        print(f"note: {item}")
    warn(app.warnings, on_plan=True)
    locked_teams, lock_warnings = await fetch_locked_teams(settings)
    if locked_teams:
        print(f"Last plan was building: {', '.join(t.name for t in locked_teams)}.")
    warn(lock_warnings, on_plan=True)

    # Recommend
    _section("recommend")
    meta_data: MetaData | None = None
    rec_plan: RecommendationPlan | None = None
    characters: Sequence[CharacterSnapshot] = roster.characters if roster is not None else ()
    try:
        meta_result = await load_meta_from_settings(
            settings, meta_client.default_cache_dir(), dry_run=dry_run
        )
    except MetaError as exc:
        meta_result = MetaResult(None, None, (f"Meta: {exc}",))
    meta_data = meta_result.data
    print(_meta_line(meta_result))
    if meta_data is not None:
        meta_data, merged = with_member_keys(meta_data)
        for item in merged:
            print(f"note: {item}")
    if meta_data is None:
        configured = (
            settings.meta_file is not None
            or settings.meta_url is not None
            or (project_root() / meta_client.DEFAULT_LOCAL_META_REL).is_file()
        )
        if configured:
            detail = "; ".join(meta_result.warnings) or "no meta data available"
            result.failures.append(f"Recommendations not made: {detail}")
            print(f"Failed: {detail}")
        else:
            print("Skipped: no meta data configured. Only characters you set by hand are built.")
    elif roster is None:
        print("Skipped: roster unavailable.")
    else:
        manual, forced_active, forced_benched = overrides_from_settings(app.data)
        rec_plan = build_recommendations(
            characters,
            meta_data,
            ambr_data=ambr_data,
            manual_overrides=manual,
            forced_active_team_keys=forced_active,
            forced_inactive_team_keys=forced_benched,
            satisfied_team_keys=satisfied_teams_from_settings(app.data),
            locked_teams=locked_teams,
        )
        active = [team.name for team in rec_plan.teams if team.active]
        active_text = ", ".join(active) if active else "none"
        if rec_plan.expanded_to_three:
            active_text += " (expanded to 3)"
        print(f"Active teams: {active_text}.")
        for item in rec_plan.notes:
            print(f"note: {item}")
        warn(rec_plan.warnings)
    if meta_data is not None:
        warn(meta_result.warnings, on_plan=True)

    # Needs
    _section("needs")
    targets, target_warnings = build_targets(characters, rec_plan, app.data)
    warn(target_warnings, on_plan=True)
    costs: dict[str, tuple[MaterialCost, ...]] = {}
    failed_costs: set[str] = set()
    materials: dict[int, Material] = {}
    if result.cookies_expired:
        print("Skipped: the cookies were rejected.")
    else:
        needs_run = NeedsRun()
        try:
            costs, failed_costs, batch_sources, owned_by_item = await (pricer or _resolve_costs)(
                settings, targets, needs_run
            )
        except HoyolabAuthError as exc:
            result.cookies_expired = True
            result.failures.append(f"Needs not planned: {exc}")
            print(f"Skipped: {exc}")
        except (ConfigError, HoyolabError, WebIngestError) as exc:
            result.failures.append(f"Needs not planned: {exc}")
            print(f"Failed: {exc}")
        else:
            all_costs = [cost for page_costs in costs.values() for cost in page_costs]
            materials = classify.classify_all(
                all_costs,
                schedule,
                map_result.data if map_result is not None else None,
                overrides,
                batch_sources=batch_sources,
                ambr_data=ambr_data,
                owned_by_item=owned_by_item,
            )
            if map_result is not None:
                needs_run.warnings.extend(
                    _unclassified_warnings(materials, targets, costs, map_result)
                )
            print(needs_run.calculator_line)
            for item in needs_run.notes:
                print(f"note: {item}")
            warn(needs_run.warnings)
            warn(needs_run.plan_warnings, on_plan=True)

    needs = farm_needs(targets, costs)
    farm_mats, material_warnings = farm_materials(
        materials.values(), needs, app.data, clock, respawn_hours=settings.specialty_respawn_hours
    )
    warn(material_warnings)
    short = sum(1 for m in farm_mats if m.short_by)
    print(f"Materials: {len(farm_mats)} needed, {short} short.")
    farm_chars = farm_characters(characters, rec_plan, targets, ambr_data=ambr_data)
    teams = farm_teams(rec_plan)

    # Plan
    _section("plan")
    page_warnings = [*result.failures, *plan_warnings]
    daily_notes: DailyNotes | None = None
    # When HoYoLAB gave these numbers: runs ticked in the app after it come off the counter.
    notes_read_at: datetime.datetime | None = None
    if collection is not None and collection.notes is not None:
        collected_at = datetime.datetime.fromisoformat(collection.collected_at)
        notes_read_at = collected_at
        collected_day = datetime.date.fromisoformat(collection.server_day)
        today = clock.server_day(now)
        daily_notes = notes_as_of(
            collection.notes,
            int((clock.now_utc(now) - collected_at).total_seconds()),
            new_day=today != collected_day,
            new_week=today.isocalendar()[:2] != collected_day.isocalendar()[:2],
        )
    if hoyolab is not None and not result.cookies_expired:
        try:
            daily_notes = await hoyolab.fetch_notes()
            notes_read_at = clock.now_utc(now)
        except HoyolabAuthError as exc:
            result.cookies_expired = True
            page_warnings.append(str(exc))
        except HoyolabError as exc:
            page_warnings.append(str(exc))

    # Exploration. Only a warning when it fails: nothing else in the plan needs it.
    exploration: ExplorationStats | None = None
    explored_changes: ExplorationChanges | None = None
    if collection is not None:
        exploration = collection.exploration
    if hoyolab is not None and not result.cookies_expired:
        try:
            exploration = await hoyolab.fetch_exploration()
        except HoyolabAuthError as exc:
            result.cookies_expired = True
            page_warnings.append(str(exc))
        except HoyolabError as exc:
            page_warnings.append(f"Exploration not read: {exc}")
    guides_data, guides_warning = await _load_guides(settings, dry_run=dry_run)
    if guides_warning:
        page_warnings.append(guides_warning)
    if exploration is not None:
        last = exploration_cache.read_last(exploration_cache.default_cache_dir())
        explored_changes = exploration_changes(
            last.stats if last is not None else None,
            exploration,
            previous_at_utc=last.as_of_utc if last is not None else None,
        )

    page = build_daily(
        clock,
        now,
        notes=daily_notes,
        materials=farm_mats,
        characters=farm_chars,
        needs=needs,
        teams=teams,
        artifact_domains=artifact_domains,
        ambr_data=ambr_data,
        warnings=page_warnings,
        map_block_id=settings.notion_map_block_id,
        resin_mode=app.data.resin_mode,
    )
    result.page = page
    result.warnings = list(page.warnings)

    if snapshot_path is not None:
        payload = build_snapshot(
            clock,
            now,
            local_tz=settings.local_tz,
            notes=daily_notes,
            page=page,
            resin_plan=page.resin_plan,
            characters=farm_chars,
            materials=farm_mats,
            teams=teams,
            roster=characters,
            recommendations=rec_plan,
            meta=meta_data,
            warnings=result.warnings,
            needs=needs,
            respawn_hours=settings.specialty_respawn_hours,
            exploration=exploration,
            exploration_changes=explored_changes,
            guides=guides_data,
            notes_read_at=notes_read_at,
        )
        await _publish(settings, result, payload, dry_run=dry_run, no_ingest=no_ingest)
    if exploration is not None and not dry_run:
        # The next run compares against this one.
        try:
            exploration_cache.write_last(
                exploration_cache.default_cache_dir(),
                exploration,
                clock.now_utc(now).isoformat(timespec="seconds"),
            )
        except OSError as exc:
            warn([f"Exploration history not saved: {exc}"])

    print(format_plan(result, dry_run=dry_run))
    warn(result.warnings)

    # Notion copy. It runs last, so a Notion problem can't touch the plan or the snapshot.
    enabled, why_not = notion_mirror.configured(settings)
    if no_notion or not (enabled or why_not):
        return result
    _section("notion")
    if not enabled:
        print(why_not)
        warn([why_not or ""])
        return result
    done_ticks, tick_warnings = await fetch_ticks(settings, page.server_day.isoformat())
    warn(tick_warnings)
    try:
        copy = await notion_mirror.mirror(
            settings,
            notion_mirror.MirrorInputs(
                roster=characters,
                plan=rec_plan,
                targets=targets,
                app=app.data,
                materials=materials,
                costs=costs,
                failed=failed_costs,
                page=page,
                done_ticks=done_ticks,
                meta=meta_data,
                ambr_data=ambr_data,
                artifact_domains=artifact_domains,
            ),
            clock=clock,
            now=now,
            dry_run=dry_run,
        )
    except (ConfigError, NotionError) as exc:
        print(f"Failed: {exc}")
        warn([f"Notion copy not updated: {exc}"])
    else:
        print("\n".join(copy.lines))
        warn(copy.warnings)
    return result


def cmd_run(args: argparse.Namespace) -> int:
    log_file = None if args.no_log else (args.log_file or default_log_file())
    with _logging_to(log_file):
        try:
            settings = Settings.load()
            snapshot_path = _resolve_snapshot_path(
                settings, snapshot_file=args.snapshot_file, no_snapshot=args.no_snapshot
            )
            clock = Clock(settings)
            now = clock.now_utc()
            mode = ", dry run" if args.dry_run else ""
            print(
                f"== run at {clock.to_local(now).isoformat(timespec='minutes')} "
                f"({now.isoformat(timespec='minutes')}), "
                f"server day {day_title(clock.server_day(now))}{mode}"
            )
            result = asyncio.run(
                _run(
                    settings,
                    dry_run=args.dry_run,
                    snapshot_path=snapshot_path,
                    no_ingest=args.no_ingest,
                    no_notion=args.no_notion,
                )
            )
        except (ConfigError, classify.DataFileError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            print("== run failed: no plan was made.")
            return EXIT_FAILED

        if args.dry_run:
            print("Dry run: no snapshot was written or pushed.")
        if result.failures or result.cookies_expired:
            print(f"== run finished with problems: {len(result.failures)} failed or skipped.")
            return EXIT_FAILED
        print("== run finished.")
        return EXIT_OK


# collect


def default_collection_file() -> Path:
    return project_root() / "out" / "collection.json"


def default_collect_log_file() -> Path:
    return project_root() / "logs" / "collect.log"


async def _current_targets(
    settings: Settings, characters: Sequence[CharacterSnapshot], *, dry_run: bool
) -> tuple[list[BuildTarget], list[str]]:
    """The build targets ``run`` would plan with now: app settings, meta and auto-pilot."""
    warnings: list[str] = []
    app = await fetch_settings(settings, web_settings.default_cache_dir())
    warnings.extend(app.warnings)
    try:
        meta_result = await load_meta_from_settings(
            settings, meta_client.default_cache_dir(), dry_run=dry_run
        )
    except MetaError as exc:
        meta_result = MetaResult(None, None, (f"Meta: {exc}",))
    ambr_data: AmbrData | None = None
    try:
        async with AmbrApi() as fetch:
            ambr_data = (await load_ambr(fetch, ambr_client.default_cache_dir())).data
    except AmbrError as exc:
        warnings.append(f"Ambr: {exc}")
    plan: RecommendationPlan | None = None
    if meta_result.data is not None:
        locked_teams, lock_warnings = await fetch_locked_teams(settings)
        warnings.extend(lock_warnings)
        manual, forced_active, forced_benched = overrides_from_settings(app.data)
        plan = build_recommendations(
            characters,
            with_member_keys(meta_result.data)[0],
            ambr_data=ambr_data,
            manual_overrides=manual,
            forced_active_team_keys=forced_active,
            forced_inactive_team_keys=forced_benched,
            satisfied_team_keys=satisfied_teams_from_settings(app.data),
            locked_teams=locked_teams,
        )
    else:
        warnings.extend(meta_result.warnings)
    targets, target_warnings = build_targets(characters, plan, app.data)
    warnings.extend(target_warnings)
    return targets, warnings


async def _inventory(
    settings: Settings,
    hoyolab: Any,
    characters: Sequence[CharacterSnapshot],
    *,
    dry_run: bool,
) -> tuple[tuple[OwnedMaterial, ...] | None, tuple[CostRequest, ...], list[str]]:
    """What you have toward the current build targets, as ``run`` reads it.

    Read against the targets only: asked against bigger ones, the calculator
    spends more lower tiers on crafting and reports less in hand (DESIGN.md, M11b
    phase 3 plan). Returns the materials (None when HoYoLAB didn't link the
    answer to the account), the requests they're for, and what went wrong.
    """
    targets, warnings = await _current_targets(settings, characters, dry_run=dry_run)
    for item in warnings:
        print(f"warning: {item}", file=sys.stderr)
    requests = tuple(
        request for target in targets if not (request := cost_request(target).request).is_empty
    )
    print(f"Targets: {len(targets)} building, {len(requests)} with something to raise.")
    if not requests:
        return (), (), []
    batch = await hoyolab.fetch_batch_costs(requests)
    if not batch.has_user_info:
        problem = (
            "Inventory not read: HoYoLAB didn't link the calculator to the account, "
            "so shortages count nothing as owned."
        )
        return None, requests, [problem]
    owned = tuple(
        OwnedMaterial(cost.item_id, max(cost.quantity - cost.lacking, 0))
        for cost in sorted(batch.overall, key=lambda cost: cost.item_id)
        if cost.lacking is not None
    )
    print(f"Inventory: {len(owned)} materials.")
    return owned, requests, []


async def _gather(
    settings: Settings,
    *,
    clock: Clock,
    now: Any,
    dry_run: bool = False,
    hoyolab: Any = None,
) -> Collection:
    """Everything the planner needs that takes the cookies, as one collection.

    A part that fails is left out and named in ``failures``; expired cookies stop
    the rest, since every later call would fail the same way.
    """
    failures: list[str] = []
    expired = False
    if hoyolab is None:
        hoyolab = HoyolabClient.from_settings(settings)

    def failed(what: str, exc: HoyolabError) -> None:
        nonlocal expired
        if isinstance(exc, HoyolabAuthError):
            expired = True
        failures.append(f"{what}: {exc}")
        print(f"Failed: {what}: {exc}")

    _section("roster")
    roster: RosterResult | None = None
    try:
        roster = await hoyolab.fetch_roster()
    except HoyolabError as exc:
        failed("Roster not read", exc)
    else:
        print(f"Roster: {len(roster.characters)} characters.")
        for item in roster.notes:
            print(f"note: {item}")
        for item in roster.warnings:
            print(f"warning: {item}", file=sys.stderr)

    notes: DailyNotes | None = None
    exploration: ExplorationStats | None = None
    if not expired:
        _section("notes")
        try:
            notes = await hoyolab.fetch_notes()
        except HoyolabError as exc:
            failed("Real-Time Notes not read", exc)
        else:
            print(f"Notes: resin {notes.current_resin}/{notes.max_resin}.")
    if not expired:
        _section("exploration")
        try:
            exploration = await hoyolab.fetch_exploration()
        except HoyolabError as exc:
            failed("Exploration not read", exc)
        else:
            print(f"Exploration: {len(exploration.regions)} regions.")

    owned: tuple[OwnedMaterial, ...] | None = None
    inventory_for: tuple[CostRequest, ...] = ()
    if roster is not None and not expired:
        _section("inventory")
        try:
            owned, inventory_for, problems = await _inventory(
                settings, hoyolab, roster.characters, dry_run=dry_run
            )
        except HoyolabError as exc:
            failed("Inventory not read", exc)
        else:
            for item in problems:
                print(f"warning: {item}", file=sys.stderr)
            failures.extend(problems)

    return Collection(
        collected_at=clock.now_utc(now).isoformat(timespec="seconds"),
        server_day=clock.server_day(now).isoformat(),
        roster=roster,
        notes=notes,
        exploration=exploration,
        owned=owned,
        inventory_for=inventory_for,
        failures=tuple(failures),
        cookies_expired=expired,
    )


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".collection-", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _env_changed_at() -> datetime.datetime | None:
    """When ``.env`` was last saved: its modified time only, never its contents."""
    try:
        stamp = (project_root() / ".env").stat().st_mtime
    except OSError:
        return None
    return datetime.datetime.fromtimestamp(stamp, tz=datetime.UTC)


def _push_saved(settings: Settings, path: Path, state_file: Path) -> int:
    """Push the collection already read today, without asking HoYoLAB again."""
    state = collect_state.load(state_file)
    try:
        saved = collection_format.loads(path.read_text(encoding="utf-8"))
    except (OSError, collection_format.CollectionError) as exc:
        print(f"warning: the saved collection can't be read ({exc}); collecting again later.")
        state.unpushed = False
        collect_state.save(state_file, state)
        return EXIT_FAILED
    try:
        pushed = asyncio.run(push_account_data(settings, collection_format.dumps(saved)))
    except WebIngestError as exc:
        print(f"warning: Account data not pushed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    state.unpushed = False
    collect_state.save(state_file, state)
    print(f"Account data: pushed the saved collection ({pushed.id}).")
    print("== collect finished.")
    return EXIT_OK


def cmd_collect(args: argparse.Namespace) -> int:
    state_file = collect_state.default_state_file()
    path = (args.file or default_collection_file()).expanduser().resolve()
    action, why = "collect", ""
    if args.auto:
        try:
            settings = Settings.load()
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_FAILED
        clock = Clock(settings)
        now = clock.now_utc()

        def asked() -> str | None:
            try:
                return asyncio.run(refresh_requested(settings))
            except WebIngestError as exc:
                print(f"warning: {exc}", file=sys.stderr)
                return None

        decided, why = collect_state.decide(
            collect_state.load(state_file),
            now=now,
            today=clock.server_day(now),
            env_changed_at=_env_changed_at(),
            refresh_asked=asked,
        )
        if decided is None:
            return EXIT_OK  # Nothing to do; the scheduler calls again in a few minutes.
        action = decided
    log_file = None if args.no_log else (args.log_file or default_collect_log_file())
    with _logging_to(log_file):
        if args.auto:
            print(f"== collect --auto: {why}")
        if action == "push":
            return _push_saved(settings, path, state_file)
        try:
            settings = Settings.load()
            clock = Clock(settings)
            now = clock.now_utc()
            mode = ", dry run" if args.dry_run else ""
            print(
                f"== collect at {clock.to_local(now).isoformat(timespec='minutes')} "
                f"({now.isoformat(timespec='minutes')}), "
                f"server day {day_title(clock.server_day(now))}{mode}"
            )
            collected = asyncio.run(_gather(settings, clock=clock, now=now, dry_run=args.dry_run))
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            print("== collect failed: nothing was collected.")
            if not args.dry_run:
                # Counts as a failure, so --auto backs off instead of logging this every 5 minutes.
                state = collect_state.load(state_file)
                state.failures += 1
                state.last_attempt_at = datetime.datetime.now(datetime.UTC).isoformat(
                    timespec="seconds"
                )
                collect_state.save(state_file, state)
            return EXIT_FAILED

        body = collection_format.dumps(collected)
        size = f"{len(body.encode()) / 1024:.0f} KB"
        pushed_ok = True
        if args.dry_run:
            print(f"Collection: {path} ({size}, dry run, not written or pushed).")
        else:
            _write_text(path, body + "\n")
            print(f"Collection: {path} ({size}).")
            if settings.web_ingest_url is None:
                print("Account data: WEB_INGEST_URL isn't set, so nothing was pushed.")
            elif args.no_push:
                print("Account data: not pushed (--no-push).")
            else:
                try:
                    pushed = asyncio.run(push_account_data(settings, body))
                except WebIngestError as exc:
                    pushed_ok = False
                    print(f"warning: Account data not pushed: {exc}", file=sys.stderr)
                else:
                    print(f"Account data: pushed ({pushed.id}).")
            # Every read of HoYoLAB is recorded, so --auto keeps to its limits.
            collect_state.save(
                state_file,
                collect_state.record_attempt(
                    collect_state.load(state_file),
                    now=now,
                    today=clock.server_day(now),
                    server_day=collected.server_day,
                    collected_at=collected.collected_at,
                    read_account=collected.roster is not None,
                    cookies_expired=collected.cookies_expired,
                    pushed=pushed_ok,
                ),
            )

        # The Notion copy is made here on the PC, so the VM never holds a Notion token.
        enabled, why_not = notion_mirror.configured(settings)
        if not args.no_notion and (enabled or why_not) and collected.roster is not None:
            print("-- plan for the Notion copy")
            try:
                asyncio.run(
                    _run(
                        settings,
                        dry_run=args.dry_run,
                        no_ingest=True,
                        collection=collected,
                        pricer=_relay_pricer(collected),
                    )
                )
            except (ConfigError, classify.DataFileError, WebIngestError) as exc:
                print(f"warning: Notion copy not updated: {exc}", file=sys.stderr)

        if collected.failures or not pushed_ok:
            count = len(collected.failures) + (0 if pushed_ok else 1)
            print(f"== collect finished with problems: {count} failed or skipped.")
            return EXIT_FAILED
        print("== collect finished.")
        return EXIT_OK


# plan


def _relay_pricer(collection: Collection, cache_dir: Path | None = None) -> Pricer:
    """Prices targets through the app's calculator relay; owned amounts come from
    the collection. A target that changed since the collection was read gets
    estimated shortages, and the plan says so."""

    async def price(
        settings: Settings, targets: Sequence[BuildTarget], run: NeedsRun
    ) -> tuple[
        dict[str, tuple[MaterialCost, ...]],
        set[str],
        Mapping[int, BatchMaterialSource] | None,
        Mapping[int, int] | None,
    ]:
        costs: dict[str, tuple[MaterialCost, ...]] = {}
        active: list[tuple[BuildTarget, CostRequest]] = []
        at_target = 0
        for target in targets:
            plan = cost_request(target)
            run.warnings.extend(plan.warnings)
            run.notes.extend(plan.notes)
            if plan.request.is_empty:
                at_target += 1
                costs[target.page_id] = ()
                run.notes.append(_NO_TARGET_NOTE.format(name=target.name))
            else:
                active.append((target, plan.request))
        owned = collection.owned_by_item()
        if not active:
            run.calculator_line = (
                f"Calculator: {len(targets)} building, 0 priced, {at_target} at target."
            )
            return costs, set(), None, owned
        cache = talent_cache.TalentGroupCache(cache_dir or talent_cache.default_cache_dir())
        batch, warnings = await relay_costs(
            CalculatorRelay(settings), [request for _, request in active], cache
        )
        run.warnings.extend(warnings)
        for target, request in active:
            costs[target.page_id] = batch.per_character.get(request.hoyo_id, ())
        read_for = set(collection.inventory_for)
        changed = [target.name for target, request in active if request not in read_for]
        if changed and owned is not None:
            run.plan_warnings.append(
                f"Shortages for {', '.join(changed)} are estimated: "
                f"{'their targets' if len(changed) > 1 else 'the target'} changed since the PC "
                "last read your inventory. Refresh from HoYoLAB for exact numbers."
            )
        inventory = "inventory from the collection" if owned is not None else "no inventory"
        run.calculator_line = (
            f"Calculator: {len(targets)} building, {len(active)} priced through the app "
            f"({inventory}), {at_target} at target."
        )
        return costs, set(), batch.sources, owned

    return price


async def _plan_once(settings: Settings, snapshot_path: Path | None) -> tuple[bool, str]:
    """One queued run: plan from the latest collection and push. (pushed?, message)"""
    try:
        collected = await fetch_account_data(settings)
        result = await _run(
            settings,
            dry_run=False,
            snapshot_path=snapshot_path,
            no_notion=True,
            collection=collected,
            pricer=_relay_pricer(collected),
        )
    except (ConfigError, classify.DataFileError, WebIngestError) as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - the planner keeps serving after a bad run
        return False, f"{type(exc).__name__}: {exc}"
    if result.ingest_status != "pushed":
        why = next((w for w in reversed(result.warnings) if w.startswith("Web ingest")), "")
        return False, why or f"the plan wasn't pushed ({result.ingest_status})"
    problems = len(result.failures)
    return True, "Plan pushed" + (f" with {problems} problems" if problems else "")


async def _serve(
    settings: Settings,
    *,
    snapshot_path: Path | None,
    poll_seconds: float,
    once: bool = False,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> int:
    """Claim queued runs and plan each one. With ``once``, stop when the queue is empty."""
    handled = 0
    while True:
        try:
            run = await claim_plan_run(settings)
        except WebIngestError as exc:
            print(f"warning: {exc}", file=sys.stderr)
            if once:
                return handled
            await sleep(poll_seconds)
            continue
        if run is None:
            if once:
                return handled
            await sleep(poll_seconds)
            continue
        handled += 1
        print(f"== plan run {run.id} ({run.reason}, asked for {run.requested_at})")
        ok, message = await _plan_once(settings, snapshot_path)
        print(f"== plan run {'done' if ok else 'failed'}: {message}")
        try:
            await finish_plan_run(settings, run.id, ok=ok, message=message)
        except WebIngestError as exc:
            print(f"warning: {exc}", file=sys.stderr)


# Set in the VM's planner container: refuse to start holding cookies or a Notion token.
PLANNER_ONLY_ENV = "GPLANNER_PLANNER_ONLY"


def _planner_held_secrets(settings: Settings) -> list[str]:
    held = {
        "HOYOLAB_LTUID_V2": settings.hoyolab_ltuid_v2,
        "HOYOLAB_LTOKEN_V2": settings.hoyolab_ltoken_v2,
        "HOYOLAB_LTMID_V2": settings.hoyolab_ltmid_v2,
        "GENSHIN_UID": settings.genshin_uid,
        "NOTION_TOKEN": settings.notion_token,
    }
    return [key for key, value in held.items() if value]


def cmd_plan(args: argparse.Namespace) -> int:
    log_file = None if args.no_log else (args.log_file or default_plan_log_file())
    if args.serve:
        with _logging_to(log_file):
            try:
                settings = Settings.load()
                snapshot_path = _resolve_snapshot_path(
                    settings, snapshot_file=args.snapshot_file, no_snapshot=False
                )
            except ConfigError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return EXIT_FAILED
            held = _planner_held_secrets(settings)
            if held and os.environ.get(PLANNER_ONLY_ENV, "").strip() == "1":
                print(
                    f"error: the planner runs without cookies or a Notion token, but "
                    f"{', '.join(held)} {'is' if len(held) == 1 else 'are'} set. "
                    "Remove them from its env file.",
                    file=sys.stderr,
                )
                return EXIT_FAILED
            print(f"== planner serving, checking every {args.poll:g} s")
            try:
                asyncio.run(_serve(settings, snapshot_path=snapshot_path, poll_seconds=args.poll))
            except KeyboardInterrupt:
                print("== planner stopped.")
            return EXIT_OK
    with _logging_to(log_file):
        try:
            settings = Settings.load()
            snapshot_path = _resolve_snapshot_path(
                settings, snapshot_file=args.snapshot_file, no_snapshot=args.no_snapshot
            )
            clock = Clock(settings)
            now = clock.now_utc()
            mode = ", dry run" if args.dry_run else ""
            print(
                f"== plan at {clock.to_local(now).isoformat(timespec='minutes')} "
                f"({now.isoformat(timespec='minutes')}), "
                f"server day {day_title(clock.server_day(now))}{mode}"
            )
            if args.collection is not None:
                collected = collection_format.loads(
                    args.collection.expanduser().read_text(encoding="utf-8")
                )
            else:
                collected = asyncio.run(fetch_account_data(settings))
            result = asyncio.run(
                _run(
                    settings,
                    dry_run=args.dry_run,
                    snapshot_path=snapshot_path,
                    no_ingest=args.no_ingest,
                    no_notion=True,
                    collection=collected,
                    pricer=_relay_pricer(collected),
                )
            )
        except (
            ConfigError,
            classify.DataFileError,
            WebIngestError,
            collection_format.CollectionError,
            OSError,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            print("== plan failed: no plan was made.")
            return EXIT_FAILED

        if args.dry_run:
            print("Dry run: no snapshot was written or pushed.")
        if result.failures or result.cookies_expired:
            print(f"== plan finished with problems: {len(result.failures)} failed or skipped.")
            return EXIT_FAILED
        print("== plan finished.")
        return EXIT_OK


def default_plan_log_file() -> Path:
    return project_root() / "logs" / "plan.log"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gplanner", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser(
        "init-notion", help="Create the five Notion databases under NOTION_PARENT_PAGE_ID."
    )
    mode = init.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="Only check the databases' properties. No writes."
    )
    mode.add_argument(
        "--dry-run", action="store_true", help="Print what would be created and write nothing."
    )
    init.set_defaults(func=cmd_init_notion)

    push_web = commands.add_parser(
        "push-web",
        help="Push snapshot.json to WEB_INGEST_URL.",
    )
    push_web.add_argument(
        "--file",
        "--snapshot-file",
        type=Path,
        dest="file",
        default=None,
        help=(
            "Path to snapshot JSON. Default: SNAPSHOT_FILE or out/snapshot.json "
            "in the project folder."
        ),
    )
    push_web.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate snapshot.json, WEB_INGEST_URL, and WEB_INGEST_TOKEN without pushing.",
    )
    push_web.set_defaults(func=cmd_push_web)

    refresh = commands.add_parser(
        "refresh-map", help="Fetch the interactive map's data if its version changed."
    )
    refresh.add_argument(
        "--dry-run", action="store_true", help="Only check the map version. Fetch nothing else."
    )
    refresh.set_defaults(func=cmd_refresh_map)

    refresh_ambr = commands.add_parser(
        "refresh-ambr", help="Fetch Project Amber static game data if its version changed."
    )
    refresh_ambr.add_argument(
        "--dry-run", action="store_true", help="Only check the Project Amber version."
    )
    refresh_ambr.set_defaults(func=cmd_refresh_ambr)

    sync_meta = commands.add_parser(
        "sync-meta",
        help="Fetch, validate, and cache weekly meta.json from META_URL or META_FILE.",
    )
    sync_meta.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate meta.json and print a summary without writing to .cache/meta/.",
    )
    sync_meta.add_argument(
        "--file",
        type=Path,
        help="Read meta.json from a local file instead of META_FILE / META_URL.",
    )
    sync_meta.add_argument(
        "--strict",
        action="store_true",
        help="Run semantic and Project Amber cross-checks on meta.json.",
    )
    sync_meta.set_defaults(func=cmd_sync_meta)

    run = commands.add_parser(
        "run",
        help=(
            "Plan the day from HoYoLAB and your app settings, then write and push "
            "snapshot.json. What the scheduler calls."
        ),
    )
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan and print, but write and push nothing.",
    )
    log = run.add_mutually_exclusive_group()
    log.add_argument(
        "--log-file",
        type=Path,
        help="Append the output here. Default: logs/run.log in the project folder.",
    )
    log.add_argument("--no-log", action="store_true", help="Only print. Keep no log file.")
    run_snapshot = run.add_mutually_exclusive_group()
    run_snapshot.add_argument(
        "--snapshot-file",
        type=Path,
        help=(
            "Write the structured JSON snapshot here. "
            "Default: out/snapshot.json in the project folder."
        ),
    )
    run_snapshot.add_argument(
        "--no-snapshot", action="store_true", help="Skip writing snapshot.json."
    )
    run.add_argument(
        "--no-ingest",
        action="store_true",
        help="Skip pushing snapshot.json to WEB_INGEST_URL.",
    )
    run.add_argument(
        "--no-notion",
        action="store_true",
        help="Skip copying the plan into Notion, even when NOTION_TOKEN is set.",
    )
    run.set_defaults(func=cmd_run)

    collect = commands.add_parser(
        "collect",
        help=(
            "Read everything that needs your cookies (roster, notes, exploration, "
            "inventory) and push it to the app for the planner."
        ),
    )
    collect.add_argument(
        "--dry-run", action="store_true", help="Collect and print, but write and push nothing."
    )
    collect.add_argument(
        "--file",
        type=Path,
        help="Write the collection here. Default: out/collection.json in the project folder.",
    )
    collect.add_argument(
        "--no-push", action="store_true", help="Write the collection but don't push it."
    )
    collect_log = collect.add_mutually_exclusive_group()
    collect_log.add_argument(
        "--log-file",
        type=Path,
        help="Append the output here. Default: logs/collect.log in the project folder.",
    )
    collect_log.add_argument("--no-log", action="store_true", help="Only print.")
    collect.add_argument(
        "--auto",
        action="store_true",
        help=(
            "For the scheduler: collect only once a server day or when a Refresh is "
            "waiting in the app. Otherwise exit quietly."
        ),
    )
    collect.add_argument(
        "--no-notion",
        action="store_true",
        help="Skip the Notion copy, even when NOTION_TOKEN is set.",
    )
    collect.set_defaults(func=cmd_collect)

    plan = commands.add_parser(
        "plan",
        help=(
            "Plan the day from the latest collection in the app, with no cookies: "
            "what the planner on the VM runs."
        ),
    )
    plan.add_argument(
        "--dry-run", action="store_true", help="Plan and print, but write and push nothing."
    )
    plan.add_argument(
        "--collection",
        type=Path,
        help="Plan from this collection file instead of the latest one in the app.",
    )
    plan_snapshot = plan.add_mutually_exclusive_group()
    plan_snapshot.add_argument(
        "--snapshot-file",
        type=Path,
        help="Write the snapshot here. Default: out/snapshot.json in the project folder.",
    )
    plan_snapshot.add_argument(
        "--no-snapshot", action="store_true", help="Skip writing snapshot.json."
    )
    plan.add_argument(
        "--no-ingest", action="store_true", help="Don't push the snapshot to the app."
    )
    plan_log = plan.add_mutually_exclusive_group()
    plan_log.add_argument(
        "--log-file",
        type=Path,
        help="Append the output here. Default: logs/plan.log in the project folder.",
    )
    plan_log.add_argument("--no-log", action="store_true", help="Only print.")
    plan.add_argument(
        "--serve",
        action="store_true",
        help="Keep running: plan each run queued in the app (Re-plan, a collection, the reset).",
    )
    plan.add_argument(
        "--poll",
        type=float,
        default=30.0,
        help="With --serve, seconds between checks of the queue. Default: 30.",
    )
    plan.set_defaults(func=cmd_plan)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Weapon and character names can fall outside a Windows console's code page.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")

    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
