/**
 * A narrow relay for the weekly meta's web sources that refuse Google Cloud.
 *
 * Game8 answers the VM with a bot challenge (an empty 202 from AWS WAF) but
 * serves the page to Cloudflare, so n8n fetches those pages through here. The
 * caller names a source; it never passes a URL, so this can't reach anything
 * but the pages listed below. Prydwen isn't here: its own Cloudflare check
 * challenges Workers too.
 */

export const RELAYED_SOURCES: Readonly<Record<string, string>> = {
  "game8-teams": "https://game8.co/games/Genshin-Impact/archives/301819",
  "game8-tier": "https://game8.co/games/Genshin-Impact/archives/297465",
};

/** The pages are about 1.2 MB. */
const MAX_PAGE_BYTES = 6 * 1024 * 1024;
/** Shorter than this is an error page, not the guide. */
const MIN_PAGE_CHARS = 2000;
const TIMEOUT_MS = 25_000;
const USER_AGENT =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

type Fetcher = (input: Request) => Promise<Response>;
let fetchOverride: Fetcher | null = null;

/** Tests replace the upstream call so they never reach the source. `null` restores it. */
export function setSourceFetch(fetcher: Fetcher | null): void {
  fetchOverride = fetcher;
}

/** Why the relay couldn't get the page, as a 502 for n8n. */
export class SourceUpstreamError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SourceUpstreamError";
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
    if (total > MAX_PAGE_BYTES) {
      await reader.cancel();
      throw new SourceUpstreamError("The page was too large");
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

/**
 * Fetches one named source and returns its HTML. A challenge, an HTTP error or
 * a page too short to be the guide is a SourceUpstreamError: n8n then reports
 * the source as failed instead of reading a challenge page as the guide.
 */
export async function fetchRelayedSource(name: string): Promise<{ url: string; html: string }> {
  const url = RELAYED_SOURCES[name];
  if (!url) throw new SourceUpstreamError(`Unknown source ${name}`);
  const request = new Request(url, {
    method: "GET",
    headers: { "User-Agent": USER_AGENT, Accept: "text/html,application/xhtml+xml" },
    redirect: "follow",
  });

  let response: Response;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const call = (fetchOverride ?? ((r: Request) => fetch(r)))(request);
    response = await Promise.race([
      call,
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new SourceUpstreamError("The source timed out")), TIMEOUT_MS);
      }),
    ]);
  } catch (err) {
    if (err instanceof SourceUpstreamError) throw err;
    throw new SourceUpstreamError("The source couldn't be reached");
  } finally {
    clearTimeout(timer);
  }

  const challenged =
    response.headers.get("cf-mitigated") === "challenge" ||
    response.headers.get("x-amzn-waf-action") !== null;
  if (challenged) {
    await response.body?.cancel();
    throw new SourceUpstreamError(`The source answered with a bot challenge (HTTP ${response.status})`);
  }
  if (response.status !== 200) {
    await response.body?.cancel();
    throw new SourceUpstreamError(`The source answered HTTP ${response.status}`);
  }
  const html = await readCapped(response);
  if (html.length < MIN_PAGE_CHARS) {
    throw new SourceUpstreamError(`The source sent only ${html.length} characters`);
  }
  return { url, html };
}
