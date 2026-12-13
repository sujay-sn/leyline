import type {
  ArtifactSetOptionV1,
  ArtifactSetPieceV1,
  ArtifactSnapshot,
  ArtifactStatSnapshot,
  CharacterEntrySnapshot,
  CharacterNeedSnapshot,
  CharacterRecommendationSnapshot,
  CharacterStatSnapshot,
  DailyNotesSnapshot,
  ExplorationChangesSnapshot,
  ExplorationSnapshot,
  FilteredWeaponSnapshot,
  GuideMatch,
  GuideMatchKind,
  GuideOculusProgress,
  GuidesFileV1,
  GuidesFileVideoV1,
  GuidesMatchSnapshot,
  MaterialPurposeSnapshot,
  MaterialReasonSnapshot,
  MaterialSnapshot,
  MetaCharacterV1,
  MetaDataV1,
  MetaMainStatsV1,
  MetaRole,
  MetaSourceKind,
  MetaSourceV1,
  MetaStopPointsV1,
  MetaSummarySnapshot,
  MetaTalentSlot,
  MetaTeamMode,
  MetaTeamSlotV1,
  MetaTeamV1,
  MetaTier,
  MetaWeaponV1,
  OculusKind,
  OverworldTaskSnapshot,
  RecommendedWeaponSnapshot,
  RegionExplorationSnapshot,
  ResinBudgetSnapshot,
  ResinMode,
  ResinPlanSnapshot,
  ResinStepSnapshot,
  RosterCharacterSnapshot,
  SnapshotV1,
  StatBenchmarkV1,
  TalentsSnapshot,
  TargetTalentsSnapshot,
  TeamMemberSnapshot,
  TeamSlotSnapshot,
  TeamSnapshot,
  TeamState,
  WeaponSnapshot,
} from "../src/types/snapshot.ts";
import { itemKeyOf } from "../src/lib/materialKey.ts";

export const MAX_INGEST_BODY_BYTES = 1_800_000;

const SERVER_DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const VERSION_RE = /^[0-9A-Za-z][0-9A-Za-z._-]{1,63}$/;
const TEAM_KEY_RE = /^[a-z0-9][a-z0-9-]{1,63}$/;
const TZ_DATETIME_RE =
  /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})$/;

const VALID_TIERS = new Set<MetaTier>(["S+", "S", "A", "B", "C"]);
const VALID_ROLES = new Set<MetaRole>([
  "On-Field DPS",
  "Sub-DPS",
  "Support",
  "Sustain",
]);
const VALID_TALENT_SLOTS = new Set<MetaTalentSlot>([
  "normal",
  "skill",
  "burst",
]);
const VALID_SOURCE_KINDS = new Set<MetaSourceKind>([
  "endgame_usage",
  "build_guide",
  "curated",
]);
const VALID_TEAM_MODES = new Set<MetaTeamMode>([
  "abyss",
  "theater",
  "stygian",
  "general",
]);

export class HttpValidationError extends Error {
  readonly status: 400 | 413;

  constructor(status: 400 | 413, message: string) {
    super(message);
    this.name = "HttpValidationError";
    this.status = status;
  }
}

export async function readBoundedJsonBody(
  request: Request,
  maxBytes: number = MAX_INGEST_BODY_BYTES,
): Promise<unknown> {
  const contentLengthHeader = request.headers.get("Content-Length");
  if (contentLengthHeader !== null) {
    const declared = Number(contentLengthHeader.trim());
    if (Number.isFinite(declared) && declared > maxBytes) {
      throw new HttpValidationError(
        413,
        `Payload exceeds maximum allowed size of ${maxBytes} bytes`,
      );
    }
  }

  if (!request.body) {
    throw new HttpValidationError(400, "Request body is required");
  }

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.byteLength > 0) {
        if (totalBytes + value.byteLength > maxBytes) {
          await reader.cancel("Payload too large");
          throw new HttpValidationError(
            413,
            `Payload exceeds maximum allowed size of ${maxBytes} bytes`,
          );
        }
        chunks.push(value);
        totalBytes += value.byteLength;
      }
    }
  } catch (error) {
    if (error instanceof HttpValidationError) {
      throw error;
    }
    throw new HttpValidationError(400, "Failed to read request body");
  }

  if (totalBytes === 0) {
    throw new HttpValidationError(400, "Request body must not be empty");
  }

  const combined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }

  let rawText: string;
  try {
    rawText = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(
      combined,
    );
  } catch {
    throw new HttpValidationError(400, "Request body must be valid UTF-8");
  }

  try {
    return JSON.parse(rawText) as unknown;
  } catch {
    throw new HttpValidationError(400, "Request body must be valid JSON");
  }
}

function fail400(message: string): never {
  throw new HttpValidationError(400, message);
}

function asRecord(
  value: unknown,
  path: string,
): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    fail400(`${path}: must be an object`);
  }
  return value as Record<string, unknown>;
}

function asArray(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) {
    fail400(`${path}: must be an array`);
  }
  return value;
}

function asString(
  value: unknown,
  path: string,
  allowEmpty = false,
): string {
  if (typeof value !== "string") {
    fail400(`${path}: must be a string`);
  }
  const trimmed = value.trim();
  if (!allowEmpty && !trimmed) {
    fail400(`${path}: must be a non-empty string`);
  }
  return value;
}

function asNullableString(
  value: unknown,
  path: string,
): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "string") {
    fail400(`${path}: must be a string or null`);
  }
  return value;
}

function asBoolean(value: unknown, path: string): boolean {
  if (typeof value !== "boolean") {
    fail400(`${path}: must be a boolean`);
  }
  return value;
}

function asFiniteNumber(value: unknown, path: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    fail400(`${path}: must be a finite number`);
  }
  return value;
}

function asNullableNumber(
  value: unknown,
  path: string,
): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  return asFiniteNumber(value, path);
}

function asInteger(
  value: unknown,
  path: string,
  min?: number,
  max?: number,
): number {
  if (typeof value !== "number" || !Number.isInteger(value)) {
    fail400(`${path}: must be an integer`);
  }
  if (min !== undefined && value < min) {
    fail400(`${path}: must be at least ${min}`);
  }
  if (max !== undefined && value > max) {
    fail400(`${path}: must be at most ${max}`);
  }
  return value;
}

function asNullableInteger(
  value: unknown,
  path: string,
  min?: number,
  max?: number,
): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  return asInteger(value, path, min, max);
}

function asStringArray(value: unknown, path: string): string[] {
  const arr = asArray(value, path);
  return arr.map((item, idx) => asString(item, `${path}[${idx}]`, true));
}

function asIsoDate(value: unknown, path: string): string {
  const str = asString(value, path);
  if (Number.isNaN(Date.parse(str))) {
    fail400(`${path}: must be a valid ISO-8601 datetime`);
  }
  return str;
}

function asTzAwareDatetime(value: unknown, path: string): string {
  const str = asString(value, path).trim();
  if (!TZ_DATETIME_RE.test(str) || Number.isNaN(Date.parse(str))) {
    fail400(`${path}: must be a timezone-aware ISO-8601 datetime`);
  }
  return str;
}

function validateDailyNotes(raw: unknown): DailyNotesSnapshot | null {
  if (raw === null) return null;
  const obj = asRecord(raw, "notes");
  return {
    current_resin: asInteger(obj.current_resin, "notes.current_resin", 0),
    max_resin: asInteger(obj.max_resin, "notes.max_resin", 1),
    resin_full_in_seconds: asInteger(
      obj.resin_full_in_seconds,
      "notes.resin_full_in_seconds",
      0,
    ),
    resin_full_at_utc: asNullableString(
      obj.resin_full_at_utc,
      "notes.resin_full_at_utc",
    ),
    completed_commissions: asInteger(
      obj.completed_commissions,
      "notes.completed_commissions",
      0,
    ),
    max_commissions: asInteger(obj.max_commissions, "notes.max_commissions", 0),
    commission_reward_claimed: asBoolean(
      obj.commission_reward_claimed,
      "notes.commission_reward_claimed",
    ),
    weekly_discounts_left: asInteger(
      obj.weekly_discounts_left,
      "notes.weekly_discounts_left",
      0,
    ),
    max_weekly_discounts: asInteger(
      obj.max_weekly_discounts,
      "notes.max_weekly_discounts",
      0,
    ),
    expeditions_finished: asInteger(
      obj.expeditions_finished,
      "notes.expeditions_finished",
      0,
    ),
    expeditions_out: asInteger(obj.expeditions_out, "notes.expeditions_out", 0),
    max_expeditions: asInteger(obj.max_expeditions, "notes.max_expeditions", 0),
    realm_currency: asInteger(obj.realm_currency, "notes.realm_currency", 0),
    max_realm_currency: asInteger(
      obj.max_realm_currency,
      "notes.max_realm_currency",
      0,
    ),
    transformer_ready_in_seconds: asNullableInteger(
      obj.transformer_ready_in_seconds,
      "notes.transformer_ready_in_seconds",
      0,
    ),
    ...(obj.read_at_utc === undefined
      ? {}
      : { read_at_utc: asNullableIsoTime(obj.read_at_utc, "notes.read_at_utc") }),
  };
}

