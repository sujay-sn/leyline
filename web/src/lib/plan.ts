import { apiFetch } from "./api.ts";
import { formatDurationCompact } from "./time.ts";
import type { PlanStatusResponse } from "../types/snapshot.ts";

/*
 * The Re-plan and Refresh from HoYoLAB buttons (DESIGN.md, M11b phase 3 plan).
 * Re-plan queues a run for the planner; Refresh asks the PC for a fresh collection,
 * which queues a run by itself once it lands. Neither happens on its own when a
 * setting changes: Re-plan just lights up.
 */

/** How long a queued run can wait before the bar asks whether the planner is running. */
export const PLANNER_SLOW_MS = 5 * 60_000;
/** How long a Refresh can wait before the bar asks whether the PC is on. */
export const COLLECTOR_SLOW_MS = 15 * 60_000;

export async function fetchPlanStatus(signal?: AbortSignal): Promise<PlanStatusResponse | null> {
  try {
    const res = await apiFetch("/api/plan/status", { headers: { Accept: "application/json" }, signal });
    if (!res.ok) return null;
    return (await res.json()) as PlanStatusResponse;
  } catch {
    return null;
  }
}

async function post(path: string): Promise<boolean> {
  try {
    const res = await apiFetch(path, { method: "POST" });
    return res.ok;
  } catch {
    return false;
  }
}

export function requestReplan(): Promise<boolean> {
  return post("/api/plan/runs");
}

export function requestRefresh(): Promise<boolean> {
  return post("/api/account-data/refresh");
}

function ms(at: string | null | undefined): number | null {
  if (!at) return null;
  const value = Date.parse(at);
  return Number.isNaN(value) ? null : value;
}

/** True when a setting changed after the newest plan was made: Re-plan lights up. */
export function replanSuggested(status: PlanStatusResponse): boolean {
  const changed = ms(status.settings_changed_at);
  if (changed === null) return false;
  const planned = ms(status.plan_ingested_at);
  return planned === null || changed > planned;
}

/** A run is waiting or being planned right now. */
export function planBusy(status: PlanStatusResponse): boolean {
  return status.queued !== null || status.last_run?.status === "running";
}

/** "3h ago", "just now": how old the PC's last collection is. */
export function ageText(at: string | null, nowMs: number): string | null {
  const then = ms(at);
  if (then === null) return null;
  const seconds = Math.max(0, Math.round((nowMs - then) / 1000));
  if (seconds < 60) return "just now";
  return `${formatDurationCompact(seconds)} ago`;
}

export type PlanBarState = {
  /** One short line about the account data and the planner. */
  line: string;
  /** Something wants attention: the cookies, a stuck run, a failed plan. */
  warn: boolean;
  replanLit: boolean;
  replanLabel: string;
  replanDisabled: boolean;
  refreshLabel: string;
  refreshDisabled: boolean;
};

export function planBarState(status: PlanStatusResponse, nowMs: number): PlanBarState {
  const busy = planBusy(status);
  const age = ageText(status.account_collected_at, nowMs);
  const refreshing = status.refresh_requested_at !== null;
  let line = age ? `Account data from ${age}.` : "No account data from your PC yet.";
  let warn = false;
  if (status.account_cookies_expired) {
    line = "HoYoLAB refused the cookies on your PC's last collection. Refresh them in .env.";
    warn = true;
  } else if (refreshing) {
    const waited = nowMs - (ms(status.refresh_requested_at) ?? nowMs);
    line =
      waited > COLLECTOR_SLOW_MS
        ? "Still waiting for your PC to collect. Is it on, with the scheduled task running?"
        : "Waiting for your PC to read HoYoLAB…";
    warn = waited > COLLECTOR_SLOW_MS;
  } else if (busy) {
    const waiting = status.queued ? nowMs - (ms(status.queued.requested_at) ?? nowMs) : 0;
    line =
      waiting > PLANNER_SLOW_MS
        ? "The planner hasn't picked this up yet. Is it running?"
        : "Making a new plan…";
    warn = waiting > PLANNER_SLOW_MS;
  } else if (status.last_run?.status === "failed") {
    line = `The last plan failed: ${status.last_run.message ?? "no reason given"}.`;
    warn = true;
  }
  const lit = !busy && replanSuggested(status);
  return {
    line,
    warn,
    replanLit: lit,
    replanLabel: busy ? "Planning…" : lit ? "Re-plan with your changes" : "Re-plan",
    replanDisabled: busy,
    refreshLabel: refreshing ? "Refresh asked" : "Refresh from HoYoLAB",
    refreshDisabled: refreshing,
  };
}
