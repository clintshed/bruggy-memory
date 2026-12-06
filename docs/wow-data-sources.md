# World of Warcraft data sources — recommendation

**Status:** recommended for implementation
**Researched:** 2026-12-06 (all web sources verified live or via archive on this date; see [Sources](#sources))
**Scope:** best data sources to back a World of Warcraft knowledge base (KB) for the Brussy/Bruggy bot, with emphasis on **WoW: Forever** (launched 2026-11-04) and Classic content, which is what the existing corpus covers.

---

## TL;DR

| Role | Source | Cost | Credentials | License verdict |
|---|---|---|---|---|
| **PRIMARY — persistent KB corpus** | **Warcraft Wiki (warcraft.wiki.gg)** via MediaWiki API | Free | None | CC BY-SA 4.0 — storage + redistribution allowed with attribution/share-alike [11] |
| **PRIMARY — structured & live data layer** | **Blizzard Battle.net Game Data + Profile APIs** (retail, Classic, and the undocumented `*-forever-*` namespaces) | Free | Battle.net developer app (`client_id`/`client_secret`) — **we do not have one yet** | Blizzard Developer API ToU: **30-day retention cap**, attribution required, no resale [1][9] |
| **FALLBACK — Forever structured data** | **ForeverDB** (foreverdb.net) | $5.99/mo (Standard) | API key (Battle.net sign-in + Stripe) | Third-party; attribution; explicitly excludes AH/armory data [2] |
| FALLBACK — prose corpus | Warcraft Wiki ZIM/HTML dumps (script already exists) | Free | None | CC BY-SA 4.0 [11] |
| On-demand extras | Raider.io (retail M+/raid ratings), Warcraft Logs (combat logs), Umbral Market Forever AH prices | Free | Raider.io/WCL: optional; Umbral: none | Link-back / attribution requirements [18][16][13] |
| **Do not use** | Wowhead scraping, legacy WoW Community API, Napalmsteak item-cache as a hard dependency | — | — | Wowhead ToS prohibits export/scraping [14][15]; Community API shut off 2020-03-16 [12]; cache repo has **no license** and redistributes Wowhead data [10] |

**The one-paragraph version:** keep and extend the Warcraft Wiki pipeline as the persistent prose/knowledge corpus — it is the only candidate that is free, credibly licensed for permanent storage (CC BY-SA 4.0), credential-free, and already operational in our stack. Add the Blizzard Game Data + Profile APIs as the authoritative structured/live layer (items, quests, NPCs, spells, achievements, professions, talents, PvP ratings, realms, auction house), designed as a **rolling ≤30-day cache** because Blizzard's Developer API ToU forbids retaining API data longer than that [1]. For Forever-specific structured data, Blizzard's `*-forever-*` namespaces work today but are **undocumented and incomplete** (~43% of auction-house item IDs 404 in `static-forever`) [13]; if the team approves a small budget, ForeverDB is the most complete third-party Forever dataset. Avoid Wowhead entirely (ToS-prohibited) and treat unlicensed community dumps as reference-only.

---

## 1. What we already have (context)

- **Corpus:** `viking://resources/warcraft-wiki/` in OpenViking — Forever + Classic scope (21,853 Classic pages ingested 2026-10-22; Forever scope enumerated separately). Retail/Midnight prose is *not* currently in scope of the sync.
- **Pipeline:** `~/.hermes/scripts/warcraft_wiki_sync.py` runs nightly at 01:00 via Hermes cron (jobs: *Warcraft Wiki Nightly Sync*, *Warcraft Wiki Forever Sync*, *Forever Sync Monitor*). Direct egress to warcraft.wiki.gg is Cloudflare-JS-challenge-blocked (403); the proven transport is DonSeTch (`donsetch fetch --max-chars 500000`). A ZIM-cache builder script also exists (`warcraft_wiki_zim_cache_build.py`).
- **Repo:** `bruggy-memory` has a MediaWiki pull layer already (`src/pull/wiki_client.py`, `pull_job.py`, `watermark.py`, `chunker.py`, `export.py`) driven by `src/wikis.yaml`.
- **Credentials audit (2026-12-06):** no Blizzard/WarcraftLogs/Raider/ForeverDB credentials exist in the repo config, env, or agent memory. Everything below that needs a key is a blocker until registered.

---

## 2. Candidate sources in detail

### 2.1 Blizzard Battle.net Game Data APIs (retail + Classic + Forever namespaces) — OFFICIAL

Canonical docs: `develop.battle.net/documentation/world-of-warcraft/game-data-apis` (JS-rendered; read via archive mirror [7], Classic mirror [20], throttling guide [9]).

- **Coverage (retail `static-us`/`dynamic-us` namespaces) [7]:**
  - *Static:* items (+ search, media, classes, sets, subclasses, appearances/transmog), quests (+ categories, areas, types), creatures (+ families, types, search), achievements (+ categories), professions (+ recipes, skill tiers), talents (talent trees + nodes, PvP talents, tech talents), PvP (seasons, leaderboards, tiers, rewards), realms + connected realms + regions, reputations (+ factions, tiers), playable classes/races/specializations, mounts, pets, titles, toys, journal (expansions, instances, encounters), Mythic Keystone (dungeons, affixes, periods, seasons, leaderboards), Mythic raid leaderboards, housing (neighborhoods, decor, fixtures, rooms), guild crests, WoW Token, media search.
  - *Dynamic:* auction house (`/data/wow/connected-realm/{id}/auctions`, `/data/wow/auctions/commodities`) — updates at a set interval (initially 1 hour, may change without notice), responses can exceed 10 MB [7].
- **Classic:** a separate Classic Game Data API doc set exists [20]; endpoint shape confirmed by Blizzard's own 2019 announcement of Classic API endpoints (note: **no auction-house endpoints for Classic** at launch [3]).
- **Forever:** namespaces `static-forever-{region}`, `dynamic-forever-{region}`, `profile-forever-{region}` (US/EU/KR/TW; CN separate). Community-verified and working as of Dec 2026, serving build 1.60.1_70399 (pin with `static-1.60.1_70399-forever-{region}`): rulesets replace realms (`/data/wow/ruleset/index`; US/EU: 1=PvP, 2=Normal, 3=RP, 15=RP-PvP), realm-less characters (`{name}-{surname}` slugs, visible from level 10 after a logout), realm-less guilds, most character sub-endpoints work (except `hunter-pets`, 404), AH under `/data/wow/ruleset/{id}/auctions/` (trailing slash required; 15 houses per ruleset, ids 110–125; ~9 MB payloads; all rulesets list the same auctions). **Known gaps:** ~43% of AH item IDs 404 in `static-forever` items; item-search endpoint bugs. Everything here is **undocumented and can change without notice** [13].
- **Auth:** OAuth2 **client credentials** flow → Bearer token (24 h lifetime); register an app at the Battle.net developer portal to get `client_id`/`client_secret`. Account-level profile endpoints (`/profile/user/wow/*`) additionally require authorization-code flow with `wow.profile` scope [8]. Every request needs a namespace (query param or `Battlenet-Namespace` header) [7].
- **Rate limits:** **36,000 calls/hour, 100 calls/second**; HTTP 429 when exceeded [1][9].
- **Caching/ETag:** **no documented ETag / conditional-request support** — Blizzard's docs do not describe ETag or `If-None-Match` behavior for game-data endpoints (verified against the archived docs and a live unauthenticated probe, which returned no cache headers). Design our own conditional refresh: index polling + per-record `last-modified`-style watermarking. (Dynamic AH data has its own ~1 h server-side refresh interval [7].)
- **Update cadence:** static namespaces change on patch/hotfix days (no published cadence — poll weekly for retail/Classic, daily for Forever while it's in active patching); dynamic endpoints are live.
- **License/terms [1]:** Developer API ToU — **data may not be retained longer than 30 days** (WoW developers may alternatively use character-ID validation refreshes); no selling/licensing/transferring/reselling API data to third parties; no data mining/scraping outside the approved API; app registration + secret confidentiality required; **attribution to Blizzard required**; provided "as-is", revocable at any time. ⚠️ The 30-day cap means Blizzard-derived records must be a **refreshable cache**, not a permanent store — this is the single most important design constraint.
- **API key needed?** Yes — free developer app registration.

### 2.2 Blizzard Profile APIs (Armory replacement) — OFFICIAL

Docs: [8]. There is **no separate public "Armory API"**; armory-style data is served here.

- **Coverage:** per-character achievements (+ statistics), appearance, collections (mounts/pets/toys/transmog/heirlooms/decor), encounters (raids/dungeons), equipment, house, hunter pets, media (avatar/renders), Mythic Keystone profile + season details, professions, profile summary/status, **PvP (bracket statistics, summary)**, quests (+ completed), reputations, soulbinds, specializations, statistics, titles; guild API (roster, activity, achievements); account-level summaries (requires user-scope OAuth).
- **Hosts/namespaces/auth/rate limits:** same as §2.1 (`{region}.api.blizzard.com`, `profile-{region}` namespaces, client-credentials for public character data, 36k/hr) [7][8][9].
- **Forever note:** `profile-forever-{region}` exists and works per community testing [13].
- **License:** same Developer API ToU incl. 30-day retention cap [1]. Character data is player data — cache minimally and expire it.
- **API key needed?** Same Blizzard app registration as §2.1.

### 2.3 Warcraft Wiki (warcraft.wiki.gg) — COMMUNITY, CLEANLY LICENSED

- **Coverage:** prose + structured page content for Forever, Classic (incl. SoD), MoP/BC Classic, and retail Midnight — items, quests, NPCs, achievements, professions, lore, guides, patch notes. Not a numeric database: stats live in page tables/`{{#data:}}` blocks.
- **Auth:** none for reading. The MediaWiki API (`/w/api.php`) is standard; `action=parse`/`revisions` support incremental pulls via revision IDs/timestamps.
- **Rate limits:** none published for the API; be polite (the existing sync is a nightly job). **Operational note:** direct egress gets a Cloudflare 403 challenge from our network; DonSeTch transport works (proven in production since Oct 2026).
- **Caching/ETag:** MediaWiki supports `maxlag` and revision watermarks; our pipeline already stores per-page state (`warcraft_wiki_state.json`, `warcraft_wiki_ingest_state.json`) and does incremental pulls.
- **Update cadence:** live community edits — nightly incremental sync matches our current cron (daily 01:00).
- **License [11]:** "All textual and graphical content on Warcraft Wiki that we may lawfully license is licensed to you under the **Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)**." Blizzard owns the underlying WoW IP; individual image/audio files carry per-file licenses. **Storage and redistribution are permitted** with attribution + share-alike on derivatives — unlike Blizzard API data, this can back a *permanent* KB.
- **API key needed?** No.

### 2.4 ForeverDB (foreverdb.net) — THIRD-PARTY, PAID, FOREVER-SPECIFIC

Docs: [2] (fetched 2026-12-06).

- **Coverage:** 23,808 items, 32,165 spells, 4,893 quests, 1,096 vendors, 47 dungeons/raids, 545 item sets, 23 compared game builds, 33 endpoints — items, spells, quests, vendors, dungeons, classes, professions & recipes, gathering, battlegrounds, per-build buffs/nerfs/patch diffs, BIS lists, disenchanting, poisons, zones; ES/DE/FR names; every record carries the game build it was valid for.
- **Provenance:** Forever game-client data from every build + player-addon observations in-game; Classic data (CMaNGOS) included but **labeled as such**. Explicitly *not* affiliated with Blizzard; **no AH/armory data** (Blizzard ToU prohibits passing it through) [2].
- **Auth:** API key (`X-API-Key` header or Bearer). Sign in with Battle.net, register usage, Stripe subscription; up to 3 keys per account [2].
- **Rate limits/pricing [2]:** Standard **$5.99/mo = 10,000 req/day, 60 req/min**; Plus $14.99/mo = 50,000 req/day, 120 req/min. 429 + `Retry-After` when exceeded; 402 `subscription_required` without an active sub.
- **Caching/update cadence [2]:** responses carry `meta.build`; hourly checks for new builds/hotfixes; addon-sourced data flows in through the day. Pagination: `limit ≤ 100` + `offset`.
- **Operational quirk:** Cloudflare blocks default library User-Agents (403 error 1010) — send an identifying UA (e.g., `bruggy-kb/1.0 (contact)`).
- **License:** attribution ("foreverdb.net") required while subscription is active; visible credit required for any other access [2].
- **API key needed?** Yes + paid subscription + a payment-method decision from the team.

### 2.5 Raider.io — THIRD-PARTY, FREE (retail only)

- **Coverage:** retail Mythic+ scores, character/guild rankings and leaderboards, raid progression. **No Forever coverage** (Forever has no M+ scene) — relevant only if the bot answers retail endgame questions [4][18].
- **Auth:** none required for basic use; optional free app registration raises limits [18].
- **Rate limits:** **200 requests/min unauthenticated** (HTTP 429 past that), higher with a registered application [18].
- **Docs:** JS-rendered portal at `raider.io/api` [4]; a machine-readable **OpenAPI 3.0 spec** is published [4][18].
- **Terms:** public-facing apps built on it **must link back to raider.io** [18]. Free [18].
- **API key needed?** No (recommended for higher limits).

### 2.6 Warcraft Logs — THIRD-PARTY, FREE TIER (combat-log analytics)

- **Coverage:** raid encounters, reports, rankings, characters, guilds — i.e., *performance* data, not static game data. Useful only if the bot answers "how do I perform / best-in-slot parses" style questions.
- **Interface/auth:** GraphQL API v2 (`https://www.warcraftlogs.com/api/v2/client`) with **OAuth2 client-credentials**; free client registration at warcraftlogs.com [17][19].
- **Rate limits:** points-based — **3,600 points/hour free** (Patreon tiers raise to ~36,000); introspection via `rateLimitData { pointsSpentThisHour, pointsResetIn }` [16][19].
- **Caching:** finalized reports are immutable (cache aggressively); rankings are periodic.
- **Terms:** data-usage restrictions + attribution apply [17].
- **API key needed?** Yes (free registration).

### 2.7 Community datasets & tools (use with caution)

- **Napalmsteak/WoW-Classic-Item-Caches** [10]: offline item data for 7 game versions incl. **Forever (13,297 items, 25.9 MB)** — Wowhead tooltips, icons, and every acquisition source (raids, dungeons, crafting, vendors, reputation, quests, PvP), plus a `changeFromClassic` diff for Forever. Built from Wowhead + Forever client data + AtlasLoot/OneForAll/QuestieDB addon tables; refreshed regularly (repo updated Nov 2026; Forever raids opened 2026-12-09). ⚠️ **No LICENSE file** (GitHub API returns none), and it redistributes Wowhead tooltip markup — whose ToS prohibits scraping/exporting [14][15]. **Reference-only; do not ship as a dependency.**
- **Umbral Market price API** (`Cayan93/wow-forever-price-api`, cited inside [13]): free Forever auction-house JSON for EU+US (item/zone/category/search/price-history/all), **no API key**, requires "Data by Umbral Market" credit; fills item names Blizzard's Forever namespaces lack (from game files). Good free stopgap for Forever economy answers.
- **Pinta365/blizzard_api** [13]: maintained TypeScript client with first-class Forever support (namespaces, rulesets, realm-less slugs, AH trailing-slash quirk) — useful as a reference implementation if we build in TS, or as documentation of Forever endpoint behavior.
- **AlvOps/wow-mcp-forever** (GitHub topic [5]): Wowhead-based MCP server — same scraping/ToS concerns as Wowhead itself; not recommended.

### 2.8 Rejected / dead ends

- **Wowhead (direct):** no public API exists ("Wowhead does not offer an API"), ToS prohibits scraping and data export (staff-confirmed) [14][15], and scrapers get IP-blocked automatically. Only the icon CDN (`wow.zamimg.com`) is practically hot-linkable, and even that is a ToS gray area. **Rejected.**
- **Legacy WoW Community API:** turned off **2020-03-16T19:00Z**; Blizzard directed all clients to the Game Data + Profile APIs [12]. Not an option; documented here so nobody re-discovers it.
- **Blizzard Armory (website):** no standalone API; superseded by Profile APIs (§2.2) [8].

---

## 3. Comparison matrix

| Source | Items | Quests | NPCs | Achieve | Professions | Talents | PvP ratings | Realms/Regions | AH prices | Char profiles | Auth | Rate limit | Retention allowed | Cost |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Blizzard Game Data API [7][9] | ✅ | ✅ | ✅ | ✅ | ✅ (+recipes) | ✅ | ✅ (seasons/leaderboards/tiers) | ✅ | ✅ (dynamic) | — | OAuth2 client-creds | 36k/hr, 100/s | **≤30 days** [1] | Free |
| Blizzard Profile API [8] | — | ✅ (completed) | — | ✅ | ✅ | ✅ (specs) | ✅ (brackets) | — | — | ✅ | same app | 36k/hr | ≤30 days [1] | Free |
| Forever namespaces [13] | ⚠️ (~43% AH-item gaps) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | rulesets | ✅ (quirky) | ✅ | same app | 36k/hr | ≤30 days [1] | Free |
| Warcraft Wiki [11] | ✅ (prose) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | None | Unpublished (be polite) | **Permanent (CC BY-SA)** | Free |
| ForeverDB [2] | ✅ 23.8k | ✅ 4.9k | ⚠️ partial | ⚠️ | ✅ (+recipes) | ✅ | ✅ (BGs) | builds | ❌ (excluded) | ❌ | API key | 10k/day, 60/min (Std) | Per sub terms | $5.99/mo |
| Raider.io [4][18] | — | — | — | — | — | — | ✅ (M+/raid, retail) | — | — | ✅ (retail) | None | 200/min anon | Per site terms | Free |
| Warcraft Logs [16][17][19] | — | — | — | — | — | — | ✅ (parse rankings) | — | — | ✅ (parses) | OAuth2 client-creds | 3,600 pts/hr free | Per ToS | Free tier |
| Napalmsteak caches [10] | ✅ 76k (Wowhead-derived) | ⚠️ sources only | ❌ | ❌ | ⚠️ recipes | ❌ | ⚠️ sources | ❌ | ❌ | ❌ | None | None | **No license — risky** | Free |

---

## 4. Ranked shortlist & recommendation

1. **Warcraft Wiki (warcraft.wiki.gg)** — **PRIMARY.** The only source that can legally back a *persistent* KB (CC BY-SA 4.0, attribution + share-alike) [11], costs nothing, needs no credentials, covers Forever + Classic + retail prose, and our pipeline for it is already running nightly in production. Its weakness is structure (prose, not numeric DB) — solved by pairing it with #2.
2. **Blizzard Game Data + Profile APIs** — **PRIMARY structured/live companion** (co-primary for any exact-number question). Authoritative, free, comprehensive, and the only official path to Forever data. Hard constraint: **30-day retention cap** [1] → build it as a rolling cache with re-fetch, never as permanent storage. Requires the developer-app registration below.
3. **ForeverDB** — **FALLBACK / optional supplement** for Forever structured data. Most complete Forever dataset (items/spells/quests/vendors/recipes/build-diffs) [2]; fills the documented gaps in Blizzard's Forever static namespaces (~43% item 404s [13]). Costs $5.99/mo and needs a Battle.net sign-in — **team budget decision required**.
4. **Umbral Market Forever price API** — free Forever AH prices, no key, credit required [13]. Recommend adopting for economy questions until/unless ForeverDB is bought (they overlap; don't pay twice for AH data — note ForeverDB excludes AH entirely [2], so these are complementary).
5. **Raider.io** — on-demand retail M+/raid ratings only; free, no key, 200 req/min anon, link-back required [18]. Only if the bot fields retail endgame questions.
6. **Warcraft Logs** — on-demand combat-log analytics; free tier (3,600 pts/hr) [16]. Only if the bot fields parse/performance questions.
7. **Napalmsteak item caches / other GitHub dumps** — reference-only for validating our own ingestion (e.g., cross-checking Forever item coverage). **Not a dependency**: no license + Wowhead-derived content [10][14][15].

**Rejected:** Wowhead scraping [14][15]; legacy Community API (dead since 2020) [12].

---

## 5. Concrete ingestion plan

Design principle: **two layers with different lifetimes.** Layer A (permanent, CC BY-SA) holds prose/knowledge; Layer B (ephemeral, ≤30-day TTL) holds Blizzard-derived structured records; Layer C is optional paid Forever enrichment. Everything keys off stable game IDs so the layers can be joined at query time.

### Layer A — Warcraft Wiki corpus (extend what exists)
- **What:** continue nightly Forever+Classic sync (`warcraft_wiki_sync.py`, cron 01:00) via DonSeTch transport. *Decision needed:* whether to widen scope to retail/Midnight pages (currently excluded by design).
- **How often:** daily incremental (revision-watermark based; state in `warcraft_wiki_state.json`).
- **Keying:** wiki page title → OpenViking URI (`viking://resources/warcraft-wiki/<scope>/...`); store `oldid` + revision timestamp per page for change detection.
- **Cache:** state files + OpenViking dedupe; no re-ingest when `oldid` unchanged.
- **Compliance:** attach attribution ("Based on content from Warcraft Wiki (warcraft.wiki.gg), CC BY-SA 4.0") to any served/derived text; keep per-file license notes for images.
- **Fallback:** ZIM/HTML dump path (`warcraft_wiki_zim_cache_build.py`, `warcraft_wiki_sync_html_fallback.py`) if the live API/Cloudflare path degrades.

### Layer B — Blizzard Game Data + Profile API cache (new)
- **Prereq:** register Battle.net developer app → `BNET_CLIENT_ID` / `BNET_CLIENT_SECRET` (see blockers).
- **Auth handling:** client-credentials token, cached 24 h (Blizzard tokens live 24 h), auto-refresh; never log secrets.
- **What to pull (retail `static-us` first; then Classic; then `static-forever-us`):**
  - Indexes: item, quest, spell (via search), creature, achievement, profession (+recipes), talent trees, pvp-season, realm/connected-realm, journal-instance, mythic-keystone-affix/dungeon.
  - Details: on-demand + for IDs referenced by Layer A answers (lazy hydration) — full item/quest/creature detail pulls are expensive (~50k+ items retail); at 5 req/s a full retail item sweep ≈ 3 h, well inside the 36k/hr budget if spread over a nightly window.
  - Skip: media/asset downloads (icons) initially — decide separately (icons are © Blizzard [10]; hot-linking/redistributing them needs the same 30-day-cache discipline or a license review).
- **How often:** indexes weekly (Sunday off-peak); details lazily + weekly for IDs the bot has answered with in the last 7 days; Forever indexes **daily** while Forever is in active patching (build 1.60.1_x is moving [13]).
- **Rate budget:** throttle to ≤5 req/s (cap is 100/s [9]); honor 429 + back off; total weekly volume stays <1% of the 36k/hr allowance.
- **Keying/caching schema:** `blizzard_cache(namespace, kind, id, locale, fetched_at, payload_hash, payload)`; **evict/refresh anything with `fetched_at` older than 25 days** (5-day safety margin under the 30-day ToU cap [1]); store `payload_hash` to skip re-ingest of unchanged docs. No ETag support documented → our own watermarking (above).
- **Serving rule:** when the bot answers from Layer B, include Blizzard attribution and treat records as "as of <fetched_at>"; if stale beyond TTL, re-fetch before answering (or fall back to Layer A prose).
- **Forever specifics:** pin namespace `static-forever-us` (or the version-pinned form `static-1.60.1_70399-forever-us` when reproducibility matters); use ruleset IDs (US/EU: 1/2/3/15); realm-less character slugs `{name}-{surname}`; AH path needs the trailing slash [13]. Tolerate 404s on ~43% of AH item IDs — cross-fill names from Umbral Market (Layer D) or ForeverDB (Layer C).

### Layer C — ForeverDB (optional, pending budget)
- **What:** items, quests, spells, vendors, professions/recipes, dungeons, build-diff endpoints (33 endpoints [2]).
- **How often:** daily diff pull keyed on `meta.build` (they check builds hourly [2]; a daily pull catches everything material at 10k req/day budget — a full items sweep is ~239 pages of 100).
- **Keying:** `(build, kind, id)`; keep prior-build rows for "what changed in patch X" answers.
- **Client:** send identifying User-Agent (Cloudflare 1010 block otherwise [2]); `X-API-Key` header; honor `Retry-After` on 429.
- **Compliance:** visible "foreverdb.net" credit while serving [2].

### Layer D — Free extras (on-demand only, no persistence beyond TTL)
- **Umbral Market Forever AH prices:** query at answer time; cache ≤1 h; credit "Data by Umbral Market" [13].
- **Raider.io (retail M+/raid):** query at answer time; cache ≤1 h under the 200/min anon cap [18]; link back to raider.io in any public surface [18].
- **Warcraft Logs:** only if performance questions materialize; register free client; watch the 3,600 pts/hr budget via `rateLimitData` [16][19].

### Secrets layout (once registered)
`BNET_CLIENT_ID`, `BNET_CLIENT_SECRET`, `FOREVERDB_API_KEY` (optional), `WCL_CLIENT_ID`/`WCL_CLIENT_SECRET` (optional) → repo `env/` (gitignored) + docker-compose environment, matching the existing Discord-token pattern.

---

## 6. Blockers & credentials needed

| # | Item | Status | Action |
|---|---|---|---|
| 1 | **Battle.net developer app** (`client_id`/`client_secret`) for Game Data/Profile APIs | ❌ Not held by anyone on the team (verified against repo config + agent memory, 2026-12-06) | Register free at the Battle.net developer portal; ToU requires keeping the secret confidential and attributing Blizzard [1] |
| 2 | **ForeverDB subscription** ($5.99/mo) + API key | ❌ Not held; needs budget sign-off + Battle.net sign-in + Stripe [2] | Team decision — only needed if Blizzard Forever-namespace gaps (404s [13]) prove painful |
| 3 | **Warcraft Logs client registration** | ❌ Not held | Only if/when the bot needs combat-log data; free [17] |
| 4 | Raider.io | ✅ No credentials needed (200 req/min anon [18]) | None |
| 5 | Warcraft Wiki | ✅ No credentials; DonSeTch transport already production-proven for the Cloudflare 403 | None |
| 6 | Legal review of CC BY-SA share-alike obligations for our RAG/chunked serving | ⚠️ Open question | Confirm with Trae that attribution + SA handling on served wiki text is acceptable (standard for wiki-powered bots, but it is a real obligation [11]) |

---

## 7. Verification notes

- Blizzard docs were read via the Battle.net API Docs Archive mirror (`back1ply.github.io/bnet-docs-backup`) because `develop.battle.net` is JS-rendered and blocks non-browser fetches; the mirror reproduces the official pages verbatim (canonical URLs noted per section).
- Live probe (2026-12-06): unauthenticated `us.api.blizzard.com/data/wow/item/19019?namespace=static-us` → HTTP 404 with no cache headers (gateway behavior without a token); confirms auth is mandatory and no ETag headers are exposed pre-auth.
- `develop.battle.net/documentation/world-of-warcraft/game-data-apis` direct fetch → Wayback 2025-08-01 snapshot (thin); full endpoint list taken from the docs-archive mirror.
- Raider.io's own portal is a JS SPA; rate-limit figures come from a Nov-2026-verified directory summary [18] and the portal's own search snippet [4]. Re-verify in-app before building against it.
- Forever endpoint behavior is community-reported (Blizzard forums, Dec 2026) [13] — treat as unstable; wrap all Forever calls in feature detection. A community thread requesting official clarification on the Forever API and SavedVariables was opened 2026-11-14 [6]; the content retrieved on 2026-12-06 contained only the question post — no official Blizzard statement was visible.
- Napalmsteak repo license absence confirmed via GitHub API (`/license` → 404, repo metadata `license: null`) on 2026-12-06.

---

## Sources

[1] https://www.blizzard.com/en-us/legal/a2989b50-5f16-43b1-abec-2ae17cc09dd6/blizzard-developer-api-terms-of-use — Blizzard Developer API Terms of Use
[2] https://foreverdb.net/developers — ForeverDB Developer API docs
[3] https://us.forums.blizzard.com/en/blizzard/t/world-of-warcraft-classic-api-endpoints/346 — WoW Classic API Endpoints (Blizzard forum)
[4] https://raider.io/api — Raider.IO Developer API
[5] https://github.com/topics/wowhead — GitHub topic: wowhead repos
[6] https://us.forums.blizzard.com/en/blizzard/t/wow-forever-%E2%80%94-official-clarification-on-api-savedvariables/60597 — WoW Forever API clarification thread
[7] https://back1ply.github.io/bnet-docs-backup/documentation/world-of-warcraft/game-data-apis.html — WoW Game Data APIs (Battle.net docs archive; canonical: develop.battle.net)
[8] https://back1ply.github.io/bnet-docs-backup/documentation/world-of-warcraft/profile-apis.html — WoW Profile APIs (Battle.net docs archive; canonical: develop.battle.net)
[9] https://back1ply.github.io/bnet-docs-backup/documentation/guides/game-data-apis.html — Game Data APIs guide: throttling (Battle.net docs archive)
[10] https://github.com/Napalmsteak/WoW-Classic-Item-Caches — Napalmsteak/WoW-Classic-Item-Caches
[11] https://warcraft.wiki.gg/wiki/Warcraft_Wiki:Copyrights — Warcraft Wiki:Copyrights (CC BY-SA 4.0)
[12] https://us.forums.blizzard.com/en/blizzard/t/wow-community-api-turned-off/4281 — WoW Community API Turned Off (Blizzard forums)
[13] https://us.forums.blizzard.com/en/blizzard/t/wow-forever-api-what-works-so-far-plus-a-ts-client/60334 — WoW Forever API: what works so far, plus a TS client (Blizzard forums)
[14] https://www.wowhead.com/tos — Wowhead ToS (ZAM/Fanbyte)
[15] https://www.wowhead.com/forums/topic/export-of-wowhead-data-346592 — Wowhead forum: export of data not allowed
[16] https://forums.combatlogforums.com/t/api-v2-requests-limit-per-second-minute-hour/14659 — Warcraft Logs API rate limit thread
[17] https://www.warcraftlogs.com/api/docs — Warcraft Logs API docs
[18] https://greatapis.com/api/raider — GreatAPIs: Raider.io API summary (Nov 2026 verification)
[19] https://raw.githubusercontent.com/xiaosongz/sd_wcl/main/docs/wcl-api-guide.md — Warcraft Logs API v2 guide (community)
[20] https://back1ply.github.io/bnet-docs-backup/documentation/world-of-warcraft-classic/game-data-apis.html — WoW Classic Game Data APIs (Battle.net docs archive)
