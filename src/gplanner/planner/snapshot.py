"""Pure structured snapshot builder for ``snapshot.json``.

Zero network, filesystem, environment, or Notion calls. All date/time math
goes through ``Clock``. Never emits cookies, tokens, or ``GENSHIN_UID``.

The ``page_id`` fields stay in the format for older readers but are always null: the
farm models' ``page_id`` is an in-memory join key, not something to publish.
Materials are identified by ``item_key`` and characters by ``hoyo_id``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from gplanner.clock import Clock
from gplanner.guides import GuidesData, guides_to_dict
from gplanner.meta.schema import MetaData
from gplanner.models import (
    CharacterSnapshot,
    CostPurpose,
    DailyNotes,
    ExplorationStats,
    FarmCharacter,
    FarmMaterial,
    FarmNeed,
    FarmTeam,
)
from gplanner.planner.daily import DailyPage
from gplanner.planner.exploration import (
    ExplorationChanges,
    changes_to_dict,
    exploration_to_dict,
)
from gplanner.planner.guide_status import guide_facts
from gplanner.planner.keys import material_key
from gplanner.planner.recommend import (
    CharacterEvaluation,
    RecommendationPlan,
    TeamRecommendation,
)
from gplanner.planner.resin import OverworldTask, ResinPlan, ResinStep

SNAPSHOT_SCHEMA_VERSION = 1


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _serialize_notes(
    clock: Clock,
    now: datetime,
    notes: DailyNotes | None,
    read_at: datetime | None = None,
) -> dict[str, Any] | None:
    """The daily notes. ``read_at`` is when HoYoLAB gave them: a run ticked in the app after
    that isn't in ``current_resin`` yet, so the app takes its resin off the counter."""
    if notes is None:
        return None
    full_at_utc = (
        clock.in_seconds(notes.resin_full_in_seconds, now).isoformat()
        if notes.resin_full_in_seconds > 0
        else None
    )
    return {
        "current_resin": notes.current_resin,
        "max_resin": notes.max_resin,
        "resin_full_in_seconds": notes.resin_full_in_seconds,
        "resin_full_at_utc": full_at_utc,
        "completed_commissions": notes.completed_commissions,
        "max_commissions": notes.max_commissions,
        "commission_reward_claimed": notes.commission_reward_claimed,
        "weekly_discounts_left": notes.weekly_discounts_left,
        "max_weekly_discounts": notes.max_weekly_discounts,
        "expeditions_finished": notes.expeditions_finished,
        "expeditions_out": notes.expeditions_out,
        "max_expeditions": notes.max_expeditions,
        "realm_currency": notes.realm_currency,
        "max_realm_currency": notes.max_realm_currency,
        "transformer_ready_in_seconds": notes.transformer_ready_in_seconds,
        "read_at_utc": clock.now_utc(read_at).isoformat() if read_at is not None else None,
    }


def _merge_purposes(purposes: Iterable[CostPurpose]) -> list[dict[str, Any]]:
    """Purposes summed per step (kind, current, target), in the order first seen."""
    merged: dict[tuple[str, int, int], int] = {}
    for p in purposes:
        step = (p.kind, p.current, p.target)
        merged[step] = merged.get(step, 0) + p.quantity
    return [
        {"kind": kind, "current": current, "target": target, "quantity": quantity}
        for (kind, current, target), quantity in merged.items()
    ]


