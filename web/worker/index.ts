import { type Context, Hono } from "hono";
import type {
  AccountDataResponse,
  DashboardMode,
  DashboardResponse,
  GuidesFileV1,
  GuidesStateResponse,
  GuidesUploadResponse,
  GuideSyncResponse,
  HealthResponse,
  IngestResponse,
  LatestSnapshotResponse,
  MetaDataV1,
  MetaIngestResponse,
  MetaResponse,
  PlanLockResponse,
  PlanRun,
  PlanStatusResponse,
  SettingsImportResponse,
  SettingsResponse,
  SnapshotV1,
  TicksResponse,
  UserSettings,
} from "../src/types/snapshot.ts";
import {
  optionalMetaReadAuth,
  requireBearerAuth,
  requireGuidesSyncAuth,
  requireMetaUploadAuth,
  type WorkerEnv,
} from "./auth.ts";
import {
  EMPTY_GUIDES,
  MAX_GUIDE_PROGRESS_BYTES,
  MAX_GUIDE_SYNC_BYTES,
  parseSince,
  playlistId,
  readGuides,
  readMatchVideos,
  validateGuideProgress,
  validateGuideSync,
  validatePlaylistTracking,
  writeGuideProgress,
  writePlaylistSync,
  writePlaylistTracking,
  writeVideoSync,
} from "./guides.ts";
import {
  getHealthDbState,
  getLatestSnapshotRow,
  insertSyncLog,
  listSyncLogs,
  persistSnapshotToD1,
  type SnapshotRow,
} from "./db.ts";
import { requireAccess } from "./access.ts";
import {
  ACCOUNT_DATA_LATEST_KEY,
  buildAccountDataR2Key,
  insertAccountData,
  MAX_ACCOUNT_DATA_BYTES,
  validateAccountData,
} from "./account.ts";
import {
  CalculatorUpstreamError,
  callCalculator,
  MAX_CALCULATOR_BODY_BYTES,
  validateAvatarSkillsQuery,
  validateBatchComputeRequest,
  validateComputeRequest,
} from "./calculator.ts";
import { fetchRelayedSource, RELAYED_SOURCES, SourceUpstreamError } from "./sources.ts";
import { DEMO_SNAPSHOT, isDemoHostname } from "./demo.ts";
import {
  answerRefresh,
  claimPlanRun,
  DEMO_PLAN_STATUS,
  finishPlanRun,
  pendingRefresh,
  queuePlanRun,
  readPlanStatus,
  requestRefresh,
  validateFinish,
} from "./plan.ts";
import {
  buildGuidesR2Key,
  buildSnapshotR2Key,
  getJsonObject,
  GUIDES_LATEST_KEY,
  META_LATEST_KEY,
  putJsonObject,
  SNAPSHOT_LATEST_KEY,
} from "./r2.ts";
import {
  EMPTY_SETTINGS,
  importSettings,
  MAX_SETTINGS_BODY_BYTES,
  MAX_SETTINGS_IMPORT_BYTES,
  parseHoyoId,
  readSettings,
  validateCharacterSettingsInput,
  validateCollectionUpdate,
  validateResinModeInput,
  validateSettingsImport,
  validateTeamKey,
  validateTeamSettingsInput,
  writeCharacterSettings,
  writeCollection,
  writeResinMode,
  writeTeamSettings,
} from "./settings.ts";
import {
  isValidServerDay,
  listTickTimes,
  MAX_TICK_BODY_BYTES,
  validateTickUpdate,
  writeTick,
} from "./ticks.ts";
import {
  HttpValidationError,
  readBoundedJsonBody,
  validateGuidesFileV1,
  validateMetaV1,
  validateSnapshotV1,
} from "./validate.ts";

function logJson(
  level: "info" | "error",
  event: string,
  fields: Record<string, unknown>,
): void {
  const payload = JSON.stringify({
    level,
    event,
    ts: new Date().toISOString(),
    ...fields,
  });
  if (level === "error") {
    console.error(payload);
  } else {
    console.log(payload);
  }
}

/**
 * The public showcase runs on a `demo.` hostname, a hostname listed in DEMO_HOSTS,
 * or anywhere with DEMO_ONLY=1: it only ever serves the bundled, scrubbed demo
 * snapshot and refuses every write, so it can never expose or change live data.
 */
