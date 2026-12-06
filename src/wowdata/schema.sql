-- bruggy-memory WoW structured data layer schema (t_347f8adb).
--
-- Normalized entity store for the game-data layer described in
-- docs/wow-data-sources.md (layer B: structured item/quest/npc/... cache).
-- Mirrors config/schema.sql conventions: plain SQLite, idempotent DDL
-- (CREATE ... IF NOT EXISTS), JSON payload columns, datetime('now') defaults.
--
-- Idempotency model: every entity is keyed UNIQUE(kind, external_id) and
-- carries a payload_hash of its normalized content. The sync writer skips
-- rows whose hash is unchanged, so re-running a sync never duplicates and
-- never rewrites untouched rows.

PRAGMA foreign_keys = ON;

-- Core entity table. `kind` is one of:
--   item | quest | npc | achievement | profession | talent | realm | instance
CREATE TABLE IF NOT EXISTS wow_entity (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT    NOT NULL,
    external_id   TEXT    NOT NULL,          -- Blizzard id (or fixture id)
    name          TEXT    NOT NULL,
    name_lower    TEXT    NOT NULL,          -- normalized lookup key
    summary       TEXT    NOT NULL DEFAULT '',
    url           TEXT    NOT NULL DEFAULT '',
    source        TEXT    NOT NULL DEFAULT '',   -- blizzard | seed | wiki
    payload       TEXT    NOT NULL DEFAULT '{}', -- raw upstream JSON
    payload_hash  TEXT    NOT NULL DEFAULT '',   -- sha256 of normalized content
    fetched_at    TEXT    NOT NULL DEFAULT '',   -- ISO-8601 of last fetch
    created_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (kind, external_id)
);

CREATE INDEX IF NOT EXISTS idx_wow_entity_kind ON wow_entity(kind);
CREATE INDEX IF NOT EXISTS idx_wow_entity_name ON wow_entity(name_lower);

-- Aliases / short names for fuzzy + exact lookup ("Thunderfury" -> 19019).
CREATE TABLE IF NOT EXISTS wow_alias (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT    NOT NULL,
    external_id TEXT    NOT NULL,
    alias       TEXT    NOT NULL,
    alias_lower TEXT    NOT NULL,
    UNIQUE (kind, external_id, alias_lower)
);

CREATE INDEX IF NOT EXISTS idx_wow_alias_lower ON wow_alias(alias_lower);

-- Cross-entity relations (item -> source quest / creature, quest -> reward...).
-- One direction per row; the query layer resolves both directions.
CREATE TABLE IF NOT EXISTS wow_relation (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    src_kind        TEXT NOT NULL,
    src_external_id TEXT NOT NULL,
    rel_type        TEXT NOT NULL,           -- reward_of | dropped_by | ...
    dst_kind        TEXT NOT NULL,
    dst_external_id TEXT NOT NULL,
    note            TEXT NOT NULL DEFAULT '',
    UNIQUE (src_kind, src_external_id, rel_type, dst_kind, dst_external_id)
);

CREATE INDEX IF NOT EXISTS idx_wow_rel_src ON wow_relation(src_kind, src_external_id);
CREATE INDEX IF NOT EXISTS idx_wow_rel_dst ON wow_relation(dst_kind, dst_external_id);

-- Per-source/kind watermark + last-run bookkeeping (same idea as the pull
-- layer's watermark.json, kept in-database for the structured layer).
CREATE TABLE IF NOT EXISTS wow_sync_state (
    source     TEXT NOT NULL,
    kind       TEXT NOT NULL,
    watermark  TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (source, kind)
);

-- Partial-failure journal: a bad record is logged here and the rest of the
-- run continues; nothing existing is ever deleted to make room for errors.
CREATE TABLE IF NOT EXISTS wow_error (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_wow_error_run ON wow_error(run_id);