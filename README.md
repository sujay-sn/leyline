<div align="center">

# Leyline

**Your Genshin Impact day, planned from your real account.**

Leyline reads a live account and the current meta, then answers the question you open the game with:<br/>
*what should I do today?* Which teams to build, what you're short on, how to spend your resin,<br/>
and which exploration guide to watch next.

[![CI](https://github.com/sujay-sn/leyline/actions/workflows/ci.yml/badge.svg)](https://github.com/sujay-sn/leyline/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-React%2019-3178C6?logo=typescript&logoColor=white)
![Cloudflare Workers](https://img.shields.io/badge/Cloudflare-Workers%20%2B%20D1%20%2B%20R2-F38020?logo=cloudflare&logoColor=white)
![n8n](https://img.shields.io/badge/n8n-LLM%20pipelines-EA4B71?logo=n8n&logoColor=white)

[What it does](#what-it-does) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Design doc](docs/DESIGN.md) · [Exploration plan](docs/exploration-plan.md)

<img src="docs/images/today.webp" alt="The Today page: the server day, resin at 138 of 200 with time until full, daily chips, and the two teams being built" width="820"/>

<sub>Screenshots use the app's built-in demo data, except the Explore one, which is from the author's account.</sub>

</div>

## Why

Genshin's daily loop is a pile of small sums. You have 200 resin, a few teams half built, talent books that only drop on certain days, and a map you're slowly clearing. Working out the best use of a day means cross-checking your roster, the current meta, material costs and a dozen guide videos. Leyline does those sums every morning from your actual account and hands you a plan you can tick off on your phone.

## What it does

### Today

<img src="docs/images/today-phone.webp" alt="Today on a phone, with the bottom tab bar" width="260" align="right"/>

- **The day at a glance.** Server day, resin and when it fills, the reset countdown, and chips for commissions, expeditions and the transformer.
- **A resin plan, run by run.** Which domains, bosses and ley lines to clear today and who each run is for, plus the free overworld pickups worth grabbing. Tick them off as you go. Ticking a local specialty starts its 48-hour respawn timer.
- **The teams you're building,** with how close each member is and what's left.
- **Your next exploration guide,** in one line that links to Explore.

Built mobile-first, with a bottom tab bar on phones and a liquid-glass look over official character art.

<br clear="right"/>

### Teams and builds

<img src="docs/images/teams.webp" alt="The Teams page: Furina Double Hydro National at 88% ready, with each member's role and a build plan" width="820"/>

- **Recommendations from the meta you can actually field.** The weekly meta is matched against the characters, constellations, weapons and artifacts you own. Leyline ranks the teams, picks stand-ins when someone's missing, and sets level, talent and weapon targets for every build.
- **Exact material needs.** Live shortages come straight from HoYoLAB for every character you're building, so there's no inventory to type in.
- **You stay in charge.** Take over any build, pin or bench a team, or mark a team good enough for now. The next run plans around what you set and keeps everything else on auto-pilot.

<details>
<summary>A character page</summary>
<br/>
<img src="docs/images/character.webp" alt="Furina's page: four things left, artifact checks done, recommended set and build settings" width="820"/>
</details>

### Explore

<img src="docs/images/explore-guides.webp" alt="Guides on the Explore page: Cryoculi 28 of 230, a Next up list, and the Snezhnaya 7.2 playlist grouped by quest series" width="820"/>

Clearing a region to 100% usually means working through a creator's playlist of guide videos, one per world quest, puzzle, oculus route and chest route. Explore turns those playlists into a checklist that mostly keeps itself up to date.

- **Your exploration numbers.** Every region and sub-area from the Battle Chronicle, oculi and chests collected, and what changed since the last run ("Volkodlak Tundra 96% → 100%").
- **KyoStinV's playlists as a checklist.** A small Chrome extension reads the playlists and videos you open on YouTube: titles, YouTube's own watched bar, descriptions, chapters and how far you got. Each video links back to YouTube at the right spot, and oculus routes split into their chapter ranges.
- **Matched to real quests.** An n8n workflow matches each title to Project Amber's quests and achievements. 73 of the current 74 videos match with plain rules, and an LLM handles the rest by picking from a short list of real candidates. Videos are grouped by quest series, and Archon quests are left off because the game tracks those.
- **Done without ticking.** When your account proves it, videos are marked done on their own: an oculus route once your count covers it, a chest route once its areas reach 100%, a whole playlist once every area it covers does. Watched videos get a one-tap *Done?*.
- **Next up.** Up to five videos you can do right now, prerequisites first, finishing the oldest version before starting the next.

## How it works

```mermaid
flowchart LR
    guides["Community build guides"] --> meta["n8n + LLM<br/>weekly meta"]
    amber[("Project Amber<br/>game data")] --> meta
    amber --> match["n8n + LLM<br/>guide matching"]
    yt["YouTube<br/>(pages you open)"] --> ext["Chrome extension"]
    ext -->|"videos, watch progress"| worker
    worker -->|"tracked videos"| match
    meta -->|"meta.json"| run
    match -->|"guides.json"| run
    hoyo[("HoYoLAB<br/>live account")] --> run["gplanner run<br/>Python planning engine"]
    amber --> run
    worker -->|"your settings"| run
    run -->|"daily snapshot"| worker["Hono API<br/>Cloudflare Workers"]
    worker <--> d1[("D1<br/>settings, ticks, guides")]
    worker <--> r2[("R2<br/>snapshots, meta")]
    app["React web app"] <--> worker
    run -.->|"optional, one way"| notion[("Notion copy")]
```

1. **Weekly meta.** An n8n workflow collects team and build guides from community sites and runs them through an LLM in two passes, both forced into a JSON schema: one for the meta teams, one for per-character builds. The result is checked against Project Amber, so a weapon or artifact set that doesn't exist is dropped before the planner sees it.
2. **Guide matching.** The extension saves what YouTube shows you to the Worker. A second n8n workflow matches those videos to Amber's quests and achievements and writes `guides.json`. Only videos whose text changed go back to the LLM.
3. **The daily run.** `gplanner run` pulls your roster, gear, live material shortages and exploration numbers from HoYoLAB, reads your settings from the app, and plans the whole day in memory: recommendations, build targets, material costs, the resin plan, and which guides your account already proves done.
4. **The app.** The plan reaches the Worker as one snapshot. The app reads it from D1, which also stores everything you set, so there's one source of truth. Live state like ticks and Next up is worked out in the browser, so it changes the moment you tick. A one-way copy into Notion is there if you want it.

## Engineering highlights

- **A pure planning engine.** The planning and time code never touches the network, and a test fails if it tries. Everything with I/O sits behind a small adapter, so when an unofficial API changes, one module breaks instead of the planner.
- **LLM output you can check.** The meta LLM writes to a strict schema with artifact sets pinned to real ones, and a strict mode refuses a bad file rather than planning from it. The guide-matching LLM can only pick from candidates it's handed, and any answer naming something else is thrown out and the video stays unsorted.
- **Mostly no LLM at all.** Guide matching is plain rules first: chapter and sub-quest titles, achievement tasks, a two-letter typo allowance, and patterns for routes and collectibles. That covers 73 of 74 real videos, and the workflow's Code nodes run under node in pytest against a fixture cut from Amber.
- **Proof, not guesses.** HoYoLAB never says which quest or chest you've done, only counts and percentages, so a video is only marked done when those numbers settle it, with the reason shown. Your own tick always wins.
- **An extension that only reads.** It reads the YouTube pages you open and nothing else: no YouTube API, no clicks, no background browsing. It talks only to your own Worker, with its own token.
- **Time handled in one place.** Game logic runs on Asia server time (UTC+8, 04:00 reset) and the app shows local time, daylight saving included. All of it lives in one tested module.
- **Resin budgeting.** A two-pass allocator spends what you have plus what regenerates before reset: weekly bosses first, then day-locked talent and weapon domains, bosses and ley lines, and artifact domains last. The first pass caps each character's share so one build can't eat the whole day.
- **Fails soft.** HoYoLAB, the meta sources, the matching output and the Worker can all go missing. The run falls back to cached data and says so on the plan.
- **Locked demo mode.** A `demo.` host (or `DEMO_ONLY=1`) serves a bundled, scrubbed snapshot and answers every write with `403`.
- **CI** runs the Python suite on Ubuntu and Windows with Python 3.11 and 3.13, the web app's typecheck, Worker and UI tests and production build, and the extension's tests and build.

## Tech stack

| Part | Built with |
|---|---|
| Planning engine | Python 3.11+, asyncio, genshin.py, pytest, ruff |
| Web app | React 19, TypeScript, Vite, React Router |
| API and storage | Hono on Cloudflare Workers, D1 (SQLite), R2 |
| Pipelines | n8n, Postgres, LLM structured output, Docker Compose |
| Browser extension | Chrome Manifest V3, TypeScript, esbuild, vitest |
| Optional copy | Notion API |

## Quick start

You'll need Python 3.11+ and Node 22. Docker Desktop is only needed for the n8n pipelines.

**1. The planner**

```bash
git clone https://github.com/sujay-sn/leyline.git
cd leyline
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env             # add your HoYoLAB cookies and UID
```

**2. The web app**

```bash
cd web
npm ci
cp .dev.vars.example .dev.vars   # pick a WEB_INGEST_TOKEN and a GUIDES_SYNC_TOKEN; keep ACCESS_DISABLED=1
npm run db:migrate:local
npm run dev                      # http://localhost:5173
```

**3. Plan the day.** Set `WEB_INGEST_URL=http://localhost:5173` and the same `WEB_INGEST_TOKEN` in `.env`, then:

```bash
gplanner run
```

Without the web app keys, `run` plans on auto-pilot and only writes `out/snapshot.json`. `--dry-run` prints the plan without writing anything, and `--no-notion` skips the Notion copy. The other commands refresh caches or push a saved snapshot: `refresh-map`, `refresh-ambr`, `sync-meta`, `push-web` and `init-notion`.

<details>
<summary><b>Exploration guides: the extension</b></summary>
<br/>

```bash
cd extension
npm ci --include=dev
npm run build
```

Load `extension/dist` as an unpacked extension in Chrome, then enter `http://localhost:5173` and your `GUIDES_SYNC_TOKEN` on its options page. Open one of KyoStinV's region playlists on YouTube and it shows up on the Explore page. Opening a video saves its description and chapters, which is where prerequisites come from. Details are in [extension/README.md](extension/README.md).
</details>

<details>
<summary><b>The n8n pipelines: weekly meta and guide matching</b></summary>
<br/>

Both run in the same local n8n (Docker Compose). Setup, the LLM settings and what each node does are in [meta-n8n/README.md](meta-n8n/README.md).

- **Weekly meta** writes `meta-n8n/output/meta.json`. The planner reads it from `META_URL` or `META_FILE`, and otherwise from that local output.
- **Guide matching** reads tracked videos from the Worker and writes `meta-n8n/output/guides.json`, which `gplanner run` picks up on its own (or from `GUIDES_FILE`). It needs `GUIDES_SYNC_TOKEN` in `meta-n8n/.env`, matching the one in `web/.dev.vars`.
</details>

<details>
<summary><b>The collector on Windows</b></summary>
<br/>

```powershell
powershell -ExecutionPolicy Bypass -File tools\schedule_windows.ps1 -Collect
```

This registers a Task Scheduler task that runs `gplanner collect --auto` every 5 minutes, with no console window and only while you're logged on. Most checks just ask the app whether you pressed Refresh. It reads HoYoLAB once a server day and for a Refresh, at most once every 15 minutes and 6 times a day, backs off after failures, and stops after refused cookies until `.env` is saved again. The planner on the VM makes the plan; this PC makes the Notion copy. Each collection appends to `logs/collect.log`, and `-Unregister` removes the task.

Without `-Collect`, the script registers the all-local `gplanner run` instead, once a day at 4:10 PM local time (after the server reset all year; `-At` picks another time), logging to `logs/run.log`. Use one or the other.
</details>

### Tests

```bash
pytest
ruff check . && ruff format --check .

cd web && npm run typecheck && npm test && npm run build
cd extension && npm run typecheck && npm test && npm run build
```

Tests never touch the network. The few that call real APIs are marked `@pytest.mark.live` and only run with `pytest -m live`.

## Project layout

| Path | What's there |
|---|---|
| [src/gplanner/](src/gplanner/) | The planning engine: HoYoLAB, Amber and meta clients, the pure `planner/` package, `clock.py`, the `guides.json` loader, the web app client and the optional Notion copy |
| [web/](web/) | The React app, the Hono Worker and the D1 migrations |
| [extension/](extension/) | The Chrome extension that reads KyoStinV's playlists and videos |
| [meta-n8n/](meta-n8n/) | Both n8n workflows, their JSON schemas, the guide-matching Code node sources and the Docker Compose setup |
| [data/](data/) | Hand-kept game data: domain days, artifact domains and material overrides |
| [tools/](tools/) | The Windows scheduler script and a HAR summariser for [docs/endpoints.md](docs/endpoints.md) |
| [docs/](docs/) | [DESIGN.md](docs/DESIGN.md) (the full design), [exploration-plan.md](docs/exploration-plan.md) and the [research](docs/research/exploration-tracking.md) behind it |

## Status

Everything runs end to end on my machine, exploration tracking included. Deployment is under way. The app goes to Cloudflare Workers behind Cloudflare Access, which the Worker checks again on every API call, with a public read-only demo. The n8n pipelines move to a small Google Cloud VM after that, and HoYoLAB cookies never leave my PC.

## Secrets and disclaimer

Credentials live in `.env`, `web/.dev.vars` and `meta-n8n/.env`. All three are gitignored, along with `*.har` captures, `.cache/`, `logs/` and `out/`. HoYoLAB cookies work like a login, so never commit them or paste them anywhere. The extension keeps its sync token in Chrome's local storage.

Leyline isn't affiliated with HoYoverse or KyoStinV. It uses unofficial HoYoLAB endpoints, through genshin.py and the interactive map's own API, and those can change with any game update. Guide videos stay on YouTube; Leyline only links to them. Genshin Impact and its art belong to HoYoverse.