function isDemoHost(c: Context<{ Bindings: WorkerEnv }>): boolean {
  if (c.env.DEMO_ONLY?.trim() === "1") return true;
  try {
    return isDemoHostname(new URL(c.req.url).hostname, c.env);
  } catch {
    return false;
  }
}

function parseMode(raw: string | undefined): DashboardMode | null {
  if (raw === undefined || raw === "") {
    return "auto";
  }
  if (raw === "auto" || raw === "demo" || raw === "live") {
    return raw;
  }
  return null;
}

async function resolveSnapshotFromRow(
  row: SnapshotRow,
  bucket: R2Bucket,
  preferR2First: boolean,
): Promise<SnapshotV1 | null> {
  if (preferR2First) {
    const fromR2 = await getJsonObject<SnapshotV1>(bucket, row.r2_key);
    if (fromR2 !== null) {
      return fromR2;
    }
    if (row.payload_json !== null) {
      return JSON.parse(row.payload_json) as SnapshotV1;
    }
    return null;
  }

  if (row.payload_json !== null) {
    return JSON.parse(row.payload_json) as SnapshotV1;
  }
  return getJsonObject<SnapshotV1>(bucket, row.r2_key);
}

const app = new Hono<{ Bindings: WorkerEnv }>();

app.onError((err, c) => {
  if (err instanceof HttpValidationError) {
    return c.json({ error: err.message }, err.status);
  }
  const message = err instanceof Error ? err.message : "Unknown error";
  logJson("error", "unhandled_error", {
    path: c.req.path,
    method: c.req.method,
    error: message,
  });
  return c.json({ error: "Internal server error" }, 500);
});

app.use("/api/*", async (c, next) => {
  const method = c.req.method.toUpperCase();
  if (isDemoHost(c) && method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    return c.json({ error: "The demo is read-only" }, 403);
  }
  await next();
});

// Every other host needs a valid Access JWT, and machines only reach their own routes.
app.use("/api/*", requireAccess);

app.get("/api/health", async (c) => {
  if (isDemoHost(c)) {
    // The demo never reads D1 or R2, so it reports the bundled snapshot instead of
    // the live account's last ingest.
    const body: HealthResponse = {
      ok: true,
      service: "leyline",
      d1: "ok",
      r2: "ok",
      has_ingested: false,
      latest_server_day: DEMO_SNAPSHOT.server_day,
      latest_ingested_at: null,
    };
    return c.json(body, 200);
  }

  let d1Status: "ok" | "error" = "ok";
  let r2Status: "ok" | "error" = "ok";
  let dbState = {
    has_ingested: false,
    latest_server_day: null as string | null,
    latest_ingested_at: null as string | null,
  };

  try {
    dbState = await getHealthDbState(c.env.DB);
  } catch (err) {
    d1Status = "error";
    logJson("error", "health_d1_error", {
      error: err instanceof Error ? err.message : "D1 check failed",
    });
  }

  try {
    await c.env.BUCKET.head(SNAPSHOT_LATEST_KEY);
  } catch (err) {
    r2Status = "error";
    logJson("error", "health_r2_error", {
      error: err instanceof Error ? err.message : "R2 check failed",
    });
  }

  const ok = d1Status === "ok" && r2Status === "ok";
  const body: HealthResponse = {
    ok,
    service: "leyline",
    d1: d1Status,
    r2: r2Status,
    has_ingested: dbState.has_ingested,
    latest_server_day: dbState.latest_server_day,
    latest_ingested_at: dbState.latest_ingested_at,
  };
  return c.json(body, ok ? 200 : 503);
});

