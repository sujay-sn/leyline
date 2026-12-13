import { env as testEnv, reset, SELF } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import collectionFixture from "../../tests/fixtures/collection/collection_valid.json";
import type { AccountDataResponse, SyncLogsResponse } from "../src/types/snapshot.ts";
import { ACCOUNT_DATA_LATEST_KEY, buildAccountDataR2Key, validateAccountData } from "../worker/account.ts";
import { applyTestMigrations } from "./apply-migrations.ts";

const TOKEN = "test-local-ingest-token";
const COLLECTION = collectionFixture as Record<string, unknown>;

function push(body: unknown, { token = TOKEN, host = "http://localhost" } = {}): Promise<Response> {
  return SELF.fetch(`${host}/api/account-data`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function latest({ token = TOKEN, host = "http://localhost" } = {}): Promise<Response> {
  return SELF.fetch(`${host}/api/account-data/latest`, { headers: { Authorization: `Bearer ${token}` } });
}

describe("collection checks", () => {
  it("accepts the shared fixture and sums it up", () => {
    expect(validateAccountData(COLLECTION)).toEqual({
      collected_at: "2026-12-13T00:48:05+00:00",
      server_day: "2026-12-13",
      characters_count: 2,
      has_inventory: true,
      failures_count: 0,
      cookies_expired: false,
    });
  });

  it("accepts a collection where the cookies were rejected", () => {
    const expired = {
      ...COLLECTION,
      roster: null,
      notes: null,
      exploration: null,
      owned: null,
      inventory_for: [],
      failures: ["Roster not read: HoYoLAB rejected the cookies"],
      cookies_expired: true,
    };
    expect(validateAccountData(expired)).toMatchObject({
      characters_count: null,
      has_inventory: false,
      failures_count: 1,
      cookies_expired: true,
    });
  });

  it("refuses anything off the outline", () => {
    const bad: unknown[] = [
      null,
      [],
      { ...COLLECTION, schema_version: 2 },
      { ...COLLECTION, uid: "800000000" },
      { ...COLLECTION, collected_at: "2026-12-13T08:48:05+08:00" },
      { ...COLLECTION, collected_at: "yesterday" },
      { ...COLLECTION, server_day: "13 Dec" },
      { ...COLLECTION, roster: [] },
      { ...COLLECTION, roster: { characters: "none" } },
      { ...COLLECTION, notes: "full" },
      { ...COLLECTION, owned: [{ item_id: 1, covered: -1 }] },
      { ...COLLECTION, owned: [{ item_id: 1, covered: 1, name: "x" }] },
      { ...COLLECTION, inventory_for: [1] },
      { ...COLLECTION, failures: [42] },
      { ...COLLECTION, cookies_expired: "no" },
    ];
    for (const body of bad) {
      expect(() => validateAccountData(body), JSON.stringify(body).slice(0, 80)).toThrow();
    }
    const { notes: _notes, ...missing } = COLLECTION;
    expect(() => validateAccountData(missing)).toThrow(/notes: required/);
  });

  it("names the dated copy after the collection time", () => {
    expect(buildAccountDataR2Key("2026-12-13T00:48:05+00:00", "abc")).toBe(
      "account/2026-12-13/2026-12-13T00-48-05Z-abc.json",
    );
  });
});

describe("account data routes", () => {
  beforeEach(async () => {
    await reset();
    await applyTestMigrations();
  });

  it("stores a collection and serves it back as the latest", async () => {
    expect((await latest()).status).toBe(404);
    const res = await push(COLLECTION);
    expect(res.status).toBe(201);
    const body = (await res.json()) as AccountDataResponse;
    expect(body).toMatchObject({ collected_at: COLLECTION.collected_at, server_day: "2026-12-13", latest: true });

    const read = await latest();
    expect(read.status).toBe(200);
    expect(await read.json()).toEqual(COLLECTION);

    const row = await testEnv.DB.prepare("SELECT * FROM account_data WHERE id = ?1").bind(body.id).first();
    expect(row).toMatchObject({ characters_count: 2, has_inventory: 1, failures_count: 0, cookies_expired: 0 });
    expect(await testEnv.BUCKET.get(String(row?.r2_key))).not.toBeNull();

    const logs = (await (await SELF.fetch("http://localhost/api/sync-logs")).json()) as SyncLogsResponse;
    expect(logs.logs[0]).toMatchObject({ source: "api-account-data", status: "ok", characters_count: 2 });
  });

  it("never lets an older collection replace a newer one as the latest", async () => {
    const newer = { ...COLLECTION, collected_at: "2026-12-13T06:00:00+00:00" };
    expect((await push(newer)).status).toBe(201);
    const late = await push(COLLECTION);
    expect(late.status).toBe(201);
    expect(((await late.json()) as AccountDataResponse).latest).toBe(false);
    expect(((await (await latest()).json()) as { collected_at: string }).collected_at).toBe(newer.collected_at);
    const count = await testEnv.DB.prepare("SELECT COUNT(*) AS n FROM account_data").first<{ n: number }>();
    expect(count?.n).toBe(2);
  });

  it("logs a collection with rejected cookies as an error", async () => {
    const expired = {
      ...COLLECTION,
      roster: null,
      owned: null,
      inventory_for: [],
      failures: ["Roster not read: rejected"],
      cookies_expired: true,
    };
    expect((await push(expired)).status).toBe(201);
    const logs = (await (await SELF.fetch("http://localhost/api/sync-logs")).json()) as SyncLogsResponse;
    expect(logs.logs[0]).toMatchObject({ source: "api-account-data", status: "error" });
  });

  it("refuses a bad collection, a wrong token and the demo", async () => {
    expect((await push({ ...COLLECTION, schema_version: 9 })).status).toBe(400);
    expect((await push(COLLECTION, { token: "wrong" })).status).toBe(401);
    expect((await latest({ token: "wrong" })).status).toBe(401);
    expect((await push(COLLECTION, { host: "http://demo.example.com" })).status).toBe(403);
    expect((await push(COLLECTION)).status).toBe(201);
    expect((await latest({ host: "http://demo.example.com" })).status).toBe(404);
    expect(await testEnv.BUCKET.get(ACCOUNT_DATA_LATEST_KEY)).not.toBeNull();
  });
});
