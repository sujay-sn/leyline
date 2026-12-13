import { createMiddleware } from "hono/factory";
import { createRemoteJWKSet, type JWTPayload, type JWTVerifyGetKey, jwtVerify } from "jose";
import type { WorkerEnv } from "./auth.ts";
import { isDemoHostname } from "./demo.ts";

/**
 * Cloudflare Access in front of the private hostname is the first lock. This is
 * the second: every /api/* request on a non-demo, non-local host must carry a
 * valid Access JWT for this application, and a machine's service token may only
 * use the routes pinned to it. Anything missing or wrong is refused, never let
 * through.
 */

/** Who may call a route: the browser app, or one of the machine clients. */
export type RouteGroup = "app" | "pc" | "n8n" | "extension" | "planner";

const MACHINE_GROUPS: readonly RouteGroup[] = ["pc", "n8n", "extension", "planner"];

const CALCULATOR_ROUTES = [
  "POST /api/calculator/compute",
  "POST /api/calculator/batch-compute",
  "GET /api/calculator/avatar-skills",
] as const;

/**
 * Every /api route, by who may call it. A Worker test fails if a route exists
 * that no group lists, so a new route has to be placed here on purpose.
 */
export const ROUTE_GROUPS: Readonly<Record<RouteGroup, readonly string[]>> = {
  // The web app, for a signed-in browser.
  app: [
    "GET /api/health",
    "GET /api/dashboard",
    "GET /api/snapshot/latest",
    "GET /api/meta",
    "GET /api/sync-logs",
    "GET /api/ticks",
    "PUT /api/ticks",
    "GET /api/settings",
    "PUT /api/settings/characters/:hoyoId",
    "PUT /api/settings/teams/:teamKey",
    "PUT /api/settings/resin-mode",
    "PUT /api/collections",
    "GET /api/guides/state",
    "PUT /api/guides/progress/:videoId",
    "PUT /api/guides/playlists/:playlistId",
    "GET /api/plan/status",
    "POST /api/plan/runs",
    "POST /api/account-data/refresh",
  ],
  // gplanner on the PC: pushes the plan and collections, reads settings, ticks,
  // meta and guides, and can price targets through the calculator relay.
  pc: [
    "GET /api/health",
    "POST /api/ingest",
    "GET /api/settings",
    "PUT /api/settings",
    "GET /api/ticks",
    "GET /api/meta.json",
    "GET /api/guides/matches",
    "POST /api/account-data",
    "GET /api/account-data/latest",
    "GET /api/account-data/refresh",
    "GET /api/plan/lock",
    ...CALCULATOR_ROUTES,
  ],
  // n8n: uploads meta.json and guides.json, reads videos for guide matching, and
  // fetches the meta sources that refuse Google Cloud through the source relay.
  n8n: [
    "GET /api/health",
    "GET /api/sources/:name",
    "POST /api/meta",
    "PUT /api/meta",
    "POST /api/meta/upload",
    "PUT /api/meta/upload",
    "GET /api/guides/videos",
    "PUT /api/guides/matches",
  ],
  // The Leyline extension: guide syncs only.
  extension: ["GET /api/health", "POST /api/guides/sync"],
  // The cookie-free planner on the VM: plans from the latest collection (never
  // writes one) and pushes the plan. No ticks: the Notion copy stays on the PC.
  planner: [
    "GET /api/health",
    "GET /api/account-data/latest",
    "GET /api/settings",
    "GET /api/meta.json",
    "GET /api/guides/matches",
    "POST /api/ingest",
    "GET /api/plan/lock",
    "POST /api/plan/claim",
    "POST /api/plan/runs/:runId/finish",
    ...CALCULATOR_ROUTES,
  ],
};

function matchesPattern(pattern: string, method: string, path: string): boolean {
  const space = pattern.indexOf(" ");
  const want = pattern.slice(0, space);
  const head = method === "HEAD" ? "GET" : method;
  if (want !== head) return false;
  const a = pattern.slice(space + 1).split("/");
  const b = path.split("/");
  if (a.length !== b.length) return false;
  return a.every((part, i) => (part.startsWith(":") ? b[i] !== "" : part === b[i]));
}

/** Whether a route group may call `method path`. */
export function groupAllows(group: RouteGroup, method: string, path: string): boolean {
  return ROUTE_GROUPS[group].some((pattern) => matchesPattern(pattern, method.toUpperCase(), path));
}

