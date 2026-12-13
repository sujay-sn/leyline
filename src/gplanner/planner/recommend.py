"""Meta-to-roster recommendation and progressive auto-pilot engine.

Pure: works on ``CharacterSnapshot``, ``MetaData``, and optional ``AmbrData``
in memory. Zero network calls, zero filesystem or env reads, zero Notion imports.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from types import MappingProxyType

from gplanner.meta.schema import (
    ArtifactSetOption,
    MetaCharacter,
    MetaData,
    MetaTeam,
    MetaTeamSlot,
    MetaWeapon,
)
from gplanner.models import (
    TALENT_SLOTS,
    AmbrAvatar,
    AmbrData,
    AmbrWeapon,
    CharacterSnapshot,
    CharacterStat,
    TalentTargets,
)

TARGET_CHARACTER_LEVEL = 90
TARGET_WEAPON_LEVEL = 90
MAX_AUTOPILOT_TALENT = 9
MIN_PRIORITY_TALENT = 8
ABYSS_TEAM_SLOTS = 2
EXPANDED_TEAM_SLOTS = 3
TEAM_STATE_BUILDING = "building"
TEAM_STATE_SATISFIED = "satisfied"
TEAM_STATE_BENCH = "bench"
TEAM_STATES: tuple[str, ...] = (TEAM_STATE_BUILDING, TEAM_STATE_SATISFIED, TEAM_STATE_BENCH)
ARTIFACT_SLOTS: tuple[str, ...] = ("flower", "plume", "sands", "goblet", "circlet")
# Artifacts count as done for now only on 5-star pieces at +20; this account is late game.
ARTIFACT_TARGET_RARITY = 5
ARTIFACT_TARGET_LEVEL = 20
VALID_BUILD_STATUSES: tuple[str, ...] = ("Ready", "Needs Artifacts", "Building", "Queued")
TIER_SCORES: dict[str, int] = {"S+": 5, "S": 4, "A": 3, "B": 2, "C": 1}
ROLE_PRIORITY: dict[str, int] = {
    "On-Field DPS": 0,
    "Sub-DPS": 1,
    "Support": 2,
    "Sustain": 3,
}

_TRAVELER_IDS: frozenset[int] = frozenset({10000005, 10000007})
_TRAVELER_NAMES: frozenset[str] = frozenset({"traveler", "aether", "lumine"})
_ELEMENTS: frozenset[str] = frozenset(
    {"pyro", "hydro", "anemo", "electro", "dendro", "cryo", "geo"}
)
_DMG_ELEMENTS: frozenset[str] = _ELEMENTS | frozenset({"physical"})

_TRAVELER_PAREN_RE = re.compile(r"^(traveler|aether|lumine)\s*\(([^)]+)\)$")
_TRAVELER_PREFIX_RE = re.compile(r"^([a-z]+)\s+(traveler|aether|lumine)$")

_CHARACTER_ALIASES: dict[str, str] = {
    "kazuha": "kaedehara kazuha",
    "ayaka": "kamisato ayaka",
    "ayato": "kamisato ayato",
    "itto": "arataki itto",
    "sara": "kujou sara",
    "heizou": "shikanoin heizou",
    "kokomi": "sangonomiya kokomi",
    "shinobu": "kuki shinobu",
    "raiden": "raiden shogun",
    "yae": "yae miko",
    "childe": "tartaglia",
}

_SLOT_ALIASES: dict[str, str] = {
    "flower": "flower",
    "flower of life": "flower",
    "plume": "plume",
    "plume of death": "plume",
    "sands": "sands",
    "sands of eon": "sands",
    "goblet": "goblet",
    "goblet of eonothem": "goblet",
    "circlet": "circlet",
    "circlet of logos": "circlet",
}

_STAT_ALIASES: dict[str, str] = {
    "em": "elemental mastery",
    "er": "energy recharge",
    "cr": "crit rate",
    "cd": "crit dmg",
    "healing": "healing bonus",
}

_ENERGY_REFUND_WEAPONS: dict[str, float] = {
    "tome of the eternal flow": 15.0,
    "prototype amber": 15.0,
    "amenoma kageuchi": 20.0,
    "kitain cross spear": 15.0,
    "rightful reward": 15.0,
}


@dataclass(frozen=True)
class ArtifactCheckResult:
    set_ok: bool
    main_stats_ok: bool
    er_ok: bool
    benchmarks_ok: bool
    er_current: float | None
    er_target: float | None
    summary: str
    # The meta set option the equipped artifacts satisfy ("" when none does).
    matched_set: str = ""
    # All five pieces equipped, every one 5-star and at +20.
    pieces_ok: bool = True
    # Something resin can fix: a missing piece, a 4-star, the wrong set or main stat.
    # Levelling a piece to +20 is not, and stat targets are left for later.
    needs_farming: bool = False

    @property
    def is_ready(self) -> bool:
        """Done for now: the right set and main stats on five 5-star pieces at +20.

        ER, CRIT and other stat targets are "perfect later": they show, but don't hold
        the character back.
        """
        return self.set_ok and self.main_stats_ok and self.pieces_ok


@dataclass(frozen=True)
class ManualCharacterOverride:
    building: bool = False
    target_level: int | None = None
    target_talents: TalentTargets = TalentTargets()


@dataclass(frozen=True)
class CharacterEvaluation:
    hoyo_id: int
    name: str
    in_meta: bool
    meta_role: str | None
    meta_tier: str | None
    build_status: str
    build_check: str
    recommended_set: str
    weapon_target: str
    valid_weapons: tuple[MetaWeapon, ...]
    filtered_weapons: tuple[tuple[str, str], ...]
    target_level: int | None
    target_talents: TalentTargets
    weapon_level_ready: bool
    guaranteed_ready: bool
    artifacts_ready: bool
    readiness_score: float
    building: bool
    priority: int | None
    manual_override: bool = False
    # The meta set option the equipped artifacts satisfy ("" when none does).
    matched_set: str = ""
    # The artifacts need something resin can get: a missing or 4-star piece, the set, or a
    # main stat. Levelling to +20 and stat targets don't count.
    farm_artifacts: bool = False


@dataclass(frozen=True)
class TeamSlotAssignment:
    slot_index: int
    requested_character: str
    role: str
    required: bool
    assigned_character: str | None
    assigned_hoyo_id: int | None
    is_substitute: bool
    substitutes_listed: tuple[str, ...]
    in_meta: bool


@dataclass(frozen=True)
class TeamRecommendation:
    key: str
    name: str
    archetype: str
    mode: str
    meta_rank: int
    usage_pct: float | None
    meta_score_value: float
    slots: tuple[TeamSlotAssignment, ...]
    member_hoyo_ids: tuple[int, ...]
    exact_owned: int
    effective_owned: int
    readiness_pct: int
    is_ready: bool
    active: bool
    notes: str
    icon_url: str | None
    # Percent of the team's full strength this account's constellations and weapons reach.
    account_potential: int = 0
    # "building", "satisfied" (good enough for now) or "bench".
    state: str = "bench"


@dataclass(frozen=True)
class RecommendationPlan:
    teams: tuple[TeamRecommendation, ...]
    characters: tuple[CharacterEvaluation, ...]
    active_team_keys: tuple[str, ...]
    expanded_to_three: bool
    warnings: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _parse_traveler(name: str) -> tuple[bool, str | None]:
    """Return ``(is_traveler, requested_element)`` for a character name."""
    folded = _norm(name)
    if folded in _TRAVELER_NAMES:
        return True, None
    paren = _TRAVELER_PAREN_RE.fullmatch(folded)
    if paren:
        elem = paren.group(2).strip()
        if elem in _ELEMENTS:
            return True, elem.title()
        return True, None
    prefixed = _TRAVELER_PREFIX_RE.fullmatch(folded)
    if prefixed and prefixed.group(1) in _ELEMENTS:
        return True, prefixed.group(1).title()
    return False, None


def _is_snapshot_traveler(char: CharacterSnapshot) -> bool:
    return char.hoyo_id in _TRAVELER_IDS or _parse_traveler(char.name)[0]


def _canonical_char_name(name: str) -> str:
    folded = _norm(name)
    return _CHARACTER_ALIASES.get(folded, folded)


_KEY_PART_RE = re.compile(r"[^a-z0-9]+")
MAX_TEAM_KEY_LENGTH = 64


def _key_part(text: str) -> str:
    return _KEY_PART_RE.sub("-", _canonical_char_name(text)).strip("-") or "x"


def team_key_from_members(slots: Sequence[MetaTeamSlot], mode: str) -> str:
    """A team's key from who is in it: the carry, then the other three alphabetically.

    The community gives the same four characters several names, and the weekly meta's
    keys changed with them, which left pins and benches pointing at teams that no longer
    existed. The same four characters in the same mode now always get the same key. A
    mode other than Spiral Abyss is added at the end.
    """
    if not slots:
        return "x"
    carry = next((s for s in slots if s.role == "On-Field DPS"), slots[0])
    others = sorted(_key_part(s.character) for s in slots if s is not carry)
    parts = [_key_part(carry.character), *others]
    if mode and mode != "abyss":
        parts.append(_key_part(mode))
    key = "-".join(parts)
    if len(key) <= MAX_TEAM_KEY_LENGTH:
        return key
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    return f"{parts[0][: MAX_TEAM_KEY_LENGTH - 11].rstrip('-')}-{digest}"


def with_member_keys(meta: MetaData) -> tuple[MetaData, tuple[str, ...]]:
    """``meta`` with every team keyed by its members (``team_key_from_members``).

    Two teams with the same four characters in the same mode are one team under two
    names: the better-ranked one is kept. Returns the notes saying which were merged.
    """
    kept: dict[str, tuple[int, MetaTeam]] = {}
    notes: list[str] = []
    by_rank = sorted(enumerate(meta.teams), key=lambda it: (it[1].rank, it[1].key))
    for index, team in by_rank:
        key = team_key_from_members(team.slots, team.mode)
        if key in kept:
            notes.append(
                f"{team.name} has the same four characters as {kept[key][1].name}: "
                "kept as one team."
            )
            continue
        kept[key] = (index, replace(team, key=key))
    teams = tuple(team for _, team in sorted(kept.values(), key=lambda it: it[0]))
    return replace(meta, teams=teams), tuple(notes)


def _match_unique_suffix(query: str, candidates: Iterable[tuple[str, object]]) -> object | None:
    """Match a single-token query iff it uniquely equals the last word of one candidate."""
    folded = _norm(query)
    if not folded or " " in folded:
        return None
    matches = [
        obj
        for cand_name, obj in candidates
        if (words := _norm(cand_name).split()) and words[-1] == folded
    ]
    return matches[0] if len(matches) == 1 else None


def _resolve_meta_character(
    char: CharacterSnapshot,
    meta_characters: Sequence[MetaCharacter],
) -> MetaCharacter | None:
    is_traveler = _is_snapshot_traveler(char)
    if is_traveler:
        traveler_entries = [mc for mc in meta_characters if _parse_traveler(mc.name)[0]]
        if traveler_entries:
            char_elem = char.element.casefold()
            elem_matches = [
                mc
                for mc in traveler_entries
                if (req := _parse_traveler(mc.name)[1]) is not None and req.casefold() == char_elem
            ]
            if elem_matches:
                for mc in elem_matches:
                    if mc.hoyo_id == char.hoyo_id:
                        return mc
                return elem_matches[0]
            for mc in traveler_entries:
                if mc.hoyo_id == char.hoyo_id:
                    return mc
            return traveler_entries[0]

    for mc in meta_characters:
        if mc.hoyo_id is not None and mc.hoyo_id == char.hoyo_id:
            return mc

    target = _canonical_char_name(char.name)
    for mc in meta_characters:
        if _canonical_char_name(mc.name) == target:
            return mc

    matched = _match_unique_suffix(char.name, ((mc.name, mc) for mc in meta_characters))
    return matched if isinstance(matched, MetaCharacter) else None


def _resolve_meta_by_name(
    name: str,
    meta_characters: Sequence[MetaCharacter],
) -> MetaCharacter | None:
    is_trav, req_elem = _parse_traveler(name)
    if is_trav:
        traveler_entries = [mc for mc in meta_characters if _parse_traveler(mc.name)[0]]
        if traveler_entries:
            if req_elem is not None:
                for mc in traveler_entries:
                    mc_elem = _parse_traveler(mc.name)[1]
                    if mc_elem is not None and mc_elem.casefold() == req_elem.casefold():
                        return mc
            return traveler_entries[0]

    target = _canonical_char_name(name)
    for mc in meta_characters:
        if _canonical_char_name(mc.name) == target:
            return mc

    matched = _match_unique_suffix(name, ((mc.name, mc) for mc in meta_characters))
    return matched if isinstance(matched, MetaCharacter) else None


def _resolve_roster_character(
    query: str,
    roster: Sequence[CharacterSnapshot],
    *,
    excluded_ids: AbstractSet[int] = frozenset(),
) -> CharacterSnapshot | None:
    available = [c for c in roster if c.hoyo_id not in excluded_ids]
    is_trav, req_elem = _parse_traveler(query)
    if is_trav:
        travelers = [c for c in available if _is_snapshot_traveler(c)]
        if travelers:
            if req_elem is not None:
                for c in travelers:
                    if c.element.casefold() == req_elem.casefold():
                        return c
            return travelers[0]

    target = _canonical_char_name(query)
    for c in available:
        if _canonical_char_name(c.name) == target:
            return c

    matched = _match_unique_suffix(query, ((c.name, c) for c in available))
    return matched if isinstance(matched, CharacterSnapshot) else None


def _resolve_ambr_avatar(
    *,
    hoyo_id: int | None,
    name: str,
    ambr_data: AmbrData | None,
) -> AmbrAvatar | None:
    if ambr_data is None:
        return None
    if hoyo_id is not None and hoyo_id in ambr_data.avatars:
        return ambr_data.avatars[hoyo_id]
    is_trav, _ = _parse_traveler(name)
    if is_trav:
        for avatar in ambr_data.avatars.values():
            if avatar.id in _TRAVELER_IDS or _parse_traveler(avatar.name)[0]:
                return avatar
    target = _canonical_char_name(name)
    for avatar in ambr_data.avatars.values():
        if _canonical_char_name(avatar.name) == target:
            return avatar
    matched = _match_unique_suffix(name, ((av.name, av) for av in ambr_data.avatars.values()))
    return matched if isinstance(matched, AmbrAvatar) else None


def _norm_weapon(name: str) -> str:
    return _norm(name).strip("\"'“”‘’")


def _weapon_fallback_key(name: str) -> str:
    key = _norm_weapon(name)
    return key[4:].strip() if key.startswith("the ") else key


def _build_weapon_index(
    ambr_data: AmbrData | None,
) -> tuple[dict[str, list[AmbrWeapon]], dict[str, list[AmbrWeapon]]]:
    exact: dict[str, list[AmbrWeapon]] = {}
    no_the: dict[str, list[AmbrWeapon]] = {}
    if ambr_data is None:
        return exact, no_the
    for weapon in ambr_data.weapons.values():
        key = _norm(weapon.name)
        exact.setdefault(key, []).append(weapon)
        stripped = _weapon_fallback_key(weapon.name)
        no_the.setdefault(stripped, []).append(weapon)
    return exact, no_the


def _resolve_ambr_weapon(
    name: str,
    exact_index: Mapping[str, list[AmbrWeapon]],
    no_the_index: Mapping[str, list[AmbrWeapon]],
) -> AmbrWeapon | None:
    key = _norm(name)
    exact_hits = exact_index.get(key)
    if exact_hits:
        return exact_hits[0]
    stripped = _weapon_fallback_key(name)
    fallback_hits = no_the_index.get(stripped)
    if fallback_hits and len(fallback_hits) == 1:
        return fallback_hits[0]
    return None


def _filter_weapons(
    meta_char: MetaCharacter,
    char_weapon_type: str | None,
    ambr_data: AmbrData | None,
    exact_weapons: Mapping[str, list[AmbrWeapon]],
    no_the_weapons: Mapping[str, list[AmbrWeapon]],
) -> tuple[tuple[MetaWeapon, ...], tuple[tuple[str, str], ...], list[str]]:
    ordered = sorted(meta_char.ranked_weapons, key=lambda w: w.rank)
    if ambr_data is None or not char_weapon_type:
        return tuple(ordered), (), []

    valid: list[MetaWeapon] = []
    filtered: list[tuple[str, str]] = []
    warnings: list[str] = []
    expected_fold = char_weapon_type.casefold()
    for mw in ordered:
        ambr_weapon = _resolve_ambr_weapon(mw.name, exact_weapons, no_the_weapons)
        if ambr_weapon is None:
            warnings.append(f"{meta_char.name}: ranked weapon {mw.name!r} not found in AmbrData.")
            valid.append(mw)
            continue
        if ambr_weapon.weapon_type.casefold() != expected_fold:
            reason = f"{ambr_weapon.weapon_type}, expected {char_weapon_type}"
            filtered.append((mw.name, reason))
            warnings.append(
                f"{meta_char.name}: filtered {mw.name!r} "
                f"({ambr_weapon.weapon_type}, expected {char_weapon_type})."
            )
            continue
        valid.append(mw)
    return tuple(valid), tuple(filtered), warnings


def _autopilot_targets(
    char: CharacterSnapshot,
    meta_char: MetaCharacter | None,
    slot_role: str | None,
) -> tuple[int | None, TalentTargets]:
    if meta_char is not None:
        target_level = max(meta_char.stop_points.target_level, char.level)
        prio = meta_char.stop_points.talent_priority
        raw_targets = meta_char.stop_points.talent_targets
        computed: dict[str, int] = {}
        for slot in TALENT_SLOTS:
            raw = getattr(raw_targets, slot)
            assert raw is not None
            if slot == "normal":
                if (
                    "normal" not in prio
                    or raw <= 1
                    or (meta_char.role != "On-Field DPS" and prio[-1] == "normal" and raw <= 6)
                ):
                    base = 1
                else:
                    base = min(max(raw, MIN_PRIORITY_TALENT), MAX_AUTOPILOT_TALENT)
            elif slot in prio:
                if raw <= 1:
                    base = 1
                elif slot == prio[0]:
                    base = min(max(raw, MIN_PRIORITY_TALENT), MAX_AUTOPILOT_TALENT)
                else:
                    base = min(raw, MAX_AUTOPILOT_TALENT)
            else:
                base = min(raw, MAX_AUTOPILOT_TALENT)
            if char.talents is not None:
                base = max(base, getattr(char.talents, slot))
            computed[slot] = base
        return target_level, TalentTargets(
            normal=computed["normal"],
            skill=computed["skill"],
            burst=computed["burst"],
        )

    if slot_role is not None:
        target_level = max(TARGET_CHARACTER_LEVEL, char.level)
        defaults = (8, 8, 8) if slot_role == "On-Field DPS" else (1, 8, 8)
        computed = {}
        for slot, base in zip(TALENT_SLOTS, defaults, strict=True):
            if char.talents is not None:
                base = max(base, getattr(char.talents, slot))
            computed[slot] = base
        return target_level, TalentTargets(
            normal=computed["normal"],
            skill=computed["skill"],
            burst=computed["burst"],
        )

    return None, TalentTargets(None, None, None)


def _normalize_slot(slot: str) -> str:
    folded = _norm(slot)
    if folded in _SLOT_ALIASES:
        return _SLOT_ALIASES[folded]
    first = folded.split(" ", 1)[0]
    return _SLOT_ALIASES.get(first, folded)


def _normalize_stat(name: str, *, value: str | None = None) -> str:
    folded = _norm(name)
    if folded in ("hp", "atk", "def") and value is not None and value.strip().endswith("%"):
        return f"{folded}%"
    if folded.endswith("%") and folded not in ("hp%", "atk%", "def%"):
        folded = folded[:-1].strip()
    if folded in _STAT_ALIASES:
        return _STAT_ALIASES[folded]
    if folded.endswith(" dmg"):
        elem = folded[:-4].strip()
        if elem in _DMG_ELEMENTS:
            return f"{elem} dmg bonus"
    return folded


_FLAT_PCT_TO_STAT: dict[str, tuple[str, str]] = {
    "hp%": ("max hp", "HP"),
    "atk%": ("atk", "ATK"),
    "def%": ("def", "DEF"),
}


def _normalize_benchmark_stat(name: str, *, min_value: float | None = None) -> str:
    norm = _normalize_stat(name)
    if min_value is not None and min_value >= 1000.0 and norm in _FLAT_PCT_TO_STAT:
        return _FLAT_PCT_TO_STAT[norm][0]
    return "max hp" if norm == "hp" else norm


def _parse_stat_number(value: str) -> float | None:
    cleaned = value.strip().replace(",", "")
    if cleaned.endswith("%"):
        cleaned = cleaned[:-1].strip()
    if not cleaned:
        return None
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _stats_index(stats: Sequence[CharacterStat]) -> dict[str, float]:
    index: dict[str, float] = {}
    for stat in stats:
        key = _normalize_benchmark_stat(stat.name)
        num = _parse_stat_number(stat.final)
        if num is not None and key not in index:
            index[key] = num
    return index


def _format_set_pieces(option: ArtifactSetOption) -> str:
    return " / ".join(f"{piece.count}pc {piece.set_name}" for piece in option.pieces)


def _format_set_option(meta_char: MetaCharacter) -> str:
    return _format_set_pieces(meta_char.recommended_sets[0])


def _format_num(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return str(round(value))
    return f"{value:g}"


def _evaluate_artifacts(
    char: CharacterSnapshot,
    meta_char: MetaCharacter | None,
    *,
    in_team: bool,
) -> ArtifactCheckResult:
    if meta_char is None:
        main_ok = len(char.artifacts) >= 5
        summary = "No meta build" if in_team else ""
        return ArtifactCheckResult(
            set_ok=True,
            main_stats_ok=main_ok,
            er_ok=True,
            benchmarks_ok=True,
            er_current=None,
            er_target=None,
            summary=summary,
        )

    set_counts = Counter(_norm(a.set_name) for a in char.artifacts if a.set_name.strip())
    matched_option = next(
        (
            option
            for option in meta_char.recommended_sets
            if all(
                set_counts.get(_norm(piece.set_name), 0) >= piece.count for piece in option.pieces
            )
        ),
        None,
    )
    set_ok = matched_option is not None

    by_slot = {_normalize_slot(a.slot): a for a in char.artifacts}
    missing_pieces = [slot.title() for slot in ARTIFACT_SLOTS if slot not in by_slot]
    four_star = [
        slot.title()
        for slot in ARTIFACT_SLOTS
        if slot in by_slot and by_slot[slot].rarity < ARTIFACT_TARGET_RARITY
    ]
    under_levelled = [
        slot.title()
        for slot in ARTIFACT_SLOTS
        if slot in by_slot
        and by_slot[slot].rarity >= ARTIFACT_TARGET_RARITY
        and by_slot[slot].level < ARTIFACT_TARGET_LEVEL
    ]
    pieces_ok = not (missing_pieces or four_star or under_levelled)
    bad_slots: list[str] = []
    for slot in ("sands", "goblet", "circlet"):
        wanted = getattr(meta_char.main_stats, slot)
        allowed = {_normalize_stat(s) for s in wanted}
        # Say what to swap to, e.g. "Sands to ER" or "Goblet to HP% or Pyro DMG".
        fix = f"{slot.title()} to {' or '.join(wanted)}" if wanted else slot.title()
        equipped = by_slot.get(slot)
        if equipped is None:
            bad_slots.append(fix)
            continue
        actual = _normalize_stat(equipped.main_stat.name, value=equipped.main_stat.value)
        if actual not in allowed:
            bad_slots.append(fix)
    main_stats_ok = len(bad_slots) == 0

    stats_by_key = _stats_index(char.stats)
    raw_er_target = meta_char.stop_points.er_target
    er_refund = _ENERGY_REFUND_WEAPONS.get(_norm(char.weapon.name), 0.0)
    er_target = max(100.0, raw_er_target - er_refund)
    er_current = stats_by_key.get("energy recharge")
    if er_current is None:
        er_ok = er_target <= 100.0 + 1e-6
    else:
        er_ok = er_current + 1e-6 >= er_target

    failed_benchmarks: list[str] = []
    for bench in meta_char.stop_points.stat_benchmarks:
        raw_norm = _normalize_stat(bench.stat)
        bench_key = _normalize_benchmark_stat(bench.stat, min_value=bench.min_value)
        if bench_key == "energy recharge":
            # The ER target above already covers this, with weapon energy refunds applied.
            continue
        display_label = (
            _FLAT_PCT_TO_STAT[raw_norm][1]
            if raw_norm in _FLAT_PCT_TO_STAT and bench_key == _FLAT_PCT_TO_STAT[raw_norm][0]
            else bench.stat
        )
        actual_val = stats_by_key.get(bench_key)
        if actual_val is None:
            failed_benchmarks.append(f"{display_label} ?/{_format_num(bench.min_value)}")
            continue
        if actual_val + 1e-6 < bench.min_value:
            failed_benchmarks.append(
                f"{display_label} {_format_num(actual_val)}/{_format_num(bench.min_value)}"
            )
    benchmarks_ok = len(failed_benchmarks) == 0

    top_set_label = _format_set_option(meta_char)
    if not char.artifacts:
        summary = "No artifacts"
    else:
        parts = [
            "Set OK" if set_ok else f"Need {top_set_label}",
            "Main stats OK" if main_stats_ok else f"Fix {', '.join(bad_slots)}",
        ]
        if missing_pieces:
            parts.append(f"Equip {', '.join(missing_pieces)}")
        if four_star:
            parts.append(f"Replace 4★ {', '.join(four_star)} with 5★")
        if under_levelled:
            parts.append(f"Level {', '.join(under_levelled)} to +{ARTIFACT_TARGET_LEVEL}")
        if er_current is not None:
            parts.append(f"ER {round(er_current)}%/{round(er_target)}%")
        elif er_target > 100.0 + 1e-6:
            parts.append(f"ER ?/{round(er_target)}%")
        parts.extend(failed_benchmarks)
        summary = " · ".join(parts)

    return ArtifactCheckResult(
        set_ok=set_ok,
        main_stats_ok=main_stats_ok,
        er_ok=er_ok,
        benchmarks_ok=benchmarks_ok,
        er_current=er_current,
        er_target=er_target,
        summary=summary,
        matched_set=_format_set_pieces(matched_option) if matched_option is not None else "",
        pieces_ok=pieces_ok,
        needs_farming=not set_ok or not main_stats_ok or bool(missing_pieces or four_star),
    )


def _compute_readiness_score(
    char: CharacterSnapshot,
    *,
    in_meta: bool,
    target_level: int | None,
    target_talents: TalentTargets,
    artifact_check: ArtifactCheckResult,
) -> float:
    lv_target = target_level or TARGET_CHARACTER_LEVEL
    level_part = 0.25 * min(char.level / lv_target, 1.0)
    weapon_part = 0.20 * min(char.weapon.level / TARGET_WEAPON_LEVEL, 1.0)

    if char.talents is None:
        talent_progress = 0.0
    else:
        relevant = [
            (getattr(char.talents, slot), t)
            for slot in TALENT_SLOTS
            if (t := getattr(target_talents, slot)) is not None and t > 1
        ]
        if not relevant:
            talent_progress = 1.0
        else:
            talent_progress = sum(min(cur / tgt, 1.0) for cur, tgt in relevant) / len(relevant)
    talent_part = 0.30 * talent_progress

    if in_meta:
        # Stat targets are "perfect later", so they don't count towards readiness.
        artifact_score = (
            (0.10 if artifact_check.set_ok else 0.0)
            + (0.10 if artifact_check.main_stats_ok else 0.0)
            + (0.05 if artifact_check.pieces_ok else 0.0)
        )
    else:
        artifact_score = 0.25 if len(char.artifacts) >= 5 else 0.05 * len(char.artifacts)

    return min(max(level_part + weapon_part + talent_part + artifact_score, 0.0), 1.0)


def _resolve_targets_with_override(
    char: CharacterSnapshot,
    meta_char: MetaCharacter | None,
    slot_role: str | None,
    override: ManualCharacterOverride | None,
) -> tuple[int | None, TalentTargets]:
    auto_level, auto_talents = _autopilot_targets(char, meta_char, slot_role)
    if override is None:
        return auto_level, auto_talents
    eval_level = override.target_level if override.target_level is not None else auto_level
    resolved_talents: dict[str, int | None] = {}
    for slot in TALENT_SLOTS:
        ov_val = getattr(override.target_talents, slot)
        resolved_talents[slot] = ov_val if ov_val is not None else getattr(auto_talents, slot)
    return eval_level, TalentTargets(
        normal=resolved_talents["normal"],
        skill=resolved_talents["skill"],
        burst=resolved_talents["burst"],
    )


def _is_weapon_ready(
    char: CharacterSnapshot,
    valid_weapons: Sequence[MetaWeapon] = (),
) -> bool:
    if char.weapon.level < TARGET_WEAPON_LEVEL:
        return False
    if char.weapon.rarity < 3:
        return False
    if char.weapon.rarity == 3 and valid_weapons:
        allowed_names = {_norm_weapon(w.name) for w in valid_weapons}
        if _norm_weapon(char.weapon.name) not in allowed_names:
            return False
    return True


def _is_guaranteed_ready(
    char: CharacterSnapshot,
    eval_target_level: int | None,
    eval_target_talents: TalentTargets,
    valid_weapons: Sequence[MetaWeapon] = (),
) -> bool:
    if eval_target_level is None:
        return False
    if char.level < eval_target_level:
        return False
    if not _is_weapon_ready(char, valid_weapons):
        return False
    if char.talents is None:
        return False
    for slot in TALENT_SLOTS:
        target_val = getattr(eval_target_talents, slot)
        if target_val is not None and getattr(char.talents, slot) < target_val:
            return False
    return True


def _pick_team_icon(
    slots: Sequence[TeamSlotAssignment],
    roster_by_id: Mapping[int, CharacterSnapshot],
    ambr_data: AmbrData | None,
) -> str | None:
    dps_ids = [
        s.assigned_hoyo_id
        for s in slots
        if s.assigned_hoyo_id is not None and s.role == "On-Field DPS"
    ]
    all_ids = [s.assigned_hoyo_id for s in slots if s.assigned_hoyo_id is not None]
    for hid in [*dps_ids, *all_ids]:
        snap = roster_by_id.get(hid)
        if snap is not None and snap.icon:
            return snap.icon
        if ambr_data is not None and hid in ambr_data.avatars and ambr_data.avatars[hid].icon_url:
            return ambr_data.avatars[hid].icon_url
    return None


@dataclass(frozen=True)
class _CandidateTeam:
    team: MetaTeam
    slots: tuple[TeamSlotAssignment, ...]
    member_hoyo_ids: tuple[int, ...]
    exact_owned: int
    effective_owned: int
    missing_required: bool
    readiness_pct: int
    is_ready: bool
    meta_tier_sum: int
    composite_score: float
    notes: str
    icon_url: str | None
    account_potential: int = 0


# Account potential: how much of a team's full strength this account can reach once
# levels, talents and artifacts are done. Only what money and luck decide counts here:
# constellations, the equipped weapon and its refinement, and stand-ins. The numbers are
# judgment calls, not damage figures.
_POTENTIAL_DPS_WEIGHT = 0.4
_POTENTIAL_OTHER_WEIGHT = 0.2
# Cost of each key constellation the account lacks. C1 and C2 cost most because they're
# within reach; C3 to C5 are usually talent levels; C6 is rarely expected.
_MISSING_CONSTELLATION_COST: dict[int, float] = {
    1: 0.08,
    2: 0.08,
    3: 0.05,
    4: 0.05,
    5: 0.05,
    6: 0.06,
}
_MIN_CONSTELLATION_FACTOR = 0.7
_LISTED_WEAPON_STEP = 0.07
_MIN_LISTED_WEAPON_FACTOR = 0.8
_OFF_LIST_WEAPON_FACTOR: dict[int, float] = {5: 0.85, 4: 0.8, 3: 0.65}
_LOW_RARITY_WEAPON_FACTOR = 0.5
_NO_META_WEAPON_FACTOR = 0.85
_REFINEMENT_STEP = 0.0125
_SUBSTITUTE_FACTOR = 0.85
_REQUIRED_SUBSTITUTE_FACTOR = 0.7
# Meta rank still sets a team's ceiling, but only lightly: it's measured on accounts with
# every constellation and refinement, so the account's own reach should decide most.
_RANK_CEILING_STEP = 0.01
_MIN_RANK_CEILING = 0.7


def _weapon_potential(char: CharacterSnapshot, valid_weapons: Sequence[MetaWeapon]) -> float:
    if not valid_weapons:
        base = _NO_META_WEAPON_FACTOR
    else:
        names = [_norm_weapon(w.name) for w in valid_weapons]
        equipped = _norm_weapon(char.weapon.name)
        if equipped in names:
            base = max(_MIN_LISTED_WEAPON_FACTOR, 1.0 - _LISTED_WEAPON_STEP * names.index(equipped))
        else:
            base = _OFF_LIST_WEAPON_FACTOR.get(char.weapon.rarity, _LOW_RARITY_WEAPON_FACTOR)
    refinement = max(1, min(char.weapon.refinement, 5))
    return min(1.0, base + _REFINEMENT_STEP * (refinement - 1))


def _constellation_potential(char: CharacterSnapshot, meta_char: MetaCharacter | None) -> float:
    if meta_char is None:
        return 1.0
    missing = sum(
        _MISSING_CONSTELLATION_COST.get(c, 0.05)
        for c in meta_char.key_constellations
        if char.constellation < c
    )
    return max(_MIN_CONSTELLATION_FACTOR, 1.0 - missing)


def _account_potential(
    slots: Sequence[TeamSlotAssignment],
    roster_by_id: Mapping[int, CharacterSnapshot],
    meta_by_hoyo_id: Mapping[int, MetaCharacter | None],
    filtered_weapons_by_id: Mapping[
        int, tuple[tuple[MetaWeapon, ...], tuple[tuple[str, str], ...]]
    ],
) -> int:
    """Percent of the team's full strength this account's constellations and weapons reach."""
    total_weight = 0.0
    reached = 0.0
    for slot in slots:
        weight = _POTENTIAL_DPS_WEIGHT if slot.role == "On-Field DPS" else _POTENTIAL_OTHER_WEIGHT
        total_weight += weight
        hid = slot.assigned_hoyo_id
        if hid is None:
            continue
        char = roster_by_id[hid]
        mc = meta_by_hoyo_id.get(hid)
        valid_w = filtered_weapons_by_id[hid][0] if mc is not None else ()
        value = _weapon_potential(char, valid_w) * _constellation_potential(char, mc)
        if slot.is_substitute:
            value *= _REQUIRED_SUBSTITUTE_FACTOR if slot.required else _SUBSTITUTE_FACTOR
        reached += weight * value
    if total_weight <= 0:
        return 0
    return round(100.0 * reached / total_weight)


def _potential_strength(cand: _CandidateTeam) -> float:
    """Compares versions of a team on this account: a light rank ceiling times account reach."""
    ceiling = max(_MIN_RANK_CEILING, 1.0 - _RANK_CEILING_STEP * max(cand.team.rank - 1, 0))
    return ceiling * cand.account_potential


def _build_candidate_team(
    team: MetaTeam,
    roster: Sequence[CharacterSnapshot],
    roster_by_id: Mapping[int, CharacterSnapshot],
    meta_by_hoyo_id: Mapping[int, MetaCharacter | None],
    meta: MetaData,
    ambr_data: AmbrData | None,
    manual_overrides: Mapping[int, ManualCharacterOverride],
    intrinsic_art_by_id: Mapping[int, ArtifactCheckResult],
    filtered_weapons_by_id: Mapping[
        int, tuple[tuple[MetaWeapon, ...], tuple[tuple[str, str], ...]]
    ],
    *,
    excluded_hoyo_ids: AbstractSet[int] = frozenset(),
) -> _CandidateTeam | None:
    used_in_team: set[int] = set()
    blocked_ids: set[int] = set(excluded_hoyo_ids)
    assigned_slots: list[TeamSlotAssignment] = []
    member_hoyo_ids: list[int] = []
    exact_owned = 0
    effective_owned = 0
    optional_sub_count = 0
    required_sub_count = 0
    sub_notes: list[str] = []
    missing_notes: list[str] = []
    traveler_notes: list[str] = []
    key_cons_notes: list[str] = []

    for idx, slot in enumerate(team.slots):
        primary = _resolve_roster_character(
            slot.character, roster, excluded_ids=used_in_team | blocked_ids
        )
        if primary is not None:
            used_in_team.add(primary.hoyo_id)
            member_hoyo_ids.append(primary.hoyo_id)
            exact_owned += 1
            effective_owned += 1
            mc = meta_by_hoyo_id.get(primary.hoyo_id)
            in_meta = mc is not None
            assigned_slots.append(
                TeamSlotAssignment(
                    slot_index=idx,
                    requested_character=slot.character,
                    role=slot.role,
                    required=slot.required,
                    assigned_character=primary.name,
                    assigned_hoyo_id=primary.hoyo_id,
                    is_substitute=False,
                    substitutes_listed=slot.substitutes,
                    in_meta=in_meta,
                )
            )
            _, req_elem = _parse_traveler(slot.character)
            if req_elem is not None and primary.element.casefold() != req_elem.casefold():
                msg = f"Resonate Traveler to {req_elem}"
                if msg not in traveler_notes:
                    traveler_notes.append(msg)
            if mc is not None and mc.key_constellations:
                unmet = [c for c in mc.key_constellations if primary.constellation < c]
                if unmet:
                    key_cons_notes.append(
                        f"Key C{unmet[0]} {primary.name} (C{primary.constellation})"
                    )
            continue

        # A team is built around its main DPS, so that slot is never filled by someone else:
        # not when the DPS isn't owned, and not when another selected team already has them.
        primary_locked = slot.role == "On-Field DPS"

        sub_char: CharacterSnapshot | None = None
        sub_query = ""
        if not primary_locked:
            seen_cand_ids: set[int] = set()
            best_key: tuple[float, int, int] | None = None
            for sub_idx, sub_name in enumerate(slot.substitutes):
                cand = _resolve_roster_character(
                    sub_name, roster, excluded_ids=used_in_team | blocked_ids
                )
                if cand is None or cand.hoyo_id in seen_cand_ids:
                    continue
                seen_cand_ids.add(cand.hoyo_id)
                cand_mc = meta_by_hoyo_id.get(cand.hoyo_id)
                cand_tier = TIER_SCORES.get(cand_mc.tier, 0) if cand_mc is not None else 0
                eval_lv, eval_tal = _resolve_targets_with_override(
                    cand, cand_mc, slot.role, manual_overrides.get(cand.hoyo_id)
                )
                art = intrinsic_art_by_id[cand.hoyo_id]
                readiness = _compute_readiness_score(
                    cand,
                    in_meta=cand_mc is not None,
                    target_level=eval_lv,
                    target_talents=eval_tal,
                    artifact_check=art,
                )
                list_bonus = max(0.0, 0.25 - 0.10 * sub_idx)
                sub_score = 2.0 * readiness + 0.4 * cand_tier + list_bonus
                cand_key = (sub_score, -sub_idx, -cand.hoyo_id)
                if best_key is None or cand_key > best_key:
                    best_key = cand_key
                    sub_char = cand
                    sub_query = sub_name

        if sub_char is not None:
            used_in_team.add(sub_char.hoyo_id)
            member_hoyo_ids.append(sub_char.hoyo_id)
            effective_owned += 1
            if slot.required:
                required_sub_count += 1
            else:
                optional_sub_count += 1
            mc = meta_by_hoyo_id.get(sub_char.hoyo_id)
            in_meta = mc is not None
            assigned_slots.append(
                TeamSlotAssignment(
                    slot_index=idx,
                    requested_character=slot.character,
                    role=slot.role,
                    required=slot.required,
                    assigned_character=sub_char.name,
                    assigned_hoyo_id=sub_char.hoyo_id,
                    is_substitute=True,
                    substitutes_listed=slot.substitutes,
                    in_meta=in_meta,
                )
            )
            sub_notes.append(f"Sub: {sub_char.name} for {slot.character}")
            _, req_elem = _parse_traveler(sub_query)
            if req_elem is not None and sub_char.element.casefold() != req_elem.casefold():
                msg = f"Resonate Traveler to {req_elem}"
                if msg not in traveler_notes:
                    traveler_notes.append(msg)
            if mc is not None and mc.key_constellations:
                unmet = [c for c in mc.key_constellations if sub_char.constellation < c]
                if unmet:
                    key_cons_notes.append(
                        f"Key C{unmet[0]} {sub_char.name} (C{sub_char.constellation})"
                    )
        else:
            in_meta = _resolve_meta_by_name(slot.character, meta.characters) is not None
            assigned_slots.append(
                TeamSlotAssignment(
                    slot_index=idx,
                    requested_character=slot.character,
                    role=slot.role,
                    required=slot.required,
                    assigned_character=None,
                    assigned_hoyo_id=None,
                    is_substitute=False,
                    substitutes_listed=slot.substitutes,
                    in_meta=in_meta,
                )
            )
            if slot.substitutes:
                missing_notes.append(
                    f"Missing: {slot.character} ({slot.role}; subs: {', '.join(slot.substitutes)})"
                )
            else:
                missing_notes.append(f"Missing: {slot.character} ({slot.role})")

    if effective_owned < 3:
        return None

    slot_scores: list[float] = []
    slot_ready_flags: list[bool] = []
    meta_tier_sum = 0
    carry_investment_bonus = 0.0
    for assigned in assigned_slots:
        hid = assigned.assigned_hoyo_id
        if hid is None:
            slot_scores.append(0.0)
            slot_ready_flags.append(False)
            continue
        char = roster_by_id[hid]
        mc = meta_by_hoyo_id.get(hid)
        if mc is not None:
            meta_tier_sum += TIER_SCORES.get(mc.tier, 0)
        eval_lv, eval_tal = _resolve_targets_with_override(
            char, mc, assigned.role, manual_overrides.get(hid)
        )
        art = intrinsic_art_by_id[hid]
        slot_scores.append(
            _compute_readiness_score(
                char,
                in_meta=mc is not None,
                target_level=eval_lv,
                target_talents=eval_tal,
                artifact_check=art,
            )
        )
        valid_w = filtered_weapons_by_id[hid][0] if mc is not None else ()
        slot_ready_flags.append(
            _is_guaranteed_ready(char, eval_lv, eval_tal, valid_w) and art.is_ready
        )
        if assigned.role == "On-Field DPS":
            const_bonus = 2.0 * min(char.constellation, 2) if char.rarity >= 5 else 0.0
            sig_bonus = (
                2.0
                if valid_w
                and valid_w[0].rarity >= 5
                and _norm_weapon(char.weapon.name) == _norm_weapon(valid_w[0].name)
                else 0.0
            )
            carry_investment_bonus = max(carry_investment_bonus, min(const_bonus + sig_bonus, 6.0))

    readiness_pct = round(100.0 * sum(slot_scores) / 4.0)
    is_ready = effective_owned == 4 and all(slot_ready_flags)
    missing_required = any(
        s.assigned_hoyo_id is None and (s.required or s.role == "On-Field DPS")
        for s in assigned_slots
    )

    usage_score = _usage_score(team, meta.teams)
    rank_score = max(0.0, 10.0 - 0.30 * max(team.rank - 1, 0))
    tier_score = (meta_tier_sum / 20.0) * 10.0
    readiness_part = readiness_pct * 0.48
    near_complete_bonus = 6.0 if (readiness_pct >= 80 and meta_tier_sum >= 14) else 0.0
    sub_penalty = 4.0 * optional_sub_count + 8.0 * required_sub_count
    composite_score = (
        usage_score
        + rank_score
        + tier_score
        + readiness_part
        + near_complete_bonus
        + carry_investment_bonus
        - sub_penalty
    )

    note_parts = [
        *(n for n in (team.notes.strip(),) if n),
        *sub_notes,
        *missing_notes,
        *traveler_notes,
        *key_cons_notes,
    ]
    notes = " · ".join(note_parts)
    icon_url = _pick_team_icon(assigned_slots, roster_by_id, ambr_data)

    return _CandidateTeam(
        team=team,
        slots=tuple(assigned_slots),
        member_hoyo_ids=tuple(member_hoyo_ids),
        exact_owned=exact_owned,
        effective_owned=effective_owned,
        missing_required=missing_required,
        readiness_pct=readiness_pct,
        is_ready=is_ready,
        meta_tier_sum=meta_tier_sum,
        composite_score=composite_score,
        notes=notes,
        icon_url=icon_url,
        account_potential=_account_potential(
            assigned_slots, roster_by_id, meta_by_hoyo_id, filtered_weapons_by_id
        ),
    )


def _measured_usage_score(usage_pct: float) -> float:
    return min(math.sqrt(max(usage_pct, 0.0) / 15.0), 1.0) * 14.0


def _usage_score(team: MetaTeam, teams: Sequence[MetaTeam]) -> float:
    """Points for how much a team is played: from its usage, or from its rank when unknown.

    A team with no usage figure never scores above a measured team ranked ahead of it:
    "not measured" can't count as more popular than "measured, but rarely played".
    """
    if team.usage_pct is not None:
        return _measured_usage_score(team.usage_pct)
    by_rank = max(0.0, 11.0 - 0.35 * max(team.rank - 1, 0))
    ahead = [
        _measured_usage_score(other.usage_pct)
        for other in teams
        if other.usage_pct is not None and other.rank < team.rank
    ]
    return min([by_rank, *ahead])


def _main_dps_id(cand: _CandidateTeam) -> int | None:
    return next((s.assigned_hoyo_id for s in cand.slots if s.role == "On-Field DPS"), None)


def _required_slot_weakened(cand: _CandidateTeam) -> bool:
    """A required support slot is empty or held by a stand-in."""
    return any(
        s.required and s.role != "On-Field DPS" and (s.assigned_hoyo_id is None or s.is_substitute)
        for s in cand.slots
    )


def _hidden_team_keys(
    candidates: Sequence[_CandidateTeam], keep_keys: AbstractSet[str]
) -> frozenset[str]:
    """Teams not worth showing: no main DPS, a required slot nobody can fill, or a weaker version.

    A version with a required slot missing or filled by a stand-in is hidden when a stronger
    team with the same main DPS exists. Teams in ``keep_keys`` (active or pinned) always stay.
    """
    hidden = {c.team.key for c in candidates if c.missing_required and c.team.key not in keep_keys}
    fieldable = [c for c in candidates if c.team.key not in hidden]
    for cand in fieldable:
        if cand.team.key in keep_keys or not _required_slot_weakened(cand):
            continue
        dps = _main_dps_id(cand)
        strength = _potential_strength(cand)
        if any(
            other.team.key != cand.team.key
            and _main_dps_id(other) == dps
            and _potential_strength(other) > strength
            for other in fieldable
        ):
            hidden.add(cand.team.key)
    return frozenset(hidden)


def _rank_key(cand: _CandidateTeam) -> tuple[int, int, float, float, int, int, str]:
    usage = cand.team.usage_pct
    return (
        1 if cand.missing_required else 0,
        -cand.effective_owned,
        -round(cand.composite_score, 4),
        -(usage if usage is not None else -1.0),
        cand.team.rank,
        -cand.readiness_pct,
        cand.team.key,
    )


def _mode_bucket_phase1(mode: str) -> int:
    if mode == "abyss":
        return 0
    if mode == "general":
        return 1
    return 2


def _mode_bucket_phase2(mode: str) -> int:
    if mode in ("stygian", "theater"):
        return 0
    if mode == "general":
        return 1
    return 2


def recommend(
    roster: Sequence[CharacterSnapshot],
    meta: MetaData,
    *,
    ambr_data: AmbrData | None = None,
    manual_overrides: Mapping[int, ManualCharacterOverride] = MappingProxyType({}),
    forced_active_team_keys: AbstractSet[str] = frozenset(),
    forced_inactive_team_keys: AbstractSet[str] = frozenset(),
    satisfied_team_keys: AbstractSet[str] = frozenset(),
    locked_teams: Sequence[MetaTeam] = (),
) -> RecommendationPlan:
    """Match ``meta`` against ``roster`` and run progressive 2 -> 3 auto-pilot.

    A satisfied team is good enough for now: it isn't built, doesn't take one of the
    building slots, and keeps its characters to itself, so no other team may use them.
    Satisfied wins over a pin.

    ``locked_teams`` are the teams the last plan was building. With no pins, auto-pilot
    keeps them until both are built, even when the meta reshuffles: a team that changes
    every week never gets finished. A benched or satisfied team leaves the lock, and a
    locked team the meta no longer lists is still kept, as the last plan had it.
    """
    ordered_roster = sorted(roster, key=lambda c: (c.name.casefold(), c.hoyo_id))
    roster_by_id: dict[int, CharacterSnapshot] = {char.hoyo_id: char for char in ordered_roster}
    meta_by_hoyo_id: dict[int, MetaCharacter | None] = {}
    intrinsic_art_by_id: dict[int, ArtifactCheckResult] = {}

    exact_weapons, no_the_weapons = _build_weapon_index(ambr_data)
    filtered_weapons_by_id: dict[
        int, tuple[tuple[MetaWeapon, ...], tuple[tuple[str, str], ...]]
    ] = {}
    warnings: list[str] = []

    for char in ordered_roster:
        mc = _resolve_meta_character(char, meta.characters)
        meta_by_hoyo_id[char.hoyo_id] = mc
        if mc is not None:
            avatar = _resolve_ambr_avatar(
                hoyo_id=mc.hoyo_id or char.hoyo_id, name=char.name, ambr_data=ambr_data
            )
            char_weapon_type = avatar.weapon_type if avatar is not None else char.weapon_type
            valid_w, filtered_w, w_warns = _filter_weapons(
                mc, char_weapon_type, ambr_data, exact_weapons, no_the_weapons
            )
            filtered_weapons_by_id[char.hoyo_id] = (valid_w, filtered_w)
            warnings.extend(w_warns)

        intrinsic_art_by_id[char.hoyo_id] = _evaluate_artifacts(char, mc, in_team=mc is not None)

    def _build_raw(team_obj: MetaTeam, excluded_ids: AbstractSet[int]) -> _CandidateTeam | None:
        return _build_candidate_team(
            team_obj,
            ordered_roster,
            roster_by_id,
            meta_by_hoyo_id,
            meta,
            ambr_data,
            manual_overrides,
            intrinsic_art_by_id,
            filtered_weapons_by_id,
            excluded_hoyo_ids=excluded_ids,
        )

    # Satisfied teams first: they keep their characters, in meta order if two overlap.
    satisfied_cands: dict[str, _CandidateTeam] = {}
    locked_ids: set[int] = set()
    for team in meta.teams:
        if team.key not in satisfied_team_keys:
            continue
        cand = _build_raw(team, frozenset(locked_ids))
        if cand is not None:
            satisfied_cands[team.key] = cand
            locked_ids.update(cand.member_hoyo_ids)
    frozen_locked = frozenset(locked_ids)
    # Teams auto-pilot may not pick: benched by a pin, or satisfied.
    blocked_keys = frozenset(forced_inactive_team_keys) | frozenset(satisfied_cands)
    forced_active_team_keys = frozenset(forced_active_team_keys) - frozenset(satisfied_cands)

    def _build_team(
        team_obj: MetaTeam,
        *,
        excluded_ids: AbstractSet[int] = frozenset(),
    ) -> _CandidateTeam | None:
        if team_obj.key in satisfied_cands:
            return satisfied_cands[team_obj.key]
        return _build_raw(team_obj, frozenset(excluded_ids) | frozen_locked)

    candidates: list[_CandidateTeam] = []
    for team in meta.teams:
        cand = _build_team(team)
        if cand is not None:
            candidates.append(cand)

    candidates.sort(key=_rank_key)

    # Progressive auto-pilot selection
    initial_selected: list[_CandidateTeam] = []
    selected_keys: set[str] = set()
    used_hoyo_ids: set[int] = set(frozen_locked)

    for cand in candidates:
        if cand.team.key in forced_active_team_keys:
            initial_selected.append(cand)
            selected_keys.add(cand.team.key)
            used_hoyo_ids.update(cand.member_hoyo_ids)

    held_names: list[str] = []
    if len(initial_selected) == 0 and locked_teams:
        meta_by_key = {t.key: t for t in meta.teams}
        held: list[_CandidateTeam] = []
        held_ids: set[int] = set(frozen_locked)
        for locked in locked_teams[:ABYSS_TEAM_SLOTS]:
            if locked.key in blocked_keys:
                continue
            cand = _build_team(meta_by_key.get(locked.key, locked), excluded_ids=held_ids)
            if (
                cand is None
                or cand.effective_owned != 4
                or cand.missing_required
                or not held_ids.isdisjoint(cand.member_hoyo_ids)
            ):
                continue
            held.append(cand)
            held_ids.update(cand.member_hoyo_ids)
        # Once both are built the lock is done, and auto-pilot picks afresh.
        if held and not (len(held) == ABYSS_TEAM_SLOTS and all(c.is_ready for c in held)):
            known = {c.team.key for c in candidates}
            for cand in held:
                if cand.team.key not in known:
                    candidates.append(cand)
                initial_selected.append(cand)
                selected_keys.add(cand.team.key)
                used_hoyo_ids.update(cand.member_hoyo_ids)
                held_names.append(cand.team.name)
            candidates.sort(key=_rank_key)

    # When picking both Abyss teams without forced pins, optimize the pair jointly
    # while allowing dynamic substitute fallback on shared flex supports.
    if len(initial_selected) == 0:
        eligible_full = [
            cand
            for cand in candidates
            if cand.effective_owned == 4
            and not cand.missing_required
            and cand.team.key not in blocked_keys
        ]
        best_pair_key: tuple[int, int, float, str, str, str, str] | None = None
        best_pair: tuple[_CandidateTeam, _CandidateTeam] | None = None
        for cand_a in eligible_full:
            excluded_a = frozenset(cand_a.member_hoyo_ids)
            for cand_b_base in eligible_full:
                if cand_b_base.team.key == cand_a.team.key:
                    continue
                cand_b = _build_team(cand_b_base.team, excluded_ids=excluded_a)
                if (
                    cand_b is None
                    or cand_b.effective_owned != 4
                    or cand_b.missing_required
                    or not excluded_a.isdisjoint(cand_b.member_hoyo_ids)
                ):
                    continue
                bucket_a = _mode_bucket_phase1(cand_a.team.mode)
                bucket_b = _mode_bucket_phase1(cand_b.team.mode)
                pair_key = (
                    bucket_a + bucket_b,
                    max(bucket_a, bucket_b),
                    -round(cand_a.composite_score + cand_b.composite_score, 4),
                    min(cand_a.team.key, cand_b.team.key),
                    max(cand_a.team.key, cand_b.team.key),
                    cand_a.team.key,
                    cand_b.team.key,
                )
                if best_pair_key is None or pair_key < best_pair_key:
                    best_pair_key = pair_key
                    best_pair = (cand_a, cand_b)
        if best_pair is not None:
            ordered_pair = sorted(best_pair, key=_rank_key)
            for picked in ordered_pair:
                initial_selected.append(picked)
                selected_keys.add(picked.team.key)
                used_hoyo_ids.update(picked.member_hoyo_ids)

    for target_owned in (4, 3):
        while len(initial_selected) < ABYSS_TEAM_SLOTS:
            rebuilt_pool: list[_CandidateTeam] = []
            for base_cand in candidates:
                if base_cand.team.key in selected_keys or base_cand.team.key in blocked_keys:
                    continue
                rebuilt = _build_team(base_cand.team, excluded_ids=used_hoyo_ids)
                if (
                    rebuilt is not None
                    and rebuilt.effective_owned == target_owned
                    and not rebuilt.missing_required
                    and used_hoyo_ids.isdisjoint(rebuilt.member_hoyo_ids)
                ):
                    rebuilt_pool.append(rebuilt)
            if not rebuilt_pool:
                break
            rebuilt_pool.sort(key=lambda c: (_mode_bucket_phase1(c.team.mode), _rank_key(c)))
            picked = rebuilt_pool[0]
            initial_selected.append(picked)
            selected_keys.add(picked.team.key)
            used_hoyo_ids.update(picked.member_hoyo_ids)

    final_selected = list(initial_selected)
    expanded_to_three = False
    plan_notes: list[str] = []
    if held_names:
        plan_notes.append(
            f"Kept {' and '.join(held_names)} from the last plan: auto-pilot keeps its "
            "teams until both are built."
        )

    if len(initial_selected) == ABYSS_TEAM_SLOTS and all(t.is_ready for t in initial_selected):
        phase2_pool: list[_CandidateTeam] = []
        for base_cand in candidates:
            if base_cand.team.key in selected_keys or base_cand.team.key in blocked_keys:
                continue
            rebuilt = _build_team(base_cand.team, excluded_ids=used_hoyo_ids)
            if (
                rebuilt is not None
                and rebuilt.effective_owned == 4
                and not rebuilt.missing_required
                and used_hoyo_ids.isdisjoint(rebuilt.member_hoyo_ids)
            ):
                phase2_pool.append(rebuilt)
        if phase2_pool:
            phase2_pool.sort(key=lambda c: (_mode_bucket_phase2(c.team.mode), _rank_key(c)))
            third = phase2_pool[0]
            final_selected.append(third)
            selected_keys.add(third.team.key)
            used_hoyo_ids.update(third.member_hoyo_ids)
            expanded_to_three = True
            plan_notes.append(
                f"Expanded auto-pilot to 3rd team ({third.team.name}) "
                "as both initial teams are Ready."
            )

    final_by_key = {c.team.key: c for c in final_selected}
    candidates = sorted((final_by_key.get(c.team.key, c) for c in candidates), key=_rank_key)

    if len(final_selected) < ABYSS_TEAM_SLOTS and candidates:
        plan_notes.append(
            f"Only {len(final_selected)} non-overlapping team(s) available from owned roster."
        )
    for cand in satisfied_cands.values():
        plan_notes.append(
            f"{cand.team.name} is satisfied for now: not built, and its characters stay with it."
        )

    # Active character priority & role assignment in selection order
    active_priority: dict[int, int] = {}
    active_ids: set[int] = set()
    preferred_slot_role: dict[int, str] = {}
    next_priority = 1

    # Walk active teams first, then remaining ranked candidate teams for fallback slot roles
    for cand in [*final_selected, *candidates]:
        ordered_slots = sorted(
            (s for s in cand.slots if s.assigned_hoyo_id is not None),
            key=lambda s: (ROLE_PRIORITY.get(s.role, 9), s.slot_index),
        )
        for slot in ordered_slots:
            hid = slot.assigned_hoyo_id
            assert hid is not None
            preferred_slot_role.setdefault(hid, slot.role)

    for cand in final_selected:
        ordered_slots = sorted(
            (s for s in cand.slots if s.assigned_hoyo_id is not None),
            key=lambda s: (ROLE_PRIORITY.get(s.role, 9), s.slot_index),
        )
        for slot in ordered_slots:
            hid = slot.assigned_hoyo_id
            assert hid is not None
            if hid in active_ids:
                continue
            active_ids.add(hid)
            char = roster_by_id[hid]
            mc = meta_by_hoyo_id[hid]
            in_team = hid in preferred_slot_role
            art = _evaluate_artifacts(char, mc, in_team=in_team)
            eval_lv, eval_tal = _resolve_targets_with_override(
                char, mc, preferred_slot_role.get(hid), manual_overrides.get(hid)
            )
            valid_w = filtered_weapons_by_id[hid][0] if mc is not None else ()
            guaranteed = _is_guaranteed_ready(char, eval_lv, eval_tal, valid_w)
            if hid not in manual_overrides and not guaranteed:
                active_priority[hid] = next_priority
                next_priority += 1

    evaluations: list[CharacterEvaluation] = []
    for char in ordered_roster:
        hid = char.hoyo_id
        mc = meta_by_hoyo_id[hid]
        in_meta = mc is not None
        in_team = hid in preferred_slot_role
        slot_role = preferred_slot_role.get(hid)
        override = manual_overrides.get(hid)
        is_manual = override is not None

        if mc is not None:
            valid_w, filtered_w = filtered_weapons_by_id[hid]
            weapon_target = " / ".join(w.name for w in valid_w[:2]) + " (Lv 90)" if valid_w else ""
            recommended_set = _format_set_option(mc)
            meta_role: str | None = mc.role
            meta_tier: str | None = mc.tier
        else:
            valid_w = ()
            filtered_w = ()
            weapon_target = ""
            recommended_set = ""
            meta_role = None
            meta_tier = None

        eval_lv, eval_tal = _resolve_targets_with_override(char, mc, slot_role, override)
        art = _evaluate_artifacts(char, mc, in_team=in_team)
        weapon_ready = _is_weapon_ready(char, valid_w)
        guaranteed = _is_guaranteed_ready(char, eval_lv, eval_tal, valid_w)
        artifacts_ready = art.is_ready

        if guaranteed and artifacts_ready:
            build_status = "Ready"
        elif guaranteed and not artifacts_ready:
            build_status = "Needs Artifacts"
        elif hid in active_ids or (override is not None and override.building):
            build_status = "Building"
        else:
            build_status = "Queued"

        if is_manual:
            assert override is not None
            building = override.building
            priority = None
        elif hid in active_ids and build_status == "Building":
            building = True
            priority = active_priority[hid]
        else:
            building = False
            priority = None

        readiness_score = _compute_readiness_score(
            char,
            in_meta=in_meta,
            target_level=eval_lv,
            target_talents=eval_tal,
            artifact_check=art,
        )

        evaluations.append(
            CharacterEvaluation(
                hoyo_id=hid,
                name=char.name,
                in_meta=in_meta,
                meta_role=meta_role,
                meta_tier=meta_tier,
                build_status=build_status,
                build_check=art.summary,
                recommended_set=recommended_set,
                weapon_target=weapon_target,
                valid_weapons=valid_w,
                filtered_weapons=filtered_w,
                target_level=eval_lv,
                target_talents=eval_tal,
                weapon_level_ready=weapon_ready,
                guaranteed_ready=guaranteed,
                artifacts_ready=artifacts_ready,
                readiness_score=readiness_score,
                building=building,
                priority=priority,
                manual_override=is_manual,
                matched_set=art.matched_set,
                farm_artifacts=art.needs_farming,
            )
        )

    evaluations.sort(
        key=lambda e: (e.priority is None, e.priority or 0, not e.building, e.name, e.hoyo_id)
    )

    # Teams you can't field, and weaker versions of ones you can, stay out of the plan.
    # They were still used above to settle each character's role.
    hidden_keys = _hidden_team_keys(
        candidates,
        selected_keys
        | forced_active_team_keys
        | forced_inactive_team_keys
        | frozenset(satisfied_cands),
    )
    team_recs = tuple(
        TeamRecommendation(
            key=cand.team.key,
            name=cand.team.name,
            archetype=cand.team.archetype,
            mode=cand.team.mode,
            meta_rank=cand.team.rank,
            usage_pct=cand.team.usage_pct,
            meta_score_value=(
                cand.team.usage_pct if cand.team.usage_pct is not None else float(cand.team.rank)
            ),
            slots=cand.slots,
            member_hoyo_ids=cand.member_hoyo_ids,
            exact_owned=cand.exact_owned,
            effective_owned=cand.effective_owned,
            readiness_pct=cand.readiness_pct,
            is_ready=cand.is_ready,
            active=cand.team.key in selected_keys,
            notes=cand.notes,
            icon_url=cand.icon_url,
            account_potential=cand.account_potential,
            state=(
                TEAM_STATE_BUILDING
                if cand.team.key in selected_keys
                else TEAM_STATE_SATISFIED
                if cand.team.key in satisfied_cands
                else TEAM_STATE_BENCH
            ),
        )
        for cand in candidates
        if cand.team.key not in hidden_keys
    )

    return RecommendationPlan(
        teams=team_recs,
        characters=tuple(evaluations),
        active_team_keys=tuple(c.team.key for c in final_selected),
        expanded_to_three=expanded_to_three,
        warnings=tuple(warnings),
        notes=tuple(plan_notes),
    )
