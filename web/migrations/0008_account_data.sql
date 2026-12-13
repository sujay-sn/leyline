-- Collections from `gplanner collect` on the PC: the account data that takes the
-- HoYoLAB cookies (roster, notes, exploration, inventory). The JSON lives in R2;
-- this row says when it was collected and what it holds, so the planner and the
-- app can tell how old the account data is.

CREATE TABLE IF NOT EXISTS account_data (
    id TEXT PRIMARY KEY,
    collected_at TEXT NOT NULL,
    server_day TEXT NOT NULL,
    r2_key TEXT NOT NULL,
    characters_count INTEGER,
    has_inventory INTEGER NOT NULL DEFAULT 0,
    failures_count INTEGER NOT NULL DEFAULT 0,
    cookies_expired INTEGER NOT NULL DEFAULT 0,
    received_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_account_data_collected_at ON account_data (collected_at DESC);