app.post("/api/ingest", requireBearerAuth, async (c) => {
  const rawBody = await readBoundedJsonBody(c.req.raw);
  const snapshot = validateSnapshotV1(rawBody);

  const snapshotId = crypto.randomUUID();
  const ingestedAt = new Date().toISOString();
  const r2Key = buildSnapshotR2Key(snapshot.server_day, snapshotId);
  const minified = JSON.stringify(snapshot);

  try {
    await putJsonObject(c.env.BUCKET, r2Key, minified);
    const counts = await persistSnapshotToD1(c.env.DB, {
      snapshotId,
      snapshot,
      minifiedJson: minified,
      r2Key,
      ingestedAt,
    });
    await putJsonObject(c.env.BUCKET, SNAPSHOT_LATEST_KEY, minified);

    logJson("info", "snapshot_ingested", {
      snapshot_id: snapshotId,
      server_day: snapshot.server_day,
      r2_key: r2Key,
      characters: counts.charactersCount,
      teams: counts.teamsCount,
      materials: counts.materialsCount,
      warnings: counts.warningsCount,
    });

    const body: IngestResponse = {
      ok: true,
      snapshot_id: snapshotId,
      server_day: snapshot.server_day,
      schema_version: 1,
      r2_key: r2Key,
      counts: {
        characters: counts.charactersCount,
        teams: counts.teamsCount,
        materials: counts.materialsCount,
        warnings: counts.warningsCount,
      },
      ingested_at: ingestedAt,
    };
    return c.json(body, 201);
  } catch (err) {
    const errMsg = err instanceof Error ? err.message : "Storage failure";
    logJson("error", "snapshot_ingest_failed", {
      snapshot_id: snapshotId,
      server_day: snapshot.server_day,
      r2_key: r2Key,
      error: errMsg,
    });
    try {
      await insertSyncLog(c.env.DB, {
        snapshot_id: snapshotId,
        status: "error",
        source: "api-ingest",
        server_day: snapshot.server_day,
        schema_version: snapshot.schema_version,
        characters_count: snapshot.characters.length,
        teams_count: snapshot.teams.length,
        materials_count: snapshot.materials.length,
        warnings_count: snapshot.warnings.length,
        r2_key: r2Key,
        message: errMsg.slice(0, 240),
        created_at: ingestedAt,
      });
    } catch {
      // Best-effort error sync_log write
    }
    return c.json({ error: "Failed to persist snapshot" }, 500);
  }
});

async function handleMetaIngest(c: Context<{ Bindings: WorkerEnv }>) {
  const rawBody = await readBoundedJsonBody(c.req.raw);
  const meta = validateMetaV1(rawBody);

  const ingestedAt = new Date().toISOString();
  const minified = JSON.stringify(meta);

  try {
    await putJsonObject(c.env.BUCKET, META_LATEST_KEY, minified);
    await insertSyncLog(c.env.DB, {
      snapshot_id: null,
      status: "ok",
      source: "api-meta",
      server_day: null,
      schema_version: meta.schema_version,
      characters_count: meta.characters.length,
      teams_count: meta.teams.length,
      materials_count: 0,
      warnings_count: 0,
      r2_key: META_LATEST_KEY,
      message: `Ingested meta ${meta.version} (game ${meta.game_version})`,
      created_at: ingestedAt,
    });

    logJson("info", "meta_ingested", {
      version: meta.version,
      game_version: meta.game_version,
      r2_key: META_LATEST_KEY,
      characters: meta.characters.length,
      teams: meta.teams.length,
    });
    await queuePlanRun(c.env.DB, "meta", new Date());

    const body: MetaIngestResponse = {
      ok: true,
      schema_version: 1,
      version: meta.version,
      game_version: meta.game_version,
      r2_key: META_LATEST_KEY,
      counts: {
        sources: meta.sources.length,
        characters: meta.characters.length,
        teams: meta.teams.length,
      },
      ingested_at: ingestedAt,
    };
    return c.json(body, 201);
  } catch (err) {
    const errMsg = err instanceof Error ? err.message : "Storage failure";
    logJson("error", "meta_ingest_failed", {
      version: meta.version,
      error: errMsg,
    });
    try {
      await insertSyncLog(c.env.DB, {
        snapshot_id: null,
        status: "error",
        source: "api-meta",
        server_day: null,
        schema_version: meta.schema_version,
        characters_count: meta.characters.length,
        teams_count: meta.teams.length,
        materials_count: 0,
        warnings_count: 0,
        r2_key: META_LATEST_KEY,
        message: errMsg.slice(0, 240),
        created_at: ingestedAt,
      });
    } catch {
      // Best-effort error sync_log write
    }
    return c.json({ error: "Failed to persist meta" }, 500);
  }
}

app.post("/api/meta", requireMetaUploadAuth, handleMetaIngest);
app.put("/api/meta", requireMetaUploadAuth, handleMetaIngest);
app.post("/api/meta/upload", requireMetaUploadAuth, handleMetaIngest);
app.put("/api/meta/upload", requireMetaUploadAuth, handleMetaIngest);

