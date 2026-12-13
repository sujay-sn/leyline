import { createExecutionContext, env as testEnv, waitOnExecutionContext } from "cloudflare:test";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  CALCULATOR_BASE,
  MAX_BATCH_ITEMS,
  setCalculatorFetch,
  validateAvatarSkillsQuery,
  validateBatchComputeRequest,
  validateComputeRequest,
} from "../worker/calculator.ts";
import worker from "../worker/index.ts";

const TOKEN = "test-local-ingest-token";

// Shaped like what gplanner builds for one character: level, three talents, weapon.
const ITEM = {
  avatar_id: 10000089,
  avatar_level_current: 80,
  avatar_level_target: 90,
  skill_list: [
    { id: 8931, level_current: 1, level_target: 1 },
    { id: 8932, level_current: 6, level_target: 9 },
    { id: 8939, level_current: 6, level_target: 9 },
  ],
  weapon: { id: 11513, level_current: 80, level_target: 90 },
};

const ANSWER = { retcode: 0, message: "OK", data: { overall_consume: [{ id: 104319, num: 3 }] } };

type Seen = { url: string; method: string; headers: Headers; body: unknown };
let seen: Seen[];
let reply: (req: Request) => Promise<Response>;

beforeEach(() => {
  seen = [];
  reply = async () => Response.json(ANSWER);
  setCalculatorFetch(async (req) => {
    const text = req.method === "GET" ? "" : await req.text();
    seen.push({ url: req.url, method: req.method, headers: req.headers, body: text ? JSON.parse(text) : null });
    return reply(req);
  });
});

afterEach(() => {
  setCalculatorFetch(null);
});

