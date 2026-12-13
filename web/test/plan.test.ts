import {
  createExecutionContext,
  createScheduledController,
  env as testEnv,
  reset,
  SELF,
  waitOnExecutionContext,
} from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import collectionFixture from "../../tests/fixtures/collection/collection_valid.json";
import type { PlanRun, PlanStatusResponse } from "../src/types/snapshot.ts";
import worker from "../worker/index.ts";
import { claimPlanRun, PLAN_LEASE_MS, queuePlanRun } from "../worker/plan.ts";
import { applyTestMigrations } from "./apply-migrations.ts";

const TOKEN = "test-local-ingest-token";
const machine = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };

async function post(path: string, body?: unknown, headers: Record<string, string> = machine): Promise<Response> {
  return SELF.fetch(`http://localhost${path}`, {
    method: "POST",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

async function status(): Promise<PlanStatusResponse> {
  return (await (await SELF.fetch("http://localhost/api/plan/status")).json()) as PlanStatusResponse;
}

async function claim(): Promise<PlanRun | null> {
  const res = await post("/api/plan/claim");
  if (res.status === 204) return null;
  expect(res.status).toBe(200);
  return ((await res.json()) as { run: PlanRun }).run;
}

describe("the planner's queue", () => {
  beforeEach(async () => {
    await reset();
    await applyTestMigrations();
  });

  it("queues one run for Re-plan, however often it's pressed", async () => {
    const first = await post("/api/plan/runs", undefined, {});
    expect(first.status).toBe(202);
    const again = await post("/api/plan/runs", undefined, {});
    const a = ((await first.json()) as { run: PlanRun }).run;
    const b = ((await again.json()) as { run: PlanRun }).run;
    expect(b.id).toBe(a.id);
    expect(a).toMatchObject({ reason: "replan", status: "queued" });
    expect((await status()).queued?.id).toBe(a.id);
  });

  it("hands the run to the planner once and records how it ended", async () => {
    await post("/api/plan/runs", undefined, {});
    const run = await claim();
    expect(run).toMatchObject({ status: "running", reason: "replan" });
    expect(await claim()).toBeNull();

    const done = await post(`/api/plan/runs/${run?.id}/finish`, { status: "done", message: "Pushed" });
    expect(done.status).toBe(200);
    const after = await status();
    expect(after.queued).toBeNull();
    expect(after.last_run).toMatchObject({ id: run?.id, status: "done", message: "Pushed" });
    // Only a running run can be finished, and only once.
    expect((await post(`/api/plan/runs/${run?.id}/finish`, { status: "failed" })).status).toBe(404);
    expect((await post("/api/plan/runs/nope/finish", { status: "done" })).status).toBe(404);
    expect((await post(`/api/plan/runs/${run?.id}/finish`, { status: "maybe" })).status).toBe(400);
  });

  it("gives a run back out when the planner's lease runs out", async () => {
    const now = new Date("2026-12-13T00:00:00Z");
    await queuePlanRun(testEnv.DB, "reset", now);
    const first = await claimPlanRun(testEnv.DB, now);
    expect(await claimPlanRun(testEnv.DB, new Date(now.getTime() + PLAN_LEASE_MS - 1000))).toBeNull();
    const again = await claimPlanRun(testEnv.DB, new Date(now.getTime() + PLAN_LEASE_MS + 1000));
    expect(again?.id).toBe(first?.id);
  });

  it("queues a run after a collection, new guides, new meta and the reset cron", async () => {
    expect((await post("/api/account-data", collectionFixture)).status).toBe(201);
    expect((await claim())?.reason).toBe("collected");

    const controller = createScheduledController({ scheduledTime: Date.now(), cron: "5 20 * * *" });
    const ctx = createExecutionContext();
    await worker.scheduled(controller, testEnv, ctx);
    await waitOnExecutionContext(ctx);
    expect((await claim())?.reason).toBe("reset");
  });

  it("needs the ingest token for the planner's routes", async () => {
    expect((await post("/api/plan/claim", undefined, {})).status).toBe(401);
    expect((await post("/api/plan/runs/x/finish", { status: "done" }, {})).status).toBe(401);
  });
});

describe("Refresh from HoYoLAB", () => {
  beforeEach(async () => {
    await reset();
    await applyTestMigrations();
  });

  async function pending(): Promise<string | null> {
    const res = await SELF.fetch("http://localhost/api/account-data/refresh", { headers: machine });
    expect(res.status).toBe(200);
    return ((await res.json()) as { refresh_requested_at: string | null }).refresh_requested_at;
  }

  it("waits for the PC and is answered by a newer collection", async () => {
    expect(await pending()).toBeNull();
    const asked = await post("/api/account-data/refresh", undefined, {});
    expect(asked.status).toBe(202);
    const at = ((await asked.json()) as { refresh_requested_at: string }).refresh_requested_at;
    expect(await pending()).toBe(at);
    expect((await status()).refresh_requested_at).toBe(at);

    // The fixture was collected long ago: it doesn't answer a Refresh asked for now.
    expect((await post("/api/account-data", collectionFixture)).status).toBe(201);
    expect(await pending()).toBe(at);

    const fresh = { ...collectionFixture, collected_at: new Date(Date.now() + 1000).toISOString() };
    expect((await post("/api/account-data", fresh)).status).toBe(201);
    expect(await pending()).toBeNull();
    expect((await status()).account_collected_at).toBe(fresh.collected_at);
  });
});

describe("plan status", () => {
  beforeEach(async () => {
    await reset();
    await applyTestMigrations();
  });

  it("says when settings last changed", async () => {
    expect((await status()).settings_changed_at).toBeNull();
    const res = await SELF.fetch("http://localhost/api/settings/resin-mode", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resin_mode: "finish_first" }),
    });
    expect(res.status).toBe(200);
    expect((await status()).settings_changed_at).not.toBeNull();
  });

  it("shows nothing live on the demo", async () => {
    await post("/api/plan/runs", undefined, {});
    const demo = (await (await SELF.fetch("http://demo.example.com/api/plan/status")).json()) as PlanStatusResponse;
    expect(demo).toMatchObject({ read_only: true, last_run: null, queued: null });
    expect((await SELF.fetch("http://demo.example.com/api/plan/runs", { method: "POST" })).status).toBe(403);
  });
});