app.get("/api/dashboard", async (c) => {
  const mode = parseMode(c.req.query("mode"));
  if (mode === null) {
    return c.json(
      { error: "Invalid mode parameter; expected auto, demo, or live" },
      400,
    );
  }

  if (isDemoHost(c)) {
    const body: DashboardResponse = {
      mode: "demo",
      read_only: true,
      has_ingested: false,
      snapshot_id: null,
      ingested_at: null,
      snapshot: DEMO_SNAPSHOT,
      sync_logs: [],
      settings: EMPTY_SETTINGS,
    };
    return c.json(body, 200);
  }

  const [latestRow, syncLogs] = await Promise.all([
    getLatestSnapshotRow(c.env.DB),
    listSyncLogs(c.env.DB, 20),
  ]);
  const hasIngested = latestRow !== null;

  if (mode === "demo" || (mode === "auto" && !latestRow)) {
    const body: DashboardResponse = {
      mode: "demo",
      read_only: true,
      has_ingested: hasIngested,
      snapshot_id: null,
      ingested_at: null,
      snapshot: DEMO_SNAPSHOT,
      sync_logs: syncLogs,
      settings: EMPTY_SETTINGS,
    };
    return c.json(body, 200);
  }

  if (!latestRow) {
    return c.json(
      { error: "No ingested snapshot available", has_ingested: false },
      404,
    );
  }

  const [snapshot, settings] = await Promise.all([
    resolveSnapshotFromRow(latestRow, c.env.BUCKET, false),
    readSettings(c.env.DB),
  ]);
  if (snapshot === null) {
    return c.json({ error: "Ingested snapshot payload not found" }, 500);
  }

  const body: DashboardResponse = {
    mode: "live",
    read_only: false,
    has_ingested: true,
    snapshot_id: latestRow.id,
    ingested_at: latestRow.ingested_at,
    snapshot,
    sync_logs: syncLogs,
    settings,
  };
  return c.json(body, 200);
});

app.get("/api/snapshot/latest", async (c) => {
  const mode = parseMode(c.req.query("mode"));
  if (mode === null) {
    return c.json(
      { error: "Invalid mode parameter; expected auto, demo, or live" },
      400,
    );
  }

  const latestRow = isDemoHost(c) ? null : await getLatestSnapshotRow(c.env.DB);
  if (isDemoHost(c) || mode === "demo" || (mode === "auto" && !latestRow)) {
    const body: LatestSnapshotResponse = {
      mode: "demo",
      read_only: true,
      snapshot_id: null,
      ingested_at: null,
      snapshot: DEMO_SNAPSHOT,
    };
    return c.json(body, 200);
  }

  if (!latestRow) {
    return c.json(
      { error: "No ingested snapshot available", has_ingested: false },
      404,
    );
  }

  const snapshot = await resolveSnapshotFromRow(latestRow, c.env.BUCKET, true);
  if (snapshot === null) {
    return c.json({ error: "Ingested snapshot payload not found" }, 500);
  }

  const body: LatestSnapshotResponse = {
    mode: "live",
    read_only: true,
    snapshot_id: latestRow.id,
    ingested_at: latestRow.ingested_at,
    snapshot,
  };
  return c.json(body, 200);
});

app.get("/api/meta.json", optionalMetaReadAuth, async (c) => {
  if (isDemoHost(c)) {
    return c.json({ error: "Not available on the demo" }, 404);
  }
  const metaFromR2 = await getJsonObject<MetaDataV1>(
    c.env.BUCKET,
    META_LATEST_KEY,
  );
  if (metaFromR2 === null) {
    return c.json({ error: "No meta.json uploaded to R2" }, 404);
  }
  return c.json(metaFromR2, 200);
});