function asNullableIsoTime(value: unknown, field: string): string | null {
  const text = asNullableString(value, field);
  if (text !== null && Number.isNaN(Date.parse(text))) {
    throw new HttpValidationError(400, `${field} must be an ISO date-time or null`);
  }
  return text;
}

function validateResinBudget(raw: unknown): ResinBudgetSnapshot {
  const obj = asRecord(raw, "resin_plan.budget");
  return {
    current_resin: asNullableInteger(
      obj.current_resin,
      "resin_plan.budget.current_resin",
      0,
    ),
    max_resin: asInteger(obj.max_resin, "resin_plan.budget.max_resin", 1),
    regen_before_reset: asNullableInteger(
      obj.regen_before_reset,
      "resin_plan.budget.regen_before_reset",
      0,
    ),
    total_available: asInteger(
      obj.total_available,
      "resin_plan.budget.total_available",
      0,
    ),
    seconds_until_reset: asInteger(
      obj.seconds_until_reset,
      "resin_plan.budget.seconds_until_reset",
      0,
    ),
    capped_before_reset: asBoolean(
      obj.capped_before_reset,
      "resin_plan.budget.capped_before_reset",
    ),
    overflow_resin: asInteger(
      obj.overflow_resin,
      "resin_plan.budget.overflow_resin",
      0,
    ),
    is_estimated: asBoolean(
      obj.is_estimated,
      "resin_plan.budget.is_estimated",
    ),
  };
}

const TEAM_STATES: readonly TeamState[] = ["building", "satisfied", "bench"];

const PURPOSE_KINDS: readonly MaterialPurposeSnapshot["kind"][] = [
  "level",
  "normal",
  "skill",
  "burst",
  "weapon",
];

function validatePurposes(raw: unknown, path: string): MaterialPurposeSnapshot[] {
  if (raw === undefined || raw === null) {
    return [];
  }
  return asArray(raw, path).map((entry, idx) => {
    const pPath = `${path}[${idx}]`;
    const obj = asRecord(entry, pPath);
    const kind = asString(obj.kind, `${pPath}.kind`);
    if (!(PURPOSE_KINDS as readonly string[]).includes(kind)) {
      fail400(`${pPath}.kind: must be one of ${PURPOSE_KINDS.join(", ")}`);
    }
    return {
      kind: kind as MaterialPurposeSnapshot["kind"],
      current: asInteger(obj.current, `${pPath}.current`, 0),
      target: asInteger(obj.target, `${pPath}.target`, 0),
      quantity: asInteger(obj.quantity, `${pPath}.quantity`, 0),
    };
  });
}

function validateReasons(raw: unknown, path: string): MaterialReasonSnapshot[] {
  if (raw === undefined || raw === null) {
    return [];
  }
  return asArray(raw, path).map((entry, idx) => {
    const rPath = `${path}[${idx}]`;
    const obj = asRecord(entry, rPath);
    return {
      name: asString(obj.name, `${rPath}.name`),
      hoyo_id: asNullableInteger(obj.hoyo_id, `${rPath}.hoyo_id`),
      team: asNullableString(obj.team, `${rPath}.team`),
      quantity: asInteger(obj.quantity ?? 0, `${rPath}.quantity`, 0),
      purposes: validatePurposes(obj.purposes, `${rPath}.purposes`),
    };
  });
}

function validateResinStep(raw: unknown, idx: number): ResinStepSnapshot {
  const path = `resin_plan.steps[${idx}]`;
  const obj = asRecord(raw, path);
  return {
    tier: asInteger(obj.tier, `${path}.tier`, 1),
    category: asString(obj.category, `${path}.category`),
    key: asString(obj.key, `${path}.key`),
    source: asString(obj.source, `${path}.source`, true),
    region: asNullableString(obj.region, `${path}.region`),
    runs: asInteger(obj.runs, `${path}.runs`, 0),
    resin_per_run: asInteger(obj.resin_per_run, `${path}.resin_per_run`, 0),
    total_resin: asInteger(obj.total_resin, `${path}.total_resin`, 0),
    condensed_runs: asInteger(obj.condensed_runs, `${path}.condensed_runs`, 0),
    single_runs: asInteger(obj.single_runs, `${path}.single_runs`, 0),
    condensed_eligible: asBoolean(
      obj.condensed_eligible,
      `${path}.condensed_eligible`,
    ),
    materials: asStringArray(obj.materials, `${path}.materials`),
    short_by_total: asNullableInteger(
      obj.short_by_total,
      `${path}.short_by_total`,
    ),
    characters: asStringArray(obj.characters, `${path}.characters`),
    reasons: validateReasons(obj.reasons, `${path}.reasons`),
    icon: asNullableString(obj.icon, `${path}.icon`),
    notes: asString(obj.notes ?? "", `${path}.notes`, true),
  };
}

function validateOverworldTask(
  raw: unknown,
  idx: number,
): OverworldTaskSnapshot {
  const path = `resin_plan.overworld_tasks[${idx}]`;
  const obj = asRecord(raw, path);
  const item_id = asNullableInteger(obj.item_id, `${path}.item_id`);
  const name = asString(obj.name, `${path}.name`);
  return {
    page_id: asOptionalPageId(obj.page_id, `${path}.page_id`),
    item_key: itemKeyOf({ item_key: obj.item_key as string | undefined, item_id, name }),
    item_id,
    name,
    type: asString(obj.type, `${path}.type`),
    source: asString(obj.source ?? "", `${path}.source`, true),
    region: asNullableString(obj.region, `${path}.region`),
    short_by: asNullableInteger(obj.short_by, `${path}.short_by`),
    map_link: asNullableString(obj.map_link, `${path}.map_link`),
    icon: asNullableString(obj.icon, `${path}.icon`),
    characters: asStringArray(obj.characters, `${path}.characters`),
    reasons: validateReasons(obj.reasons, `${path}.reasons`),
    back_at_utc: asNullableString(obj.back_at_utc, `${path}.back_at_utc`),
  };
}

function validateResinPlan(raw: unknown): ResinPlanSnapshot {
  const obj = asRecord(raw, "resin_plan");
  const stepsRaw = asArray(obj.steps, "resin_plan.steps");
  const overworldRaw = asArray(
    obj.overworld_tasks,
    "resin_plan.overworld_tasks",
  );
  return {
    budget: validateResinBudget(obj.budget),
    allocated_resin: asInteger(
      obj.allocated_resin,
      "resin_plan.allocated_resin",
      0,
    ),
    unallocated_resin: asInteger(
      obj.unallocated_resin,
      "resin_plan.unallocated_resin",
      0,
    ),
    total_condensed: asInteger(
      obj.total_condensed,
      "resin_plan.total_condensed",
      0,
    ),
    deferred_weekly_bosses: asStringArray(
      obj.deferred_weekly_bosses,
      "resin_plan.deferred_weekly_bosses",
    ),
    notes: asStringArray(obj.notes, "resin_plan.notes"),
    steps: stepsRaw.map((step, idx) => validateResinStep(step, idx)),
    overworld_tasks: overworldRaw.map((task, idx) =>
      validateOverworldTask(task, idx),
    ),
    // Older snapshots don't say; they were all planned balanced.
    ...(obj.mode === undefined ? {} : { mode: validateResinMode(obj.mode) }),
  };
}

const RESIN_MODES: readonly ResinMode[] = ["balanced", "finish_first"];

function validateResinMode(raw: unknown): ResinMode {
  const mode = asString(raw, "resin_plan.mode");
  if (!(RESIN_MODES as readonly string[]).includes(mode)) {
    fail400(`resin_plan.mode: must be one of ${RESIN_MODES.join(", ")}`);
  }
  return mode as ResinMode;
}

function validateMetaSummary(raw: unknown): MetaSummarySnapshot | null {
  if (raw === null) return null;
  const obj = asRecord(raw, "meta");
  return {
    version: asString(obj.version, "meta.version"),
    game_version: asString(obj.game_version, "meta.game_version"),
    generated_at: asIsoDate(obj.generated_at, "meta.generated_at"),
  };
}

