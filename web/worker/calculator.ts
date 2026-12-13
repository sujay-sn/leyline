import { HttpValidationError } from "./validate.ts";

/**
 * A narrow relay to HoYoLAB's public Enhancement Progression Calculator.
 *
 * The calculator refuses requests from Google Cloud but answers Cloudflare, so
 * the cookie-free planner on the VM prices build targets through here. Only the
 * three calls the planner needs are forwarded, with bodies checked field by field
 * against the calculator's own shape, so this can't be used to reach anything
 * else. No cookies or account details ever go out: `uid` and `region` (which
 * would ask for an account's inventory) are refused.
 */

export const CALCULATOR_BASE = "https://sg-public-api.hoyolab.com/event/e20200928calculate";
const REFERER = "https://act.hoyolab.com/";
const LANG = "en-us";

/** Request bodies are a few hundred bytes per character. */
export const MAX_CALCULATOR_BODY_BYTES = 64 * 1024;
/** More than the whole roster, so a batch never has to be split for size. */
export const MAX_BATCH_ITEMS = 120;
/** A full-roster batch answer is well under this. */
const MAX_RESPONSE_BYTES = 4 * 1024 * 1024;
const TIMEOUT_MS = 20_000;

const MAX_ID = 999_999_999;
const MAX_LEVEL = 100;
const MAX_TALENT_LEVEL = 15;
const MAX_TALENTS = 4;
const MAX_ELEMENT_ID = 7;

export type CalculatorLevels = { id: number; level_current: number; level_target: number };

/** One character's request, as v2/compute and each v3/batch_compute item take it. */
export type CalculatorItem = {
  avatar_id: number;
  avatar_level_current: number;
  avatar_level_target: number;
  element_attr_id?: number;
  skill_list?: CalculatorLevels[];
  weapon?: CalculatorLevels;
};

function fail(message: string): never {
  throw new HttpValidationError(400, message);
}

function record(raw: unknown, path: string): Record<string, unknown> {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) fail(`${path}: must be an object`);
  return raw as Record<string, unknown>;
}

function onlyKeys(obj: Record<string, unknown>, path: string, allowed: readonly string[]): void {
  for (const key of Object.keys(obj)) {
    if (key === "uid" || key === "region") {
      fail(`${path}.${key}: account lookups aren't relayed; send costs only`);
    }
    if (!allowed.includes(key)) fail(`${path}.${key}: not allowed`);
  }
}

function int(raw: unknown, path: string, min: number, max: number): number {
  if (typeof raw !== "number" || !Number.isInteger(raw) || raw < min || raw > max) {
    fail(`${path}: must be a whole number from ${min} to ${max}`);
  }
  return raw;
}

function checkLang(raw: unknown, path: string): void {
  if (raw !== undefined && raw !== LANG) fail(`${path}: must be ${LANG}`);
}

function levels(raw: unknown, path: string, maxLevel: number): CalculatorLevels {
  const obj = record(raw, path);
  onlyKeys(obj, path, ["id", "level_current", "level_target"]);
  const current = int(obj.level_current, `${path}.level_current`, 1, maxLevel);
  const target = int(obj.level_target, `${path}.level_target`, 1, maxLevel);
  if (target < current) fail(`${path}.level_target: must not be below level_current`);
  return { id: int(obj.id, `${path}.id`, 1, MAX_ID), level_current: current, level_target: target };
}

const ITEM_KEYS = [
  "avatar_id",
  "avatar_level_current",
  "avatar_level_target",
  "element_attr_id",
  "skill_list",
  "weapon",
] as const;

function item(raw: unknown, path: string, extraKeys: readonly string[] = []): CalculatorItem {
  const obj = record(raw, path);
  onlyKeys(obj, path, [...ITEM_KEYS, ...extraKeys]);
  const current = int(obj.avatar_level_current, `${path}.avatar_level_current`, 1, MAX_LEVEL);
  const target = int(obj.avatar_level_target, `${path}.avatar_level_target`, 1, MAX_LEVEL);
  if (target < current) fail(`${path}.avatar_level_target: must not be below avatar_level_current`);
  const out: CalculatorItem = {
    avatar_id: int(obj.avatar_id, `${path}.avatar_id`, 1, MAX_ID),
    avatar_level_current: current,
    avatar_level_target: target,
  };
  if (obj.element_attr_id !== undefined) {
    out.element_attr_id = int(obj.element_attr_id, `${path}.element_attr_id`, 1, MAX_ELEMENT_ID);
  }
  if (obj.skill_list !== undefined) {
    if (!Array.isArray(obj.skill_list) || obj.skill_list.length > MAX_TALENTS) {
      fail(`${path}.skill_list: must be a list of at most ${MAX_TALENTS} talents`);
    }
    out.skill_list = obj.skill_list.map((s, i) => levels(s, `${path}.skill_list[${i}]`, MAX_TALENT_LEVEL));
  }
  if (obj.weapon !== undefined) out.weapon = levels(obj.weapon, `${path}.weapon`, MAX_LEVEL);
  return out;
}

