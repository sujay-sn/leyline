import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App, { appRoutes } from "../src/App.tsx";
import { resetSignedOut } from "../src/lib/api.ts";
import demoSnapshot from "../src/data/demo-snapshot.json";
import type {
  DashboardResponse,
  GuidesStateResponse,
  PlanStatusResponse,
  SnapshotV1,
  SyncLogEntry,
} from "../src/types/snapshot.ts";

const DEMO = demoSnapshot as SnapshotV1;
// Demo server day is Sunday 2026-12-06; its reset is 2026-12-07T09:00Z.
const BEFORE_RESET = Date.parse("2026-12-07T02:00:00Z");
const AFTER_RESET = Date.parse("2026-12-07T12:00:00Z");

interface FakeApi {
  dashboard?: DashboardResponse;
  dashboardStatus?: number;
  syncLogs?: SyncLogEntry[];
  /** Status for settings writes; 200 by default. */
  settingsStatus?: number;
  guides?: GuidesStateResponse;
  /** Status for guide progress writes; 200 by default. */
  guidesStatus?: number;
  /** What /api/plan/status answers; the plan bar stays hidden without it. */
  planStatus?: PlanStatusResponse;
}

const NO_GUIDES: GuidesStateResponse = { playlists: [], videos: [], watch: [], progress: [], read_only: false };