function validateTeam(raw: unknown, idx: number): TeamSnapshot {
  const path = `teams[${idx}]`;
  const obj = asRecord(raw, path);

  const membersRaw = asArray(obj.members, `${path}.members`);
  const members: TeamMemberSnapshot[] = membersRaw.map((m, mIdx) => {
    const mPath = `${path}.members[${mIdx}]`;
    const mObj = asRecord(m, mPath);
    const result: TeamMemberSnapshot = {
      hoyo_id: asNullableInteger(mObj.hoyo_id, `${mPath}.hoyo_id`),
      name: asNullableString(mObj.name, `${mPath}.name`),
    };
    if (mObj.page_id !== undefined) {
      result.page_id = asString(mObj.page_id, `${mPath}.page_id`, true);
    }
    return result;
  });

  const slotsRaw = asArray(obj.slots, `${path}.slots`);
  const slots: TeamSlotSnapshot[] = slotsRaw.map((s, sIdx) => {
    const sPath = `${path}.slots[${sIdx}]`;
    const sObj = asRecord(s, sPath);
    return {
      slot_index: asInteger(sObj.slot_index, `${sPath}.slot_index`, 0),
      requested_character: asString(
        sObj.requested_character,
        `${sPath}.requested_character`,
      ),
      role: asString(sObj.role, `${sPath}.role`),
      required: asBoolean(sObj.required, `${sPath}.required`),
      assigned_character: asNullableString(
        sObj.assigned_character,
        `${sPath}.assigned_character`,
      ),
      assigned_hoyo_id: asNullableInteger(
        sObj.assigned_hoyo_id,
        `${sPath}.assigned_hoyo_id`,
      ),
      is_substitute: asBoolean(sObj.is_substitute, `${sPath}.is_substitute`),
      substitutes_listed: asStringArray(
        sObj.substitutes_listed,
        `${sPath}.substitutes_listed`,
      ),
      in_meta: asBoolean(sObj.in_meta, `${sPath}.in_meta`),
    };
  });

  const team: TeamSnapshot = {
    key: asString(obj.key ?? "", `${path}.key`, true),
    name: asString(obj.name, `${path}.name`),
    archetype: asString(obj.archetype ?? "", `${path}.archetype`, true),
    mode: asNullableString(obj.mode, `${path}.mode`),
    meta_rank: asNullableInteger(obj.meta_rank, `${path}.meta_rank`),
    usage_pct: asNullableNumber(obj.usage_pct, `${path}.usage_pct`),
    active: asBoolean(obj.active, `${path}.active`),
    readiness_pct: asNullableInteger(
      obj.readiness_pct,
      `${path}.readiness_pct`,
    ),
    is_ready:
      obj.is_ready === null || obj.is_ready === undefined
        ? null
        : asBoolean(obj.is_ready, `${path}.is_ready`),
    notes: asString(obj.notes ?? "", `${path}.notes`, true),
    icon_url: asNullableString(obj.icon_url, `${path}.icon_url`),
    members,
    slots,
  };

  if (obj.page_id !== undefined) {
    team.page_id = asString(obj.page_id, `${path}.page_id`, true);
  }
  // Older snapshots don't have a state; the app falls back to `active`.
  if (obj.state !== undefined) {
    const state = asString(obj.state, `${path}.state`);
    if (!(TEAM_STATES as readonly string[]).includes(state)) {
      fail400(`${path}.state: must be one of ${TEAM_STATES.join(", ")}`);
    }
    team.state = state as TeamState;
  }
  // Older snapshots don't have it; null means the planner couldn't work it out.
  if (obj.account_potential !== undefined) {
    team.account_potential = asNullableInteger(
      obj.account_potential,
      `${path}.account_potential`,
      0,
      100,
    );
  }
  return team;
}

function validateTalents(raw: unknown, path: string): TalentsSnapshot | null {
  if (raw === null || raw === undefined) return null;
  const obj = asRecord(raw, path);
  return {
    normal: asInteger(obj.normal, `${path}.normal`, 1),
    skill: asInteger(obj.skill, `${path}.skill`, 1),
    burst: asInteger(obj.burst, `${path}.burst`, 1),
  };
}

function validateTargetTalents(
  raw: unknown,
  path: string,
): TargetTalentsSnapshot {
  const obj = asRecord(raw, path);
  return {
    normal: asNullableInteger(obj.normal, `${path}.normal`, 1),
    skill: asNullableInteger(obj.skill, `${path}.skill`, 1),
    burst: asNullableInteger(obj.burst, `${path}.burst`, 1),
  };
}

function validateWeaponSnapshot(raw: unknown, path: string): WeaponSnapshot {
  const obj = asRecord(raw, path);
  return {
    hoyo_id: asInteger(obj.hoyo_id, `${path}.hoyo_id`),
    name: asString(obj.name, `${path}.name`),
    rarity: asInteger(obj.rarity, `${path}.rarity`, 1),
    level: asInteger(obj.level, `${path}.level`, 1),
    ascension: asInteger(obj.ascension, `${path}.ascension`, 0),
    refinement: asInteger(obj.refinement, `${path}.refinement`, 1),
    icon: asNullableString(obj.icon, `${path}.icon`),
    label: asString(obj.label ?? "", `${path}.label`, true),
  };
}

function validateArtifactStat(
  raw: unknown,
  path: string,
): ArtifactStatSnapshot {
  const obj = asRecord(raw, path);
  return {
    name: asString(obj.name, `${path}.name`),
    value: asString(obj.value, `${path}.value`, true),
    rolls: asInteger(obj.rolls ?? 0, `${path}.rolls`, 0),
  };
}

function validateArtifact(raw: unknown, path: string): ArtifactSnapshot {
  const obj = asRecord(raw, path);
  const subsRaw = asArray(obj.sub_stats ?? [], `${path}.sub_stats`);
  return {
    id: asInteger(obj.id, `${path}.id`),
    name: asString(obj.name, `${path}.name`),
    slot: asString(obj.slot, `${path}.slot`),
    set_name: asString(obj.set_name ?? "", `${path}.set_name`, true),
    rarity: asInteger(obj.rarity, `${path}.rarity`, 1),
    level: asInteger(obj.level, `${path}.level`, 0),
    main_stat: validateArtifactStat(obj.main_stat, `${path}.main_stat`),
    sub_stats: subsRaw.map((s, idx) =>
      validateArtifactStat(s, `${path}.sub_stats[${idx}]`),
    ),
    icon: asNullableString(obj.icon, `${path}.icon`),
  };
}

function validateCharacterStat(
  raw: unknown,
  path: string,
): CharacterStatSnapshot {
  const obj = asRecord(raw, path);
  return {
    name: asString(obj.name, `${path}.name`),
    final: asString(obj.final, `${path}.final`, true),
    base: asString(obj.base ?? "", `${path}.base`, true),
    add: asString(obj.add ?? "", `${path}.add`, true),
  };
}

function validateRosterCharacter(
  raw: unknown,
  path: string,
): RosterCharacterSnapshot | null {
  if (raw === null || raw === undefined) return null;
  const obj = asRecord(raw, path);
  const artifactsRaw = asArray(obj.artifacts ?? [], `${path}.artifacts`);
  const statsRaw = asArray(obj.stats ?? [], `${path}.stats`);
  return {
    hoyo_id: asInteger(obj.hoyo_id, `${path}.hoyo_id`),
    name: asString(obj.name, `${path}.name`),
    element: asString(obj.element, `${path}.element`),
    weapon_type: asString(obj.weapon_type, `${path}.weapon_type`),
    rarity: asInteger(obj.rarity, `${path}.rarity`, 1),
    level: asInteger(obj.level, `${path}.level`, 1),
    ascension: asInteger(obj.ascension, `${path}.ascension`, 0),
    ascension_ambiguous: asBoolean(
      obj.ascension_ambiguous,
      `${path}.ascension_ambiguous`,
    ),
    constellation: asInteger(obj.constellation, `${path}.constellation`, 0),
    talents: validateTalents(obj.talents, `${path}.talents`),
    weapon: validateWeaponSnapshot(obj.weapon, `${path}.weapon`),
    icon: asNullableString(obj.icon, `${path}.icon`),
    display_image: asNullableString(obj.display_image, `${path}.display_image`),
    talent_icons: asStringArray(
      obj.talent_icons ?? [],
      `${path}.talent_icons`,
    ),
    equipped_set_summary: asString(
      obj.equipped_set_summary ?? "",
      `${path}.equipped_set_summary`,
      true,
    ),
    artifacts: artifactsRaw.map((a, idx) =>
      validateArtifact(a, `${path}.artifacts[${idx}]`),
    ),
    stats: statsRaw.map((s, idx) =>
      validateCharacterStat(s, `${path}.stats[${idx}]`),
    ),
  };
}

