"""Unit tests for the pure meta-to-roster recommendation engine (M9.1).

All fixtures use synthetic IDs/names (zero real UIDs, cookies, or nicknames).
"""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from gplanner.ambr.client import _read_cached as read_ambr_cache
from gplanner.meta.schema import (
    ArtifactSetOption,
    ArtifactSetPiece,
    MetaCharacter,
    MetaData,
    MetaMainStats,
    MetaSource,
    MetaStopPoints,
    MetaTeam,
    MetaTeamSlot,
    MetaWeapon,
    StatBenchmark,
    load_meta_file,
)
from gplanner.models import (
    AmbrAvatar,
    AmbrData,
    AmbrWeapon,
    ArtifactSnapshot,
    ArtifactStat,
    CharacterSnapshot,
    CharacterStat,
    Talents,
    TalentTargets,
    WeaponSnapshot,
)
from gplanner.planner.recommend import (
    ManualCharacterOverride,
    recommend,
)

NOW = datetime(2026, 12, 6, 6, 0, tzinfo=UTC)
ROOT = Path(__file__).parent.parent
CACHE_META = ROOT / ".cache" / "meta" / "7.2-2026w49" / "meta.json"
CACHE_AMBR = ROOT / ".cache" / "ambr" / "72f1"


DEFAULT_TALENT_TARGETS = TalentTargets(1, 8, 9)
DEFAULT_TALENTS = Talents(1, 8, 9)


def _source() -> tuple[MetaSource, ...]:
    return (
        MetaSource(
            name="Fixture Source",
            url="https://example.invalid/meta",
            kind="curated",
            fetched_at=NOW,
        ),
    )


def _meta_char(
    name: str,
    *,
    hoyo_id: int | None = None,
    tier: str = "S",
    role: str = "Support",
    key_constellations: tuple[int, ...] = (),
    talent_priority: tuple[str, ...] = ("burst", "skill"),
    talent_targets: TalentTargets = DEFAULT_TALENT_TARGETS,
    er_target: float = 160.0,
    target_level: int = 90,
    stat_benchmarks: tuple[StatBenchmark, ...] = (),
    recommended_sets: tuple[ArtifactSetOption, ...] | None = None,
    sands: tuple[str, ...] = ("Energy Recharge", "ATK%"),
    goblet: tuple[str, ...] = ("Pyro DMG Bonus",),
    circlet: tuple[str, ...] = ("CRIT Rate", "CRIT DMG"),
    ranked_weapons: tuple[MetaWeapon, ...] | None = None,
) -> MetaCharacter:
    return MetaCharacter(
        name=name,
        hoyo_id=hoyo_id,
        tier=tier,
        role=role,
        key_constellations=key_constellations,
        stop_points=MetaStopPoints(
            target_level=target_level,
            talent_priority=talent_priority,
            talent_targets=talent_targets,
            er_target=er_target,
            substat_targets=("Energy Recharge", "CRIT Rate"),
            stat_benchmarks=stat_benchmarks,
        ),
        recommended_sets=recommended_sets
        or (ArtifactSetOption(pieces=(ArtifactSetPiece("Noblesse Oblige", 4),)),),
        main_stats=MetaMainStats(sands=sands, goblet=goblet, circlet=circlet),
        ranked_weapons=ranked_weapons or (MetaWeapon(name="Favonius Sword", rarity=4, rank=1),),
    )


def _artifacts(
    set_name: str = "Noblesse Oblige",
    *,
    sands: tuple[str, str] = ("Energy Recharge", "51.8%"),
    goblet: tuple[str, str] = ("Pyro DMG Bonus", "46.6%"),
    circlet: tuple[str, str] = ("CRIT Rate", "31.1%"),
    set_overrides: dict[str, str] | None = None,
) -> tuple[ArtifactSnapshot, ...]:
    overrides = set_overrides or {}
    return (
        ArtifactSnapshot(
            1,
            "Flower",
            "Flower of Life",
            overrides.get("flower", set_name),
            5,
            20,
            ArtifactStat("HP", "4,780"),
            (),
        ),
        ArtifactSnapshot(
            2,
            "Plume",
            "Plume of Death",
            overrides.get("plume", set_name),
            5,
            20,
            ArtifactStat("ATK", "311"),
            (),
        ),
        ArtifactSnapshot(
            3,
            "Sands",
            "Sands of Eon",
            overrides.get("sands", set_name),
            5,
            20,
            ArtifactStat(*sands),
            (),
        ),
        ArtifactSnapshot(
            4,
            "Goblet",
            "Goblet of Eonothem",
            overrides.get("goblet", set_name),
            5,
            20,
            ArtifactStat(*goblet),
            (),
        ),
        ArtifactSnapshot(
            5,
            "Circlet",
            "Circlet of Logos",
            overrides.get("circlet", set_name),
            5,
            20,
            ArtifactStat(*circlet),
            (),
        ),
    )


def _snapshot(
    hoyo_id: int,
    name: str,
    *,
    element: str = "Pyro",
    weapon_type: str = "Sword",
    level: int = 90,
    constellation: int = 0,
    talents: Talents | None = DEFAULT_TALENTS,
    weapon_level: int = 90,
    weapon_rarity: int = 4,
    weapon_name: str = "Favonius Sword",
    artifacts: tuple[ArtifactSnapshot, ...] | None = None,
    stats: tuple[CharacterStat, ...] | None = None,
) -> CharacterSnapshot:
    return CharacterSnapshot(
        hoyo_id=hoyo_id,
        name=name,
        element=element,
        weapon_type=weapon_type,
        rarity=5,
        level=level,
        ascension=6 if level >= 80 else 4,
        ascension_ambiguous=False,
        constellation=constellation,
        talents=talents,
        weapon=WeaponSnapshot(
            hoyo_id=91000000 + (hoyo_id % 1000),
            name=weapon_name,
            rarity=weapon_rarity,
            level=weapon_level,
            ascension=6 if weapon_level >= 80 else 4,
            refinement=1,
        ),
        icon=f"https://example.invalid/avatar_{hoyo_id}.png",
        artifacts=_artifacts() if artifacts is None else artifacts,
        stats=(CharacterStat("Energy Recharge", "180.0%"),) if stats is None else stats,
    )


def _team(
    key: str,
    chars: tuple[str, str, str, str],
    *,
    mode: str = "abyss",
    rank: int = 1,
    usage_pct: float | None = 25.0,
    roles: tuple[str, str, str, str] = ("On-Field DPS", "Sub-DPS", "Support", "Sustain"),
    subs: tuple[tuple[str, ...], ...] = ((), (), (), ()),
    notes: str = "",
) -> MetaTeam:
    return MetaTeam(
        key=key,
        name=f"Team {key}",
        archetype="Fixture",
        rank=rank,
        usage_pct=usage_pct,
        mode=mode,
        slots=tuple(
            MetaTeamSlot(character=c, role=r, required=True, substitutes=s)
            for c, r, s in zip(chars, roles, subs, strict=True)
        ),
        notes=notes,
    )


def _meta(characters: tuple[MetaCharacter, ...], teams: tuple[MetaTeam, ...]) -> MetaData:
    return MetaData(
        schema_version=1,
        version="7.2-test",
        generated_at=NOW,
        game_version="7.2",
        sources=_source(),
        characters=characters,
        teams=teams,
    )


def test_module_purity_has_no_network_fs_env_or_notion_imports() -> None:
    path = ROOT / "src" / "gplanner" / "planner" / "recommend.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden_prefixes = (
        "aiohttp",
        "genshin",
        "notion_client",
        "os",
        "pathlib",
        "urllib",
        "requests",
        "httpx",
        "gplanner.notion",
        "gplanner.config",
        "gplanner.hoyolab",
        "gplanner.ambr",
    )
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    for mod in imported:
        assert not mod.startswith(forbidden_prefixes), f"Forbidden import in pure module: {mod}"


def test_name_alias_traveler_and_weapon_resolution() -> None:
    roster = (
        _snapshot(10000047, "Kaedehara Kazuha", element="Anemo", weapon_type="Sword"),
        _snapshot(10000005, "Traveler", element="Dendro", weapon_type="Sword"),
        _snapshot(10000058, "Yae Miko", element="Electro", weapon_type="Catalyst"),
        _snapshot(10000032, "Bennett", element="Pyro", weapon_type="Sword"),
    )
    meta = _meta(
        characters=(
            _meta_char("Kazuha", hoyo_id=None),
            _meta_char("Traveler (Pyro)", hoyo_id=10000005),
            _meta_char("Traveler (Dendro)", hoyo_id=None),
            _meta_char(
                "Yae",
                hoyo_id=None,
                ranked_weapons=(MetaWeapon("Widsith", rarity=4, rank=1),),
            ),
            _meta_char("Bennett", hoyo_id=10000032),
        ),
        teams=(
            _team("t-alias", ("Kazuha", "Cryo Traveler", "Miko", "Bennett")),
            _team("t-lumine", ("Kazuha", "Lumine", "Miko", "Bennett"), rank=2, usage_pct=10.0),
        ),
    )
    ambr = AmbrData(
        version="test",
        avatars={
            10000058: AmbrAvatar(
                10000058,
                "Yae Miko",
                "Electro",
                "Catalyst",
                5,
                "Inazuma",
                "https://example.invalid/y.png",
            ),
        },
        weapons={
            14402: AmbrWeapon(14402, "The Widsith", "Catalyst", 4, "https://example.invalid/w.png"),
        },
        artifact_sets={},
        domains_by_item={},
    )

    plan = recommend(roster, meta, ambr_data=ambr)
    by_id = {c.hoyo_id: c for c in plan.characters}

    assert by_id[10000047].in_meta is True
    assert by_id[10000058].in_meta is True
    # "Widsith" resolved to Catalyst "The Widsith", so it was NOT filtered for Catalyst user
    assert by_id[10000058].filtered_weapons == ()
    assert "Widsith" in by_id[10000058].weapon_target
    # Multi-element Traveler matched "Traveler (Dendro)" over "Traveler (Pyro)" despite hoyo_id
    assert by_id[10000005].in_meta is True

    t_alias = next(t for t in plan.teams if t.key == "t-alias")
    assert [s.assigned_hoyo_id for s in t_alias.slots] == [10000047, 10000005, 10000058, 10000032]
    assert "Resonate Traveler to Cryo" in t_alias.notes

    t_lumine = next(t for t in plan.teams if t.key == "t-lumine")
    assert t_lumine.slots[1].assigned_hoyo_id == 10000005
    assert "Resonate Traveler" not in t_lumine.notes


def test_traveler_falls_back_to_first_entry_when_element_not_in_meta() -> None:
    roster = (
        _snapshot(10000007, "Traveler", element="Geo", weapon_type="Sword"),
        _snapshot(10000032, "Bennett", element="Pyro", weapon_type="Sword"),
        _snapshot(10000025, "Xingqiu", element="Hydro", weapon_type="Sword"),
        _snapshot(10000023, "Xiangling", element="Pyro", weapon_type="Polearm"),
    )
    meta = _meta(
        characters=(
            _meta_char("Traveler (Pyro)", hoyo_id=None, tier="A"),
            _meta_char("Bennett", hoyo_id=10000032),
            _meta_char("Xingqiu", hoyo_id=10000025),
            _meta_char("Xiangling", hoyo_id=10000023),
        ),
        teams=(_team("t-aether", ("Aether", "Bennett", "Xingqiu", "Xiangling")),),
    )
    plan = recommend(roster, meta)
    trav = next(c for c in plan.characters if c.hoyo_id == 10000007)
    assert trav.in_meta is True
    assert trav.meta_tier == "A"
    assert plan.teams[0].slots[0].assigned_hoyo_id == 10000007


