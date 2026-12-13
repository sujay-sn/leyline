import type { DailyNotesSnapshot } from "../types/snapshot.ts";

export const RESIN_REGEN_SECONDS = 480; // 1 Original Resin every 8 minutes

/** Resin spent on a run ticked done at ``atMs``. */
export interface ResinSpend {
  atMs: number;
  resin: number;
}

/**
 * Resin at ``nowMs`` from ``base`` at ``anchorMs``, with each spend taken off at the time
 * it was ticked: resin regenerates one every 8 minutes up to the cap until the spend,
 * drops by its cost, then regenerates again. At the cap the 8-minute timer stands still,
 * so after a spend from full the next resin comes 8 minutes after the spend. A spend from
 * before the anchor counts at the anchor, since the base doesn't include it either.
 *
 * Returns the resin and when the current 8-minute timer started.
 */
function resinWithSpends(
  base: number,
  anchorMs: number,
  nowMs: number,
  maxResin: number,
  spends: readonly ResinSpend[],
): { resin: number; timerFromMs: number } {
  const tickMs = RESIN_REGEN_SECONDS * 1000;
  let timerFromMs = anchorMs;
  const gainedBetween = (fromMs: number, toMs: number) =>
    Math.floor((toMs - timerFromMs) / tickMs) - Math.floor((fromMs - timerFromMs) / tickMs);
  let resin = Math.min(maxResin, base);
  let atMs = anchorMs;
  const ordered = spends
    .map((s) => ({ atMs: Math.min(nowMs, Math.max(anchorMs, s.atMs)), resin: s.resin }))
    .sort((a, b) => a.atMs - b.atMs);
  for (const spend of ordered) {
    const reached = resin + gainedBetween(atMs, spend.atMs);
    if (reached >= maxResin) timerFromMs = spend.atMs;
    resin = Math.max(0, Math.min(maxResin, reached) - spend.resin);
    atMs = spend.atMs;
  }
  return { resin: Math.min(maxResin, resin + gainedBetween(atMs, nowMs)), timerFromMs };
}

/** When resin is full again, counting the part of the current 8-minute tick already done. */
function refillAtMs(current: number, maxResin: number, timerFromMs: number, nowMs: number): number {
  const intoTick = Math.floor(Math.max(0, nowMs - timerFromMs) / 1000) % RESIN_REGEN_SECONDS;
  const seconds = (maxResin - current) * RESIN_REGEN_SECONDS - intoTick;
  return nowMs + Math.max(0, seconds) * 1000;
}

const DAY_MS = 86_400_000;

export interface ServerResetCountdown {
  remainingSeconds: number;
  formattedHms: string;
  targetLocalTime: string;
  targetEpochMs: number | null;
}

export interface ResinTrackerState {
  currentResin: number;
  maxResin: number;
  isFull: boolean;
  remainingSeconds: number;
  formattedHms: string;
  fullAtLocalTime: string | null;
  progressPct: number;
}