function validateRecommendation(
  raw: unknown,
  path: string,
): CharacterRecommendationSnapshot | null {
  if (raw === null || raw === undefined) return null;
  const obj = asRecord(raw, path);
  const validWeaponsRaw = asArray(
    obj.valid_weapons ?? [],
    `${path}.valid_weapons`,
  );
  const filteredWeaponsRaw = asArray(
    obj.filtered_weapons ?? [],
    `${path}.filtered_weapons`,
  );

  const valid_weapons: RecommendedWeaponSnapshot[] = validWeaponsRaw.map(
    (w, wIdx) => {
      const wPath = `${path}.valid_weapons[${wIdx}]`;
      const wObj = asRecord(w, wPath);
      return {
        name: asString(wObj.name, `${wPath}.name`),
        rarity: asInteger(wObj.rarity, `${wPath}.rarity`, 1),
        rank: asInteger(wObj.rank, `${wPath}.rank`, 1),
        refinement: asNullableInteger(wObj.refinement, `${wPath}.refinement`),
        notes: asString(wObj.notes ?? "", `${wPath}.notes`, true),
      };
    },
  );

  const filtered_weapons: FilteredWeaponSnapshot[] = filteredWeaponsRaw.map(
    (fw, fIdx) => {
      const fPath = `${path}.filtered_weapons[${fIdx}]`;
      const fObj = asRecord(fw, fPath);
      return {
        name: asString(fObj.name, `${fPath}.name`),
        reason: asString(fObj.reason ?? "", `${fPath}.reason`, true),
      };
    },
  );

  return {
    in_meta: asBoolean(obj.in_meta, `${path}.in_meta`),
    meta_role: asNullableString(obj.meta_role, `${path}.meta_role`),
    meta_tier: asNullableString(obj.meta_tier, `${path}.meta_tier`),
    build_status: asString(obj.build_status, `${path}.build_status`),
    build_check: asString(obj.build_check ?? "", `${path}.build_check`, true),
    recommended_set: asString(
      obj.recommended_set ?? "",
      `${path}.recommended_set`,
      true,
    ),
    matched_set: asString(obj.matched_set ?? "", `${path}.matched_set`, true),
    weapon_target: asString(
      obj.weapon_target ?? "",
      `${path}.weapon_target`,
      true,
    ),
    valid_weapons,
    filtered_weapons,
    target_level: asNullableInteger(obj.target_level, `${path}.target_level`),
    target_talents: validateTargetTalents(
      obj.target_talents,
      `${path}.target_talents`,
    ),
    weapon_level_ready: asBoolean(
      obj.weapon_level_ready,
      `${path}.weapon_level_ready`,
    ),
    guaranteed_ready: asBoolean(
      obj.guaranteed_ready,
      `${path}.guaranteed_ready`,
    ),
    artifacts_ready: asBoolean(obj.artifacts_ready, `${path}.artifacts_ready`),
    readiness_score: asFiniteNumber(
      obj.readiness_score,
      `${path}.readiness_score`,
    ),
    building: asBoolean(obj.building, `${path}.building`),
    priority: asNullableInteger(obj.priority, `${path}.priority`),
    manual_override: asBoolean(
      obj.manual_override ?? false,
      `${path}.manual_override`,
    ),
  };
}

function validateCharacterEntry(
  raw: unknown,
  idx: number,
): CharacterEntrySnapshot {
  const path = `characters[${idx}]`;
  const obj = asRecord(raw, path);
  return {
    page_id: asNullableString(obj.page_id, `${path}.page_id`),
    hoyo_id: asNullableInteger(obj.hoyo_id, `${path}.hoyo_id`),
    name: asString(obj.name, `${path}.name`),
    priority: asNullableInteger(obj.priority, `${path}.priority`),
    building: asBoolean(obj.building, `${path}.building`),
    build_status: asNullableString(obj.build_status, `${path}.build_status`),
    build_check: asString(obj.build_check ?? "", `${path}.build_check`, true),
    recommended_set: asString(
      obj.recommended_set ?? "",
      `${path}.recommended_set`,
      true,
    ),
    icon: asNullableString(obj.icon, `${path}.icon`),
    cover: asNullableString(obj.cover, `${path}.cover`),
    roster: validateRosterCharacter(obj.roster, `${path}.roster`),
    recommendation: validateRecommendation(
      obj.recommendation,
      `${path}.recommendation`,
    ),
    needs: validateNeeds(obj.needs, `${path}.needs`),
  };
}

function validateNeeds(raw: unknown, path: string): CharacterNeedSnapshot[] {
  if (raw === undefined || raw === null) {
    return [];
  }
  return asArray(raw, path).map((entry, idx) => {
    const needPath = `${path}[${idx}]`;
    const obj = asRecord(entry, needPath);
    const item_id = asNullableInteger(obj.item_id, `${needPath}.item_id`);
    const name = asString(obj.name, `${needPath}.name`);
    return {
      item_key: itemKeyOf({ item_key: obj.item_key as string | undefined, item_id, name }),
      item_id,
      name,
      quantity: asInteger(obj.quantity, `${needPath}.quantity`, 0),
      material_short_by: asNullableInteger(obj.material_short_by, `${needPath}.material_short_by`),
      purposes: validatePurposes(obj.purposes, `${needPath}.purposes`),
    };
  });
}

/** Notion page IDs are optional: snapshots built without Notion carry none. */
function asOptionalPageId(value: unknown, path: string): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  return asString(value, path, true);
}

function validateMaterial(raw: unknown, idx: number): MaterialSnapshot {
  const path = `materials[${idx}]`;
  const obj = asRecord(raw, path);
  const item_id = asNullableInteger(obj.item_id, `${path}.item_id`);
  const name = asString(obj.name, `${path}.name`);
  return {
    page_id: asOptionalPageId(obj.page_id, `${path}.page_id`),
    item_key: itemKeyOf({ item_key: obj.item_key as string | undefined, item_id, name }),
    item_id,
    name,
    type: asString(obj.type, `${path}.type`),
    source: asString(obj.source ?? "", `${path}.source`, true),
    region: asNullableString(obj.region, `${path}.region`),
    farm_days: asStringArray(obj.farm_days, `${path}.farm_days`),
    resin_cost: asNullableInteger(obj.resin_cost, `${path}.resin_cost`),
    short_by: asNullableInteger(obj.short_by, `${path}.short_by`),
    back_at: asNullableString(obj.back_at, `${path}.back_at`),
    map_link: asNullableString(obj.map_link, `${path}.map_link`),
    icon: asNullableString(obj.icon, `${path}.icon`),
  };
}

const OCULUS_KINDS = new Set<OculusKind>([
  "anemoculus",
  "geoculus",
  "electroculus",
  "dendroculus",
  "hydroculus",
  "pyroculus",
  "lunoculus",
  "cryoculus",
]);
const MAX_REGIONS = 64;
const MAX_AREAS_PER_REGION = 64;

function asPercent(value: unknown, path: string): number {
  // HoYoLAB can report a little over 100% for an area, never far over.
  const n = asFiniteNumber(value, path);
  if (n < 0 || n > 200) {
    fail400(`${path}: must be between 0 and 200`);
  }
  return n;
}

function asOculusKind(value: unknown, path: string): OculusKind {
  const kind = asString(value, path) as OculusKind;
  if (!OCULUS_KINDS.has(kind)) {
    fail400(`${path}: unknown oculus kind`);
  }
  return kind;
}

