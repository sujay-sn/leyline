import { HttpValidationError } from "./validate.ts";

export const SERVER_DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const MAX_TASK_KEY_LENGTH = 200;
export const MAX_TICK_BODY_BYTES = 2_048;

export interface TickUpdate {
  day: string;
  key: string;
  done: boolean;
}

export function isValidServerDay(day: unknown): day is string {
  if (typeof day !== "string" || !SERVER_DAY_RE.test(day)) return false;
  const [y, m, d] = day.split("-").map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  return date.getUTCFullYear() === y && date.getUTCMonth() === m - 1 && date.getUTCDate() === d;
}

export function validateTickUpdate(raw: unknown): TickUpdate {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    throw new HttpValidationError(400, "Body must be a JSON object");
  }
  const { day, key, done } = raw as Record<string, unknown>;
  if (!isValidServerDay(day)) {
    throw new HttpValidationError(400, "day must be a valid YYYY-MM-DD server day");
  }
  if (typeof key !== "string" || key.length === 0 || key.length > MAX_TASK_KEY_LENGTH) {
    throw new HttpValidationError(400, `key must be a string of 1..${MAX_TASK_KEY_LENGTH} characters`);
  }
  for (let i = 0; i < key.length; i++) {
    const code = key.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) {
      throw new HttpValidationError(400, "key must not contain control characters");
    }
  }
  if (typeof done !== "boolean") {
    throw new HttpValidationError(400, "done must be a boolean");
  }
  return { day, key, done };
}

export async function listTicks(db: D1Database, day: string): Promise<string[]> {
  const { results } = await db
    .prepare("SELECT task_key FROM daily_ticks WHERE server_day = ?1 ORDER BY task_key")
    .bind(day)
    .all<{ task_key: string }>();
  return results.map((row) => row.task_key);
}

/** When each task on ``day`` was ticked, by task key. The app subtracts a ticked run's
 * resin from the counter until a newer reading of the account's resin includes it. */
export async function listTickTimes(db: D1Database, day: string): Promise<Record<string, string>> {
  const { results } = await db
    .prepare("SELECT task_key, done_at FROM daily_ticks WHERE server_day = ?1 ORDER BY task_key")
    .bind(day)
    .all<{ task_key: string; done_at: string }>();
  return Object.fromEntries(results.map((row) => [row.task_key, row.done_at]));
}

export async function writeTick(db: D1Database, update: TickUpdate): Promise<void> {
  if (update.done) {
    await db
      .prepare(
        `INSERT INTO daily_ticks (server_day, task_key, done_at) VALUES (?1, ?2, ?3)
         ON CONFLICT (server_day, task_key) DO NOTHING`,
      )
      .bind(update.day, update.key, new Date().toISOString())
      .run();
  } else {
    await db
      .prepare("DELETE FROM daily_ticks WHERE server_day = ?1 AND task_key = ?2")
      .bind(update.day, update.key)
      .run();
  }
}
