export interface DailyNotesSnapshot {
  current_resin: number;
  max_resin: number;
  resin_full_in_seconds: number;
  resin_full_at_utc: string | null;
  completed_commissions: number;
  max_commissions: number;
  commission_reward_claimed: boolean;
  weekly_discounts_left: number;
  max_weekly_discounts: number;
  expeditions_finished: number;
  expeditions_out: number;
  max_expeditions: number;
  realm_currency: number;
  max_realm_currency: number;
  transformer_ready_in_seconds: number | null;
  /**
   * When HoYoLAB's numbers were read (ISO UTC). A run ticked after this hasn't reached
   * current_resin yet, so the app subtracts it. Absent in older snapshots.
   */
  read_at_utc?: string | null;
}

export interface ResinBudgetSnapshot {
  current_resin: number | null;
  max_resin: number;
  regen_before_reset: number | null;
  total_available: number;
  seconds_until_reset: number;
  capped_before_reset: boolean;
  overflow_resin: number;
  is_estimated: boolean;
}

/** One step a material pays for: the level, a talent, or the weapon. */
export interface MaterialPurposeSnapshot {
  kind: "level" | "normal" | "skill" | "burst" | "weapon";
  current: number;
  target: number;
  quantity: number;
}

/** Why a run or pickup is planned, for one character. */
export interface MaterialReasonSnapshot {
  name: string;
  hoyo_id: number | null;
  /** The character's active team, if any. */
  team: string | null;
  quantity: number;
  purposes: MaterialPurposeSnapshot[];
}

export interface ResinStepSnapshot {
  tier: number;
  category: string;
  key: string;
  source: string;
  region: string | null;
  runs: number;
  resin_per_run: number;
  total_resin: number;
  condensed_runs: number;
  single_runs: number;
  condensed_eligible: boolean;
  materials: string[];
  short_by_total: number | null;
  characters: string[];
  /** Missing from snapshots made before reasons were added. */
  reasons?: MaterialReasonSnapshot[];
  icon: string | null;
  notes: string;
}

export interface OverworldTaskSnapshot {
  page_id: string | null;
  /** "item:<HoYo item ID>" or "name:<name>"; derived from item_id/name when absent. */
  item_key?: string;
  item_id: number | null;
  name: string;
  type: string;
  source: string;
  region: string | null;
  short_by: number | null;
  map_link: string | null;
  icon: string | null;
  characters: string[];
  reasons?: MaterialReasonSnapshot[];
  back_at_utc: string | null;
}

export interface ResinPlanSnapshot {
  budget: ResinBudgetSnapshot;
  /** The resin mode this plan was made with. Absent in older snapshots. */
  mode?: ResinMode;
  allocated_resin: number;
  unallocated_resin: number;
  total_condensed: number;
  deferred_weekly_bosses: string[];
  notes: string[];
  steps: ResinStepSnapshot[];
  overworld_tasks: OverworldTaskSnapshot[];
}

export interface MetaSummarySnapshot {
  version: string;
  game_version: string;
  generated_at: string;
}

export interface TeamMemberSnapshot {
  page_id?: string;
  hoyo_id: number | null;
  name: string | null;
}

export interface TeamSlotSnapshot {
  slot_index: number;
  requested_character: string;
  role: string;
  required: boolean;
  assigned_character: string | null;
  assigned_hoyo_id: number | null;
  is_substitute: boolean;
  substitutes_listed: string[];
  in_meta: boolean;
}

export type TeamState = "building" | "satisfied" | "bench";

export interface TeamSnapshot {
  page_id?: string;
  key: string;
  name: string;
  archetype: string;
  mode: string | null;
  meta_rank: number | null;
  usage_pct: number | null;
  active: boolean;
  /** Building, satisfied (good enough for now) or on the bench. Absent in older snapshots. */
  state?: TeamState;
  readiness_pct: number | null;
  is_ready: boolean | null;
  /**
   * Percent of the team's full strength this account's constellations and weapons reach,
   * with levels, talents and artifacts assumed done. Absent in older snapshots.
   */
  account_potential?: number | null;
  notes: string;
  icon_url: string | null;
  members: TeamMemberSnapshot[];
  slots: TeamSlotSnapshot[];
}