function validateExploration(raw: unknown): ExplorationSnapshot | null {
  if (raw === null || raw === undefined) return null;
  const obj = asRecord(raw, "exploration");
  const chests = asRecord(obj.chests, "exploration.chests");
  const regionsRaw = asArray(obj.regions, "exploration.regions");
  if (regionsRaw.length > MAX_REGIONS) {
    fail400(`exploration.regions: at most ${MAX_REGIONS} items`);
  }
  const regions: RegionExplorationSnapshot[] = regionsRaw.map((item, idx) => {
    const path = `exploration.regions[${idx}]`;
    const r = asRecord(item, path);
    const areasRaw = asArray(r.areas, `${path}.areas`);
    if (areasRaw.length > MAX_AREAS_PER_REGION) {
      fail400(`${path}.areas: at most ${MAX_AREAS_PER_REGION} items`);
    }
    return {
      id: asInteger(r.id, `${path}.id`, 0),
      parent_id: asInteger(r.parent_id, `${path}.parent_id`, 0),
      name: asString(r.name, `${path}.name`).trim(),
      explored: asPercent(r.explored, `${path}.explored`),
      icon: asString(r.icon ?? "", `${path}.icon`, true),
      offerings: asArray(r.offerings, `${path}.offerings`).map((o, oIdx) => {
        const oPath = `${path}.offerings[${oIdx}]`;
        const off = asRecord(o, oPath);
        return {
          name: asString(off.name, `${oPath}.name`).trim(),
          level: asInteger(off.level, `${oPath}.level`, 0),
        };
      }),
      areas: areasRaw.map((a, aIdx) => {
        const aPath = `${path}.areas[${aIdx}]`;
        const area = asRecord(a, aPath);
        return {
          name: asString(area.name, `${aPath}.name`).trim(),
          explored: asPercent(area.explored, `${aPath}.explored`),
        };
      }),
    };
  });

  let changes: ExplorationChangesSnapshot | null = null;
  if (obj.changes !== null && obj.changes !== undefined) {
    const c = asRecord(obj.changes, "exploration.changes");
    changes = {
      since_utc: asIsoDate(c.since_utc, "exploration.changes.since_utc"),
      chests_opened: asInteger(c.chests_opened, "exploration.changes.chests_opened", 0),
      oculi: asArray(c.oculi, "exploration.changes.oculi").map((o, idx) => {
        const path = `exploration.changes.oculi[${idx}]`;
        const rec = asRecord(o, path);
        return {
          kind: asOculusKind(rec.kind, `${path}.kind`),
          gained: asInteger(rec.gained, `${path}.gained`, 1),
        };
      }),
      achievements: asInteger(c.achievements, "exploration.changes.achievements", 0),
      percents: asArray(c.percents, "exploration.changes.percents").map((p, idx) => {
        const path = `exploration.changes.percents[${idx}]`;
        const rec = asRecord(p, path);
        return {
          region: asString(rec.region, `${path}.region`).trim(),
          area:
            rec.area === null || rec.area === undefined
              ? null
              : asString(rec.area, `${path}.area`).trim(),
          before: asPercent(rec.before, `${path}.before`),
          after: asPercent(rec.after, `${path}.after`),
        };
      }),
    };
  }

  return {
    as_of_utc: asIsoDate(obj.as_of_utc, "exploration.as_of_utc"),
    achievements: asInteger(obj.achievements, "exploration.achievements", 0),
    waypoints: asInteger(obj.waypoints, "exploration.waypoints", 0),
    domains: asInteger(obj.domains, "exploration.domains", 0),
    chests: {
      common: asInteger(chests.common, "exploration.chests.common", 0),
      exquisite: asInteger(chests.exquisite, "exploration.chests.exquisite", 0),
      precious: asInteger(chests.precious, "exploration.chests.precious", 0),
      luxurious: asInteger(chests.luxurious, "exploration.chests.luxurious", 0),
      remarkable: asInteger(chests.remarkable, "exploration.chests.remarkable", 0),
      total: asInteger(chests.total, "exploration.chests.total", 0),
    },
    oculi: asArray(obj.oculi, "exploration.oculi").map((o, idx) => {
      const path = `exploration.oculi[${idx}]`;
      const rec = asRecord(o, path);
      return {
        kind: asOculusKind(rec.kind, `${path}.kind`),
        count: asInteger(rec.count, `${path}.count`, 0),
      };
    }),
    regions,
    changes,
  };
}

const GUIDE_MATCH_KINDS = new Set<GuideMatchKind>([
  "world_quest",
  "puzzle",
  "achievement",
  "chest_route",
  "oculus_route",
  "shrine",
  "collectible",
  "local_legend",
  "unlock",
  "other",
]);
const GUIDE_VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const MAX_GUIDE_MATCHES = 2000;

function asGuideVideoId(value: unknown, path: string): string {
  const id = asString(value, path);
  if (!GUIDE_VIDEO_ID_RE.test(id)) fail400(`${path}: must be an 11-character video ID`);
  return id;
}

function asCappedArray(value: unknown, path: string, max: number): unknown[] {
  const arr = asArray(value, path);
  if (arr.length > max) fail400(`${path}: at most ${max} items`);
  return arr;
}

function validateGuideMatch(raw: unknown, path: string): GuideMatch {
  const m = asRecord(raw, path);
  const kind = asString(m.kind, `${path}.kind`) as GuideMatchKind;
  if (!GUIDE_MATCH_KINDS.has(kind)) fail400(`${path}.kind: unknown kind`);
  const matchedBy = asString(m.matched_by, `${path}.matched_by`);
  if (matchedBy !== "plain" && matchedBy !== "llm" && matchedBy !== "none") {
    fail400(`${path}.matched_by: must be plain, llm or none`);
  }
  if (m.dropped_reason !== null && m.dropped_reason !== "archon") {
    fail400(`${path}.dropped_reason: must be "archon" or null`);
  }
  let oculus: GuideMatch["oculus"] = null;
  if (m.oculus !== null && m.oculus !== undefined) {
    const o = asRecord(m.oculus, `${path}.oculus`);
    oculus = {
      element: asOculusKind(o.element, `${path}.oculus.element`),
      count: asInteger(o.count, `${path}.oculus.count`, 1),
    };
  }
  const series = asNullableString(m.series, `${path}.series`);
  if (series !== null && (!series.trim() || series.length > 300)) {
    fail400(`${path}.series: must be 1 to 300 characters`);
  }
  return {
    video_id: asGuideVideoId(m.video_id, `${path}.video_id`),
    kind,
    series,
    quests: asCappedArray(m.quests, `${path}.quests`, 20).map((q, i) => {
      const qPath = `${path}.quests[${i}]`;
      const rec = asRecord(q, qPath);
      return {
        chapter_id: asInteger(rec.chapter_id, `${qPath}.chapter_id`, 1),
        story_id: asNullableInteger(rec.story_id, `${qPath}.story_id`, 1),
      };
    }),
    achievement_ids: asCappedArray(m.achievement_ids, `${path}.achievement_ids`, 50).map((a, i) =>
      asInteger(a, `${path}.achievement_ids[${i}]`, 1),
    ),
    sub_areas: asCappedArray(m.sub_areas, `${path}.sub_areas`, 12).map((s, i) => {
      const name = asString(s, `${path}.sub_areas[${i}]`).trim();
      if (name.length > 80) fail400(`${path}.sub_areas[${i}]: at most 80 characters`);
      return name;
    }),
    oculus,
    prereq_video_ids: asCappedArray(m.prereq_video_ids, `${path}.prereq_video_ids`, 30).map((p, i) =>
      asGuideVideoId(p, `${path}.prereq_video_ids[${i}]`),
    ),
    dropped_reason: m.dropped_reason === "archon" ? "archon" : null,
    matched_by: matchedBy,
    auto_done: asShortNullableText(m.auto_done, `${path}.auto_done`, 200),
  };
}

function asShortNullableText(value: unknown, path: string, max: number): string | null {
  const text = asNullableString(value, path);
  if (text !== null && (!text.trim() || text.length > max)) {
    fail400(`${path}: must be 1 to ${max} characters`);
  }
  return text;
}

function asShortText(value: unknown, path: string, max: number): string {
  const text = asString(value, path);
  if (text.length > max) fail400(`${path}: at most ${max} characters`);
  return text;
}

function validateGuideOculi(raw: unknown): GuideOculusProgress[] {
  if (raw === null || raw === undefined) return [];
  return asCappedArray(raw, "guides.oculi", 8).map((o, i) => {
    const path = `guides.oculi[${i}]`;
    const rec = asRecord(o, path);
    return {
      element: asOculusKind(rec.element, `${path}.element`),
      collected: asInteger(rec.collected, `${path}.collected`, 0),
      tracked_total: asInteger(rec.tracked_total, `${path}.tracked_total`, 1),
      routes: asInteger(rec.routes, `${path}.routes`, 1),
    };
  });
}

function validatePlaylistAreas(raw: unknown): Record<string, string[]> {
  if (raw === null || raw === undefined) return {};
  const obj = asRecord(raw, "guides.playlist_areas");
  const entries = Object.entries(obj);
  if (entries.length > 200) fail400("guides.playlist_areas: at most 200 playlists");
  const out: Record<string, string[]> = {};
  for (const [id, names] of entries) {
    if (!/^[A-Za-z0-9_-]{10,64}$/.test(id)) fail400("guides.playlist_areas: keys must be playlist IDs");
    out[id] = asCappedArray(names, `guides.playlist_areas.${id}`, 64).map(
      (n, i) => asShortText(n, `guides.playlist_areas.${id}[${i}]`, 80),
    );
  }
  return out;
}

