import {
  createExecutionContext,
  env as testEnv,
  reset,
  SELF,
  waitOnExecutionContext,
} from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import type {
  DashboardResponse,
  GuideMatchVideosResponse,
  GuidesFileV1,
  GuidesStateResponse,
  GuidesUploadResponse,
  HealthResponse,
  IngestResponse,
  LatestSnapshotResponse,
  MetaDataV1,
  MetaIngestResponse,
  MetaResponse,
  PlanLockResponse,
  SettingsImportResponse,
  SettingsResponse,
  SnapshotV1,
  SyncLogsResponse,
  TicksResponse,
} from "../src/types/snapshot.ts";
import guidesFixture from "../../tests/fixtures/guides/guides_valid.json";
import { DEMO_SNAPSHOT, isDemoHostname } from "../worker/demo.ts";
import { D1_MAX_PAYLOAD_BYTES } from "../worker/db.ts";
import worker from "../worker/index.ts";
import { MAX_INGEST_BODY_BYTES, validateSnapshotV1 } from "../worker/validate.ts";
import { applyTestMigrations } from "./apply-migrations.ts";

const VALID_TOKEN = "test-local-ingest-token";

function authHeaders(token: string = VALID_TOKEN): Record<string, string> {
  return {
    Authorization: `Bearer ${token}`,
    "Content-Type": "application/json",
  };
}

function makeSnapshot(overrides: Partial<SnapshotV1> = {}): SnapshotV1 {
  return {
    ...DEMO_SNAPSHOT,
    generated_at: "2026-12-06T12:00:00+00:00",
    server_day: "2026-12-06",
    title: "Sun 6 Dec (Live Test)",
    ...overrides,
  };
}

function makeValidMeta(): MetaDataV1 {
  return {
    schema_version: 1,
    version: "2026.12.06-test",
    generated_at: "2026-12-06T08:00:00+00:00",
    game_version: "5.2",
    sources: [
      {
        name: "Curated Test Meta",
        url: "https://example.com/meta",
        kind: "curated",
        fetched_at: "2026-12-06T07:55:00+00:00",
      },
    ],
    characters: [
      {
        name: "Furina",
        hoyo_id: 10000089,
        tier: "S+",
        role: "Sub-DPS",
        key_constellations: [1, 2],
        stop_points: {
          target_level: 90,
          talent_priority: ["skill", "burst"],
          talent_targets: { normal: 1, skill: 9, burst: 9 },
          er_target: 180,
          substat_targets: ["CRIT Rate", "CRIT DMG", "HP%"],
          stat_benchmarks: [{ stat: "Max HP", min_value: 35000 }],
        },
        recommended_sets: [
          {
            pieces: [{ set_name: "Golden Troupe", count: 4 }],
          },
        ],
        main_stats: {
          sands: ["HP%", "Energy Recharge"],
          goblet: ["HP%"],
          circlet: ["CRIT Rate", "CRIT DMG"],
        },
        ranked_weapons: [
          {
            name: "Splendor of Tranquil Waters",
            rarity: 5,
            rank: 1,
            refinement: 1,
          },
          {
            name: "Fleuve Cendre Ferryman",
            rarity: 4,
            rank: 2,
            refinement: 5,
          },
        ],
      },
    ],
    teams: [
      {
        key: "furina-test-team",
        name: "Furina Test Team",
        archetype: "Vaporize",
        rank: 1,
        usage_pct: 25.5,
        mode: "abyss",
        slots: [
          { character: "Furina", role: "Sub-DPS", required: true, substitutes: [] },
          { character: "Xiangling", role: "On-Field DPS", required: true, substitutes: [] },
          { character: "Bennett", role: "Sustain", required: true, substitutes: [] },
          { character: "Kaedehara Kazuha", role: "Support", required: false, substitutes: ["Xilonen"] },
        ],
      },
    ],
  };
}