def test_weapon_class_filtering_and_empty_after_filter() -> None:
    roster = (
        _snapshot(9001, "Claymore User", weapon_type="Claymore"),
        _snapshot(9002, "Empty Weapon User", weapon_type="Bow"),
        _snapshot(9003, "Support A", weapon_type="Sword"),
        _snapshot(9004, "Support B", weapon_type="Catalyst"),
    )
    meta = _meta(
        characters=(
            _meta_char(
                "Claymore User",
                hoyo_id=9001,
                ranked_weapons=(
                    MetaWeapon("Staff of Homa", rarity=5, rank=1),  # Polearm mismatch
                    MetaWeapon("Wolf's Gravestone", rarity=5, rank=2),  # Claymore valid
                    MetaWeapon("Future Claymore", rarity=5, rank=3),  # Unknown in Ambr -> kept
                ),
            ),
            _meta_char(
                "Empty Weapon User",
                hoyo_id=9002,
                ranked_weapons=(MetaWeapon("Staff of Homa", rarity=5, rank=1),),
            ),
            _meta_char("Support A", hoyo_id=9003),
            _meta_char("Support B", hoyo_id=9004),
        ),
        teams=(_team("t1", ("Claymore User", "Empty Weapon User", "Support A", "Support B")),),
    )
    ambr = AmbrData(
        version="test",
        avatars={
            9001: AmbrAvatar(9001, "Claymore User", "Pyro", "Claymore", 5, None, ""),
            9002: AmbrAvatar(9002, "Empty Weapon User", "Cryo", "Bow", 5, None, ""),
        },
        weapons={
            13501: AmbrWeapon(13501, "Staff of Homa", "Polearm", 5, ""),
            12502: AmbrWeapon(12502, "Wolf's Gravestone", "Claymore", 5, ""),
        },
        artifact_sets={},
        domains_by_item={},
    )
    plan = recommend(roster, meta, ambr_data=ambr)
    by_id = {c.hoyo_id: c for c in plan.characters}

    assert [w.name for w in by_id[9001].valid_weapons] == ["Wolf's Gravestone", "Future Claymore"]
    assert len(by_id[9001].filtered_weapons) == 1
    assert by_id[9001].filtered_weapons[0][0] == "Staff of Homa"
    assert by_id[9001].weapon_target == "Wolf's Gravestone / Future Claymore (Lv 90)"

    assert by_id[9002].valid_weapons == ()
    assert by_id[9002].weapon_target == ""
    assert any("Staff of Homa" in w for w in plan.warnings)
    assert "Claymore User: ranked weapon 'Future Claymore' not found in AmbrData." in plan.warnings


def test_quote_stripped_weapon_resolution_for_the_catch() -> None:
    roster = (
        _snapshot(10000052, "Raiden Shogun", element="Electro", weapon_type="Polearm"),
        _snapshot(10000036, "Chongyun", element="Cryo", weapon_type="Claymore"),
        _snapshot(10000032, "Bennett", element="Pyro", weapon_type="Sword"),
        _snapshot(10000025, "Xingqiu", element="Hydro", weapon_type="Sword"),
    )
    meta = _meta(
        characters=(
            _meta_char(
                "Raiden Shogun",
                hoyo_id=10000052,
                ranked_weapons=(MetaWeapon("The Catch", rarity=4, rank=1),),
            ),
            _meta_char(
                "Chongyun",
                hoyo_id=10000036,
                ranked_weapons=(
                    MetaWeapon("The Catch", rarity=4, rank=1),
                    MetaWeapon("Wolf's Gravestone", rarity=5, rank=2),
                ),
            ),
            _meta_char("Bennett", hoyo_id=10000032),
            _meta_char("Xingqiu", hoyo_id=10000025),
        ),
        teams=(_team("t-catch", ("Raiden Shogun", "Chongyun", "Bennett", "Xingqiu")),),
    )
    ambr = AmbrData(
        version="test",
        avatars={
            10000052: AmbrAvatar(10000052, "Raiden Shogun", "Electro", "Polearm", 5, None, ""),
            10000036: AmbrAvatar(10000036, "Chongyun", "Cryo", "Claymore", 4, None, ""),
        },
        weapons={
            13415: AmbrWeapon(13415, '"The Catch"', "Polearm", 4, ""),
            12502: AmbrWeapon(12502, "Wolf's Gravestone", "Claymore", 5, ""),
        },
        artifact_sets={},
        domains_by_item={},
    )
    plan = recommend(roster, meta, ambr_data=ambr)
    by_id = {c.hoyo_id: c for c in plan.characters}

    assert by_id[10000052].filtered_weapons == ()
    assert "The Catch" in by_id[10000052].weapon_target
    assert not any("Raiden Shogun" in w for w in plan.warnings)

    assert [w.name for w in by_id[10000036].valid_weapons] == ["Wolf's Gravestone"]
    assert by_id[10000036].filtered_weapons == (("The Catch", "Polearm, expected Claymore"),)


def test_missing_meta_character_in_team_and_off_meta_bench() -> None:
    roster = (
        _snapshot(9001, "Carry", level=90, talents=Talents(8, 8, 8)),
        _snapshot(9002, "MissingMetaDPS", level=70, talents=Talents(2, 3, 4)),
        _snapshot(9003, "MissingMetaSupport", level=70, talents=Talents(1, 5, 5)),
        _snapshot(9004, "Healer", level=90, talents=Talents(1, 8, 9)),
        _snapshot(9005, "BenchChar", level=20, talents=Talents(1, 1, 1)),
    )
    meta = _meta(
        characters=(
            _meta_char(
                "Carry",
                hoyo_id=9001,
                role="On-Field DPS",
                talent_priority=("normal", "skill", "burst"),
                talent_targets=TalentTargets(9, 8, 8),
            ),
            _meta_char("Healer", hoyo_id=9004, role="Sustain"),
        ),
        teams=(
            _team(
                "t-missing-meta",
                ("Carry", "MissingMetaDPS", "MissingMetaSupport", "Healer"),
                roles=("On-Field DPS", "On-Field DPS", "Support", "Sustain"),
            ),
        ),
    )
    plan = recommend(roster, meta)
    by_id = {c.hoyo_id: c for c in plan.characters}

    # Missing-from-meta on-field DPS slot -> Lv 90, (8, 8, 8)
    assert by_id[9002].in_meta is False
    assert by_id[9002].target_level == 90
    assert by_id[9002].target_talents == TalentTargets(8, 8, 8)
    assert by_id[9002].build_check == "No meta build"
    assert by_id[9002].build_status == "Building"

    # Missing-from-meta non-DPS slot -> Lv 90, (1, 8, 8)
    assert by_id[9003].in_meta is False
    assert by_id[9003].target_level == 90
    assert by_id[9003].target_talents == TalentTargets(1, 8, 8)
    assert by_id[9003].build_check == "No meta build"
    assert by_id[9003].build_status == "Building"

    # Pure off-meta bench character -> None targets, Queued, empty build_check
    assert by_id[9005].in_meta is False
    assert by_id[9005].target_level is None
    assert by_id[9005].target_talents == TalentTargets(None, None, None)
    assert by_id[9005].build_check == ""
    assert by_id[9005].build_status == "Queued"

    team_slots = plan.teams[0].slots
    assert team_slots[1].in_meta is False
    assert team_slots[0].in_meta is True


def test_resin_efficient_talent_targets_and_upward_clamping() -> None:
    roster = (
        _snapshot(9001, "DpsCrown", level=80, talents=Talents(10, 6, 7)),
        _snapshot(9002, "SupportNormalLast", level=80, talents=Talents(2, 6, 6)),
        _snapshot(9003, "LowGuidePrio", level=80, talents=Talents(1, 4, 4)),
        _snapshot(9004, "Healer", level=90, talents=Talents(1, 9, 9)),
    )
    meta = _meta(
        characters=(
            _meta_char(
                "DpsCrown",
                hoyo_id=9001,
                role="On-Field DPS",
                talent_priority=("normal", "skill", "burst"),
                talent_targets=TalentTargets(10, 9, 10),
            ),
            _meta_char(
                "SupportNormalLast",
                hoyo_id=9002,
                role="Support",
                talent_priority=("burst", "skill", "normal"),
                talent_targets=TalentTargets(6, 8, 10),
            ),
            _meta_char(
                "LowGuidePrio",
                hoyo_id=9003,
                role="Sub-DPS",
                talent_priority=("skill", "burst"),
                talent_targets=TalentTargets(1, 6, 6),
            ),
            _meta_char("Healer", hoyo_id=9004, role="Sustain"),
        ),
        teams=(_team("t1", ("DpsCrown", "SupportNormalLast", "LowGuidePrio", "Healer")),),
    )
    plan = recommend(roster, meta)
    by_id = {c.hoyo_id: c for c in plan.characters}

    # DpsCrown: current normal=10 clamps upward to 10; burst=10 caps at 9
    assert by_id[9001].target_level == 90
    assert by_id[9001].target_talents == TalentTargets(10, 9, 9)

    # SupportNormalLast: normal<=6 and last in priority -> skipped (base 1), clamped >= current (2)
    assert by_id[9002].target_talents == TalentTargets(2, 8, 9)

    # LowGuidePrio: primary priority skill=6 bumped to MIN_PRIORITY_TALENT=8
    assert by_id[9003].target_talents == TalentTargets(1, 8, 6)


def test_artifact_stat_aliases_er_benchmarks_and_build_statuses() -> None:
    # Ready character using 2pc+2pc, stat aliases (CR, CD, ER, EM, Pyro DMG, HP%, trailing %)
    char_ready = _snapshot(
        9001,
        "AliasReady",
        level=90,
        weapon_level=90,
        talents=Talents(1, 9, 9),
        artifacts=_artifacts(
            sands=("Elemental Mastery", "187"),
            goblet=("Pyro DMG", "46.6%"),
            circlet=("CR", "31.1%"),
            set_overrides={
                "flower": "Crimson Witch of Flames",
                "plume": "Crimson Witch of Flames",
                "sands": "Gilded Dreams",
                "goblet": "Gilded Dreams",
                "circlet": "Wanderer's Troupe",
            },
        ),
        stats=(
            CharacterStat("Max HP", "22,500"),
            CharacterStat("Elemental Mastery", "820"),
            CharacterStat("Energy Recharge", "165.0%"),
        ),
    )
    # Needs Artifacts: guaranteed ready, but fails ER and EM benchmark + wrong goblet
    char_needs_art = _snapshot(
        9002,
        "NeedsArt",
        level=90,
        weapon_level=90,
        talents=Talents(1, 8, 9),
        artifacts=_artifacts(
            sands=("HP", "46.6%"),
            goblet=("DEF", "58.3%"),  # wrong!
            circlet=("HP", "4,780"),  # flat HP (not HP%) -> wrong!
        ),
        stats=(
            CharacterStat("Energy Recharge", "135.2%"),
            CharacterStat("Elemental Mastery", "650"),
        ),
    )
    # Partial stats without ER: er_ok=True and ER omitted from summary
    char_no_er_stat = _snapshot(
        9003,
        "PartialStats",
        level=90,
        weapon_level=90,
        talents=Talents(1, 8, 9),
        artifacts=_artifacts(),
        stats=(CharacterStat("ATK", "2,000"),),
    )
    # No artifacts at all on active team -> Building, summary "No artifacts"
    char_empty_art = _snapshot(
        9004,
        "NoArtBuilding",
        level=80,
        weapon_level=80,
        talents=Talents(1, 6, 6),
        artifacts=(),
        stats=(),
    )
    # Benched -> Queued
    char_queued = _snapshot(
        9005,
        "BenchMeta",
        level=50,
        weapon_level=50,
        talents=Talents(1, 2, 2),
        artifacts=(),
        stats=(),
    )

    meta = _meta(
        characters=(
            _meta_char(
                "AliasReady",
                hoyo_id=9001,
                er_target=160.0,
                stat_benchmarks=(
                    StatBenchmark("EM", 800.0),
                    StatBenchmark("HP", 20000.0),
                ),
                recommended_sets=(
                    ArtifactSetOption(
                        pieces=(
                            ArtifactSetPiece("Crimson Witch of Flames", 2),
                            ArtifactSetPiece("Gilded Dreams", 2),
                        )
                    ),
                ),
                sands=("EM",),
                goblet=("Pyro DMG Bonus",),
                circlet=("CRIT Rate%", "CD"),
            ),
            _meta_char(
                "NeedsArt",
                hoyo_id=9002,
                er_target=160.0,
                stat_benchmarks=(StatBenchmark("Elemental Mastery", 800.0),),
                sands=("HP%",),
                goblet=("Pyro DMG Bonus",),
                circlet=("HP%",),
            ),
            _meta_char("PartialStats", hoyo_id=9003, er_target=180.0),
            _meta_char("NoArtBuilding", hoyo_id=9004),
            _meta_char("BenchMeta", hoyo_id=9005),
        ),
        teams=(_team("t1", ("AliasReady", "NeedsArt", "PartialStats", "NoArtBuilding")),),
    )

    plan = recommend(
        (char_ready, char_needs_art, char_no_er_stat, char_empty_art, char_queued), meta
    )
    by_id = {c.hoyo_id: c for c in plan.characters}

    assert by_id[9001].build_status == "Ready"
    assert by_id[9001].artifacts_ready is True
    assert by_id[9001].build_check == "Set OK · Main stats OK · ER 165%/160%"

    assert by_id[9002].build_status == "Needs Artifacts"
    assert by_id[9002].guaranteed_ready is True
    assert by_id[9002].artifacts_ready is False
    # Each slot to fix says which main stat to swap to.
    assert "Fix Goblet to Pyro DMG Bonus, Circlet to HP%" in by_id[9002].build_check
    assert "ER 135%/160%" in by_id[9002].build_check
    assert "Elemental Mastery 650/800" in by_id[9002].build_check

    # An unknown ER is a stat target, "perfect later": it doesn't hold the build back.
    assert by_id[9003].build_status == "Ready"
    assert by_id[9003].artifacts_ready is True
    assert by_id[9003].build_check == "Set OK · Main stats OK · ER ?/180%"

    assert by_id[9004].build_status == "Building"
    assert by_id[9004].build_check == "No artifacts"

    assert by_id[9005].build_status == "Queued"
    assert by_id[9005].building is False