function validateGuidesMatch(raw: unknown): GuidesMatchSnapshot | null {
  if (raw === null || raw === undefined) return null;
  const obj = asRecord(raw, "guides");
  const amberVersion = asString(obj.amber_version, "guides.amber_version");
  if (!/^[0-9a-f]{12}$/.test(amberVersion)) fail400("guides.amber_version: must be 12 hex characters");
  const videos = asCappedArray(obj.videos, "guides.videos", MAX_GUIDE_MATCHES).map((v, i) =>
    validateGuideMatch(v, `guides.videos[${i}]`),
  );
  if (new Set(videos.map((v) => v.video_id)).size !== videos.length) {
    fail400("guides.videos: lists a video twice");
  }
  return {
    generated_at: asIsoDate(obj.generated_at, "guides.generated_at"),
    amber_version: amberVersion,
    videos,
    oculi: validateGuideOculi(obj.oculi),
    playlist_areas: validatePlaylistAreas(obj.playlist_areas),
    unmatched_areas: asCappedArray(obj.unmatched_areas ?? [], "guides.unmatched_areas", 50).map(
      (n, i) => asShortText(n, `guides.unmatched_areas[${i}]`, 200),
    ),
  };
}

export function validateSnapshotV1(raw: unknown): SnapshotV1 {
  const obj = asRecord(raw, "<root>");
  if (obj.schema_version !== 1) {
    fail400("schema_version: must equal 1");
  }

  const serverDay = asString(obj.server_day, "server_day");
  if (!SERVER_DAY_RE.test(serverDay)) {
    fail400("server_day: must be YYYY-MM-DD");
  }

  const teamsRaw = asArray(obj.teams, "teams");
  const charactersRaw = asArray(obj.characters, "characters");
  const materialsRaw = asArray(obj.materials, "materials");

  return {
    schema_version: 1,
    generated_at: asIsoDate(obj.generated_at, "generated_at"),
    server_day: serverDay,
    title: asString(obj.title, "title"),
    is_server_monday: asBoolean(obj.is_server_monday, "is_server_monday"),
    next_reset_utc: asIsoDate(obj.next_reset_utc, "next_reset_utc"),
    local_tz: asString(obj.local_tz, "local_tz"),
    respawn_hours: asNullableInteger(obj.respawn_hours, "respawn_hours", 1, 720),
    notes: validateDailyNotes(obj.notes),
    resin_plan: validateResinPlan(obj.resin_plan),
    meta: validateMetaSummary(obj.meta),
    teams: teamsRaw.map((t, idx) => validateTeam(t, idx)),
    characters: charactersRaw.map((c, idx) => validateCharacterEntry(c, idx)),
    materials: materialsRaw.map((m, idx) => validateMaterial(m, idx)),
    exploration: validateExploration(obj.exploration),
    guides: validateGuidesMatch(obj.guides),
    warnings: asStringArray(obj.warnings, "warnings"),
  };
}

function assertExactKeys(
  obj: Record<string, unknown>,
  path: string,
  required: readonly string[],
  optional: readonly string[] = [],
): void {
  const allowed = new Set([...required, ...optional]);
  for (const key of Object.keys(obj)) {
    if (!allowed.has(key)) {
      fail400(`${path}: unexpected field ${key}`);
    }
  }
  for (const key of required) {
    if (!(key in obj)) {
      fail400(`${path}: missing required field ${key}`);
    }
  }
}

