import { afterEach, describe, expect, it } from "vitest";
import demoSnapshot from "../src/data/demo-snapshot.json";
import {
  readLocalTicks,
  resinSpendsSinceReading,
  UNKNOWN_TICK_TIME,
  withTick,
} from "../src/lib/ticks.ts";
import type { SnapshotV1 } from "../src/types/snapshot.ts";

const DEMO = demoSnapshot as SnapshotV1;
const [STEP] = DEMO.resin_plan.steps.filter((s) => s.total_resin > 0);
const RUN = `run:${STEP.key}`;

function readAt(at: string | null | undefined): SnapshotV1 {
  return { ...DEMO, notes: DEMO.notes ? { ...DEMO.notes, read_at_utc: at } : null };
}

afterEach(() => window.localStorage.clear());

describe("ticks and the resin counter", () => {
  it("counts only runs ticked after the resin was read", () => {
    const snapshot = readAt("2026-12-06T10:00:00.000Z");
    expect(resinSpendsSinceReading(snapshot, { [RUN]: "2026-12-06T09:00:00.000Z" })).toEqual([]);
    expect(resinSpendsSinceReading(snapshot, { [RUN]: "2026-12-06T11:00:00.000Z" })).toEqual([
      { atMs: Date.parse("2026-12-06T11:00:00.000Z"), resin: STEP.total_resin },
    ]);
    // Pickups cost no resin.
    expect(resinSpendsSinceReading(snapshot, { "pickup:item:1": "2026-12-06T11:00:00.000Z" })).toEqual([]);
  });

  it("falls back to the plan's time when the snapshot predates read times", () => {
    const snapshot = readAt(undefined);
    const before = new Date(Date.parse(DEMO.generated_at) - 60_000).toISOString();
    const after = new Date(Date.parse(DEMO.generated_at) + 60_000).toISOString();
    expect(resinSpendsSinceReading(snapshot, { [RUN]: before })).toEqual([]);
    expect(resinSpendsSinceReading(snapshot, { [RUN]: after })).toHaveLength(1);
  });

  it("keeps the first tick time and reads ticks saved before times were kept", () => {
    const first = withTick({}, RUN, true, "2026-12-06T11:00:00.000Z");
    expect(withTick(first, RUN, true, "2026-12-06T12:00:00.000Z")[RUN]).toBe("2026-12-06T11:00:00.000Z");
    expect(withTick(first, RUN, false)).toEqual({});

    window.localStorage.setItem("gplanner-ticks:2026-12-06", JSON.stringify({ [RUN]: true, bad: 3 }));
    // An old tick has no time, so it never comes off the counter.
    expect(readLocalTicks("2026-12-06")).toEqual({ [RUN]: UNKNOWN_TICK_TIME });
  });
});