def test_progressive_autopilot_two_to_three_non_overlapping_teams() -> None:
    # 12 characters for 3 disjoint 4/4 teams, plus an overlapping team and a 3/4 team
    ready_chars = [
        _snapshot(9100 + i, f"Char{i}", level=90, weapon_level=90, talents=Talents(1, 9, 9))
        for i in range(1, 9)
    ]
    building_chars = [
        _snapshot(9100 + i, f"Char{i}", level=70, weapon_level=70, talents=Talents(1, 6, 6))
        for i in range(9, 13)
    ]
    meta_chars = tuple(_meta_char(f"Char{i}", hoyo_id=9100 + i) for i in range(1, 13))

    teams = (
        # Higher rank theater team, but Phase 1 prefers abyss first
        _team(
            "theater-top",
            ("Char9", "Char10", "Char11", "Char12"),
            mode="theater",
            rank=1,
            usage_pct=50.0,
        ),
        _team(
            "abyss-1", ("Char1", "Char2", "Char3", "Char4"), mode="abyss", rank=2, usage_pct=40.0
        ),
        # Overlaps Char1 -> must be skipped
        _team(
            "abyss-overlap",
            ("Char1", "Char5", "Char6", "Char7"),
            mode="abyss",
            rank=3,
            usage_pct=35.0,
        ),
        _team(
            "abyss-2", ("Char5", "Char6", "Char7", "Char8"), mode="abyss", rank=4, usage_pct=30.0
        ),
    )
    meta = _meta(meta_chars, teams)

    # Case A: Both abyss-1 and abyss-2 are Ready -> expands to 3rd team (theater-top)
    plan_expanded = recommend(ready_chars + building_chars, meta)
    assert plan_expanded.active_team_keys == ("abyss-1", "abyss-2", "theater-top")
    assert plan_expanded.expanded_to_three is True
    active_teams = [t for t in plan_expanded.teams if t.active]
    assert {t.key for t in active_teams} == {"abyss-1", "abyss-2", "theater-top"}
    abyss1 = next(t for t in plan_expanded.teams if t.key == "abyss-1")
    assert abyss1.is_ready is True
    assert abyss1.readiness_pct == 100

    # Building chars on 3rd team get contiguous priorities 1..4 in role order
    eval_by_id = {c.hoyo_id: c for c in plan_expanded.characters}
    assert [
        eval_by_id[9109].priority,
        eval_by_id[9110].priority,
        eval_by_id[9111].priority,
        eval_by_id[9112].priority,
    ] == [
        1,
        2,
        3,
        4,
    ]
    # Ready chars on abyss-1/2 are NOT marked Building
    assert eval_by_id[9101].building is False
    assert eval_by_id[9101].priority is None

    # Case B: Make Char8 not ready -> Phase 1 activates 2 Abyss teams, does NOT expand to 3rd
    not_ready_chars = list(ready_chars)
    not_ready_chars[7] = _snapshot(
        9108, "Char8", level=80, weapon_level=90, talents=Talents(1, 8, 9)
    )
    plan_two = recommend(not_ready_chars + building_chars, meta)
    assert plan_two.active_team_keys == ("abyss-1", "abyss-2")
    assert plan_two.expanded_to_three is False
    assert eval_by_id[9109].hoyo_id == 9109
    by_id_two = {c.hoyo_id: c for c in plan_two.characters}
    assert by_id_two[9108].priority == 1
    assert by_id_two[9109].building is False
    assert by_id_two[9109].build_status == "Queued"


def test_phase2_does_not_fall_back_to_three_of_four_team() -> None:
    ready_chars = tuple(
        _snapshot(9200 + i, f"R{i}", level=90, weapon_level=90, talents=Talents(1, 9, 9))
        for i in range(1, 12)  # 11 chars: 2 full 4/4 teams + 3/4 3rd team
    )
    meta_chars = tuple(_meta_char(f"R{i}", hoyo_id=9200 + i) for i in range(1, 13))
    stygian = _team("stygian-partial", ("R9", "R10", "R11", "R12"), mode="stygian", rank=3)
    # R12 is optional, so the 3/4 team is still fieldable and stays in the plan.
    stygian = MetaTeam(
        key=stygian.key,
        name=stygian.name,
        archetype=stygian.archetype,
        rank=stygian.rank,
        usage_pct=stygian.usage_pct,
        mode=stygian.mode,
        slots=(
            *stygian.slots[:3],
            MetaTeamSlot(character="R12", role="Sustain", required=False),
        ),
    )
    teams = (
        _team("abyss-a", ("R1", "R2", "R3", "R4"), mode="abyss", rank=1),
        _team("abyss-b", ("R5", "R6", "R7", "R8"), mode="abyss", rank=2),
        stygian,
    )
    plan = recommend(ready_chars, _meta(meta_chars, teams))
    assert plan.active_team_keys == ("abyss-a", "abyss-b")
    assert plan.expanded_to_three is False
    partial = next(t for t in plan.teams if t.key == "stygian-partial")
    assert partial.effective_owned == 3
    assert partial.active is False
    assert "Missing: R12 (Sustain)" in partial.notes


def test_manual_and_team_overrides_contiguous_priority_and_dedup() -> None:
    roster = tuple(
        _snapshot(9300 + i, f"U{i}", level=70, weapon_level=70, talents=Talents(1, 5, 5))
        for i in range(1, 10)
    )
    meta_chars = tuple(_meta_char(f"U{i}", hoyo_id=9300 + i) for i in range(1, 10))
    teams = (
        _team("t-forced-off", ("U1", "U2", "U3", "U4"), mode="abyss", rank=1, usage_pct=60.0),
        _team("t-forced-on-a", ("U1", "U5", "U6", "U7"), mode="general", rank=2, usage_pct=30.0),
        _team("t-forced-on-b", ("U1", "U8", "U9", "U2"), mode="general", rank=3, usage_pct=20.0),
    )
    overrides = {
        9305: ManualCharacterOverride(
            building=False, target_level=80
        ),  # active team member, manual
        9303: ManualCharacterOverride(
            building=True, target_level=90
        ),  # bench member forced building
    }
    plan = recommend(
        roster,
        _meta(meta_chars, teams),
        manual_overrides=overrides,
        forced_active_team_keys=frozenset({"t-forced-on-a", "t-forced-on-b"}),
        forced_inactive_team_keys=frozenset({"t-forced-off"}),
    )

    # Both forced-active teams are active (even with overlap on U1); t-forced-off is inactive
    assert plan.active_team_keys == ("t-forced-on-a", "t-forced-on-b")
    assert next(t for t in plan.teams if t.key == "t-forced-off").active is False

    by_id = {c.hoyo_id: c for c in plan.characters}
    # U5 (9305) is manual_override -> priority None, does NOT consume priority counter
    assert by_id[9305].manual_override is True
    assert by_id[9305].priority is None
    assert by_id[9305].target_level == 80

    # U1 (9301) is on both forced-active teams -> deduplicated, gets priority 1 once
    # Remaining non-manual active members U6, U7, U8, U9, U2 get contiguous 2..6
    non_manual_active_prios = sorted(c.priority for c in plan.characters if c.priority is not None)
    assert non_manual_active_prios == [1, 2, 3, 4, 5, 6]
    assert by_id[9301].priority == 1

    # U3 (9303) is bench with manual building=True
    assert by_id[9303].build_status == "Building"
    assert by_id[9303].building is True
    assert by_id[9303].priority is None


def test_readiness_pct_ignores_skipped_normal_attack() -> None:
    # Target talents (1, 9, 9); current (1, 1, 1) -> talent_progress = 1/9, not (1+1/9+1/9)/3
    char = _snapshot(
        9401,
        "SubDps",
        level=90,
        weapon_level=90,
        talents=Talents(1, 1, 1),
        artifacts=_artifacts(),
        stats=(CharacterStat("Energy Recharge", "180.0%"),),
    )
    other = tuple(
        _snapshot(9400 + i, f"Ready{i}", level=90, weapon_level=90, talents=Talents(1, 9, 9))
        for i in range(2, 5)
    )
    meta = _meta(
        characters=(
            _meta_char(
                "SubDps",
                hoyo_id=9401,
                role="Sub-DPS",
                talent_priority=("skill", "burst"),
                talent_targets=TalentTargets(1, 9, 9),
            ),
            *(_meta_char(f"Ready{i}", hoyo_id=9400 + i) for i in range(2, 5)),
        ),
        teams=(_team("t1", ("SubDps", "Ready2", "Ready3", "Ready4")),),
    )
    plan = recommend((char, *other), meta)
    sub = next(c for c in plan.characters if c.hoyo_id == 9401)
    # 0.25 (lv) + 0.20 (wpn) + 0.30 * (1/9) + 0.25 (art) = 0.7333...
    assert sub.readiness_score == pytest.approx(0.7 + 0.3 / 9.0, abs=1e-6)


def test_determinism_across_shuffled_roster_and_teams() -> None:
    roster = (
        _snapshot(9501, "Alpha", weapon_type="Sword", level=80, talents=Talents(1, 7, 7)),
        _snapshot(9502, "Beta", weapon_type="Bow", level=80, talents=Talents(1, 7, 7)),
        _snapshot(9503, "Gamma", weapon_type="Polearm", level=80, talents=Talents(1, 7, 7)),
        _snapshot(9504, "Delta", weapon_type="Catalyst", level=80, talents=Talents(1, 7, 7)),
        _snapshot(9505, "Epsilon", weapon_type="Claymore", level=80, talents=Talents(1, 7, 7)),
        _snapshot(9506, "Zeta", weapon_type="Sword", level=80, talents=Talents(1, 7, 7)),
        _snapshot(9507, "Eta", weapon_type="Bow", level=80, talents=Talents(1, 7, 7)),
        _snapshot(9508, "Theta", weapon_type="Catalyst", level=80, talents=Talents(1, 7, 7)),
    )
    meta_chars = (
        _meta_char(
            "Alpha",
            hoyo_id=9501,
            ranked_weapons=(
                MetaWeapon("Mismatched Polearm", rarity=5, rank=1),
                MetaWeapon("Favonius Sword", rarity=4, rank=2),
            ),
        ),
        _meta_char(
            "Beta",
            hoyo_id=9502,
            ranked_weapons=(
                MetaWeapon("Mismatched Polearm", rarity=5, rank=1),
                MetaWeapon("Favonius Warbow", rarity=4, rank=2),
            ),
        ),
        _meta_char("Gamma", hoyo_id=9503),
        _meta_char("Delta", hoyo_id=9504),
        _meta_char("Epsilon", hoyo_id=9505),
        _meta_char("Zeta", hoyo_id=9506),
        _meta_char("Eta", hoyo_id=9507),
        _meta_char("Theta", hoyo_id=9508),
    )
    teams = (
        _team("team-alpha", ("Alpha", "Beta", "Gamma", "Delta"), rank=1, usage_pct=None),
        _team("team-beta", ("Epsilon", "Zeta", "Eta", "Theta"), rank=1, usage_pct=None),
    )
    ambr = AmbrData(
        version="test",
        avatars={},
        weapons={
            13501: AmbrWeapon(13501, "Mismatched Polearm", "Polearm", 5, ""),
            11401: AmbrWeapon(11401, "Favonius Sword", "Sword", 4, ""),
            15401: AmbrWeapon(15401, "Favonius Warbow", "Bow", 4, ""),
        },
        artifact_sets={},
        domains_by_item={},
    )

    plan_forward = recommend(roster, _meta(meta_chars, teams), ambr_data=ambr)
    plan_reversed = recommend(
        tuple(reversed(roster)),
        _meta(tuple(reversed(meta_chars)), tuple(reversed(teams))),
        ambr_data=ambr,
    )

    assert len(plan_forward.warnings) >= 2
    assert plan_forward == plan_reversed


