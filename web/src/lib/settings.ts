import { apiFetch } from "./api.ts";
import type {
  CharacterEntrySnapshot,
  CharacterSettings,
  CharacterSettingsInput,
  MaterialCollection,
  ResinMode,
  TeamSettings,
  TeamSettingsInput,
  TeamSnapshot,
  UserSettings,
} from "../types/snapshot.ts";

/*
 * Settings live in D1 and the planner reads them. Saving never re-plans by itself:
 * Re-plan lights up, and the change shows in the next plan.
 */
export function settingsTakeEffectNote(): string {
  return "Saved. Press Re-plan to see it in today's plan.";
}

export const EMPTY_USER_SETTINGS: UserSettings = {
  characters: [],
  teams: [],
  collections: [],
  resin_mode: "balanced",
};

export function normalizeSettings(raw: UserSettings | undefined | null): UserSettings {
  return {
    characters: Array.isArray(raw?.characters) ? raw.characters : [],
    teams: Array.isArray(raw?.teams) ? raw.teams : [],
    collections: Array.isArray(raw?.collections) ? raw.collections : [],
    resin_mode: raw?.resin_mode === "finish_first" ? "finish_first" : "balanced",
  };
}

export function saveResinMode(mode: ResinMode): Promise<{ resin_mode: ResinMode } | null> {
  return putJson<{ resin_mode: ResinMode }>("/api/settings/resin-mode", { resin_mode: mode });
}

function clampOrNull(value: number | null | undefined, min: number, max: number): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.min(max, Math.max(min, Math.round(value)));
}

/**
 * What the Build settings panel starts from: the saved row when there is one, otherwise
 * what the latest plan used, so turning on Manual override begins from today's values.
 */
export function characterSettingsDraft(
  char: CharacterEntrySnapshot,
  saved: CharacterSettings | null,
): CharacterSettingsInput {
  if (saved) {
    const { hoyo_id: _id, updated_at: _at, ...input } = saved;
    return input;
  }
  const rec = char.recommendation;
  return {
    manual_override: rec?.manual_override ?? false,
    building: char.building,
    priority: clampOrNull(char.priority, 1, 99),
    target_level: clampOrNull(rec?.target_level, 1, 90),
    target_normal: clampOrNull(rec?.target_talents.normal, 1, 10),
    target_skill: clampOrNull(rec?.target_talents.skill, 1, 10),
    target_burst: clampOrNull(rec?.target_talents.burst, 1, 10),
    ascended_at_cap: false,
  };
}

export function sameCharacterSettings(a: CharacterSettingsInput, b: CharacterSettingsInput): boolean {
  return (
    a.manual_override === b.manual_override &&
    a.building === b.building &&
    a.priority === b.priority &&
    a.target_level === b.target_level &&
    a.target_normal === b.target_normal &&
    a.target_skill === b.target_skill &&
    a.target_burst === b.target_burst &&
    a.ascended_at_cap === b.ascended_at_cap
  );
}

export type TeamPin = "auto" | "active" | "bench" | "satisfied";

export function teamPin(saved: TeamSettings | null): TeamPin {
  if (saved?.satisfied) return "satisfied";
  if (!saved || !saved.manual_override) return "auto";
  return saved.active ? "active" : "bench";
}

/** Resume is "active": a satisfied team goes back to being built. */
export function teamPinInput(pin: TeamPin): TeamSettingsInput {
  if (pin === "auto") return { manual_override: false, active: false, satisfied: false };
  if (pin === "satisfied") return { manual_override: true, active: false, satisfied: true };
  return { manual_override: true, active: pin === "active", satisfied: false };
}

export function findCharacterSettings(
  settings: UserSettings,
  hoyoId: number | null,
): CharacterSettings | null {
  if (hoyoId === null) return null;
  return settings.characters.find((row) => row.hoyo_id === hoyoId) ?? null;
}

export function findTeamSettings(settings: UserSettings, team: TeamSnapshot): TeamSettings | null {
  return settings.teams.find((row) => row.team_key === team.key) ?? null;
}

export function withCharacterSettings(settings: UserSettings, row: CharacterSettings): UserSettings {
  return {
    ...settings,
    characters: [...settings.characters.filter((c) => c.hoyo_id !== row.hoyo_id), row],
  };
}

export function withTeamSettings(settings: UserSettings, row: TeamSettings): UserSettings {
  return {
    ...settings,
    teams: [...settings.teams.filter((t) => t.team_key !== row.team_key), row],
  };
}

async function putJson<T>(url: string, body: unknown): Promise<T | null> {
  try {
    const response = await apiFetch(url, {
      method: "PUT",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) return null;
    return (await response.json()) as T;
  } catch {
    return null;
  }
}

export function saveCharacterSettings(
  hoyoId: number,
  input: CharacterSettingsInput,
): Promise<CharacterSettings | null> {
  return putJson<CharacterSettings>(`/api/settings/characters/${hoyoId}`, input);
}

export function saveTeamSettings(key: string, input: TeamSettingsInput): Promise<TeamSettings | null> {
  return putJson<TeamSettings>(`/api/settings/teams/${encodeURIComponent(key)}`, input);
}

export interface CollectionUpdate {
  item_key: string;
  /** null clears the record (the pickup was unticked). */
  collected_at: string | null;
}

export function findCollection(settings: UserSettings, itemKey: string): MaterialCollection | null {
  return settings.collections.find((row) => row.item_key === itemKey) ?? null;
}

export function withCollection(settings: UserSettings, update: CollectionUpdate): UserSettings {
  const rest = settings.collections.filter((row) => row.item_key !== update.item_key);
  return {
    ...settings,
    collections:
      update.collected_at === null
        ? rest
        : [...rest, { item_key: update.item_key, collected_at: update.collected_at }],
  };
}

export function saveCollection(update: CollectionUpdate): Promise<CollectionUpdate | null> {
  return putJson<CollectionUpdate>("/api/collections", update);
}