app.get("/api/meta", async (c) => {
  if (isDemoHost(c)) {
    // Only the bundled snapshot's meta: the demo reads nothing from R2 or D1.
    const demoMeta = DEMO_SNAPSHOT.meta ?? null;
    const body: MetaResponse = { source: demoMeta ? "snapshot" : "none", meta: demoMeta };
    return c.json(body, 200);
  }
  const metaFromR2 = await getJsonObject<MetaDataV1>(
    c.env.BUCKET,
    META_LATEST_KEY,
  );
  if (metaFromR2 !== null) {
    const body: MetaResponse = { source: "r2", meta: metaFromR2 };
    return c.json(body, 200);
  }

  const latestRow = await getLatestSnapshotRow(c.env.DB);
  if (latestRow) {
    const activeSnapshot = await resolveSnapshotFromRow(
      latestRow,
      c.env.BUCKET,
      false,
    );
    const meta = activeSnapshot?.meta ?? null;
    const body: MetaResponse = {
      source: meta ? "snapshot" : "none",
      meta,
    };
    return c.json(body, 200);
  }

  const demoMeta = DEMO_SNAPSHOT.meta ?? null;
  const body: MetaResponse = {
    source: demoMeta ? "snapshot" : "none",
    meta: demoMeta,
  };
  return c.json(body, 200);
});

app.get("/api/sync-logs", async (c) => {
  const rawLimit = c.req.query("limit");
  let limit = 20;
  if (rawLimit !== undefined && rawLimit !== "") {
    const parsed = Number(rawLimit);
    if (!Number.isFinite(parsed) || !Number.isInteger(parsed)) {
      return c.json({ error: "Invalid limit parameter" }, 400);
    }
    limit = Math.min(Math.max(parsed, 1), 100);
  }

  const logs = isDemoHost(c) ? [] : await listSyncLogs(c.env.DB, limit);
  return c.json({ logs }, 200);
});

app.get("/api/ticks", async (c) => {
  const day = c.req.query("day");
  if (!isValidServerDay(day)) {
    return c.json({ error: "day must be a valid YYYY-MM-DD server day" }, 400);
  }
  if (isDemoHost(c)) {
    const body: TicksResponse = { day, done: [], done_at: {}, read_only: true };
    return c.json(body, 200);
  }
  const times = await listTickTimes(c.env.DB, day);
  const body: TicksResponse = { day, done: Object.keys(times), done_at: times, read_only: false };
  return c.json(body, 200);
});

app.put("/api/ticks", async (c) => {
  const update = validateTickUpdate(await readBoundedJsonBody(c.req.raw, MAX_TICK_BODY_BYTES));
  await writeTick(c.env.DB, update);
  const times = await listTickTimes(c.env.DB, update.day);
  const body: TicksResponse = {
    day: update.day,
    done: Object.keys(times),
    done_at: times,
    read_only: false,
  };
  return c.json(body, 200);
});

/* ---------- user settings ---------- */

app.get("/api/settings", async (c) => {
  const settings: UserSettings = isDemoHost(c) ? EMPTY_SETTINGS : await readSettings(c.env.DB);
  const body: SettingsResponse = { ...settings, read_only: isDemoHost(c) };
  return c.json(body, 200);
});

// Bulk import, for restoring a settings backup. Bearer-protected like ingest.
app.put("/api/settings", requireBearerAuth, async (c) => {
  const now = new Date();
  const data = validateSettingsImport(
    await readBoundedJsonBody(c.req.raw, MAX_SETTINGS_IMPORT_BYTES),
    now.getTime(),
  );
  const counts = await importSettings(c.env.DB, data, now.toISOString());
  logJson("info", "settings_imported", counts);
  const body: SettingsImportResponse = { ok: true, counts };
  return c.json(body, 200);
});

app.put("/api/settings/characters/:hoyoId", async (c) => {
  const hoyoId = parseHoyoId(c.req.param("hoyoId"));
  const input = validateCharacterSettingsInput(
    await readBoundedJsonBody(c.req.raw, MAX_SETTINGS_BODY_BYTES),
  );
  const saved = await writeCharacterSettings(c.env.DB, hoyoId, input, new Date().toISOString());
  return c.json(saved, 200);
});

app.put("/api/settings/teams/:teamKey", async (c) => {
  const teamKey = validateTeamKey(c.req.param("teamKey"));
  const input = validateTeamSettingsInput(
    await readBoundedJsonBody(c.req.raw, MAX_SETTINGS_BODY_BYTES),
  );
  const saved = await writeTeamSettings(c.env.DB, teamKey, input, new Date().toISOString());
  return c.json(saved, 200);
});

app.put("/api/settings/resin-mode", async (c) => {
  const mode = validateResinModeInput(await readBoundedJsonBody(c.req.raw, MAX_SETTINGS_BODY_BYTES));
  await writeResinMode(c.env.DB, mode, new Date().toISOString());
  return c.json({ resin_mode: mode }, 200);
});