export interface TalentsSnapshot {
  normal: number;
  skill: number;
  burst: number;
}

export interface TargetTalentsSnapshot {
  normal: number | null;
  skill: number | null;
  burst: number | null;
}

export interface WeaponSnapshot {
  hoyo_id: number;
  name: string;
  rarity: number;
  level: number;
  ascension: number;
  refinement: number;
  icon: string | null;
  label: string;
}

export interface ArtifactStatSnapshot {
  name: string;
  value: string;
  rolls: number;
}

export interface ArtifactSnapshot {
  id: number;
  name: string;
  slot: string;
  set_name: string;
  rarity: number;
  level: number;
  main_stat: ArtifactStatSnapshot;
  sub_stats: ArtifactStatSnapshot[];
  icon: string | null;
}

export interface CharacterStatSnapshot {
  name: string;
  final: string;
  base: string;
  add: string;
}

export interface RosterCharacterSnapshot {
  hoyo_id: number;
  name: string;
  element: string;
  weapon_type: string;
  rarity: number;
  level: number;
  ascension: number;
  ascension_ambiguous: boolean;
  constellation: number;
  talents: TalentsSnapshot | null;
  weapon: WeaponSnapshot;
  icon: string | null;
  display_image: string | null;
  talent_icons: string[];
  equipped_set_summary: string;
  artifacts: ArtifactSnapshot[];
  stats: CharacterStatSnapshot[];
}

export interface RecommendedWeaponSnapshot {
  name: string;
  rarity: number;
  rank: number;
  refinement: number | null;
  notes: string;
}

export interface FilteredWeaponSnapshot {
  name: string;
  reason: string;
}

export interface CharacterRecommendationSnapshot {
  in_meta: boolean;
  meta_role: string | null;
  meta_tier: string | null;
  build_status: string;
  build_check: string;
  recommended_set: string;
  /** The meta set option the equipped artifacts satisfy; "" or absent when none does. */
  matched_set?: string;
  weapon_target: string;
  valid_weapons: RecommendedWeaponSnapshot[];
  filtered_weapons: FilteredWeaponSnapshot[];
  target_level: number | null;
  target_talents: TargetTalentsSnapshot;
  weapon_level_ready: boolean;
  guaranteed_ready: boolean;
  artifacts_ready: boolean;
  readiness_score: number;
  building: boolean;
  priority: number | null;
  manual_override: boolean;
}

export interface CharacterEntrySnapshot {
  page_id: string | null;
  hoyo_id: number | null;
  name: string;
  priority: number | null;
  building: boolean;
  build_status: string | null;
  build_check: string;
  recommended_set: string;
  icon: string | null;
  cover: string | null;
  roster: RosterCharacterSnapshot | null;
  recommendation: CharacterRecommendationSnapshot | null;
  /** What this build still needs, most short first. Absent from older snapshots. */
  needs?: CharacterNeedSnapshot[];
}

export interface CharacterNeedSnapshot {
  item_key: string;
  item_id: number | null;
  name: string;
  /** How many this character's build needs. */
  quantity: number;
  /** The account-wide shortage of this material, not this character's share. */
  material_short_by: number | null;
  /** What the material levels up. Missing from older snapshots. */
  purposes?: MaterialPurposeSnapshot[];
}

export interface MaterialSnapshot {
  page_id: string | null;
  /** "item:<HoYo item ID>" or "name:<name>"; derived from item_id/name when absent. */
  item_key?: string;
  item_id: number | null;
  name: string;
  type: string;
  source: string;
  region: string | null;
  farm_days: string[];
  resin_cost: number | null;
  short_by: number | null;
  back_at: string | null;
  map_link: string | null;
  icon: string | null;
}

// Exploration, from the Battle Chronicle summary (src/gplanner/planner/exploration.py)

export type OculusKind =
  | "anemoculus"
  | "geoculus"
  | "electroculus"
  | "dendroculus"
  | "hydroculus"
  | "pyroculus"
  | "lunoculus"
  | "cryoculus";

