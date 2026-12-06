"""SQLite store for the WoW structured data layer (t_347f8adb).

Idempotent entity upserts keyed ``UNIQUE(kind, external_id)`` with a
``payload_hash`` content guard: a re-run of the sync never duplicates rows
and never rewrites a row whose normalized content is unchanged. Every write
happens inside a transaction; a failing record is journaled to ``wow_error``
and the rest of the run continues (no partial-corruption of existing data).

The store is deliberately dependency-free (stdlib :mod:`sqlite3` only) so it
can run inside the app container, in tests, and from the CLI alike.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .schema_paths import SCHEMA_SQL_PATH

#: Canonical entity kinds understood by the data layer.
KINDS = (
    "item",
    "quest",
    "npc",
    "achievement",
    "profession",
    "talent",
    "realm",
    "instance",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm(s: Optional[str]) -> str:
    return " ".join((s or "").split()).strip()


def content_hash(name: str, summary: str, url: str, payload: Any) -> str:
    """sha256 over the normalized content of a record.

    Only fields that a human would consider "the entity's data" go into the
    hash; ``source``/``fetched_at`` bookkeeping does not, so switching a row
    from ``seed`` to ``blizzard`` provenance without content change is not an
    "update".
    """
    blob = json.dumps(
        {"name": _norm(name), "summary": _norm(summary), "url": _norm(url), "payload": payload},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class EntityRecord:
    """One normalized entity as produced by any sync source."""

    kind: str
    external_id: str
    name: str
    aliases: List[str] = field(default_factory=list)
    summary: str = ""
    url: str = ""
    source: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    relations: List[Dict[str, str]] = field(default_factory=list)
    fetched_at: str = ""

    def validate(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown kind {self.kind!r} (expected one of {KINDS})")
        if not _norm(self.external_id):
            raise ValueError("external_id is required")
        if not _norm(self.name):
            raise ValueError(f"name is required for {self.kind}/{self.external_id}")


@dataclass
class UpsertResult:
    status: str  # added | updated | unchanged
    entity_id: int
    hash: str


class WowStore:
    """Thin, transactional wrapper over the ``wow_*`` tables."""

    def __init__(self, db_path: str | Path = ":memory:", init: bool = True):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the FastAPI layer calls us from its worker
        # threads while the store was constructed on the request thread. All
        # access is serialized through ``self._lock`` so a single connection
        # stays safe; SQLite's own per-statement locking is not enough for
        # our multi-statement upsert transactions.
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.conn.execute("PRAGMA journal_mode=WAL")
        if init:
            self.init_schema()

    # ------------------------------------------------------------------ #
    # schema / lifecycle
    # ------------------------------------------------------------------ #
    def init_schema(self) -> None:
        sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
        self.conn.executescript(sql)
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "WowStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ #
    # writes
    # ------------------------------------------------------------------ #
    def upsert_entity(self, rec: EntityRecord) -> UpsertResult:
        """Idempotent upsert of one entity + its aliases + its relations.

        Returns ``added`` / ``updated`` / ``unchanged``. Raises on invalid
        records *before* touching the database, so callers can journal the
        failure and continue with the next record.
        """
        rec.validate()
        name = _norm(rec.name)
        summary = _norm(rec.summary)
        url = _norm(rec.url)
        h = content_hash(name, summary, url, rec.payload)
        fetched_at = rec.fetched_at or utc_now_iso()
        now = utc_now_iso()

        def _write():
            """Full transaction under the store lock. Returns (status, entity_id)."""
            cur = self.conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                row = cur.execute(
                    "SELECT id, payload_hash FROM wow_entity WHERE kind=? AND external_id=?",
                    (rec.kind, str(rec.external_id)),
                ).fetchone()
                payload_json = json.dumps(rec.payload, sort_keys=True, ensure_ascii=False, default=str)

                if row is None:
                    cur.execute(
                        """INSERT INTO wow_entity
                           (kind, external_id, name, name_lower, summary, url, source,
                            payload, payload_hash, fetched_at, created_at, updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (rec.kind, str(rec.external_id), name, name.lower(), summary, url,
                         rec.source, payload_json, h, fetched_at, now, now),
                    )
                    entity_id = cur.execute("SELECT last_insert_rowid()").fetchone()[0]
                    status = "added"
                elif row["payload_hash"] == h:
                    entity_id = row["id"]
                    # Still refresh provenance bookkeeping without touching content.
                    cur.execute(
                        "UPDATE wow_entity SET source=?, fetched_at=? WHERE id=?",
                        (rec.source, fetched_at, entity_id),
                    )
                    status = "unchanged"
                else:
                    entity_id = row["id"]
                    cur.execute(
                        """UPDATE wow_entity SET name=?, name_lower=?, summary=?, url=?,
                           source=?, payload=?, payload_hash=?, fetched_at=?, updated_at=?
                           WHERE id=?""",
                        (name, name.lower(), summary, url, rec.source, payload_json,
                         h, fetched_at, now, entity_id),
                    )
                    status = "updated"

                ext = str(rec.external_id)
                for alias in rec.aliases:
                    a = _norm(alias)
                    if not a or a.lower() == name.lower():
                        continue
                    cur.execute(
                        """INSERT INTO wow_alias (kind, external_id, alias, alias_lower)
                           VALUES (?,?,?,?)
                           ON CONFLICT(kind, external_id, alias_lower) DO UPDATE SET alias=excluded.alias""",
                        (rec.kind, ext, a, a.lower()),
                    )
                for rel in rec.relations:
                    dst_kind = _norm(rel.get("dst_kind"))
                    dst_ext = _norm(rel.get("dst_external_id"))
                    rel_type = _norm(rel.get("rel_type")) or "related_to"
                    if not dst_kind or not dst_ext:
                        continue
                    cur.execute(
                        """INSERT INTO wow_relation
                           (src_kind, src_external_id, rel_type, dst_kind, dst_external_id, note)
                           VALUES (?,?,?,?,?,?)
                           ON CONFLICT(src_kind, src_external_id, rel_type, dst_kind, dst_external_id)
                           DO UPDATE SET note=excluded.note""",
                        (rec.kind, ext, rel_type, dst_kind, dst_ext, _norm(rel.get("note"))),
                    )
                self.conn.commit()
                return status, entity_id
            except Exception:
                self.conn.rollback()
                raise

        with self._lock:
            status, entity_id = _write()
        return UpsertResult(status=status, entity_id=entity_id, hash=h)

    def record_error(self, run_id: str, source: str, kind: str, external_id: str, error: str) -> None:
        """Journal one partial failure; never raises (errors must not cascade)."""
        try:
            with self._lock:
                self.conn.execute(
                    "INSERT INTO wow_error (run_id, source, kind, external_id, error) VALUES (?,?,?,?,?)",
                    (run_id, source, kind or "", external_id or "", str(error)[:2000]),
                )
                self.conn.commit()
        except sqlite3.Error:
            # Last-resort: the journal itself failed. Log-and-move-on is the
            # contract; a broken journal must not kill the run.
            pass

    def set_sync_state(self, source: str, kind: str, watermark: str) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT INTO wow_sync_state (source, kind, watermark, updated_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(source, kind) DO UPDATE SET watermark=excluded.watermark,
                                                            updated_at=excluded.updated_at""",
                (source, kind, watermark, utc_now_iso()),
            )
            self.conn.commit()

    def get_sync_state(self, source: str, kind: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT watermark FROM wow_sync_state WHERE source=? AND kind=?",
            (source, kind),
        ).fetchone()
        return row["watermark"] if row else None

    # ------------------------------------------------------------------ #
    # reads
    # ------------------------------------------------------------------ #
    @staticmethod
    def _row_to_entity(row: sqlite3.Row) -> Dict[str, Any]:
        try:
            payload = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        return {
            "id": row["id"],
            "kind": row["kind"],
            "external_id": row["external_id"],
            "name": row["name"],
            "summary": row["summary"],
            "url": row["url"],
            "source": row["source"],
            "payload": payload,
            "fetched_at": row["fetched_at"],
            "updated_at": row["updated_at"],
        }

    def get_entity(self, kind: str, external_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM wow_entity WHERE kind=? AND external_id=?",
            (kind, str(external_id)),
        ).fetchone()
        return self._row_to_entity(row) if row else None

    def get_aliases(self, kind: str, external_id: str) -> List[str]:
        rows = self.conn.execute(
            "SELECT alias FROM wow_alias WHERE kind=? AND external_id=? ORDER BY alias",
            (kind, str(external_id)),
        ).fetchall()
        return [r["alias"] for r in rows]

    def counts(self) -> Dict[str, int]:
        rows = self.conn.execute(
            "SELECT kind, COUNT(*) AS n FROM wow_entity GROUP BY kind ORDER BY kind"
        ).fetchall()
        return {r["kind"]: r["n"] for r in rows}

    def total(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM wow_entity").fetchone()["n"]

    def errors_for_run(self, run_id: str) -> List[Dict[str, str]]:
        rows = self.conn.execute(
            "SELECT source, kind, external_id, error FROM wow_error WHERE run_id=? ORDER BY id",
            (run_id,),
        ).fetchall()
        return [dict(r) for r in rows]