app.put("/api/collections", async (c) => {
  const update = validateCollectionUpdate(
    await readBoundedJsonBody(c.req.raw, MAX_SETTINGS_BODY_BYTES),
    Date.now(),
  );
  await writeCollection(c.env.DB, update);
  return c.json(update, 200);
});

/* ---------- exploration guides ---------- */

app.get("/api/guides/state", async (c) => {
  const guides = isDemoHost(c) ? EMPTY_GUIDES : await readGuides(c.env.DB);
  const body: GuidesStateResponse = { ...guides, read_only: isDemoHost(c) };
  return c.json(body, 200);
});

// From the Leyline extension: what a playlist or watch page shows.
app.post("/api/guides/sync", requireGuidesSyncAuth, async (c) => {
  const sync = validateGuideSync(await readBoundedJsonBody(c.req.raw, MAX_GUIDE_SYNC_BYTES));
  const now = new Date().toISOString();
  const count =
    sync.kind === "playlist" ? await writePlaylistSync(c.env.DB, sync, now) : await writeVideoSync(c.env.DB, sync, now);
  const body: GuideSyncResponse = { ok: true, kind: sync.kind, count };
  return c.json(body, 200);
});

// For the n8n matching workflow: video text that changed since its last run.
app.get("/api/guides/videos", requireGuidesSyncAuth, async (c) => {
  const since = parseSince(c.req.query("since"));
  const now = new Date().toISOString();
  if (isDemoHost(c)) {
    return c.json({ generated_at: now, since, videos: [] }, 200);
  }
  return c.json(await readMatchVideos(c.env.DB, since, now), 200);
});

// From the guides-match workflow: its guides.json, so gplanner can read it from
// here once n8n no longer runs next to it.
app.put("/api/guides/matches", requireMetaUploadAuth, async (c) => {
  const guides = validateGuidesFileV1(await readBoundedJsonBody(c.req.raw));
  const uploadedAt = new Date().toISOString();
  const text = JSON.stringify(guides);
  const datedKey = buildGuidesR2Key(uploadedAt);
  await putJsonObject(c.env.BUCKET, datedKey, text);
  await putJsonObject(c.env.BUCKET, GUIDES_LATEST_KEY, text);
  await queuePlanRun(c.env.DB, "guides", new Date());
  logJson("info", "guides_uploaded", {
    r2_key: datedKey,
    amber_version: guides.amber_version,
    videos: guides.videos.length,
  });
  const body: GuidesUploadResponse = {
    ok: true,
    r2_key: GUIDES_LATEST_KEY,
    generated_at: guides.generated_at,
    amber_version: guides.amber_version,
    videos: guides.videos.length,
  };
  return c.json(body, 201);
});

// For gplanner: the latest guides.json, exactly as n8n uploaded it.
app.get("/api/guides/matches", optionalMetaReadAuth, async (c) => {
  if (isDemoHost(c)) {
    return c.json({ error: "Not available on the demo" }, 404);
  }
  const guides = await getJsonObject<GuidesFileV1>(c.env.BUCKET, GUIDES_LATEST_KEY);
  if (guides === null) {
    return c.json({ error: "No guides.json uploaded yet" }, 404);
  }
  return c.json(guides, 200);
});

app.put("/api/guides/progress/:videoId", async (c) => {
  const update = validateGuideProgress(
    c.req.param("videoId"),
    await readBoundedJsonBody(c.req.raw, MAX_GUIDE_PROGRESS_BYTES),
  );
  await writeGuideProgress(c.env.DB, update, new Date().toISOString());
  return c.json(update, 200);
});

app.put("/api/guides/playlists/:playlistId", async (c) => {
  const id = playlistId(c.req.param("playlistId"));
  const tracked = validatePlaylistTracking(await readBoundedJsonBody(c.req.raw, MAX_GUIDE_PROGRESS_BYTES));
  if (!(await writePlaylistTracking(c.env.DB, id, tracked))) {
    return c.json({ error: "No such playlist" }, 404);
  }
  return c.json({ playlist_id: id, tracked }, 200);
});