export interface AreaProgressSnapshot {
  name: string;
  /** Percent, one decimal. */
  explored: number;
}

export interface RegionExplorationSnapshot {
  id: number;
  parent_id: number;
  name: string;
  explored: number;
  icon: string;
  /** HoYoLAB's painting of the region. Missing from snapshots made before it was kept. */
  background?: string;
  offerings: { name: string; level: number }[];
  areas: AreaProgressSnapshot[];
}

export interface ChestCountsSnapshot {
  common: number;
  exquisite: number;
  precious: number;
  luxurious: number;
  remarkable: number;
  total: number;
}

export interface PercentChangeSnapshot {
  region: string;
  /** Null for the region as a whole. */
  area: string | null;
  before: number;
  after: number;
}

export interface ExplorationChangesSnapshot {
  since_utc: string;
  chests_opened: number;
  oculi: { kind: OculusKind; gained: number }[];
  achievements: number;
  percents: PercentChangeSnapshot[];
}

export interface ExplorationSnapshot {
  as_of_utc: string;
  achievements: number;
  waypoints: number;
  domains: number;
  chests: ChestCountsSnapshot;
  oculi: { kind: OculusKind; count: number }[];
  regions: RegionExplorationSnapshot[];
  /** Null on the first run, when there's nothing to compare against. */
  changes: ExplorationChangesSnapshot | null;
}

export interface SnapshotV1 {
  schema_version: 1;
  generated_at: string;
  server_day: string;
  title: string;
  is_server_monday: boolean;
  next_reset_utc: string;
  local_tz: string;
  /** Hours a collected local specialty takes to come back. Absent from older snapshots. */
  respawn_hours?: number | null;
  notes: DailyNotesSnapshot | null;
  resin_plan: ResinPlanSnapshot;
  meta: MetaSummarySnapshot | null;
  teams: TeamSnapshot[];
  characters: CharacterEntrySnapshot[];
  materials: MaterialSnapshot[];
  /** The account's exploration numbers. Absent from older snapshots, null when not read. */
  exploration?: ExplorationSnapshot | null;
  /** What each guide video covers, from guides.json. Null until the workflow has run. */
  guides?: GuidesMatchSnapshot | null;
  warnings: string[];
}

// Guide matches from the guides-match workflow (src/gplanner/guides.py)

export type GuideMatchKind =
  | "world_quest"
  | "puzzle"
  | "achievement"
  | "chest_route"
  | "oculus_route"
  | "shrine"
  | "collectible"
  | "local_legend"
  | "unlock"
  | "other";

export interface GuideMatch {
  video_id: string;
  kind: GuideMatchKind;
  /** The quest series a sub-quest belongs to, used to group videos. */
  series: string | null;
  /** Amber quest chapters, and the sub-quest inside one when it's a series. */
  quests: { chapter_id: number; story_id: number | null }[];
  achievement_ids: number[];
  sub_areas: string[];
  oculus: { element: OculusKind; count: number } | null;
  prereq_video_ids: string[];
  /** "archon": an Archon quest, which the game tracks, so it's left off the list. */
  dropped_reason: "archon" | null;
  matched_by: "plain" | "llm" | "none";
  /** Why the account's own numbers prove this video done, or null. Your ticks still win. */
  auto_done?: string | null;
}

export interface GuideOculusProgress {
  element: OculusKind;
  collected: number;
  /** What all tracked routes for this element add up to. */
  tracked_total: number;
  routes: number;
}

export interface GuidesMatchSnapshot {
  generated_at: string;
  amber_version: string;
  videos: GuideMatch[];
  oculi?: GuideOculusProgress[];
  /** The map areas each playlist covers, by playlist ID. */
  playlist_areas?: Record<string, string[]>;
  /** "Region: Area" names from titles that HoYoLAB doesn't list, so they can't count. */
  unmatched_areas?: string[];
}

// meta.json v1 schema (src/gplanner/meta/schema.py)