class _Reasons:
    """Why a run or pickup is planned: per character, the team and what it levels up.

    Steps name their materials and characters, so the lookups go by name.
    """

    def __init__(
        self,
        needs: Sequence[FarmNeed],
        materials: Sequence[FarmMaterial],
        characters: Sequence[FarmCharacter],
        team_by_page: Mapping[str, str],
    ) -> None:
        self._mat_page_by_name = {_norm(m.name): m.page_id for m in materials}
        self._char_by_name = {_norm(c.name): c for c in characters}
        self._team_by_page = team_by_page
        self._purposes: dict[tuple[str, str], list[CostPurpose]] = {}
        self._quantity: dict[tuple[str, str], int] = {}
        for need in needs:
            if need.quantity <= 0:
                continue
            key = (need.character_page, need.material_page)
            self._purposes.setdefault(key, []).extend(need.purposes)
            self._quantity[key] = self._quantity.get(key, 0) + need.quantity

    def for_characters(
        self, characters: Iterable[FarmCharacter], material_names: Iterable[str]
    ) -> list[dict[str, Any]]:
        mat_pages = [
            page
            for page in (self._mat_page_by_name.get(_norm(n)) for n in material_names)
            if page is not None
        ]
        reasons = []
        for char in characters:
            purposes: list[CostPurpose] = []
            quantity = 0
            for page in mat_pages:
                purposes.extend(self._purposes.get((char.page_id, page), ()))
                quantity += self._quantity.get((char.page_id, page), 0)
            reasons.append(
                {
                    "name": char.name,
                    "hoyo_id": char.hoyo_id,
                    "team": self._team_by_page.get(char.page_id),
                    "quantity": quantity,
                    "purposes": _merge_purposes(purposes),
                }
            )
        return reasons

    def for_names(
        self, names: Iterable[str], material_names: Iterable[str]
    ) -> list[dict[str, Any]]:
        chars = [
            self._char_by_name.get(_norm(name)) or FarmCharacter(page_id="", name=name)
            for name in names
        ]
        return self.for_characters(chars, material_names)


def _team_by_character(
    characters: Sequence[FarmCharacter],
    teams: Sequence[FarmTeam],
    recommendations: RecommendationPlan | None,
) -> dict[str, str]:
    """Each character's active team name, by character page. First active team wins."""
    result: dict[str, str] = {}
    if recommendations is not None and recommendations.teams:
        page_by_id = {c.hoyo_id: c.page_id for c in characters if c.hoyo_id is not None}
        for team in recommendations.teams:
            if not team.active:
                continue
            for slot in team.slots:
                page = page_by_id.get(slot.assigned_hoyo_id)
                if page is not None:
                    result.setdefault(page, team.name)
    else:
        for farm_team in teams:
            if farm_team.active:
                for page in farm_team.member_pages:
                    result.setdefault(page, farm_team.name)
    return result


def _serialize_step(step: ResinStep, reasons: _Reasons | None = None) -> dict[str, Any]:
    return {
        "tier": step.tier,
        "category": step.category,
        "key": step.key,
        "source": step.source,
        "region": step.region,
        "runs": step.runs,
        "resin_per_run": step.resin_per_run,
        "total_resin": step.total_resin,
        "condensed_runs": step.condensed_runs,
        "single_runs": step.single_runs,
        "condensed_eligible": step.condensed_eligible,
        "materials": list(step.materials),
        "short_by_total": step.short_by_total,
        "characters": list(step.characters),
        "reasons": (
            reasons.for_names(step.characters, step.materials) if reasons is not None else []
        ),
        "icon": step.icon,
        "notes": step.notes,
    }


def _serialize_overworld_task(
    clock: Clock, task: OverworldTask, reasons: _Reasons | None = None
) -> dict[str, Any]:
    mat = task.material
    return {
        "page_id": None,
        "item_key": material_key(mat.item_id, mat.name),
        "item_id": mat.item_id,
        "name": mat.name,
        "type": mat.type,
        "source": mat.source,
        "region": mat.region,
        "short_by": mat.short_by,
        "map_link": mat.map_link,
        "icon": mat.icon,
        "characters": [c.name for c in task.characters],
        "reasons": (
            reasons.for_characters(task.characters, (mat.name,)) if reasons is not None else []
        ),
        "back_at_utc": (
            clock.now_utc(task.back_at).isoformat(timespec="seconds")
            if task.back_at is not None
            else None
        ),
    }


