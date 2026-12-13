-- The planner's queue. A run is asked for by the Re-plan button, a new
-- collection, new meta or guides, or the cron after the daily reset. The planner
-- on the VM claims the oldest queued run with a lease, so a planner that dies
-- mid-run doesn't hold it forever.

CREATE TABLE IF NOT EXISTS plan_runs (
    id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    claimed_at TEXT,
    lease_until TEXT,
    finished_at TEXT,
    message TEXT
);

CREATE INDEX IF NOT EXISTS idx_plan_runs_status ON plan_runs (status, requested_at);

-- Refresh from HoYoLAB: the app asks, the collector on the PC sees it on its next
-- check and collects. A collection made after the request answers it.
CREATE TABLE IF NOT EXISTS refresh_requests (
    id TEXT PRIMARY KEY,
    requested_at TEXT NOT NULL,
    done_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_refresh_requests_pending ON refresh_requests (done_at, requested_at);