export type MetaSourceKind = "endgame_usage" | "build_guide" | "curated";
export type MetaTier = "S+" | "S" | "A" | "B" | "C";
export type MetaRole = "On-Field DPS" | "Sub-DPS" | "Support" | "Sustain";
export type MetaTalentSlot = "normal" | "skill" | "burst";
export type MetaTeamMode = "abyss" | "theater" | "stygian" | "general";

export interface MetaSourceV1 {
  name: string;
  url: string;
  kind: MetaSourceKind;
  fetched_at: string;
}

export interface StatBenchmarkV1 {
  stat: string;
  min_value: number;
}

export interface MetaStopPointsV1 {
  target_level: number;
  talent_priority: MetaTalentSlot[];
  talent_targets: {
    normal: number;
    skill: number;
    burst: number;
  };
  er_target: number;
  substat_targets: string[];
  stat_benchmarks?: StatBenchmarkV1[];
}

export interface ArtifactSetPieceV1 {
  set_name: string;
  count: 2 | 4;
}

export interface ArtifactSetOptionV1 {
  pieces: ArtifactSetPieceV1[];
  notes?: string;
}

export interface MetaMainStatsV1 {
  sands: string[];
  goblet: string[];
  circlet: string[];
}

export interface MetaWeaponV1 {
  name: string;
  rarity: 3 | 4 | 5;
  rank: number;
  refinement?: number | null;
  notes?: string;
}

export interface MetaCharacterV1 {
  name: string;
  hoyo_id?: number | null;
  tier: MetaTier;
  role: MetaRole;
  key_constellations: number[];
  stop_points: MetaStopPointsV1;
  recommended_sets: ArtifactSetOptionV1[];
  main_stats: MetaMainStatsV1;
  ranked_weapons: MetaWeaponV1[];
}

export interface MetaTeamSlotV1 {
  character: string;
  role: MetaRole;
  required: boolean;
  substitutes: string[];
}

export interface MetaTeamV1 {
  key: string;
  name: string;
  archetype: string;
  rank: number;
  usage_pct?: number | null;
  mode?: MetaTeamMode;
  slots: MetaTeamSlotV1[];
  notes?: string;
}

export interface MetaDataV1 {
  schema_version: 1;
  version: string;
  generated_at: string;
  game_version: string;
  sources: MetaSourceV1[];
  characters: MetaCharacterV1[];
  teams: MetaTeamV1[];
}

// Worker HTTP API contracts

export type DashboardMode = "auto" | "demo" | "live";

export interface HealthResponse {
  ok: boolean;
  service: string;
  d1: "ok" | "error";
  r2: "ok" | "error";
  has_ingested: boolean;
  latest_server_day: string | null;
  latest_ingested_at: string | null;
}

export interface IngestResponse {
  ok: true;
  snapshot_id: string;
  server_day: string;
  schema_version: 1;
  r2_key: string;
  counts: {
    characters: number;
    teams: number;
    materials: number;
    warnings: number;
  };
  ingested_at: string;
}

export interface MetaIngestResponse {
  ok: true;
  schema_version: 1;
  version: string;
  game_version: string;
  r2_key: string;
  counts: {
    sources: number;
    characters: number;
    teams: number;
  };
  ingested_at: string;
}

export interface SyncLogEntry {
  id: string;
  snapshot_id: string | null;
  status: "ok" | "error";
  source: string;
  server_day: string | null;
  schema_version: number | null;
  characters_count: number;
  teams_count: number;
  materials_count: number;
  warnings_count: number;
  r2_key: string | null;
  message: string | null;
  created_at: string;
}

export interface SyncLogsResponse {
  logs: SyncLogEntry[];
}

export interface DashboardResponse {
  mode: "demo" | "live";
  read_only: boolean;
  has_ingested: boolean;
  snapshot_id: string | null;
  ingested_at: string | null;
  snapshot: SnapshotV1;
  sync_logs: SyncLogEntry[];
  /** Everything the user set in the app. Absent from older Workers. */
  settings?: UserSettings;
}

/* ---------- user settings (D1 is the source of truth) ---------- */