export function formatClockHms(totalSeconds: number): string {
  const safe = Number.isFinite(totalSeconds)
    ? Math.max(0, Math.floor(totalSeconds))
    : 0;
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const seconds = safe % 60;
  const hh = String(hours).padStart(2, "0");
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

export function formatDurationCompact(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds <= 0) {
    return "Ready";
  }
  const safe = Math.floor(totalSeconds);
  const days = Math.floor(safe / 86400);
  const hours = Math.floor((safe % 86400) / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  if (days > 0) {
    return `${days}d ${hours}h`;
  }
  if (hours > 0) {
    return `${hours}h ${minutes}m`;
  }
  return `${Math.max(1, minutes)}m`;
}

export function formatInTimeZone(
  isoUtc: string | number | null | undefined,
  timeZone: string,
  options?: Intl.DateTimeFormatOptions,
): string {
  if (isoUtc === null || isoUtc === undefined || isoUtc === "") {
    return "—";
  }
  const epochMs = typeof isoUtc === "number" ? isoUtc : Date.parse(isoUtc);
  if (!Number.isFinite(epochMs)) {
    return typeof isoUtc === "string" ? isoUtc : "—";
  }
  const formatOpts: Intl.DateTimeFormatOptions = options ?? {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZoneName: "short",
  };
  try {
    return new Intl.DateTimeFormat("en-US", {
      ...formatOpts,
      timeZone: timeZone || "UTC",
    }).format(new Date(epochMs));
  } catch {
    return new Intl.DateTimeFormat("en-US", {
      ...formatOpts,
      timeZone: "UTC",
    }).format(new Date(epochMs));
  }
}

/**
 * If a static demo timestamp is already in the past relative to `nowMs`,
 * project the next occurrence at the exact same UTC time-of-day strictly after `nowMs`.
 */
export function projectDemoNextOccurrence(
  isoUtc: string,
  nowMs: number,
): number | null {
  const baseMs = Date.parse(isoUtc);
  if (!Number.isFinite(baseMs)) {
    return null;
  }
  if (baseMs > nowMs) {
    return baseMs;
  }
  const diff = nowMs - baseMs;
  const daysToAdd = Math.floor(diff / DAY_MS) + 1;
  return baseMs + daysToAdd * DAY_MS;
}

export function computeServerResetCountdown(params: {
  nextResetUtc: string;
  localTz: string;
  mode: "demo" | "live";
  nowMs: number;
}): ServerResetCountdown {
  const { nextResetUtc, localTz, mode, nowMs } = params;
  const parsedMs = Date.parse(nextResetUtc);
  if (!Number.isFinite(parsedMs)) {
    return {
      remainingSeconds: 0,
      formattedHms: "00:00:00",
      targetLocalTime: "—",
      targetEpochMs: null,
    };
  }

  // Resets are daily at a fixed time, so a stale snapshot's reset projects forward
  // to the next real one instead of sitting at zero. `mode` no longer changes this.
  void mode;
  const targetEpochMs = projectDemoNextOccurrence(nextResetUtc, nowMs) ?? parsedMs;

  const remainingSeconds = Math.max(
    0,
    Math.floor((targetEpochMs - nowMs) / 1000),
  );

  return {
    remainingSeconds,
    formattedHms: formatClockHms(remainingSeconds),
    targetLocalTime: formatInTimeZone(targetEpochMs, localTz),
    targetEpochMs,
  };
}

export function computeResinTracker(params: {
  notes: DailyNotesSnapshot | null;
  generatedAt: string;
  localTz: string;
  mode: "demo" | "live";
  nowMs: number;
  sessionStartMs: number;
  /** Runs ticked since the notes were read (resinSpendsSinceReading). */
  spends?: readonly ResinSpend[];
}): ResinTrackerState | null {
  const { notes, generatedAt, localTz, mode, nowMs, sessionStartMs } = params;
  const spends = (params.spends ?? []).filter((s) => s.resin > 0 && Number.isFinite(s.atMs));
  const spent = spends.length > 0;
  if (notes === null) {
    return null;
  }

  const maxResin = Math.max(1, notes.max_resin);
  const baseResin = Math.max(0, Math.min(notes.current_resin, maxResin));

  if (mode === "demo") {
    const initialRemaining = Math.max(0, Math.floor(notes.resin_full_in_seconds));
    const anchorMs = Number.isFinite(sessionStartMs) ? sessionStartMs : nowMs;
    const elapsedSeconds = Math.max(0, Math.floor((nowMs - anchorMs) / 1000));
    const gainedResin = Math.floor(elapsedSeconds / RESIN_REGEN_SECONDS);
    const replay = spent ? resinWithSpends(baseResin, anchorMs, nowMs, maxResin, spends) : null;
    const currentResin = replay ? replay.resin : Math.min(maxResin, baseResin + gainedResin);
    const targetMs = replay
      ? refillAtMs(currentResin, maxResin, replay.timerFromMs, nowMs)
      : anchorMs + initialRemaining * 1000;
    const remainingSeconds =
      currentResin >= maxResin || (initialRemaining === 0 && !spent)
        ? 0
        : Math.max(0, Math.ceil((targetMs - nowMs) / 1000));
    const isFull = currentResin >= maxResin || remainingSeconds === 0;

    return {
      currentResin: isFull ? maxResin : currentResin,
      maxResin,
      isFull,
      remainingSeconds: isFull ? 0 : remainingSeconds,
      formattedHms: isFull ? "Full" : formatClockHms(remainingSeconds),
      fullAtLocalTime: isFull ? null : formatInTimeZone(targetMs, localTz),
      progressPct: Math.min(
        100,
        Math.round(((isFull ? maxResin : currentResin) / maxResin) * 100),
      ),
    };
  }

  // Live mode: project regenerated resin from generated_at and count down to resin_full_at_utc
  const generatedMs = Date.parse(generatedAt);
  const safeGeneratedMs = Number.isFinite(generatedMs) ? generatedMs : nowMs;
  const elapsedSeconds = Math.max(0, Math.floor((nowMs - safeGeneratedMs) / 1000));
  const gainedResin = Math.floor(elapsedSeconds / RESIN_REGEN_SECONDS);
  const replay = spent ? resinWithSpends(baseResin, safeGeneratedMs, nowMs, maxResin, spends) : null;
  const currentResin = replay ? replay.resin : Math.min(maxResin, baseResin + gainedResin);

  let targetMs: number | null = replay
    ? refillAtMs(currentResin, maxResin, replay.timerFromMs, nowMs)
    : null;
  if (targetMs === null && notes.resin_full_at_utc) {
    const parsedTarget = Date.parse(notes.resin_full_at_utc);
    if (Number.isFinite(parsedTarget)) {
      targetMs = parsedTarget;
    }
  }
  if (targetMs === null) {
    targetMs = safeGeneratedMs + Math.max(0, notes.resin_full_in_seconds) * 1000;
  }

  const remainingSeconds =
    currentResin >= maxResin || (notes.resin_full_in_seconds === 0 && !spent)
      ? 0
      : Math.max(0, Math.floor((targetMs - nowMs) / 1000));
  const isFull = currentResin >= maxResin || remainingSeconds === 0;

  return {
    currentResin: isFull ? maxResin : currentResin,
    maxResin,
    isFull,
    remainingSeconds: isFull ? 0 : remainingSeconds,
    formattedHms: isFull ? "Full" : formatClockHms(remainingSeconds),
    fullAtLocalTime: isFull ? null : formatInTimeZone(targetMs, localTz),
    progressPct: Math.min(
      100,
      Math.round(((isFull ? maxResin : currentResin) / maxResin) * 100),
    ),
  };
}