/** Parses ACCESS_SERVICE_TOKENS: `{"<client id>": ["pc"], ...}`. Bad JSON pins nothing. */
export function parseServiceTokenPins(raw: string | undefined): Map<string, Set<RouteGroup>> {
  const pins = new Map<string, Set<RouteGroup>>();
  if (!raw?.trim()) return pins;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return pins;
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) return pins;
  for (const [clientId, groups] of Object.entries(parsed as Record<string, unknown>)) {
    if (!clientId.trim() || !Array.isArray(groups)) continue;
    const allowed = new Set<RouteGroup>();
    for (const g of groups) {
      if (typeof g === "string" && (MACHINE_GROUPS as readonly string[]).includes(g)) {
        allowed.add(g as RouteGroup);
      }
    }
    if (allowed.size > 0) pins.set(clientId.trim(), allowed);
  }
  return pins;
}

const LOOPBACK = new Set(["localhost", "127.0.0.1", "::1", "[::1]", "host.docker.internal"]);

/** Hostnames that only ever exist on your own machine. */
export function isLoopbackHostname(hostname: string): boolean {
  const host = hostname.trim().toLowerCase().replace(/\.$/, "");
  return LOOPBACK.has(host) || host.endsWith(".localhost");
}

/** `https://<team>.cloudflareaccess.com`, from either that or the bare host name. */
export function teamOrigin(raw: string): string | null {
  const value = raw.trim().replace(/\/+$/, "");
  if (!value) return null;
  try {
    const url = new URL(value.includes("://") ? value : `https://${value}`);
    if (url.protocol !== "https:" || url.pathname !== "/" || url.search || url.hash) return null;
    return url.origin;
  } catch {
    return null;
  }
}

let keySourceOverride: ((team: string) => JWTVerifyGetKey) | null = null;
const remoteKeySets = new Map<string, JWTVerifyGetKey>();

/**
 * Where signing keys come from. Production fetches Access's published certs (and
 * caches them); tests pass a local key set so they never touch the network.
 * `null` restores the default.
 */
export function setAccessKeySource(source: ((team: string) => JWTVerifyGetKey) | null): void {
  keySourceOverride = source;
}

function keysFor(team: string): JWTVerifyGetKey {
  if (keySourceOverride) return keySourceOverride(team);
  let keys = remoteKeySets.get(team);
  if (!keys) {
    keys = createRemoteJWKSet(new URL(`${team}/cdn-cgi/access/certs`));
    remoteKeySets.set(team, keys);
  }
  return keys;
}

export type AccessIdentity =
  | { kind: "browser"; email: string }
  | { kind: "service"; clientId: string; groups: ReadonlySet<RouteGroup> };

/** Who a verified token belongs to, or null when it's neither a login nor a pinned service token. */
export function identityFrom(
  payload: JWTPayload,
  pins: Map<string, Set<RouteGroup>>,
): AccessIdentity | null {
  const commonName = typeof payload.common_name === "string" ? payload.common_name.trim() : "";
  if (commonName) {
    const groups = pins.get(commonName);
    return groups ? { kind: "service", clientId: commonName, groups } : null;
  }
  const email = typeof payload.email === "string" ? payload.email.trim() : "";
  return email ? { kind: "browser", email } : null;
}

/**
 * The app reads this header to tell an Access refusal (an expired login) from an
 * ordinary error.
 */
export const ACCESS_DENIED_HEADER = "X-Leyline-Access";

function forbidden(): Response {
  return Response.json({ error: "Forbidden" }, { status: 403, headers: { [ACCESS_DENIED_HEADER]: "denied" } });
}

export const requireAccess = createMiddleware<{ Bindings: WorkerEnv }>(async (c, next) => {
  let hostname: string;
  try {
    hostname = new URL(c.req.url).hostname;
  } catch {
    return forbidden();
  }

  // The demo serves only bundled data and refuses writes, so it needs no login.
  if (isDemoHostname(hostname, c.env)) {
    await next();
    return;
  }

  // Local development only: both the switch and a loopback hostname.
  if (c.env.ACCESS_DISABLED?.trim() === "1" && isLoopbackHostname(hostname)) {
    await next();
    return;
  }

  const team = teamOrigin(c.env.ACCESS_TEAM_DOMAIN ?? "");
  const audience = c.env.ACCESS_AUD?.trim() ?? "";
  if (!team || !audience) {
    return c.json({ error: "Access is not configured" }, 503);
  }

  const token = c.req.header("Cf-Access-Jwt-Assertion")?.trim() ?? "";
  if (!token) return forbidden();

  let payload: JWTPayload;
  try {
    ({ payload } = await jwtVerify(token, keysFor(team), {
      issuer: team,
      audience,
      algorithms: ["RS256"],
    }));
  } catch {
    return forbidden();
  }

  const identity = identityFrom(payload, parseServiceTokenPins(c.env.ACCESS_SERVICE_TOKENS));
  if (!identity) return forbidden();

  const method = c.req.method.toUpperCase();
  const path = c.req.path;
  const allowed =
    identity.kind === "browser"
      ? groupAllows("app", method, path)
      : [...identity.groups].some((group) => groupAllows(group, method, path));
  if (!allowed) return forbidden();

  await next();
});