function dashboard(overrides: Partial<DashboardResponse> = {}): DashboardResponse {
  return {
    mode: "live",
    read_only: false,
    has_ingested: true,
    snapshot_id: "3f1c9a2e-demo",
    ingested_at: "2026-12-06T09:05:00Z",
    snapshot: DEMO,
    sync_logs: [],
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installApi(api: FakeApi = {}) {
  const calls: { method: string; url: string; body?: unknown }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url.startsWith("/api/dashboard")) {
      if (api.dashboardStatus && api.dashboardStatus >= 400) {
        return json({ error: "Database is asleep." }, api.dashboardStatus);
      }
      return json(api.dashboard ?? dashboard());
    }
    if (url.startsWith("/api/ticks") && method === "GET") {
      return json({ day: DEMO.server_day, done: [], read_only: false });
    }
    if (url.startsWith("/api/ticks") && method === "PUT") return json({ ok: true });
    if (url.startsWith("/api/settings/") && method === "PUT") {
      if (api.settingsStatus && api.settingsStatus >= 400) return json({ error: "nope" }, api.settingsStatus);
      const body = JSON.parse(String(init?.body));
      const [, , , kind, rawKey] = url.split("/");
      const key = decodeURIComponent(rawKey);
      const updated_at = new Date().toISOString();
      return json(
        kind === "characters"
          ? { hoyo_id: Number(key), ...body, updated_at }
          : { team_key: key, ...body, updated_at },
      );
    }
    if (url === "/api/collections" && method === "PUT") return json(JSON.parse(String(init?.body)));
    if (url.startsWith("/api/sync-logs")) return json({ logs: api.syncLogs ?? [] });
    if (url === "/api/plan/status" && api.planStatus) return json(api.planStatus);
    if (url === "/api/plan/runs" && method === "POST" && api.planStatus) {
      const run = {
        id: "run-1",
        reason: "replan",
        status: "queued",
        requested_at: new Date().toISOString(),
        claimed_at: null,
        lease_until: null,
        finished_at: null,
        message: null,
      } as const;
      api.planStatus = { ...api.planStatus, queued: run };
      return json({ run }, 202);
    }
    if (url === "/api/account-data/refresh" && method === "POST" && api.planStatus) {
      const at = new Date().toISOString();
      api.planStatus = { ...api.planStatus, refresh_requested_at: at };
      return json({ refresh_requested_at: at }, 202);
    }
    if (url === "/api/guides/state") return json(api.guides ?? NO_GUIDES);
    if (url.startsWith("/api/guides/progress/") && method === "PUT") {
      if (api.guidesStatus && api.guidesStatus >= 400) return json({ error: "nope" }, api.guidesStatus);
      return json(JSON.parse(String(init?.body)));
    }
    return json({ error: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

function renderAt(path: string) {
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] });
  return render(<App router={router} />);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], shouldAdvanceTime: true });
  vi.setSystemTime(BEFORE_RESET);
  window.localStorage.clear();
  resetSignedOut();
  // jsdom has no scrolling; ScrollRestoration calls this on every navigation.
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Today", () => {
  it("leads with the server day, resin and today's runs", async () => {
    installApi();
    renderAt("/");
    expect(await screen.findByRole("heading", { level: 1, name: "Sunday" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Spend your resin" })).toBeInTheDocument();
    for (const step of DEMO.resin_plan.steps) {
      expect(screen.getByRole("heading", { level: 3, name: step.source })).toBeInTheDocument();
    }
    expect(
      screen.getByText((_, el) => el?.tagName === "P" && /^0 of 6 tasks done/.test(el.textContent ?? "")),
    ).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("shows both building teams and marks one satisfied", async () => {
    const { calls } = installApi();
    renderAt("/");
    const section = (await screen.findByRole("heading", { level: 2, name: "Building now" })).closest("section")!;
    expect(within(section).getByRole("heading", { level: 3, name: "Furina Double Hydro National" })).toBeInTheDocument();
    expect(within(section).getByRole("heading", { level: 3, name: "Nahida Aggravate" })).toBeInTheDocument();
    fireEvent.click(within(section).getAllByRole("button", { name: "Mark satisfied" })[0]);
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          method: "PUT",
          url: "/api/settings/teams/hypercarry-vaporize",
          body: { manual_override: true, active: false, satisfied: true },
        }),
      ),
    );
    expect(await within(section).findByText(/next team in line takes its slot/)).toBeInTheDocument();
  });

  it("chooses how resin is split and says when it starts", async () => {
    const { calls } = installApi();
    renderAt("/");
    const group = await screen.findByRole("group", { name: "How resin is split between the teams" });
    expect(within(group).getByRole("button", { name: "Balanced" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(within(group).getByRole("button", { name: "Finish first team" }));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          method: "PUT",
          url: "/api/settings/resin-mode",
          body: { resin_mode: "finish_first" },
        }),
      ),
    );
    expect(within(group).getByRole("button", { name: "Finish first team" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/Finish first team starts from the next plan: press Re-plan/)).toBeInTheDocument();
  });

  it("ticks a run, saves it to the server day and remembers it locally", async () => {
    const { calls } = installApi();
    renderAt("/");
    const step = DEMO.resin_plan.steps[0];
    const tick = await screen.findByRole("button", { name: `Mark ${step.source} as done` });
    fireEvent.click(tick);
    expect(screen.getByRole("button", { name: `Mark ${step.source} as not done` })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await waitFor(() =>
      expect(calls).toContainEqual({
        method: "PUT",
        url: "/api/ticks",
        body: { day: DEMO.server_day, key: `run:${step.key}`, done: true },
      }),
    );
    // Each tick is kept with the time it was ticked.
    const saved = JSON.parse(window.localStorage.getItem(`gplanner-ticks:${DEMO.server_day}`)!);
    expect(Object.keys(saved)).toEqual([`run:${step.key}`]);
    expect(Date.parse(saved[`run:${step.key}`])).toBeGreaterThanOrEqual(BEFORE_RESET);
  });

  it("takes a ticked run's resin off the resin counter", async () => {
    installApi();
    const { container } = renderAt("/");
    const step = DEMO.resin_plan.steps.find((s) => s.total_resin > 0)!;
    const resin = () => Number(container.querySelector(".resin-value")?.textContent);
    const tick = await screen.findByRole("button", { name: `Mark ${step.source} as done` });
    const before = resin();
    expect(before).toBeGreaterThanOrEqual(step.total_resin);
    fireEvent.click(tick);
    await waitFor(() => expect(resin()).toBe(before - step.total_resin));
    // Unticking gives it back.
    fireEvent.click(screen.getByRole("button", { name: `Mark ${step.source} as not done` }));
    await waitFor(() => expect(resin()).toBe(before));
  });

  it("keeps demo ticks in the browser and never writes to the server", async () => {
    const { calls } = installApi({ dashboard: dashboard({ mode: "demo", read_only: true, has_ingested: false }) });
    renderAt("/");
    expect(await screen.findByRole("note")).toHaveTextContent("demo data");
    const pickup = DEMO.resin_plan.overworld_tasks[0];
    fireEvent.click(screen.getByRole("button", { name: `Mark ${pickup.name} as done` }));
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
    expect(calls.some((c) => c.url.startsWith("/api/ticks"))).toBe(false);
  });

  it("moves to the live server day and flags a stale live plan after reset", async () => {
    vi.setSystemTime(AFTER_RESET);
    installApi();
    renderAt("/");
    expect(await screen.findByRole("heading", { level: 1, name: "Monday" })).toBeInTheDocument();
    const banner = screen.getByRole("status");
    expect(banner).toHaveTextContent("This is Sunday's plan");
    expect(banner).toHaveTextContent("One run is for a domain that's closed today");

    // Justice books farm Tue/Fri/Sun: the run is greyed out and can't be ticked on Monday.
    const closed = screen.getByRole("heading", { level: 3, name: "Pale Forgotten Glory" }).closest("li")!;
    expect(closed).toHaveClass("is-closed");
    expect(within(closed).getByText(/Closed today, opens Tuesday/)).toBeInTheDocument();
    expect(within(closed).queryByRole("button")).not.toBeInTheDocument();
    expect(document.querySelector(".resin-progress")).toHaveTextContent("0 of 5 tasks done");

    // Notes from before the reset are projected forward and labelled as such.
    const chips = screen.getByRole("list", { name: "Daily status" });
    expect(within(chips).getByText("Commissions 0 of 4")).toBeInTheDocument();
    expect(within(chips).getByText("Collect your expeditions")).toBeInTheDocument();
    expect(screen.getByText(/Worked out from Sunday's sync/)).toBeInTheDocument();
  });

  it("splits free pickups into things to gather and enemy drops", async () => {
    vi.setSystemTime(BEFORE_RESET);
    installApi();
    renderAt("/");
    const gather = await screen.findByRole("region", { name: "Gather" });
    expect(within(gather).getByText("Lakelight Lily")).toBeInTheDocument();
    const drops = screen.getByRole("region", { name: "Enemy drops" });
    expect(within(drops).getByText("Energy Nectar")).toBeInTheDocument();
    expect(within(drops).getByText(/From Whopperflowers/)).toBeInTheDocument();
  });

  it("does not call an old demo snapshot stale", async () => {
    vi.setSystemTime(AFTER_RESET);
    installApi({ dashboard: dashboard({ mode: "demo", read_only: true }) });
    renderAt("/");
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });
});

describe("Roster and character pages", () => {
  it("shows builds first, then everyone, and filters by search", async () => {
    installApi();
    renderAt("/roster");
    await screen.findByRole("heading", { level: 1, name: "Roster" });
    const building = DEMO.characters.filter((c) => c.building);
    expect(screen.getAllByRole("link", { name: /Furina|Fischl/ })).toHaveLength(building.length);
    expect(screen.queryByRole("link", { name: /Nahida/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Everyone" }));
    expect(screen.getByRole("link", { name: /Nahida/ })).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("Search by name or weapon"), { target: { value: "kaz" } });
    expect(screen.getByRole("link", { name: /Kaedehara Kazuha/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Nahida/ })).not.toBeInTheDocument();
  });

  it("opens a dossier that lists what's left to build", async () => {
    installApi();
    renderAt("/roster/10000031");
    expect(await screen.findByRole("heading", { level: 1, name: "Fischl" })).toBeInTheDocument();
    const status = screen.getByRole("heading", { level: 2, name: /things? left|Build complete/ });
    const panel = status.closest("section")!;
    expect(within(panel).getByText("Get 4pc Golden Troupe")).toBeInTheDocument();
    expect(within(panel).getByText("Swap Sands")).toBeInTheDocument();
  });

  it("says when the equipped weapon isn't one of the meta picks", async () => {
    const offList: SnapshotV1 = {
      ...DEMO,
      characters: DEMO.characters.map((c) =>
        c.hoyo_id === 10000031 && c.roster && c.recommendation
          ? {
              ...c,
              roster: { ...c.roster, weapon: { ...c.roster.weapon, name: "Hamayumi" } },
              recommendation: {
                ...c.recommendation,
                valid_weapons: [
                  { name: "Polar Star", rarity: 5 },
                  { name: "The Stringless", rarity: 4 },
                ] as typeof c.recommendation.valid_weapons,
              },
            }
          : c,
      ),
    };
    installApi({ dashboard: dashboard({ snapshot: offList }) });
    renderAt("/roster/10000031");
    expect(await screen.findByText(/Your Hamayumi isn't one of the meta picks/)).toBeInTheDocument();
  });

  it("says so when a character key matches nobody", async () => {
    installApi();
    renderAt("/roster/does-not-exist");
    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent(/isn't|not|No /i);
  });
});

describe("Teams and Log", () => {
  it("features active teams and benches the rest", async () => {
    installApi();
    renderAt("/teams");
    await screen.findByRole("heading", { level: 1, name: "Teams" });
    expect(screen.getByRole("heading", { level: 2, name: "Furina Double Hydro National" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Nahida Aggravate" })).toBeInTheDocument();
    const bench = screen.getByRole("heading", { level: 2, name: "On the bench" }).closest("section")!;
    expect(within(bench).getByText("Imaginarium Mono Pyro")).toBeInTheDocument();
    // Lyney isn't owned, so the bench says so and the header doesn't count the team as fieldable.
    expect(within(bench).getByText(/needs Lyney/)).toBeInTheDocument();
    expect(screen.getByText(/chosen from 2 meta teams you can field/)).toBeInTheDocument();
  });

  it("says when a benched team is waiting on characters an active team uses", async () => {
    const shared: SnapshotV1 = {
      ...DEMO,
      teams: [
        ...DEMO.teams,
        { ...DEMO.teams[1], key: "nahida-again", name: "Nahida Spread", active: false, readiness_pct: 70 },
      ],
    };
    installApi({ dashboard: dashboard({ snapshot: shared }) });
    renderAt("/teams");
    const bench = (await screen.findByRole("heading", { level: 2, name: "On the bench" })).closest("section")!;
    expect(
      within(bench).getByText(/shares Nahida, Fischl, Kaedehara Kazuha and Zhongli with Nahida Aggravate/),
    ).toBeInTheDocument();
  });

  it("shows how much of each team's full strength the account reaches", async () => {
    const withPotential: SnapshotV1 = {
      ...DEMO,
      teams: DEMO.teams.map((t, i) => ({ ...t, account_potential: [77, 81, 64][i] ?? null })),
    };
    installApi({ dashboard: dashboard({ snapshot: withPotential }) });
    renderAt("/teams");
    const active = await screen.findByRole("article", { name: "Furina Double Hydro National" });
    expect(within(active).getByText("77%")).toBeInTheDocument();
    expect(within(active).getByText("potential")).toBeInTheDocument();
    expect(screen.getByText(/Potential is how much of a team's full strength/)).toBeInTheDocument();
    const bench = screen.getByRole("heading", { level: 2, name: "On the bench" }).closest("section")!;
    expect(within(bench).getByText(/64% potential/)).toBeInTheDocument();
  });

  it("leaves potential out for snapshots that don't have it", async () => {
    installApi();
    renderAt("/teams");
    await screen.findByRole("heading", { level: 1, name: "Teams" });
    expect(screen.queryByText("potential")).not.toBeInTheDocument();
    expect(screen.queryByText(/Potential is how much/)).not.toBeInTheDocument();
  });

  it("keeps the detail on the Log page and blocks unsafe map links", async () => {
    const unsafe: SnapshotV1 = {
      ...DEMO,
      materials: DEMO.materials.map((m, i) => (i === 0 ? { ...m, map_link: "javascript:alert(1)" } : m)),
    };
    installApi({ dashboard: dashboard({ snapshot: unsafe }) });
    renderAt("/log");
    await screen.findByRole("heading", { level: 2, name: "Materials" });
    expect(screen.getByRole("heading", { level: 2, name: "Sync history" })).toBeInTheDocument();
    for (const link of document.querySelectorAll("a[href]")) {
      expect(link.getAttribute("href")).not.toMatch(/^javascript:/i);
    }
  });
});

describe("Settings stored in the app", () => {
  it("lets a build be set by hand and saves it to the API", async () => {
    const { calls } = installApi();
    renderAt("/roster/10000089");
    await screen.findByRole("heading", { level: 1, name: "Furina" });
    const panel = screen.getByRole("heading", { level: 2, name: "Build settings" }).closest("section")!;

    // Auto-pilot first: no manual fields, and nothing to save yet.
    expect(within(panel).getByText(/Auto-pilot is building this character at priority 1/)).toBeInTheDocument();
    expect(within(panel).queryByRole("spinbutton", { name: "Priority" })).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Save changes" })).toBeDisabled();

    fireEvent.click(within(panel).getByRole("switch", { name: /Set this build myself/ }));
    const priority = within(panel).getByRole("spinbutton", { name: "Priority" });
    expect(priority).toHaveValue(1);
    fireEvent.change(priority, { target: { value: "3" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          method: "PUT",
          url: "/api/settings/characters/10000089",
          body: expect.objectContaining({ manual_override: true, building: true, priority: 3 }),
        }),
      ),
    );
    expect(await within(panel).findByText(/Press Re-plan to see it/)).toBeInTheDocument();
    expect(within(panel).getByText("Saved in the app")).toBeInTheDocument();
  });

  it("offers the ascended-at-cap switch only at a cap level", async () => {
    installApi();
    renderAt("/roster/10000089");
    await screen.findByRole("heading", { level: 1, name: "Furina" });
    expect(screen.getByRole("switch", { name: /Already ascended at level 80/ })).toBeInTheDocument();
    cleanup();

    installApi();
    renderAt("/roster/10000031");
    await screen.findByRole("heading", { level: 1, name: "Fischl" });
    expect(screen.queryByRole("switch", { name: /Already ascended/ })).not.toBeInTheDocument();
  });

  it("rolls back and says so when a save fails", async () => {
    installApi({ settingsStatus: 500 });
    renderAt("/roster/10000089");
    await screen.findByRole("heading", { level: 1, name: "Furina" });
    const panel = screen.getByRole("heading", { level: 2, name: "Build settings" }).closest("section")!;
    fireEvent.click(within(panel).getByRole("switch", { name: /Set this build myself/ }));
    fireEvent.click(within(panel).getByRole("button", { name: "Save changes" }));
    expect(await within(panel).findByText(/Couldn't save/)).toBeInTheDocument();
    expect(within(panel).queryByText("Saved in the app")).not.toBeInTheDocument();
  });

  it("pins teams active or benched", async () => {
    const { calls } = installApi();
    renderAt("/teams");
    await screen.findByRole("heading", { level: 1, name: "Teams" });
    const group = screen.getByRole("group", { name: "How Furina Double Hydro National is chosen" });
    expect(within(group).getByRole("button", { name: "Auto" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(within(group).getByRole("button", { name: "Keep benched" }));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          method: "PUT",
          url: "/api/settings/teams/hypercarry-vaporize",
          body: { manual_override: true, active: false, satisfied: false },
        }),
      ),
    );
    expect(within(group).getByRole("button", { name: "Keep benched" })).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(within(group).getByRole("button", { name: "Satisfied" }));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          url: "/api/settings/teams/hypercarry-vaporize",
          body: { manual_override: true, active: false, satisfied: true },
        }),
      ),
    );

    fireEvent.change(screen.getByRole("combobox", { name: "How Imaginarium Mono Pyro is chosen" }), {
      target: { value: "active" },
    });
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({
          url: "/api/settings/teams/theater-mono-pyro",
          body: { manual_override: true, active: true, satisfied: false },
        }),
      ),
    );
    expect(screen.getAllByText(/Press Re-plan to see it/).length).toBeGreaterThan(0);
  });

  it("shows no settings controls on the read-only demo", async () => {
    const { calls } = installApi({ dashboard: dashboard({ mode: "demo", read_only: true, has_ingested: false }) });
    renderAt("/roster/10000089");
    await screen.findByRole("heading", { level: 1, name: "Furina" });
    expect(screen.getByText(/The demo is read-only/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save changes" })).not.toBeInTheDocument();
    expect(screen.getByRole("switch", { name: /Set this build myself/ })).toBeDisabled();
    cleanup();

    installApi({ dashboard: dashboard({ mode: "demo", read_only: true, has_ingested: false }) });
    renderAt("/teams");
    await screen.findByRole("heading", { level: 1, name: "Teams" });
    expect(screen.queryByRole("group", { name: /is chosen/ })).not.toBeInTheDocument();
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });
});

describe("Pickups and build materials", () => {
  const LILY = "item:101238";

  it("records a gathered specialty and shows when it respawns", async () => {
    const { calls } = installApi({ dashboard: dashboard({ snapshot: { ...DEMO, respawn_hours: 48 } }) });
    renderAt("/");
    const row = (await screen.findByText("Lakelight Lily")).closest("li")!;
    // The snapshot's own timer has run out, so nothing to wait for yet.
    expect(row).not.toHaveTextContent("Respawns");

    fireEvent.click(within(row).getByRole("button", { name: "Mark Lakelight Lily as done" }));
    await waitFor(() =>
      expect(calls).toContainEqual({
        method: "PUT",
        url: "/api/collections",
        body: { item_key: LILY, collected_at: expect.any(String) },
      }),
    );
    expect(calls).toContainEqual(
      expect.objectContaining({ url: "/api/ticks", body: expect.objectContaining({ key: `pickup:${LILY}` }) }),
    );
    expect(row).toHaveTextContent("Respawns");

    fireEvent.click(within(row).getByRole("button", { name: "Mark Lakelight Lily as not done" }));
    await waitFor(() =>
      expect(calls).toContainEqual({
        method: "PUT",
        url: "/api/collections",
        body: { item_key: LILY, collected_at: null },
      }),
    );
    expect(row).not.toHaveTextContent("Respawns");
  });

  it("only restarts timers for local specialties", async () => {
    const { calls } = installApi();
    renderAt("/");
    fireEvent.click(await screen.findByRole("button", { name: "Mark Energy Nectar as done" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/ticks" && c.method === "PUT")).toBe(true));
    expect(calls.some((c) => c.url === "/api/collections")).toBe(false);
  });

  it("works from material keys when the snapshot has no page IDs", async () => {
    const keyed: SnapshotV1 = {
      ...DEMO,
      materials: DEMO.materials.map((m) => ({ ...m, page_id: null })),
      resin_plan: {
        ...DEMO.resin_plan,
        overworld_tasks: DEMO.resin_plan.overworld_tasks.map((t) => ({ ...t, page_id: null })),
      },
    };
    const { calls } = installApi({ dashboard: dashboard({ snapshot: keyed }) });
    renderAt("/");
    fireEvent.click(await screen.findByRole("button", { name: "Mark Lakelight Lily as done" }));
    await waitFor(() =>
      expect(calls).toContainEqual(
        expect.objectContaining({ url: "/api/ticks", body: expect.objectContaining({ key: `pickup:${LILY}` }) }),
      ),
    );
    cleanup();

    installApi({ dashboard: dashboard({ snapshot: keyed }) });
    renderAt("/log");
    expect(await screen.findByRole("heading", { level: 2, name: "Materials" })).toBeInTheDocument();
  });

  it("lists what a build still needs on the character page", async () => {
    const withNeeds: SnapshotV1 = {
      ...DEMO,
      characters: DEMO.characters.map((c) =>
        c.hoyo_id === 10000089
          ? {
              ...c,
              needs: [
                { item_key: LILY, item_id: 101238, name: "Lakelight Lily", quantity: 46, material_short_by: 12 },
                { item_key: "name:mystery ore", item_id: null, name: "Mystery Ore", quantity: 3, material_short_by: 0 },
              ],
            }
          : c,
      ),
    };
    installApi({ dashboard: dashboard({ snapshot: withNeeds }) });
    renderAt("/roster/10000089");
    await screen.findByRole("heading", { level: 1, name: "Furina" });
    const panel = screen.getByRole("heading", { level: 2, name: "Materials for this build" }).closest("section")!;
    const items = within(panel).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("Lakelight Lily ×46 · short 12 overall");
    expect(items[1]).toHaveTextContent("Mystery Ore ×3");
    expect(items[1]).not.toHaveTextContent("short");
  });

  it("leaves the panel out when the snapshot has no needs", async () => {
    installApi();
    renderAt("/roster/10000031");
    await screen.findByRole("heading", { level: 1, name: "Fischl" });
    expect(screen.queryByRole("heading", { name: "Materials for this build" })).not.toBeInTheDocument();
  });
});

describe("Explore", () => {
  const EXPLORATION: NonNullable<SnapshotV1["exploration"]> = {
    as_of_utc: "2026-12-06T09:00:00+00:00",
    achievements: 812,
    waypoints: 410,
    domains: 60,
    chests: { common: 2100, exquisite: 1400, precious: 520, luxurious: 160, remarkable: 90, total: 4270 },
    oculi: [
      { kind: "anemoculus", count: 66 },
      { kind: "cryoculus", count: 180 },
      { kind: "lunoculus", count: 0 },
    ],
    regions: [
      {
        id: 902,
        parent_id: 0,
        name: "Fixture Old Coast",
        explored: 100,
        icon: "",
        offerings: [],
        areas: [],
      },
      {
        id: 901,
        parent_id: 0,
        name: "Fixture Northland",
        explored: 87.2,
        icon: "",
        offerings: [{ name: "Fixture Tree", level: 12 }],
        areas: [
          { name: "Fixture Tundra", explored: 100 },
          { name: "Fixture Valley", explored: 74.5 },
        ],
      },
    ],
    changes: {
      since_utc: "2026-12-05T09:00:00+00:00",
      chests_opened: 5,
      oculi: [{ kind: "cryoculus", gained: 1 }],
      achievements: 0,
      percents: [{ region: "Fixture Northland", area: "Fixture Valley", before: 70, after: 74.5 }],
    },
  };

  it("shows one region at a time with its areas, the rest in the rail, and what changed", async () => {
    installApi({ dashboard: dashboard({ snapshot: { ...DEMO, exploration: EXPLORATION } }) });
    renderAt("/explore");
    // With no guides, the stage opens on the first region with something left.
    expect(await screen.findByRole("heading", { level: 1, name: "Fixture Northland" })).toBeInTheDocument();
    expect(
      screen.getByText("87.2% explored. Fixture Valley needs the most, at 74.5%."),
    ).toBeInTheDocument();
    expect(screen.getByRole("meter", { name: "Fixture Valley explored" })).toHaveAttribute("aria-valuenow", "74.5");
    expect(screen.getByText("Fixture Tree")).toBeInTheDocument();
    const rail = screen.getByRole("navigation", { name: "Regions" });
    expect(within(rail).getByRole("button", { name: /Fixture Northland/ })).toHaveAttribute("aria-pressed", "true");
    // A region at 100% stays out of the rail until asked for.
    expect(within(rail).queryByRole("button", { name: /Fixture Old Coast/ })).not.toBeInTheDocument();
    expect(screen.getByText(/New since/)).toBeInTheDocument();
    expect(screen.getByText("5 chests opened")).toBeInTheDocument();
    expect(screen.getByText("1 Cryoculus")).toBeInTheDocument();
    expect(screen.getByText("Fixture Valley 70% → 74.5%")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Show the 1 at 100%"));
    fireEvent.click(within(rail).getByRole("button", { name: /Fixture Old Coast/ }));
    expect(screen.getByRole("heading", { level: 1, name: "Fixture Old Coast" })).toBeInTheDocument();
    expect(screen.getByText("Fully explored. Every area is at 100%.")).toBeInTheDocument();
    // The arrows step through the rail.
    fireEvent.click(screen.getByRole("button", { name: "Previous region" }));
    expect(screen.getByRole("heading", { level: 1, name: "Fixture Northland" })).toBeInTheDocument();
  });

  it("lists a parent's parts as its areas", async () => {
    const vale = { id: 10, parent_id: 0, name: "Fixture Vale", explored: 0, icon: "", offerings: [], areas: [] };
    const upper = { ...vale, id: 13, parent_id: 10, name: "Fixture Vale: Upper", explored: 19.6 };
    const south = { ...vale, id: 12, parent_id: 10, name: "Fixture Vale: South", explored: 100 };
    installApi({
      dashboard: dashboard({
        snapshot: { ...DEMO, exploration: { ...EXPLORATION, regions: [upper, south, vale] } },
      }),
    });
    renderAt("/explore");
    expect(await screen.findByRole("heading", { level: 1, name: "Fixture Vale" })).toBeInTheDocument();
    const rail = screen.getByRole("navigation", { name: "Regions" });
    expect(within(rail).queryByRole("button", { name: /Fixture Vale: Upper/ })).not.toBeInTheDocument();
    expect(screen.getByRole("meter", { name: "Fixture Vale: Upper explored" })).toHaveAttribute("aria-valuenow", "19.6");
    expect(screen.queryByRole("meter", { name: "Fixture Vale explored" })).not.toBeInTheDocument();
    expect(screen.getByText("1 of 2")).toBeInTheDocument();
  });

  it("lists collected oculi and chests, leaving out kinds at zero", async () => {
    installApi({ dashboard: dashboard({ snapshot: { ...DEMO, exploration: EXPLORATION } }) });
    renderAt("/explore");
    const collected = await screen.findByRole("region", { name: "Collected" });
    expect(within(collected).getByText("Cryoculi")).toBeInTheDocument();
    expect(within(collected).queryByText("Lunoculi")).not.toBeInTheDocument();
    expect(within(collected).getByText("4,270")).toBeInTheDocument();
  });

  it("puts regions nobody has started after the rest and hides offerings at level 0", async () => {
    const untouched = { id: 903, parent_id: 0, name: "Fixture Hollow", explored: 0, icon: "", areas: [] };
    installApi({
      dashboard: dashboard({
        snapshot: {
          ...DEMO,
          exploration: {
            ...EXPLORATION,
            regions: [
              ...EXPLORATION.regions,
              { ...untouched, offerings: [{ name: "Fixture Shrine", level: 0 }] },
              { ...untouched, id: 904, name: "Fixture Sea", offerings: [] },
            ],
          },
        },
      }),
    });
    renderAt("/explore");
    const rail = await screen.findByRole("navigation", { name: "Regions" });
    const order = Array.from(rail.querySelectorAll("li")).map((li) => li.getAttribute("data-region"));
    expect(order).toEqual(["901", "903", "904"]);
    fireEvent.click(within(rail).getByRole("button", { name: /Fixture Hollow/ }));
    expect(screen.getByText("Not started yet. Nothing here is explored.")).toBeInTheDocument();
    expect(screen.queryByText(/Fixture Shrine/)).not.toBeInTheDocument();
  });

  it("says the first run has nothing to compare against", async () => {
    installApi({ dashboard: dashboard({ snapshot: { ...DEMO, exploration: { ...EXPLORATION, changes: null } } }) });
    renderAt("/explore");
    expect(await screen.findByText(/first run with exploration/)).toBeInTheDocument();
  });

  const GUIDES: GuidesStateResponse = {
    playlists: [
      {
        playlist_id: "PLfixture001",
        title: "Genshin Impact - Fixture Land 7.2",
        region: "Fixture Land",
        version: "7.2",
        tracked: true,
        complete: false,
        video_count: 29,
        first_seen: "2026-12-01T00:00:00Z",
        last_scanned: "2026-12-06T00:00:00Z",
      },
    ],
    videos: [
      {
        video_id: "aaaaaaaaaa1",
        playlist_id: "PLfixture001",
        position: 0,
        title: "All 90 Fixtureculus Locations in Fixture Land 7.2 | In Depth Follow Along Guide",
        duration_s: 2700,
        description: null,
        chapters: [
          { title: "Maps Preview", start_s: 0 },
          { title: "1 to 20", start_s: 89 },
          { title: "21 to 42", start_s: 911 },
        ],
        last_seen: "2026-12-06T00:00:00Z",
      },
      {
        video_id: "aaaaaaaaaa2",
        playlist_id: "PLfixture001",
        position: 1,
        title: "Curious Fixtures | World Quests & Puzzles【Genshin Impact】",
        duration_s: 240,
        description: null,
        chapters: [],
        last_seen: "2026-12-06T00:00:00Z",
      },
    ],
    watch: [
      { video_id: "aaaaaaaaaa1", watched_pct: null, furthest_s: 1200, updated_at: "2026-12-06T00:00:00Z" },
      { video_id: "aaaaaaaaaa2", watched_pct: 100, furthest_s: null, updated_at: "2026-12-06T00:00:00Z" },
    ],
    progress: [],
    read_only: false,
  };

  it("lists a playlist's videos with timed YouTube links and watched hints", async () => {
    installApi({ guides: GUIDES });
    renderAt("/explore");
    expect(await screen.findByRole("heading", { level: 3, name: "Fixture Land 7.2" })).toBeInTheDocument();
    expect(screen.getByText(/Only 2 of 29 videos are in so far/)).toBeInTheDocument();
    expect(screen.getByText("0 of 2 done")).toBeInTheDocument();

    const resume = screen.getByRole("link", { name: /^Resume All 90 Fixtureculus/ });
    expect(resume).toHaveAttribute("href", "https://www.youtube.com/watch?v=aaaaaaaaaa1&list=PLfixture001&t=1200s");
    const range = screen.getByRole("link", { name: "Open 21 to 42 at 15:11" });
    expect(range).toHaveAttribute("href", "https://www.youtube.com/watch?v=aaaaaaaaaa1&list=PLfixture001&t=911s");
    // "Maps Preview" isn't a range, so it gets no row.
    expect(screen.queryByText("Maps Preview")).not.toBeInTheDocument();

    const quest = screen.getByRole("link", { name: "Open Curious Fixtures on YouTube" });
    expect(quest).toHaveAttribute("href", "https://www.youtube.com/watch?v=aaaaaaaaaa2&list=PLfixture001");
    // Watched on YouTube is a hint, not done.
    expect(screen.getAllByText("Watched").length).toBeGreaterThanOrEqual(2);
  });

  it("ticks a video and a chapter, and saves them", async () => {
    const { calls } = installApi({ guides: GUIDES });
    renderAt("/explore");
    await screen.findByRole("heading", { level: 3, name: "Fixture Land 7.2" });
    const [video] = screen.getAllByRole("checkbox", { name: /^Done:/ });
    fireEvent.click(video);
    fireEvent.click(screen.getByRole("checkbox", { name: "1 to 20" }));
    await waitFor(() => expect(screen.getByText("1 of 2 done")).toBeInTheDocument());
    const puts = calls.filter((c) => c.method === "PUT" && c.url.startsWith("/api/guides/progress/"));
    expect(puts.map((c) => c.body)).toEqual([
      { status: "done", chapter: 0 },
      { status: "done", chapter: 2 },
    ]);
  });

  it("rolls a tick back when it can't be saved", async () => {
    installApi({ guides: GUIDES, guidesStatus: 500 });
    renderAt("/explore");
    await screen.findByRole("heading", { level: 3, name: "Fixture Land 7.2" });
    const [video] = screen.getAllByRole("checkbox", { name: /^Done:/ });
    fireEvent.click(video);
    expect(await screen.findByText("That change wasn't saved. Try again.")).toBeInTheDocument();
    expect(video).not.toBeChecked();
  });

  it("groups matched videos by series, lists the unplaced ones and leaves Archon quests off", async () => {
    const extra = (video_id: string, position: number, title: string) => ({
      ...GUIDES.videos[1],
      video_id,
      position,
      title,
    });
    const state: GuidesStateResponse = {
      ...GUIDES,
      playlists: [{ ...GUIDES.playlists[0], complete: true, video_count: 5 }],
      videos: [
        GUIDES.videos[0],
        extra("aaaaaaaaaa3", 1, "Act One - Fixture Saga | World Quests & Puzzles"),
        extra("aaaaaaaaaa4", 2, "Act Two - Fixture Saga | World Quests & Puzzles"),
        extra("aaaaaaaaaa5", 3, "A Fixture Archon Quest"),
        extra("aaaaaaaaaa6", 4, "Edge of Fixtures | Challenge"),
      ],
      watch: [],
    };
    const base = {
      kind: "world_quest" as const,
      series: "Fixture Saga",
      quests: [{ chapter_id: 10001, story_id: 77001 }],
      achievement_ids: [],
      sub_areas: [],
      oculus: null,
      prereq_video_ids: [],
      dropped_reason: null,
      matched_by: "plain" as const,
    };
    const guides = {
      generated_at: "2026-12-10T05:17:00Z",
      amber_version: "0123456789ab",
      videos: [
        { ...base, video_id: "aaaaaaaaaa1", kind: "oculus_route" as const, series: null, quests: [], oculus: { element: "cryoculus" as const, count: 90 } },
        { ...base, video_id: "aaaaaaaaaa3" },
        { ...base, video_id: "aaaaaaaaaa4", quests: [{ chapter_id: 10001, story_id: 77002 }] },
        { ...base, video_id: "aaaaaaaaaa5", series: null, dropped_reason: "archon" as const },
        { ...base, video_id: "aaaaaaaaaa6", kind: "other" as const, series: null, quests: [], matched_by: "none" as const },
      ],
    };
    installApi({ guides: state, dashboard: dashboard({ snapshot: { ...DEMO, guides } }) });
    renderAt("/explore");
    expect(await screen.findByRole("heading", { level: 5, name: "Fixture Saga" })).toBeInTheDocument();
    // Kinds head their own groups instead of a badge on every row.
    expect(screen.getByRole("heading", { level: 4, name: "Quests" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 4, name: "Oculus routes" })).toBeInTheDocument();
    const series = screen.getByRole("heading", { level: 5, name: "Fixture Saga" }).closest("li");
    expect(series).not.toBeNull();
    expect(within(series as HTMLElement).getAllByRole("checkbox", { name: /^Done: Act/ })).toHaveLength(2);

    const unsorted = screen.getByRole("region", { name: /^Unsorted in/ });
    expect(within(unsorted).getByRole("checkbox", { name: /^Done: Edge of Fixtures/ })).toBeInTheDocument();
    expect(screen.queryByText(/A Fixture Archon Quest/)).not.toBeInTheDocument();
    expect(screen.getByText(/0 of 4 done · 1 Archon quest left off/)).toBeInTheDocument();
    expect(screen.queryByText(/videos are in so far/)).not.toBeInTheDocument();
  });

  it("shows what the account proves done, offers Done? for watched videos, and lists what's next", async () => {
    const base = {
      kind: "world_quest" as const,
      series: null,
      quests: [],
      achievement_ids: [],
      sub_areas: [],
      prereq_video_ids: [],
      dropped_reason: null,
      matched_by: "plain" as const,
    };
    const guides = {
      generated_at: "2026-12-10T05:17:00Z",
      amber_version: "0123456789ab",
      videos: [
        {
          ...base,
          video_id: "aaaaaaaaaa1",
          kind: "oculus_route" as const,
          oculus: { element: "cryoculus" as const, count: 90 },
          auto_done: "90 of 90 Cryoculi collected",
        },
        { ...base, video_id: "aaaaaaaaaa2", oculus: null, auto_done: null },
      ],
      oculi: [{ element: "cryoculus" as const, collected: 90, tracked_total: 90, routes: 1 }],
      playlist_areas: {},
      unmatched_areas: [],
    };
    const { calls } = installApi({ guides: GUIDES, dashboard: dashboard({ snapshot: { ...DEMO, guides } }) });
    renderAt("/explore");
    // What's already done is tucked away until asked for.
    fireEvent.click(await screen.findByLabelText("Show the 1 done"));
    expect(await screen.findByText("Done: 90 of 90 Cryoculi collected")).toBeInTheDocument();
    expect(screen.getByRole("meter", { name: "Cryoculi from tracked routes" })).toHaveAttribute("aria-valuenow", "100");
    expect(screen.getByText("90 of 90")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 done")).toBeInTheDocument();

    const next = screen.getByRole("region", { name: "Next up" });
    expect(within(next).getByText(/Curious Fixtures/)).toBeInTheDocument();
    expect(within(next).queryByText(/Fixtureculus/)).not.toBeInTheDocument();

    // The quest was watched on YouTube: one tap confirms it.
    const [confirm] = screen.getAllByRole("button", { name: "Mark Curious Fixtures done" });
    fireEvent.click(confirm);
    await waitFor(() => expect(screen.getByText("2 of 2 done")).toBeInTheDocument());
    // Unticking the route the account proves done records "not done".
    fireEvent.click(screen.getByRole("checkbox", { name: /^Done: All 90 Fixtureculus/ }));
    await waitFor(() => expect(screen.getByText("1 of 2 done")).toBeInTheDocument());
    const puts = calls.filter((c) => c.method === "PUT" && c.url.startsWith("/api/guides/progress/"));
    expect(puts.map((c) => [c.url, c.body])).toEqual([
      ["/api/guides/progress/aaaaaaaaaa2", { status: "done", chapter: 0 }],
      ["/api/guides/progress/aaaaaaaaaa1", { status: "not_done", chapter: 0 }],
    ]);
  });

  it("leads with Next up and the region it covers, and folds away playlists that aren't next", async () => {
    const older: GuidesStateResponse = {
      ...GUIDES,
      playlists: [
        { ...GUIDES.playlists[0], region: "Fixture Northland", complete: true, video_count: 2 },
        {
          ...GUIDES.playlists[0],
          playlist_id: "PLfixture002",
          title: "Genshin Impact - Fixture Northland 7.3",
          region: "Fixture Northland",
          version: "7.3",
          complete: true,
          video_count: 1,
        },
      ],
      videos: [
        { ...GUIDES.videos[0], title: "All 90 Fixtureculus Locations in Fixture Northland 7.2 | In Depth Follow Along Guide" },
        GUIDES.videos[1],
        { ...GUIDES.videos[1], video_id: "bbbbbbbbbb1", playlist_id: "PLfixture002", position: 0, title: "Later Fixtures | World Quests & Puzzles" },
      ],
    };
    installApi({ guides: older, dashboard: dashboard({ snapshot: { ...DEMO, exploration: EXPLORATION } }) });
    renderAt("/explore");
    const next = await screen.findByRole("region", { name: "Next up" });
    expect(screen.getByText("0 of 3")).toBeInTheDocument();
    // The region and version are already on screen, so the title drops them.
    expect(within(next).getByText("All 90 Fixtureculus Locations")).toBeInTheDocument();
    expect(within(next).getByRole("link", { name: /^Next up: All 90 Fixtureculus.*, open at 20:00$/ })).toHaveAttribute(
      "href",
      "https://www.youtube.com/watch?v=aaaaaaaaaa1&list=PLfixture001&t=1200s",
    );
    // The stage is the region Next up is in, and its guides list under it by version.
    expect(screen.getByRole("heading", { level: 1, name: "Fixture Northland" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Fixture Northland guides" })).toBeInTheDocument();

    // The newer version waits, folded, until the older one is done.
    const later = screen.getByRole("heading", { level: 3, name: "Version 7.3" }).closest("article");
    expect(later).not.toBeNull();
    expect(within(later as HTMLElement).queryByText("Later Fixtures")).not.toBeInTheDocument();
    fireEvent.click(within(later as HTMLElement).getByRole("button", { name: "Show list" }));
    expect(within(later as HTMLElement).getByText("Later Fixtures")).toBeInTheDocument();
  });

  it("puts the next guide on Today", async () => {
    installApi({ guides: GUIDES });
    renderAt("/");
    const link = await screen.findByRole("link", { name: /^All 90 Fixtureculus/ });
    expect(link).toHaveAttribute("href", "/explore");
    expect(link.closest("p")).toHaveTextContent(/^Next exploration: All 90 Fixtureculus .*, 25 min$/);
  });

  it("says how to bring playlists in when there are none", async () => {
    installApi();
    renderAt("/explore");
    expect(await screen.findByText(/No playlists yet/)).toBeInTheDocument();
  });

  it("explains where the numbers come from when a snapshot has none", async () => {
    installApi();
    renderAt("/explore");
    expect(await screen.findByText(/No exploration numbers yet/)).toBeInTheDocument();
  });
});

describe("Failure states", () => {
  it("explains an API error and retries on request", async () => {
    const { fetchMock } = installApi({ dashboardStatus: 503 });
    renderAt("/");
    expect(await screen.findByRole("alert")).toHaveTextContent("Database is asleep.");
    const before = fetchMock.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(before));
  });

  it("says the sign-in expired when Access redirects, and stops calling the API", async () => {
    const { fetchMock } = installApi();
    const redirect = new Response(null, { status: 200 });
    Object.defineProperties(redirect, {
      type: { value: "opaqueredirect" },
      status: { value: 0 },
      ok: { value: false },
    });
    fetchMock.mockImplementationOnce(async () => redirect);
    renderAt("/");
    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent("Your sign-in expired");
    expect(within(banner).getByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText("The planner API didn't answer")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls[0]?.[1]?.redirect).toBe("manual");
    const before = fetchMock.mock.calls.length;
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchMock.mock.calls.length).toBe(before);
  });

  it("says the sign-in expired when the Worker refuses the Access token", async () => {
    const { fetchMock } = installApi();
    fetchMock.mockImplementationOnce(
      async () =>
        new Response(JSON.stringify({ error: "Forbidden" }), {
          status: 403,
          headers: { "Content-Type": "application/json", "X-Leyline-Access": "denied" },
        }),
    );
    renderAt("/");
    expect(await screen.findByRole("alert")).toHaveTextContent("Your sign-in expired");
  });

  it("keeps an ordinary 403 an ordinary error", async () => {
    installApi({ dashboardStatus: 403 });
    renderAt("/");
    expect(await screen.findByRole("alert")).toHaveTextContent("Database is asleep.");
    expect(screen.queryByText(/sign-in expired/)).not.toBeInTheDocument();
  });

  it("shows a way home for unknown routes", async () => {
    installApi();
    renderAt("/nowhere");
    expect(await screen.findByRole("heading", { level: 1, name: "Nothing lives at this address" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to Today" })).toHaveAttribute("href", "/");
  });
});

describe("plan bar", () => {
  function planStatus(overrides: Partial<PlanStatusResponse> = {}): PlanStatusResponse {
    const hour = 3600_000;
    return {
      read_only: false,
      last_run: null,
      queued: null,
      account_collected_at: new Date(Date.now() - 3 * hour).toISOString(),
      account_cookies_expired: false,
      refresh_requested_at: null,
      settings_changed_at: null,
      plan_ingested_at: new Date(Date.now() - 2 * hour).toISOString(),
      ...overrides,
    };
  }

  it("lights up Re-plan after a setting changed and queues a run when pressed", async () => {
    const api: FakeApi = { planStatus: planStatus({ settings_changed_at: new Date().toISOString() }) };
    const { calls } = installApi(api);
    renderAt("/");
    const bar = await screen.findByRole("region", { name: "Plan" });
    expect(within(bar).getByText(/Account data from 3h/)).toBeInTheDocument();
    const replan = within(bar).getByRole("button", { name: "Re-plan with your changes" });
    expect(replan).toHaveClass("button-gold");
    fireEvent.click(replan);
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url === "/api/plan/runs")).toBe(true));
    expect(await within(bar).findByRole("button", { name: "Planning…" })).toBeDisabled();
    expect(within(bar).getByText("Making a new plan…")).toBeInTheDocument();
  });

  it("keeps Re-plan plain when nothing changed since the plan", async () => {
    installApi({ planStatus: planStatus({ settings_changed_at: new Date(Date.now() - 5 * 3600_000).toISOString() }) });
    renderAt("/");
    const bar = await screen.findByRole("region", { name: "Plan" });
    expect(within(bar).getByRole("button", { name: "Re-plan" })).not.toHaveClass("button-gold");
  });

  it("asks the PC for a refresh and says it's waiting", async () => {
    const api: FakeApi = { planStatus: planStatus() };
    const { calls } = installApi(api);
    renderAt("/");
    const bar = await screen.findByRole("region", { name: "Plan" });
    fireEvent.click(within(bar).getByRole("button", { name: "Refresh from HoYoLAB" }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === "POST" && c.url === "/api/account-data/refresh")).toBe(true),
    );
    expect(await within(bar).findByText("Waiting for your PC to read HoYoLAB…")).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "Refresh asked" })).toBeDisabled();
  });

  it("warns when the PC's cookies were refused", async () => {
    installApi({ planStatus: planStatus({ account_cookies_expired: true }) });
    renderAt("/");
    const bar = await screen.findByRole("region", { name: "Plan" });
    expect(bar).toHaveClass("is-warn");
    expect(within(bar).getByText(/HoYoLAB refused the cookies/)).toBeInTheDocument();
  });

  it("isn't shown on the demo", async () => {
    const { calls } = installApi({
      dashboard: dashboard({ mode: "demo", read_only: true, has_ingested: false }),
      planStatus: planStatus({ read_only: true }),
    });
    renderAt("/");
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("region", { name: "Plan" })).toBeNull();
    expect(calls.some((c) => c.url === "/api/plan/runs")).toBe(false);
  });
});
