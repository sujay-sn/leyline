import type { PlanReason, PlanRun, PlanStatusResponse } from "../src/types/snapshot.ts";
import { HttpValidationError } from "./validate.ts";

/**
 * The planner's queue and the Refresh requests (DESIGN.md, M11b phase 3 plan).
 *
 * Runs are coalesced: while one is waiting, asking again just returns it, so a
 * burst of reasons (a collection, then new guides) plans once. The planner
 * claims the oldest waiting run, or one whose lease ran out, in one statement.
 */

export const PLAN_LEASE_MS = 10 * 60 * 1000;
const MAX_MESSAGE = 500;

export async function queuePlanRun(db: D1Database, reason: PlanReason, now: Date): Promise<PlanRun> {
  const waiting = await db
    .prepare("SELECT * FROM plan_runs WHERE status = 'queued' ORDER BY requested_at LIMIT 1")
    .first<PlanRun>();
  if (waiting !== null) return waiting;
  const run: PlanRun = {
    id: crypto.randomUUID(),
    reason,
    status: "queued",
    requested_at: now.toISOString(),
    claimed_at: null,
    lease_until: null,
    finished_at: null,
    message: null,
  };
  await db
    .prepare("INSERT INTO plan_runs (id, reason, status, requested_at) VALUES (?1, ?2, 'queued', ?3)")
    .bind(run.id, run.reason, run.requested_at)
    .run();
  return run;
}

/** The oldest waiting run (or one whose planner stopped answering), now leased to the caller. */
export async function claimPlanRun(db: D1Database, now: Date): Promise<PlanRun | null> {
  const at = now.toISOString();
  const lease = new Date(now.getTime() + PLAN_LEASE_MS).toISOString();
  return db
    .prepare(
      `UPDATE plan_runs SET status = 'running', claimed_at = ?1, lease_until = ?2
       WHERE id = (
         SELECT id FROM plan_runs
         WHERE status = 'queued' OR (status = 'running' AND lease_until < ?1)
         ORDER BY requested_at LIMIT 1
       )
       RETURNING *`,
    )
    .bind(at, lease)
    .first<PlanRun>();
}

export function validateFinish(raw: unknown): { status: "done" | "failed"; message: string | null } {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    throw new HttpValidationError(400, "<root>: must be an object");
  }
  const body = raw as Record<string, unknown>;
  for (const key of Object.keys(body)) {
    if (key !== "status" && key !== "message") throw new HttpValidationError(400, `${key}: not allowed`);
  }
  if (body.status !== "done" && body.status !== "failed") {
    throw new HttpValidationError(400, "status: must be done or failed");
  }
  if (body.message !== undefined && body.message !== null && typeof body.message !== "string") {
    throw new HttpValidationError(400, "message: must be text");
  }
  const message = typeof body.message === "string" ? body.message.slice(0, MAX_MESSAGE) : null;
  return { status: body.status, message };
}

/** Marks a running run finished. False when there's no such running run. */
export async function finishPlanRun(
  db: D1Database,
  id: string,
  finish: { status: "done" | "failed"; message: string | null },
  now: Date,
): Promise<boolean> {
  const result = await db
    .prepare(
      `UPDATE plan_runs SET status = ?2, finished_at = ?3, message = ?4, lease_until = NULL
       WHERE id = ?1 AND status = 'running'`,
    )
    .bind(id, finish.status, now.toISOString(), finish.message)
    .run();
  return (result.meta.changes ?? 0) > 0;
}

export async function requestRefresh(db: D1Database, now: Date): Promise<string> {
  const pending = await db
    .prepare("SELECT requested_at FROM refresh_requests WHERE done_at IS NULL ORDER BY requested_at LIMIT 1")
    .first<{ requested_at: string }>();
  if (pending !== null) return pending.requested_at;
  const at = now.toISOString();
  await db
    .prepare("INSERT INTO refresh_requests (id, requested_at) VALUES (?1, ?2)")
    .bind(crypto.randomUUID(), at)
    .run();
  return at;
}

export async function pendingRefresh(db: D1Database): Promise<string | null> {
  const row = await db
    .prepare("SELECT requested_at FROM refresh_requests WHERE done_at IS NULL ORDER BY requested_at LIMIT 1")
    .first<{ requested_at: string }>();
  return row?.requested_at ?? null;
}

/** A collection made at or after a request answers it. */
export async function answerRefresh(db: D1Database, collectedAt: string, now: Date): Promise<void> {
  const rows = await db
    .prepare("SELECT id, requested_at FROM refresh_requests WHERE done_at IS NULL")
    .all<{ id: string; requested_at: string }>();
  const answered = rows.results.filter((r) => Date.parse(r.requested_at) <= Date.parse(collectedAt));
  for (const row of answered) {
    await db
      .prepare("UPDATE refresh_requests SET done_at = ?2 WHERE id = ?1")
      .bind(row.id, now.toISOString())
      .run();
  }
}

export const DEMO_PLAN_STATUS: PlanStatusResponse = {
  read_only: true,
  last_run: null,
  queued: null,
  account_collected_at: null,
  account_cookies_expired: false,
  refresh_requested_at: null,
  settings_changed_at: null,
  plan_ingested_at: null,
};

export async function readPlanStatus(db: D1Database): Promise<PlanStatusResponse> {
  const [lastRun, queued, account, refresh, settings, plan] = await Promise.all([
    db
      .prepare("SELECT * FROM plan_runs ORDER BY COALESCE(finished_at, claimed_at, requested_at) DESC LIMIT 1")
      .first<PlanRun>(),
    db.prepare("SELECT * FROM plan_runs WHERE status = 'queued' ORDER BY requested_at LIMIT 1").first<PlanRun>(),
    db
      .prepare("SELECT collected_at, cookies_expired FROM account_data ORDER BY collected_at DESC LIMIT 1")
      .first<{ collected_at: string; cookies_expired: number }>(),
    pendingRefresh(db),
    db
      .prepare(
        `SELECT MAX(at) AS at FROM (
           SELECT MAX(updated_at) AS at FROM character_settings
           UNION ALL SELECT MAX(updated_at) FROM team_settings
           UNION ALL SELECT MAX(updated_at) FROM app_preferences
         )`,
      )
      .first<{ at: string | null }>(),
    db.prepare("SELECT ingested_at FROM snapshots ORDER BY ingested_at DESC LIMIT 1").first<{ ingested_at: string }>(),
  ]);
  return {
    read_only: false,
    last_run: lastRun,
    queued,
    account_collected_at: account?.collected_at ?? null,
    account_cookies_expired: account?.cookies_expired === 1,
    refresh_requested_at: refresh,
    settings_changed_at: settings?.at ?? null,
    plan_ingested_at: plan?.ingested_at ?? null,
  };
}