@pytest.mark.skipif(
    not CACHE_META.is_file() or not CACHE_AMBR.is_dir(),
    reason="Local .cache/meta/7.2-2026w49/meta.json or .cache/ambr/72f1/ not present",
)
def test_cached_meta_and_ambr_regression() -> None:
    meta = load_meta_file(CACHE_META)
    ambr = read_ambr_cache(CACHE_AMBR)

    # Build a synthetic scrubbed roster from Ambr avatars (avoiding duplicate Traveler IDs)
    synthetic_roster: list[CharacterSnapshot] = []
    seen_traveler = False
    for avatar in sorted(ambr.avatars.values(), key=lambda a: a.id):
        if avatar.id in (10000005, 10000007):
            if seen_traveler:
                continue
            seen_traveler = True
        synthetic_roster.append(
            _snapshot(
                avatar.id,
                avatar.name,
                element=avatar.element,
                weapon_type=avatar.weapon_type,
                level=80,
                weapon_level=80,
                talents=Talents(6, 8, 8),
                artifacts=(),
                stats=(),
            )
        )

    plan_a = recommend(synthetic_roster, meta, ambr_data=ambr)
    plan_b = recommend(synthetic_roster, meta, ambr_data=ambr)

    assert plan_a == plan_b  # strictly deterministic
    assert len(plan_a.characters) == len(synthetic_roster)
    assert len(plan_a.teams) >= 2
    assert len(plan_a.active_team_keys) == 2
    # Every active team has 4 non-overlapping members
    active_members = [hid for t in plan_a.teams if t.active for hid in t.member_hoyo_ids]
    assert len(active_members) == len(set(active_members)) == 8
    # Contiguous auto-pilot priorities starting at 1
    prios = sorted(c.priority for c in plan_a.characters if c.priority is not None)
    assert prios == list(range(1, len(prios) + 1))


def test_d07_team_playability_ranking_and_missing_required_rejection() -> None:
    roster = (
        _snapshot(9601, "DpsA", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9602, "SubA", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9603, "SupA", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9604, "DpsB", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9605, "SubB", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9606, "HealB", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
    )
    meta_chars = tuple(
        _meta_char(n, hoyo_id=hid)
        for hid, n in (
            (9601, "DpsA"),
            (9602, "SubA"),
            (9603, "SupA"),
            (9604, "DpsB"),
            (9605, "SubB"),
            (9606, "HealB"),
        )
    )
    # t-broken-req: higher rank & usage, missing required=True HealA
    t_broken_req = MetaTeam(
        key="t-broken-req",
        name="Broken Req",
        archetype="Test",
        rank=1,
        usage_pct=50.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("DpsA", "On-Field DPS", required=True),
            MetaTeamSlot("SubA", "Sub-DPS", required=True),
            MetaTeamSlot("SupA", "Support", required=True),
            MetaTeamSlot("MissingReq", "Sustain", required=True),
        ),
    )
    # t-broken-dps: missing On-Field DPS even when required=False
    t_broken_dps = MetaTeam(
        key="t-broken-dps",
        name="Broken DPS",
        archetype="Test",
        rank=2,
        usage_pct=45.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("MissingDPS", "On-Field DPS", required=False),
            MetaTeamSlot("SubA", "Sub-DPS", required=True),
            MetaTeamSlot("SupA", "Support", required=True),
            MetaTeamSlot("HealB", "Sustain", required=True),
        ),
    )
    # t-playable-flex: lower rank, missing required=False non-DPS slot -> playable 3/4!
    t_playable_flex = MetaTeam(
        key="t-playable-flex",
        name="Playable Flex",
        archetype="Test",
        rank=3,
        usage_pct=10.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("DpsB", "On-Field DPS", required=True),
            MetaTeamSlot("SubB", "Sub-DPS", required=True),
            MetaTeamSlot("MissingFlex", "Support", required=False),
            MetaTeamSlot("HealB", "Sustain", required=True),
        ),
    )
    plan = recommend(roster, _meta(meta_chars, (t_broken_req, t_broken_dps, t_playable_flex)))

    # The playable 3/4 team is picked. Teams missing their main DPS or a required slot can't
    # be fielded, so they're left out of plan.teams entirely.
    assert [t.key for t in plan.teams] == ["t-playable-flex"]
    assert plan.active_team_keys == ("t-playable-flex",)

    # A broken team can still be activated if explicitly pinned, and then it stays visible.
    pinned_plan = recommend(
        roster,
        _meta(meta_chars, (t_broken_req, t_playable_flex)),
        forced_active_team_keys=frozenset({"t-broken-req"}),
    )
    assert "t-broken-req" in pinned_plan.active_team_keys
    broken_req_rec = next(t for t in pinned_plan.teams if t.key == "t-broken-req")
    assert broken_req_rec.effective_owned == 3
    assert "Missing: MissingReq" in broken_req_rec.notes

    # A team pinned to the bench also stays visible, so the pin can be undone.
    benched_plan = recommend(
        roster,
        _meta(meta_chars, (t_broken_dps, t_playable_flex)),
        forced_inactive_team_keys=frozenset({"t-broken-dps"}),
    )
    assert {t.key for t in benched_plan.teams} == {"t-broken-dps", "t-playable-flex"}


def test_d14_missing_er_and_missing_stat_benchmarks() -> None:
    # Base ER=100% with er_target=100.0 and no ER stat -> er_ok=True
    char_base_er = _snapshot(
        9701,
        "BaseErCarry",
        level=90,
        weapon_level=90,
        talents=Talents(1, 8, 9),
        artifacts=_artifacts(),
        stats=(CharacterStat("ATK", "2,100"),),
    )
    # Missing ER with er_target=160.0 -> er_ok=False, "ER ?/160%"
    char_missing_er = _snapshot(
        9702,
        "NeedsEr",
        level=90,
        weapon_level=90,
        talents=Talents(1, 8, 9),
        artifacts=_artifacts(),
        stats=(CharacterStat("ATK", "1,800"),),
    )
    # Missing stat benchmark (EM) -> benchmarks_ok=False, "EM ?/800"
    char_missing_bench = _snapshot(
        9703,
        "NeedsEmBench",
        level=90,
        weapon_level=90,
        talents=Talents(1, 8, 9),
        artifacts=_artifacts(),
        stats=(CharacterStat("Energy Recharge", "170.0%"),),
    )
    char_sup = _snapshot(9704, "SupReady", level=90, weapon_level=90, talents=Talents(1, 8, 9))

    meta = _meta(
        characters=(
            _meta_char("BaseErCarry", hoyo_id=9701, er_target=100.0),
            _meta_char("NeedsEr", hoyo_id=9702, er_target=160.0),
            _meta_char(
                "NeedsEmBench",
                hoyo_id=9703,
                er_target=160.0,
                stat_benchmarks=(StatBenchmark("EM", 800.0),),
            ),
            _meta_char("SupReady", hoyo_id=9704, er_target=160.0),
        ),
        teams=(_team("t1", ("BaseErCarry", "NeedsEr", "NeedsEmBench", "SupReady")),),
    )
    plan = recommend((char_base_er, char_missing_er, char_missing_bench, char_sup), meta)
    by_id = {c.hoyo_id: c for c in plan.characters}

    assert by_id[9701].build_status == "Ready"
    assert by_id[9701].artifacts_ready is True
    assert by_id[9701].build_check == "Set OK · Main stats OK"

    # Missing ER or stat targets show in the check but are "perfect later".
    assert by_id[9702].build_status == "Ready"
    assert by_id[9702].artifacts_ready is True
    assert "ER ?/160%" in by_id[9702].build_check

    assert by_id[9703].build_status == "Ready"
    assert by_id[9703].artifacts_ready is True
    assert "EM ?/800" in by_id[9703].build_check


def test_d15_weapon_readiness_rarity_and_3star_whitelist() -> None:
    char_1star = _snapshot(
        9801,
        "PlaceholderOneStar",
        weapon_level=90,
        weapon_rarity=1,
        weapon_name="Dull Blade",
    )
    char_3star_unlisted = _snapshot(
        9802,
        "BadThreeStar",
        weapon_level=90,
        weapon_rarity=3,
        weapon_name="Cool Steel",
    )
    char_3star_valid = _snapshot(
        9803,
        "GoodThreeStar",
        weapon_level=90,
        weapon_rarity=3,
        weapon_name="Harbinger of Dawn",
    )
    char_3star_empty_valid = _snapshot(
        9804,
        "EmptyValidThreeStar",
        weapon_type="Bow",
        weapon_level=90,
        weapon_rarity=3,
        weapon_name="Slingshot",
    )
    meta = _meta(
        characters=(
            _meta_char("PlaceholderOneStar", hoyo_id=9801),
            _meta_char(
                "BadThreeStar",
                hoyo_id=9802,
                ranked_weapons=(MetaWeapon("Harbinger of Dawn", rarity=3, rank=1),),
            ),
            _meta_char(
                "GoodThreeStar",
                hoyo_id=9803,
                ranked_weapons=(MetaWeapon("Harbinger of Dawn", rarity=3, rank=1),),
            ),
            _meta_char(
                "EmptyValidThreeStar",
                hoyo_id=9804,
                ranked_weapons=(MetaWeapon("Staff of Homa", rarity=5, rank=1),),  # filtered out
            ),
        ),
        teams=(
            _team(
                "t1",
                ("PlaceholderOneStar", "BadThreeStar", "GoodThreeStar", "EmptyValidThreeStar"),
            ),
        ),
    )
    ambr = AmbrData(
        version="test",
        avatars={},
        weapons={
            13501: AmbrWeapon(13501, "Staff of Homa", "Polearm", 5, ""),
            11401: AmbrWeapon(11401, "Favonius Sword", "Sword", 4, ""),
            11302: AmbrWeapon(11302, "Harbinger of Dawn", "Sword", 3, ""),
        },
        artifact_sets={},
        domains_by_item={},
    )
    plan = recommend(
        (char_1star, char_3star_unlisted, char_3star_valid, char_3star_empty_valid),
        meta,
        ambr_data=ambr,
    )
    by_id = {c.hoyo_id: c for c in plan.characters}

    assert by_id[9801].weapon_level_ready is False
    assert by_id[9801].guaranteed_ready is False
    assert by_id[9801].build_status == "Building"

    assert by_id[9802].weapon_level_ready is False
    assert by_id[9802].guaranteed_ready is False
    assert by_id[9802].build_status == "Building"

    assert by_id[9803].weapon_level_ready is True
    assert by_id[9803].guaranteed_ready is True
    assert by_id[9803].build_status == "Ready"

    assert by_id[9804].valid_weapons == ()
    assert by_id[9804].weapon_level_ready is True
    assert by_id[9804].guaranteed_ready is True
    assert plan.teams[0].is_ready is False


