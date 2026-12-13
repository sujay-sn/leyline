import { createExecutionContext, env as testEnv, waitOnExecutionContext } from "cloudflare:test";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import worker from "../worker/index.ts";
import { RELAYED_SOURCES, setSourceFetch } from "../worker/sources.ts";

const TOKEN = "test-local-ingest-token";
// Synthetic: long enough to pass for a guide page.
const PAGE = `<html><body><h1>Best Teams</h1>${"<p>team row</p>".repeat(400)}</body></html>`;

type Seen = { url: string; method: string; headers: Headers };
let seen: Seen[];
let reply: (req: Request) => Promise<Response>;

beforeEach(() => {
  seen = [];
  reply = async () => new Response(PAGE, { status: 200, headers: { "Content-Type": "text/html" } });
  setSourceFetch(async (req) => {
    seen.push({ url: req.url, method: req.method, headers: req.headers });
    return reply(req);
  });
});

afterEach(() => {
  setSourceFetch(null);
});

async function call(
  path: string,
  { bearer = TOKEN, host = "http://localhost" }: { bearer?: string | null; host?: string } = {},
): Promise<Response> {
  const headers: Record<string, string> = {};
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  const ctx = createExecutionContext();
  const res = await worker.fetch(new Request(`${host}${path}`, { headers }), testEnv, ctx);
  await waitOnExecutionContext(ctx);
  return res;
}

describe("source relay", () => {
  it("fetches a named source with a browser User-Agent and returns its HTML", async () => {
    const res = await call("/api/sources/game8-teams");
    expect(res.status).toBe(200);
    expect(res.headers.get("Content-Type")).toContain("text/html");
    expect(await res.text()).toBe(PAGE);
    expect(seen).toHaveLength(1);
    expect(seen[0].url).toBe(RELAYED_SOURCES["game8-teams"]);
    expect(seen[0].method).toBe("GET");
    expect(seen[0].headers.get("User-Agent")).toContain("Mozilla/5.0");
    // Nothing of the caller's goes out: no token, no cookies.
    expect(seen[0].headers.get("Authorization")).toBeNull();
    expect(seen[0].headers.get("Cookie")).toBeNull();
  });

  it("only knows the listed sources and never takes a URL", async () => {
    expect((await call("/api/sources/prydwen-tier")).status).toBe(404);
    expect((await call("/api/sources/constructor")).status).toBe(404);
    expect((await call(`/api/sources/${encodeURIComponent("https://example.com/")}`)).status).toBe(404);
    expect((await call("/api/sources/game8-teams?u=https://example.com/")).status).toBe(200);
    expect(seen.map((s) => s.url)).toEqual([RELAYED_SOURCES["game8-teams"]]);
  });

  it("answers 502 for a bot challenge, an HTTP error or a page too short to be the guide", async () => {
    reply = async () => new Response("", { status: 202, headers: { "x-amzn-waf-action": "challenge" } });
    const waf = await call("/api/sources/game8-tier");
    expect(waf.status).toBe(502);
    expect(((await waf.json()) as { error: string }).error).toContain("bot challenge");

    reply = async () => new Response("Just a moment", { status: 403, headers: { "cf-mitigated": "challenge" } });
    expect((await call("/api/sources/game8-tier")).status).toBe(502);

    reply = async () => new Response("Server error", { status: 500 });
    const http = await call("/api/sources/game8-tier");
    expect(http.status).toBe(502);
    expect(((await http.json()) as { error: string }).error).toContain("HTTP 500");

    reply = async () => new Response("<html>short</html>", { status: 200 });
    const short = await call("/api/sources/game8-tier");
    expect(short.status).toBe(502);
    expect(((await short.json()) as { error: string }).error).toContain("only");

    reply = async () => {
      throw new Error("network down");
    };
    expect((await call("/api/sources/game8-tier")).status).toBe(502);
  });

  it("needs the meta upload token", async () => {
    expect((await call("/api/sources/game8-teams", { bearer: null })).status).toBe(401);
    expect((await call("/api/sources/game8-teams", { bearer: "wrong" })).status).toBe(401);
    expect(seen).toHaveLength(0);
  });

  it("is closed on the demo", async () => {
    expect((await call("/api/sources/game8-teams", { host: "http://demo.example.com" })).status).not.toBe(200);
    expect(seen).toHaveLength(0);
  });
});