/** The editable part of a character's settings. */
export interface CharacterSettingsInput {
  /** While false, auto-pilot owns building, priority and the targets. */
  manual_override: boolean;
  building: boolean;
  /** 1 = first. */
  priority: number | null;
  target_level: number | null;
  target_normal: number | null;
  target_skill: number | null;
  target_burst: number | null;
  /** Always applies: the character already ascended at its current cap level. */
  ascended_at_cap: boolean;
}

export interface CharacterSettings extends CharacterSettingsInput {
  hoyo_id: number;
  updated_at: string;
}

export interface TeamSettingsInput {
  /** While false, auto-pilot decides whether the team is active. */
  manual_override: boolean;
  active: boolean;
  /**
   * Good enough for now: not built, frees its slot, and keeps its characters to itself.
   * Wins over manual_override and active while true.
   */
  satisfied: boolean;
}

export interface TeamSettings extends TeamSettingsInput {
  team_key: string;
  updated_at: string;
}

export interface MaterialCollection {
  /** "item:<HoYo item ID>" or "name:<lowercased name>". */
  item_key: string;
  collected_at: string;
}

/**
 * How resin is split between the building teams. "balanced" gives every building character
 * some; "finish_first" spends it one team at a time, main DPS first.
 */
export type ResinMode = "balanced" | "finish_first";

export interface UserSettings {
  characters: CharacterSettings[];
  teams: TeamSettings[];
  collections: MaterialCollection[];
  /** Missing from older Workers; the planner then plans balanced. */
  resin_mode?: ResinMode;
}

export interface SettingsResponse extends UserSettings {
  read_only: boolean;
}

/** Body of the Bearer-protected bulk import (PUT /api/settings). */
export interface SettingsImportRequest {
  characters?: (CharacterSettingsInput & { hoyo_id: number })[];
  teams?: (TeamSettingsInput & { team_key: string })[];
  collections?: { item_key: string; collected_at: string }[];
}

export interface SettingsImportResponse {
  ok: true;
  counts: { characters: number; teams: number; collections: number };
}

export interface LatestSnapshotResponse {
  mode: "demo" | "live";
  read_only: true;
  snapshot_id: string | null;
  ingested_at: string | null;
  snapshot: SnapshotV1;
}

export interface MetaResponse {
  source: "r2" | "snapshot" | "none";
  meta: MetaDataV1 | MetaSummarySnapshot | null;
}

export interface ApiErrorResponse {
  error: string;
  has_ingested?: boolean;
}

// Daily tick-off state (D1 `daily_ticks`)

export interface TicksResponse {
  day: string;
  done: string[];
  /** When each task was ticked (ISO UTC), by key. Absent from older Workers. */
  done_at?: Record<string, string>;
  read_only: boolean;
}

export interface TickUpdateRequest {
  day: string;
  key: string;
  done: boolean;
}

// Exploration guides (D1 guide_* tables, written by the Leyline extension)

export type GuideStatus = "done" | "not_done" | "skipped";

export interface GuideChapter {
  title: string;
  start_s: number;
}

export interface GuidePlaylist {
  playlist_id: string;
  title: string;
  region: string | null;
  version: string | null;
  tracked: boolean;
  /** True when the extension saw the whole list, with nothing left to load on scroll. */
  complete: boolean;
  video_count: number | null;
  first_seen: string;
  last_scanned: string;
}

export interface GuideVideo {
  video_id: string;
  playlist_id: string;
  position: number;
  title: string;
  duration_s: number | null;
  description: string | null;
  chapters: GuideChapter[];
  last_seen: string;
}

/** One video as the matching pipeline sees it: no watch state, but where it came from. */
export interface GuideMatchVideo {
  video_id: string;
  playlist_id: string;
  playlist_title: string;
  region: string | null;
  version: string | null;
  position: number;
  title: string;
  duration_s: number | null;
  description: string | null;
  chapters: GuideChapter[];
  changed_at: string;
}