export function validateMetaV1(raw: unknown): MetaDataV1 {
  const obj = asRecord(raw, "<root>");
  assertExactKeys(obj, "<root>", [
    "schema_version",
    "version",
    "generated_at",
    "game_version",
    "sources",
    "characters",
    "teams",
  ]);

  if (obj.schema_version !== 1) {
    fail400("schema_version: must equal 1");
  }

  const version = asString(obj.version, "version");
  if (!VERSION_RE.test(version)) {
    fail400("version: invalid format");
  }

  const generatedAt = asTzAwareDatetime(obj.generated_at, "generated_at");
  const gameVersion = asString(obj.game_version, "game_version").trim();

  const sourcesRaw = asArray(obj.sources, "sources");
  if (sourcesRaw.length < 1) {
    fail400("sources: must contain at least 1 item(s)");
  }
  const sources: MetaSourceV1[] = sourcesRaw.map((item, idx) => {
    const path = `sources[${idx}]`;
    const sObj = asRecord(item, path);
    assertExactKeys(sObj, path, ["name", "url", "kind", "fetched_at"]);
    const urlStr = asString(sObj.url, `${path}.url`).trim();
    let parsedUrl: URL;
    try {
      parsedUrl = new URL(urlStr);
    } catch {
      fail400(`${path}.url: must be an http:// or https:// URL`);
    }
    if (
      (parsedUrl.protocol !== "http:" && parsedUrl.protocol !== "https:") ||
      !parsedUrl.host
    ) {
      fail400(`${path}.url: must be an http:// or https:// URL`);
    }
    const kind = asString(sObj.kind, `${path}.kind`) as MetaSourceKind;
    if (!VALID_SOURCE_KINDS.has(kind)) {
      fail400(`${path}.kind: invalid source kind`);
    }
    return {
      name: asString(sObj.name, `${path}.name`).trim(),
      url: urlStr,
      kind,
      fetched_at: asTzAwareDatetime(sObj.fetched_at, `${path}.fetched_at`),
    };
  });

  const charsRaw = asArray(obj.characters, "characters");
  if (charsRaw.length < 1) {
    fail400("characters: must contain at least 1 item(s)");
  }
  const seenCharNames = new Set<string>();
  const characters: MetaCharacterV1[] = charsRaw.map((item, idx) => {
    const path = `characters[${idx}]`;
    const cObj = asRecord(item, path);
    assertExactKeys(
      cObj,
      path,
      [
        "name",
        "tier",
        "role",
        "key_constellations",
        "stop_points",
        "recommended_sets",
        "main_stats",
        "ranked_weapons",
      ],
      ["hoyo_id"],
    );

    const name = asString(cObj.name, `${path}.name`).trim();
    const folded = name.toLowerCase();
    if (seenCharNames.has(folded)) {
      fail400(`${path}.name: duplicate character ${name}`);
    }
    seenCharNames.add(folded);

    const hoyoId =
      cObj.hoyo_id === undefined || cObj.hoyo_id === null
        ? null
        : asInteger(cObj.hoyo_id, `${path}.hoyo_id`, 1);

    const tier = asString(cObj.tier, `${path}.tier`) as MetaTier;
    if (!VALID_TIERS.has(tier)) {
      fail400(`${path}.tier: invalid tier`);
    }
    const role = asString(cObj.role, `${path}.role`) as MetaRole;
    if (!VALID_ROLES.has(role)) {
      fail400(`${path}.role: invalid role`);
    }

    const constRaw = asArray(
      cObj.key_constellations,
      `${path}.key_constellations`,
    );
    const keyConstellations: number[] = [];
    let prevConst = 0;
    for (let cIdx = 0; cIdx < constRaw.length; cIdx++) {
      const val = asInteger(
        constRaw[cIdx],
        `${path}.key_constellations[${cIdx}]`,
        1,
        6,
      );
      if (val <= prevConst) {
        fail400(
          `${path}.key_constellations[${cIdx}]: must be unique and strictly ascending`,
        );
      }
      prevConst = val;
      keyConstellations.push(val);
    }

    const spPath = `${path}.stop_points`;
    const spObj = asRecord(cObj.stop_points, spPath);
    assertExactKeys(
      spObj,
      spPath,
      [
        "target_level",
        "talent_priority",
        "talent_targets",
        "er_target",
        "substat_targets",
      ],
      ["stat_benchmarks"],
    );
    const prioRaw = asArray(
      spObj.talent_priority,
      `${spPath}.talent_priority`,
    );
    if (prioRaw.length < 1 || prioRaw.length > 3) {
      fail400(`${spPath}.talent_priority: must contain 1 to 3 item(s)`);
    }
    const seenSlots = new Set<MetaTalentSlot>();
    const talentPriority: MetaTalentSlot[] = prioRaw.map((slotItem, sIdx) => {
      const slot = asString(
        slotItem,
        `${spPath}.talent_priority[${sIdx}]`,
      ) as MetaTalentSlot;
      if (!VALID_TALENT_SLOTS.has(slot) || seenSlots.has(slot)) {
        fail400(`${spPath}.talent_priority[${sIdx}]: invalid or duplicate slot`);
      }
      seenSlots.add(slot);
      return slot;
    });
    const ttObj = asRecord(
      spObj.talent_targets,
      `${spPath}.talent_targets`,
    );
    assertExactKeys(ttObj, `${spPath}.talent_targets`, [
      "normal",
      "skill",
      "burst",
    ]);
    const erTarget = asFiniteNumber(spObj.er_target, `${spPath}.er_target`);
    if (erTarget < 100 || erTarget > 400) {
      fail400(`${spPath}.er_target: must be between 100 and 400`);
    }
    const substatTargets = asArray(
      spObj.substat_targets,
      `${spPath}.substat_targets`,
    );
    if (substatTargets.length < 1) {
      fail400(`${spPath}.substat_targets: must contain at least 1 item(s)`);
    }
    const substats = substatTargets.map((st, stIdx) =>
      asString(st, `${spPath}.substat_targets[${stIdx}]`).trim(),
    );

    const benchmarks: StatBenchmarkV1[] = [];
    if (spObj.stat_benchmarks !== undefined) {
      const benchRaw = asArray(
        spObj.stat_benchmarks,
        `${spPath}.stat_benchmarks`,
      );
      for (let bIdx = 0; bIdx < benchRaw.length; bIdx++) {
        const bPath = `${spPath}.stat_benchmarks[${bIdx}]`;
        const bObj = asRecord(benchRaw[bIdx], bPath);
        assertExactKeys(bObj, bPath, ["stat", "min_value"]);
        const minVal = asFiniteNumber(bObj.min_value, `${bPath}.min_value`);
        if (minVal < 0) {
          fail400(`${bPath}.min_value: must be at least 0`);
        }
        benchmarks.push({
          stat: asString(bObj.stat, `${bPath}.stat`).trim(),
          min_value: minVal,
        });
      }
    }

    const stopPoints: MetaStopPointsV1 = {
      target_level: asInteger(
        spObj.target_level,
        `${spPath}.target_level`,
        1,
        90,
      ),
      talent_priority: talentPriority,
      talent_targets: {
        normal: asInteger(ttObj.normal, `${spPath}.talent_targets.normal`, 1, 10),
        skill: asInteger(ttObj.skill, `${spPath}.talent_targets.skill`, 1, 10),
        burst: asInteger(ttObj.burst, `${spPath}.talent_targets.burst`, 1, 10),
      },
      er_target: erTarget,
      substat_targets: substats,
      ...(spObj.stat_benchmarks !== undefined
        ? { stat_benchmarks: benchmarks }
        : {}),
    };

    const setsRaw = asArray(
      cObj.recommended_sets,
      `${path}.recommended_sets`,
    );
    if (setsRaw.length < 1) {
      fail400(`${path}.recommended_sets: must contain at least 1 item(s)`);
    }
    const recommendedSets: ArtifactSetOptionV1[] = setsRaw.map((opt, oIdx) => {
      const oPath = `${path}.recommended_sets[${oIdx}]`;
      const oObj = asRecord(opt, oPath);
      assertExactKeys(oObj, oPath, ["pieces"], ["notes"]);
      const piecesRaw = asArray(oObj.pieces, `${oPath}.pieces`);
      if (piecesRaw.length < 1 || piecesRaw.length > 2) {
        fail400(`${oPath}.pieces: must contain 1 or 2 item(s)`);
      }
      let totalCount = 0;
      const pieces: ArtifactSetPieceV1[] = piecesRaw.map((p, pIdx) => {
        const pPath = `${oPath}.pieces[${pIdx}]`;
        const pObj = asRecord(p, pPath);
        assertExactKeys(pObj, pPath, ["set_name", "count"]);
        const count = asInteger(pObj.count, `${pPath}.count`);
        if (count !== 2 && count !== 4) {
          fail400(`${pPath}.count: must be 2 or 4`);
        }
        totalCount += count;
        return {
          set_name: asString(pObj.set_name, `${pPath}.set_name`).trim(),
          count,
        };
      });
      if (totalCount !== 4) {
        fail400(`${oPath}.pieces: piece counts must sum to 4`);
      }
      return {
        pieces,
        ...(oObj.notes !== undefined
          ? { notes: asString(oObj.notes, `${oPath}.notes`, true).trim() }
          : {}),
      };
    });

    const msPath = `${path}.main_stats`;
    const msObj = asRecord(cObj.main_stats, msPath);
    assertExactKeys(msObj, msPath, ["sands", "goblet", "circlet"]);
    const mainStats: MetaMainStatsV1 = {
      sands: asArray(msObj.sands, `${msPath}.sands`).map((s, sIdx) =>
        asString(s, `${msPath}.sands[${sIdx}]`).trim(),
      ),
      goblet: asArray(msObj.goblet, `${msPath}.goblet`).map((s, sIdx) =>
        asString(s, `${msPath}.goblet[${sIdx}]`).trim(),
      ),
      circlet: asArray(msObj.circlet, `${msPath}.circlet`).map((s, sIdx) =>
        asString(s, `${msPath}.circlet[${sIdx}]`).trim(),
      ),
    };
    if (
      mainStats.sands.length < 1 ||
      mainStats.goblet.length < 1 ||
      mainStats.circlet.length < 1
    ) {
      fail400(`${msPath}: sands, goblet, and circlet must be non-empty`);
    }

    const weaponsRaw = asArray(cObj.ranked_weapons, `${path}.ranked_weapons`);
    if (weaponsRaw.length < 1) {
      fail400(`${path}.ranked_weapons: must contain at least 1 item(s)`);
    }
    let prevRank = 0;
    const rankedWeapons: MetaWeaponV1[] = weaponsRaw.map((w, wIdx) => {
      const wPath = `${path}.ranked_weapons[${wIdx}]`;
      const wObj = asRecord(w, wPath);
      assertExactKeys(
        wObj,
        wPath,
        ["name", "rarity", "rank"],
        ["refinement", "notes"],
      );
      const rarity = asInteger(wObj.rarity, `${wPath}.rarity`);
      if (rarity !== 3 && rarity !== 4 && rarity !== 5) {
        fail400(`${wPath}.rarity: must be 3, 4, or 5`);
      }
      const rank = asInteger(wObj.rank, `${wPath}.rank`, 1);
      if (rank <= prevRank) {
        fail400(`${wPath}.rank: must be unique and strictly ascending`);
      }
      prevRank = rank;
      const refinement =
        wObj.refinement === undefined || wObj.refinement === null
          ? null
          : asInteger(wObj.refinement, `${wPath}.refinement`, 1, 5);
      return {
        name: asString(wObj.name, `${wPath}.name`).trim(),
        rarity,
        rank,
        ...(wObj.refinement !== undefined ? { refinement } : {}),
        ...(wObj.notes !== undefined
          ? { notes: asString(wObj.notes, `${wPath}.notes`, true).trim() }
          : {}),
      };
    });

    return {
      name,
      ...(cObj.hoyo_id !== undefined ? { hoyo_id: hoyoId } : {}),
      tier,
      role,
      key_constellations: keyConstellations,
      stop_points: stopPoints,
      recommended_sets: recommendedSets,
      main_stats: mainStats,
      ranked_weapons: rankedWeapons,
    };
  });

  const teamsRaw = asArray(obj.teams, "teams");
  if (teamsRaw.length < 1) {
    fail400("teams: must contain at least 1 item(s)");
  }
  const seenTeamKeys = new Set<string>();
  const teams: MetaTeamV1[] = teamsRaw.map((item, idx) => {
    const path = `teams[${idx}]`;
    const tObj = asRecord(item, path);
    assertExactKeys(
      tObj,
      path,
      ["key", "name", "archetype", "rank", "slots"],
      ["usage_pct", "mode", "notes"],
    );
    const key = asString(tObj.key, `${path}.key`);
    if (!TEAM_KEY_RE.test(key)) {
      fail400(`${path}.key: invalid team key`);
    }
    if (seenTeamKeys.has(key)) {
      fail400(`${path}.key: duplicate team key ${key}`);
    }
    seenTeamKeys.add(key);

    let usagePct: number | null | undefined;
    if (tObj.usage_pct !== undefined) {
      if (tObj.usage_pct === null) {
        usagePct = null;
      } else {
        usagePct = asFiniteNumber(tObj.usage_pct, `${path}.usage_pct`);
        if (usagePct < 0 || usagePct > 100) {
          fail400(`${path}.usage_pct: must be between 0 and 100`);
        }
      }
    }

    let mode: MetaTeamMode = "abyss";
    if (tObj.mode !== undefined) {
      mode = asString(tObj.mode, `${path}.mode`) as MetaTeamMode;
      if (!VALID_TEAM_MODES.has(mode)) {
        fail400(`${path}.mode: invalid team mode`);
      }
    }

    const slotsRaw = asArray(tObj.slots, `${path}.slots`);
    if (slotsRaw.length !== 4) {
      fail400(`${path}.slots: must contain exactly 4 item(s)`);
    }
    const seenSlotChars = new Set<string>();
    const slots: MetaTeamSlotV1[] = slotsRaw.map((slotItem, sIdx) => {
      const sPath = `${path}.slots[${sIdx}]`;
      const sObj = asRecord(slotItem, sPath);
      assertExactKeys(sObj, sPath, [
        "character",
        "role",
        "required",
        "substitutes",
      ]);
      const charName = asString(sObj.character, `${sPath}.character`).trim();
      const charFold = charName.toLowerCase();
      if (seenSlotChars.has(charFold)) {
        fail400(`${sPath}.character: duplicate character ${charName} in team`);
      }
      seenSlotChars.add(charFold);
      const role = asString(sObj.role, `${sPath}.role`) as MetaRole;
      if (!VALID_ROLES.has(role)) {
        fail400(`${sPath}.role: invalid role`);
      }
      const subsRaw = asArray(sObj.substitutes, `${sPath}.substitutes`);
      return {
        character: charName,
        role,
        required: asBoolean(sObj.required, `${sPath}.required`),
        substitutes: subsRaw.map((sub, subIdx) =>
          asString(sub, `${sPath}.substitutes[${subIdx}]`).trim(),
        ),
      };
    });

    return {
      key,
      name: asString(tObj.name, `${path}.name`).trim(),
      archetype: asString(tObj.archetype, `${path}.archetype`).trim(),
      rank: asInteger(tObj.rank, `${path}.rank`, 1),
      ...(tObj.usage_pct !== undefined ? { usage_pct: usagePct } : {}),
      mode,
      slots,
      ...(tObj.notes !== undefined
        ? { notes: asString(tObj.notes, `${path}.notes`, true).trim() }
        : {}),
    };
  });

  return {
    schema_version: 1,
    version,
    generated_at: generatedAt,
    game_version: gameVersion,
    sources,
    characters,
    teams,
  };
}

