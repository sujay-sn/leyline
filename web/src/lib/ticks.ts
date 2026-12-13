import type { SnapshotV1, TicksResponse } from "../types/snapshot.ts";
import { apiFetch } from "./api.ts";
import { runTaskKey } from "./derive.ts";
import type { ResinSpend } from "./time.ts";

/** Ticked task keys for one server day, each with when it was ticked (ISO UTC). */
export type TickSet = Readonly<Record<string, string>>;

/** The time given to a tick saved before tick times were kept: earlier than any reading. */
export const UNKNOWN_TICK_TIME = "1970-01-01T00:00:00.000Z";

const LOCAL_PREFIX = "gplanner-ticks:";

export function readLocalTicks(day: string): TickSet {
  try {
    const raw = window.localStorage.getItem(LOCAL_PREFIX + day);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const out: Record<string, string> = {};
    for (const [key, value] of Object.entries(parsed)) {
      if (value === true) out[key] = UNKNOWN_TICK_TIME;
      else if (typeof value === "string" && !Number.isNaN(Date.parse(value))) out[key] = value;
    }
    return out;
  } catch {
    return {};
  }
}

export function writeLocalTicks(day: string, ticks: TickSet): void {
  try {
    window.localStorage.setItem(LOCAL_PREFIX + day, JSON.stringify(ticks));
  } catch {
    // Storage can be unavailable (private mode); ticks still live in memory and D1.
  }
}

export function withTick(
  ticks: TickSet,
  key: string,
  done: boolean,
  at: string = new Date().toISOString(),
): TickSet {
  const next: Record<string, string> = { ...ticks };
  if (done) next[key] = ticks[key] ?? at;
  else delete next[key];
  return next;
}

export async function fetchTicks(day: string, signal?: AbortSignal): Promise<TickSet | null> {
  try {
    const response = await apiFetch(`/api/ticks?day=${encodeURIComponent(day)}`, {
      headers: { Accept: "application/json" },
      signal,
    });
    if (!response.ok) return null;
    const body = (await response.json()) as TicksResponse;
    const out: Record<string, string> = {};
    for (const key of body.done ?? []) out[key] = body.done_at?.[key] ?? UNKNOWN_TICK_TIME;
    return out;
  } catch {
    return null;
  }
}

export async function saveTick(day: string, key: string, done: boolean): Promise<boolean> {
  try {
    const response = await apiFetch("/api/ticks", {
      method: "PUT",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ day, key, done }),
    });
    return response.ok;
  } catch {
    return false;
  }
}

/**
 * Runs ticked after the account's resin was last read, with their resin. The snapshot's
 * current_resin doesn't include them yet, so the counter takes them off. Once a newer
 * reading comes in, it includes the spend, and the ticks are older than it.
 */
export function resinSpendsSinceReading(snapshot: SnapshotV1, ticks: TickSet): ResinSpend[] {
  const readAt = Date.parse(snapshot.notes?.read_at_utc ?? snapshot.generated_at);
  if (!Number.isFinite(readAt)) return [];
  const spends: ResinSpend[] = [];
  for (const step of snapshot.resin_plan.steps) {
    const at = ticks[runTaskKey(step.key)];
    const atMs = at === undefined ? Number.NaN : Date.parse(at);
    if (atMs > readAt && step.total_resin > 0) spends.push({ atMs, resin: step.total_resin });
  }
  return spends;
}