async function call(
  path: string,
  { method = "POST", body, bearer = TOKEN, host = "http://localhost" }: {
    method?: string;
    body?: unknown;
    bearer?: string | null;
    host?: string;
  } = {},
): Promise<Response> {
  const headers: Record<string, string> = {};
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const ctx = createExecutionContext();
  const res = await worker.fetch(
    new Request(`${host}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) }),
    testEnv,
    ctx,
  );
  await waitOnExecutionContext(ctx);
  return res;
}

describe("calculator request checks", () => {
  it("accepts what gplanner sends and pins the language", () => {
    expect(validateComputeRequest(ITEM)).toEqual({ ...ITEM, lang: "en-us" });
    expect(validateComputeRequest({ ...ITEM, lang: "en-us", element_attr_id: 4 }).element_attr_id).toBe(4);
    expect(validateBatchComputeRequest({ items: [ITEM, { ...ITEM, avatar_id: 10000002 }] })).toEqual({
      items: [ITEM, { ...ITEM, avatar_id: 10000002 }],
      lang: "en-us",
    });
    // A level-only request has no talents or weapon.
    const bare = { avatar_id: 10000002, avatar_level_current: 1, avatar_level_target: 20 };
    expect(validateComputeRequest(bare)).toEqual({ ...bare, lang: "en-us" });
  });

  it("refuses account lookups", () => {
    expect(() => validateBatchComputeRequest({ items: [ITEM], uid: "800000000", region: "os_asia" })).toThrow(
      /account lookups/,
    );
    expect(() => validateComputeRequest({ ...ITEM, uid: "800000000" })).toThrow(/account lookups/);
    expect(() => validateBatchComputeRequest({ items: [{ ...ITEM, region: "os_asia" }] })).toThrow(/account lookups/);
  });

  it("refuses anything outside the calculator's shape", () => {
    const bad: unknown[] = [
      null,
      [],
      { ...ITEM, reliquary_list: [] },
      { ...ITEM, lang: "zh-cn" },
      { ...ITEM, avatar_id: "10000089" },
      { ...ITEM, avatar_id: 0 },
      { ...ITEM, avatar_level_current: 0 },
      { ...ITEM, avatar_level_target: 101 },
      { ...ITEM, avatar_level_current: 90, avatar_level_target: 80 },
      { ...ITEM, avatar_level_current: 1.5 },
      { ...ITEM, element_attr_id: 8 },
      { ...ITEM, skill_list: {} },
      { ...ITEM, skill_list: [...ITEM.skill_list, ...ITEM.skill_list] },
      { ...ITEM, skill_list: [{ id: 1, level_current: 1, level_target: 16 }] },
      { ...ITEM, skill_list: [{ id: 1, level_current: 1, level_target: 2, extra: 1 }] },
      { ...ITEM, weapon: { id: 11513, level_current: 90, level_target: 80 } },
    ];
    for (const body of bad) {
      expect(() => validateComputeRequest(body), JSON.stringify(body)).toThrow();
    }
    expect(() => validateBatchComputeRequest({ items: [] })).toThrow();
    expect(() => validateBatchComputeRequest({ items: Array(MAX_BATCH_ITEMS + 1).fill(ITEM) })).toThrow();
    expect(() => validateBatchComputeRequest({ items: [ITEM], extra: true })).toThrow();
  });

  it("checks the talent list query", () => {
    expect(validateAvatarSkillsQuery(new URLSearchParams("avatar_id=10000089")).toString()).toBe(
      "avatar_id=10000089&lang=en-us",
    );
    expect(validateAvatarSkillsQuery(new URLSearchParams("avatar_id=10000007&element_attr_id=4")).toString()).toBe(
      "avatar_id=10000007&element_attr_id=4&lang=en-us",
    );
    for (const query of [
      "",
      "avatar_id=",
      "avatar_id=abc",
      "avatar_id=-1",
      "avatar_id=1&avatar_id=2",
      "avatar_id=1&uid=800000000",
      "avatar_id=1&element_attr_id=9",
    ]) {
      expect(() => validateAvatarSkillsQuery(new URLSearchParams(query)), query).toThrow();
    }
  });
});

describe("calculator relay routes", () => {
  it("forwards a compute with the calculator's Referer and no cookies", async () => {
    const res = await call("/api/calculator/compute", { body: ITEM });
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual(ANSWER);
    expect(seen).toHaveLength(1);
    expect(seen[0].url).toBe(`${CALCULATOR_BASE}/v2/compute`);
    expect(seen[0].method).toBe("POST");
    expect(seen[0].headers.get("Referer")).toBe("https://act.hoyolab.com/");
    expect(seen[0].headers.get("Cookie")).toBeNull();
    expect(seen[0].headers.get("Authorization")).toBeNull();
    expect(seen[0].body).toEqual({ ...ITEM, lang: "en-us" });
  });

  it("forwards a batch without uid or region", async () => {
    const res = await call("/api/calculator/batch-compute", { body: { items: [ITEM] } });
    expect(res.status).toBe(200);
    expect(seen[0].url).toBe(`${CALCULATOR_BASE}/v3/batch_compute`);
    expect(seen[0].body).toEqual({ items: [ITEM], lang: "en-us" });
  });

  it("forwards the talent list as a GET", async () => {
    const res = await call("/api/calculator/avatar-skills?avatar_id=10000089", { method: "GET" });
    expect(res.status).toBe(200);
    expect(seen[0].method).toBe("GET");
    expect(seen[0].url).toBe(`${CALCULATOR_BASE}/v1/avatarSkill/list?avatar_id=10000089&lang=en-us`);
  });

  it("passes a calculator error through for the planner to read", async () => {
    reply = async () => Response.json({ retcode: -502, message: "Something went wrong", data: null });
    const res = await call("/api/calculator/compute", { body: ITEM });
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ retcode: -502, message: "Something went wrong", data: null });
  });

  it("answers 502 when the calculator doesn't give a usable answer", async () => {
    const failures: Array<() => Promise<Response>> = [
      async () => new Response("busy", { status: 503 }),
      async () => new Response("<html>nope</html>", { status: 200 }),
      async () => Response.json([1, 2]),
      async () => Response.json({ message: "no retcode" }),
      async () => {
        throw new TypeError("network down");
      },
    ];
    for (const failure of failures) {
      reply = failure;
      const res = await call("/api/calculator/compute", { body: ITEM });
      expect(res.status).toBe(502);
      expect(((await res.json()) as { error: string }).error).toMatch(/calculator/i);
    }
  });

  it("refuses bad bodies before calling out", async () => {
    expect((await call("/api/calculator/compute", { body: { ...ITEM, uid: "800000000" } })).status).toBe(400);
    expect((await call("/api/calculator/batch-compute", { body: { items: [ITEM], region: "os_asia" } })).status).toBe(
      400,
    );
    expect((await call("/api/calculator/avatar-skills?avatar_id=x", { method: "GET" })).status).toBe(400);
    expect(seen).toHaveLength(0);
  });

  it("needs the ingest token", async () => {
    expect((await call("/api/calculator/compute", { body: ITEM, bearer: null })).status).toBe(401);
    expect((await call("/api/calculator/compute", { body: ITEM, bearer: "wrong" })).status).toBe(401);
    expect((await call("/api/calculator/avatar-skills?avatar_id=1", { method: "GET", bearer: null })).status).toBe(401);
    expect(seen).toHaveLength(0);
  });

  it("is closed on the demo", async () => {
    const host = "http://demo.example.com";
    expect((await call("/api/calculator/compute", { body: ITEM, host })).status).toBe(403);
    expect((await call("/api/calculator/batch-compute", { body: { items: [ITEM] }, host })).status).toBe(403);
    expect((await call("/api/calculator/avatar-skills?avatar_id=1", { method: "GET", host })).status).toBe(404);
    expect(seen).toHaveLength(0);
  });
});