def _serialize_resin_plan(
    clock: Clock, resin_plan: ResinPlan, reasons: _Reasons | None = None
) -> dict[str, Any]:
    budget = resin_plan.budget
    return {
        "budget": {
            "current_resin": budget.current_resin,
            "max_resin": budget.max_resin,
            "regen_before_reset": budget.regen_before_reset,
            "total_available": budget.total_available,
            "seconds_until_reset": budget.seconds_until_reset,
            "capped_before_reset": budget.capped_before_reset,
            "overflow_resin": budget.overflow_resin,
            "is_estimated": budget.is_estimated,
        },
        "mode": resin_plan.mode,
        "allocated_resin": resin_plan.allocated_resin,
        "unallocated_resin": resin_plan.unallocated_resin,
        "total_condensed": resin_plan.total_condensed,
        "deferred_weekly_bosses": list(resin_plan.deferred_weekly_bosses),
        "notes": list(resin_plan.notes),
        "steps": [_serialize_step(step, reasons) for step in resin_plan.steps],
        "overworld_tasks": [
            _serialize_overworld_task(clock, task, reasons) for task in resin_plan.overworld_tasks
        ],
    }


def _serialize_meta(meta: MetaData | None) -> dict[str, Any] | None:
    if meta is None:
        return None
    return {
        "version": meta.version,
        "game_version": meta.game_version,
        "generated_at": meta.generated_at.isoformat(),
    }


def _serialize_recommended_team(team: TeamRecommendation) -> dict[str, Any]:
    return {
        "key": team.key,
        "name": team.name,
        "archetype": team.archetype,
        "mode": team.mode,
        "meta_rank": team.meta_rank,
        "usage_pct": team.usage_pct,
        "active": team.active,
        "state": team.state,
        "readiness_pct": team.readiness_pct,
        "is_ready": team.is_ready,
        "account_potential": team.account_potential,
        "notes": team.notes,
        "icon_url": team.icon_url,
        "members": [
            {
                "hoyo_id": slot.assigned_hoyo_id,
                "name": slot.assigned_character,
            }
            for slot in team.slots
            if slot.assigned_character is not None or slot.assigned_hoyo_id is not None
        ],
        "slots": [
            {
                "slot_index": slot.slot_index,
                "requested_character": slot.requested_character,
                "role": slot.role,
                "required": slot.required,
                "assigned_character": slot.assigned_character,
                "assigned_hoyo_id": slot.assigned_hoyo_id,
                "is_substitute": slot.is_substitute,
                "substitutes_listed": list(slot.substitutes_listed),
                "in_meta": slot.in_meta,
            }
            for slot in team.slots
        ],
    }


def _serialize_farm_team(
    team: FarmTeam,
    chars_by_page: dict[str, FarmCharacter],
) -> dict[str, Any]:
    members = []
    for page_id in team.member_pages:
        char = chars_by_page.get(page_id)
        members.append(
            {
                "page_id": None,
                "hoyo_id": char.hoyo_id if char is not None else None,
                "name": char.name if char is not None else None,
            }
        )
    return {
        "page_id": None,
        "key": team.team_key,
        "name": team.name,
        "archetype": team.archetype,
        "mode": None,
        "meta_rank": None,
        "usage_pct": None,
        "active": team.active,
        "state": "building" if team.active else "bench",
        "readiness_pct": team.readiness_pct,
        "is_ready": None,
        "notes": team.notes,
        "icon_url": None,
        "members": members,
        "slots": [],
    }