/** The v2/compute body: one character, with `lang` set by the relay. */
export function validateComputeRequest(raw: unknown): CalculatorItem & { lang: string } {
  const obj = record(raw, "<root>");
  checkLang(obj.lang, "lang");
  return { ...item(obj, "<root>", ["lang"]), lang: LANG };
}

/** The v3/batch_compute body without `uid`/`region`: costs only, no inventory. */
export function validateBatchComputeRequest(raw: unknown): { items: CalculatorItem[]; lang: string } {
  const obj = record(raw, "<root>");
  onlyKeys(obj, "<root>", ["items", "lang"]);
  checkLang(obj.lang, "lang");
  if (!Array.isArray(obj.items) || obj.items.length === 0 || obj.items.length > MAX_BATCH_ITEMS) {
    fail(`items: must be a list of 1 to ${MAX_BATCH_ITEMS} characters`);
  }
  return { items: obj.items.map((it, i) => item(it, `items[${i}]`)), lang: LANG };
}

/** The v1/avatarSkill/list query: a character, and an element for the Traveler. */
export function validateAvatarSkillsQuery(params: URLSearchParams): URLSearchParams {
  for (const key of params.keys()) {
    if (key !== "avatar_id" && key !== "element_attr_id") fail(`${key}: not allowed`);
  }
  const whole = (name: string, max: number): number | null => {
    const values = params.getAll(name);
    if (values.length === 0) return null;
    if (values.length > 1 || !/^\d{1,9}$/.test(values[0])) fail(`${name}: must be one whole number`);
    return int(Number(values[0]), name, 1, max);
  };
  const avatarId = whole("avatar_id", MAX_ID);
  if (avatarId === null) fail("avatar_id: required");
  const out = new URLSearchParams({ avatar_id: String(avatarId) });
  const element = whole("element_attr_id", MAX_ELEMENT_ID);
  if (element !== null) out.set("element_attr_id", String(element));
  out.set("lang", LANG);
  return out;
}

type Fetcher = (input: Request) => Promise<Response>;
let fetchOverride: Fetcher | null = null;

/** Tests replace the upstream call so they never reach HoYoLAB. `null` restores it. */
export function setCalculatorFetch(fetcher: Fetcher | null): void {
  fetchOverride = fetcher;
}

/** Why the relay couldn't get an answer, as a 502 for the planner. */
export class CalculatorUpstreamError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "CalculatorUpstreamError";
  }
}

async function readCapped(response: Response): Promise<string> {
  const reader = response.body?.getReader();
  if (!reader) return "";
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_RESPONSE_BYTES) {
      await reader.cancel();
      throw new CalculatorUpstreamError("The calculator's answer was too large");
    }
    chunks.push(value);
  }
  const all = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    all.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(all);
}

export type CalculatorAnswer = { retcode: number; message: string; data: unknown };

/**
 * Sends one request to the calculator, with its Referer and no cookies, and
 * returns its JSON envelope unchanged. A non-zero retcode is still an answer:
 * the planner reads it. Anything that isn't one is a CalculatorUpstreamError.
 */
export async function callCalculator(
  path: "v2/compute" | "v3/batch_compute" | "v1/avatarSkill/list",
  init: { body: unknown } | { query: URLSearchParams },
): Promise<CalculatorAnswer> {
  const url = new URL(`${CALCULATOR_BASE}/${path}`);
  const headers = new Headers({ Accept: "application/json", Referer: REFERER });
  let request: Request;
  if ("query" in init) {
    url.search = init.query.toString();
    request = new Request(url, { method: "GET", headers });
  } else {
    headers.set("Content-Type", "application/json");
    request = new Request(url, { method: "POST", headers, body: JSON.stringify(init.body) });
  }

  let response: Response;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const call = (fetchOverride ?? ((r: Request) => fetch(r)))(request);
    response = await Promise.race([
      call,
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new CalculatorUpstreamError("The calculator timed out")), TIMEOUT_MS);
      }),
    ]);
  } catch (err) {
    if (err instanceof CalculatorUpstreamError) throw err;
    throw new CalculatorUpstreamError("The calculator couldn't be reached");
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) {
    await response.body?.cancel();
    throw new CalculatorUpstreamError(`The calculator answered HTTP ${response.status}`);
  }

  const text = await readCapped(response);
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new CalculatorUpstreamError("The calculator's answer isn't JSON");
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new CalculatorUpstreamError("The calculator's answer isn't a JSON object");
  }
  const envelope = parsed as Record<string, unknown>;
  if (typeof envelope.retcode !== "number") {
    throw new CalculatorUpstreamError("The calculator's answer has no retcode");
  }
  return {
    retcode: envelope.retcode,
    message: typeof envelope.message === "string" ? envelope.message : "",
    data: envelope.data ?? null,
  };
}