describe("Worker API, D1 & R2 integration", () => {
  beforeEach(async () => {
    await reset();
    await applyTestMigrations();
  });

  it("demo-snapshot.json is valid SnapshotV1 and free of personal/secret markers", () => {
    const validated = validateSnapshotV1(DEMO_SNAPSHOT);
    expect(validated.schema_version).toBe(1);
    expect(validated.characters.length).toBeGreaterThanOrEqual(4);
    expect(validated.teams.length).toBeGreaterThanOrEqual(2);
    expect(validated.resin_plan.steps.some((s) => s.condensed_eligible)).toBe(true);

    const raw = JSON.stringify(DEMO_SNAPSHOT);
    expect(raw).not.toMatch(/ltoken|ltuid|cookie_token|secret_|ntn_/i);
    expect(raw).not.toMatch(/[A-Z]:\\\\Users\\\\/i);
    expect(raw).not.toMatch(/\b\d{9,10}\b/);
  });

  it("GET /api/health reports D1/R2 ok and has_ingested=false when empty", async () => {
    const res = await SELF.fetch("http://localhost/api/health");
    expect(res.status).toBe(200);
    const body = (await res.json()) as HealthResponse;
    expect(body).toEqual({
      ok: true,
      service: "leyline",
      d1: "ok",
      r2: "ok",
      has_ingested: false,
      latest_server_day: null,
      latest_ingested_at: null,
    });
  });

  it("GET /api/dashboard and /api/snapshot/latest fall back to demo when D1 is empty", async () => {
    const dashAuto = await SELF.fetch("http://localhost/api/dashboard");
    expect(dashAuto.status).toBe(200);
    const dashBody = (await dashAuto.json()) as DashboardResponse;
    expect(dashBody.mode).toBe("demo");
    expect(dashBody.read_only).toBe(true);
    expect(dashBody.has_ingested).toBe(false);
    expect(dashBody.snapshot_id).toBeNull();
    expect(dashBody.ingested_at).toBeNull();
    expect(dashBody.sync_logs).toEqual([]);
    expect(dashBody.snapshot.title).toBe(DEMO_SNAPSHOT.title);

    const dashLive = await SELF.fetch("http://localhost/api/dashboard?mode=live");
    expect(dashLive.status).toBe(404);
    expect(await dashLive.json()).toEqual({
      error: "No ingested snapshot available",
      has_ingested: false,
    });

    const dashBadMode = await SELF.fetch("http://localhost/api/dashboard?mode=invalid");
    expect(dashBadMode.status).toBe(400);

    const latestAuto = await SELF.fetch("http://localhost/api/snapshot/latest");
    expect(latestAuto.status).toBe(200);
    const latestBody = (await latestAuto.json()) as LatestSnapshotResponse;
    expect(latestBody.mode).toBe("demo");
    expect(latestBody.read_only).toBe(true);
    expect(latestBody.snapshot.title).toBe(DEMO_SNAPSHOT.title);

    const latestLive = await SELF.fetch("http://localhost/api/snapshot/latest?mode=live");
    expect(latestLive.status).toBe(404);
  });

  it("fails closed with 503 when WEB_INGEST_TOKEN is unset or blank", async () => {
    for (const token of [undefined, "", "   "]) {
      const ctx = createExecutionContext();
      const req = new Request("http://localhost/api/ingest", {
        method: "POST",
        headers: authHeaders("anything"),
        body: JSON.stringify(makeSnapshot()),
      });
      const res = await worker.fetch(
        req,
        { ...testEnv, WEB_INGEST_TOKEN: token },
        ctx,
      );
      await waitOnExecutionContext(ctx);
      expect(res.status).toBe(503);
      expect(await res.json()).toEqual({
        error: "Server ingest token is not configured",
      });
    }
  });

  it("rejects missing, malformed, and wrong Bearer tokens with 401 + WWW-Authenticate", async () => {
    const cases: Array<Record<string, string>> = [
      { "Content-Type": "application/json" },
      { Authorization: "Basic dXNlcjpwYXNz", "Content-Type": "application/json" },
      { Authorization: "Bearer", "Content-Type": "application/json" },
      authHeaders("wrong-token"),
      authHeaders(`${VALID_TOKEN}-extra`),
    ];

    for (const headers of cases) {
      const res = await SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers,
        body: JSON.stringify(makeSnapshot()),
      });
      expect(res.status).toBe(401);
      expect(res.headers.get("WWW-Authenticate")).toBe("Bearer");
    }

    const metaUnauth = await SELF.fetch("http://localhost/api/meta", {
      method: "POST",
      headers: authHeaders("wrong-token"),
      body: JSON.stringify(makeValidMeta()),
    });
    expect(metaUnauth.status).toBe(401);
    expect(metaUnauth.headers.get("WWW-Authenticate")).toBe("Bearer");
  });

  it("rejects oversized request bodies with 413 (both Content-Length and streamed body)", async () => {
    const hugeText = JSON.stringify({
      ...makeSnapshot(),
      warnings: ["x".repeat(MAX_INGEST_BODY_BYTES + 1024)],
    });

    const withHeader = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: hugeText,
    });
    expect(withHeader.status).toBe(413);

    const encoded = new TextEncoder().encode(hugeText);
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        const half = Math.floor(encoded.byteLength / 2);
        controller.enqueue(encoded.subarray(0, half));
        controller.enqueue(encoded.subarray(half));
        controller.close();
      },
    });
    const streamedReq = new Request("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: stream,
      duplex: "half",
    } as RequestInit);
    const ctx = createExecutionContext();
    const streamedRes = await worker.fetch(
      streamedReq,
      { ...testEnv, WEB_INGEST_TOKEN: VALID_TOKEN },
      ctx,
    );
    await waitOnExecutionContext(ctx);
    expect(streamedRes.status).toBe(413);
  });

  it("rejects invalid snapshot and meta payloads with 400", async () => {
    const badJson = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: "{not-valid-json",
    });
    expect(badJson.status).toBe(400);

    const badVersion = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ ...makeSnapshot(), schema_version: 2 }),
    });
    expect(badVersion.status).toBe(400);

    const badDay = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ ...makeSnapshot(), server_day: "12/06/2026" }),
    });
    expect(badDay.status).toBe(400);

    const badMeta = await SELF.fetch("http://localhost/api/meta", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ ...makeValidMeta(), sources: [] }),
    });
    expect(badMeta.status).toBe(400);

    const badMetaUrl = await SELF.fetch("http://localhost/api/meta", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        ...makeValidMeta(),
        sources: [
          {
            name: "Bad",
            url: "ftp://example.com/meta",
            kind: "curated",
            fetched_at: "2026-12-06T08:00:00+00:00",
          },
        ],
      }),
    });
    expect(badMetaUrl.status).toBe(400);
  });

  it("POST /api/ingest persists D1 rows and R2 objects and switches dashboard to live", async () => {
    const payload = makeSnapshot({ title: "Sun 6 Dec — Ingested" });
    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    });
    expect(res.status).toBe(201);
    const body = (await res.json()) as IngestResponse;
    expect(body.ok).toBe(true);
    expect(body.schema_version).toBe(1);
    expect(body.server_day).toBe("2026-12-06");
    expect(body.r2_key).toBe(`snapshots/2026-12-06/${body.snapshot_id}.json`);
    expect(body.counts).toEqual({
      characters: payload.characters.length,
      teams: payload.teams.length,
      materials: payload.materials.length,
      warnings: payload.warnings.length,
    });

    // Verify R2 archive and latest.json exist
    const r2Archive = await testEnv.BUCKET.get(body.r2_key);
    expect(r2Archive).not.toBeNull();
    expect(((await r2Archive!.json()) as SnapshotV1).title).toBe(
      "Sun 6 Dec — Ingested",
    );

    const r2Latest = await testEnv.BUCKET.get("snapshots/latest.json");
    expect(r2Latest).not.toBeNull();
    expect(((await r2Latest!.json()) as SnapshotV1).title).toBe(
      "Sun 6 Dec — Ingested",
    );

    // Verify D1 normalized tables
    const charCount = await testEnv.DB.prepare(
      "SELECT COUNT(*) AS cnt FROM characters",
    ).first<{ cnt: number }>();
    expect(charCount?.cnt).toBe(payload.characters.length);

    const teamCount = await testEnv.DB.prepare(
      "SELECT COUNT(*) AS cnt FROM teams",
    ).first<{ cnt: number }>();
    expect(teamCount?.cnt).toBe(payload.teams.length);

    const matCount = await testEnv.DB.prepare(
      "SELECT COUNT(*) AS cnt FROM materials",
    ).first<{ cnt: number }>();
    expect(matCount?.cnt).toBe(payload.materials.length);

    // Verify /api/health updated
    const healthRes = await SELF.fetch("http://localhost/api/health");
    const health = (await healthRes.json()) as HealthResponse;
    expect(health.has_ingested).toBe(true);
    expect(health.latest_server_day).toBe("2026-12-06");

    // Verify /api/dashboard auto -> live and ?mode=demo toggle
    const dashAuto = await SELF.fetch("http://localhost/api/dashboard");
    expect(dashAuto.status).toBe(200);
    const dashAutoBody = (await dashAuto.json()) as DashboardResponse;
    expect(dashAutoBody.mode).toBe("live");
    // The private live app is writable (ticks); only demo data is read-only.
    expect(dashAutoBody.read_only).toBe(false);
    expect(dashAutoBody.has_ingested).toBe(true);
    expect(dashAutoBody.snapshot_id).toBe(body.snapshot_id);
    expect(dashAutoBody.snapshot.title).toBe("Sun 6 Dec — Ingested");
    expect(dashAutoBody.sync_logs.length).toBe(1);
    expect(dashAutoBody.sync_logs[0].status).toBe("ok");

    const dashDemo = await SELF.fetch("http://localhost/api/dashboard?mode=demo");
    expect(dashDemo.status).toBe(200);
    const dashDemoBody = (await dashDemo.json()) as DashboardResponse;
    expect(dashDemoBody.mode).toBe("demo");
    expect(dashDemoBody.read_only).toBe(true);
    expect(dashDemoBody.has_ingested).toBe(true);
    expect(dashDemoBody.snapshot.title).toBe(DEMO_SNAPSHOT.title);
    expect(dashDemoBody.sync_logs.length).toBe(1);
  });

  it("keeps recommendation.matched_set through ingest and defaults it for older snapshots", async () => {
    const [first, ...rest] = DEMO_SNAPSHOT.characters;
    const payload = makeSnapshot({
      characters: [
        {
          ...first,
          recommendation: { ...first.recommendation!, matched_set: "4pc Gladiator's Finale" },
        },
        ...rest,
      ],
    });
    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    });
    expect(res.status).toBe(201);

    const dash = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
    const [stored, older] = dash.snapshot.characters;
    expect(stored.recommendation?.matched_set).toBe("4pc Gladiator's Finale");
    expect(older.recommendation?.matched_set).toBe("");
  });

  it("keeps each team's account potential through ingest and rejects values outside 0-100", async () => {
    const [first, ...rest] = DEMO_SNAPSHOT.teams;
    const payload = makeSnapshot({
      teams: [{ ...first, account_potential: 77, state: "satisfied" }, ...rest],
    });
    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    });
    expect(res.status).toBe(201);
    const dash = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
    const [stored, older] = dash.snapshot.teams;
    expect(stored.account_potential).toBe(77);
    expect(stored.state).toBe("satisfied");
    // Older snapshots don't carry these, and they stay absent rather than getting a default.
    expect(older.account_potential).toBeUndefined();
    expect(older.state).toBeUndefined();

    const badState = makeSnapshot({
      teams: [{ ...first, state: "resting" }, ...rest],
    } as unknown as Partial<SnapshotV1>);
    const rejectedState = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(badState),
    });
    expect(rejectedState.status).toBe(400);

    const bad = makeSnapshot({ teams: [{ ...first, account_potential: 140 }, ...rest] });
    const rejected = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(bad),
    });
    expect(rejected.status).toBe(400);
  });

  it("keeps material keys, needs and respawn hours, and accepts snapshots with no page IDs", async () => {
    const [first, ...rest] = DEMO_SNAPSHOT.characters;
    const payload = makeSnapshot({
      respawn_hours: 48,
      characters: [
        {
          ...first,
          page_id: null,
          needs: [
            { item_key: "item:104331", item_id: 104331, name: "Philosophies of Justice", quantity: 6, material_short_by: 12 },
          ],
        },
        ...rest.map((c) => ({ ...c, page_id: null })),
      ],
      materials: DEMO_SNAPSHOT.materials.map((m) => ({ ...m, page_id: null })),
      resin_plan: {
        ...DEMO_SNAPSHOT.resin_plan,
        overworld_tasks: DEMO_SNAPSHOT.resin_plan.overworld_tasks.map((t) => ({ ...t, page_id: null })),
      },
    });
    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    });
    expect(res.status).toBe(201);

    const { snapshot } = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
    expect(snapshot.respawn_hours).toBe(48);
    // A need without purposes (an older snapshot) gets an empty list.
    expect(snapshot.characters[0].needs).toEqual([
      {
        item_key: "item:104331",
        item_id: 104331,
        name: "Philosophies of Justice",
        quantity: 6,
        material_short_by: 12,
        purposes: [],
      },
    ]);
    expect(snapshot.characters[1].needs).toEqual([]);
    expect(snapshot.materials.every((m) => m.page_id === null)).toBe(true);
    // Older snapshots carry no item_key: it's derived from the item ID, or the name.
    for (const mat of snapshot.materials) {
      expect(mat.item_key).toBe(mat.item_id ? `item:${mat.item_id}` : `name:${mat.name.toLowerCase()}`);
    }
    expect(snapshot.resin_plan.overworld_tasks.every((t) => t.item_key?.startsWith("item:"))).toBe(true);
  });

  it("keeps why each material is farmed on needs, runs and pickups", async () => {
    const [firstChar, ...restChars] = DEMO_SNAPSHOT.characters;
    const [firstStep, ...restSteps] = DEMO_SNAPSHOT.resin_plan.steps;
    const [firstTask, ...restTasks] = DEMO_SNAPSHOT.resin_plan.overworld_tasks;
    const skill = { kind: "skill", current: 4, target: 8, quantity: 6 } as const;
    const reason = { name: "Sucrose", hoyo_id: 10000043, team: "Taser", quantity: 6, purposes: [skill] };
    const payload = makeSnapshot({
      characters: [
        {
          ...firstChar,
          needs: [
            {
              item_key: "item:104331",
              item_id: 104331,
              name: "Philosophies of Justice",
              quantity: 6,
              material_short_by: 12,
              purposes: [skill],
            },
          ],
        },
        ...restChars,
      ],
      resin_plan: {
        ...DEMO_SNAPSHOT.resin_plan,
        steps: [{ ...firstStep, reasons: [reason] }, ...restSteps],
        overworld_tasks: [{ ...firstTask, reasons: [{ ...reason, team: null }] }, ...restTasks],
      },
    });
    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    });
    expect(res.status).toBe(201);

    const { snapshot } = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
    expect(snapshot.characters[0].needs?.[0].purposes).toEqual([skill]);
    expect(snapshot.resin_plan.steps[0].reasons).toEqual([reason]);
    expect(snapshot.resin_plan.steps[1]?.reasons ?? []).toEqual([]);
    expect(snapshot.resin_plan.overworld_tasks[0].reasons).toEqual([{ ...reason, team: null }]);

    const bad = makeSnapshot({
      resin_plan: {
        ...DEMO_SNAPSHOT.resin_plan,
        steps: [
          { ...firstStep, reasons: [{ ...reason, purposes: [{ ...skill, kind: "elevator" }] }] },
          ...restSteps,
        ],
      },
    } as unknown as Partial<SnapshotV1>);
    const rejected = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(bad),
    });
    expect(rejected.status).toBe(400);
  });

  it("keeps the exploration block through ingest and reads older snapshots as null", async () => {
    const exploration: NonNullable<SnapshotV1["exploration"]> = {
      as_of_utc: "2026-12-06T12:00:00+00:00",
      achievements: 812,
      waypoints: 410,
      domains: 60,
      chests: { common: 10, exquisite: 5, precious: 2, luxurious: 1, remarkable: 0, total: 18 },
      oculi: [{ kind: "cryoculus", count: 180 }],
      regions: [
        {
          id: 901,
          parent_id: 0,
          name: "Fixture Northland",
          explored: 87.2,
          icon: "https://example.invalid/n.png",
          offerings: [{ name: "Fixture Tree", level: 12 }],
          areas: [{ name: "Fixture Valley", explored: 100.2 }],
        },
      ],
      changes: {
        since_utc: "2026-12-05T12:00:00+00:00",
        chests_opened: 3,
        oculi: [{ kind: "cryoculus", gained: 2 }],
        achievements: 1,
        percents: [{ region: "Fixture Northland", area: null, before: 86, after: 87.2 }],
      },
    };
    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(makeSnapshot({ exploration })),
    });
    expect(res.status).toBe(201);
    const { snapshot } = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
    expect(snapshot.exploration).toEqual(exploration);

    expect(validateSnapshotV1({ ...makeSnapshot(), exploration: undefined }).exploration).toBeNull();
  });

  it("rejects a malformed exploration block", async () => {
    const base = {
      as_of_utc: "2026-12-06T12:00:00+00:00",
      achievements: 0,
      waypoints: 0,
      domains: 0,
      chests: { common: 0, exquisite: 0, precious: 0, luxurious: 0, remarkable: 0, total: 0 },
      oculi: [],
      regions: [],
      changes: null,
    };
    const bad = [
      { ...base, oculi: [{ kind: "moonoculus", count: 1 }] },
      { ...base, chests: { ...base.chests, common: -1 } },
      { ...base, regions: [{ id: 1, parent_id: 0, name: "X", explored: 250, icon: "", offerings: [], areas: [] }] },
      { ...base, changes: { since_utc: "nope", chests_opened: 0, oculi: [], achievements: 0, percents: [] } },
    ];
    for (const exploration of bad) {
      const res = await SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(makeSnapshot({ exploration } as unknown as Partial<SnapshotV1>)),
      });
      expect(res.status).toBe(400);
    }
  });

  describe("guide matches in the snapshot", () => {
    const match = {
      video_id: "aaaaaaaaaa1",
      kind: "world_quest",
      series: "Fixture Saga",
      quests: [{ chapter_id: 10001, story_id: 77001 }],
      achievement_ids: [80001],
      sub_areas: [],
      oculus: null,
      prereq_video_ids: ["aaaaaaaaaa2"],
      dropped_reason: null,
      matched_by: "plain",
    };
    const guides = { generated_at: "2026-12-10T05:17:00+00:00", amber_version: "0123456789ab", videos: [match] };

    async function ingest(block: unknown) {
      return SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(makeSnapshot({ guides: block } as unknown as Partial<SnapshotV1>)),
      });
    }

    it("keeps the block through ingest and reads older snapshots as null", async () => {
      expect((await ingest(guides)).status).toBe(201);
      const { snapshot } = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
      // Snapshots from before automatic done-marking read with empty extras.
      expect(snapshot.guides).toEqual({
        ...guides,
        videos: [{ ...match, auto_done: null }],
        oculi: [],
        playlist_areas: {},
        unmatched_areas: [],
      });

      const full = {
        ...guides,
        videos: [{ ...match, auto_done: "Volkodlak Tundra at 100%" }],
        oculi: [{ element: "cryoculus", collected: 28, tracked_total: 230, routes: 2 }],
        playlist_areas: { PLfixtureGuides01: ["Volkodlak Tundra"] },
        unmatched_areas: ["Snezhnaya: Nowhere Vale"],
      };
      expect((await ingest(full)).status).toBe(201);
      const after = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
      expect(after.snapshot.guides).toEqual(full);
      expect(validateSnapshotV1({ ...makeSnapshot(), guides: undefined }).guides).toBeNull();
    });

    it("rejects malformed matches", async () => {
      const bad = [
        { ...guides, amber_version: "v1" },
        { ...guides, videos: [{ ...match, kind: "boss" }] },
        { ...guides, videos: [{ ...match, video_id: "short" }] },
        { ...guides, videos: [{ ...match, matched_by: "guess" }] },
        { ...guides, videos: [{ ...match, dropped_reason: "boring" }] },
        { ...guides, videos: [{ ...match, oculus: { element: "fireculus", count: 1 } }] },
        { ...guides, videos: [{ ...match, quests: [{ chapter_id: 0, story_id: null }] }] },
        { ...guides, videos: [{ ...match, prereq_video_ids: ["nope"] }] },
        { ...guides, videos: [match, match] },
        { ...guides, videos: [{ ...match, auto_done: "" }] },
        { ...guides, oculi: [{ element: "cryoculus", collected: -1, tracked_total: 230, routes: 2 }] },
        { ...guides, playlist_areas: { short: ["Volkodlak Tundra"] } },
        { ...guides, unmatched_areas: [42] },
      ];
      for (const block of bad) {
        expect((await ingest(block)).status).toBe(400);
      }
    });
  });

  it("rejects a snapshot whose needs are malformed", async () => {
    const [first, ...rest] = DEMO_SNAPSHOT.characters;
    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(
        makeSnapshot({
          characters: [
            { ...first, needs: [{ item_key: "item:1", item_id: 1, name: "X", quantity: -1, material_short_by: null }] },
            ...rest,
          ],
        }),
      ),
    });
    expect(res.status).toBe(400);
  });

  it("GET /api/snapshot/latest uses D1-first lookup and falls back to D1 payload_json when R2 key is absent", async () => {
    const payload = makeSnapshot({ title: "D1 Fallback Test" });
    const ingestRes = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    });
    const ingested = (await ingestRes.json()) as IngestResponse;

    // Overwrite snapshots/latest.json with stale data to prove /api/snapshot/latest does NOT read stale latest.json
    await testEnv.BUCKET.put(
      "snapshots/latest.json",
      JSON.stringify(makeSnapshot({ title: "Stale Pointer" })),
    );

    const latestRes1 = await SELF.fetch("http://localhost/api/snapshot/latest");
    expect(latestRes1.status).toBe(200);
    const latest1 = (await latestRes1.json()) as LatestSnapshotResponse;
    expect(latest1.mode).toBe("live");
    expect(latest1.snapshot.title).toBe("D1 Fallback Test");

    // Delete the archived R2 key -> should fall back to D1 payload_json
    await testEnv.BUCKET.delete(ingested.r2_key);
    const latestRes2 = await SELF.fetch(
      "http://localhost/api/snapshot/latest?mode=live",
    );
    expect(latestRes2.status).toBe(200);
    const latest2 = (await latestRes2.json()) as LatestSnapshotResponse;
    expect(latest2.snapshot.title).toBe("D1 Fallback Test");
  });

  it("handles standalone daily snapshots, duplicate keys, and >100 total bindings safely", async () => {
    const manyChars = Array.from({ length: 30 }, (_, i) => ({
      page_id: `daily-char-${i}`,
      hoyo_id: i < 2 ? 10000089 : 20000000 + i, // intentional duplicate hoyo_id on index 0 & 1
      name: `Character ${i}`,
      priority: i + 1,
      building: true,
      build_status: null,
      build_check: "",
      recommended_set: "",
      icon: null,
      cover: null,
      roster: null,
      recommendation: null,
    }));

    const manyMaterials = Array.from({ length: 20 }, (_, i) => ({
      page_id: `daily-mat-${i}`,
      item_id: i < 2 ? 104343 : 500000 + i, // intentional duplicate item_id on index 0 & 1
      name: `Material ${i}`,
      type: "Talent book",
      source: "Domain",
      region: "Fontaine",
      farm_days: ["Sun"],
      resin_cost: 20,
      short_by: 5,
      back_at: null,
      map_link: null,
      icon: null,
    }));

    const dailySnapshot = makeSnapshot({
      title: "Standalone Daily",
      notes: null,
      meta: null,
      teams: [
        {
          page_id: "daily-team-1",
          key: "",
          name: "Fallback Key Team",
          archetype: "Vaporize",
          mode: null,
          meta_rank: null,
          usage_pct: null,
          active: true,
          readiness_pct: 80,
          is_ready: null,
          notes: "Standalone daily team",
          icon_url: null,
          members: [{ page_id: "daily-char-0", hoyo_id: 10000089, name: "Character 0" }],
          slots: [],
        },
        {
          key: "",
          name: "Slug Fallback Team!",
          archetype: "Aggravate",
          mode: null,
          meta_rank: null,
          usage_pct: null,
          active: false,
          readiness_pct: null,
          is_ready: null,
          notes: "",
          icon_url: null,
          members: [],
          slots: [],
        },
        {
          key: "daily-team-1", // intentional duplicate matching page_id fallback above
          name: "Duplicate Team Key",
          archetype: "Other",
          mode: null,
          meta_rank: null,
          usage_pct: null,
          active: false,
          readiness_pct: null,
          is_ready: null,
          notes: "",
          icon_url: null,
          members: [],
          slots: [],
        },
      ],
      characters: manyChars,
      materials: manyMaterials,
    });

    const res = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(dailySnapshot),
    });
    expect(res.status).toBe(201);
    const body = (await res.json()) as IngestResponse;
    expect(body.counts.characters).toBe(29);
    expect(body.counts.teams).toBe(2);
    expect(body.counts.materials).toBe(19);
  });

  it("stores payload_json=NULL in D1 when snapshot exceeds 1_500_000 bytes and resolves from R2", async () => {
    const bigSnapshot = makeSnapshot({
      title: "Large Snapshot",
      warnings: ["w".repeat(1_550_000)],
    });

    const ingestRes = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(bigSnapshot),
    });
    expect(ingestRes.status).toBe(201);
    const ingested = (await ingestRes.json()) as IngestResponse;

    const row = await testEnv.DB.prepare(
      "SELECT payload_json FROM snapshots WHERE id = ?1",
    )
      .bind(ingested.snapshot_id)
      .first<{ payload_json: string | null }>();
    expect(row?.payload_json).toBeNull();

    const dashRes = await SELF.fetch("http://localhost/api/dashboard?mode=live");
    expect(dashRes.status).toBe(200);
    const dash = (await dashRes.json()) as DashboardResponse;
    expect(dash.snapshot.title).toBe("Large Snapshot");
    expect(dash.snapshot.warnings[0].length).toBe(1_550_000);
  });

  it("POST /api/meta and GET /api/meta store and return meta.json from R2", async () => {
    const beforeRes = await SELF.fetch("http://localhost/api/meta");
    expect(beforeRes.status).toBe(200);
    const before = (await beforeRes.json()) as MetaResponse;
    expect(before.source).toBe("snapshot");
    expect(before.meta?.version).toBe(DEMO_SNAPSHOT.meta?.version);

    const meta = makeValidMeta();
    const postRes = await SELF.fetch("http://localhost/api/meta", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(meta),
    });
    expect(postRes.status).toBe(201);
    const postBody = (await postRes.json()) as MetaIngestResponse;
    expect(postBody.r2_key).toBe("meta/latest.json");
    expect(postBody.version).toBe("2026.12.06-test");

    const afterRes = await SELF.fetch("http://localhost/api/meta");
    expect(afterRes.status).toBe(200);
    const after = (await afterRes.json()) as MetaResponse;
    expect(after.source).toBe("r2");
    expect(after.meta?.version).toBe("2026.12.06-test");

    const logsRes = await SELF.fetch("http://localhost/api/sync-logs?limit=5");
    expect(logsRes.status).toBe(200);
    const logsBody = (await logsRes.json()) as SyncLogsResponse;
    expect(logsBody.logs.length).toBe(1);
    expect(logsBody.logs[0].source).toBe("api-meta");
    expect(logsBody.logs[0].status).toBe("ok");
  });

  it("GET /api/sync-logs returns newest first, clamps limit 1..100, and unknown /api/* returns JSON 404", async () => {
    const badLimit = await SELF.fetch("http://localhost/api/sync-logs?limit=abc");
    expect(badLimit.status).toBe(400);

    await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(makeSnapshot({ title: "First Ingest" })),
    });
    await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(makeSnapshot({ title: "Second Ingest" })),
    });

    const clampedLow = await SELF.fetch("http://localhost/api/sync-logs?limit=0");
    expect(clampedLow.status).toBe(200);
    const lowBody = (await clampedLow.json()) as SyncLogsResponse;
    expect(lowBody.logs.length).toBe(1);
    expect(lowBody.logs[0].message).toContain("Second Ingest");

    const clampedHigh = await SELF.fetch("http://localhost/api/sync-logs?limit=500");
    expect(clampedHigh.status).toBe(200);
    const highBody = (await clampedHigh.json()) as SyncLogsResponse;
    expect(highBody.logs.length).toBe(2);
    expect(highBody.logs[0].message).toContain("Second Ingest");
    expect(highBody.logs[1].message).toContain("First Ingest");

    const unknown = await SELF.fetch("http://localhost/api/does-not-exist");
    expect(unknown.status).toBe(404);
    expect(await unknown.json()).toEqual({ error: "Not found" });
  });

  it("rejects non-object JSON, boolean schema_version, invalid mode on /api/snapshot/latest, and invalid /api/meta payloads", async () => {
    for (const nonObject of ["[]", "null", '"str"']) {
      const ingestRes = await SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers: authHeaders(),
        body: nonObject,
      });
      expect(ingestRes.status).toBe(400);

      const metaRes = await SELF.fetch("http://localhost/api/meta", {
        method: "POST",
        headers: authHeaders(),
        body: nonObject,
      });
      expect(metaRes.status).toBe(400);
    }

    const boolVersionIngest = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ ...makeSnapshot(), schema_version: true }),
    });
    expect(boolVersionIngest.status).toBe(400);

    const boolVersionMeta = await SELF.fetch("http://localhost/api/meta", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ ...makeValidMeta(), schema_version: true }),
    });
    expect(boolVersionMeta.status).toBe(400);

    const badLatestMode = await SELF.fetch("http://localhost/api/snapshot/latest?mode=invalid");
    expect(badLatestMode.status).toBe(400);

    const badMetaChars = await SELF.fetch("http://localhost/api/meta", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ ...makeValidMeta(), characters: [] }),
    });
    expect(badMetaChars.status).toBe(400);

    const badMetaSlots = await SELF.fetch("http://localhost/api/meta", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        ...makeValidMeta(),
        teams: [
          {
            ...makeValidMeta().teams[0],
            slots: makeValidMeta().teams[0].slots.slice(0, 3),
          },
        ],
      }),
    });
    expect(badMetaSlots.status).toBe(400);
  });

  it("handles Bearer case-insensitivity/whitespace and rejects extra token segments", async () => {
    const okHeaders = [
      `bearer ${VALID_TOKEN}`,
      `BEARER   ${VALID_TOKEN}`,
      `  Bearer\t${VALID_TOKEN}  `,
    ];
    for (const auth of okHeaders) {
      const res = await SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers: { Authorization: auth, "Content-Type": "application/json" },
        body: JSON.stringify(makeSnapshot()),
      });
      expect(res.status).toBe(201);
    }

    const extraToken = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${VALID_TOKEN} extra`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(makeSnapshot()),
    });
    expect(extraToken.status).toBe(401);
  });

  it("serves 1.6MB snapshot from R2 on both /api/dashboard and /api/snapshot/latest when payload_json is NULL", async () => {
    const bigSnapshot = makeSnapshot({
      title: "1.6MB R2 Snapshot",
      warnings: ["w".repeat(1_600_000)],
    });

    const ingestRes = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(bigSnapshot),
    });
    expect(ingestRes.status).toBe(201);
    const ingested = (await ingestRes.json()) as IngestResponse;

    const row = await testEnv.DB.prepare(
      "SELECT payload_json FROM snapshots WHERE id = ?1",
    )
      .bind(ingested.snapshot_id)
      .first<{ payload_json: string | null }>();
    expect(row?.payload_json).toBeNull();

    const dashRes = await SELF.fetch("http://localhost/api/dashboard?mode=live");
    expect(dashRes.status).toBe(200);
    const dash = (await dashRes.json()) as DashboardResponse;
    expect(dash.snapshot.title).toBe("1.6MB R2 Snapshot");
    expect(dash.snapshot.warnings[0].length).toBe(1_600_000);

    const latestRes = await SELF.fetch("http://localhost/api/snapshot/latest?mode=live");
    expect(latestRes.status).toBe(200);
    const latest = (await latestRes.json()) as LatestSnapshotResponse;
    expect(latest.snapshot.title).toBe("1.6MB R2 Snapshot");
    expect(latest.snapshot.warnings[0].length).toBe(1_600_000);
  });

  it("supports PUT /api/meta/upload and PUT /api/meta and serves raw MetaDataV1 on GET /api/meta.json", async () => {
    const missingRaw = await SELF.fetch("http://localhost/api/meta.json");
    expect(missingRaw.status).toBe(404);
    expect(await missingRaw.json()).toEqual({
      error: "No meta.json uploaded to R2",
    });

    const unauthPut = await SELF.fetch("http://localhost/api/meta/upload", {
      method: "PUT",
      headers: authHeaders("wrong-token"),
      body: JSON.stringify(makeValidMeta()),
    });
    expect(unauthPut.status).toBe(401);
    expect(unauthPut.headers.get("WWW-Authenticate")).toBe("Bearer");

    const invalidPut = await SELF.fetch("http://localhost/api/meta/upload", {
      method: "PUT",
      headers: authHeaders(),
      body: JSON.stringify({ ...makeValidMeta(), characters: [] }),
    });
    expect(invalidPut.status).toBe(400);

    const metaV1 = makeValidMeta();
    const putUpload = await SELF.fetch("http://localhost/api/meta/upload", {
      method: "PUT",
      headers: authHeaders(),
      body: JSON.stringify(metaV1),
    });
    expect(putUpload.status).toBe(201);
    const putUploadBody = (await putUpload.json()) as MetaIngestResponse;
    expect(putUploadBody.ok).toBe(true);
    expect(putUploadBody.r2_key).toBe("meta/latest.json");
    expect(putUploadBody.version).toBe("2026.12.06-test");

    const rawRes = await SELF.fetch("http://localhost/api/meta.json");
    expect(rawRes.status).toBe(200);
    const rawMeta = (await rawRes.json()) as MetaDataV1;
    expect(rawMeta.schema_version).toBe(1);
    expect(rawMeta.version).toBe("2026.12.06-test");
    expect(rawMeta.characters).toHaveLength(1);
    expect(rawMeta.teams).toHaveLength(1);
    expect("source" in rawMeta).toBe(false);
    expect("meta" in rawMeta).toBe(false);

    const updatedMeta: MetaDataV1 = { ...metaV1, version: "2026.12.06-put" };
    const putMeta = await SELF.fetch("http://localhost/api/meta", {
      method: "PUT",
      headers: authHeaders(),
      body: JSON.stringify(updatedMeta),
    });
    expect(putMeta.status).toBe(201);

    const rawUpdated = (await (
      await SELF.fetch("http://localhost/api/meta.json")
    ).json()) as MetaDataV1;
    expect(rawUpdated.version).toBe("2026.12.06-put");

    const logsRes = await SELF.fetch("http://localhost/api/sync-logs?limit=5");
    expect(logsRes.status).toBe(200);
    const logsBody = (await logsRes.json()) as SyncLogsResponse;
    expect(logsBody.logs).toHaveLength(2);
    expect(logsBody.logs[0].source).toBe("api-meta");
    expect(logsBody.logs[1].source).toBe("api-meta");
  });

  it("stores payload_json=NULL in D1 when snapshot exceeds 900_000 bytes (950KB test) and resolves from R2", async () => {
    expect(D1_MAX_PAYLOAD_BYTES).toBe(900_000);
    const mediumBigSnapshot = makeSnapshot({
      title: "950KB Snapshot",
      warnings: ["w".repeat(950_000)],
    });

    const ingestRes = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(mediumBigSnapshot),
    });
    expect(ingestRes.status).toBe(201);
    const ingested = (await ingestRes.json()) as IngestResponse;

    const row = await testEnv.DB.prepare(
      "SELECT payload_json FROM snapshots WHERE id = ?1",
    )
      .bind(ingested.snapshot_id)
      .first<{ payload_json: string | null }>();
    expect(row?.payload_json).toBeNull();

    const dashRes = await SELF.fetch("http://localhost/api/dashboard?mode=live");
    expect(dashRes.status).toBe(200);
    const dash = (await dashRes.json()) as DashboardResponse;
    expect(dash.snapshot.title).toBe("950KB Snapshot");
    expect(dash.snapshot.warnings[0].length).toBe(950_000);
  });

  it("GET /api/meta returns { source: 'none', meta: null } when active snapshot has meta: null and no R2 meta exists", async () => {
    const ingestRes = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(makeSnapshot({ title: "No Meta Snapshot", meta: null })),
    });
    expect(ingestRes.status).toBe(201);

    const metaRes = await SELF.fetch("http://localhost/api/meta");
    expect(metaRes.status).toBe(200);
    expect(await metaRes.json()).toEqual({
      source: "none",
      meta: null,
    });
  });

  it("records an error sync_log row when POST/PUT /api/meta fails to persist to R2", async () => {
    const failingBucket = {
      ...testEnv.BUCKET,
      async put() {
        throw new Error("Simulated R2 write failure");
      },
    } as unknown as R2Bucket;

    const ctx = createExecutionContext();
    const req = new Request("http://localhost/api/meta", {
      method: "PUT",
      headers: authHeaders(),
      body: JSON.stringify(makeValidMeta()),
    });
    const res = await worker.fetch(
      req,
      { ...testEnv, BUCKET: failingBucket },
      ctx,
    );
    await waitOnExecutionContext(ctx);
    expect(res.status).toBe(500);
    expect(await res.json()).toEqual({ error: "Failed to persist meta" });

    const logsRes = await SELF.fetch("http://localhost/api/sync-logs?limit=5");
    expect(logsRes.status).toBe(200);
    const logsBody = (await logsRes.json()) as SyncLogsResponse;
    expect(logsBody.logs).toHaveLength(1);
    expect(logsBody.logs[0].status).toBe("error");
    expect(logsBody.logs[0].source).toBe("api-meta");
    expect(logsBody.logs[0].r2_key).toBe("meta/latest.json");
    expect(logsBody.logs[0].message).toContain("Simulated R2 write failure");
  });

  it("enforces META_R2_UPLOAD_TOKEN and optional META_TOKEN on meta endpoints", async () => {
    const noTokensCtx = createExecutionContext();
    const noTokensReq = new Request("http://localhost/api/meta/upload", {
      method: "PUT",
      headers: authHeaders("anything"),
      body: JSON.stringify(makeValidMeta()),
    });
    const noTokensRes = await worker.fetch(
      noTokensReq,
      { ...testEnv, WEB_INGEST_TOKEN: "", META_R2_UPLOAD_TOKEN: "" },
      noTokensCtx,
    );
    await waitOnExecutionContext(noTokensCtx);
    expect(noTokensRes.status).toBe(503);
    expect(await noTokensRes.json()).toEqual({
      error: "Server meta upload token is not configured",
    });

    const uploadSecret = "dedicated-meta-upload-secret";
    const readSecret = "dedicated-meta-read-secret";
    const customEnv = {
      ...testEnv,
      META_R2_UPLOAD_TOKEN: uploadSecret,
      META_TOKEN: readSecret,
    };

    const rejectIngestTokenCtx = createExecutionContext();
    const rejectIngestTokenReq = new Request("http://localhost/api/meta/upload", {
      method: "PUT",
      headers: authHeaders(VALID_TOKEN),
      body: JSON.stringify(makeValidMeta()),
    });
    const rejectIngestTokenRes = await worker.fetch(
      rejectIngestTokenReq,
      customEnv,
      rejectIngestTokenCtx,
    );
    await waitOnExecutionContext(rejectIngestTokenCtx);
    expect(rejectIngestTokenRes.status).toBe(401);

    const acceptUploadTokenCtx = createExecutionContext();
    const acceptUploadTokenReq = new Request("http://localhost/api/meta/upload", {
      method: "PUT",
      headers: authHeaders(uploadSecret),
      body: JSON.stringify(makeValidMeta()),
    });
    const acceptUploadTokenRes = await worker.fetch(
      acceptUploadTokenReq,
      customEnv,
      acceptUploadTokenCtx,
    );
    await waitOnExecutionContext(acceptUploadTokenCtx);
    expect(acceptUploadTokenRes.status).toBe(201);

    for (const authHeader of [undefined, `Bearer wrong`, `Bearer ${VALID_TOKEN}`]) {
      const readCtx = createExecutionContext();
      const headers: Record<string, string> = {};
      if (authHeader) {
        headers.Authorization = authHeader;
      }
      const readReq = new Request("http://localhost/api/meta.json", { headers });
      const readRes = await worker.fetch(readReq, customEnv, readCtx);
      await waitOnExecutionContext(readCtx);
      expect(readRes.status).toBe(401);
      expect(readRes.headers.get("WWW-Authenticate")).toBe("Bearer");
    }

    const validReadCtx = createExecutionContext();
    const validReadReq = new Request("http://localhost/api/meta.json", {
      headers: { Authorization: `Bearer ${readSecret}` },
    });
    const validReadRes = await worker.fetch(validReadReq, customEnv, validReadCtx);
    await waitOnExecutionContext(validReadCtx);
    expect(validReadRes.status).toBe(200);
    const validReadBody = (await validReadRes.json()) as MetaDataV1;
    expect(validReadBody.version).toBe("2026.12.06-test");
  });

  it("GET /api/plan/lock lists the teams the newest plan was building", async () => {
    const lock = async (host = "http://localhost", token: string | null = VALID_TOKEN) =>
      SELF.fetch(`${host}/api/plan/lock`, { headers: token ? authHeaders(token) : {} });

    expect((await lock("http://localhost", null)).status).toBe(401);
    expect(await (await lock()).json()).toEqual({ generated_at: null, teams: [] });

    const [first, second, third] = DEMO_SNAPSHOT.teams;
    const older = makeSnapshot({
      generated_at: "2026-12-06T10:00:00+00:00",
      teams: [{ ...first, active: true, state: "building" }],
    });
    const newest = makeSnapshot({
      teams: [
        { ...first, active: true, state: "building" },
        { ...second, active: true, state: "satisfied" },
        { ...third, active: false, state: "bench" },
      ],
    });
    for (const snapshot of [older, newest]) {
      const res = await SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(snapshot),
      });
      expect(res.status).toBe(201);
    }

    const body = (await (await lock()).json()) as PlanLockResponse;
    expect(body.generated_at).toBe(newest.generated_at);
    // Only active teams being built: not the satisfied one, not the bench.
    expect(body.teams.map((t) => t.key)).toEqual([first.key]);
    expect(body.teams[0].slots).toEqual(first.slots);

    const demo = (await (await lock("http://demo.example.com")).json()) as PlanLockResponse;
    expect(demo).toEqual({ generated_at: null, teams: [] });
  });

  it("stores, lists and clears daily ticks per server day", async () => {
    const put = (body: unknown) =>
      SELF.fetch("http://localhost/api/ticks", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });

    const empty = await SELF.fetch("http://localhost/api/ticks?day=2026-12-08");
    expect(empty.status).toBe(200);
    expect(((await empty.json()) as TicksResponse).done).toEqual([]);

    expect((await put({ day: "2026-12-08", key: "run:Forsaken Rift", done: true })).status).toBe(200);
    expect((await put({ day: "2026-12-08", key: "pickup:abc", done: true })).status).toBe(200);
    // Ticking twice is idempotent.
    const again = await put({ day: "2026-12-08", key: "pickup:abc", done: true });
    expect(((await again.json()) as TicksResponse).done).toEqual(["pickup:abc", "run:Forsaken Rift"]);
    // Another day is independent.
    expect((await put({ day: "2026-12-09", key: "run:Forsaken Rift", done: true })).status).toBe(200);

    const listed = (await (
      await SELF.fetch("http://localhost/api/ticks?day=2026-12-08")
    ).json()) as TicksResponse;
    expect(listed).toEqual({
      day: "2026-12-08",
      done: ["pickup:abc", "run:Forsaken Rift"],
      done_at: { "pickup:abc": expect.any(String), "run:Forsaken Rift": expect.any(String) },
      read_only: false,
    });
    // Each tick carries the time it was ticked.
    for (const at of Object.values(listed.done_at ?? {})) {
      expect(Number.isNaN(Date.parse(at))).toBe(false);
    }

    const cleared = await put({ day: "2026-12-08", key: "pickup:abc", done: false });
    expect(((await cleared.json()) as TicksResponse).done).toEqual(["run:Forsaken Rift"]);
  });

  it("rejects malformed tick requests with 400", async () => {
    const put = (body: unknown) =>
      SELF.fetch("http://localhost/api/ticks", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    expect((await SELF.fetch("http://localhost/api/ticks")).status).toBe(400);
    expect((await SELF.fetch("http://localhost/api/ticks?day=2026-02-30")).status).toBe(400);
    expect((await put({ day: "2026-12-08", key: "", done: true })).status).toBe(400);
    expect((await put({ day: "2026-12-08", key: "x".repeat(201), done: true })).status).toBe(400);
    expect((await put({ day: "2026-12-08", key: "bad\nkey", done: true })).status).toBe(400);
    expect((await put({ day: "2026-12-08", key: "ok", done: "yes" })).status).toBe(400);
    expect((await put(["not", "an", "object"])).status).toBe(400);
  });

  describe("user settings", () => {
    const put = (path: string, body: unknown, headers: Record<string, string> = {}) =>
      SELF.fetch(`http://localhost${path}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json", ...headers },
        body: JSON.stringify(body),
      });
    const getSettings = async () =>
      (await (await SELF.fetch("http://localhost/api/settings")).json()) as SettingsResponse;
    const arlecchino = {
      manual_override: true,
      building: true,
      priority: 1,
      target_level: 90,
      target_normal: 10,
      target_skill: 9,
      target_burst: 9,
      ascended_at_cap: false,
    };

    it("stores character settings, team pins and collections, and lists them", async () => {
      expect(await getSettings()).toEqual({ characters: [], teams: [], collections: [], resin_mode: "balanced", read_only: false });

      const saved = await put("/api/settings/characters/10000096", arlecchino);
      expect(saved.status).toBe(200);
      expect(await saved.json()).toMatchObject({ hoyo_id: 10000096, ...arlecchino });

      // Saving again replaces the row rather than adding one.
      await put("/api/settings/characters/10000096", { ...arlecchino, priority: 2 });
      expect((await put("/api/settings/teams/arle-vape", { manual_override: true, active: false })).status).toBe(200);
      const collectedAt = "2026-12-09T10:00:00.000Z";
      expect((await put("/api/collections", { item_key: "item:100055", collected_at: collectedAt })).status).toBe(200);

      const settings = await getSettings();
      expect(settings.characters).toHaveLength(1);
      expect(settings.characters[0]).toMatchObject({ hoyo_id: 10000096, priority: 2, manual_override: true });
      // An older client that doesn't send `satisfied` leaves the team not satisfied.
      expect(settings.teams).toEqual([
        expect.objectContaining({
          team_key: "arle-vape",
          manual_override: true,
          active: false,
          satisfied: false,
        }),
      ]);
      expect(settings.collections).toEqual([{ item_key: "item:100055", collected_at: collectedAt }]);

      expect(
        (await put("/api/settings/teams/arle-vape", { manual_override: true, active: false, satisfied: true }))
          .status,
      ).toBe(200);
      expect((await getSettings()).teams).toEqual([expect.objectContaining({ satisfied: true })]);
      expect(
        (await put("/api/settings/teams/arle-vape", { manual_override: true, active: false, satisfied: "yes" }))
          .status,
      ).toBe(400);

      // Unticking clears the collection.
      await put("/api/collections", { item_key: "item:100055", collected_at: null });
      expect((await getSettings()).collections).toEqual([]);
    });

    it("includes settings in the live dashboard and empty settings in demo mode", async () => {
      await put("/api/settings/characters/10000096", arlecchino);
      const demo = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
      expect(demo.mode).toBe("demo");
      expect(demo.settings).toEqual({ characters: [], teams: [], collections: [], resin_mode: "balanced" });

      await SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(makeSnapshot()),
      });
      const live = (await (await SELF.fetch("http://localhost/api/dashboard")).json()) as DashboardResponse;
      expect(live.mode).toBe("live");
      expect(live.settings?.characters).toEqual([expect.objectContaining({ hoyo_id: 10000096 })]);
    });

    it("rejects malformed settings writes with 400", async () => {
      const bad = [
        put("/api/settings/characters/abc", arlecchino),
        put("/api/settings/characters/0", arlecchino),
        put("/api/settings/characters/10000096", { ...arlecchino, priority: 0 }),
        put("/api/settings/characters/10000096", { ...arlecchino, target_level: 91 }),
        put("/api/settings/characters/10000096", { ...arlecchino, target_skill: 9.5 }),
        put("/api/settings/characters/10000096", { ...arlecchino, building: "yes" }),
        put("/api/settings/characters/10000096", { manual_override: true }),
        put("/api/settings/teams/bad%20key", { manual_override: true, active: true }),
        put("/api/settings/teams/ok-key", { manual_override: true }),
        put("/api/collections", { item_key: "Lamp Grass", collected_at: null }),
        put("/api/collections", { item_key: "name:Small Lamp Grass", collected_at: null }),
        put("/api/collections", { item_key: "item:1", collected_at: "yesterday" }),
        put("/api/collections", { item_key: "item:1", collected_at: "2099-01-01T00:00:00Z" }),
        put("/api/collections", ["not", "an", "object"]),
      ];
      expect((await Promise.all(bad)).map((r) => r.status)).toEqual(bad.map(() => 400));
      expect(await getSettings()).toEqual({ characters: [], teams: [], collections: [], resin_mode: "balanced", read_only: false });

      const big = await put("/api/settings/teams/ok-key", { manual_override: true, active: true, pad: "x".repeat(3000) });
      expect(big.status).toBe(413);
    });

    it("stores the resin mode and refuses one it doesn't know", async () => {
      const saved = await put("/api/settings/resin-mode", { resin_mode: "finish_first" });
      expect(saved.status).toBe(200);
      expect(await saved.json()).toEqual({ resin_mode: "finish_first" });
      expect((await getSettings()).resin_mode).toBe("finish_first");

      expect((await put("/api/settings/resin-mode", { resin_mode: "hoard" })).status).toBe(400);
      expect((await put("/api/settings/resin-mode", {})).status).toBe(400);
      expect((await getSettings()).resin_mode).toBe("finish_first");

      await put("/api/settings/resin-mode", { resin_mode: "balanced" });
      expect((await getSettings()).resin_mode).toBe("balanced");
    });

    it("imports settings in bulk with the ingest token only", async () => {
      const payload = {
        characters: [{ hoyo_id: 10000096, ...arlecchino }],
        teams: [{ team_key: "neuv-taser", manual_override: true, active: true }],
        collections: [{ item_key: "name:small lamp grass", collected_at: "2026-12-08T22:00:00Z" }],
      };
      expect((await put("/api/settings", payload)).status).toBe(401);
      expect((await put("/api/settings", payload, { Authorization: "Bearer wrong" })).status).toBe(401);

      const res = await put("/api/settings", payload, authHeaders());
      expect(res.status).toBe(200);
      expect(((await res.json()) as SettingsImportResponse).counts).toEqual({
        characters: 1,
        teams: 1,
        collections: 1,
      });
      // Importing the same data again changes nothing but the timestamps.
      await put("/api/settings", payload, authHeaders());
      const settings = await getSettings();
      expect(settings.characters).toHaveLength(1);
      expect(settings.collections).toEqual([
        { item_key: "name:small lamp grass", collected_at: "2026-12-08T22:00:00.000Z" },
      ]);

      const dupes = await put(
        "/api/settings",
        { characters: [payload.characters[0], payload.characters[0]] },
        authHeaders(),
      );
      expect(dupes.status).toBe(400);
    });
  });

  describe("guides.json from n8n", () => {
    const FILE = structuredClone(guidesFixture) as GuidesFileV1;

    function upload(body: unknown, token = VALID_TOKEN, host = "http://localhost") {
      return SELF.fetch(`${host}/api/guides/matches`, {
        method: "PUT",
        headers: authHeaders(token),
        body: JSON.stringify(body),
      });
    }

    it("stores an upload as the latest copy plus a dated one, and serves it back", async () => {
      expect((await SELF.fetch("http://localhost/api/guides/matches")).status).toBe(404);

      const res = await upload(FILE);
      expect(res.status).toBe(201);
      const body = (await res.json()) as GuidesUploadResponse;
      expect(body).toMatchObject({ ok: true, r2_key: "guides/latest.json", videos: FILE.videos.length });

      const read = await SELF.fetch("http://localhost/api/guides/matches");
      expect(read.status).toBe(200);
      expect(await read.json()).toEqual(FILE);

      const listed = await testEnv.BUCKET.list({ prefix: "guides/" });
      const keys = listed.objects.map((o) => o.key);
      expect(keys).toContain("guides/latest.json");
      expect(keys.filter((k) => /^guides\/\d{4}-\d{2}-\d{2}\/[0-9TZ-]+\.json$/.test(k))).toHaveLength(1);
    });

    it("refuses a file gplanner would refuse, and keeps the last good one", async () => {
      expect((await upload(FILE)).status).toBe(201);
      const bad: unknown[] = [
        { ...FILE, stats: { ...FILE.stats, videos: FILE.stats.videos + 1 } },
        { ...FILE, extra: true },
        { ...FILE, schema_version: 2 },
        { ...FILE, amber_version: "nothex" },
        { ...FILE, videos: [...FILE.videos, FILE.videos[0]], stats: { ...FILE.stats, videos: FILE.videos.length + 1 } },
        { ...FILE, videos: [{ ...FILE.videos[0], kind: "boss" }, ...FILE.videos.slice(1)] },
        { ...FILE, videos: [{ ...FILE.videos[0], changed_at: "yesterday" }, ...FILE.videos.slice(1)] },
      ];
      for (const body of bad) {
        expect((await upload(body)).status).toBe(400);
      }
      expect(await (await SELF.fetch("http://localhost/api/guides/matches")).json()).toEqual(FILE);
    });

    it("needs the upload token to write and META_TOKEN to read when it's set", async () => {
      expect((await upload(FILE, "wrong-token")).status).toBe(401);

      const customEnv = { ...testEnv, META_TOKEN: "read-secret" };
      const ctx = createExecutionContext();
      const unauth = await worker.fetch(new Request("http://localhost/api/guides/matches"), customEnv, ctx);
      await waitOnExecutionContext(ctx);
      expect(unauth.status).toBe(401);
    });

    it("has nothing on the demo host", async () => {
      expect((await upload(FILE)).status).toBe(201);
      expect((await SELF.fetch("http://demo.example.com/api/guides/matches")).status).toBe(404);
      expect((await upload(FILE, VALID_TOKEN, "http://demo.example.com")).status).toBe(403);
    });
  });

  describe("exploration guides", () => {
    const SYNC_TOKEN = "test-guides-sync-token";
    const PLAYLIST = "PLT5Qn4XaBe3w";

    function playlistSync(videos: { id: string; title: string; watched?: number | null }[], complete = true) {
      return {
        kind: "playlist",
        playlist_id: PLAYLIST,
        title: "Genshin Impact - Fixture Land 7.2",
        video_count: videos.length,
        complete,
        videos: videos.map((v, position) => ({
          video_id: v.id,
          position,
          title: v.title,
          duration_s: 240,
          watched_pct: v.watched ?? null,
        })),
      };
    }

    async function sync(body: unknown, token = SYNC_TOKEN) {
      return SELF.fetch("http://localhost/api/guides/sync", {
        method: "POST",
        headers: authHeaders(token),
        body: JSON.stringify(body),
      });
    }

    async function state(): Promise<GuidesStateResponse> {
      return (await (await SELF.fetch("http://localhost/api/guides/state")).json()) as GuidesStateResponse;
    }

    it("stores a playlist, parses its region and version, and keeps watched bars", async () => {
      const res = await sync(
        playlistSync([
          { id: "aaaaaaaaaa1", title: "Fixture Quest | World Quests & Puzzles", watched: 100 },
          { id: "aaaaaaaaaa2", title: "All 90 Fixtureculus Locations", watched: null },
        ]),
      );
      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ ok: true, kind: "playlist", count: 2 });

      const body = await state();
      expect(body.read_only).toBe(false);
      expect(body.playlists).toMatchObject([
        { playlist_id: PLAYLIST, region: "Fixture Land", version: "7.2", tracked: true, complete: true, video_count: 2 },
      ]);
      expect(body.videos.map((v) => [v.video_id, v.position])).toEqual([
        ["aaaaaaaaaa1", 0],
        ["aaaaaaaaaa2", 1],
      ]);
      expect(body.watch).toMatchObject([{ video_id: "aaaaaaaaaa1", watched_pct: 100 }]);
    });

    it("drops a video only when a full list no longer has it", async () => {
      await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }, { id: "aaaaaaaaaa2", title: "Two" }]));
      await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }], false));
      expect((await state()).videos).toHaveLength(2);
      await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }], true));
      expect((await state()).videos.map((v) => v.video_id)).toEqual(["aaaaaaaaaa1"]);
    });

    it("adds a description, chapters and the furthest point from a watch page", async () => {
      await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "All 90 Fixtureculus Locations" }]));
      const chapters = [
        { title: "Maps Preview", start_s: 0 },
        { title: "1 to 20", start_s: 89 },
      ];
      const first = await sync({ kind: "video", video_id: "aaaaaaaaaa1", duration_s: 2700, description: "Route", chapters, furthest_s: 600 });
      expect(await first.json()).toEqual({ ok: true, kind: "video", count: 1 });
      // An earlier position later on doesn't move the furthest point back.
      await sync({ kind: "video", video_id: "aaaaaaaaaa1", duration_s: 2700, description: null, chapters: [], furthest_s: 120 });

      const body = await state();
      expect(body.videos[0]).toMatchObject({ duration_s: 2700, description: "Route", chapters });
      expect(body.watch[0].furthest_s).toBe(600);

      const unknown = await sync({ kind: "video", video_id: "zzzzzzzzzz9", duration_s: 10, description: null, chapters: [], furthest_s: 5 });
      expect(await unknown.json()).toEqual({ ok: true, kind: "video", count: 0 });
    });

    it("sets, overrides and clears your own status per video and chapter", async () => {
      await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }]));
      const put = (body: unknown) =>
        SELF.fetch("http://localhost/api/guides/progress/aaaaaaaaaa1", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
      expect((await put({ status: "done" })).status).toBe(200);
      expect((await put({ status: "done", chapter: 2 })).status).toBe(200);
      expect((await state()).progress.map((p) => [p.chapter, p.status])).toEqual([
        [0, "done"],
        [2, "done"],
      ]);
      await put({ status: "not_done" });
      await put({ status: null, chapter: 2 });
      expect((await state()).progress.map((p) => [p.chapter, p.status])).toEqual([[0, "not_done"]]);
    });

    it("untracks a playlist and answers 404 for one it never saw", async () => {
      await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }]));
      const put = (id: string) =>
        SELF.fetch(`http://localhost/api/guides/playlists/${id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tracked: false }),
        });
      expect((await put(PLAYLIST)).status).toBe(200);
      expect((await state()).playlists[0].tracked).toBe(false);
      expect((await put("PLnothingHere1")).status).toBe(404);
    });

    it("shows nothing on the demo host and refuses its writes", async () => {
      await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }]));
      const demo = (await (await SELF.fetch("http://demo.example.com/api/guides/state")).json()) as GuidesStateResponse;
      expect(demo).toEqual({ playlists: [], videos: [], watch: [], progress: [], read_only: true });
      const write = await SELF.fetch("http://demo.example.com/api/guides/sync", {
        method: "POST",
        headers: authHeaders(SYNC_TOKEN),
        body: JSON.stringify(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }])),
      });
      expect(write.status).toBe(403);
    });

    describe("videos for the matching workflow", () => {
      const tick = () => new Promise((resolve) => setTimeout(resolve, 5));

      async function videos(since?: string, token = SYNC_TOKEN, host = "localhost") {
        const query = since === undefined ? "" : `?since=${encodeURIComponent(since)}`;
        return SELF.fetch(`http://${host}/api/guides/videos${query}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
      }

      async function videoIds(since?: string): Promise<string[]> {
        const body = (await (await videos(since)).json()) as GuideMatchVideosResponse;
        return body.videos.map((v) => v.video_id);
      }

      it("lists tracked videos with their playlist, region and version", async () => {
        await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "Fixture Quest | World Quests & Puzzles" }]));
        const res = await videos();
        expect(res.status).toBe(200);
        const body = (await res.json()) as GuideMatchVideosResponse;
        expect(body.since).toBeNull();
        expect(body.videos).toMatchObject([
          {
            video_id: "aaaaaaaaaa1",
            playlist_id: PLAYLIST,
            playlist_title: "Genshin Impact - Fixture Land 7.2",
            region: "Fixture Land",
            version: "7.2",
            title: "Fixture Quest | World Quests & Puzzles",
            chapters: [],
          },
        ]);
        expect(body.videos[0]).not.toHaveProperty("watched_pct");
      });

      it("returns only videos whose title, description or chapters changed since a time", async () => {
        await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }, { id: "aaaaaaaaaa2", title: "Two" }]));
        const first = (await (await videos()).json()) as GuideMatchVideosResponse;
        expect(first.videos).toHaveLength(2);
        const cursor = first.generated_at;
        await tick();

        // A rescan with the same text, or a new watched bar, isn't a change.
        await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One", watched: 50 }, { id: "aaaaaaaaaa2", title: "Two" }]));
        await sync({ kind: "video", video_id: "aaaaaaaaaa1", duration_s: 60, description: null, chapters: [], furthest_s: 30 });
        expect(await videoIds(cursor)).toEqual([]);

        await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }, { id: "aaaaaaaaaa2", title: "Two (fixed)" }]));
        expect(await videoIds(cursor)).toEqual(["aaaaaaaaaa2"]);

        const second = (await (await videos(cursor)).json()) as GuideMatchVideosResponse;
        await tick();
        await sync({ kind: "video", video_id: "aaaaaaaaaa1", duration_s: 60, description: "Pre-Requirements: none", chapters: [], furthest_s: null });
        expect(await videoIds(second.generated_at)).toEqual(["aaaaaaaaaa1"]);

        const third = (await (await videos()).json()) as GuideMatchVideosResponse;
        await tick();
        await sync({ kind: "video", video_id: "aaaaaaaaaa1", duration_s: 60, description: "Pre-Requirements: none", chapters: [], furthest_s: null });
        expect(await videoIds(third.generated_at)).toEqual([]);
      });

      it("leaves out untracked playlists and removed videos", async () => {
        await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }, { id: "aaaaaaaaaa2", title: "Two" }]));
        await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }]));
        expect(await videoIds()).toEqual(["aaaaaaaaaa1"]);
        await SELF.fetch(`http://localhost/api/guides/playlists/${PLAYLIST}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tracked: false }),
        });
        expect(await videoIds()).toEqual([]);
      });

      it("needs the guides token, checks since, and shows nothing on the demo host", async () => {
        await sync(playlistSync([{ id: "aaaaaaaaaa1", title: "One" }]));
        expect((await SELF.fetch("http://localhost/api/guides/videos")).status).toBe(401);
        expect((await videos(undefined, VALID_TOKEN)).status).toBe(401);
        for (const bad of ["yesterday", "2026-12-01", "2026-13-01T00:00:00Z"]) {
          expect((await videos(bad)).status).toBe(400);
        }
        const demo = (await (await videos(undefined, SYNC_TOKEN, "demo.example.com")).json()) as GuideMatchVideosResponse;
        expect(demo.videos).toEqual([]);
      });
    });

    it("needs its own token, and rejects malformed syncs and progress", async () => {
      const good = playlistSync([{ id: "aaaaaaaaaa1", title: "One" }]);
      expect((await sync(good, VALID_TOKEN)).status).toBe(401);
      const bad: unknown[] = [
        { ...good, kind: "nope" },
        { ...good, playlist_id: "x" },
        { ...good, videos: [{ ...good.videos[0], video_id: "short" }] },
        { ...good, videos: [good.videos[0], good.videos[0]] },
        { ...good, videos: [{ ...good.videos[0], watched_pct: 101 }] },
        { kind: "video", video_id: "aaaaaaaaaa1", chapters: [{ title: "B", start_s: 9 }, { title: "A", start_s: 3 }] },
      ];
      for (const body of bad) {
        expect((await sync(body)).status).toBe(400);
      }
      const progress = await SELF.fetch("http://localhost/api/guides/progress/aaaaaaaaaa1", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: "watched" }),
      });
      expect(progress.status).toBe(400);
    });
  });

  it("locks a demo. hostname to the demo snapshot and refuses every write", async () => {
    const ingest = await SELF.fetch("http://localhost/api/ingest", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(makeSnapshot({ title: "Private live data" })),
    });
    expect(ingest.status).toBe(201);
    await SELF.fetch("http://localhost/api/ticks", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ day: "2026-12-06", key: "run:secret", done: true }),
    });

    const dash = (await (
      await SELF.fetch("http://demo.example.com/api/dashboard?mode=live")
    ).json()) as DashboardResponse;
    expect(dash.mode).toBe("demo");
    expect(dash.read_only).toBe(true);
    expect(dash.snapshot.title).toBe(DEMO_SNAPSHOT.title);
    expect(dash.sync_logs).toEqual([]);
    expect(JSON.stringify(dash)).not.toContain("Private live data");

    const latest = (await (
      await SELF.fetch("http://demo.example.com/api/snapshot/latest?mode=live")
    ).json()) as LatestSnapshotResponse;
    expect(latest.mode).toBe("demo");

    const logs = (await (await SELF.fetch("http://demo.example.com/api/sync-logs")).json()) as SyncLogsResponse;
    expect(logs.logs).toEqual([]);

    const ticks = (await (
      await SELF.fetch("http://demo.example.com/api/ticks?day=2026-12-06")
    ).json()) as TicksResponse;
    expect(ticks).toEqual({ day: "2026-12-06", done: [], done_at: {}, read_only: true });

    const writes = await Promise.all([
      SELF.fetch("http://demo.example.com/api/ticks", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day: "2026-12-06", key: "x", done: true }),
      }),
      SELF.fetch("http://demo.example.com/api/ingest", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(makeSnapshot()),
      }),
      SELF.fetch("http://demo.example.com/api/meta", {
        method: "PUT",
        headers: authHeaders(),
        body: JSON.stringify(makeValidMeta()),
      }),
      SELF.fetch("http://demo.example.com/api/settings/teams/any-team", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ manual_override: true, active: true }),
      }),
      SELF.fetch("http://demo.example.com/api/settings", {
        method: "PUT",
        headers: authHeaders(),
        body: JSON.stringify({ characters: [] }),
      }),
      SELF.fetch("http://demo.example.com/api/collections", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ item_key: "item:1", collected_at: null }),
      }),
      SELF.fetch("http://demo.example.com/api/settings/resin-mode", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resin_mode: "finish_first" }),
      }),
    ]);
    expect(writes.map((r) => r.status)).toEqual([403, 403, 403, 403, 403, 403, 403]);

    const settings = (await (await SELF.fetch("http://demo.example.com/api/settings")).json()) as SettingsResponse;
    expect(settings).toEqual({ characters: [], teams: [], collections: [], resin_mode: "balanced", read_only: true });
  });

  describe("the demo host shows nothing live", () => {
    const DEMO = "http://demo.example.com";

    // Every GET route under /api/, with what it needs to answer. A new GET route
    // fails the coverage check below until it's added here, so it gets checked too.
    const GET_REQUESTS: Record<string, { query?: string; headers?: Record<string, string> }> = {
      "/api/health": {},
      "/api/dashboard": { query: "?mode=live" },
      "/api/snapshot/latest": { query: "?mode=live" },
      "/api/meta.json": {},
      "/api/meta": {},
      "/api/sync-logs": {},
      "/api/ticks": { query: "?day=2026-12-06" },
      "/api/settings": {},
      "/api/guides/state": {},
      "/api/guides/videos": { headers: authHeaders("test-guides-sync-token") },
      "/api/guides/matches": {},
      "/api/calculator/avatar-skills": { query: "?avatar_id=10000002", headers: authHeaders() },
      "/api/account-data/latest": { headers: authHeaders() },
      "/api/account-data/refresh": { headers: authHeaders() },
      "/api/plan/status": {},
      "/api/plan/lock": { headers: authHeaders() },
      "/api/sources/:name": { headers: authHeaders() },
    };

    async function seedLiveData(): Promise<string[]> {
      const ingest = await SELF.fetch("http://localhost/api/ingest", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(makeSnapshot({ title: "Private live data" })),
      });
      expect(ingest.status).toBe(201);
      const { snapshot_id } = (await ingest.json()) as IngestResponse;

      const tick = await SELF.fetch("http://localhost/api/ticks", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day: "2026-12-06", key: "run:secret", done: true }),
      });
      expect(tick.status).toBe(200);

      const guide = await SELF.fetch("http://localhost/api/guides/sync", {
        method: "POST",
        headers: authHeaders("test-guides-sync-token"),
        body: JSON.stringify({
          kind: "playlist",
          playlist_id: "PLT5Qn4XaBe3w",
          title: "Genshin Impact - Fixture Land 7.2",
          video_count: 1,
          complete: true,
          videos: [
            { video_id: "aaaaaaaaaa1", position: 0, title: "Secret Live Quest | World Quests", duration_s: 240, watched_pct: 50 },
          ],
        }),
      });
      expect(guide.status).toBe(200);

      const meta = await SELF.fetch("http://localhost/api/meta/upload", {
        method: "PUT",
        headers: authHeaders(),
        body: JSON.stringify(makeValidMeta()),
      });
      expect(meta.ok).toBe(true);

      const health = (await (await SELF.fetch("http://localhost/api/health")).json()) as HealthResponse;
      expect(health.latest_ingested_at).not.toBeNull();
      return ["Private live data", "run:secret", "Secret Live Quest", snapshot_id, health.latest_ingested_at as string];
    }

    it("covers every GET route", () => {
      const routes = new Set(
        worker.routes.filter((r) => r.method === "GET" && r.path.startsWith("/api/")).map((r) => r.path),
      );
      expect([...routes].sort()).toEqual(Object.keys(GET_REQUESTS).sort());
    });

    it("never returns a live marker from any GET route", async () => {
      const markers = await seedLiveData();
      for (const [path, { query = "", headers }] of Object.entries(GET_REQUESTS)) {
        const res = await SELF.fetch(`${DEMO}${path}${query}`, { headers });
        expect(res.status, path).toBeLessThan(500);
        const text = await res.text();
        for (const marker of markers) {
          expect(text, `${path} leaks ${marker}`).not.toContain(marker);
        }
      }
    });

    it("reports the demo snapshot in /api/health, not the live ingest", async () => {
      await seedLiveData();
      const res = await SELF.fetch(`${DEMO}/api/health`);
      expect(res.status).toBe(200);
      const body = (await res.json()) as HealthResponse;
      expect(body.has_ingested).toBe(false);
      expect(body.latest_ingested_at).toBeNull();
      expect(body.latest_server_day).toBe(DEMO_SNAPSHOT.server_day);
    });

    it("answers /api/meta from the bundled demo snapshot, even with meta in R2", async () => {
      await seedLiveData();
      const live = (await (await SELF.fetch("http://localhost/api/meta")).json()) as MetaResponse;
      expect(live.source).toBe("r2");

      const demo = (await (await SELF.fetch(`${DEMO}/api/meta`)).json()) as MetaResponse;
      const demoMeta = DEMO_SNAPSHOT.meta ?? null;
      expect(demo).toEqual({ source: demoMeta ? "snapshot" : "none", meta: demoMeta });
    });

    it("refuses /api/meta.json on the demo, even with meta in R2", async () => {
      await seedLiveData();
      expect((await SELF.fetch("http://localhost/api/meta.json")).status).toBe(200);
      expect((await SELF.fetch(`${DEMO}/api/meta.json`)).status).toBe(404);
    });

    it("treats a DEMO_HOSTS hostname as the demo, and only that hostname", async () => {
      await seedLiveData();
      const demo = (await (
        await SELF.fetch("http://genshin-demo.projects.sujaysn.dev/api/dashboard?mode=live")
      ).json()) as DashboardResponse;
      expect(demo.mode).toBe("demo");
      expect(JSON.stringify(demo)).not.toContain("Private live data");

      const write = await SELF.fetch("http://genshin-demo.projects.sujaysn.dev/api/ticks", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day: "2026-12-06", key: "x", done: true }),
      });
      expect(write.status).toBe(403);

      // The private name next to it is not the demo: with no Access JWT it is
      // refused instead of serving anything.
      const privateHost = await SELF.fetch("http://genshin.projects.sujaysn.dev/api/dashboard");
      expect(privateHost.status).toBe(403);
      expect(await privateHost.text()).not.toContain(DEMO_SNAPSHOT.title);
    });
  });
});

describe("isDemoHostname", () => {
  const env = { DEMO_HOSTS: "genshin-demo.example.com, Other-Demo.example.com." };

  it("matches demo. hostnames and listed hostnames, ignoring case and a trailing dot", () => {
    expect(isDemoHostname("demo.example.com", {})).toBe(true);
    expect(isDemoHostname("DEMO.example.com", {})).toBe(true);
    expect(isDemoHostname("genshin-demo.example.com", env)).toBe(true);
    expect(isDemoHostname("GENSHIN-DEMO.example.com.", env)).toBe(true);
    expect(isDemoHostname("other-demo.example.com", env)).toBe(true);
  });

  it("matches listed hostnames exactly", () => {
    expect(isDemoHostname("genshin.example.com", env)).toBe(false);
    expect(isDemoHostname("x.genshin-demo.example.com", env)).toBe(false);
    expect(isDemoHostname("genshin-demo.example.com.evil.test", env)).toBe(false);
    expect(isDemoHostname("localhost", env)).toBe(false);
    expect(isDemoHostname("localhost", { DEMO_HOSTS: " , " })).toBe(false);
  });

  it("makes every hostname the demo with DEMO_ONLY=1", () => {
    expect(isDemoHostname("genshin.example.com", { DEMO_ONLY: "1" })).toBe(true);
    expect(isDemoHostname("genshin.example.com", { DEMO_ONLY: "0" })).toBe(false);
  });
});