def test_d16_autopilot_respects_meta_stop_point_target_level() -> None:
    roster = (
        _snapshot(9901, "Cap80Ready", level=80, weapon_level=90, talents=Talents(1, 8, 9)),
        _snapshot(9902, "Cap80Above", level=85, weapon_level=90, talents=Talents(1, 8, 9)),
        _snapshot(9903, "Cap80Below", level=70, weapon_level=90, talents=Talents(1, 8, 9)),
        _snapshot(9904, "Cap90", level=80, weapon_level=90, talents=Talents(1, 8, 9)),
    )
    meta = _meta(
        characters=(
            _meta_char("Cap80Ready", hoyo_id=9901, target_level=80),
            _meta_char("Cap80Above", hoyo_id=9902, target_level=80),
            _meta_char("Cap80Below", hoyo_id=9903, target_level=80),
            _meta_char("Cap90", hoyo_id=9904, target_level=90),
        ),
        teams=(_team("t1", ("Cap80Ready", "Cap80Above", "Cap80Below", "Cap90")),),
    )
    plan = recommend(roster, meta)
    by_id = {c.hoyo_id: c for c in plan.characters}

    assert by_id[9901].target_level == 80
    assert by_id[9901].guaranteed_ready is True
    assert by_id[9901].build_status == "Ready"

    assert by_id[9902].target_level == 85
    assert by_id[9902].guaranteed_ready is True

    assert by_id[9903].target_level == 80
    assert by_id[9903].guaranteed_ready is False
    assert by_id[9903].build_status == "Building"

    assert by_id[9904].target_level == 90
    assert by_id[9904].guaranteed_ready is False


def test_composite_scoring_prefers_strong_invested_team_over_weak_exact_team() -> None:
    # Low-meta exact 4/4 team (rank 14, 21.8% usage, Lv 1 placeholder carry) vs
    # high-meta, high-readiness team with 1 optional sub and C2R1 5* DPS.
    roster = (
        _snapshot(
            10000087,
            "Neuvillette",
            element="Hydro",
            weapon_type="Catalyst",
            level=90,
            constellation=2,
            talents=Talents(10, 8, 9),
            weapon_level=90,
            weapon_rarity=5,
            weapon_name="Tome of the Eternal Flow",
            artifacts=_artifacts(
                "Marechaussee Hunter",
                sands=("HP%", "46.6%"),
                goblet=("Hydro DMG Bonus", "46.6%"),
                circlet=("CRIT DMG", "62.2%"),
            ),
            stats=(CharacterStat("Energy Recharge", "117.0%"),),
        ),
        _snapshot(10000041, "Mona", element="Hydro", weapon_type="Catalyst", level=80),
        _snapshot(10000047, "Kaedehara Kazuha", element="Anemo", weapon_type="Sword", level=90),
        _snapshot(10000030, "Zhongli", element="Geo", weapon_type="Polearm", level=90),
        _snapshot(10000073, "Nahida", element="Dendro", weapon_type="Catalyst", level=80),
        _snapshot(10000025, "Xingqiu", element="Hydro", weapon_type="Sword", level=80),
        _snapshot(10000060, "Yelan", element="Hydro", weapon_type="Bow", level=80),
        _snapshot(
            10000065,
            "Kuki Shinobu",
            element="Electro",
            weapon_type="Sword",
            level=1,
            weapon_level=1,
            weapon_rarity=1,
            weapon_name="Dull Blade",
            talents=Talents(1, 1, 1),
            artifacts=(),
            stats=(),
        ),
    )
    meta_chars = (
        _meta_char(
            "Neuvillette",
            hoyo_id=10000087,
            tier="S",
            role="On-Field DPS",
            er_target=120.0,
            recommended_sets=(
                ArtifactSetOption(pieces=(ArtifactSetPiece("Marechaussee Hunter", 4),)),
            ),
            sands=("HP%",),
            goblet=("Hydro DMG Bonus",),
            circlet=("CRIT DMG", "CRIT Rate"),
            ranked_weapons=(MetaWeapon("Tome of the Eternal Flow", rarity=5, rank=1),),
        ),
        _meta_char("Furina", tier="S+", role="Sub-DPS"),
        _meta_char("Mona", hoyo_id=10000041, tier="A", role="Support"),
        _meta_char("Kaedehara Kazuha", hoyo_id=10000047, tier="S", role="Support"),
        _meta_char("Xilonen", tier="S+", role="Sustain"),
        _meta_char("Zhongli", hoyo_id=10000030, tier="S", role="Sustain"),
        _meta_char("Nahida", hoyo_id=10000073, tier="S", role="On-Field DPS"),
        _meta_char("Xingqiu", hoyo_id=10000025, tier="S", role="Sub-DPS"),
        _meta_char("Yelan", hoyo_id=10000060, tier="S", role="Sub-DPS"),
        _meta_char("Kuki Shinobu", hoyo_id=10000065, tier="A", role="Sustain"),
    )
    t_neuv = MetaTeam(
        key="neuv-hyper",
        name="Neuvillette Hypercarry",
        archetype="Hypercarry",
        rank=3,
        usage_pct=34.2,
        mode="abyss",
        slots=(
            MetaTeamSlot("Neuvillette", "On-Field DPS", required=True),
            MetaTeamSlot("Furina", "Sub-DPS", required=False, substitutes=("Mona",)),
            MetaTeamSlot("Kaedehara Kazuha", "Support", required=False),
            MetaTeamSlot("Xilonen", "Sustain", required=False, substitutes=("Zhongli",)),
        ),
    )
    t_nahida = MetaTeam(
        key="nahida-hb",
        name="Nahida Hyperbloom",
        archetype="Hyperbloom",
        rank=14,
        usage_pct=21.8,
        mode="abyss",
        slots=(
            MetaTeamSlot("Nahida", "On-Field DPS", required=True),
            MetaTeamSlot("Xingqiu", "Sub-DPS", required=True),
            MetaTeamSlot("Yelan", "Sub-DPS", required=False),
            MetaTeamSlot("Kuki Shinobu", "Sustain", required=True),
        ),
    )

    plan = recommend(roster, _meta(meta_chars, (t_nahida, t_neuv)))
    assert plan.teams[0].key == "neuv-hyper"
    assert plan.active_team_keys == ("neuv-hyper", "nahida-hb")

    # Energy-refunding signature weapon (Tome of the Eternal Flow: -15% ER) makes 117% >= 105%
    neuv = next(c for c in plan.characters if c.hoyo_id == 10000087)
    assert neuv.artifacts_ready is True
    assert neuv.build_check == "Set OK · Main stats OK · ER 117%/105%"
    assert neuv.build_status == "Ready"


def test_matched_set_names_the_meta_option_the_artifacts_satisfy() -> None:
    # Wearing a listed alternative passes the set check; the evaluation says which option
    # matched so the dashboard can show it next to the best-in-slot set.
    sets = (
        ArtifactSetOption(pieces=(ArtifactSetPiece("Noblesse Oblige", 4),)),
        ArtifactSetOption(pieces=(ArtifactSetPiece("Gladiator's Finale", 4),)),
    )
    roster = (
        _snapshot(9101, "AltSet", artifacts=_artifacts("Gladiator's Finale")),
        _snapshot(9102, "BisSet", artifacts=_artifacts("Noblesse Oblige")),
        _snapshot(9103, "OffSet", artifacts=_artifacts("Wanderer's Troupe")),
        _snapshot(9104, "NoSet", artifacts=()),
    )
    meta = _meta(
        characters=tuple(
            _meta_char(char.name, hoyo_id=char.hoyo_id, recommended_sets=sets) for char in roster
        ),
        teams=(_team("t1", ("AltSet", "BisSet", "OffSet", "NoSet")),),
    )

    by_id = {c.hoyo_id: c for c in recommend(roster, meta).characters}

    assert by_id[9101].build_check.startswith("Set OK")
    assert by_id[9101].matched_set == "4pc Gladiator's Finale"
    assert by_id[9101].recommended_set == "4pc Noblesse Oblige"
    assert by_id[9102].matched_set == "4pc Noblesse Oblige"
    assert by_id[9103].build_check.startswith("Need 4pc Noblesse Oblige")
    assert by_id[9103].matched_set == ""
    assert by_id[9104].matched_set == ""


def test_joint_pair_selection_reassigns_substitutes_and_protects_primary_dps() -> None:
    # Arlecchino Vaporize claims Yelan; Skirk Permafrost should dynamically fall back
    # to Mona instead of colliding on Yelan or falling back to a lower team.
    # Also, a second Arlecchino team must NOT substitute a different On-Field DPS once
    # Arlecchino is claimed by Team 1.
    roster = (
        _snapshot(9851, "Arlecchino", level=90, weapon_level=90, talents=Talents(10, 8, 6)),
        _snapshot(9852, "Yelan", level=90, weapon_level=90, talents=Talents(1, 9, 10)),
        _snapshot(9853, "Kaedehara Kazuha", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9854, "Bennett", level=90, weapon_level=90, talents=Talents(1, 6, 10)),
        _snapshot(9855, "Skirk", level=80, weapon_level=80, talents=Talents(4, 6, 6)),
        _snapshot(9856, "Escoffier", level=80, weapon_level=80, talents=Talents(1, 6, 6)),
        _snapshot(9857, "Mona", level=80, weapon_level=80, talents=Talents(1, 6, 8)),
        _snapshot(9858, "Rosaria", level=80, weapon_level=80, talents=Talents(1, 6, 8)),
        _snapshot(9859, "Gaming", level=70, weapon_level=70, talents=Talents(6, 6, 6)),
    )
    meta_chars = tuple(
        _meta_char(n, hoyo_id=hid, tier="S")
        for hid, n in (
            (9851, "Arlecchino"),
            (9852, "Yelan"),
            (9853, "Kaedehara Kazuha"),
            (9854, "Bennett"),
            (9855, "Skirk"),
            (9856, "Escoffier"),
            (9857, "Mona"),
            (9858, "Rosaria"),
            (9859, "Gaming"),
        )
    )
    t_arle_vape = MetaTeam(
        key="arle-vape",
        name="Arlecchino Vaporize",
        archetype="Vaporize",
        rank=1,
        usage_pct=35.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("Arlecchino", "On-Field DPS", required=True, substitutes=("Gaming",)),
            MetaTeamSlot("Yelan", "Sub-DPS", required=True),
            MetaTeamSlot("Kaedehara Kazuha", "Support", required=False),
            MetaTeamSlot("Bennett", "Sustain", required=True),
        ),
    )
    t_skirk = MetaTeam(
        key="skirk-freeze",
        name="Skirk Escoffier Permafrost",
        archetype="Freeze",
        rank=2,
        usage_pct=42.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("Skirk", "On-Field DPS", required=True),
            MetaTeamSlot("Escoffier", "Sub-DPS", required=True),
            MetaTeamSlot("Furina", "Sub-DPS", required=False, substitutes=("Yelan", "Mona")),
            MetaTeamSlot("Shenhe", "Support", required=False, substitutes=("Rosaria",)),
        ),
    )
    t_arle_alt = MetaTeam(
        key="arle-alt",
        name="Arlecchino Alt",
        archetype="Overload",
        rank=3,
        usage_pct=20.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("Arlecchino", "On-Field DPS", required=True, substitutes=("Gaming",)),
            MetaTeamSlot("Escoffier", "Sub-DPS", required=False),
            MetaTeamSlot("Mona", "Support", required=False),
            MetaTeamSlot("Rosaria", "Sustain", required=False),
        ),
    )

    plan_fwd = recommend(roster, _meta(meta_chars, (t_arle_vape, t_skirk, t_arle_alt)))
    plan_rev = recommend(
        tuple(reversed(roster)),
        _meta(tuple(reversed(meta_chars)), (t_arle_alt, t_skirk, t_arle_vape)),
    )
    assert plan_fwd == plan_rev
    assert set(plan_fwd.active_team_keys) == {"arle-vape", "skirk-freeze"}

    skirk_rec = next(t for t in plan_fwd.teams if t.key == "skirk-freeze")
    assert [s.assigned_character for s in skirk_rec.slots] == [
        "Skirk",
        "Escoffier",
        "Mona",
        "Rosaria",
    ]
    # Verify all 8 active team members are strictly disjoint
    active_ids = [hid for t in plan_fwd.teams if t.active for hid in t.member_hoyo_ids]
    assert len(active_ids) == len(set(active_ids)) == 8


