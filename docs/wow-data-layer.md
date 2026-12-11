# WoW structured data layer

Operating guide for the `wowdata` package (kanban task t_347f8adb): a normalized
SQLite store for game entities — **items, quests, NPCs, achievements,
professions, talents, realms** (plus instances) — with an idempotent sync and a
query API the bot uses for factual lookups instead of RAG prose recall.

Context: `docs/wow-data-sources.md` (research, task t_0947e98e) recommends the
Blizzard Game Data API as the primary *structured* layer and warcraft.wiki.gg
as the primary *persistent corpus* (the latter already feeds Zep via the daily
pull job — see `docs/` design and `src/pull/`). This package implements the
structured layer.

## Layout

```
src/wowdata/
  schema.sql            # SQLite DDL: wow_entity, wow_alias, wow_relation,
                        #   wow_sync_state, wow_error (all idempotent IF NOT EXISTS)
  store.py              # WowStore: transactional, hash-guarded upserts
  query.py              # WowQuery: lookup / get_by_id / search / relations
  names.py              # NameResolver: raw string -> ranked canonical candidates
  names_data.json       # alias/abbreviation table (data, not code — extend freely)
  blizzard.py           # Blizzard Game Data API client (transport-seam, OAuth,
                        #   throttling, 429/5xx backoff, pagination)
  sync.py               # sync orchestration + CLI (`python -m wowdata.sync`)
  fixtures/wow_seed.json# offline seed corpus (tests run without any network)
```

Storage choice follows the repo convention: SQLite (same engine as
`config/schema.sql` state), one file, default `./data/wow.db`
(`WOW_DB_PATH` env or `Settings.wow_db_path`).

## Running the sync

```bash
# offline: seed fixture corpus only (no credentials, no network)
.venv/bin/python -m wowdata.sync --source seed --db data/wow.db

# everything; Blizzard is skipped with a warning when creds are absent
.venv/bin/python -m wowdata.sync --source all --db data/wow.db

# live Blizzard sync (requires credentials, see below)
BNET_CLIENT_ID=... BNET_CLIENT_SECRET=... \
  .venv/bin/python -m wowdata.sync --source blizzard --region us \
    --kinds item,quest,npc --max-pages 50 --ttl-days 30

# or through the app CLI (uses Settings/WOW_DB_PATH + BNET_* env)
.venv/bin/python main.py wow-sync --source seed
```

Useful flags: `--fixtures PATH` (override seed corpus), `--kinds` (Blizzard
kind filter), `--max-pages` / `--max-details` (cap API volume), `--ttl-days`
(skip detail fetch for rows refreshed within N days — set ~30 in production to
respect the Blizzard ToU retention guidance from `docs/wow-data-sources.md`),
`--json` (machine-readable summary on stdout).

Exit codes: `0` success (including partial per-record failures, which are
journaled), `1` fatal (bad DB path / unreadable fixtures), `2` a source failed
*every* record (cron alerting).

### Idempotency & failure semantics (acceptance requirements)

* Every entity is keyed `UNIQUE(kind, external_id)` and carries a
  `payload_hash` of its normalized content. Re-running a sync adds nothing and
  rewrites nothing when content is unchanged — verified by
  `tests/test_wow_sync.py` (run twice ⇒ second run all-`unchanged`, zero
  duplicate rows in `wow_entity` / `wow_alias` / `wow_relation`).
* Each record is written in its own transaction. A bad record is journaled to
  `wow_error` (with `run_id`) and the run continues; a dead Blizzard
  collection is skipped the same way. Existing data is never deleted to make
  room for errors.
* Every run logs a summary line per source: `added / updated / unchanged /
  failed` plus per-kind breakdown.

## Credentials (Blizzard source only)

The seed source needs **nothing**. The Blizzard source needs an OAuth
`client_credentials` app from <https://develop.battle.net>, provided via
environment (never committed):

| Env var | Meaning | Default |
|---|---|---|
| `BNET_CLIENT_ID` | OAuth client id | *(required for blizzard)* |
| `BNET_CLIENT_SECRET` | OAuth client secret | *(required for blizzard)* |
| `BNET_REGION` | `us` \| `eu` \| `kr` \| `tw` | `us` |
| `BNET_LOCALE` | e.g. `en_US` | `en_US` |
| `BNET_NAMESPACE` | e.g. `dynamic-us` | derived from region |
| `WOW_DB_PATH` | SQLite store path | `./data/wow.db` |

Without creds, `--source all`/`--source blizzard` skip cleanly (warning, not
failure) — safe for cron on machines that never get credentials. Rate limits:
the client throttles to ~110 ms between requests (well inside the documented
36,000 req/hr) and honors `retry_after`/backoff on 429/5xx.