// From `gplanner collect` on the PC: the account data that takes the cookies.
app.post("/api/account-data", requireBearerAuth, async (c) => {
  const raw = await readBoundedJsonBody(c.req.raw, MAX_ACCOUNT_DATA_BYTES);
  const summary = validateAccountData(raw);
  const id = crypto.randomUUID();
  const receivedAt = new Date().toISOString();
  const r2Key = buildAccountDataR2Key(summary.collected_at, id);
  const text = JSON.stringify(raw);
  await putJsonObject(c.env.BUCKET, r2Key, text);
  // A push that arrives late never replaces a newer collection as the latest.
  const newest = await c.env.DB.prepare(
    "SELECT collected_at FROM account_data ORDER BY collected_at DESC LIMIT 1",
  ).first<{ collected_at: string }>();
  const latest = newest === null || Date.parse(summary.collected_at) >= Date.parse(newest.collected_at);
  if (latest) {
    await putJsonObject(c.env.BUCKET, ACCOUNT_DATA_LATEST_KEY, text);
  }
  await insertAccountData(c.env.DB, { ...summary, id, r2_key: r2Key, received_at: receivedAt });
  await answerRefresh(c.env.DB, summary.collected_at, new Date(receivedAt));
  if (latest) {
    await queuePlanRun(c.env.DB, "collected", new Date(receivedAt));
  }
  const owned = (raw as { owned: unknown[] | null }).owned;
  await insertSyncLog(c.env.DB, {
    snapshot_id: null,
    status: summary.cookies_expired ? "error" : "ok",
    source: "api-account-data",
    server_day: summary.server_day,
    schema_version: 1,
    characters_count: summary.characters_count ?? 0,
    teams_count: 0,
    materials_count: owned?.length ?? 0,
    warnings_count: summary.failures_count,
    r2_key: r2Key,
    message: summary.cookies_expired
      ? "Collected account data: the HoYoLAB cookies were rejected"
      : `Collected account data: ${summary.characters_count ?? 0} characters, ` +
        `${summary.has_inventory ? "inventory read" : "no inventory"}, ${summary.failures_count} problems`,
    created_at: receivedAt,
  });
  logJson("info", "account_data_received", { id, r2_key: r2Key, latest, failures: summary.failures_count });
  const body: AccountDataResponse = {
    id,
    collected_at: summary.collected_at,
    server_day: summary.server_day,
    latest,
  };
  return c.json(body, 201);
});

// For the planner: the latest collection, exactly as the collector pushed it.
app.get("/api/account-data/latest", requireBearerAuth, async (c) => {
  if (isDemoHost(c)) {
    return c.json({ error: "Not available on the demo" }, 404);
  }
  const object = await c.env.BUCKET.get(ACCOUNT_DATA_LATEST_KEY);
  if (object === null) {
    return c.json({ error: "No account data collected yet" }, 404);
  }
  return new Response(object.body, { status: 200, headers: { "Content-Type": "application/json" } });
});

// The Refresh button: asks the collector on the PC for a fresh collection.
app.post("/api/account-data/refresh", async (c) => {
  const requestedAt = await requestRefresh(c.env.DB, new Date());
  return c.json({ refresh_requested_at: requestedAt }, 202);
});

// For `gplanner collect --auto`: whether a Refresh is waiting.
app.get("/api/account-data/refresh", requireBearerAuth, async (c) => {
  if (isDemoHost(c)) {
    return c.json({ error: "Not available on the demo" }, 404);
  }
  return c.json({ refresh_requested_at: await pendingRefresh(c.env.DB) }, 200);
});

// The Re-plan button.
app.post("/api/plan/runs", async (c) => {
  const run = await queuePlanRun(c.env.DB, "replan", new Date());
  return c.json({ run }, 202);
});

app.get("/api/plan/status", async (c) => {
  const body: PlanStatusResponse = isDemoHost(c) ? DEMO_PLAN_STATUS : await readPlanStatus(c.env.DB);
  return c.json(body, 200);
});

// For the planner and gplanner on the PC: the teams the newest plan was building.
// Auto-pilot keeps them until both are built, so they don't change with every meta.
app.get("/api/plan/lock", requireBearerAuth, async (c) => {
  const latestRow = isDemoHost(c) ? null : await getLatestSnapshotRow(c.env.DB);
  const snapshot = latestRow ? await resolveSnapshotFromRow(latestRow, c.env.BUCKET, true) : null;
  const body: PlanLockResponse = {
    generated_at: snapshot?.generated_at ?? null,
    teams: (snapshot?.teams ?? []).filter(
      (team) => team.active && (team.state ?? "building") === "building",
    ),
  };
  return c.json(body, 200);
});