/* ---------- guides.json from the guides-match workflow ---------- */

const GUIDES_VIDEO_KEYS = [
  "video_id",
  "playlist_id",
  "version",
  "region",
  "title",
  "changed_at",
  "kind",
  "quests",
  "series",
  "achievement_ids",
  "sub_areas",
  "oculus",
  "prereq_video_ids",
  "prereq_from",
  "dropped_reason",
  "matched_by",
] as const;
const GUIDES_TEXT_MAX = 300;
const GAME_VERSION_RE = /^\d+\.\d+$/;
const PLAYLIST_ID_RE = /^[A-Za-z0-9_-]{10,64}$/;
const AMBER_VERSION_RE = /^[0-9a-f]{12}$/;

function asGuidesText(value: unknown, path: string, max = GUIDES_TEXT_MAX, pattern?: RegExp): string {
  if (typeof value !== "string" || !value.trim() || value.length > max) {
    fail400(`${path}: must be text of 1 to ${max} characters`);
  }
  if (pattern && !pattern.test(value)) fail400(`${path}: has the wrong format`);
  return value;
}

function asGuidesNullableText(value: unknown, path: string, pattern?: RegExp): string | null {
  return value === null ? null : asGuidesText(value, path, GUIDES_TEXT_MAX, pattern);
}

function asGuidesTimestamp(value: unknown, path: string): string {
  const text = asGuidesText(value, path, 40);
  if (!TZ_DATETIME_RE.test(text) || Number.isNaN(Date.parse(text))) {
    fail400(`${path}: must be a timestamp with a time zone`);
  }
  return text;
}

function asUnique<T>(values: T[], path: string): T[] {
  if (new Set(values).size !== values.length) fail400(`${path}: lists an item twice`);
  return values;
}

function asOneOf<T>(value: unknown, path: string, allowed: readonly T[]): T {
  if (!allowed.includes(value as T)) fail400(`${path}: must be one of ${allowed.map(String).join(", ")}`);
  return value as T;
}

function validateGuidesFileVideo(raw: unknown, path: string): GuidesFileVideoV1 {
  const v = asRecord(raw, path);
  assertExactKeys(v, path, GUIDES_VIDEO_KEYS);
  let oculus: GuidesFileVideoV1["oculus"] = null;
  if (v.oculus !== null) {
    const o = asRecord(v.oculus, `${path}.oculus`);
    assertExactKeys(o, `${path}.oculus`, ["element", "count"]);
    oculus = {
      element: asOculusKind(o.element, `${path}.oculus.element`),
      count: asInteger(o.count, `${path}.oculus.count`, 1),
    };
  }
  return {
    video_id: asGuideVideoId(v.video_id, `${path}.video_id`),
    playlist_id: asGuidesText(v.playlist_id, `${path}.playlist_id`, 64, PLAYLIST_ID_RE),
    version: asGuidesNullableText(v.version, `${path}.version`, GAME_VERSION_RE),
    region: asGuidesNullableText(v.region, `${path}.region`),
    title: asGuidesText(v.title, `${path}.title`),
    changed_at: asGuidesTimestamp(v.changed_at, `${path}.changed_at`),
    kind: asOneOf(v.kind, `${path}.kind`, [...GUIDE_MATCH_KINDS]),
    quests: asCappedArray(v.quests, `${path}.quests`, 20).map((q, i) => {
      const qPath = `${path}.quests[${i}]`;
      const rec = asRecord(q, qPath);
      assertExactKeys(rec, qPath, ["chapter_id", "story_id"]);
      return {
        chapter_id: asInteger(rec.chapter_id, `${qPath}.chapter_id`, 1),
        story_id: rec.story_id === null ? null : asInteger(rec.story_id, `${qPath}.story_id`, 1),
      };
    }),
    series: asGuidesNullableText(v.series, `${path}.series`),
    achievement_ids: asUnique(
      asCappedArray(v.achievement_ids, `${path}.achievement_ids`, 50).map((a, i) =>
        asInteger(a, `${path}.achievement_ids[${i}]`, 1),
      ),
      `${path}.achievement_ids`,
    ),
    sub_areas: asCappedArray(v.sub_areas, `${path}.sub_areas`, 12).map((s, i) =>
      asGuidesText(s, `${path}.sub_areas[${i}]`, 80),
    ),
    oculus,
    prereq_video_ids: asUnique(
      asCappedArray(v.prereq_video_ids, `${path}.prereq_video_ids`, 30).map((p, i) =>
        asGuideVideoId(p, `${path}.prereq_video_ids[${i}]`),
      ),
      `${path}.prereq_video_ids`,
    ),
    prereq_from: asOneOf(v.prereq_from, `${path}.prereq_from`, ["description", "llm", null] as const),
    dropped_reason: asOneOf(v.dropped_reason, `${path}.dropped_reason`, ["archon", null] as const),
    matched_by: asOneOf(v.matched_by, `${path}.matched_by`, ["plain", "llm", "none"] as const),
  };
}

/**
 * guides.json as uploaded by n8n. Strict, matching meta-n8n/schema/guides.schema.json
 * and gplanner's own reader (src/gplanner/guides.py), so the Worker never stores a
 * file gplanner would refuse.
 */
export function validateGuidesFileV1(raw: unknown): GuidesFileV1 {
  const obj = asRecord(raw, "<root>");
  assertExactKeys(obj, "<root>", ["schema_version", "generated_at", "amber_version", "min_version", "stats", "videos"]);
  if (obj.schema_version !== 1) fail400("schema_version: must be 1");
  const statsRaw = asRecord(obj.stats, "stats");
  assertExactKeys(statsRaw, "stats", ["videos", "plain", "llm", "none", "dropped"]);
  const stats = {
    videos: asInteger(statsRaw.videos, "stats.videos", 0),
    plain: asInteger(statsRaw.plain, "stats.plain", 0),
    llm: asInteger(statsRaw.llm, "stats.llm", 0),
    none: asInteger(statsRaw.none, "stats.none", 0),
    dropped: asInteger(statsRaw.dropped, "stats.dropped", 0),
  };
  const videos = asCappedArray(obj.videos, "videos", MAX_GUIDE_MATCHES).map((v, i) =>
    validateGuidesFileVideo(v, `videos[${i}]`),
  );
  asUnique(
    videos.map((v) => v.video_id),
    "videos",
  );
  if (stats.videos !== videos.length) {
    fail400(`stats.videos: says ${stats.videos} but there are ${videos.length}`);
  }
  return {
    schema_version: 1,
    generated_at: asGuidesTimestamp(obj.generated_at, "generated_at"),
    amber_version: asGuidesText(obj.amber_version, "amber_version", 12, AMBER_VERSION_RE),
    min_version: asGuidesText(obj.min_version, "min_version", 10, GAME_VERSION_RE),
    stats,
    videos,
  };
}
