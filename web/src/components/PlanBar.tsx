import { useCallback, useEffect, useRef, useState } from "react";
import { usePlanner, useNow } from "../app/PlannerData.tsx";
import {
  fetchPlanStatus,
  planBarState,
  planBusy,
  requestRefresh,
  requestReplan,
} from "../lib/plan.ts";
import type { PlanStatusResponse } from "../types/snapshot.ts";

const SLOW_POLL_MS = 60_000;
const FAST_POLL_MS = 10_000;

/**
 * Re-plan and Refresh from HoYoLAB, with one line on how fresh the account data is.
 * Re-plan lights up when a setting changed since the plan on screen; nothing
 * re-plans by itself. When a new plan lands, the page loads it.
 */
export function PlanBar() {
  const { isDemo, refresh } = usePlanner();
  const [status, setStatus] = useState<PlanStatusResponse | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const now = useNow(15_000);
  // The newest finished run seen so far; a newer one means a new plan to load.
  const seen = useRef<string | null | undefined>(undefined);

  const load = useCallback(async () => {
    const next = await fetchPlanStatus();
    if (!next) return;
    const finished = next.last_run?.status === "done" ? next.last_run.finished_at : null;
    if (seen.current !== undefined && finished && finished !== seen.current) {
      void refresh();
    }
    seen.current = finished ?? seen.current ?? null;
    setStatus(next);
  }, [refresh]);

  const fast = status !== null && (planBusy(status) || status.refresh_requested_at !== null);
  useEffect(() => {
    if (isDemo) return;
    void load();
    const id = window.setInterval(() => void load(), fast ? FAST_POLL_MS : SLOW_POLL_MS);
    return () => window.clearInterval(id);
  }, [isDemo, fast, load]);

  if (isDemo || !status || status.read_only) return null;
  const state = planBarState(status, now);

  async function ask(request: () => Promise<boolean>, failure: string) {
    const ok = await request();
    setNote(ok ? null : failure);
    await load();
  }

  return (
    <section className={`plan-bar${state.warn ? " is-warn" : ""}`} aria-label="Plan">
      <p className="plan-bar-line" role="status">
        {note ?? state.line}
      </p>
      <div className="plan-bar-actions">
        <button
          type="button"
          className={`button${state.replanLit ? " button-gold" : ""}`}
          disabled={state.replanDisabled}
          onClick={() => void ask(requestReplan, "Couldn't ask for a new plan. Try again.")}
        >
          {state.replanLabel}
        </button>
        <button
          type="button"
          className="button button-quiet"
          disabled={state.refreshDisabled}
          onClick={() => void ask(requestRefresh, "Couldn't ask your PC to refresh. Try again.")}
        >
          {state.refreshLabel}
        </button>
      </div>
    </section>
  );
}