def test_substitute_selection_prefers_more_ready_higher_tier_and_is_deterministic() -> None:
    artifacts_ready = _artifacts()
    roster = (
        _snapshot(9901, "Skirk", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9902, "Escoffier", level=90, weapon_level=90, talents=Talents(1, 9, 9)),
        _snapshot(9903, "Mona", level=80, weapon_level=80, talents=Talents(1, 6, 8)),
        _snapshot(
            9904,
            "Xingqiu",
            level=80,
            weapon_level=80,
            talents=Talents(1, 6, 6),
            artifacts=(),
            stats=(),
        ),
        _snapshot(
            9905,
            "Yelan",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 9),
            artifacts=artifacts_ready,
            stats=(CharacterStat("Energy Recharge", "180%"),),
        ),
        _snapshot(
            9906,
            "SubFirst",
            level=80,
            weapon_level=80,
            talents=Talents(1, 8, 9),
            artifacts=artifacts_ready,
            stats=(CharacterStat("Energy Recharge", "140%"),),
        ),
        _snapshot(
            9907,
            "SubSecond",
            level=80,
            weapon_level=80,
            talents=Talents(1, 8, 9),
            artifacts=artifacts_ready,
            stats=(CharacterStat("Energy Recharge", "140%"),),
        ),
    )
    meta_chars = (
        _meta_char("Skirk", hoyo_id=9901, tier="S"),
        _meta_char("Escoffier", hoyo_id=9902, tier="S"),
        _meta_char("Mona", hoyo_id=9903, tier="A"),
        _meta_char("Xingqiu", hoyo_id=9904, tier="A"),
        _meta_char("Yelan", hoyo_id=9905, tier="S"),
        _meta_char("Furina", tier="S+"),
        _meta_char("SubFirst", hoyo_id=9906, tier="A"),
        _meta_char("SubSecond", hoyo_id=9907, tier="A"),
        _meta_char("Zhongli", tier="S"),
    )
    t_skirk = MetaTeam(
        key="skirk-sub-choice",
        name="Skirk Freeze",
        archetype="Freeze",
        rank=1,
        usage_pct=20.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("Skirk", "On-Field DPS", required=True),
            MetaTeamSlot("Escoffier", "Sub-DPS", required=True),
            MetaTeamSlot("Furina", "Sub-DPS", required=False, substitutes=("Xingqiu", "Yelan")),
            MetaTeamSlot(
                "Zhongli", "Sustain", required=False, substitutes=("SubFirst", "SubSecond")
            ),
        ),
    )

    plan_a = recommend(roster, _meta(meta_chars, (t_skirk,)))
    plan_b = recommend(tuple(reversed(roster)), _meta(meta_chars, (t_skirk,)))
    assert plan_a == plan_b

    team = plan_a.teams[0]
    assert [s.assigned_character for s in team.slots] == [
        "Skirk",
        "Escoffier",
        "Yelan",
        "SubFirst",
    ]


def test_flat_threshold_benchmark_stat_mapping() -> None:
    valid_arts = _artifacts()
    roster = (
        _snapshot(
            9911,
            "HpPass",
            level=90,
            weapon_level=90,
            artifacts=valid_arts,
            stats=(CharacterStat("Max HP", "38,500"), CharacterStat("Energy Recharge", "130%")),
        ),
        _snapshot(
            9912,
            "HpFail",
            level=90,
            weapon_level=90,
            artifacts=valid_arts,
            stats=(CharacterStat("Max HP", "32,000"), CharacterStat("Energy Recharge", "130%")),
        ),
        _snapshot(
            9913,
            "AtkPass",
            level=90,
            weapon_level=90,
            artifacts=valid_arts,
            stats=(CharacterStat("ATK", "3,600"), CharacterStat("Energy Recharge", "130%")),
        ),
        _snapshot(
            9914,
            "AtkFail",
            level=90,
            weapon_level=90,
            artifacts=valid_arts,
            stats=(CharacterStat("ATK", "3,100"), CharacterStat("Energy Recharge", "130%")),
        ),
        _snapshot(
            9915,
            "DefPass",
            level=90,
            weapon_level=90,
            artifacts=valid_arts,
            stats=(CharacterStat("DEF", "2,600"), CharacterStat("Energy Recharge", "130%")),
        ),
        _snapshot(
            9916,
            "SmallPct",
            level=90,
            weapon_level=90,
            artifacts=valid_arts,
            stats=(CharacterStat("Max HP", "38,500"), CharacterStat("Energy Recharge", "130%")),
        ),
    )
    meta_chars = (
        _meta_char(
            "HpPass", hoyo_id=9911, er_target=120.0, stat_benchmarks=(StatBenchmark("HP%", 35000),)
        ),
        _meta_char(
            "HpFail", hoyo_id=9912, er_target=120.0, stat_benchmarks=(StatBenchmark("HP%", 35000),)
        ),
        _meta_char(
            "AtkPass", hoyo_id=9913, er_target=120.0, stat_benchmarks=(StatBenchmark("ATK%", 3500),)
        ),
        _meta_char(
            "AtkFail", hoyo_id=9914, er_target=120.0, stat_benchmarks=(StatBenchmark("ATK%", 3500),)
        ),
        _meta_char(
            "DefPass", hoyo_id=9915, er_target=120.0, stat_benchmarks=(StatBenchmark("DEF%", 2500),)
        ),
        _meta_char(
            "SmallPct", hoyo_id=9916, er_target=120.0, stat_benchmarks=(StatBenchmark("HP%", 50),)
        ),
    )
    team = _team("t-bench", ("HpPass", "AtkPass", "DefPass", "HpFail"))
    plan = recommend(roster, _meta(meta_chars, (team,)))
    by_name = {c.name: c for c in plan.characters}

    # Stat targets are "perfect later": shown in the check, never blocking "done for now".
    assert all(c.artifacts_ready for c in plan.characters)
    assert by_name["HpPass"].build_check == "Set OK · Main stats OK · ER 130%/120%"
    assert "HP 32000/35000" in by_name["HpFail"].build_check

    assert by_name["AtkPass"].build_check == "Set OK · Main stats OK · ER 130%/120%"
    assert "ATK 3100/3500" in by_name["AtkFail"].build_check

    assert by_name["DefPass"].build_check == "Set OK · Main stats OK · ER 130%/120%"

    # Small % threshold (< 1000) must NOT be remapped to flat Max HP
    assert "HP% ?/50" in by_name["SmallPct"].build_check


def test_near_complete_strong_teams_beat_unfinished_high_usage_until_ready() -> None:
    ready_arts = _artifacts()
    # Team 1: Arlecchino Vaporize (S/S+ near-complete, usage_pct=None)
    # Team 2: Neuvillette Hypercarry (C2+Sig, ~85% ready, usage_pct=0.41)
    # Team 3: Skirk Freeze (Rank 2, high usage_pct=4.5, unfinished Escoffier Lv40 -> ~69%)
    # Phase 1 should pick Arlecchino + Neuvillette; once both are Ready, Phase 2 activates Skirk.
    neuv_arts = _artifacts(
        sands=("HP%", "46.6%"),
        goblet=("Hydro DMG Bonus", "46.6%"),
        circlet=("CRIT DMG", "62.2%"),
    )
    roster_unfinished = (
        _snapshot(
            9921,
            "Arlecchino",
            level=90,
            constellation=1,
            weapon_level=90,
            weapon_rarity=5,
            weapon_name="Crimson Moon's Semblance",
            talents=Talents(10, 8, 9),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "130%"),),
        ),
        _snapshot(
            9922,
            "Yelan",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 10),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "185%"),),
        ),
        _snapshot(
            9923,
            "Kaedehara Kazuha",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 9),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "165%"),),
        ),
        _snapshot(
            9924,
            "Bennett",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 10),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "200%"),),
        ),
        _snapshot(
            9925,
            "Neuvillette",
            level=90,
            constellation=2,
            weapon_level=90,
            weapon_rarity=5,
            weapon_name="Tome of the Eternal Flow",
            talents=Talents(10, 8, 9),
            artifacts=neuv_arts,
            stats=(CharacterStat("Energy Recharge", "125%"),),
        ),
        _snapshot(
            9926,
            "Mona",
            level=80,
            weapon_level=80,
            talents=Talents(1, 6, 8),
            artifacts=(),
            stats=(),
        ),
        _snapshot(
            9927,
            "Zhongli",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 9),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "150%"),),
        ),
        _snapshot(
            9928,
            "Fischl",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 9),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "130%"),),
        ),
        _snapshot(
            9933,
            "Sucrose",
            level=80,
            weapon_level=80,
            talents=Talents(1, 6, 8),
            artifacts=(),
            stats=(),
        ),
        _snapshot(
            9929,
            "Skirk",
            level=80,
            weapon_level=80,
            talents=Talents(4, 6, 6),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "120%"),),
        ),
        _snapshot(
            9930,
            "Escoffier",
            level=40,
            weapon_level=80,
            talents=Talents(1, 1, 1),
            artifacts=(),
            stats=(),
        ),
        _snapshot(
            9931,
            "Rosaria",
            level=80,
            weapon_level=80,
            talents=Talents(1, 6, 8),
            artifacts=(),
            stats=(),
        ),
        _snapshot(
            9932,
            "Xingqiu",
            level=80,
            weapon_level=80,
            talents=Talents(1, 6, 8),
            artifacts=(),
            stats=(),
        ),
    )

    meta_chars = (
        _meta_char(
            "Arlecchino",
            hoyo_id=9921,
            tier="S",
            role="On-Field DPS",
            er_target=100.0,
            ranked_weapons=(MetaWeapon("Crimson Moon's Semblance", rarity=5, rank=1),),
        ),
        _meta_char("Yelan", hoyo_id=9922, tier="S", er_target=180.0),
        _meta_char("Kaedehara Kazuha", hoyo_id=9923, tier="S", er_target=160.0),
        _meta_char("Bennett", hoyo_id=9924, tier="S+", er_target=180.0),
        _meta_char(
            "Neuvillette",
            hoyo_id=9925,
            tier="S",
            role="On-Field DPS",
            er_target=120.0,
            sands=("HP%",),
            goblet=("Hydro DMG Bonus",),
            circlet=("CRIT DMG",),
            ranked_weapons=(MetaWeapon("Tome of the Eternal Flow", rarity=5, rank=1),),
        ),
        _meta_char("Mona", hoyo_id=9926, tier="A", er_target=160.0),
        _meta_char("Zhongli", hoyo_id=9927, tier="S", er_target=130.0),
        _meta_char("Fischl", hoyo_id=9928, tier="S", er_target=120.0),
        _meta_char("Sucrose", hoyo_id=9933, tier="S+", er_target=160.0),
        _meta_char("Skirk", hoyo_id=9929, tier="S", role="On-Field DPS", er_target=120.0),
        _meta_char("Escoffier", hoyo_id=9930, tier="S", er_target=160.0),
        _meta_char("Rosaria", hoyo_id=9931, tier="B", er_target=150.0),
        _meta_char("Xingqiu", hoyo_id=9932, tier="A", er_target=180.0),
        _meta_char("Furina", tier="S+", er_target=160.0),
        _meta_char("Xilonen", tier="S+", er_target=160.0),
    )

    t_arle = MetaTeam(
        key="arle-vape",
        name="Arlecchino Vaporize",
        archetype="Vaporize",
        rank=6,
        usage_pct=None,
        mode="abyss",
        slots=(
            MetaTeamSlot("Arlecchino", "On-Field DPS", required=True),
            MetaTeamSlot("Yelan", "Sub-DPS", required=False),
            MetaTeamSlot("Kaedehara Kazuha", "Support", required=False),
            MetaTeamSlot("Bennett", "Sustain", required=True),
        ),
    )
    t_neuv = MetaTeam(
        key="neuv-hyper",
        name="Neuvillette Hypercarry",
        archetype="Hypercarry",
        rank=10,
        usage_pct=0.41,
        mode="abyss",
        slots=(
            MetaTeamSlot("Neuvillette", "On-Field DPS", required=True),
            MetaTeamSlot("Furina", "Sub-DPS", required=False, substitutes=("Fischl",)),
            MetaTeamSlot("Kaedehara Kazuha", "Support", required=False, substitutes=("Sucrose",)),
            MetaTeamSlot("Xilonen", "Sustain", required=False, substitutes=("Zhongli",)),
        ),
    )
    t_skirk = MetaTeam(
        key="skirk-freeze",
        name="Skirk Freeze Burst",
        archetype="Freeze",
        rank=2,
        usage_pct=4.5,
        mode="abyss",
        slots=(
            MetaTeamSlot("Skirk", "On-Field DPS", required=True),
            MetaTeamSlot("Escoffier", "Sub-DPS", required=True),
            MetaTeamSlot("Furina", "Sub-DPS", required=False, substitutes=("Mona",)),
            MetaTeamSlot("Rosaria", "Support", required=False, substitutes=("Xingqiu",)),
        ),
    )

    plan_p1 = recommend(roster_unfinished, _meta(meta_chars, (t_skirk, t_neuv, t_arle)))
    assert set(plan_p1.active_team_keys) == {"arle-vape", "neuv-hyper"}

    # Once Arlecchino Vaporize and Neuvillette's active members are Ready,
    # Phase 2 automatically activates Skirk Freeze as Team 3.
    ready_sucrose_roster = tuple(
        _snapshot(
            9933,
            "Sucrose",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=ready_arts,
            stats=(CharacterStat("Energy Recharge", "180%"),),
        )
        if c.hoyo_id == 9933
        else c
        for c in roster_unfinished
    )
    plan_p2 = recommend(ready_sucrose_roster, _meta(meta_chars, (t_skirk, t_neuv, t_arle)))
    assert set(plan_p2.active_team_keys) == {"arle-vape", "neuv-hyper", "skirk-freeze"}


