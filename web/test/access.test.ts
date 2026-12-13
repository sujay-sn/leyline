import { createExecutionContext, env as testEnv, waitOnExecutionContext } from "cloudflare:test";
import {
  createLocalJWKSet,
  exportJWK,
  generateKeyPair,
  type JWK,
  type JWTPayload,
  SignJWT,
} from "jose";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import type { DashboardResponse } from "../src/types/snapshot.ts";
import {
  groupAllows,
  isLoopbackHostname,
  parseServiceTokenPins,
  ROUTE_GROUPS,
  type RouteGroup,
  setAccessKeySource,
  teamOrigin,
} from "../worker/access.ts";
import { setCalculatorFetch } from "../worker/calculator.ts";
import { DEMO_SNAPSHOT } from "../worker/demo.ts";
import worker from "../worker/index.ts";

const TEAM = "https://leyline-test.cloudflareaccess.com";
const AUD = "test-aud-tag";
const HOST = "https://genshin.projects.sujaysn.dev";
const PC = "pc-client.access";
const N8N = "n8n-client.access";
const EXTENSION = "extension-client.access";
const PLANNER = "planner-client.access";
const INGEST_TOKEN = "test-local-ingest-token";
const SYNC_TOKEN = "test-guides-sync-token";

type Keys = Awaited<ReturnType<typeof generateKeyPair>>;
let signing: Keys;
let stranger: Keys;

beforeAll(async () => {
  signing = await generateKeyPair("RS256", { extractable: true });
  stranger = await generateKeyPair("RS256", { extractable: true });
  const jwk: JWK = { ...(await exportJWK(signing.publicKey)), kid: "test-key", alg: "RS256", use: "sig" };
  const keys = createLocalJWKSet({ keys: [jwk] });
  setAccessKeySource(() => keys);
  // The calculator relay never reaches HoYoLAB from a test.
  setCalculatorFetch(async () => Response.json({ retcode: 0, message: "OK", data: {} }));
});

afterAll(() => {
  setAccessKeySource(null);
  setCalculatorFetch(null);
});

function accessEnv(overrides: Record<string, string | undefined> = {}) {
  return {
    ...testEnv,
    ACCESS_DISABLED: undefined,
    ACCESS_TEAM_DOMAIN: TEAM,
    ACCESS_AUD: AUD,
    ACCESS_SERVICE_TOKENS: JSON.stringify({
      [PC]: ["pc"],
      [N8N]: ["n8n"],
      [EXTENSION]: ["extension"],
      [PLANNER]: ["planner"],
    }),
    ...overrides,
  };
}

async function token(
  claims: JWTPayload,
  { key = signing.privateKey, issuer = TEAM, audience = AUD, expires = "5m" } = {},
): Promise<string> {
  return new SignJWT(claims)
    .setProtectedHeader({ alg: "RS256", kid: "test-key" })
    .setIssuer(issuer)
    .setAudience(audience)
    .setIssuedAt()
    .setExpirationTime(expires)
    .sign(key);
}

const login = () => token({ email: "me@example.com", sub: "user-1" });
const service = (clientId: string) => token({ common_name: clientId, sub: "" });