def _serialize_roster_entry(snap: CharacterSnapshot | None) -> dict[str, Any] | None:
    if snap is None:
        return None
    return {
        "hoyo_id": snap.hoyo_id,
        "name": snap.name,
        "element": snap.element,
        "weapon_type": snap.weapon_type,
        "rarity": snap.rarity,
        "level": snap.level,
        "ascension": snap.ascension,
        "ascension_ambiguous": snap.ascension_ambiguous,
        "constellation": snap.constellation,
        "talents": (
            {
                "normal": snap.talents.normal,
                "skill": snap.talents.skill,
                "burst": snap.talents.burst,
            }
            if snap.talents is not None
            else None
        ),
        "weapon": {
            "hoyo_id": snap.weapon.hoyo_id,
            "name": snap.weapon.name,
            "rarity": snap.weapon.rarity,
            "level": snap.weapon.level,
            "ascension": snap.weapon.ascension,
            "refinement": snap.weapon.refinement,
            "icon": snap.weapon.icon,
            "label": snap.weapon.label,
        },
        "icon": snap.icon,
        "display_image": snap.display_image,
        "talent_icons": list(snap.talent_icons),
        "equipped_set_summary": snap.equipped_set_summary,
        "artifacts": [
            {
                "id": art.id,
                "name": art.name,
                "slot": art.slot,
                "set_name": art.set_name,
                "rarity": art.rarity,
                "level": art.level,
                "main_stat": {
                    "name": art.main_stat.name,
                    "value": art.main_stat.value,
                    "rolls": art.main_stat.rolls,
                },
                "sub_stats": [
                    {
                        "name": sub.name,
                        "value": sub.value,
                        "rolls": sub.rolls,
                    }
                    for sub in art.sub_stats
                ],
                "icon": art.icon,
            }
            for art in snap.artifacts
        ],
        "stats": [
            {
                "name": stat.name,
                "final": stat.final,
                "base": stat.base,
                "add": stat.add,
            }
            for stat in snap.stats
        ],
    }


def _serialize_recommendation(ev: CharacterEvaluation | None) -> dict[str, Any] | None:
    if ev is None:
        return None
    return {
        "in_meta": ev.in_meta,
        "meta_role": ev.meta_role,
        "meta_tier": ev.meta_tier,
        "build_status": ev.build_status,
        "build_check": ev.build_check,
        "recommended_set": ev.recommended_set,
        "matched_set": ev.matched_set,
        "weapon_target": ev.weapon_target,
        "valid_weapons": [
            {
                "name": w.name,
                "rarity": w.rarity,
                "rank": w.rank,
                "refinement": w.refinement,
                "notes": w.notes,
            }
            for w in ev.valid_weapons
        ],
        "filtered_weapons": [
            {"name": name, "reason": reason} for name, reason in ev.filtered_weapons
        ],
        "target_level": ev.target_level,
        "target_talents": {
            "normal": ev.target_talents.normal,
            "skill": ev.target_talents.skill,
            "burst": ev.target_talents.burst,
        },
        "weapon_level_ready": ev.weapon_level_ready,
        "guaranteed_ready": ev.guaranteed_ready,
        "artifacts_ready": ev.artifacts_ready,
        "readiness_score": ev.readiness_score,
        "building": ev.building,
        "priority": ev.priority,
        "manual_override": ev.manual_override,
    }


def _needs_by_character(
    needs: Sequence[FarmNeed],
    materials: Sequence[FarmMaterial],
) -> dict[str, list[dict[str, Any]]]:
    """Each character's material needs, keyed by material and summed, most short first.

    ``material_short_by`` is the account-wide shortage of that material, not this
    character's share of it.
    """
    mats_by_page = {m.page_id: m for m in materials}
    totals: dict[str, dict[str, int]] = {}
    purposes: dict[tuple[str, str], list[CostPurpose]] = {}
    for need in needs:
        if need.quantity <= 0 or need.material_page not in mats_by_page:
            continue
        per_char = totals.setdefault(need.character_page, {})
        per_char[need.material_page] = per_char.get(need.material_page, 0) + need.quantity
        purposes.setdefault((need.character_page, need.material_page), []).extend(need.purposes)

    result: dict[str, list[dict[str, Any]]] = {}
    for char_page, by_material in totals.items():
        entries = []
        for mat_page, quantity in by_material.items():
            mat = mats_by_page[mat_page]
            entries.append(
                {
                    "item_key": material_key(mat.item_id, mat.name),
                    "item_id": mat.item_id,
                    "name": mat.name,
                    "quantity": quantity,
                    "material_short_by": mat.short_by,
                    "purposes": _merge_purposes(purposes.get((char_page, mat_page), ())),
                }
            )
        entries.sort(key=lambda e: (-(e["material_short_by"] or 0), e["name"]))
        result[char_page] = entries
    return result