## Query API

Python (used by the bot / ingestion service):

```python
from wowdata.store import WowStore
from wowdata.query import WowQuery

wq = WowQuery(WowStore("/app/data/wow.db"))
wq.lookup("Thunderfury")                 # exact -> alias -> prefix -> fuzzy
wq.lookup("Illidan", kind="npc")         # kind-filtered
wq.get_by_id("item", "19019")            # includes aliases
wq.search("blackwing", kind="instance")  # names + aliases + summaries
wq.relations("item", "19364")            # {"out": [...], "in": [...]} resolved
```

HTTP (mounted on the existing FastAPI app, `src/api_server.py`):

| Route | Purpose |
|---|---|
| `GET /wow/lookup?name=&kind=` | best-match lookup, relations included; 404 on no match |
| `GET /wow/search?q=&kind=&limit=` | substring search |
| `GET /wow/entity/{kind}/{external_id}` | get-by-id + relations |
| `GET /wow/entity/{kind}/{external_id}/relations` | relations only |
| `GET /wow/stats` | row counts per kind |
| `GET /wow/resolve?raw=&limit=` | name normalization → ranked candidates (see below) |

`create_app(..., wow_query=...)` accepts an injected query object (tests do
this); otherwise the store is opened lazily from `settings.wow_db_path`, so
the app boots fine before the first sync (queries return empty/404).

## Name normalization & alias resolution (t_0ae74e35)

`src/wowdata/names.py` — standalone, stdlib-only (no bot/network/FastAPI
dependency). Given a raw user string it returns confidence-ordered
`Candidate`s for the data layer to query:

```python
from wowdata.names import NameResolver, normalize

normalize("naxx")                      # -> [Candidate(Naxxramas, alias, 0.97)]
normalize("Thuderfury - Area 52")      # typo + realm suffix -> Thunderfury… (realm="Area 52")
normalize("ony")                       # ambiguous: Onyxia vs Onyxia's Lair, flagged
NameResolver.from_store(store)         # data file + wow_entity/wow_alias index
```

* **Match ladder:** realm-suffix strip → exact alias → exact name → fuzzy
  (bounded Levenshtein ≤ 2). Keys are NFKD accent-folded, case/punctuation/
  whitespace-insensitive (`"Ahn'Qiraj"` == `"ahnqiraj"`).
* **Ambiguity is surfaced, never silently resolved:** near-tied (gap <
  `AMBIGUITY_GAP`) candidates across different canonical names all come back
  with `ambiguous=True`; callers must ask the user or branch on kind.
* **Alias table is data, not code:** `src/wowdata/names_data.json` (raids,
  bosses, expansions — WoD/BfA/TBC…, BiS, legendaries, realms). Extend it
  without touching `names.py`; verify new entries against warcraft.wiki.gg.
* **Garbage-safe:** empty/None/non-string/symbol input returns `[]`, never raises.
* Tests: `tests/test_wow_names.py` (50 cases: exact names, aliases, typos,
  realm suffixes, mixed case, accents, whitespace, ambiguity, store
  integration, garbage contract) + `/wow/resolve` route tests in
  `test_wow_api.py`.

## Fixture corpus & tests

`src/wowdata/fixtures/wow_seed.json` is the offline seed. IDs `19019`
(Thunderfury), `7787` (Rise, Thunderfury!), `19364` (Ashkandi) and `11583`
(Nefarian) are real, verified against wowhead.com; every other `external_id`
is fixture-local (`fixture-` prefix) and illustrative only. The corpus covers
all entity kinds and cross-entity relations (item→quest reward, item→creature
drop, instance→boss, quest chains).

```bash
.venv/bin/python -m pytest tests/            # full suite (218 tests)
.venv/bin/python -m pytest tests/test_wow_*.py -v   # data layer only
```

Test files: `test_wow_store.py` (upsert states, idempotency primitives,
error journal), `test_wow_query.py` (15+ known-good lookups),
`test_wow_sync.py` (double-run acceptance, partial failure, stubbed Blizzard
sync), `test_wow_blizzard.py` (OAuth caching, 429 retry, pagination,
normalization — all against a stub transport), `test_wow_api.py` (HTTP routes
via TestClient).

## Known gaps / follow-ups

* Blizzard credentials are not held by the team yet (blocker #1 in
  `docs/wow-data-sources.md`); until then production syncs run `--source seed`
  and the Blizzard path stays stub-tested only.
* Relation extraction from Blizzard payloads is minimal (quest→reward items);
  creature drops / item sources need the wiki cross-reference or ForeverDB.
* No scheduled job yet — wiring `wow-sync` into the APScheduler daily slot is
  a small follow-up once creds/cadence are decided.