async function call(
  path: string,
  {
    method = "GET",
    jwt,
    bearer,
    body,
    host = HOST,
    env = accessEnv(),
  }: { method?: string; jwt?: string; bearer?: string; body?: unknown; host?: string; env?: object } = {},
): Promise<Response> {
  const headers: Record<string, string> = {};
  if (jwt) headers["Cf-Access-Jwt-Assertion"] = jwt;
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const ctx = createExecutionContext();
  const res = await worker.fetch(
    new Request(`${host}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) }),
    env,
    ctx,
  );
  await waitOnExecutionContext(ctx);
  return res;
}

describe("Access JWT check", () => {
  it("refuses a request with no token, without saying why", async () => {
    const res = await call("/api/dashboard");
    expect(res.status).toBe(403);
    expect(await res.json()).toEqual({ error: "Forbidden" });
    // The app reads this to show its sign-in banner rather than a plain error.
    expect(res.headers.get("X-Leyline-Access")).toBe("denied");
    const write = await call("/api/ticks", { method: "PUT", body: { day: "2026-12-06", key: "x", done: true } });
    expect(write.status).toBe(403);
  });

  it("refuses a bad signature, the wrong audience or issuer, and an expired token", async () => {
    const claims = { email: "me@example.com" };
    for (const jwt of [
      await token(claims, { key: stranger.privateKey }),
      await token(claims, { audience: "another-app" }),
      await token(claims, { issuer: "https://someone-else.cloudflareaccess.com" }),
      await token(claims, { expires: "-1m" }),
      "not-a-jwt",
    ]) {
      expect((await call("/api/dashboard", { jwt })).status).toBe(403);
    }
  });

  it("lets a signed-in browser use the app routes only", async () => {
    const jwt = await login();
    const res = await call("/api/dashboard", { jwt });
    expect(res.status).toBe(200);
    expect(((await res.json()) as DashboardResponse).read_only).toBeDefined();
    expect((await call("/api/ticks?day=2026-12-06", { jwt })).status).toBe(200);
    expect((await call("/api/health", { method: "HEAD", jwt })).status).not.toBe(403);

    // Machine routes stay shut, even with the right bearer token.
    const ingest = await call("/api/ingest", { method: "POST", jwt, bearer: INGEST_TOKEN, body: {} });
    expect(ingest.status).toBe(403);
    expect((await call("/api/meta.json", { jwt })).status).toBe(403);
  });

  it("pins each service token to its own routes", async () => {
    const pc = await service(PC);
    expect((await call("/api/settings", { jwt: pc })).status).toBe(200);
    expect((await call("/api/ticks?day=2026-12-06", { jwt: pc })).status).toBe(200);
    // Past Access, the bearer check still applies.
    expect((await call("/api/ingest", { method: "POST", jwt: pc, body: {} })).status).toBe(401);
    expect((await call("/api/dashboard", { jwt: pc })).status).toBe(403);
    expect((await call("/api/guides/sync", { method: "POST", jwt: pc, bearer: SYNC_TOKEN, body: {} })).status).toBe(403);

    const extension = await service(EXTENSION);
    expect((await call("/api/ingest", { method: "POST", jwt: extension, bearer: INGEST_TOKEN, body: {} })).status).toBe(
      403,
    );
    expect((await call("/api/settings", { jwt: extension })).status).toBe(403);
    // Reaches the route, which then rejects the empty body.
    expect((await call("/api/guides/sync", { method: "POST", jwt: extension, bearer: SYNC_TOKEN, body: {} })).status).toBe(
      400,
    );

    const n8n = await service(N8N);
    expect((await call("/api/guides/videos", { jwt: n8n, bearer: SYNC_TOKEN })).status).toBe(200);
    expect((await call("/api/ticks?day=2026-12-06", { jwt: n8n })).status).toBe(403);
    // guides.json: n8n writes it, gplanner reads it, and neither does the other's half.
    expect((await call("/api/guides/matches", { method: "PUT", jwt: n8n, bearer: INGEST_TOKEN, body: {} })).status).toBe(
      400,
    );
    expect((await call("/api/guides/matches", { jwt: n8n })).status).toBe(403);
    expect((await call("/api/guides/matches", { jwt: pc })).status).toBe(404);
    expect((await call("/api/guides/matches", { method: "PUT", jwt: pc, bearer: INGEST_TOKEN, body: {} })).status).toBe(
      403,
    );
  });

  it("lets the planner reach the calculator relay and nothing else", async () => {
    const planner = await service(PLANNER);
    const item = { avatar_id: 10000002, avatar_level_current: 1, avatar_level_target: 20 };
    const compute = { method: "POST", bearer: INGEST_TOKEN, body: item };
    expect((await call("/api/calculator/compute", { ...compute, jwt: planner })).status).toBe(200);
    expect(
      (await call("/api/calculator/batch-compute", { method: "POST", jwt: planner, bearer: INGEST_TOKEN, body: { items: [item] } }))
        .status,
    ).toBe(200);
    expect(
      (await call("/api/calculator/avatar-skills?avatar_id=10000002", { jwt: planner, bearer: INGEST_TOKEN })).status,
    ).toBe(200);
    // The PC can price targets the same way.
    expect((await call("/api/calculator/compute", { ...compute, jwt: await service(PC) })).status).toBe(200);

    // It reads the latest collection (none yet here) but never pushes one.
    expect((await call("/api/account-data/latest", { jwt: planner, bearer: INGEST_TOKEN })).status).toBe(404);
    expect(
      (await call("/api/account-data", { method: "POST", jwt: planner, bearer: INGEST_TOKEN, body: {} })).status,
    ).toBe(403);
    expect((await call("/api/account-data", { method: "POST", jwt: await service(PC), bearer: INGEST_TOKEN, body: {} })).status).toBe(
      400,
    );
    // It reads what it plans from and pushes the plan (an empty body is refused past Access).
    expect((await call("/api/settings", { jwt: planner })).status).toBe(200);
    expect((await call("/api/ingest", { method: "POST", jwt: planner, bearer: INGEST_TOKEN, body: {} })).status).toBe(400);
    // Nothing the browser or the PC's Notion copy uses.
    expect((await call("/api/ticks?day=2026-12-06", { jwt: planner })).status).toBe(403);
    expect((await call("/api/settings", { method: "PUT", jwt: planner, bearer: INGEST_TOKEN, body: {} })).status).toBe(403);
    expect((await call("/api/dashboard", { jwt: planner })).status).toBe(403);
    // Neither a browser login nor the other machines can use the relay.
    expect((await call("/api/calculator/compute", { ...compute, jwt: await login() })).status).toBe(403);
    expect((await call("/api/calculator/compute", { ...compute, jwt: await service(N8N) })).status).toBe(403);
    expect((await call("/api/calculator/compute", { ...compute, jwt: await service(EXTENSION) })).status).toBe(403);
  });

  it("refuses a service token that isn't pinned", async () => {
    expect((await call("/api/settings", { jwt: await service("unknown.access") })).status).toBe(403);
    const unpinned = accessEnv({ ACCESS_SERVICE_TOKENS: undefined });
    expect((await call("/api/settings", { jwt: await service(PC), env: unpinned })).status).toBe(403);
  });

  it("refuses a valid token with neither an email nor a service token name", async () => {
    expect((await call("/api/dashboard", { jwt: await token({ sub: "x" }) })).status).toBe(403);
  });

  it("fails closed with 503 when Access isn't configured", async () => {
    for (const overrides of [
      { ACCESS_TEAM_DOMAIN: undefined },
      { ACCESS_AUD: undefined },
      { ACCESS_AUD: "  " },
      { ACCESS_TEAM_DOMAIN: "http://leyline-test.cloudflareaccess.com" },
    ]) {
      const res = await call("/api/dashboard", { jwt: await login(), env: accessEnv(overrides) });
      expect(res.status).toBe(503);
    }
  });

  it("leaves the demo host open and read-only", async () => {
    const res = await call("/api/dashboard", { host: "https://genshin-demo.projects.sujaysn.dev" });
    expect(res.status).toBe(200);
    expect(((await res.json()) as DashboardResponse).snapshot.title).toBe(DEMO_SNAPSHOT.title);
    const write = await call("/api/ticks", {
      method: "PUT",
      host: "https://genshin-demo.projects.sujaysn.dev",
      body: { day: "2026-12-06", key: "x", done: true },
    });
    expect(write.status).toBe(403);
  });

  it("skips the check only for loopback hosts with ACCESS_DISABLED=1", async () => {
    const off = accessEnv({ ACCESS_DISABLED: "1", ACCESS_TEAM_DOMAIN: undefined, ACCESS_AUD: undefined });
    expect((await call("/api/dashboard", { host: "http://localhost:5173", env: off })).status).toBe(200);
    expect((await call("/api/dashboard", { host: "http://127.0.0.1:5173", env: off })).status).toBe(200);
    // Not on a real hostname, switch or not.
    expect((await call("/api/dashboard", { env: off })).status).toBe(503);
    expect((await call("/api/dashboard", { env: accessEnv({ ACCESS_DISABLED: "1" }) })).status).toBe(403);
    // Not on localhost without the switch.
    expect((await call("/api/dashboard", { host: "http://localhost:5173" })).status).toBe(403);
  });

  it("places every /api route in at least one group", () => {
    const routes = worker.routes.filter((r) => r.method !== "ALL" && r.path.startsWith("/api/"));
    expect(routes.length).toBeGreaterThan(10);
    const groups = Object.keys(ROUTE_GROUPS) as RouteGroup[];
    for (const r of routes) {
      expect(
        groups.some((g) => groupAllows(g, r.method, r.path)),
        `${r.method} ${r.path} is in no Access route group`,
      ).toBe(true);
    }
  });
});

describe("Access helpers", () => {
  it("matches routes by method and path, with :params as one segment", () => {
    expect(groupAllows("app", "PUT", "/api/settings/characters/10000002")).toBe(true);
    expect(groupAllows("app", "PUT", "/api/settings/characters/")).toBe(false);
    expect(groupAllows("app", "PUT", "/api/settings/characters/1/x")).toBe(false);
    expect(groupAllows("app", "POST", "/api/ticks")).toBe(false);
    expect(groupAllows("app", "HEAD", "/api/dashboard")).toBe(true);
  });

  it("reads the service-token pins, keeping only machine groups", () => {
    const pins = parseServiceTokenPins(
      JSON.stringify({ a: ["pc", "app", "nope"], b: ["app"], " ": ["pc"], c: "pc", d: ["planner"] }),
    );
    expect([...pins.keys()]).toEqual(["a", "d"]);
    expect([...(pins.get("a") ?? [])]).toEqual(["pc"]);
    expect([...(pins.get("d") ?? [])]).toEqual(["planner"]);
    expect(parseServiceTokenPins("{not json").size).toBe(0);
    expect(parseServiceTokenPins("[]").size).toBe(0);
    expect(parseServiceTokenPins(undefined).size).toBe(0);
  });

  it("normalises the team domain", () => {
    expect(teamOrigin("leyline.cloudflareaccess.com")).toBe("https://leyline.cloudflareaccess.com");
    expect(teamOrigin("https://leyline.cloudflareaccess.com/")).toBe("https://leyline.cloudflareaccess.com");
    expect(teamOrigin("http://leyline.cloudflareaccess.com")).toBeNull();
    expect(teamOrigin("https://leyline.cloudflareaccess.com/path")).toBeNull();
    expect(teamOrigin("")).toBeNull();
  });

  it("knows loopback hostnames", () => {
    for (const host of ["localhost", "LOCALHOST.", "127.0.0.1", "[::1]", "app.localhost", "host.docker.internal"]) {
      expect(isLoopbackHostname(host), host).toBe(true);
    }
    for (const host of ["genshin.projects.sujaysn.dev", "localhost.example.com", "127.0.0.2"]) {
      expect(isLoopbackHostname(host), host).toBe(false);
    }
  });
});