def _serialize_characters(
    characters: Sequence[FarmCharacter],
    roster: Sequence[CharacterSnapshot],
    recommendations: RecommendationPlan | None,
    needs_by_page: Mapping[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    roster_by_id: dict[int, CharacterSnapshot] = {s.hoyo_id: s for s in roster}
    roster_by_name: dict[str, CharacterSnapshot] = {_norm(s.name): s for s in roster}

    evals = recommendations.characters if recommendations is not None else ()
    eval_by_id: dict[int, CharacterEvaluation] = {e.hoyo_id: e for e in evals}
    eval_by_name: dict[str, CharacterEvaluation] = {_norm(e.name): e for e in evals}

    seen_roster_ids: set[int] = set()
    seen_eval_ids: set[int] = set()
    result: list[dict[str, Any]] = []

    def _entry(
        fc: FarmCharacter | None,
        snap: CharacterSnapshot | None,
        ev: CharacterEvaluation | None,
    ) -> dict[str, Any]:
        hoyo_id = (
            fc.hoyo_id
            if (fc is not None and fc.hoyo_id is not None)
            else (snap.hoyo_id if snap is not None else (ev.hoyo_id if ev is not None else None))
        )
        name = (
            fc.name
            if fc is not None
            else (snap.name if snap is not None else (ev.name if ev is not None else ""))
        )
        priority = fc.priority if fc is not None else (ev.priority if ev is not None else None)
        building = fc.building if fc is not None else (ev.building if ev is not None else False)
        build_status = (
            fc.build_status
            if (fc is not None and fc.build_status is not None)
            else (ev.build_status if ev is not None else None)
        )
        build_check = (
            fc.build_check
            if (fc is not None and fc.build_check)
            else (ev.build_check if ev is not None else "")
        )
        recommended_set = (
            fc.recommended_set
            if (fc is not None and fc.recommended_set)
            else (ev.recommended_set if ev is not None else "")
        )
        icon = (
            fc.icon
            if (fc is not None and fc.icon is not None)
            else (snap.icon if snap is not None else None)
        )
        return {
            "page_id": None,
            "hoyo_id": hoyo_id,
            "name": name,
            "priority": priority,
            "building": building,
            "build_status": build_status,
            "build_check": build_check,
            "recommended_set": recommended_set,
            "icon": icon,
            "cover": fc.cover if fc is not None else None,
            "roster": _serialize_roster_entry(snap),
            "recommendation": _serialize_recommendation(ev),
            "needs": list((needs_by_page or {}).get(fc.page_id, [])) if fc is not None else [],
        }

    for fc in characters:
        snap = (
            roster_by_id.get(fc.hoyo_id)
            if fc.hoyo_id is not None
            else roster_by_name.get(_norm(fc.name))
        )
        if snap is None and fc.hoyo_id is not None:
            snap = roster_by_name.get(_norm(fc.name))
        if snap is not None:
            seen_roster_ids.add(snap.hoyo_id)

        ev = (
            eval_by_id.get(fc.hoyo_id)
            if fc.hoyo_id is not None
            else eval_by_name.get(_norm(fc.name))
        )
        if ev is None and fc.hoyo_id is not None:
            ev = eval_by_name.get(_norm(fc.name))
        if ev is not None:
            seen_eval_ids.add(ev.hoyo_id)

        result.append(_entry(fc, snap, ev))

    for snap in roster:
        if snap.hoyo_id in seen_roster_ids:
            continue
        ev = eval_by_id.get(snap.hoyo_id) or eval_by_name.get(_norm(snap.name))
        if ev is not None:
            seen_eval_ids.add(ev.hoyo_id)
        result.append(_entry(None, snap, ev))

    for ev in evals:
        if ev.hoyo_id in seen_eval_ids:
            continue
        result.append(_entry(None, None, ev))

    return result


def _serialize_materials(materials: Sequence[FarmMaterial]) -> list[dict[str, Any]]:
    return [
        {
            "page_id": None,
            "item_key": material_key(mat.item_id, mat.name),
            "item_id": mat.item_id,
            "name": mat.name,
            "type": mat.type,
            "source": mat.source,
            "region": mat.region,
            "farm_days": list(mat.farm_days),
            "resin_cost": mat.resin_cost,
            "short_by": mat.short_by,
            "back_at": mat.back_at,
            "map_link": mat.map_link,
            "icon": mat.icon,
        }
        for mat in materials
    ]


def build_snapshot(
    clock: Clock,
    now: datetime,
    *,
    local_tz: str,
    notes: DailyNotes | None,
    page: DailyPage,
    resin_plan: ResinPlan,
    characters: Sequence[FarmCharacter],
    materials: Sequence[FarmMaterial],
    teams: Sequence[FarmTeam] = (),
    roster: Sequence[CharacterSnapshot] = (),
    recommendations: RecommendationPlan | None = None,
    meta: MetaData | None = None,
    warnings: Sequence[str] = (),
    needs: Sequence[FarmNeed] = (),
    respawn_hours: int | None = None,
    exploration: ExplorationStats | None = None,
    exploration_changes: ExplorationChanges | None = None,
    guides: GuidesData | None = None,
    notes_read_at: datetime | None = None,
) -> dict[str, Any]:
    """Build the JSON-serializable daily snapshot payload for M11a / ``snapshot.json``."""
    now_utc = clock.now_utc(now)
    chars_by_page = {c.page_id: c for c in characters}

    if recommendations is not None and recommendations.teams:
        serialized_teams = [_serialize_recommended_team(t) for t in recommendations.teams]
    else:
        serialized_teams = [_serialize_farm_team(t, chars_by_page) for t in teams]
    reasons = _Reasons(
        needs, materials, characters, _team_by_character(characters, teams, recommendations)
    )

    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "generated_at": now_utc.isoformat(timespec="seconds"),
        "server_day": page.server_day.isoformat(),
        "title": page.title,
        "is_server_monday": resin_plan.is_server_monday,
        "next_reset_utc": clock.next_reset_utc(now).isoformat(timespec="seconds"),
        "local_tz": local_tz,
        "respawn_hours": respawn_hours,
        "notes": _serialize_notes(clock, now, notes, notes_read_at),
        "resin_plan": _serialize_resin_plan(clock, resin_plan, reasons),
        "meta": _serialize_meta(meta),
        "teams": serialized_teams,
        "characters": _serialize_characters(
            characters, roster, recommendations, _needs_by_character(needs, materials)
        ),
        "materials": _serialize_materials(materials),
        "exploration": _serialize_exploration(now_utc, exploration, exploration_changes),
        "guides": _serialize_guides(guides, exploration),
        "warnings": [str(w) for w in warnings],
    }


def _serialize_guides(
    guides: GuidesData | None, exploration: ExplorationStats | None
) -> dict[str, Any] | None:
    """The matches, plus what the account's numbers prove done. The app adds your ticks."""
    if guides is None:
        return None
    facts = guide_facts(guides, exploration)
    block = guides_to_dict(guides)
    for video in block["videos"]:
        video["auto_done"] = facts.auto_done.get(video["video_id"])
    block["oculi"] = [
        {
            "element": o.element,
            "collected": o.collected,
            "tracked_total": o.tracked_total,
            "routes": o.routes,
        }
        for o in facts.oculi
    ]
    block["playlist_areas"] = {pid: list(names) for pid, names in facts.playlist_areas.items()}
    block["unmatched_areas"] = list(facts.unmatched_areas)
    return block


def _serialize_exploration(
    now_utc: datetime,
    stats: ExplorationStats | None,
    changes: ExplorationChanges | None,
) -> dict[str, Any] | None:
    if stats is None:
        return None
    return {
        "as_of_utc": now_utc.isoformat(timespec="seconds"),
        **exploration_to_dict(stats),
        "changes": changes_to_dict(changes),
    }