// For the planner: the next run to do, leased for ten minutes. 204 when there's none.
app.post("/api/plan/claim", requireBearerAuth, async (c) => {
  const run = await claimPlanRun(c.env.DB, new Date());
  if (run === null) return c.body(null, 204);
  return c.json({ run } satisfies { run: PlanRun }, 200);
});

app.post("/api/plan/runs/:runId/finish", requireBearerAuth, async (c) => {
  const finish = validateFinish(await readBoundedJsonBody(c.req.raw, 4096));
  if (!(await finishPlanRun(c.env.DB, c.req.param("runId"), finish, new Date()))) {
    return c.json({ error: "No such running plan run" }, 404);
  }
  return c.json({ ok: true }, 200);
});

// For the planner: HoYoLAB's public calculator, which refuses Google Cloud but
// answers Cloudflare. Costs only, never an account's inventory.
async function relayCalculator(
  c: Context<{ Bindings: WorkerEnv }>,
  path: Parameters<typeof callCalculator>[0],
  init: Parameters<typeof callCalculator>[1],
): Promise<Response> {
  const started = Date.now();
  try {
    const answer = await callCalculator(path, init);
    logJson("info", "calculator_relay", { path, retcode: answer.retcode, ms: Date.now() - started });
    return c.json(answer, 200);
  } catch (err) {
    if (!(err instanceof CalculatorUpstreamError)) throw err;
    logJson("error", "calculator_relay_failed", { path, error: err.message, ms: Date.now() - started });
    return c.json({ error: err.message }, 502);
  }
}

app.post("/api/calculator/compute", requireBearerAuth, async (c) => {
  const body = validateComputeRequest(await readBoundedJsonBody(c.req.raw, MAX_CALCULATOR_BODY_BYTES));
  return relayCalculator(c, "v2/compute", { body });
});

app.post("/api/calculator/batch-compute", requireBearerAuth, async (c) => {
  const body = validateBatchComputeRequest(await readBoundedJsonBody(c.req.raw, MAX_CALCULATOR_BODY_BYTES));
  return relayCalculator(c, "v3/batch_compute", { body });
});

app.get("/api/calculator/avatar-skills", requireBearerAuth, async (c) => {
  if (isDemoHost(c)) {
    return c.json({ error: "Not available on the demo" }, 404);
  }
  const query = validateAvatarSkillsQuery(new URL(c.req.url).searchParams);
  return relayCalculator(c, "v1/avatarSkill/list", { query });
});

// For the weekly meta on the VM: the few source pages that refuse Google Cloud but
// serve Cloudflare. A name from a fixed list, never a URL.
app.get("/api/sources/:name", requireMetaUploadAuth, async (c) => {
  const name = c.req.param("name");
  if (isDemoHost(c) || !Object.hasOwn(RELAYED_SOURCES, name)) {
    return c.json({ error: "Not found" }, 404);
  }
  const started = Date.now();
  try {
    const { html } = await fetchRelayedSource(name);
    logJson("info", "source_relay", { name, chars: html.length, ms: Date.now() - started });
    return new Response(html, {
      status: 200,
      headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
    });
  } catch (err) {
    if (!(err instanceof SourceUpstreamError)) throw err;
    logJson("error", "source_relay_failed", { name, error: err.message, ms: Date.now() - started });
    return c.json({ error: err.message }, 502);
  }
});

app.all("/api/*", (c) => c.json({ error: "Not found" }, 404));

app.all("*", async (c) => {
  if (c.env.ASSETS) {
    return c.env.ASSETS.fetch(c.req.raw);
  }
  return c.json({ error: "Not found" }, 404);
});

/**
 * The cron after the daily reset (wrangler.jsonc `triggers.crons`): queue a plan for
 * the new server day, so the app has one even when the PC is off.
 */
async function scheduled(_controller: ScheduledController, env: WorkerEnv): Promise<void> {
  const run = await queuePlanRun(env.DB, "reset", new Date());
  logJson("info", "plan_run_queued", { id: run.id, reason: run.reason });
}

export default { fetch: app.fetch, routes: app.routes, scheduled };