def test_usage_pct_null_does_not_unfairly_outscore_top_usage_team() -> None:
    arts = _artifacts()
    roster = (
        _snapshot(
            9941,
            "CarryA",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9942,
            "SupA1",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9943,
            "SupA2",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9944,
            "SupA3",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9945,
            "CarryB",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9946,
            "SupB1",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9947,
            "SupB2",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9948,
            "SupB3",
            level=90,
            weapon_level=90,
            talents=Talents(1, 8, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
    )
    meta_chars = tuple(
        _meta_char(n, hoyo_id=hid, tier="S")
        for hid, n in (
            (9941, "CarryA"),
            (9942, "SupA1"),
            (9943, "SupA2"),
            (9944, "SupA3"),
            (9945, "CarryB"),
            (9946, "SupB1"),
            (9947, "SupB2"),
            (9948, "SupB3"),
        )
    )
    t_top_usage = MetaTeam(
        key="top-usage",
        name="Top Usage",
        archetype="Meta",
        rank=1,
        usage_pct=15.0,
        mode="abyss",
        slots=(
            MetaTeamSlot("CarryA", "On-Field DPS", required=True),
            MetaTeamSlot("SupA1", "Sub-DPS", required=True),
            MetaTeamSlot("SupA2", "Support", required=True),
            MetaTeamSlot("SupA3", "Sustain", required=True),
        ),
    )
    t_null_guide = MetaTeam(
        key="null-guide",
        name="Null Guide",
        archetype="Guide",
        rank=2,
        usage_pct=None,
        mode="abyss",
        slots=(
            MetaTeamSlot("CarryB", "On-Field DPS", required=True),
            MetaTeamSlot("SupB1", "Sub-DPS", required=True),
            MetaTeamSlot("SupB2", "Support", required=True),
            MetaTeamSlot("SupB3", "Sustain", required=True),
        ),
    )
    plan = recommend(roster, _meta(meta_chars, (t_null_guide, t_top_usage)))
    assert plan.teams[0].key == "top-usage"


def test_weak_bc_team_does_not_get_near_complete_bonus_over_invested_s_team() -> None:
    arts = _artifacts()
    roster = (
        _snapshot(
            9951,
            "WeakCarry",
            level=90,
            weapon_level=90,
            talents=Talents(9, 9, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9952,
            "WeakSup1",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9953,
            "WeakSup2",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9954,
            "WeakSup3",
            level=90,
            weapon_level=90,
            talents=Talents(1, 9, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9955,
            "StrongCarry",
            level=90,
            constellation=2,
            weapon_level=90,
            weapon_rarity=5,
            weapon_name="Signature Sword",
            talents=Talents(9, 9, 9),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9956,
            "StrongSup1",
            level=85,
            weapon_level=80,
            talents=Talents(1, 8, 8),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9957,
            "StrongSup2",
            level=85,
            weapon_level=80,
            talents=Talents(1, 8, 8),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
        _snapshot(
            9958,
            "StrongSup3",
            level=85,
            weapon_level=80,
            talents=Talents(1, 8, 8),
            artifacts=arts,
            stats=(CharacterStat("Energy Recharge", "160%"),),
        ),
    )
    # Weak team has B/C/B/B (meta_tier_sum = 7 < 14 -> NO near_complete_bonus);
    # Strong team has S+/S/S/S (meta_tier_sum = 17 >= 14).
    meta_chars = (
        _meta_char("WeakCarry", hoyo_id=9951, tier="B"),
        _meta_char("WeakSup1", hoyo_id=9952, tier="C"),
        _meta_char("WeakSup2", hoyo_id=9953, tier="B"),
        _meta_char("WeakSup3", hoyo_id=9954, tier="B"),
        _meta_char(
            "StrongCarry",
            hoyo_id=9955,
            tier="S+",
            ranked_weapons=(MetaWeapon("Signature Sword", rarity=5, rank=1),),
        ),
        _meta_char("StrongSup1", hoyo_id=9956, tier="S"),
        _meta_char("StrongSup2", hoyo_id=9957, tier="S"),
        _meta_char("StrongSup3", hoyo_id=9958, tier="S"),
    )
    t_weak = MetaTeam(
        key="weak-bc",
        name="Weak B/C",
        archetype="Hyper",
        rank=18,
        usage_pct=0.05,
        mode="abyss",
        slots=(
            MetaTeamSlot("WeakCarry", "On-Field DPS", required=True),
            MetaTeamSlot("WeakSup1", "Sub-DPS", required=True),
            MetaTeamSlot("WeakSup2", "Support", required=True),
            MetaTeamSlot("WeakSup3", "Sustain", required=True),
        ),
    )
    t_strong = MetaTeam(
        key="strong-s",
        name="Strong S+",
        archetype="Meta",
        rank=4,
        usage_pct=3.5,
        mode="abyss",
        slots=(
            MetaTeamSlot("StrongCarry", "On-Field DPS", required=True),
            MetaTeamSlot("StrongSup1", "Sub-DPS", required=True),
            MetaTeamSlot("StrongSup2", "Support", required=True),
            MetaTeamSlot("StrongSup3", "Sustain", required=True),
        ),
    )
    plan = recommend(roster, _meta(meta_chars, (t_weak, t_strong)))
    assert plan.teams[0].key == "strong-s"


# --- Hiding teams you can't field, and weaker versions of ones you can ---------------


def _versions_meta(*teams: MetaTeam, carry_cons: tuple[int, ...] = ()) -> MetaData:
    names = ("Carry", "SupA", "SupB", "SupC", "Stand")
    chars = tuple(
        _meta_char(
            n,
            hoyo_id=9950 + i,
            role="On-Field DPS" if n == "Carry" else "Support",
            key_constellations=carry_cons if n == "Carry" else (),
        )
        for i, n in enumerate(names, start=1)
    )
    return _meta(chars, teams)


def _versions_roster() -> tuple[CharacterSnapshot, ...]:
    return tuple(
        _snapshot(9950 + i, n, talents=Talents(1, 9, 9))
        for i, n in enumerate(("Carry", "SupA", "SupB", "SupC", "Stand"), start=1)
    )


def test_main_dps_is_never_substituted_and_a_team_without_it_is_hidden() -> None:
    roster = _versions_roster()
    t_owned = _team("owned", ("Carry", "SupA", "SupB", "SupC"), rank=2)
    t_absent = _team(
        "absent-dps",
        ("Absent", "SupA", "SupB", "SupC"),
        rank=1,
        subs=(("Stand",), (), (), ()),
    )
    plan = recommend(roster, _versions_meta(t_owned, t_absent))
    assert [t.key for t in plan.teams] == ["owned"]

    # Pinned to the bench, it stays visible so the pin can be undone, and the DPS slot is
    # still empty: "Stand" never stands in for the main DPS.
    pinned = recommend(
        roster,
        _versions_meta(t_owned, t_absent),
        forced_inactive_team_keys=frozenset({"absent-dps"}),
    )
    absent = next(t for t in pinned.teams if t.key == "absent-dps")
    assert absent.slots[0].assigned_character is None
    assert absent.slots[0].is_substitute is False


def test_weaker_version_with_a_stand_in_for_a_required_slot_is_hidden() -> None:
    roster = _versions_roster()
    # Higher meta rank, but "Stand" fills a required slot for a character you don't have.
    t_weak = _team(
        "weak",
        ("Carry", "SupA", "SupB", "Missing"),
        rank=1,
        subs=((), (), (), ("Stand",)),
    )
    t_strong = _team("strong", ("Carry", "SupA", "SupB", "SupC"), rank=2)
    meta = _versions_meta(t_weak, t_strong)

    plan = recommend(roster, meta, forced_active_team_keys=frozenset({"strong"}))
    assert [t.key for t in plan.teams] == ["strong"]

    # With no stronger version of the same main DPS around, the weaker one stays.
    alone = recommend(roster, _versions_meta(t_weak))
    assert [t.key for t in alone.teams] == ["weak"]

    # Pinned teams always stay, however weak.
    pinned = recommend(
        roster,
        meta,
        forced_active_team_keys=frozenset({"strong"}),
        forced_inactive_team_keys=frozenset({"weak"}),
    )
    assert {t.key for t in pinned.teams} == {"strong", "weak"}


def test_weaker_version_with_every_required_slot_filled_stays() -> None:
    roster = _versions_roster()
    t_a = _team("full-a", ("Carry", "SupA", "SupB", "SupC"), rank=1)
    t_b = _team("full-b", ("Carry", "SupA", "SupB", "Stand"), rank=5)
    plan = recommend(roster, _versions_meta(t_a, t_b))
    assert {t.key for t in plan.teams} == {"full-a", "full-b"}


# --- Account potential -----------------------------------------------------------------


def _potential_of(carry: CharacterSnapshot, *, refinement: int = 1) -> int:
    carry = replace(carry, weapon=replace(carry.weapon, refinement=refinement))
    roster = (carry, *_versions_roster()[1:4])
    sig = (
        MetaWeapon(name="Signature", rarity=5, rank=1),
        MetaWeapon(name="Runner-up", rarity=4, rank=2),
    )
    chars = (
        _meta_char(
            "Carry",
            hoyo_id=9951,
            role="On-Field DPS",
            key_constellations=(1, 2),
            ranked_weapons=sig,
        ),
        *(_meta_char(n, hoyo_id=9950 + i) for i, n in ((2, "SupA"), (3, "SupB"), (4, "SupC"))),
    )
    team = _team("t", ("Carry", "SupA", "SupB", "SupC"))
    plan = recommend(roster, _meta(chars, (team,)))
    return plan.teams[0].account_potential


def test_account_potential_counts_constellations_weapons_and_refinement() -> None:
    def carry(cons: int, weapon: str, rarity: int) -> CharacterSnapshot:
        return _snapshot(
            9951, "Carry", constellation=cons, weapon_name=weapon, weapon_rarity=rarity
        )

    full = _potential_of(carry(2, "Signature", 5))
    no_cons = _potential_of(carry(0, "Signature", 5))
    runner_up = _potential_of(carry(2, "Runner-up", 4))
    off_list = _potential_of(carry(0, "Something Else", 4))
    off_list_r5 = _potential_of(carry(0, "Something Else", 4), refinement=5)

    # Supports hold their top weapon with no key constellations, so they count in full.
    assert full == 100
    # C0 misses C1 and C2: 0.84 on the carry's 40% share.
    assert no_cons == 94
    # Second-listed weapon: 0.93 on the carry.
    assert runner_up == 97
    # Off the list at 4*: 0.8 x 0.84 on the carry.
    assert off_list == 87
    # Refinement helps a little.
    assert off_list < off_list_r5 < no_cons
    # Levels, talents and artifacts don't count: a level 1 carry reaches the same potential.
    low = replace(carry(2, "Signature", 5), level=1, talents=Talents(1, 1, 1), artifacts=())
    assert _potential_of(low) == full


def test_stand_ins_lower_account_potential() -> None:
    roster = _versions_roster()
    t_sub = _team(
        "sub",
        ("Carry", "SupA", "SupB", "Missing"),
        subs=((), (), (), ("Stand",)),
    )
    plan = recommend(roster, _versions_meta(t_sub))
    # A required slot held by a stand-in counts at 70%: 0.4 + 0.2 x 2 + 0.2 x 0.7.
    assert plan.teams[0].account_potential == 94


def test_er_benchmark_does_not_repeat_the_er_target() -> None:
    char = _snapshot(9961, "ErCarry", talents=Talents(1, 9, 9))
    meta = _meta(
        (
            _meta_char(
                "ErCarry",
                hoyo_id=9961,
                er_target=160.0,
                stat_benchmarks=(StatBenchmark("Energy Recharge", 150.0),),
            ),
        ),
        (),
    )
    plan = recommend((char,), meta)
    check = plan.characters[0].build_check
    assert check.count("ER") == 1
    assert "ER 180%/160%" in check
    assert "Energy Recharge" not in check


def test_artifacts_are_done_for_now_on_five_star_pieces_at_twenty() -> None:
    """4-star pieces need replacing (resin); low levels only need levelling (no resin)."""
    good = _artifacts()
    four_star_sands = tuple(replace(a, rarity=4) if a.slot == "Sands of Eon" else a for a in good)
    low_level = tuple(
        replace(a, level=16) if a.slot in ("Goblet of Eonothem", "Flower of Life") else a
        for a in good
    )
    no_plume = tuple(a for a in good if a.slot != "Plume of Death")
    names = ("Done", "FourStar", "LowLevel", "NoPlume")
    roster = tuple(
        _snapshot(
            9950 + i, name, level=90, weapon_level=90, talents=Talents(1, 8, 9), artifacts=arts
        )
        for i, (name, arts) in enumerate(
            zip(names, (good, four_star_sands, low_level, no_plume), strict=True)
        )
    )
    meta_chars = tuple(_meta_char(name, hoyo_id=9950 + i) for i, name in enumerate(names))
    plan = recommend(roster, _meta(meta_chars, (_team("t-pieces", names),)))
    by_name = {c.name: c for c in plan.characters}

    assert by_name["Done"].build_status == "Ready"
    assert by_name["Done"].farm_artifacts is False

    four = by_name["FourStar"]
    assert four.build_status == "Needs Artifacts"
    assert "Replace 4★ Sands with 5★" in four.build_check
    assert four.farm_artifacts is True

    low = by_name["LowLevel"]
    assert low.build_status == "Needs Artifacts"
    assert "Level Flower, Goblet to +20" in low.build_check
    # Levelling is a to-do, not resin.
    assert low.farm_artifacts is False

    missing = by_name["NoPlume"]
    assert "Equip Plume" in missing.build_check
    assert missing.farm_artifacts is True


def test_satisfied_team_frees_its_slot_and_keeps_its_characters() -> None:
    roster = tuple(
        _snapshot(9970 + i, f"S{i}", level=70, weapon_level=70, talents=Talents(1, 6, 6))
        for i in range(1, 13)
    )
    meta_chars = tuple(_meta_char(f"S{i}", hoyo_id=9970 + i) for i in range(1, 13))
    teams = (
        _team("team-a", ("S1", "S2", "S3", "S4"), mode="abyss", rank=1, usage_pct=50.0),
        _team("team-b", ("S5", "S6", "S7", "S8"), mode="abyss", rank=2, usage_pct=40.0),
        _team("team-c", ("S9", "S10", "S11", "S12"), mode="abyss", rank=3, usage_pct=30.0),
        # Wants S1, the main DPS of team-a.
        _team("team-borrow", ("S1", "S10", "S11", "S12"), mode="abyss", rank=4, usage_pct=60.0),
    )
    meta = _meta(meta_chars, teams)

    before = recommend(roster, meta)
    assert set(before.active_team_keys) == {"team-a", "team-b"}

    # Satisfied wins over a pin, and the next team in line takes the slot.
    plan = recommend(
        roster,
        meta,
        forced_active_team_keys=frozenset({"team-a"}),
        satisfied_team_keys=frozenset({"team-a"}),
    )
    assert set(plan.active_team_keys) == {"team-b", "team-c"}
    states = {t.key: t.state for t in plan.teams}
    assert states["team-a"] == "satisfied"
    assert states["team-b"] == states["team-c"] == "building"
    assert any("is satisfied for now" in note for note in plan.notes)

    # Its characters stay with it: no other team gets them, and they aren't built.
    other_members = {hid for t in plan.teams if t.key != "team-a" for hid in t.member_hoyo_ids}
    assert other_members.isdisjoint({9971, 9972, 9973, 9974})
    # A team built around a locked main DPS can't be fielded, so it drops out.
    assert "team-borrow" not in states
    by_id = {c.hoyo_id: c for c in plan.characters}
    assert all(by_id[hid].building is False for hid in (9971, 9972, 9973, 9974))
    assert by_id[9975].building is True


def test_a_team_without_usage_never_outscores_a_measured_team_ranked_ahead() -> None:
    from gplanner.planner.recommend import _usage_score

    popular = _team("popular", ("A", "B", "C", "D"), rank=1, usage_pct=6.0)
    rare = _team("rare", ("E", "F", "G", "H"), rank=12, usage_pct=0.41)
    unmeasured = _team("unmeasured", ("I", "J", "K", "L"), rank=21, usage_pct=None)
    teams = (popular, rare, unmeasured)
    assert _usage_score(unmeasured, teams) <= _usage_score(rare, teams)
    assert _usage_score(rare, teams) < _usage_score(popular, teams)
    # With no measured team ahead, rank alone decides, as before.
    alone = _team("alone", ("A", "B", "C", "D"), rank=3, usage_pct=None)
    assert _usage_score(alone, (alone,)) == pytest.approx(11.0 - 0.35 * 2)


def test_teams_are_keyed_by_their_members_not_their_names() -> None:
    from gplanner.meta.schema import TEAM_KEY_RE
    from gplanner.planner.recommend import team_key_from_members, with_member_keys

    # The same four characters under two community names, members in another order.
    accessible = _team(
        "skirk-accessible-freeze",
        ("Skirk", "Escoffier", "Mona", "Furina"),
        rank=4,
        roles=("On-Field DPS", "Support", "Sub-DPS", "Sub-DPS"),
    )
    renamed = _team(
        "skirk-escoffier-freeze-accessible",
        ("Furina", "Skirk", "Mona", "Escoffier"),
        rank=9,
        roles=("Sub-DPS", "On-Field DPS", "Sub-DPS", "Support"),
    )
    stygian = _team("stygian-skirk", ("Skirk", "Escoffier", "Mona", "Furina"), mode="stygian")
    assert team_key_from_members(accessible.slots, "abyss") == "skirk-escoffier-furina-mona"
    assert team_key_from_members(renamed.slots, "abyss") == "skirk-escoffier-furina-mona"
    assert team_key_from_members(stygian.slots, "stygian") == "skirk-escoffier-furina-mona-stygian"
    # Aliases count as the same character.
    alias = _team("x", ("Neuvillette", "Fischl", "Kazuha", "Zhongli"))
    full = _team("y", ("Neuvillette", "Fischl", "Kaedehara Kazuha", "Zhongli"))
    assert team_key_from_members(alias.slots, "abyss") == team_key_from_members(full.slots, "abyss")
    # Long names still give a valid key, the same every time.
    long = _team(
        "z", ("Raiden Shogun", "Kaedehara Kazuha", "Sangonomiya Kokomi", "Yumemizuki Mizuki")
    )
    long_key = team_key_from_members(long.slots, "theater")
    assert TEAM_KEY_RE.fullmatch(long_key)
    assert long_key.startswith("raiden-shogun-")
    assert long_key == team_key_from_members(long.slots, "theater")

    meta, notes = with_member_keys(_meta((), (renamed, accessible, stygian)))
    assert [t.key for t in meta.teams] == [
        "skirk-escoffier-furina-mona",
        "skirk-escoffier-furina-mona-stygian",
    ]
    # The better-ranked name is kept, in the meta's own order.
    assert meta.teams[0].name == "Team skirk-accessible-freeze"
    assert notes == (
        "Team skirk-escoffier-freeze-accessible has the same four characters as "
        "Team skirk-accessible-freeze: kept as one team.",
    )


def _lock_fixture(*, built: tuple[int, ...] = ()) -> tuple[tuple[CharacterSnapshot, ...], MetaData]:
    """Twelve characters in three teams; the ones in ``built`` are fully built."""
    roster = tuple(
        _snapshot(9970 + i, f"S{i}")
        if 9970 + i in built
        else _snapshot(9970 + i, f"S{i}", level=70, weapon_level=70, talents=Talents(1, 6, 6))
        for i in range(1, 13)
    )
    meta_chars = tuple(_meta_char(f"S{i}", hoyo_id=9970 + i) for i in range(1, 13))
    teams = (
        _team("team-a", ("S1", "S2", "S3", "S4"), rank=1, usage_pct=50.0),
        _team("team-b", ("S5", "S6", "S7", "S8"), rank=2, usage_pct=40.0),
        _team("team-c", ("S9", "S10", "S11", "S12"), rank=3, usage_pct=30.0),
    )
    return roster, _meta(meta_chars, teams)


def test_locked_teams_stay_until_both_are_built() -> None:
    roster, meta = _lock_fixture()
    team_b, team_c = meta.teams[1], meta.teams[2]
    assert set(recommend(roster, meta).active_team_keys) == {"team-a", "team-b"}

    # The last plan was building b and c: they stay, though a now scores higher.
    plan = recommend(roster, meta, locked_teams=(team_b, team_c))
    assert set(plan.active_team_keys) == {"team-b", "team-c"}
    assert any("Kept Team team-b and Team team-c from the last plan" in n for n in plan.notes)

    # A pin still wins over the lock.
    pinned = recommend(
        roster, meta, forced_active_team_keys=frozenset({"team-a"}), locked_teams=(team_b, team_c)
    )
    assert "team-a" in pinned.active_team_keys

    # Benching a locked team takes it out; the other stays and auto-pilot fills the slot.
    benched = recommend(
        roster,
        meta,
        forced_inactive_team_keys=frozenset({"team-c"}),
        locked_teams=(team_b, team_c),
    )
    assert set(benched.active_team_keys) == {"team-a", "team-b"}


def test_the_lock_ends_once_both_teams_are_built() -> None:
    built = tuple(9970 + i for i in range(5, 13))
    roster, meta = _lock_fixture(built=built)
    plan = recommend(roster, meta, locked_teams=(meta.teams[1], meta.teams[2]))
    assert not any("from the last plan" in n for n in plan.notes)
    by_key = {t.key: t for t in plan.teams}
    assert by_key["team-b"].is_ready and by_key["team-c"].is_ready


def test_a_locked_team_the_meta_dropped_is_kept() -> None:
    roster, meta = _lock_fixture()
    gone = _team("team-gone", ("S12", "S9", "S10", "S11"), rank=99, usage_pct=None)
    plan = recommend(roster, meta, locked_teams=(meta.teams[1], gone))
    assert set(plan.active_team_keys) == {"team-b", "team-gone"}
    assert any(t.key == "team-gone" and t.active for t in plan.teams)
