import { HttpValidationError } from "./validate.ts";

/**
 * Collections from `gplanner collect`: the account data read with the HoYoLAB
 * cookies on the PC. The Worker checks the outline (which parts are there and
 * of what kind) and keeps the JSON in R2. The planner checks every field again
 * when it reads it, against the same models that wrote it.
 */

export const ACCOUNT_DATA_LATEST_KEY = "account/latest.json";
/** A full roster with artifacts and stats is about 220 KB. */
export const MAX_ACCOUNT_DATA_BYTES = 2_000_000;
const MAX_FAILURES = 100;
const MAX_TEXT = 2_000;

const TOP_KEYS = [
  "schema_version",
  "collected_at",
  "server_day",
  "roster",
  "notes",
  "exploration",
  "owned",
  "inventory_for",
  "failures",
  "cookies_expired",
] as const;

const SERVER_DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const UTC_DATETIME_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/;

export type AccountDataSummary = {
  collected_at: string;
  server_day: string;
  characters_count: number | null;
  has_inventory: boolean;
  failures_count: number;
  cookies_expired: boolean;
};

function fail(message: string): never {
  throw new HttpValidationError(400, message);
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function objectOrNull(value: unknown, path: string): Record<string, unknown> | null {
  if (value === null) return null;
  if (!isObject(value)) fail(`${path}: must be an object or null`);
  return value;
}

function wholeNumber(value: unknown, path: string, min: number): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < min) {
    fail(`${path}: must be a whole number of at least ${min}`);
  }
  return value;
}

/** Checks a collection's outline and returns what the D1 row records about it. */
export function validateAccountData(raw: unknown): AccountDataSummary {
  if (!isObject(raw)) fail("<root>: must be an object");
  for (const key of Object.keys(raw)) {
    if (!(TOP_KEYS as readonly string[]).includes(key)) fail(`${key}: not allowed`);
  }
  for (const key of TOP_KEYS) {
    if (!(key in raw)) fail(`${key}: required`);
  }
  if (raw.schema_version !== 1) fail("schema_version: must be 1");
  const collectedAt = raw.collected_at;
  if (typeof collectedAt !== "string" || !UTC_DATETIME_RE.test(collectedAt) || Number.isNaN(Date.parse(collectedAt))) {
    fail("collected_at: must be an ISO 8601 time in UTC");
  }
  const serverDay = raw.server_day;
  if (typeof serverDay !== "string" || !SERVER_DAY_RE.test(serverDay)) {
    fail("server_day: must be YYYY-MM-DD");
  }

  const roster = objectOrNull(raw.roster, "roster");
  let charactersCount: number | null = null;
  if (roster !== null) {
    if (!Array.isArray(roster.characters)) fail("roster.characters: must be a list");
    if (!roster.characters.every(isObject)) fail("roster.characters: every entry must be an object");
    charactersCount = roster.characters.length;
  }
  objectOrNull(raw.notes, "notes");
  objectOrNull(raw.exploration, "exploration");

  if (raw.owned !== null) {
    if (!Array.isArray(raw.owned)) fail("owned: must be a list or null");
    raw.owned.forEach((entry, i) => {
      if (!isObject(entry)) fail(`owned[${i}]: must be an object`);
      for (const key of Object.keys(entry)) {
        if (key !== "item_id" && key !== "covered") fail(`owned[${i}].${key}: not allowed`);
      }
      wholeNumber(entry.item_id, `owned[${i}].item_id`, 1);
      wholeNumber(entry.covered, `owned[${i}].covered`, 0);
    });
  }
  if (!Array.isArray(raw.inventory_for) || !raw.inventory_for.every(isObject)) {
    fail("inventory_for: must be a list of objects");
  }
  if (
    !Array.isArray(raw.failures) ||
    raw.failures.length > MAX_FAILURES ||
    !raw.failures.every((f) => typeof f === "string" && f.length <= MAX_TEXT)
  ) {
    fail(`failures: must be a list of at most ${MAX_FAILURES} messages`);
  }
  if (typeof raw.cookies_expired !== "boolean") fail("cookies_expired: must be true or false");

  return {
    collected_at: collectedAt,
    server_day: serverDay,
    characters_count: charactersCount,
    has_inventory: raw.owned !== null,
    failures_count: raw.failures.length,
    cookies_expired: raw.cookies_expired,
  };
}

/** A dated copy of each collection, e.g. account/2026-12-13/2026-12-13T00-48-05Z-<id>.json. */
export function buildAccountDataR2Key(collectedAt: string, id: string): string {
  const stamp = collectedAt.replace(/\.\d+/, "").replace("+00:00", "Z").replace(/:/g, "-");
  return `account/${collectedAt.slice(0, 10)}/${stamp}-${id}.json`;
}

export async function insertAccountData(
  db: D1Database,
  row: AccountDataSummary & { id: string; r2_key: string; received_at: string },
): Promise<void> {
  await db
    .prepare(
      `INSERT INTO account_data (
        id, collected_at, server_day, r2_key, characters_count, has_inventory,
        failures_count, cookies_expired, received_at
      ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)`,
    )
    .bind(
      row.id,
      row.collected_at,
      row.server_day,
      row.r2_key,
      row.characters_count,
      row.has_inventory ? 1 : 0,
      row.failures_count,
      row.cookies_expired ? 1 : 0,
      row.received_at,
    )
    .run();
}