/** guides.json as the guides-match workflow writes it (meta-n8n/schema/guides.schema.json). */
export interface GuidesFileVideoV1 {
  video_id: string;
  playlist_id: string;
  version: string | null;
  region: string | null;
  title: string;
  changed_at: string;
  kind: GuideMatchKind;
  quests: { chapter_id: number; story_id: number | null }[];
  series: string | null;
  achievement_ids: number[];
  sub_areas: string[];
  oculus: { element: OculusKind; count: number } | null;
  prereq_video_ids: string[];
  prereq_from: "description" | "llm" | null;
  dropped_reason: "archon" | null;
  matched_by: "plain" | "llm" | "none";
}

export interface GuidesFileV1 {
  schema_version: 1;
  generated_at: string;
  amber_version: string;
  min_version: string;
  stats: { videos: number; plain: number; llm: number; none: number; dropped: number };
  videos: GuidesFileVideoV1[];
}

export interface GuidesUploadResponse {
  ok: true;
  r2_key: string;
  generated_at: string;
  amber_version: string;
  videos: number;
}

/** Why a plan run was asked for. */
export type PlanReason = "replan" | "collected" | "reset" | "meta" | "guides";

/** One run in the planner's queue. */
export interface PlanRun {
  id: string;
  reason: PlanReason;
  status: "queued" | "running" | "done" | "failed";
  requested_at: string;
  claimed_at: string | null;
  lease_until: string | null;
  finished_at: string | null;
  message: string | null;
}

/** GET /api/plan/lock: the teams the newest plan was building, kept until both are built. */
export interface PlanLockResponse {
  /** When that plan was made; null when there's no plan yet (or on the demo). */
  generated_at: string | null;
  /** Its active teams that are being built, as the plan had them. */
  teams: TeamSnapshot[];
}

/** GET /api/plan/status: what the Re-plan and Refresh buttons need to know. */
export interface PlanStatusResponse {
  read_only: boolean;
  /** The newest run of any status. */
  last_run: PlanRun | null;
  /** The run waiting for the planner, if any. */
  queued: PlanRun | null;
  /** When the PC last collected, and whether HoYoLAB took the cookies then. */
  account_collected_at: string | null;
  account_cookies_expired: boolean;
  /** A Refresh the PC hasn't answered yet. */
  refresh_requested_at: string | null;
  /** The newest change to a character, team or resin setting. */
  settings_changed_at: string | null;
  /** When the newest plan was pushed. */
  plan_ingested_at: string | null;
}

/** POST /api/account-data: a collection from `gplanner collect` was stored. */
export interface AccountDataResponse {
  id: string;
  collected_at: string;
  server_day: string;
  /** False when a newer collection was already stored, so this one isn't the latest. */
  latest: boolean;
}

export interface GuideMatchVideosResponse {
  generated_at: string;
  since: string | null;
  videos: GuideMatchVideo[];
}

export interface GuideWatch {
  video_id: string;
  watched_pct: number | null;
  furthest_s: number | null;
  updated_at: string;
}

export interface GuideProgress {
  video_id: string;
  chapter: number;
  status: GuideStatus;
  set_at: string;
}

export interface GuidesStateResponse {
  playlists: GuidePlaylist[];
  videos: GuideVideo[];
  watch: GuideWatch[];
  progress: GuideProgress[];
  read_only: boolean;
}

/** What the extension sends for a playlist page. */
export interface GuidePlaylistSync {
  kind: "playlist";
  playlist_id: string;
  title: string;
  video_count: number | null;
  complete: boolean;
  videos: {
    video_id: string;
    position: number;
    title: string;
    duration_s: number | null;
    watched_pct: number | null;
  }[];
}

/** What the extension sends from a tracked video's watch page. */
export interface GuideVideoSync {
  kind: "video";
  video_id: string;
  duration_s: number | null;
  description: string | null;
  chapters: GuideChapter[];
  furthest_s: number | null;
}

export type GuideSyncRequest = GuidePlaylistSync | GuideVideoSync;

export interface GuideSyncResponse {
  ok: true;
  kind: GuideSyncRequest["kind"];
  /** Playlist syncs: videos stored. Video syncs: playlists the video is in. */
  count: number;
}
