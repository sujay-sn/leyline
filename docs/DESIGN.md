# Leyline: Design

**Version:** 4 (December 2026)
**Owner:** Sujay
**Status:** M0–M15 implemented and verified locally, with two checks still open: the live Notion copy (M13), and automatic done-marking on a finished area (M15), which waits until a Snezhnaya area reaches 100%. `M11b` deployment **in progress**: phase 1's code (the Worker's Access check and the clients' service tokens) is done, but nothing is hosted yet, and `web/` and `meta-n8n/` run locally only.

## 1. What this is

A Python tool and a small web app that plan what to farm today on a Genshin Impact account (AR 59, Asia server). `gplanner run` pulls the character roster, equipped artifacts and live material shortages from HoYoLAB, matches the roster against the current meta (fetched weekly by a self-hosted n8n pipeline), works out which teams and characters to build, and plans the day: where to spend resin, and which free pickups to grab on the way. The plan goes to the web app.

The web app is the interface. It shows the plan, and it's where you set your own builds, pin teams and tick things off. D1, behind the app's Worker, holds everything you set, and each run plans from it in memory. By default the planner runs on auto-pilot from the meta and your roster, with a per-character override in the app whenever you want to steer things yourself.

Notion is optional. When it's set up, each run copies the same plan into five Notion databases and a daily page, one way (section 6). Edits made there are overwritten by the next run.

## 2. Requirements

### What it does

1. **Roster & build sync.** Every owned character, with level, ascension, constellation, base talents, equipped weapon, equipped artifacts (sets, main stats, substats), live stats, and character art, shown on the app's Roster and Character pages.
2. **Meta & team matching (M8–M9).** A weekly n8n workflow aggregates current endgame usage and community build guides into `meta.json` in Cloudflare R2. The planner matches it against your owned roster to surface your strongest buildable teams and to pick which characters to build and their cost-effective targets (level, talents, weapon, artifact set), unless you set a build yourself in the app.
3. **Zero-manual-entry needs (M3, upgraded in M6).** For each character being built, exact material costs *and* live in-game shortages (`lack_num`) via HoYoLAB's `v3/batch_compute`, covering character level, talents, and weapons across all regions.
4. **Resin-efficient daily plan (M4, upgraded in M10).** Worked out after each server reset: live resin and when it fills, commissions, expeditions, a **resin-budgeted action plan** (allocating ~180 resin across Monday weekly boss discounts → day-locked weapon/talent domains → bosses/ley lines → shared artifact domains, with exact run/Condensed counts), plus 0-resin overworld pickups linked to the map. It's the app's Today page, and the Notion daily page when the copy is on.
5. **Weekly section.** On the server's Monday: weekly boss discounts left, prioritized weekly boss drops, reputation bounties, and Parametric Transformer status.
6. **Map.** Per-material English links that open the right harvest route, and the official interactive map embedded in the Notion daily page.
7. **Your settings (M13).** Builds, priorities, targets, *Already ascended*, team pins, daily ticks and specialty pickups are set in the web app and stored in D1. The next run plans from them.
8. **Exploration (M15).** Each run reads the account's exploration numbers from the Battle Chronicle: region and sub-area percentages, oculi and chests collected, offerings, and each region's painting. The Explore page shows what's left and what changed since the last run. The full plan, including the KyoStinV playlist checklist, is in `docs/exploration-plan.md`.

### What it must get right

- **Idempotent runs.** Running anything twice changes nothing the second time. A second Notion copy with nothing new makes no writes.
- **One place for your edits.** Everything you set lives in D1 and is changed in the app. Auto-pilot fills in only what you haven't set yourself. Notion is a copy, so an edit made there is overwritten (section 6.2).
- **Server time is the truth for game logic.** Display times are converted to Boston time (section 7).
- **Secrets stay out of git.** Cookies, tokens and raw captures never get committed.
- **Breakage stays small.** HoYoLAB APIs and community meta sources are unofficial. When one changes, the run degrades to cached data and says so instead of failing outright (section 11). A Notion problem is only ever a warning.

### Scale and constraints

One user, one account, a few runs a day, a roster under about 150 characters. Load doesn't matter. With the Notion copy on, Notion's API limit of about three requests per second is the tightest constraint, and a run this size stays well under it, since writes are paced. The local stack is Python 3.11+, since genshin.py is Python and async. The web app and the weekly meta collector are built for Cloudflare (Workers Paid plan: Workers, D1, R2, self-hosted n8n on Cloudflare Containers with external Postgres, and Access).

## 3. Architecture

```mermaid
flowchart LR
    subgraph cf["Cloudflare platform (local via wrangler / Docker first, then custom subdomains)"]
        n8n["Self-hosted n8n<br/>n8n.sujaysn.dev<br/>Google Cloud e2-micro"] <--> pg[("Postgres locally<br/>SQLite on the VM")]
        n8n --> r2[("R2<br/>meta.json + large snapshots")]
        web["Web app & API<br/>genshin.yourdomain<br/>Workers + Static Assets"] <--> d1[("D1<br/>settings, collections, ticks,<br/>snapshots, sync logs")]
        web <--> r2
    end

    sched["Run by hand<br/>(optional Task Scheduler,<br/>or CF Container Cron in M11b)"] --> cli

    subgraph repo["Repo: gplanner"]
        cli["CLI: run"] --> planner["planner<br/>inputs, recommend, needs,<br/>resin budget, daily, snapshot"]
        clock["clock<br/>server day, resets, respawns"] --> planner
        hoyo["hoyolab/client<br/>genshin.py"] --> planner
        mapc["hoyolab/map<br/>label tree, game_item"] --> planner
        ambrc["ambr/<br/>domains, sets, assets"] --> planner
        metac["meta/<br/>meta.json loader"] --> planner
        settings["web/settings<br/>your settings, ticks"] --> planner
        data[("data/*.yaml<br/>overrides")] --> planner
        planner --> push["web/client<br/>snapshot push"]
        planner -.-> mirror["notion/mirror<br/>optional copy"]
        mapc <--> cache[(".cache/")]
        ambrc <--> cache
        metac <--> cache
        settings <--> cache
    end

    hl[("HoYoLAB APIs")] --> hoyo
    ml[("Map static APIs")] --> mapc
    al[("Project Amber<br/>gi.yatta.moe")] --> ambrc
    web -.->|GET /api/meta.json| metac
    web -->|GET /api/settings, /api/ticks| settings
    push -->|POST /api/ingest| web
    mirror -.->|one way| notion[("Notion copy<br/>Characters, Teams, Materials,<br/>Needs, Daily Log")]
    you(("You")) --> web
    notion -.->|daily page embeds| embed["Official map"]
```

Eleven pieces, each with one job:

| Component | Job | Talks to |
|---|---|---|
| `hoyolab/client.py` | Roster, equipped artifacts & stats, talents, Real-Time Notes, `v3/batch_compute` costs & live shortages, exploration (Battle Chronicle `index`), all through genshin.py | HoYoLAB |
| `hoyolab/map.py` | Map categories, character-to-map links, English harvest routes, map version | Map static APIs |
| `ambr/` *(M6)* | Patch-cached static game DB: weapon/artifact domains, unowned items, domain banners, namecard covers | `gi.yatta.moe` |
| `meta/` *(M8)* | Fetches, validates, and caches `meta.json` (local `META_FILE` during dev, Worker URL in prod) | Local file / Cloudflare API |
| `clock.py` | Server day, next reset, specialty respawns, local display times | Nothing |
| `planner/` | Pure logic: your settings into build targets, meta-to-roster matching, needs, classification, resin budgeting, daily & build-card content, structured `snapshot.json` | Nothing |
| `src/gplanner/web/` *(M11a, M13)* | Reads your settings and the day's ticks from the Worker (`GET /api/settings`, with a cached copy, and `GET /api/ticks`) and pushes `snapshot.json` (`POST /api/ingest`), with Bearer auth (`WEB_INGEST_URL` / `WEB_INGEST_TOKEN`) and retries | `web/` Worker API |
| `notion/` | The optional one-way copy: schema setup (`init-notion`) and writing the plan into the five databases, build cards and the daily page (`mirror.py`) | Notion |
| `meta-n8n/` *(M8)* | Local Docker Compose (dev) + a VM Compose file, bootstrap and runbook (`docker-compose.vm.yml`, `vm/`, prod on a Google Cloud e2-micro) for self-hosted n8n + exportable weekly workflow JSON, and *(M15)* the `guides-match` workflow that matches guide videos to Amber quests and achievements (`guides.json`) | Local Postgres / SQLite on the VM / R2 / Worker / Project Amber |
| `extension/` *(M15)* | Chrome extension: reads the YouTube playlist and watch pages you open (KyoStinV's region playlists) and sends videos, watched bars, descriptions, chapters and the furthest point watched to the Worker (`POST /api/guides/sync`, Bearer `GUIDES_SYNC_TOKEN`). Never loads other YouTube pages | `web/` Worker API |
| `web/` *(M11–M13)* | The interface: React + Vite + TypeScript (Cloudflare Vite plugin on Workers + Hono API) backed by D1 & R2 (`wrangler`/`vite` locally, `genshin.<yourdomain>` in prod). Shows the plan and stores your settings, collections and ticks | D1 / R2 / Cloudflare Access |

Only `hoyolab/`, `ambr/`, `meta/`, `notion/`, and `web/` make network calls inside Python. `planner/` and `clock.py` work on the project's own models in `models.py` and make no network calls, which keeps them easy to test. One pure planning engine feeds the web app (Today, Roster, Character, Teams and Log pages, live countdowns, ticks and the public demo) and, when it's on, the Notion copy.

### Local-first development & deployment strategy

Every milestone is built and verified **100% locally on your PC first**, using the exact same schemas and runtimes as production, and promoted to Cloudflare only once the entire end-to-end build works cleanly:

1. **Local build & verification (M6–M11a):**
   - `gplanner` runs in `.venv` with offline `pytest` + live `--dry-run` checks.
   - `meta-n8n/` runs locally via Docker Compose (n8n + Postgres), writing `meta.json` to a local path (`META_FILE`).
   - `web/` runs locally via `wrangler dev` / `vite dev` (or `cf dev`), simulating Workers, D1, and R2 on `localhost`, and receives snapshots from local `gplanner`.
2. **Phased deployment (M11b, revised 11 Dec 2026).** One rule shapes it: the HoYoLAB cookies never leave the PC. Everything that can run without them moves off the PC, and every connection goes outward, so nothing on the internet reaches into the PC. Three phases, each usable on its own:
   - **Phase 1 (Cloudflare launch):** the Worker, D1 and R2 on Cloudflare. `genshin.projects.sujaysn.dev` is the private app behind a Cloudflare Access application (email one-time PIN, 1-week session). `genshin-demo.projects.sujaysn.dev` is the public demo (listed in `DEMO_HOSTS`). `workers_dev` and preview URLs are off, so those two custom domains are the only ways in. Worker custom domains get their own certificate at any depth, so the two-level names are fine. gplanner and n8n stay on the PC and call the deployed Worker with Access service tokens.
   - **Phase 2 (n8n on Google Cloud):** both workflows move to an always-on Compute Engine e2-micro VM (free tier, `us-east1`, `pd-standard` disk). n8n uses SQLite there, with swap and a heap cap. The editor is reached only through a Cloudflare Tunnel at `n8n.sujaysn.dev` behind its own Access application. It sits one level deep because Universal SSL doesn't cover Tunnel names two levels down. The VM has no open ports apart from SSH from Google's IAP range. guides.json starts going through the Worker, the way meta.json does.
   - **Phase 3 (split gplanner, add buttons):** `gplanner collect` stays on the PC: it holds the cookies, pushes collections and writes the Notion copy. `gplanner plan --serve` runs on the VM with no cookies and picks up runs from a queue in D1. It prices build targets through the Worker, which forwards the cookie-free calculator calls to HoYoLAB (section 15, question 18). The app gets Re-plan and Refresh from HoYoLAB buttons. Re-plan lights up when settings changed since the plan on screen, and a target change never refreshes on its own. `gplanner run` stays as the all-local fallback.

   The pre-revision staged plan is kept below for history; it's superseded where it differs.
   - **Stage 1 (Web App & Storage):** Provision D1 + R2, deploy `web/` with `cf deploy`, verify on the preview URL, then bind `genshin.<yourdomain>` as the private app behind Cloudflare Access (with `workers_dev` off so the `workers.dev` URL can't bypass Access), plus a separate `demo.<yourdomain>` host for the public portfolio demo (section 10, M12).
   - **Stage 2 (n8n Container):** Deploy `meta-n8n/` to Cloudflare Containers + Neon Postgres + Cloudflare Access on `n8n.<yourdomain>`, import the tested workflow JSON, and point `META_URL` at R2/Worker.
   - **Stage 3 (HoYoLAB cloud-IP check):** Run a 1-minute probe of HoYoLAB from a Cloudflare Container. If HoYoLAB accepts Cloudflare egress IPs, move the daily `gplanner` Cron Trigger into a Cloudflare Container too. If HoYoLAB triggers Geetest captchas from cloud IPs, keep the tiny local Task Scheduler collector pushing snapshots to `POST https://genshin.<yourdomain>/api/ingest` (cloud control plane + local edge collector).

## 4. Data sources

### 4.1 HoYoLAB through genshin.py

| Data | Used for | Auth |
|---|---|---|
| Character list and details | Characters database | Cookies |
| Real-Time Notes | Resin, commissions, expeditions, weekly boss discounts | Cookies, Real-Time Notes enabled on HoYoLAB |
| Enhancement Progression Calculator | Material costs from current to target levels | Cookies |

genshin.py works out the Asia server from the UID. It's pinned to an exact version in `pyproject.toml`, since it releases monthly. Bump it on purpose and re-check the methods below against the new source.

Methods, confirmed against genshin.py 1.7.32:

| Data | Method | Requests |
|---|---|---|
| Roster with talents, weapon, **artifacts & live stats** | `get_genshin_detailed_characters(uid)` | 2 for the whole roster (`character/list`, then `character/detail` for every ID) |
| Real-Time Notes | `get_genshin_notes(uid, autoauth=False)` | 1 |
| Calculator cost (M3) | `calculator().set_character(id, current, target).add_talent(group_id, current, target).calculate()` (`v2/compute`) | 1, plus 1 for talent group IDs when a talent is raised |
| **Batch calculator with live inventory & sources (M6)** | `request_calculator("batch_compute", api_version=3, data={"items": [...], "uid": str(uid), "region": region})` | 1 for all building characters together (plus 1 per character for talent group IDs when raising talents) |
| Talent group IDs, and base talent levels as a fallback | `get_character_details(id)` (calculator `sync/avatar/detail`) | 1 per character that needs it, needs calculator sync on |

**What M6 adds from HoYoLAB (verified live on 2 Dec 2026):**
- **`v3/batch_compute` with top-level `uid` and `region` (`os_asia`):** `genshin.py`'s built-in `batch_calculator()` omits `uid`/`region` and gets `has_user_info: False`. Passing top-level `uid` and `region` flips `has_user_info` to `True` and returns real live bag shortages (`overall_consume[].lack_num`), craftable lower-tier inventory (`available_material`), material icons (`icon`), and `overall_material_consume` with `material_source` (`MT_DUNGEON`, `MT_MONSTER`, `MT_WEEKLY_DUNGEON`, `MT_WORLD`, `MT_SPECIAL`), `dungeon_calendar.dungeon_name` + `drop_day` (weekdays `0=Mon..6=Sun`), and `monster` name/icon. This eliminates manual `Owned` entry and manual domain schedules across all regions (including Natlan, Nod-Krai, and Snezhnaya), and also supports weapon upgrade costs (`weapon_consume`).
- **Full-roster equipped artifacts & stats:** `get_genshin_detailed_characters(uid)` returns `artifacts` (`DetailArtifact`: set, slot, rarity, level, `main_stat`, `sub_stats`, `icon`) and live stats (`selected_properties`, `extra_properties`) for every owned character—not just the 12 in the Enka showcase.

The cost request uses `add_talent` rather than `with_current_talents`. That helper picks talents by position without skipping passives, and it takes current levels from the response. With `add_talent`, current levels come from the roster, so the request alone settles the answer. In M3 only character level and talents are costed; M6 adds weapon target costing through the same batch endpoint. For the Traveler, the calculator is also sent the element.

Some genshin.py calls change account settings by default, and the client avoids them. `get_genshin_notes` turns Real-Time Notes on unless it gets `autoauth=False`. `get_calculator_characters(sync=True)` turns calculator sync on with no way to opt out, so it isn't used. On the first request in each process genshin.py also downloads character names from public sources (gi.yatta.moe, Enka and Dimbreath on GitHub). No account data goes with that request.

What HoYoLAB doesn't give directly:

- **Character ascension.** Only weapon ascension is reported, and the raw data has no hidden field (question 8). The client works out the lowest ascension consistent with the level. At a level cap (20, 40, 50, 60, 70, 80) the character may already have ascended, so the value is flagged as ambiguous. Your *Already ascended* setting in the app settles it (section 6.1).
- **Which talent is which.** Talents you can level have `skill_type` 1. Characters with an alternate sprint have four of them, with the sprint third, so the client reads the first as normal, the second as skill and the last as burst.
- **Base talent levels.** Character detail levels include constellation bonuses (question 8), but targets and the calculator work on base levels. The client takes the bonuses off itself rather than making one calculator request per character. For each unlocked C3 and C5, it finds the talent whose name appears in the constellation's effect text and subtracts 3. When a longer talent name contains a shorter one, only the longer counts as named. A character goes to the calculator instead, one request, in these cases: an unlocked C3 or C5 names no talent or more than one; the constellation data disagrees with the constellation count; a level would drop below 1; or the character doesn't have 3 or 4 levelable talents. The dry run notes each one. Talents are left out of the sync, with a warning, only when the calculator fails too, for example because calculator sync is off. The live run on 28 Nov 2026 matched the calculator for all 22 C3+ characters (question 9).

### 4.2 Interactive map APIs

Found by capturing the map's network traffic. The full shapes are in `docs/endpoints.md`. We use only the small static calls. The embedded map handles everything visual, so there's no pin scraping.

| Endpoint (`sg-public-api-static.hoyolab.com/common/map_user/ys_obc/...`) | Used for |
|---|---|
| `v3/map/info` | `map_version` hash, used as the cache key |
| `v2/map/label/tree` | 821 map categories: names, spawn counts, harvest route share links |
| `v1/map/game_item` | Each character and weapon's linked map categories (specialty, enemies, boss) |
| `v1/map/get_area_pageLabel` | Nation names for area IDs |

These need no login and change about once per patch. The daily run makes one call to `map/info`. If `map_version` hasn't changed, it uses the cache in `.cache/map/<map_version>/`. The cache holds the raw responses, written to a temporary folder and renamed into place, so a half-written version never exists.

What the M3 data showed (fetched 28 Nov 2026):

- **Only local specialties link to an item.** Among character materials, `item_id` is set only on Local Specialties categories. Every Enemies category, bosses included, has `item_id` 0. So the map can say which enemies and boss belong to a character (through `game_item`), but not which material each drops.
- **Region only for older regions.** `area_label_list` holds one nation ID for Mondstadt through Sumeru specialties, and is empty from Fontaine on. A category counts as a region only when it lists exactly one.
- **Route links in Chinese, with tracking.** Route share links mostly come with `lang=zh-cn` and `utm_*` parameters. The loader rewrites them to `lang=en-us` and drops the `utm_*` ones (question 5).

**Optional, since the embed doesn't show you logged in (question 1):** `sg-public-api.hoyolab.com/.../v1/map/get_game_exploration_rate` returns exploration by nation and area. It needs cookies, the UID and `region=os_asia`.

**Deliberately not used:** `point/list`, `point_group`, and the other pin and UI endpoints. The embed already shows them.

### 4.3 Static data in the repo

| File | Contents | Updated |
|---|---|---|
| `data/domain_schedule.yaml` | Talent book and weapon material families mapped to their domain days | Fallback override once M6 switches to `v3/batch_compute` + `ambr` |
| `data/material_overrides.yaml` | Type or source for any material the script can't classify automatically | Fallback override, rarely needed after M6 |
| `data/artifact_domains.yaml` | Verified 5★ artifact sets mapped to their farming domain & region across Mondstadt through Snezhnaya (including the 4 verified post-Natlan domains in Nod-Krai, Mondstadt, and Snezhnaya) | Authoritative mapping for M10 shared artifact domain budgeting |

In M3–M5, the `v2/compute` calculator didn't say which days or bosses dropped a material, so these files filled that gap. Starting in M6, `v3/batch_compute` and `ambr` supply domain days, boss/enemy sources, and icons automatically across every region; `domain_schedule.yaml` and `material_overrides.yaml` remain as explicit overrides when you want to override or supplement HoYoLAB's metadata. In M10, `data/artifact_domains.yaml` is the authoritative set-to-domain mapping (strongbox/boss-only sets like `Gladiator's Finale` and `Wanderer's Troupe` are intentionally omitted so mixed 2pc builds resolve to the domain-farmable set). Unmapped artifact sets are never given fabricated domain names; instead, `planner/resin.py` skips them in domain budgeting and records a warning in `ResinPlan.notes`.

Each file is read before any network request, and a missing or malformed entry stops the run with the file and entry named.

### 4.4 Project Amber (`seriaati/ambr` / `gi.yatta.moe`) — M6

Public, no-login static game database cached per game patch in `.cache/ambr/<version>/` (using the same atomic-rename cache pattern as `hoyolab/map.py`). Supplies what HoYoLAB doesn't:

- Full Mastery/Forgery daily domain table (`dailyDungeon`: talent books and weapon materials across all 8 regions, including domain preview images; note that Project Amber `dailyDungeon` omits Domain of Blessing artifact domains, so `data/artifact_domains.yaml` is authoritative for artifact set-to-domain mappings)
- Artifact set metadata and icons (`reliquary`)
- Unowned character and weapon metadata + icons (for meta recommendations, `--strict` validation, and build cards)
- Character namecard banners (`https://gi.yatta.moe/assets/UI/namecard/UI_NameCardPic_<Char>_P.png`) for Notion page covers

### 4.5 Weekly Meta Pipeline (Self-Hosted n8n, locally and on a Google Cloud VM) — M8

A decoupled weekly pipeline produces a single schema-validated **`meta.json`** describing:

- Current meta character tiers & roles (`On-Field DPS`, `Sub-DPS`, `Support`, `Sustain`), key constellation breakpoints (e.g. C4 Xiangling, C6 Faruzan), and build stop-points (target level, talent priority & stop levels, recommended artifact sets, main stats, ER/stat thresholds, ranked weapons)
- Top meta teams (4-slot compositions, archetype, endgame usage/rank, mode, flexible substitute options)

**Hosting & orchestration (Workers Paid plan):**
- **Self-hosted n8n (`meta-n8n/`):** Locally, Docker Compose runs the official n8n image with Postgres. In production (M11b, revised 11 Dec 2026), `docker-compose.vm.yml` runs the same image on an always-on Google Cloud e2-micro. It uses SQLite on a Docker volume instead of Postgres, a 2 GB swap file, a heap cap and seven days of execution history. It publishes no ports: `cloudflared` carries the editor to `n8n.sujaysn.dev` behind its own **Cloudflare Access** application, and SSH comes only through Google's IAP range. This replaced the earlier Cloudflare Containers + Neon plan: a sleeping container misses n8n's own schedules and loses its disk. `vm/bootstrap.sh` and `vm/README.md` are the setup and runbook.
- **Exportable weekly workflow JSON (`meta-n8n/workflows/weekly-meta.json`):** Pulls 14 parallel sources—11 web sources covering Spiral Abyss/Stygian/Theater usage & teams (`astravoy.net/genshin/team-rankings`, `astravoy.net/genshin/endgame-meta`, `genshin.aza.gg/spiral-abyss`, `prydwen.gg/genshin-impact/tier-list`, `genshin.gg/teams/`, `game8.co/games/Genshin-Impact/archives/301819`) and character tiers/builds (KeqingMains quick guides, `genshin-builds.com/en/teams`, `prydwen.gg/genshin-impact/characters`, `game8.co/games/Genshin-Impact/archives/297465`, `genshin.gg/builds/`) plus 3 Project Amber canonical JSON feeds (`gi.yatta.moe/api/v2/en/{avatar,weapon,reliquary}`). KeqingMains has no quick-guide index, so the workflow reads its home page for `/q/<slug>-quickguide/` links, fetches the guides listed in `META_KQM_GUIDES` (by default the main DPS characters the Stage 1 prompt names), and keeps each guide's archetype intros, example teams, limited-roster alternatives, ER, stat and set advice and weapons, each section given a share of `META_KQM_GUIDE_CHARS` (default 12000); it's the one source that gets trimmed. Game8 challenges Google Cloud addresses, so on the VM its two pages come through the app's source relay: `META_SOURCE_RELAY_URL` (unset on the PC, where Game8 is fetched directly) points the two Game8 fetches at `<relay>/game8-teams` and `<relay>/game8-tier`, and only then do they send the upload token and the Access service token, without following redirects. `meta.json` still names Game8's own URLs as the sources. Prydwen's two pages are challenged from both Google Cloud and Cloudflare, so the VM's runs go without them (section 15, question 19). It extracts `<script id="__NEXT_DATA__">`, `application/json`, and `self.__next_f.push(...)` payloads while stripping React CSS/DOM/SVG boilerplate without truncating data, verifies HTTP `< 400` and `>= 200`-char excerpts, then runs a **2-stage batched LLM pipeline** outputting strict `json_schema` minified single-line JSON (Stage 2 bounds `target_level` to 1–90, talent targets to 1–10, `er_target` to 100–400 and `key_constellations` to 1–6) (with optional per-stage model overrides `META_LLM_TEAMS_MODEL` + `META_LLM_BUILDS_MODEL`, optional `META_LLM_MAX_TOKENS`, and `META_CHAR_BATCH_SIZE` default `20`): Stage 1 (`LLM: Teams & Roster`) receives separated `build_guide_team_excerpts` (placed first so established carry comps are never buried under single-cycle Abyss dumps) and `endgame_usage_excerpts`, generating all viable multi-archetype teams (a guide's limited-roster version of an archetype becomes its own team, not substitutes on the premium one) + full roster classification, while Stage 2 (`Split Character Batches` → `LLM: Character Builds Batch`) generates character builds in 20-character batches grounded against Project Amber's canonical weapons/artifact sets (when Amber's reliquary feed is present, `set_name` is pinned by a strict `json_schema` `enum` of its 4★/5★ artifact sets), checking `finish_reason` (`length`/`MAX_TOKENS`) on every response before `Assemble Meta Payload` merges the full roster. `Validate & Normalize` enforces schema + semantic/referential checks (setting each team slot's `required` flag itself, since the model's flag drifted between runs and flipped auto-pilot's picks: the On-Field DPS is always required and loses any listed substitutes, because another carry makes another team, and any other slot is required only when it lists no substitutes; canonicalizing quoted/fuzzy weapon & artifact set names against Project Amber, dropping mismatched weapon classes when valid weapons remain, clamping near-miss stop points (talent targets 0→1 and 11–13→10, `er_target` below 100→100), and rejecting missing `required` slot characters—or any missing slot character when `characters.length >= 10`—degenerate identical team ranks when `teams.length >= 3`, and weapon names placed in `recommended_sets`, after first dropping any `recommended_sets` option whose pieces don't resolve to an Amber artifact set as long as one valid option remains) and writes pretty-printed `meta.json` locally (`meta-n8n/output/meta.json`) and/or to **Cloudflare R2**.
- **Authenticated read & upload endpoints, plus local fallback:** The Cloudflare Worker exposes `PUT`/`POST /api/meta/upload` (and `/api/meta`) protected by `META_R2_UPLOAD_TOKEN` (falling back to `WEB_INGEST_TOKEN`) to write `meta/latest.json` in R2, `GET /api/meta.json` (optionally protected by Bearer `META_TOKEN`) returning the raw `meta.json` object for local `gplanner`, and `GET /api/meta` returning `{ source, meta }` (`"r2"`, `"snapshot"`, or `"none"` when neither R2 nor active/demo snapshot carries meta) for the web dashboard. Local `gplanner` resolves meta in order: `--file` override → `META_FILE` → `META_URL` → automatic local repo fallback (`DEFAULT_LOCAL_META_REL = meta-n8n/output/meta.json`, returning `source="file"` with zero warnings when present) → `.cache/meta/` fallback. `gplanner sync-meta --strict` additionally runs `validate_meta_semantics(meta, ambr_data)` to cross-check team slots, ranks, weapon classes/rarities, artifact set names, character names, and `hoyo_id` against `AmbrData`, failing if any semantic issue is found. If the Worker or n8n fails, `gplanner` keeps using the newest cached `meta.json` with a warning.

### 4.6 Visual Assets & Notion CDNs — M7

All visual assets are external public CDN URLs—no image files are uploaded or self-hosted. Live verification on 2 Dec 2026 confirmed all three CDNs return `HTTP 200 image/png` without a `Referer` header and render cleanly inside Notion page `icon`, page `cover`, and `image` blocks:

- **HoYoLAB (`act-webstatic.hoyoverse.com`):** character display portraits, equipped weapon icons, talent icons, equipped artifact icons, material icons, boss icons
- **Enka (`enka.network/ui/...`):** character avatar icons (returned directly by `genshin.py`)
- **Project Amber (`gi.yatta.moe/assets/UI/...`):** character namecard covers, domain images, unowned weapon/artifact/character icons

## 5. How materials get classified

Each material the calculator returns gets a type, a source, farm days, an icon, and a resin cost:

- **M3–M5 order (implemented):**
  1. `data/domain_schedule.yaml` by name (talent books / weapon mats, 20 resin)
  2. Map label tree by item ID (local specialties, every day, 0 resin, route link + spawn count)
  3. `data/material_overrides.yaml` by name (Mora, EXP, Crown, gems, enemy & boss drops)
  4. Otherwise `Unclassified` (flagged with `game_item` enemy hints)
- **M6 upgrade:**
  1. Explicit overrides in `data/material_overrides.yaml` / `data/domain_schedule.yaml` still win if present.
  2. Otherwise `v3/batch_compute`'s `overall_material_consume` plus `AmbrData` (`domains_by_item` from `dailyDungeon`):
     - `MT_DUNGEON` → domain name and `farm_days` preferring `ambr_domain.days` when present (falling back to `batch.drop_days` only if Ambr lacks the domain/days, preventing event anomalies from overriding canonical weekday rotations)
     - `MT_WEEKLY_DUNGEON` → weekly boss name + icon (`60` resin base, discounted to `30` up to 3× on Monday)
     - `MT_MONSTER` → distinguishes `Common enemy drop` (`0` resin, item IDs `112000`–`112999`) from Normal `Boss drop` (`40` resin, item IDs `113000`–`113999`), falling back to `bool(batch.monster_icon)` only for unrecognized/synthetic IDs
     - `MT_WORLD` → local specialty enriched with `hoyolab/map.py` spawn count & English route link
     - `MT_SPECIAL` → Mora/EXP/Crown
  3. Anything still unknown is marked `Unclassified` and warned.

## 6. Notion workspace

Notion is optional. When `NOTION_TOKEN` and the data source IDs are set, each `run` copies the plan here, one way, after it has pushed the snapshot (section 8, step 8). Without them nothing in this section is used, and the run makes no Notion request. Every property below is written by the script, from the plan and your app settings (section 6.2). The Owner column says where each value comes from.

### 6.1 Databases

`init-notion` creates all five databases (`Characters`, `Materials`, `Needs`, `Daily Log`, and `Teams` in M9) under `NOTION_PARENT_PAGE_ID` and writes each data source ID to `.env` as soon as that database exists. It's safe to run again: databases whose ID is set are skipped, existing databases gain any newly added schema properties without touching existing ones, and the Materials finishing steps (naming the Needs relation, then the rollup and formulas) only add what's missing. `init-notion --dry-run` prints what it would create. `init-notion --check` confirms every property is still there with the right type, and names any that isn't. `run` checks all of them before it copies the plan, and skips the copy with a warning if anything is wrong. The first real run on 28 Nov 2026 settled the API details the docs left open:

- Notion kept the reverse relation name given on create (`synced_property_name`). The rename step stays as a fallback.
- It accepted select properties created with an explicit empty `options` list.
- It accepted the `max`, `empty`, `if` and `dateAdd` formula functions.

That run created 66 Characters rows, and a second sync-roster made zero writes.

**Characters:** one row per owned character. Page `icon` is the character avatar; page `cover` is their namecard banner from `ambr` (M7), turning Gallery view into visual character cards.

| Property | Type | Owner |
|---|---|---|
| Name | title | script |
| HoYo ID | number | script (upsert key) |
| Element, Weapon type, Rarity | select | script |
| Level, Ascension, Constellation | number | script |
| Normal / Skill / Burst | number, base level without constellation bonuses | script |
| Weapon | text | script |
| Last synced | date: when the script last changed this row's script-owned properties | script |
| Equipped set, Build check *(M6/M9)* | text (e.g. `4pc Deepwood Memories`, `Main stats OK · ER 142%/160%`) | script |
| Meta role, Meta tier, Build status *(M9)* | select (`On-Field DPS`/`Sub-DPS`/`Support`/`Sustain`; `S+`–`C`; `Ready`/`Needs Artifacts`/`Building`/`Queued`) | script |
| Recommended set, Weapon target *(M9)* | text | script |
| Manual override *(M9)* | checkbox | script (your app setting) |
| Building | checkbox | script (your app setting when `Manual override` is on, auto-pilot otherwise) |
| Ascended at cap | checkbox | script (your app setting) |
| Priority | number (1 = first) | script (your app setting when `Manual override` is on, auto-pilot otherwise) |
| Target level, Target Normal / Skill / Burst | number | script (your app setting when `Manual override` is on, auto-pilot otherwise) |

Default auto-pilot build targets (when `Manual override` is off): **Character target level honoring `meta_char.stop_points.target_level`** (`80` or `90`, defaulting to Lv `90` when `meta_char` is absent on a team slot) and **Weapon Lv 90** on all active characters, with **resin-efficient talent stop-points** (key talents to 8–9, skipping unused Normal Attacks).

**Character Build Card page body (M7, updated in `D-09`):** Everything above a script `divider` block is the script's and is diffed and updated in place; anything you write below the divider is yours and untouched (section 6.2). The copy writes a card for every character being built, after the roster and plan properties, from the same in-memory plan: build targets, the recommendation's `valid_weapons` and `build_check`, the `MetaCharacter`, `AmbrData` and `data/artifact_domains.yaml`. Each card has five sections: (1) character portrait & header, (2) equipped weapon callout + **Recommended Weapon** callout banner (top 1–2 valid weapons with Ambr icon), (3) talent priority (`skill > burst > normal`), base → target levels, and 3 talent icons, (4) equipped set callout, **Target Build** summary (top set, sands/goblet/circlet, ER threshold), **Build Check**, artifact bullets, and key stats, and (5) **Farm Domain** callout banner (with Ambr set icon).

**Teams (M9):** one row per recommended meta team matched against your owned roster (100% owned first, then 3/4 owned with best owned substitute). Teams you can't field and weaker versions are left out (section 8, step 5). Page `icon` is the main DPS avatar.

| Property | Type | Owner |
|---|---|---|
| Name | title, e.g. "Nahida Hyperbloom" | script |
| Team key | text | script (upsert key) |
| Archetype | select (Hyperbloom, Vaporize, Freeze, etc.) | script |
| Meta rank / Usage % | number | script |
| Members | relation to Characters | script |
| Readiness % | number | script |
| Notes | text (synergy, key constellations, missing slot if any) | script |
| Active | checkbox | script (your pin in the app when `Manual override` is on, auto-pilot otherwise; top 2 non-overlapping Spiral Abyss teams = 8 chars, expanding to a 3rd non-overlapping 4/4 team = 12 chars once both are `Ready`) |
| Manual override *(M9)* | checkbox | script (your app pin) |

Auto-pilot picks the two teams as a pair (the best combined score with no character in both, stand-ins allowed), so a team can lose its place to a weaker one that fits beside a stronger first team. A team's score adds usage, meta rank, members' tiers, readiness and carry investment, less 4 points per optional stand-in and 8 per required one. Usage points come from the meta's usage figure; a team with none gets points from its rank instead, but never more than any measured team ranked ahead of it (fixed 13 Dec 2026: before, Raiden National at #21 with no figure out-scored Neuvillette Hypercarry at #12 with 0.41%).

**Teams are keyed by their members** (13 Dec 2026). The community calls the same four characters by several names, and the weekly meta's keys changed with them: only 7 of 36 keys survived one Sunday run, so a bench on "Skirk Accessible Freeze" stopped applying once the same team came back as "Skirk Escoffier Freeze Mona". The planner now re-keys every meta team before planning (`with_member_keys` in `planner/recommend.py`): the carry, then the other three alphabetically, with the mode added when it isn't Spiral Abyss, for example `skirk-escoffier-furina-mona`. Names go through the same aliases as character matching, so "Kazuha" and "Kaedehara Kazuha" give one key, and a key over 64 characters is cut to the carry plus a short hash. Two meta teams with the same four characters in the same mode are one team: the better-ranked name is kept. Pins, benches and satisfied marks, the plan's `Team key` and the Notion copy's `Team key` all use these keys. `meta.json` keeps the model's keys; nothing else reads them.

**Auto-pilot keeps its teams until both are built** (13 Dec 2026). Picking the best pair afresh on every plan meant a new meta could swap a team after a day of building it. Now each plan starts from the teams the newest plan was building (`GET /api/plan/lock`, the newest plan's active teams in the `building` state, as that plan had them, re-keyed by members). With no pins, auto-pilot keeps them, in that order, until both are `Ready`; then it picks afresh (and the usual third team can join). A pin still wins. Benching a kept team or marking it satisfied takes it out of the lock, and auto-pilot fills its slot. A kept team the meta no longer lists is kept as the plan had it. If the app can't be reached, that run picks afresh and says so.

Talent levels are base levels: what the talent books raise, what targets mean, and what the calculator expects. A C5 character showing 13 in game has 10 here. Section 4.1 explains how they're worked out.

Ascension is the lowest value consistent with the level, since HoYoLAB doesn't report it. Turn on *Already ascended* in the app when a character sits at a cap level (20, 40, 50, 60, 70 or 80) and has already ascended; the copy shows it as **Ascended at cap**. The planner then counts one more ascension. The calculator only takes a level, so the request starts one level up (80 becomes 81). That drops the ascension materials, but it also drops the EXP for that one level, so EXP books and Mora come out slightly low (at 80: 10 Hero's Wit and about 37,000 Mora, open question 10). Away from a cap the level settles ascension, and the setting is ignored, with a warning on the plan so you can turn it off before the next cap.

**Materials:** one row per material used by any character you're building. Page `icon` is the material's HoYoLAB icon (M7).

| Property | Type | Owner |
|---|---|---|
| Name | title | script |
| HoYo item ID | number | script (upsert key) |
| Type | select | script |
| Source | text (domain, boss or map category) | script |
| Region | select | script |
| Farm days | multi-select | script |
| Resin cost | number | script |
| Spawn points | number | script |
| Map link | URL (harvest route if one exists) | script |
| Needs | relation, the reverse side of Needs.Material | Notion |
| Needed | rollup, sum of Needs quantity | formula |
| Owned | number, from `v3/batch_compute` `num - lack_num`, including craftable lower tiers | script |
| Short by | formula, max(Needed minus Owned, 0) *(matches HoYoLAB `lack_num` in M6+)* | formula |
| Last collected | date, from ticking the pickup in the app | script |
| Back at | formula, Last collected plus respawn hours | formula |

Type is one of Talent book, Weapon material, Local specialty, Common enemy drop, Boss drop, Weekly boss drop, Mora, Character EXP, Crown, Ascension gem, or Unclassified. Farm days use Mon to Sun. Materials no character needs any more stay, and their Needed drops to 0.

**Needs:** the join table. One row per character and material pair.

| Property | Type | Owner |
|---|---|---|
| Key | title, e.g. "Zibai: Glaze Lily" | script |
| Character | relation | script |
| Material | relation | script |
| Quantity | number | script |

A Notion relation can't carry a quantity on its own, and that's why this table exists. The copy changes a character's rows only when their needs have changed, and a character whose calculator request failed keeps the rows it had. Rows that are no longer needed are moved to the trash, not deleted, so they can be restored from Notion.

**Daily Log:** one page per server day.

| Property | Type | Owner |
|---|---|---|
| Title | title, e.g. "Thu 26 Nov" | script |
| Server day | date | script (upsert key, with Kind) |
| Kind | select: Daily, Weekly | script |
| Resin at sync | number | script |
| Resin full at | date and time, shown in Boston time | script |
| Commissions | text, e.g. "2/4" | script |
| Weekly boss discounts left | number | script |
| Synced at | date and time | script |
| Notes | text, never filled by the script | you |

### 6.2 The ownership rule

D1 is the source of truth for everything you set, and Notion, when configured, is a one-way copy of the plan (since M13 stage 5). `run` reads Notion only to find which pages to update. It never plans from a value it reads there.

- **Every property is the script's.** That includes the ones you used to own: `Manual override`, `Building`, `Priority` and the targets on Characters (your app settings when the override is on, auto-pilot's otherwise), `Ascended at cap`, `Active` and `Manual override` on Teams (your pins), and `Last collected` on Materials (your pickup ticks). An edit made in Notion is overwritten by the next run. Make changes in the app.
- **Daily to-dos** for resin runs and overworld pickups are ticked from the app's ticks for that server day. When the app can't be reached, the ticks already in Notion are left as they are. The checklist and weekly to-dos have no tick in the app, so they keep whatever Notion has.
- **Each daily page opens with a callout** saying it's a copy of the plan in the web app and that edits made there are overwritten.
- **What stays yours:** the Daily Log `Notes` property, anything below a build card's divider and anything below a daily page's map. The script never writes there (question 16).
- Formulas and rollups belong to Notion. `init-notion` writes them, and nothing touches them after that.
- A second run with nothing new makes no writes.

### 6.3 Daily page layout

Top to bottom, after the callout saying the page is a copy (section 6.2):

1. **Header:** "Server: Thursday. Next reset 3:00 PM." Resin now, when it fills, and commissions.
2. **Warnings, if any:** expired cookies, unclassified materials, map or meta data served from an old cache.
3. **Checklist:** commissions, spend resin, expeditions, teapot. To-do blocks.
4. **Farm list (M4–M5) → Resin-Efficient Daily Plan (M10):**
   - *M4–M5 (live):* one to-do per short material open today, ordered by priority with day-bound books first and English route links.
   - *M10 upgrade:* replaces `Farm list` with two clear sections:
     - **`Today's Resin Plan` (dynamic today's resin — `current + regen before next reset`, or `~180` estimated fallback when Real-Time Notes fail):** allocates resin in highest-efficiency order with exact run & Condensed Resin (40 resin/run) equivalents and domain callout banners (M7):
       1. **Monday Weekly Boss Discounts:** schedules only discounted weekly bosses (up to 3× 30 resin) whose drops active `Building` characters actually lack (`short_by > 0`), skipping unneeded bosses and deferring >3 needed bosses (rather than scheduling 60-resin clears on Monday).
       2. **Day-Locked & Anytime Guaranteed Upgrades (Tiers 2–3, Two-Pass Fair Allocator):** unifies Tier 2 day-locked domains open today (weapon ascension `Lv → 90` and talent books to stop-points) and Tier 3 anytime upgrades (normal bosses 40 resin, uncoupled ascension gems, and Character EXP/Mora ley lines 20 resin when `short_by > 0`), sorted by `(character_priority, sub_tier_order, intra_tie_breaker)` so a Priority 1 character's boss precedes a Priority 5 character's domain. Pass 1 caps each lead character at `FAIR_PASS1_CHAR_RESIN_CAP = 80` resin (2 boss runs or 4 domain/ley-line runs = 2 Condensed) so multiple active `Building` characters progress together; Pass 2 tops up remaining needed runs in exact priority order. This is the **Balanced** resin mode. In **Finish first team** mode (M14, chosen in the app), steps 2 and 3 become a cascade over the building teams in the order auto-pilot picked them: the first team's guaranteed upgrades in member role order (main DPS first) with no per-character cap, then one artifact domain for that team, then the next team the same way, then anyone not on a building team. Monday's weekly bosses stay first in both modes.
       3. **Artifact Domains (Tier 4, Remaining Resin):** once a character's weapon, ascension, and key talents reach target (`Build status == "Needs Artifacts"`), spend remaining resin on their recommended artifact domain from `data/artifact_domains.yaml`—preferring **shared domains** that upgrade 2+ characters on active `Teams`—until the artifacts are "done for now" (M14: five 5★ pieces, the meta set and meta main stats; ER and stat benchmarks are "perfect later", and a piece that only needs levelling to +20 takes no resin). Unmapped sets warn in `ResinPlan.notes` and are skipped.
     - **`0-Resin Overworld Tasks`:** local specialties (respecting 48h `Back at`) and common enemy drops with `short_by > 0`, paired with English Teyvat Map route links (capped safely to keep the page under Notion's 100-block limit while preserving `Weekly` and `Map`).
5. **Weekly block (server Mondays only):** three to-dos under a "Weekly" heading.
   - "Weekly bosses: 2 of 3 discounts left", followed by the weekly boss drops you're short on and the boss for each (Materials of Type "Weekly boss drop", from the overrides file).
   - "Reputation bounties". HoYoLAB doesn't report them, so it's a plain reminder.
   - "Parametric Transformer: ready" or "back in 5 days", left out if the account has none. HoYoLAB gives the wait in whole days until the last day, so it's shown as a wait, not a clock time that would change on every run.

   Server Monday runs from Sunday 3 PM to Monday 3 PM Boston time in winter (4 PM in summer). The block is part of that day's Daily page, so Monday's page stays Kind Daily. The Weekly option of Kind is unused.
6. **Map:** the official map at `https://act.hoyolab.com/ys/app/interactive-map/index.html?bbs_presentation_style=no_header&lang=en-us#/map/2`. The API can't size an embed (question 2). So if `NOTION_MAP_BLOCK_ID` is set, the page gets a synced copy of that block instead. To set it up, make a synced block once (on the parent page, say), put the map embed inside, size it the way you like, and copy the synced block's ID into `.env`. Every daily page then shows the map at that size. Without it, the script adds a plain embed at Notion's default size.

The farm list skips materials marked Unclassified (they're under warnings instead) and materials with no farm days (Crown of Insight). A local specialty whose "Back at" is still in the future stays on the list, marked with the local time it's back.

**Who owns the page body.** Everything from the top of the page down to the map block is the script's, ticks included where the app has them (section 6.2). Anything you add below the map is yours, and the script never touches it. When `run` copies the same server day again, it compares its blocks with what it would write now:

- Nothing changed: no writes.
- Same blocks in the same order, with different text (resin went up, say): only those blocks are edited in place. A to-do whose tick differs from the app's gets just its `checked` changed; the others keep theirs, since an edit that leaves out `checked` keeps it.
- A block was added or removed (a material came in or is done): the new blocks go in at the top, then the old ones are moved to the trash, so they can be restored. Each to-do takes the app's tick, or else keeps its old one, matched by the text before its colon ("Glaze Lily", "Commissions"). New blocks go in first: if a run stops halfway, the next run finds both sets above the last map block and tidies up.
- No map block on the page (you deleted it): the body is left alone, with a warning.

Blocks you type between the script's blocks count as the script's and go to the trash the next time the layout changes. Put your own blocks below the map.

The farm list is written by the script, not built as a Notion filtered view. A Notion formula would have to compute the server day in your time zone, and that breaks twice a year with daylight saving time. The script already knows the server day (section 7).

## 7. Time model

The Asia server is on UTC+8, with no daylight saving time. It resets daily at 04:00 server time, and the weekly reset is Monday at 04:00 server time. Boston switches between EST and EDT, so on your clock the reset moves:

| | Nov to mid-March (EST) | Mid-March to Nov (EDT) |
|---|---|---|
| Daily reset | 3:00 PM | 4:00 PM |
| Weekly reset | Sunday 3:00 PM | Sunday 4:00 PM |
| Scheduled run (4:10 PM local) | 4:10 PM (21:10 UTC) | 4:10 PM (20:10 UTC) |

Rules:

1. Store and compare everything in UTC or server time. Convert to local time only for display.
2. The server day is the date of (now in UTC+8, minus 4 hours). Domain availability comes from that day's weekday, and Sunday means everything is open.
3. All time logic lives in `clock.py`. Nothing else does date math.
4. Offsets and zones come from config, never from code.

Two consequences to keep in mind. After 3 PM Boston time, the server is already on tomorrow, so at 5 PM on a Wednesday the Monday/Thursday books are the ones up. And Sunday's open-everything day runs from Saturday 3 PM to Sunday 3 PM on your clock.

`clock.py` exposes a `Clock`, built once from config, with `server_day()`, `next_reset_local()`, `is_server_monday()` and `to_local(dt)` (plus `next_reset_utc()`, which the others use). Each method takes an optional timezone-aware `now`, so tests pin the instant without a time-freezing library. Naive datetimes are rejected.

## 8. Flows

`run` plans the whole day in memory. It reads HoYoLAB, the map, Project Amber, `meta.json` and your settings from the web app, works the plan out in `planner/`, and writes `snapshot.json`, which it then pushes to the web app. Nothing is read from Notion to plan. When Notion is set up, the plan is then copied there (step 8). Every source it reads is re-read on the next run, so a run that fails halfway leaves nothing to clean up: the next one starts from scratch.

**`refresh-map`** (inside every `run`): fetch `map/info`. If `map_version` changed, fetch the label tree, `game_item` and area labels into a new cache folder. Otherwise keep the existing cache.

**`run`**, in order:

1. **Data files.** Load `data/artifact_domains.yaml`, `domain_schedule.yaml` and `material_overrides.yaml`. A bad file stops the run before any request.
2. **Map.** As `refresh-map`. A failure leaves materials without map links.
3. **Roster.** Fetch characters from HoYoLAB, normalized into models. Then load Project Amber (`AmbrData`), warning when it comes from an old cache.
4. **Settings.** `GET /api/settings` on the `WEB_INGEST_URL` host, with `WEB_INGEST_TOKEN` as a Bearer token (`src/gplanner/web/settings.py`). A good answer is saved to `.cache/settings/latest.json`. With the app unreachable or answering as the read-only demo, the run uses that copy and says so on the plan; with no copy either, it plans on auto-pilot alone. Without `WEB_INGEST_URL` there are no settings to read, which is a note, not a warning.
5. **Recommend.** Load `meta.json` (`META_FILE`, `META_URL`, local `meta-n8n/output/meta.json`, or cache fallback). Pure `planner/recommend.py` matches it against the roster. Characters with *Set this build myself* on are passed in as manual overrides, and pinned teams as forced active or benched (`planner/inputs.py`). The ranking, playability gate, two-team optimisation, third-team expansion, artifact and stop-point checks and auto-pilot targets are as before (Building, Priority, Target level from `stop_points.target_level`, talent 8–9 targets). A team is built around its main DPS, so the `On-Field DPS` slot is never filled by a stand-in. After the active teams are picked, three kinds of team are left out of the plan: one whose main DPS you don't own, one with a required slot nobody can fill, and a weaker version, meaning a team with a required slot missing or held by a stand-in when another team with the same main DPS is stronger on your account. Active and pinned teams always stay, and every team still counts when working out each character's role. Each team also gets `account_potential` (0–100): how much of its full strength your account reaches once levels, talents and artifacts are done. Only what money and luck decide counts: key constellations you lack (C1 and C2 cost most), whether the equipped weapon is first, further down or off the meta list, its refinement, and stand-ins (required slots count less). The main DPS weighs 40%, the other three 20% each. Meta rank only sets a light ceiling on top (1% per rank, at least 70%), because it's measured on accounts with every constellation and refinement; "stronger" above means that ceiling times `account_potential`. The weights are judgment calls, not damage figures (section 17 has the simulator idea). The artifact check names the main stat to swap to (`Fix Sands to ER`) and drops ER stat benchmarks, which the ER target already covers. Without meta data configured this step is skipped and only characters you set by hand are built; meta that's configured but unreadable is a failure.
6. **Needs.** `planner/inputs.py` turns the plan and your settings into build targets: your own building, priority and targets when the override is on (a blank target still means no change), auto-pilot's otherwise. *Already ascended* always applies, but only at a cap level, with a warning elsewhere. The equipped weapon comes from the roster with a level 90 target; a `< 3★` placeholder skips weapon costing with a note. Costs come from HoYoLAB (`v3/batch_compute` when available, with live inventory, or per-character `v2/compute` cached in `.cache/calculator/`). Each material is classified (section 5). Its shortage is what all builds need minus what you own (0 when unknown), and a local specialty you ticked in the app gets `back_at` from that collection plus `SPECIALTY_RESPAWN_HOURS`, worked out by `Clock.respawn_at`.
7. **Plan.** Fetch Real-Time Notes (`autoauth=False`) and the exploration numbers (`get_partial_genshin_user`; a failure is only a warning on the plan). Compare the exploration numbers with the last run's copy in `.cache/exploration/latest.json` (`planner/exploration.py`), and save the new ones there unless it's a dry run. Read `guides.json` from `GUIDES_FILE`, or from `meta-n8n/output/guides.json` when that's there (`src/gplanner/guides.py`), and add its matches to the snapshot as `guides`; a missing default file says nothing, and a named or broken one is a warning. Build `Today's Resin Plan` and `0-Resin Overworld Tasks` (section 6.3) from the in-memory characters, materials, needs and teams, and write `snapshot.json` atomically (unless `--no-snapshot` or `--dry-run`). Then push it to `POST /api/ingest` when `WEB_INGEST_URL` is set (unless `--no-ingest`).
8. **Notion** (`src/gplanner/notion/mirror.py`). Only with `NOTION_TOKEN` and the Characters, Materials, Needs and Daily Log IDs set, and not with `--no-notion`; a token without the IDs gets a warning to run `init-notion`, and no `NOTION_TOKEN` means no Notion request at all. It runs after the snapshot is written and pushed, so a Notion problem can't touch either. It reads today's ticks with `GET /api/ticks?day=`, checks the databases, then writes the same in-memory plan with the existing writers: the roster (creating pages for new characters), each character's plan properties and Teams (skipped with a note when `NOTION_DS_TEAMS` isn't set), build cards, Materials and Needs (a character whose calculator request failed keeps its Needs rows), and the day's page with its copy callout and ticks. It prints how many pages it created and updated. Any failure is a warning, never a failed run.

A step that fails is reported and the run goes on, and the plan lists each failed or skipped step under its warnings (section 11). App-settings problems, Project Amber or meta coming from an old cache, a map fallback and *Already ascended* away from a cap also go on the plan; ordinary warnings, such as an unclassified material, go to the log only. Each warning is printed once. The exit code is non-zero if any step failed or the cookies were rejected, so Task Scheduler's "Last Run Result" shows it. `run` appends everything it prints to `logs/run.log`, starting with a line giving the local and UTC time and the server day, and ending with "run finished" or what went wrong. `--log-file` picks another file and `--no-log` keeps none; `--snapshot-file` picks another snapshot path and `--no-snapshot` skips `snapshot.json`. `--no-notion` skips the Notion copy.

`--dry-run` plans and prints but writes and pushes nothing. With Notion set up it still reads Notion and prints what the copy would create and update. The local caches in `.cache/` still fill, since they hold only public map, Amber and meta data, calculator answers and a copy of your own settings. `refresh-map --dry-run` only checks the map version.

`init-notion` creates and checks the five Notion databases for that copy.

*History.* Until 9 Dec 2026 the planner kept its working state in Notion: `sync-roster`, `recommend`, `sync-needs` and `daily` each read and wrote Notion, and `run` chained them. The first real runs (28 Nov and 4 Dec 2026) verified that flow against the live account, including calculator quantities matching the game's cost tables. Those commands were removed when `run` moved to planning in memory; `tests/fixtures/parity/notion_run.json` records what the Notion-based run produced on the test fixtures, and `test_run_matches_the_recorded_notion_based_run` checks the in-memory run against it.

## 9. Repo layout

```
leyline/
├── meta-n8n/
│   ├── .env.example
│   ├── Dockerfile
│   ├── README.md
│   ├── docker-compose.yml
│   ├── guides-match/          # Code node sources for guides-match.json, and build.py
│   ├── output/
│   │   ├── .gitkeep
│   │   └── meta.json
│   ├── schema/
│   │   ├── guides.schema.json
│   │   └── meta.schema.json
│   └── workflows/
│       ├── guides-match.json  # built from guides-match/
│       └── weekly-meta.json
├── src/gplanner/
│   ├── cli.py
│   ├── config.py
│   ├── models.py
│   ├── clock.py
│   ├── exploration_cache.py
│   ├── guides.py
│   ├── ambr/
│   │   └── client.py
│   ├── hoyolab/
│   │   ├── client.py
│   │   ├── map.py
│   │   └── cost_cache.py
│   ├── meta/
│   │   ├── __init__.py
│   │   ├── client.py
│   │   └── schema.py
│   ├── notion/                 # the optional one-way copy
│   │   ├── build_card.py
│   │   ├── client.py
│   │   ├── daily.py
│   │   ├── mirror.py
│   │   ├── needs.py
│   │   ├── props.py
│   │   ├── recommend.py
│   │   ├── repo.py
│   │   └── schema.py
│   ├── planner/
│   │   ├── build_card.py
│   │   ├── classify.py
│   │   ├── daily.py
│   │   ├── exploration.py
│   │   ├── guide_status.py
│   │   ├── inputs.py
│   │   ├── keys.py
│   │   ├── needs.py
│   │   ├── recommend.py
│   │   ├── resin.py
│   │   └── snapshot.py
│   └── web/
│       ├── __init__.py
│       ├── client.py
│       └── settings.py
├── data/
│   ├── artifact_domains.yaml
│   ├── domain_schedule.yaml
│   └── material_overrides.yaml
├── tools/
│   ├── har_summary.py
│   └── schedule_windows.ps1
├── web/                        # the interface: React + Vite + Hono Workers app (D1, R2, migrations)
├── extension/                  # Chrome extension: reads KyoStinV playlists and watch pages for the Explore page
├── docs/
│   ├── DESIGN.md
│   ├── endpoints.md
│   ├── exploration-plan.md
│   └── research/
│       └── exploration-tracking.md
├── tests/
│   ├── fixtures/
│   ├── test_ambr.py
│   ├── test_artifact_domains.py
│   ├── test_build_card.py
│   ├── test_classify.py
│   ├── test_cli.py
│   ├── test_clock.py
│   ├── test_config.py
│   ├── test_daily.py
│   ├── test_exploration.py
│   ├── test_guide_status.py
│   ├── test_guides.py
│   ├── test_guides_workflow.py
│   ├── test_hoyolab_client.py
│   ├── test_inputs.py
│   ├── test_live_hoyolab.py
│   ├── test_live_needs.py
│   ├── test_map.py
│   ├── test_meta.py
│   ├── test_meta_regressions.py
│   ├── test_meta_workflow.py
│   ├── test_models.py
│   ├── test_needs.py
│   ├── test_network_guard.py
│   ├── test_notion_daily.py
│   ├── test_notion_mirror.py
│   ├── test_notion_needs.py
│   ├── test_notion_props.py
│   ├── test_notion_recommend.py
│   ├── test_notion_repo.py
│   ├── test_notion_schema.py
│   ├── test_recommend.py
│   ├── test_remediation_acceptance.py
│   ├── test_resin.py
│   ├── test_snapshot.py
│   ├── test_web_ingest.py
│   ├── test_web_settings.py
│   ├── conftest.py
│   └── fake_notion.py
├── .github/workflows/
│   └── ci.yml
├── .env.example
├── .gitignore
├── pyproject.toml
└── README.md
```

## 10. Config and secrets

`.env`, never committed. `.env.example` is committed with every key blank:

```
HOYOLAB_LTUID_V2=
HOYOLAB_LTOKEN_V2=
HOYOLAB_LTMID_V2=
GENSHIN_UID=
NOTION_TOKEN=
NOTION_PARENT_PAGE_ID=
NOTION_DS_CHARACTERS=
NOTION_DS_MATERIALS=
NOTION_DS_NEEDS=
NOTION_DS_DAILY=
NOTION_DS_TEAMS=
NOTION_MAP_BLOCK_ID=
META_URL=
META_TOKEN=
META_FILE=
GUIDES_FILE=
SNAPSHOT_FILE=
WEB_INGEST_URL=
WEB_INGEST_TOKEN=
CF_ACCESS_CLIENT_ID=
CF_ACCESS_CLIENT_SECRET=
LOCAL_TZ=America/New_York
SERVER_UTC_OFFSET=8
RESET_HOUR=4
SPECIALTY_RESPAWN_HOURS=48
```

Only the HoYoLAB keys and `GENSHIN_UID` are needed to plan. `WEB_INGEST_URL` and `WEB_INGEST_TOKEN` connect the run to the web app, which is where the plan shows up and where your settings come from; without them the run still writes `snapshot.json`, on auto-pilot alone. Every `NOTION_*` key is optional, and with `NOTION_TOKEN` unset the run makes no Notion request at all.

For the Notion copy, `NOTION_PARENT_PAGE_ID` is the page the databases are created under (`Characters`, `Materials`, `Needs`, `Daily Log`, plus `Teams` in M9). Connect the integration to it before running `init-notion`. The `NOTION_DS_*` keys hold data source IDs, not database IDs. Under Notion API 2025-09-03 a database is a container, and pages, queries and relations all address its data source. `init-notion` writes each ID as soon as that database exists. If a run stops partway, the next run picks up where it left off instead of creating duplicates.

`META_URL` and `META_TOKEN` (M8) point to the Cloudflare Worker endpoint serving raw `meta.json` from R2 (`GET /api/meta.json`; `Authorization: Bearer <META_TOKEN>` when `META_TOKEN` is set on the Worker, with `meta_token` excluded from `repr` and redacted from errors). On the upload side, `meta-n8n` `PUT`s `meta.json` to `/api/meta/upload` (or `POST`/`PUT /api/meta`) with `META_R2_UPLOAD_TOKEN` (falling back to `WEB_INGEST_TOKEN` if unset). `META_FILE` is an optional local path override for offline development or manual snapshots; when set in `.env`, relative paths resolve against the project root, while `gplanner sync-meta --file PATH` resolves relative to the current working directory. When both `META_FILE` and `META_URL` are unset, `gplanner` automatically falls back to `meta-n8n/output/meta.json` if present (emitting no warning) before falling back to `.cache/meta/`. Validated snapshots are cached atomically under `.cache/meta/<version>/meta.json`. Local Compose credentials for the n8n pipeline live separately in `meta-n8n/.env` (uncommitted).

`SNAPSHOT_FILE` (M10) is an optional local path for the structured `snapshot.json` export produced by `gplanner run`, defaulting to `out/snapshot.json` in the project folder. When set in `.env`, relative paths resolve against the project root, while `--snapshot-file PATH` resolves relative to the current working directory (`--no-snapshot` skips writing it). The file never contains cookies, tokens, or `GENSHIN_UID`.

`WEB_INGEST_URL` and `WEB_INGEST_TOKEN` (M11a) connect the run to the web app (`src/gplanner/web/`). When `WEB_INGEST_URL` is set (bare origin or explicit `/api/ingest` path), `gplanner run` automatically pushes `snapshot.json` to `POST /api/ingest` after writing it locally (skipping on `--no-ingest`, `--no-snapshot`, or `--dry-run`, and emitting a non-fatal warning if the sink fails). The same host serves your settings to the run (`GET /api/settings`, section 8). `gplanner push-web [--file PATH | --snapshot-file PATH] [--dry-run]` pushes a local snapshot standalone. `WEB_INGEST_TOKEN` is sent as `Authorization: Bearer <WEB_INGEST_TOKEN>`, excluded from `Settings.__repr__`, and redacted from error messages and logs.

`GUIDES_SYNC_TOKEN` (M15, Worker secret only, in `web/.dev.vars` locally) is the Bearer token the Leyline extension sends to `POST /api/guides/sync`. It's separate from `WEB_INGEST_TOKEN` because it lives in the browser, and it can only write what a YouTube page showed: playlist videos, watch positions, descriptions and chapters. Without it the sync route answers `503`. The `guides-match` workflow uses the same token (in `meta-n8n/.env`) to read `GET /api/guides/videos`. `GUIDES_FILE` (M15, optional) names the `guides.json` that workflow wrote; unset, `gplanner run` uses `meta-n8n/output/guides.json` when it exists.

Once n8n runs on the VM (M11b), guides.json goes through the app instead. `GUIDES_PUBLISH_MODE` (`local`, `r2_worker` or `both`, default `local`) makes the workflow `PUT` it to `/api/guides/matches` (Bearer `META_R2_UPLOAD_TOKEN`, n8n's Access service token, no redirects). The Worker checks it as strictly as `src/gplanner/guides.py` does and stores `guides/latest.json` plus a dated copy in R2. The VM uses `both`, because the next run reuses earlier LLM answers from the local copy. `GUIDES_URL` points gplanner at `GET /api/guides/matches` (Bearer `META_TOKEN` when set, plus the Access service token). It wins over `GUIDES_FILE`, and each good copy is saved to `.cache/guides/latest.json`. When the app can't be reached, sends a broken file or Access refuses the token, the run uses that copy with a warning. Both routes give nothing on the demo host.

**Calculator relay (M11b phase 3).** HoYoLAB's public calculator refuses Google Cloud but answers Cloudflare (section 15, question 18), so the Worker forwards exactly three of its cookie-free calls for the planner: `POST /api/calculator/compute` (`v2/compute`, one character), `POST /api/calculator/batch-compute` (`v3/batch_compute`, up to 120 characters) and `GET /api/calculator/avatar-skills?avatar_id=` (`v1/avatarSkill/list`, the talent group IDs, with `element_attr_id` for the Traveler). Each needs Bearer `WEB_INGEST_TOKEN` and the `planner` or `pc` service token. Bodies are checked field by field (IDs, levels 1 to 100, talents 1 to 15 and at most four, target not below current) and unknown fields are refused; `uid` and `region` are refused by name, because they would ask for an account's inventory. The Worker sets `lang` to `en-us`, sends the calculator's Referer and no cookies, waits up to 20 seconds and reads at most 4 MB. It returns the calculator's `{retcode, message, data}` as is, so a calculator error reaches the planner as an answer; no answer at all (timeout, HTTP error, not JSON, no retcode) is a `502`. Nothing goes out from the demo host.

**Source relay (M11b).** Game8 challenges Google Cloud addresses but serves Cloudflare (section 15, question 19), so the weekly meta on the VM fetches Game8's two pages through `GET /api/sources/:name`. The caller names a source from a fixed list in `web/worker/sources.ts` (`game8-teams`, `game8-tier`) and never passes a URL, so the route reaches nothing else. It needs Bearer `META_R2_UPLOAD_TOKEN` (or `WEB_INGEST_TOKEN`) and the `n8n` service token. The Worker sends a browser User-Agent and nothing of the caller's (no token, no cookies), waits up to 25 seconds and reads at most 6 MB. It returns the page as `text/html`. A bot challenge (`cf-mitigated: challenge` or an `x-amzn-waf-action` header), any status but 200, or a page under 2,000 characters is a `502` with the reason, so n8n reports the source as failed instead of reading a challenge page as the guide. Nothing goes out from the demo host. Prydwen isn't on the list: its Cloudflare check challenges Workers as well.

`avatarSkill/list` gives each talent's `group_id`, `name` and `max_level`, in the game's order (checked 13 Dec 2026). Talents you can level have `max_level` 10; passives and extra abilities such as Ayaka's sprint have 1. So the three levelable talents are the entries with `max_level` above 1: normal attack, skill, burst. The Traveler needs `element_attr_id` (without it the calculator answers `-400005`), and their talents differ by element. Cloudflare's edge refuses Python's default `urllib` User-Agent with a bare `403` before the Worker sees the request, so clients send their own User-Agent (aiohttp's default is accepted).

`CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` (M11b) are gplanner's Cloudflare Access service token for the deployed app. Set both or neither; both are excluded from `repr`. `src/gplanner/web/access.py` sends them as `CF-Access-Client-Id` and `CF-Access-Client-Secret`. They go only to the `WEB_INGEST_URL` host (ingest, settings, ticks), and to `META_URL` when it's that same host. Calls to the app never follow redirects. A redirect (Access's login page) or a `403` becomes one message naming the two settings, and neither value appears in errors. n8n sends the same pair from `meta-n8n/.env` on the meta upload and the guide-video fetch, and the extension keeps its own pair in its options. Each machine gets its own service token.

**Cloudflare Access in the Worker (M11b, `web/worker/access.ts`).** Access in front of the private hostname is the first lock; the Worker checks it again on every `/api/*` request:
- On any host that isn't a demo host, the request needs a valid `Cf-Access-Jwt-Assertion`. Signature, issuer (`ACCESS_TEAM_DOMAIN`), audience (`ACCESS_AUD`) and expiry are checked with `jose` against Access's published keys, RS256 only. A missing or bad token gets `403 {"error":"Forbidden"}` with `X-Leyline-Access: denied`. Without `ACCESS_TEAM_DOMAIN` or `ACCESS_AUD`, every call gets `503`, never a pass.
- A browser login (a token with an `email`) reaches only the app's routes. A service token (a token with a `common_name`) reaches only the route groups `ACCESS_SERVICE_TOKENS` pins it to: `pc` (ingest, settings, ticks, meta.json, guides.json, collections, the plan lock, the calculator relay), `n8n` (meta and guides.json uploads, guide videos, the source relay), `extension` (guide sync) or `planner` (reading the latest collection and the plan lock, and the calculator relay). An unpinned token gets `403`. Bearer tokens still apply behind Access. Every `/api` route must sit in a group, and a test enforces it.
- Local development: the check is skipped only when `ACCESS_DISABLED=1` (in `web/.dev.vars`, never deployed) and the hostname is loopback (`localhost`, `127.0.0.1`, `::1`, `*.localhost`, `host.docker.internal`).
- `wrangler.jsonc` keeps `workers_dev` and `preview_urls` off and serves the Worker on the two custom domains. `ACCESS_TEAM_DOMAIN`, `ACCESS_AUD` and `ACCESS_SERVICE_TOKENS` go in its `vars` once the Access application exists. A config test fails if either URL switch comes back on, or if `ACCESS_DISABLED` or `DEMO_ONLY` lands in the deployed vars.
- The app calls its API through `web/src/lib/api.ts`, which never follows redirects. Access's redirect, a `401` or the Worker's `X-Leyline-Access: denied` mean the week-long session ran out. The app then shows "Your sign-in expired" with a Sign in button that reloads through Access's login, and stops calling the API until the reload.

On the `web/` Worker & Dashboard side (`web/worker/` and `web/src/components/`):
- **D1 & R2 persistence:** `D1_MAX_PAYLOAD_BYTES = 900_000` stores compact `snapshots.payload_json` inline in D1 when `<= 900 KB` and leaves `payload_json = NULL` (serving full payloads from R2) for larger real-account snapshots while staying safely under D1's row/SQL headroom.
- **Meta & Sync Logs:** `GET /api/meta` returns `{ source: "r2" | "snapshot" | "none", meta }` (`"none"` and `null` when neither R2 nor active/demo snapshot holds meta); `POST`/`PUT /api/meta` (and `/api/meta/upload`) records `status: "ok"` and best-effort `status: "error"` rows in `sync_logs` (`source: "api-meta"`), matching `POST /api/ingest`.
- **Web UI (M12, `web/src/app/`, `web/src/pages/`, `web/src/styles/`):** a routed app (react-router data router) built around one question, "what do I do today?". **Today** (`/`) leads with the live server weekday, resin (capped warning), the reset countdown, daily chips (commissions, expeditions, teapot, transformer), then *Spend your resin* run cards, *Free pickups* (split into *Gather*, local specialties with their map routes, and *Enemy drops*, each sorted by how many builds need the item) and *Also open today*. On phones the focus character becomes a head-and-shoulders crop beside the day name, tucked behind the resin plate, and on desktop the art is capped to the copy's height, so the first run sits near the fold. Each run and pickup has a tick. **Roster** (`/roster`, Building/Everyone + element + search kept in the URL) shows official HoYoLAB cutouts (`roster.display_image`) as character tiles; **Character** (`/roster/:charKey`, keyed by HoYo ID) turns `build_check` into a plain-language "N things left" checklist (a passed set check names the meta option the artifacts satisfy from `recommendation.matched_set`, calling it a meta alternative when it isn't the first listed set, and the set line then reads "Best in slot"; snapshots without the field read as before), then talents, weapon (with a note when the equipped weapon isn't one of the meta picks, since auto-pilot levels the weapon you have), artifacts, stats, today's farming and teams. Main stat fixes read "Swap Sands to ER", since a main stat can't be rerolled. **Teams** (`/teams`) features active teams as four full portraits with the slowest build flagged, each with its ready % and, when the snapshot has it, its `account_potential`, and benches the rest. The header counts only teams you can field. A bench row says why the team is benched: who it needs when it can't be fielded (those sort last), which characters an active team already uses, or otherwise its slowest build. **Log** (`/log`) holds the detail that used to lead the page: snapshot facts and warnings, the full materials table and sync history. **Explore** (`/explore`) shows one region at a time on a full-bleed stage, after a Genshin region-showcase layout: the region's HD art fills the screen's width and the window's height, running up behind the floating nav and fading into the page at its foot, with its content aligned to the page column; the name large on the left with a plain sentence on where it stands (percentage, the least explored area, how many are left), three facts (explored, areas left, guides done), and *Next up* with its Resume link when the next video is in this region. The other regions sit beside it as painted cards with arrows (regions your tracked playlists cover first, untouched ones after, those at 100% behind a toggle); picking one changes the stage, and its painting replaces the namecard behind the page. The HD art comes from `npm run art` (`web/scripts/region-art.mjs`), which reads a snapshot's region and area names, takes each one's capture from the Genshin Impact Fandom wiki (up to 3840×2160), trims the game logo off the bottom-right corner, and writes WebP copies with a `manifest.json` to `web/public/art/regions/`: a 720px card for every region and area, and for each region a stage image at up to 3840px plus a 1920px copy, served as a responsive set so 4K screens get the large one. When a region's own capture is under 4K, the stage uses the largest capture among its areas (Natlan from Coatepec Mountain, Nod-Krai from Paha Isle, Snezhnaya from White Birch Snowgrave at 2560px, the best the wiki has for it). The stage art gets a light saturation and contrast lift, and the shading is kept to the corner behind the text and the foot of the stage so the picture stays vivid. That folder is kept out of git (it's HoYoverse's art and the repo is public), so it ships only from a machine that ran the script; the page loads the manifest at run time and falls back to HoYoLAB's ~690px painting (`regions[].background`, kept by `hoyolab/client.py`; older snapshots derive it from the emblem URL), and to the element tint with contour lines where there's neither (HoYoLAB's CDN answers 404 for Natlan and Nod-Krai). Each area in the list gets its own picture tile. Below the stage: the region's areas, least explored first, with offerings above level 0; what comes after the first Next up video; that region's guide playlists by version, grouped under kind headings with done videos tucked away; and *Collected* totals for the whole account. Each region tints the page with its nation's element. On phones the painting heads the page and a card overlaps it with the name, the sentence and the facts, and the region cards scroll sideways under it. The look is "liquid glass" over the focus character's world: the namecard (`cover`) is screen-blended behind the page with an element-coloured aura and dims as you scroll (CSS scroll-driven animation, static fallback); glass panels refract it with an SVG displacement filter in Chromium and fall back to frosted blur elsewhere, and honour `prefers-reduced-transparency` / `prefers-reduced-motion`. Text that sits straight on the namecard (page summaries, the date line, the character page's tags) carries a dark halo, and the backdrop is shaded under the nav, so a bright namecard can't wash it out. Opening a character morphs its art with a same-document View Transition. Fonts are Marcellus (display) and Manrope (UI). When the snapshot is older than its `next_reset_utc`, the reset countdown projects to the next daily reset and the Today page works out the live server day, with a banner naming the day the plan was made for (live data only; the demo never shows it). Runs whose domain is closed on the live server day (from their materials' `farm_days`) are greyed out with the day they reopen, can't be ticked and drop out of the task count, and the daily chips are projected past the reset (commissions back to 0, sent expeditions ready to collect, the transformer counted down from `generated_at`) under a note saying they're worked out from the earlier sync.
- **Daily ticks (M12):** `daily_ticks` (D1 migration `0002`) stores `(server_day, task_key)` for ticked runs (`run:<step key>`) and pickups (`pickup:<item key>`). `GET /api/ticks?day=` lists them and `PUT /api/ticks {day, key, done}` sets or clears one (strict day/key validation, 2 KB body cap). The browser keeps a `localStorage` copy per server day and only talks to the API when the dashboard isn't read-only. When the Notion copy is on, the run ticks the matching to-dos on the daily page from them (section 6.2). Each tick keeps its `done_at`: `GET /api/ticks` and the `PUT` answer return them as `done_at` (key to time), and the browser keeps them too (an older local copy holding `true` reads as "time unknown"). **A ticked run comes off the resin counter** (13 Dec 2026). The plan's `notes.read_at_utc` says when HoYoLAB's resin was read (the collection's time, or the run's when it read HoYoLAB itself; older snapshots fall back to the plan's time). A run ticked after that isn't in the plan's resin yet, so the app replays resin from the plan: one back every 8 minutes up to the cap, each such run's resin taken off at the time it was ticked (the 8-minute timer stands still at the cap and restarts at a spend from full), then on to now. The refill time moves with it. A newer reading includes the spend and is newer than the tick, so nothing comes off twice, and unticking gives the resin back. The planner itself doesn't read ticks: it plans from the last reading.
- **User settings (M13 stage 1):** D1 migration `0003` adds `character_settings`, `team_settings` and `material_collections` (section 16, M13 plan). `GET /api/settings` lists them, and `GET /api/dashboard` includes them as `settings` (empty on the demo). `PUT /api/settings/characters/:hoyoId`, `PUT /api/settings/teams/:teamKey` and `PUT /api/collections` write one row each (strict validation, 2 KB body cap, `null` clears a collection), and the Bearer-protected `PUT /api/settings` upserts a bulk import of up to 300 rows per list, rejecting duplicates. The Character page's *Build settings* panel ("Set this build myself", then Building, a priority number, level and talent targets; "Already ascended at level N" only at a cap level) saves with a Save button, and the Teams page pins each team Auto, Keep active, Keep benched or Satisfied. Saves are optimistic and roll back with a message if the Worker refuses. M14 adds `team_settings.satisfied` (migration `0004`, optional in the body so older clients still save) and an `app_preferences` key-value table (migration `0005`) holding `resin_mode`, which `GET /api/settings` returns (default `balanced`) and `PUT /api/settings/resin-mode {resin_mode}` sets.
- **Demo host (M12):** the Worker treats a request as the demo when its hostname starts with `demo.`, is listed (exactly, ignoring case) in the Worker var `DEMO_HOSTS` (comma-separated; `wrangler.jsonc` sets `genshin-demo.projects.sujaysn.dev`), or the Worker var `DEMO_ONLY=1` is set. On the demo host nothing reads live data: `GET /api/dashboard` and `/api/snapshot/latest` always return the bundled `DEMO_SNAPSHOT` without reading D1, `/api/health` reports the bundled snapshot's server day with `has_ingested: false` and no ingest time, `/api/meta` answers from the bundled snapshot's meta (never R2 or D1), `/api/meta.json` answers `404`, `/api/sync-logs` is empty, settings, ticks and guides are empty and `read_only`, and every non-`GET`/`HEAD`/`OPTIONS` `/api/*` request gets `403`. A Worker test seeds live data and calls every `GET` route on the demo host, failing on any live marker, and fails if a new `GET` route isn't in its list. The live dashboard reports `read_only: false`.
- **Exploration guides (M15):** D1 migration `0006` adds `guide_playlists`, `guide_videos` (keyed by playlist and video), `guide_watch` (YouTube's watched bar and the furthest point reached) and `guide_progress` (your own `done`/`not_done`/`skipped`, per video or per oculus chapter). `POST /api/guides/sync` (Bearer `GUIDES_SYNC_TOKEN`, 256 KB cap, strict validation) takes a playlist page (`kind: "playlist"`: videos in order, `complete` when nothing more loads on scroll; only a complete list marks missing videos as removed) or a watch page (`kind: "video"`: description, chapters in order, furthest point, which only ever moves forward). `GET /api/guides/state` lists everything (empty and read-only on the demo host), `PUT /api/guides/progress/:videoId {status, chapter?}` sets or clears your status, and `PUT /api/guides/playlists/:id {tracked}` stops following a playlist. The Explore page's *Guides* section shows each tracked playlist, with kinds from the title, a *Watched* hint (never done on its own), links that open YouTube in the playlist at the furthest point or a chapter's start (`&t=`), and ticks that save optimistically and roll back on failure. Migration `0007` adds `guide_videos.changed_at`, which moves only when a video's title, description or chapters change. `GET /api/guides/videos?since=` (Bearer `GUIDES_SYNC_TOKEN`, empty on the demo host) lists tracked videos with their playlist, region and version for the `guides-match` workflow, optionally only those changed after `since`. With `guides` in the snapshot, the section takes kinds from the matches, groups a quest series' videos under its name, lists videos the workflow couldn't place under *Unsorted* (still tickable), and leaves Archon quests off the list and the counts, since the game tracks those. Each run, `planner/guide_status.py` (pure) works out which videos the account's numbers prove done: oculus routes once the count covers all tracked routes for that element, chest routes whose named sub-areas are at 100%, and a whole playlist's exploration videos (not achievements or local legends) once every area it covers is at 100%. The snapshot carries that as `auto_done` reasons, with oculus progress, the areas each playlist covers and any area names HoYoLAB doesn't list. The app combines it with live ticks and watch positions: your own setting wins, then `auto_done`, then *Watched* with a one-tap *Done?*, and Next up lists up to five videos whose prerequisites are done, all from one playlist: the oldest version with something ready, so an older version is finished before a newer one starts. Chest routes come after its quests. Today shows the first one in a line linking to Explore.

`NOTION_MAP_BLOCK_ID` is optional. It's the ID of a synced block you made that holds the sized map embed (section 6.3). Share its page with the integration.

`.env`, `data/` and `.cache/` are found from the project folder, not the working directory, since a scheduled run can start anywhere. That folder is the nearest one above the installed package with both `pyproject.toml` and `data/`, which is the repo for an editable install or a `.venv` inside it. `GPLANNER_HOME`, set in the process environment (not `.env`, since it says where `.env` is), overrides it.

`.gitignore` includes `.env`, `*.har`, `.cache/`, `logs/`, and any local fixture captures that haven't been scrubbed yet.

The HoYoLAB cookies work like a login. If they ever leak, logging out of HoYoLAB everywhere should invalidate them. Changing the password definitely does.

## 11. Failure handling

The day's plan should get written even when parts of a run fail, with a warning saying what's missing.

| What fails | What happens |
|---|---|
| HoYoLAB cookies expired | Roster and needs skip. The plan is still written, without builds, with a "refresh your cookies" warning. Real-Time Notes aren't asked for again, since they'd fail the same way. Exit code is non-zero. |
| HoYoLAB transient error or rate limit | Up to 3 retries with backoff, then treated as a failure for that step. |
| HoYoLAB captcha challenge (genshin.py's `GEETEST_RETCODES`) | Stop that step and say so. This most likely means the run came from a cloud IP. |
| Any other roster or needs failure (HoYoLAB, the calculator) | `run` reports it, goes on to the next step, and puts it under the plan's warnings. Exit code is non-zero. Ordinary warnings, like a target below the current level, go to the log only. A bad data file stops the run before any request. |
| Web app unreachable when reading settings | Use the last saved copy in `.cache/settings/`, with a warning on the plan. With no copy, plan on auto-pilot alone and say so. The run itself doesn't fail. |
| Map static calls fail | Use the newest cached version. With no cache, farm list items have no map links. |
| Map data shape changed | Same as above, and the error is logged with the endpoint name. |
| `META_URL` / `META_FILE` unreachable or invalid | Degrade to the newest valid `.cache/meta/<version>/meta.json` with a warning (`gplanner sync-meta` exits 0 on old cache, or 1 if no valid cache exists). |
| Weekly n8n workflow LLM or schema check fails | Workflow throws before writing or uploading `meta.json`, leaving the previous snapshot untouched. |
| Notion 429 (copy only) | notion-client waits for the time Notion's Retry-After header says, then retries. |
| Notion property missing or renamed | The copy stops before any write and names the property, as a warning. `init-notion --check` explains how to fix it. The plan, snapshot and push aren't affected. |
| Any other Notion failure (unreachable, an API error part-way) | A warning, never a failed run: the plan and snapshot were already written. The next run copies everything again, and only what differs gets written. |
| App ticks unreadable when copying to Notion | The daily to-dos keep the ticks Notion already has, with a warning. |

## 12. Testing

- **`clock.py`:** frozen times at 2:59 PM and 3:01 PM Boston, both DST switch dates, Saturday afternoon into Sunday, and Sunday afternoon into Monday.
- **`classify.py` and `needs.py`:** fixtures built from real responses with personal data removed. `tools/har_summary.py` helps check the structure first.
- **`daily.py`:** given Materials and a server day, the farm list and page blocks come out as expected.
- **`notion/`:** tested against `tests/fake_notion.py`, an in-memory client that keeps schemas and pages and records every call. It checks idempotency (a second run makes zero writes), that an edit made in Notion is overwritten, and that the roster sync and the plan write only their own properties. It also mimics the API details the docs leave open: Notion's own name for a reverse relation, and a create response without the data source list.
- **The run:** `tests/test_cli.py` drives `gplanner run` end to end with fake HoYoLAB, map, Amber and app settings, and fails on any Notion client unless a test turns the copy on. `tests/test_inputs.py` covers turning your settings into build targets.
- **CI** runs tests and lint only. It never touches live APIs.

## 13. Scheduling

By default you run `gplanner run` yourself whenever you want a fresh plan. A daily run on Windows Task Scheduler is optional: `tools/schedule_windows.ps1` registers one at 4:10 PM local time, `-At` picks another time and `-Unregister` removes it. Nothing else depends on it, so leaving it unregistered changes nothing. The rest of this section describes the task for when it is registered.

Task Scheduler triggers on local time. A fixed 3:05 PM trigger would fire an hour before the reset all through daylight saving time, so the trigger is 4:10 PM, after the reset under both EST (3 PM) and EDT (4 PM). Runs are idempotent, so the extra hour in winter costs nothing. Windows PowerShell's `New-ScheduledTaskTrigger` can write the start time in UTC, which would tick "Synchronize across time zones" and fire at 21:10 UTC all year (5:10 PM in summer). The script overwrites it with the local time and no offset.

The task:

- runs `.venv\Scripts\pythonw.exe -m gplanner.cli run` in the repo folder, so no console window opens. Output goes to `logs/run.log` (section 8), and the exit code shows as "Last Run Result".
- runs only while you're logged on, so no password is stored.
- starts a missed run as soon as the PC is back on (`StartWhenAvailable`). A late run still writes the right page, because the server day comes from the time of the run. `-WakeToRun` also wakes the PC from sleep.
- never starts while another run is going (`MultipleInstances IgnoreNew`), and stops a run after 30 minutes.

GitHub Actions is worth trying once the local run is reliable (`cron: "10 20 * * *"`, secrets stored as repo secrets). The open question is whether HoYoLAB challenges requests from GitHub's IPs. If it does, the run stays local.

## 14. Key decisions

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Storage (M13) | D1 behind the Worker for everything you set, the plan worked out in memory each run, and Notion as an optional one-way copy | Notion as the working database, or two-way sync between Notion and D1 | Until M13 every step read its inputs back from Notion and everything was keyed by page IDs, so an editable app would have meant syncing each setting between two writers. One writer and one source of truth removes that, and the copy still gives Notion pages to anyone who wants them. |
| HoYoLAB access | genshin.py behind an adapter | Own client | Maintained and released monthly. The adapter keeps a break contained. |
| Inventory & shortages (M6) | HoYoLAB `v3/batch_compute` (`uid` + `region`) | Manual `Owned` entry or screen scanner (GOOD) | Verified live on 2 Dec 2026: returns exact `lack_num` (including craftable lower tiers), `drop_day`, bosses, and icons with zero manual entry. |
| Static game DB & visual assets (M6–M7) | `seriaati/ambr` (`gi.yatta.moe`) + HoYoLAB/Enka CDN URLs | Self-hosting images or hand-maintained YAML | All three CDNs load cleanly in Notion with no Referer; patch-cached `ambr` supplies domains, artifact sets, namecard covers, and unowned items. |
| Equipped artifacts (M6) | HoYoLAB `get_genshin_detailed_characters` | Enka.Network (`enka-py`) | HoYoLAB returns full equipped artifacts and stats for all 66 owned characters, not just the 12-character Showcase. |
| Weekly meta pipeline (M8) | Self-hosted n8n: Docker Compose + Postgres locally; a Google Cloud e2-micro with SQLite behind a Cloudflare Tunnel + Access in production (revised 11 Dec 2026, was Cloudflare Containers + Neon) + R2 | Hardcoded YAML or scraping inside local `gplanner` | Decouples messy weekly web/LLM meta aggregation from the deterministic daily Python run; keeps HoYoLAB cookies local; leverages Workers Paid plan and produces a reusable workflow platform. |
| Auto-pilot vs. your settings (M9, M13, M14) | Auto-pilot by default, with *Set this build myself* per character, Auto / Keep active / Keep benched / Satisfied per team, and Balanced or Finish first team resin, set in the app | Pure advisory or silent overwrite | No setup needed to get a plan, and what you set by hand is never replaced by auto-pilot. |
| Team & build defaults (M9) | Progressive 2 Abyss teams → 3rd Stygian Onslaught / Theater team once Ready; Lv 80/90 char (`stop_points.target_level`) & Lv 90 weapon + resin-efficient talents (8–9, skip unused NAs) | Fixed 1/2/3 teams or hardcoded Lv 90 | Balances endgame Spiral Abyss efficiency first, expands automatically for wider endgame modes, respects meta character stop-points, and avoids wasted Normal Attack books. |
| Web App stack (M11) | React + Vite + TypeScript (Cloudflare Vite plugin on Workers) + Hono API + D1 + R2 | Next.js (vinext) or Astro | Fast SPA interactivity for Genshin build cards and live resin simulation with lightweight Hono API routes on Workers. |
| Web App access (M12) | One private app behind Cloudflare Access, plus a separate locked `demo.` host for the portfolio | One public read-only site with Access-gated controls | There is one real user. Splitting hosts keeps real snapshot data, ticks and writes off the public URL entirely, while the demo still shows the full UI on bundled data. |
| Map | Embed the official map, plus 4 small cached calls | Scrape pins, or use an unofficial map | Less code, always current, official data. The cached calls give per-character "where" and route links. |
| Map size on the daily page | Synced copy of a block you size once, plain embed if unset | Daily Log template | The API applies templates asynchronously, with no completion signal short of a webhook, and won't take blocks in the same request (question 2). |
| Farm list & resin plan | Written by the script | Notion filtered view | Correct server day, DST-safe, and resin-budgeted. Notion formulas can't do that cleanly. |
| Domain days | `v3/batch_compute` + `ambr` (`dailyDungeon` preferred for weekday rotations) for Mastery/Forgery; `data/artifact_domains.yaml` for Domain of Blessing | Hand-maintained YAML only | Automatic across Natlan, Nod-Krai, Snezhnaya, and weapon/talent domains (resisting event `drop_day` anomalies), while `artifact_domains.yaml` fills the Domain of Blessing gap cleanly. |
| Scheduler | Local Task Scheduler for HoYoLAB (and the Notion copy); Cloudflare n8n for weekly meta | Everything in cloud | Keeps HoYoLAB cookies off cloud IPs (no Geetest captcha risk) while running weekly public meta scraping in the cloud. |

## 15. Open questions

1. ~~**Embed login.**~~ Resolved on 28 Nov 2026: no. The map page sends no `X-Frame-Options` or CSP `frame-ancestors` header, so Notion can embed it, and the embed works. But on the first live daily page, the embedded map didn't show you logged in. So the embed shows the public map only: pins and routes, without your exploration or marked pins. Exploration by region, if it's wanted, comes from the optional `get_game_exploration_rate` call (section 4.2, and "Later" in section 17). That call needs the cookie check in question 6 first.
2. ~~**Embed size from the API.**~~ Resolved on 28 Nov 2026 from Notion's API reference and the notion-client 3.1.0 source. The API can create pages from a template: `pages.create` takes `template` (`{"type": "default"}` or `{"type": "template_id", ...}`) under a data source, and `data_sources.list_templates` lists them. It doesn't fit here, though:
   - The template is applied asynchronously after the request returns, and the page comes back blank at first.
   - `children` can't be sent in the same request.
   - The only signal that the template has landed is a webhook, which a scheduled local script can't receive.
   - The API can't set an embed's size either. An embed block has only a URL.

   So with a template, the script would create the page, poll until the template appears, and then add its blocks while racing a background job. Instead, the page is created in one request with all its blocks. The map is a synced block copying an original you make once and size (section 6.3). With no original configured, the script adds a plain embed at the default size. The first live run on 28 Nov 2026 confirmed both. The API accepts a synced copy in `pages.create` on version 2025-09-03, and reading the page back showed the copy pointing at the original. The copy also shows the map at the size set on the original.
3. ~~**Material counts.**~~ Resolved on 2 Dec 2026: **yes, directly from HoYoLAB—no screen scanner needed.** Calling `v3/batch_compute` with top-level `uid` and `region` (`os_asia`) flips `has_user_info` to `True` and returns real live shortages (`overall_consume[].lack_num`) plus craftable lower-tier inventory (`available_material`). Live check for Nahida (Lv 80 → 90, Skill 6 → 8) confirmed Mora, Hero's Wit, Nagadus Emerald Gemstone, Quelled Creeper, and Philosophies of Ingenuity all came back `lack_num=0`, while Puppet Strings (`2`), Crystalline Cyst Dust (`14`), and Kalpalata Lotus (`58`) returned exact remaining counts. Moving to `v3/batch_compute` is M6.
4. ~~**Respawn hours.**~~ Resolved: 48. Local specialties respawn 48 hours after you harvest them, not at the daily reset. The map's 72-hour default is the timer for crystal chunk and amethyst nodes. `SPECIALTY_RESPAWN_HOURS` stays at 48, and `init-notion` writes it into the Materials "Back at" formula.
5. ~~**Route links in English.**~~ Resolved on 28 Nov 2026: swapping in `lang=en-us` works. In map version `bd70cde1...`, 113 categories have a route link. Most carry `lang=zh-cn` (a few `zh-tw`) and several `utm_*` tracking parameters. The Valberry route, opened with `lang=en-us` and no `utm_*`, showed the English interface with the route drawn. The map loader rewrites `lang` to `en-us` and drops every `utm_*` parameter. Everything else stays, including the `#/map/2?share_id=...` part that picks the route. sync-needs then updates each Materials "Map link" on its next run.
6. **Cookies for map endpoints.** The capture was sanitized, so we don't yet know which cookies the personal map endpoint needs. Probably the same v2 cookies.
7. ~~**genshin.py method names** for detailed talents and the calculator.~~ Resolved in M1. See section 4.1.
8. ~~**Talent details from the M1 live test.**~~ Resolved by the live run on 25 Nov 2026 (66 characters returned):
   - **Ascension: no field.** The raw `base` keys are `actived_constellation_num, element, fetter, icon, id, image, is_chosen, level, name, rarity, side_icon, weapon, weapon_type`. None holds ascension. Characters at a level cap get the "Ascended at cap" checkbox (section 6.1).
   - **Sprint order: confirmed for Mona.** Her four `skill_type` 1 talents come back as normal, skill, Illusory Torrent (the sprint), burst, so reading the burst as the last one is right. Ayaka isn't on the account, so she hasn't been checked. `skill_type` 3 also appears, meaning unknown. The client ignores it.
   - **Constellation bonuses: included.** Collei at C6 shows 1/8/9 in character detail and 1/5/6 in the calculator, so detail levels include the +3s. The roster agrees: Keqing at C3 is 1/1/4, and Xingqiu at C5 is 1/11/11. Notion stores base levels (section 6.1).
9. ~~**Is the constellation effect text reliable enough to take bonuses off?**~~ Resolved by the live run on 28 Nov 2026: yes. For all 22 C3+ characters on the account, the effect-text base levels matched the calculator exactly. No character needed the calculator fallback. The matches cover bonuses to all three talents: normal attack (Sethos, Valeriy, Freminet), skill (Bennett, Chevreuse, Collei) and burst (Keqing, Rosaria, Xingqiu). They also include the Traveler. Many of these characters are still at base level 1, so the check proves which talent gets the bonus more than it tests high levels. The calculator fallback stays as the safety net.
10. ~~**Does starting one level up work for "Ascended at cap"?**~~ Resolved by the live run on 28 Nov 2026: yes. For Nahida, Lv 81 -> 90 instead of 80 -> 90 dropped exactly the sixth ascension's materials (6 Nagadus Emerald Gemstone, 20 Quelled Creeper, 60 Kalpalata Lotus, 24 Crystalline Cyst Dust), plus 10 Hero's Wit and about 157,000 Mora. That's 120,000 Mora for the ascension and the rest for one level of EXP. So at the 80 cap the undercount is 10 Hero's Wit and about 37,000 Mora. That's small enough to accept. The same run showed that the calculator accepts the request genshin.py builds from a `CostRequest`.
11. ~~**Domain days for Natlan, Nod-Krai and Snezhnaya.**~~ Resolved on 2 Dec 2026 (and finalized for post-Natlan artifact domains on 6 Dec 2026): **yes, automatic from both `v3/batch_compute` and `ambr` for Mastery/Forgery domains, and mapped in `data/artifact_domains.yaml` for Domain of Blessing.** Live `v3/batch_compute` returned `dungeon_calendar: {dungeon_name: "Steeple of Ignorance", drop_day: ["6", "1", "4"]}` (`0=Mon..6=Sun`), plus `MT_MONSTER` / `MT_WEEKLY_DUNGEON` boss names and icons (`classify.py` distinguishes `MT_MONSTER` `112xxx` common enemies from `113xxx` normal bosses and prefers `ambr_domain.days` over event-skewed `drop_days`). Live `gi.yatta.moe/api/v2/en/dailyDungeon` returned all 48 Mastery/Forgery domains across all 8 regions, while omitting Domain of Blessing; `data/artifact_domains.yaml` now includes the 4 verified post-Natlan artifact domains (`Frostladen Machinery`, `Moonchild's Treasures`, `Thorny Crown of the Mountain Wind`, `Inverted Glacier`).
12. ~~**Do external asset CDNs load cleanly inside Notion?**~~ Resolved on 2 Dec 2026: **yes.** All 8 tested URLs across `act-webstatic.hoyoverse.com` (display portrait, weapon, talent, artifact, material), `enka.network/ui` (avatar icon), and `gi.yatta.moe/assets/UI` (avatar icon, namecard banner) returned `HTTP 200 image/png` without a `Referer` header, and a live Notion test page visually confirmed page `icon`, page `cover`, and all 7 inline `image` blocks render cleanly.
13. ~~**Team `Manual override` and LLM `meta.json` edge cases (M9).**~~ Resolved in M9: `Teams` adds the same user-owned `Manual override` checkbox as `Characters` so progressive 2→3 team expansion works on existing `Teams` rows without overwriting pinned active/inactive overrides; `planner/recommend.py` cross-checks `ranked_weapons` against `ambr_data` weapon types (filtering mismatched LLM weapon classes with a warning) and assigns `(8, 8, 8)` / `(1, 8, 8)` fallback targets when a `teams[*].slots` character is absent from `meta.characters`.
14. ~~**The ownership rule after M13.**~~ Resolved on 9 Dec 2026: approved. Once Notion is a mirror you own nothing in it, so every property, including the old user-owned ones and to-do ticks, is written from D1. Section 6.2 and the CLAUDE.md hard rule changed in stage 5: D1 is the source of truth for everything you set, and Notion, when configured, is a one-way copy written from the plan. It's read only to find which pages to update, never to plan.
15. ~~**Standalone `sync-roster`, `recommend`, `sync-needs` and `daily`.**~~ Resolved on 9 Dec 2026: removed in stage 4. Without Notion carrying state between them they can't run on their own and still agree, and `run --dry-run` already prints every step's output, so print-only copies would add code to test without adding anything. `run` is the one pipeline command. `refresh-map`, `refresh-ambr`, `sync-meta`, `push-web`, `init-notion` and the new `migrate-settings` stay.
16. ~~**Notes below a build card's divider.**~~ Resolved on 9 Dec 2026: the mirror stops preserving them in stage 5. Since it isn't certain the cards are empty, the stage 3 import first saves any notes it finds to `out/notion-notes.md` (git-ignored) and lists them, so nothing is lost. *Changed in stage 5:* stage 3 was skipped, so nothing saved those notes, and the copy keeps leaving everything below a card's divider (and below a daily page's map) alone. Deleting them would only lose text, and the copy callout already says where changes belong.
17. ~~**Editing priority in the web.**~~ Resolved on 9 Dec 2026: a number field (1 = first) on the Character page, shown only when `Manual override` is on, matching how `Priority` works in Notion today. A drag-to-reorder list would mix manual and auto-pilot priorities in one list, so it stays a later idea (section 17).
18. ~~**Does HoYoLAB's public calculator answer from Google Cloud?**~~ Resolved on 12 Dec 2026: **no.** The same anonymous `v2/compute` request (`e20200928calculate`, no cookies, the calculator's Referer) returns `retcode 0` with material costs from the PC. From the Compute Engine VM in `us-east1` it returns HTTP 200 with `retcode -502` ("Something went wrong...please retry later") on every try, three tries over about a minute. So the cookie-free planner on the VM can't price build targets itself. **The same request from a Cloudflare Worker works** (checked 12 Dec 2026 with a throwaway `wrangler dev --remote` preview leaving from a Workers address in Boston: `retcode 0` with costs, three tries out of three). So the planner prices targets through the app's Worker, which forwards only the calculator's cookie-free calls (M11b phase 3 plan, section 16). Checked again through the deployed relay on 13 Dec 2026 with the PC's service token: `compute` three times out of three, `batch_compute` without `uid` (`has_user_info: false`, as expected) and `avatarSkill/list` all gave `retcode 0`, in 0.3 to 0.5 seconds each. If HoYoLAB ever refuses Cloudflare too, the fallback is the collector on the PC pricing targets, as `gplanner run` does today.
19. ~~**Do the weekly meta's web sources answer from Google Cloud?**~~ Resolved on 13 Dec 2026: **four of eleven don't.** The first VM-built meta (12 Dec 2026) quietly went without them, because the workflow only fails when every source fails. From the VM, with a browser User-Agent, Prydwen's tier list and character pages return `403` with `cf-mitigated: challenge` (Cloudflare's "Just a moment" page), and Game8's Best Teams and tier list return an empty `202` with `x-amzn-waf-action: challenge` (AWS WAF behind CloudFront). The other seven (genshin.gg twice, KeqingMains, GenshinBuilds, AstraVoy twice, AZA.GG) answer `200`. From the PC all four load (300 KB to 1.2 MB each) with a browser User-Agent, so the block is on Google Cloud's addresses. A throwaway `wrangler dev --remote` preview got both Game8 pages in full (`200`, about 1.1 MB each) and was challenged by Prydwen like the VM. So Game8 goes through the app's source relay (section 10, source relay). Prydwen stays out of the VM's runs; solving its challenge (for example with paid captcha services) was ruled out. Open: whether to fetch Prydwen from the PC before the Sunday run, or drop it.

## 16. Build plan

| Milestone | Status | Delivers | Done when |
|---|---|---|---|
| M0 | Done | Skeleton, config, `clock.py` with tests | Tests pass with no network |
| M1 | Done | HoYoLAB auth, `sync-roster --dry-run` printing your roster | Your real roster prints. This is the riskiest step, so it comes first. |
| M2 | Done | `init-notion`, roster sync writing to Notion | Characters database filled in. A second run makes zero writes. |
| M3 | Done | Calculator, classification, map cache, Materials and Needs | Short-by numbers look right for one character you're building |
| M4 | Done | Daily page with notes, farm list, warnings and map embed | Today's page matches what's actually open in game |
| M5 | Done | Scheduler, weekly block, failure warnings | A week of unattended runs with no duplicate pages |
| M6 | Done | `v3/batch_compute` (`uid`/`region`, live `lack_num`/inventory, `drop_day`, boss/monster sources, weapon costs); full-roster equipped artifacts & live stats; patch-cached `ambr` (`gi.yatta.moe`) adapter | `sync-roster` & `sync-needs` run with zero manual `Owned` counts and auto-classify materials across all regions including Natlan/Nod-Krai/Snezhnaya |
| M7 | Done | Visual Notion workspace: `Characters` avatar `icon` + namecard `cover` + Build Card body (preserving notes below divider); `Materials` icons; `Daily Log` domain banners | Gallery view shows character namecard cards, icons appear across databases, and Nahida's page renders her visual build sheet without touching user notes |
| M8 | Done *(remediated)* | **Local-first n8n meta pipeline (`meta-n8n/`):** Docker Compose (n8n + Postgres) + exportable weekly workflow JSON fetching live v7.2 sources (`genshin.gg` tier-list/teams/builds + `genshin-builds.com/en/teams`) with structured `__NEXT_DATA__`/JSON extraction & semantic checks → clean `meta-n8n/output/meta.json` + strict schema + `gplanner sync-meta --strict` Ambr cross-checks + automatic local fallback (`DEFAULT_LOCAL_META_REL`) *(live Docker/n8n & `sync-meta` verified)* | Local n8n workflow produces a valid `meta.json` with current meta DPS/supports, teams, and build stop-points; `gplanner` validates and caches it cleanly |
| M9 | Done *(remediated, offline verified)* | Pure `planner/recommend.py` matching `meta.json` against owned roster (constellations, weapons, artifacts, missing ER/benchmark flagging, weapon rarity/level readiness, `stop_points.target_level`, `missing_required`/On-Field DPS playability gate); `Teams` database; progressive auto-pilot (2 Abyss teams → 3rd Stygian Onslaught/Theater team once Ready) setting Lv 80/90 char & Lv 90 weapon & resin-efficient talent targets in `Characters` while honoring `Manual override`; post-recommend Build Cards + `gplanner recommend` & `gplanner run` integration *(verified offline via `pytest`, `FakeNotion`, cached `meta.json`/`ambr` regression tests, and `--dry-run` CLI checks)* | System ranks your top buildable meta teams, auto-populates build priorities and stop-points, and never overwrites `Manual override` rows |
| M10 | Done *(remediated, offline verified)* | Pure `planner/resin.py` dynamic daily resin budgeter (`current + regen before reset`, Condensed equivalents; Monday weekly bosses only when drops are lacked → two-pass priority-respecting bounded allocator with `FAIR_PASS1_CHAR_RESIN_CAP = 80` across day-locked domains, bosses, and ley lines → shared artifact domains via `data/artifact_domains.yaml` including post-Natlan domains + 0-resin overworld routes), weapon costing (`v2/compute` & `v3/batch_compute`) + `< 3★` placeholder skip notes, `MT_MONSTER` / `ambr_domain.days` classification fixes, rendered on `Daily Log` (`Today's Resin Plan` & `0-Resin Overworld Tasks`) + pure `planner/snapshot.py` structured `snapshot.json` export wired into `daily` & `run` *(verified offline via `pytest`, `FakeNotion`, and `--dry-run` CLI checks)* | Daily Log shows a complete dynamic-resin run-by-run action plan (with Condensed counts & domain banners) + 0-resin map routes matching today's server day and live shortages |
| M11a | Done *(remediated, local verified)* | **Local Web App, Hono API & `gplanner` Ingest Sink (`web/`, `src/gplanner/web/`):** React + Vite + TypeScript (Cloudflare Vite plugin on Workers) + Hono API + D1 (`D1_MAX_PAYLOAD_BYTES = 900_000`) + R2 running locally (`wrangler`/`vite` dev); visual Genshin build cards (readiness bar, ER/EM-prioritized stats, deterministic sort), meta teams, live reset/resin countdowns & live stale-snapshot detection, interactive resin budgeter (deferred bosses, step notes, icons), materials tracker (`Event / None` & shortage sort), sync logs (including `api-meta` errors), public demo mode, `WEB_INGEST_URL` / `WEB_INGEST_TOKEN` config, `POST /api/ingest` sink from `gplanner daily`/`run` (`--no-ingest`), `gplanner push-web`, and aligned Worker meta routes (`PUT`/`POST /api/meta/upload` & `/api/meta`, raw `GET /api/meta.json`, `GET /api/meta` `"none"` fallback) | Full end-to-end build (`gplanner` + local n8n + Notion + local `web/` app) runs and passes locally with zero cloud deploy yet |
| M11b | **In progress** *(phase 1 deployed: the app on `genshin.projects.sujaysn.dev` behind Access, with the demo; phase 2 code on `feat/n8n-vm`: guides.json through the app, the VM Compose file, bootstrap and runbook, with the VM itself not set up yet)* | **Phased deployment (section 3, revised 11 Dec 2026):** phase 1 puts `web/` on `genshin.projects.sujaysn.dev` behind Access with the demo on `genshin-demo.projects.sujaysn.dev`; phase 2 moves n8n to a Google Cloud e2-micro behind a Tunnel on `n8n.sujaysn.dev`; phase 3 splits gplanner into a cookie-holding collector on the PC and a cookie-free planner on the VM, with Re-plan and Refresh buttons. Replaces the earlier Cloudflare Containers + Neon plan | Phase 1: a full day runs on the private host from the phone, with gplanner and n8n still local, and a request without a valid Access JWT can't read or write anything there. Phase 2: both workflows run on schedule from the VM with nothing open on it. Phase 3: the app re-plans while the PC is off and both buttons work. The demo link goes in the README after phase 3 |
| M12 | Done *(local verified)* | **Web UI overhaul, daily ticks & demo host (`web/`):** routed Today / Roster / Character / Teams / Log pages (section 10), liquid-glass shell over official character art, mobile tab bar, View Transitions, live server-day + projected reset for stale snapshots, `daily_ticks` + `GET`/`PUT /api/ticks`, and a locked demo host (`demo.` hostname or `DEMO_ONLY=1` serves only the bundled demo snapshot, skips D1 reads, and answers `403` to every write) | Today is the landing page and works on phone and desktop with real art; ticks persist per server day in D1; demo host refuses writes; worker + UI tests, typecheck and build pass |
| M13 | Done apart from the live Notion check *(stages 1–2 and 4–6 done, 3 skipped)* | **D1 as the source of truth, Notion as an optional mirror:** settings, collections and ticks live in D1 and are edited in the web app; `gplanner run` reads settings from the Worker and plans in memory with no Notion reads; Notion, when configured, is written one way from the same plan (plan below) | Every setting is edited in the web and stored in D1, the real account's `gplanner run` makes no Notion request with Notion off and matches the last Notion-based run, Notion (when on) mirrors the plan and overwrites edits made there; pytest, ruff, web typecheck, tests and build pass |
| M14 | Done *(local verified)* | **Teams you build together:** why each material is farmed, a build plan per team with Today led by the focus team, Building / Satisfied / Bench team states with locked characters, and a choice of Balanced or Finish-first-team resin (plan below) | Every run and pickup says which character, talent, level or weapon it's for; Today shows the focus team and what it has left; marking a team Satisfied brings in the next team without reusing its characters; Finish first team spends resin DPS first, then the rest of the team, then the second team, with artifacts only after guaranteed materials and stopping at "done for now"; pytest, ruff, web typecheck, tests and build pass |
| M15 | Done *(all five stages merged and run live; automatic done-marking still to be seen on an area at 100%)* | **Exploration tracking:** the account's exploration numbers and an Explore page (stage 1); the Leyline extension (`extension/`) reading KyoStinV's region playlists and watch pages into D1 (`guide_*` tables, migration `0006`), with a checklist, ticks and timed YouTube links on the Explore page (stages 2–3); then LLM matching in n8n and automatic done-marking (stages 4–5). Full plan: `docs/exploration-plan.md` | Stage 1: a run puts regions, sub-areas, oculi and chests in the snapshot, the Explore page shows them with changes since the last run, and an exploration failure is only a warning. Stages 2–3: opening a region playlist fills in all its videos, ticks survive a reload, oculus ranges link to their start, the furthest point updates while watching, malformed syncs get `400` and the demo host `403`. The rest: the plan's "Done when" column. |

### M13 plan: D1 as the source of truth

**Why.** The web app is now the only interface in use, but gplanner still uses Notion as its working database. `recommend` writes `Building`, `Priority` and targets into `Characters`; `sync-needs` reads them back to cost materials and writes `Materials` and `Needs`; `daily` reads all three back to build the plan and `snapshot.json`. Everything is keyed by Notion page IDs, down to the web's pickup tick keys (`pickup:<page id>`). Making the web two-way on top of that would mean syncing every user setting between two writers. M13 removes the problem instead: D1, behind the Worker, holds everything that starts with you; gplanner plans in memory from HoYoLAB, Amber, `meta.json` and those settings; and Notion, if configured, is written one way from the same plan and never read.

```mermaid
flowchart LR
    app["Web app"] --> worker["Worker"]
    worker <--> d1[("D1: settings, collections,<br/>ticks, snapshots")]
    src[("HoYoLAB, Amber, meta.json")] --> run["gplanner run<br/>(plans in memory)"]
    worker -->|"GET /api/settings"| run
    run -->|"POST /api/ingest"| worker
    run -.->|"optional, one way"| notion[("Notion mirror")]
```

**What moves where.**

| Lives in Notion today | After M13 |
|---|---|
| `Manual override`, `Building`, `Priority`, `Target level`, `Target Normal / Skill / Burst` (Characters) | D1 `character_settings`, edited on the Character page |
| `Ascended at cap` (Characters) | D1 `character_settings` |
| `Manual override`, `Active` (Teams) | D1 `team_settings`, pinned on the Teams page |
| `Last collected` and the `Back at` formula (Materials) | D1 `material_collections`, set by ticking a Gather pickup; `back_at` worked out in `clock.py` from `SPECIALTY_RESPAWN_HOURS` |
| `Needs` rows (per-character quantities) | Computed in memory each run and exported as `characters[].needs` in the snapshot |
| Characters, Teams, Materials and Daily Log pages | Computed in memory each run; the pages become a mirror |
| Notes below a build card's divider | Not carried over (question 16) |

**Stages.** One branch, `m13-d1-source-of-truth`, with a commit or two per stage. Every stage leaves tests, ruff, typecheck and build green and the app working, so the milestone can pause between any two stages.

1. **Settings in D1 (Worker and web only, gplanner untouched).** *Done 9 Dec 2026.* Until stage 4, gplanner still plans from Notion, so the app says a saved setting doesn't change the plan yet; `PLANNER_READS_APP_SETTINGS` in `web/src/lib/settings.ts` flips that wording when the switch-over lands.
   - Migration `0003`: `character_settings` (keyed by HoYo ID: `manual_override`, `building`, `priority`, `target_level`, `target_normal`, `target_skill`, `target_burst`, `ascended_at_cap`, `updated_at`), `team_settings` (keyed by team key: `manual_override`, `active`, `updated_at`), `material_collections` (keyed by `item:<HoYo item ID>`, or `name:<lowercased name>` when there's no ID: `collected_at`).
   - Worker: `GET /api/settings`, `PUT /api/settings/characters/:hoyoId`, `PUT /api/settings/teams/:key` and `PUT /api/collections`, with the same strict validation and 2 KB body cap as ticks, plus a Bearer-protected bulk `PUT /api/settings` for the stage 3 import. `GET /api/dashboard` includes the settings. The demo host keeps refusing every write and serves empty settings.
   - Web: a Build settings panel on the Character page (`Building` and `Manual override` toggles; a priority number, level and talent steppers once override is on (question 17); `Ascended at cap` only at a cap level) and pin controls on the Teams page. Saves are optimistic like ticks, with a note that a change shapes the plan from the next `gplanner run`, since the Worker can't re-plan.
   - Done when: settings survive a reload in local D1, malformed writes get `400`, and the demo host answers `403`.
2. **A snapshot that doesn't need Notion IDs.** *Done 9 Dec 2026.*
   - Materials and overworld tasks carry `item_key`: `item:<HoYo item ID>`, or `name:<trimmed, lowercased, printable name>` (at most 128 characters) when there's no ID. `material_key()` in `planner/snapshot.py` and `web/src/lib/materialKey.ts` build the same key; the Worker fills it in when an older snapshot leaves it out. Pickup ticks are `pickup:<item key>`, so the current day's pickup ticks reset once. `page_id` fields stay but may be `null`.
   - The snapshot gains `characters[].needs` (`item_key`, `item_id`, `name`, `quantity` summed per material, `material_short_by`; sorted by shortage) and a top-level `respawn_hours` from `SPECIALTY_RESPAWN_HOURS`.
   - *Changed from the plan:* no `materials[].collected_at`. Collections live in D1, which gplanner doesn't read until stage 4, so the web works out the respawn time itself: the later of the snapshot's `back_at_utc` and the D1 `collected_at` plus `respawn_hours`, shown only while it's still in the future. Stage 4 moves this into `clock.py` once the planner reads collections.
   - Web: ticking a local specialty also records the collection with `PUT /api/collections`, and unticking clears it. Enemy drops and other pickups don't restart a timer, so they don't record one. The Character page lists what each build still needs, with the overall shortage.
   - Done when: the web renders fully from a snapshot whose `page_id`s are all `null`.
3. **One-time import from Notion.** *Skipped 9 Dec 2026: nothing in Notion was ever set by hand, so every value there is auto-pilot output that the planner works out again each run, and there are no notes below a divider to keep. The Bearer-protected bulk `PUT /api/settings` stays, for restoring a settings backup.* The original plan was: `gplanner migrate-settings [--dry-run]` reads `Manual override`, `Building`, `Priority`, targets and `Ascended at cap` from Characters, `Manual override` and `Active` from Teams, and `Last collected` from Materials, then sends them to the bulk endpoint. Only values you actually set are imported: auto-pilot values on rows without `Manual override` are skipped. Any notes found below a build card's divider are saved to `out/notion-notes.md` first (question 16). Done when: a dry run lists every setting it found, a real run makes `GET /api/settings` match Notion, and a second run changes nothing.
4. **gplanner plans in memory and reads settings from the Worker.** *Done 9 Dec 2026 (`planner/inputs.py`, `web/settings.py`, the new `run` in section 8).* Live check on the real account, 9 Dec, against the last Notion-based snapshot from 8 Dec (same meta version and roster): all 66 characters matched on building, priority, targets and build status; the 19 teams matched, including the two active ones and their readiness; every material in both matched on shortage, type, source, region and farm days; the 9 free pickups matched. The resin runs differed only by the day's domain rotation. The old snapshot predates `characters[].needs`, so needs were checked through the shortages they add up to.
   - *Changed from the plan:* the parity recording comes from the Notion-based run on the test fixtures (`tests/fixtures/parity/notion_run.json`, recorded before the old commands were removed), not from a recording of the real account, so it needs no scrubbing and stays reproducible. It covers builds, priorities, targets, build status, team activity and readiness, needs and material classification. Shortages and the resin plan aren't in it, because the fake Notion never computed the `Short by` formula; the in-memory shortage is that formula (needed minus owned), unit-tested in `tests/test_inputs.py`, and the resin planner itself is unchanged. The real-account comparison is the live check: a `gplanner run --no-ingest --snapshot-file out/snapshot-new.json` set against the last Notion-based `out/snapshot.json`.
   - Two differences from the Notion-based run, both intended: a need of 0 gets no row, and `materials` lists only what current builds need, where Notion kept every material it had ever seen.
   - `src/gplanner/web/` gains `fetch_settings` (Bearer `WEB_INGEST_TOKEN`, retries, cached to `.cache/settings/latest.json`). With the Worker down it uses the cache and warns; with no cache either it runs auto-pilot only and says so on the snapshot (section 11).
   - The override merging now in `notion/recommend.py` and `notion/needs.py` moves into pure `planner/` code keyed by HoYo ID.
   - `run` becomes roster, then recommend (with settings), build targets, costs, classify, needs, resin plan, snapshot and ingest, with no Notion reads. `sync-roster`, `recommend`, `sync-needs` and `daily` are removed (question 15).
   - Before `run` switches over, a parity test built from a scrubbed recording of a real run checks that the in-memory pipeline reproduces that run's teams, targets, shortages and resin plan.
   - `PLANNER_READS_APP_SETTINGS` in `web/src/lib/settings.ts` is set to `true` in the same commit that switches `run` over. *Done by removing the flag: the app now always says a saved change applies from the next run.*
   - The planner reads D1 collections too and works out each specialty's `back_at_utc` in `clock.py`; the web keeps its own merge only as a fallback for collections made after the last run.
   - Done when: offline tests cover the whole pipeline without `FakeNotion`, the network-guard test sees no Notion request with Notion off, and a live `gplanner run` on the real account matches the last Notion-based run.
5. **Notion as an optional one-way mirror.** *Done 9 Dec 2026 (`notion/mirror.py`, step 8 in section 8), verified offline; the live check with Notion on is still to do.* Offline, `tests/test_cli.py` runs `gplanner run` against the fake Notion: the first run creates every page, a second run makes no writes, an edit to `Building` or `Target level` is put back, app ticks tick and untick the daily to-dos, `--dry-run` and `--no-notion` write nothing, and a broken schema is only a warning. With Notion off, the run fixture fails the test on any Notion client.
   - *Changed from the plan:* blocks below a build card's divider and a daily page's map are still left alone (question 16). The Daily Log `Notes` property stays yours too. Tick keys are built in `planner/keys.py` (`run:<step key>`, `pickup:<item key>`), which `material_key` moved into.
   - The mirror runs only when `NOTION_TOKEN` and the data source IDs are set; `--no-notion` skips it. The existing writers take the in-memory models. Every Notion property becomes script-owned: settings are written from D1, daily to-dos are ticked from D1 ticks, and each daily page opens with a callout saying it's a mirror and changes belong in the app. A mirror failure is a warning on the run, never a failed run.
   - Section 6.2 and the CLAUDE.md ownership rule are rewritten in this stage's commit (question 14).
   - Done when: with Notion on, pages look as they do today and an edit made in Notion is overwritten by the next run; with Notion off, a run makes no Notion request.
6. **Docs and cleanup.** *Done 9 Dec 2026.* Sections 1–3, 6, 8, 10, 11 and 14 rewritten for "the web app is the interface, D1 is the source of truth"; Notion settings marked optional in `.env.example` and the README; section 17's web write-back item closed.

**Risks.**
- *The plan drifts.* Moving the merge logic out of `notion/` could change results without anyone noticing. The stage 4 parity test is there to catch that before `run` switches over.
- *gplanner depends on the Worker.* Until M11b, the local dev server has to be running for gplanner to read settings; the settings cache covers a forgotten server. At deploy, local D1 data moves to the hosted database once with `wrangler d1 export` and `wrangler d1 execute`.
- *Settings apply on the next run.* The Worker can't re-plan, so the UI says when a change takes effect. Re-planning in the cloud is out of scope.
- *More writes without auth.* The new write routes widen what an unauthenticated request could change. Verifying the Cloudflare Access JWT on every write (section 17) becomes a hard requirement for M11b. Done on 11 Dec 2026: the Worker checks it on every `/api` request, reads included (section 10).

### M14 plan: Teams you build together

**Why.** The engine already builds both active teams: all eight members are Building with priorities 1–8 (team order, then role). But Today shows one "Building first" character, nothing says why a material is farmed, and resin is spread across both teams by a per-character cap, which slows down finishing either one. Agreed with Sujay on 9 Dec 2026.

**Stages.** One branch per stage.

1. **Why each material is farmed.** HoYoLAB's calculator already returns each character's cost split into level and ascension (`avatar_consume`), each talent (`skills_consume`, with the talent's group ID and levels) and the weapon (`weapon_consume`); `fetch_cost`, `parse_batch_result` and the cost cache currently sum them and drop the split. Keep it: `MaterialCost.purposes` and `FarmNeed.purposes` (kind `level`, `normal`, `skill`, `burst` or `weapon`, from and to levels, quantity). The calculator cache format bumps so old entries are asked again. The snapshot adds `purposes` to each character's needs, and `reasons` to each resin step and overworld task: per character, what it's for ("Skill 6 → 8") and the active team they're building for. Today's run cards and pickups, and the Character page's needs, show them.
   *Done 9 Dec 2026.* Talents are matched to a slot by the group ID from the calculator details, falling back to their order in the request. The calculator cache is format 2. Steps name their materials and characters, so `reasons` joins by name; an artifact-domain run lists its characters and team with no purposes, because artifacts aren't a calculator cost. Only an active team is named. The Character page's "Farming today" list also shows what each run or pickup levels up for that character. The Worker accepts snapshots without these fields and fills in empty lists.
2. **A build plan per team, and Today led by the team.** The Teams page shows each building team's remaining work (levels, talents, weapons, artifacts), grouped by member, with no time estimates. Today's hero becomes the focus team (in Balanced mode, both building teams side by side), with the Satisfied control.
   *Done 9 Dec 2026, without the Satisfied control.* The plan is worked out in the web app from the snapshot (`characterPlan`, `teamPlan` in `derive.ts`), using the same checks as the Character page: level, talents and weapon as "Levels" ("Skill 4 → 8"), and the engine's set, main stat and stat checks as "Artifacts". The focus team is the active team holding the top-priority build; the rest keep the engine's order. Today keeps the focus character's art in the hero, names their team in its caption, and adds a "Building now" section under it with both teams side by side: each member's progress and how many things they have left, linking to the full plan on Teams. The Satisfied control moved to stage 3, because without the states it changes (a freed slot, locked characters, the next team coming in) a button would do nothing.
3. **Team states and resin modes.**
   - *States.* Building, Satisfied ("good enough for now, back later") and Bench, stored in D1 `team_settings`. Two teams are built at a time, one per Spiral Abyss half; a Satisfied team doesn't use a slot, so marking one Satisfied brings in the next team in line. A Satisfied team's characters are locked: no other team may use them. Resume puts it back to Building. The Satisfied and Resume controls sit on the Teams page and on Today's "Building now" cards.
   - *Resin modes,* chosen in the app and stored in D1. **Balanced** is today's allocator. **Finish first team** is a strict cascade: the first building team (or the one picked as focus) gets all the resin it can use, its main DPS first, then its other members in role order; whatever it can't use today goes to the second team. It runs in two rounds: round 1 is guaranteed materials (level, talents, weapon) for the whole team in cascade order, round 2 is artifacts in the same order. Monday's discounted weekly bosses stay first. Resin is never held back; it always falls through to the next in line, since anything over the cap is lost.
   - *Artifacts done for now.* A character's artifacts stop being farmed when all five pieces are 5★ at +20, the equipped set matches one of the meta's options, and Sands, Goblet and Circlet have one of the meta's main stats. 4★ pieces never count; "replace with a 5★" is a to-do. Levelling a piece to +20 is a to-do, not resin. ER, CRIT and other stat benchmarks become "perfect later": shown, but they don't block "done for now" or the character being Ready.
   *Done 9 Dec 2026.* How it was built, and where it settles what the plan left open:
   - *Artifacts.* The build check adds "Equip …", "Replace 4★ … with 5★" and "Level … to +20". Readiness counts the five pieces (5%) where it used to count stat targets. A new `farm_artifacts` flag says whether resin can help (a missing or 4★ piece, the set, a main stat), so a character whose pieces only need levelling gets no artifact runs. The app lists stat targets under "Perfect later" and leaves them out of "N things left".
   - *Satisfied.* A satisfied team is built first from its own lineup, and its members are kept out of every other team, so a team built around one of them as main DPS drops out. Satisfied wins over a pin. Its characters aren't built while it's satisfied. The snapshot gives each team a `state`.
   - *Finish first team.* The first team is the one auto-pilot picked first, which also holds the top-priority build; picking a focus team by hand isn't built. Each team runs round 1 then round 2 before the next team starts, so a first team whose levelling materials are closed today goes on to its artifacts rather than handing the day to the second team. In round 2, a team member's artifacts count even if their levelling isn't done.
   - *Verified* on the real account on a Thursday: Balanced split 200 resin over Sucrose (books, Anemo boss) and Fischl (Electro boss); Finish first team gave all 200 to the Arlecchino team (Sucrose, its only member with materials open that day) and none to the Taser team; marking the Arlecchino team satisfied brought in Skirk Freeze with no shared characters.

**Open for later** (section 17): what happens once both building teams are complete on their own, and a perfecting phase for artifact substats once two or three teams are built.

### M11b phase 3 plan: collector on the PC, planner on the VM, two buttons

**Why.** The plan should keep updating when the PC is off: a new server day, a new meta, new guide matches, or a target changed on the phone. Only the HoYoLAB calls that read the account need cookies, and those stay on the PC. Agreed with Sujay on 11 Dec 2026, and revised on 12 Dec 2026 after the calculator checks (section 15, question 18).

**What runs where.**

| Input | Source | Cookies | Fetched by |
|---|---|---|---|
| Roster, daily notes, exploration | HoYoLAB account APIs | Yes | Collector (PC) |
| Owned materials (`quantity - lacking` for the current targets) | `v3/batch_compute` with uid and region | Yes | Collector |
| Talent group IDs | Calculator `v1/avatarSkill/list`, through the Worker | No | Planner (VM), cached |
| Material costs and sources for any target | Calculator `v2/compute` / `v3/batch_compute` without uid, through the Worker | No | Planner, cached |
| Settings, ticks, meta.json, guides.json | Worker | No | Planner (the collector reads settings for its targets) |
| Amber, map | Public | No | Planner |

**Stages** (all on `feat/planner-split`, buttons included, since they're one body of work):

1. **Calculator relay in the Worker.** `POST /api/calculator/compute`, `POST /api/calculator/batch-compute` and `GET /api/calculator/avatar-skills` forward to HoYoLAB's public calculator with no cookies, only for a new `planner` service-token group. Bodies are checked against the calculator's own shape, any `uid` or `region` is refused, and nothing else can be reached through them. The first step after deploying is the same check from the deployed Worker.
2. **Collections.** `gplanner collect` builds one versioned JSON document (roster, notes, exploration, owned materials and the requests they were read for) and pushes it to `POST /api/account-data`, which stores it in R2 with a row in `account_data` (migration `0008`). The names avoid `/api/collections`, which already means gathered materials. The push queues a plan run, and `--auto` (Task Scheduler, every 5 minutes) collects once a server day, or when a Refresh is waiting.
3. **Planner and queue.** `gplanner plan` builds the plan from the latest collection, prices targets through the relay with its own cost cache, uses the collection's owned materials, and pushes the snapshot. A target changed since that collection is priced fresh, and its shortages are marked estimated. `--serve` claims queued runs (`plan_runs`, `POST /api/plan/claim`, a 10-minute lease) every 30 seconds. A Worker cron queues a run after the daily reset.
4. **Notion copy on the PC.** `gplanner collect` writes the Notion copy after a full collection, planning locally from the same inputs. The VM never gets a Notion token.
5. **VM service.** A `planner` service in `docker-compose.vm.yml` (no cookies, no Notion token; it refuses to start with either set) and the `leyline-planner` service token.
6. **Buttons.** Re-plan queues a run and lights up when settings changed since the plan on screen. Refresh asks the collector for a fresh collection. The app shows how old the account data is.

`gplanner run` keeps working as before, all on the PC, as the fallback and for debugging.

**Collections** (`src/gplanner/collection.py`, built so far). One JSON document, `schema_version` 1: `collected_at` (UTC), `server_day`, then `roster`, `notes` and `exploration` as the project's own models (field names as JSON keys, tuples as lists), `owned` (`[{item_id, covered}]`), `inventory_for` (the calculator requests `owned` was read against) and `failures`, plus `cookies_expired`. A part that couldn't be read is `null` and `failures` says why; rejected cookies stop the rest. Nothing in it identifies the account: no UID, cookies or nickname. The planner reads it back against the same dataclasses, field by field, refusing unknown fields, so a model change can't slip through quietly. A full collection is about 220 KB. `tests/fixtures/collection/collection_valid.json` is synthetic and shared by the Python and Worker tests.

`gplanner collect` (`--dry-run`, `--file`, `--no-push`; logs to `logs/collect.log`) reads the roster, Real-Time Notes and exploration, then works out the current build targets exactly as `run` does (app settings, meta, auto-pilot) and reads inventory for them with one `batch_compute` call with the account. It writes `out/collection.json` and pushes it. Settings or meta problems are printed but aren't failures; a missing part is. `POST /api/account-data` (`pc` service token, Bearer `WEB_INGEST_TOKEN`, 2 MB at most) checks the outline (keys, types, `collected_at` in UTC, `owned` entries) and keeps a dated copy in R2 (`account/<day>/<time>-<id>.json`), a row in `account_data` and a sync-log entry (`api-account-data`, an error when the cookies were rejected). `account/latest.json` moves only forward: a push collected earlier than the newest stored one is kept but isn't the latest. `GET /api/account-data/latest` (`planner` or `pc`) serves it; both routes are closed on the demo.

**Inventory has to be read against the real targets** (checked 13 Dec 2026). The first idea was to read it once against every owned character raised all the way (level 90, talents 10, weapon 90), so any target set later would be covered. Compared on the live account with what `run` reads for its 8 targets, 23 of 49 materials matched, but for many the max-out reading was lower, sometimes far lower (4 against 0, 15 against 1, 28 against 9): the calculator spends lower tiers crafting the higher tiers that a max-out needs, so `quantity - lacking` depends on what was asked. Shortages from it would have been wrong. So `owned` is read against the current targets only, `inventory_for` records which, and the planner marks a target that changed since then as estimated until the next collection (or a Refresh).

**Planner** (built so far). `gplanner plan` (`--dry-run`, `--collection FILE`, `--snapshot-file`/`--no-snapshot`, `--no-ingest`; logs to `logs/plan.log`) reads the latest collection from `GET /api/account-data/latest` (or a file), then runs the same pipeline as `run` with two changes: nothing is read from HoYoLAB (roster, notes and exploration come from the collection), and targets are priced through the relay (`src/gplanner/web/relay.py`): talent group IDs from `avatar-skills`, kept in `.cache/talent-groups/`, then one `batch-compute` without `uid` for every target. Owned amounts come from the collection. A target whose calculator request isn't in `inventory_for` gets a plan warning that its shortages are estimated, with Refresh as the fix. There's no Notion copy from the planner. On the live account on 13 Dec 2026, `plan` and `run` gave the same materials, resin plan and overworld tasks line for line.

Real-Time Notes in a collection age, so the planner moves them on to the time of planning (`notes_as_of`): resin comes back one per 8 minutes up to the cap (resin already over the cap stays), the Parametric Transformer counts down, commissions start over after a server reset and weekly boss discounts after a Monday reset. Expeditions and the teapot can't be worked out and stay as collected. A collection from an earlier server day also puts a warning on the plan. Its `failures` become the plan's failures. The `planner` service token can read settings, meta.json, guides.json and the latest collection, use the relay and push the plan, and nothing else; ticks stay with the PC's Notion copy.

**Queue and buttons** (built). D1 `plan_runs` (migration `0009`) holds the planner's runs: `queued`, `running` (with a 10-minute lease), `done` or `failed`, with a reason (`replan`, `collected`, `reset`, `meta`, `guides`). Asking while a run is already queued returns that run, so a burst of reasons plans once. Runs are queued by the Re-plan button (`POST /api/plan/runs`), a new latest collection, a meta upload, a guides.json upload, and the Worker cron 5 minutes after the daily reset (`5 20 * * *`: the account is on the Asia server, which resets at 20:00 UTC). The planner claims the oldest waiting run, or one whose lease ran out, in one `UPDATE ... RETURNING` (`POST /api/plan/claim`, 204 when there's none) and reports `done` or `failed` with a message (`POST /api/plan/runs/:runId/finish`); both take the `planner` service token and Bearer `WEB_INGEST_TOKEN`. `gplanner plan --serve` checks every 30 seconds (`--poll`), plans each run from the latest collection, and keeps serving after a failed one. In the planner container it refuses to start if a HoYoLAB cookie, `GENSHIN_UID` or `NOTION_TOKEN` is set (`GPLANNER_PLANNER_ONLY=1`).

Refresh from HoYoLAB (`POST /api/account-data/refresh`) records a request in `refresh_requests`. `gplanner collect --auto` (`GET /api/account-data/refresh`, `pc` token) collects when one is waiting, or when it hasn't collected this server day, and otherwise exits without writing to its log. A collection made at or after a request answers it. After collecting, `collect` makes the Notion copy when Notion is set up (`--no-notion` skips it), planning locally from the same collection through the relay, so the VM never needs a Notion token.

**`collect --auto` never hammers HoYoLAB** (`src/gplanner/collect_state.py`, `.cache/collect/state.json`). The scheduler calls it every 5 minutes, but a normal day reads the account once, about a dozen requests (roster list and detail, Real-Time Notes, the Battle Chronicle summary, the calculator's character details for each target with talents, one batch), the same as `run`. Every other call only asks the app whether a Refresh is waiting. Limits that hold even when something keeps failing: refused cookies stop it until `.env` is saved again (its modified time is checked, never its contents); any other failure backs off 30 minutes, then 1, 2 and 4 hours, at most 6; a collection read but not pushed is pushed again from `out/collection.json` without asking HoYoLAB; and it asks HoYoLAB at most once every 15 minutes and 6 times a server day. `gplanner collect` by hand always runs, and counts toward the same limits. `tools/schedule_windows.ps1 -Collect` registers the task (`pythonw`, so no window; logged-on only, so no stored password; never two at once; 20-minute limit), and has run on the PC since 13 Dec 2026 in place of a daily `run`. The planner on the VM never reads the account: its only HoYoLAB calls are the public calculator's, through the Worker.

`GET /api/plan/lock` (Bearer `WEB_INGEST_TOKEN`, for the `planner` and `pc` tokens) gives the newest plan's active teams that are being built, as that plan had them, so the next plan can keep them (section 6.1, Teams); on the demo it's empty. `GET /api/plan/status` gives the app the newest run, any queued run, when the PC last collected (and whether the cookies were refused), any waiting Refresh, when a character, team or resin setting last changed, and when the newest plan was pushed. On the demo it's a fixed read-only answer. The plan bar above every page (`web/src/components/PlanBar.tsx`) shows one line (how old the account data is, or what's happening, or what needs attention: refused cookies, a Refresh the PC hasn't answered in 15 minutes, a run the planner hasn't picked up in 5, a failed plan) and the two buttons. Re-plan turns gold when a setting changed after the newest plan; nothing re-plans on its own. The bar checks every minute, every 10 seconds while something is pending, and loads the new plan when a run finishes. Saved-setting notes now point at Re-plan instead of `gplanner run`. On Explore the bar (and the signed-out banner) float over the region painting in the same place, since in the page's flow they pushed the painting down and left a blank band behind the nav (fixed 13 Dec 2026).

**VM service** (running since 13 Dec 2026: the first real run, queued by a collection, was claimed within 30 seconds, downloaded the map, Amber and meta from Google Cloud, and pushed the same plan `run` makes, using about 70 MB). `deploy/planner/Dockerfile` builds from the repo root with a root `.dockerignore` that lets in only `pyproject.toml`, `README.md`, `src/` and `data/`, runs as a non-root user, and starts `plan --serve`. It's the `planner` service in `docker-compose.vm.yml`, in a `planner` profile so it starts only once `/opt/leyline/env/planner.env` exists (`vm/planner.env.example`), with its caches on a volume and a 320 MB memory cap. `meta-n8n/vm/README.md` has the steps, starting with the `leyline-planner` service token.

**Done when** the app re-plans while the PC is off: after a reset, after a target change, and after new meta or guides; both buttons work in every state; and pytest, ruff and the web checks pass.

## 17. Later

- `seriaati/akasha-py` integration for "Top X%" artifact stop-point benchmarks (optional enhancement to M10's HoYoLAB artifact checks).
- Optional GOOD-format scanner import (only if unequipped bag weapons/artifacts are needed for weapon/artifact swap recommendations).
- A ping when resin is close to full.
- **Picking the focus team by hand** (left out of M14, 9 Dec 2026). Finish first team always starts with the team auto-pilot picked first; a "Build this team first" control would let you choose.
- An exploration-by-region view, if the embed doesn't cover it.
- An official-art pipeline in `gplanner` that caches HD splash art into a private R2 bucket (focal-point crops and palette per character), kept out of git, so the app doesn't hotlink CDNs.
- A richer scrubbed demo fixture with `display_image` cutouts, so the public demo shows character art.
- **Substitute quality** (parked 9 Dec 2026; Sujay has more points to add before it's planned). Today every stand-in costs the same flat penalty, so the engine can't tell where a shared support like Kazuha matters most. The idea: the meta gives each listed substitute a quality per slot (`minimal`, `moderate`, `major`), penalties scale with it, stand-in choice weighs it, and the team's ready % and `account_potential` reflect it. A rule based on element and role backs it up when a label is missing or looks wrong.
- **Real damage numbers from a combat simulator.** `account_potential` uses judgment-call weights. gcsim simulates team DPS from exact constellations, weapons and refinements and runs as a CLI, so it could give each team a real figure on this account. Needs a research spike first: which characters it supports (its maintainers note newer units lag), and where rotation configs for these teams come from. The weighted score stays as the fallback.
- **When both building teams are complete** (parked 9 Dec 2026). Marking a team Satisfied brings in the next one, but nothing yet happens when both building teams finish on their own. The older rule that adds a third team once both are Ready stays as it is until this is decided.
- **A perfecting phase for artifacts** (parked 9 Dec 2026). Once two or three teams are built, go back and farm substats: ER, CRIT and the other stat benchmarks that "done for now" leaves as "perfect later".
- **A damage-ceiling field in the meta.** Have the n8n pipeline record each team's damage tier or calculated numbers from its sources, so the ceiling doesn't lean on meta rank, which reflects whale accounts.
