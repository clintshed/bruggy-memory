"""Sync orchestration + CLI for the WoW structured data layer (t_347f8adb).

Usage::

    python -m wowdata.sync --source seed                 # offline fixture sync
    python -m wowdata.sync --source blizzard --region us # live (needs creds)
    python -m wowdata.sync --source all --db data/wow.db

Contract (task t_347f8adb):

* **Idempotent** — re-running never duplicates rows (UNIQUE keys + content
  hash guard; unchanged rows are counted, not rewritten).
* **Partial-failure safe** — each record is written in its own transaction;
  a bad record is journaled to ``wow_error`` and the run continues.
* **Rate-limit aware** — the Blizzard client throttles and backs off on
  429/5xx (see :mod:`wowdata.blizzard`); a failing collection is skipped,
  never fatal to the whole run.
* **Summary logging** — every run ends with a structured summary of rows
  added / updated / unchanged / failed per source and kind.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .blizzard import (
    BlizzardClient,
    normalize_blizzard,
)
from .schema_paths import DEFAULT_SEED_PATH
from .store import EntityRecord, WowStore, utc_now_iso

logger = logging.getLogger("wowdata.sync")

#: Collections walked for each kind during a Blizzard sync.
KIND_COLLECTIONS = {
    "item": "item",
    "quest": "quest",
    "npc": "creature",
    "achievement": "achievement",
    "realm": "realm",
    "profession": "profession",
    "talent": "talent",
}


# --------------------------------------------------------------------------- #
# seed source
# --------------------------------------------------------------------------- #
def load_seed_records(path: Path | str = DEFAULT_SEED_PATH) -> List[EntityRecord]:
    """Load the fixture corpus. Raises on missing/invalid file (fatal)."""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    raw = data.get("entities") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise ValueError(f"{p}: expected a list under 'entities'")
    records: List[EntityRecord] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{p}: entity #{i} is not an object")
        records.append(
            EntityRecord(
                kind=str(item.get("kind", "")),
                external_id=str(item.get("external_id", "")),
                name=str(item.get("name", "")),
                aliases=[str(a) for a in item.get("aliases", [])],
                summary=str(item.get("summary", "")),
                url=str(item.get("url", "")),
                source="seed",
                payload=item.get("payload") or {},
                relations=item.get("relations") or [],
                fetched_at=str(item.get("fetched_at") or ""),
            )
        )
    return records


# --------------------------------------------------------------------------- #
# generic record writer (seed + blizzard share it)
# --------------------------------------------------------------------------- #
def sync_records(
    store: WowStore,
    source: str,
    records: Sequence[EntityRecord],
    run_id: str,
) -> Dict[str, Any]:
    """Upsert every record; journal failures; return a summary dict.

    Never raises for per-record problems — only for a store that is entirely
    unusable (in which case there is nothing sensible to do but propagate).
    """
    summary: Dict[str, Any] = {
        "source": source,
        "added": 0,
        "updated": 0,
        "unchanged": 0,
        "failed": 0,
        "by_kind": {},
        "errors": [],
    }
    for rec in records:
        kind = rec.kind or "?"
        bucket = summary["by_kind"].setdefault(
            kind, {"added": 0, "updated": 0, "unchanged": 0, "failed": 0}
        )
        try:
            result = store.upsert_entity(rec)
        except Exception as exc:  # noqa: BLE001 — journal + continue is the contract
            summary["failed"] += 1
            bucket["failed"] += 1
            err = {"kind": kind, "external_id": rec.external_id, "error": str(exc)}
            summary["errors"].append(err)
            store.record_error(run_id, source, kind, rec.external_id, str(exc))
            logger.warning("sync record failed (%s/%s): %s", kind, rec.external_id, exc)
            continue
        summary[result.status] += 1
        bucket[result.status] += 1

    store.set_sync_state(source, "*", utc_now_iso())
    return summary


# --------------------------------------------------------------------------- #
# blizzard source
# --------------------------------------------------------------------------- #
def _fresh_cutoff(ttl_days: float) -> Optional[str]:
    if ttl_days <= 0:
        return None
    return (datetime.now(timezone.utc) - timedelta(days=ttl_days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def sync_blizzard(
    store: WowStore,
    client: BlizzardClient,
    run_id: str,
    kinds: Optional[Sequence[str]] = None,
    max_pages: Optional[int] = None,
    max_details: Optional[int] = None,
    ttl_days: float = 0.0,
) -> Dict[str, Any]:
    """Walk Blizzard index collections, fetch details, upsert.

    Collection-level failures (404 / auth / network exhaustion) are logged and
    skipped — one dead collection never aborts the rest of the run.
    """
    summary: Dict[str, Any] = {
        "source": "blizzard",
        "added": 0,
        "updated": 0,
        "unchanged": 0,
        "failed": 0,
        "skipped_fresh": 0,
        "by_kind": {},
        "errors": [],
        "collections_skipped": [],
    }
    wanted = [k for k in (kinds or KIND_COLLECTIONS.keys()) if k in KIND_COLLECTIONS]
    cutoff = _fresh_cutoff(ttl_days)
    details_fetched = 0

    for kind in wanted:
        collection = KIND_COLLECTIONS[kind]
        bucket = summary["by_kind"].setdefault(
            kind, {"added": 0, "updated": 0, "unchanged": 0, "failed": 0}
        )
        index_records: List[Dict[str, Any]] = []
        try:
            for rec in client.iter_index(collection, max_pages=max_pages):
                index_records.append(rec)
        except Exception as exc:  # noqa: BLE001 — collection-level skip
            summary["collections_skipped"].append({"kind": kind, "error": str(exc)})
            summary["errors"].append({"kind": kind, "external_id": "", "error": f"index: {exc}"})
            store.record_error(run_id, "blizzard", kind, "", f"index: {exc}")
            logger.warning("blizzard collection %s skipped: %s", kind, exc)
            continue

        for entry in index_records:
            if max_details is not None and details_fetched >= max_details:
                break
            ext_id = str(entry.get("id") or entry.get("key", {}).get("id") or "").strip()
            if not ext_id:
                continue
            # TTL cache discipline: skip detail fetch for rows already fresh.
            if cutoff:
                existing = store.get_entity(kind, ext_id)
                if existing and (existing.get("fetched_at") or "") >= cutoff:
                    summary["skipped_fresh"] += 1
                    continue
            try:
                detail = client.detail(collection, ext_id)
            except Exception as exc:  # noqa: BLE001 — record-level skip
                summary["failed"] += 1
                bucket["failed"] += 1
                summary["errors"].append({"kind": kind, "external_id": ext_id, "error": str(exc)})
                store.record_error(run_id, "blizzard", kind, ext_id, str(exc))
                continue
            details_fetched += 1
            if detail is None:
                continue  # 404: entity gone upstream; not an error
            norm = normalize_blizzard(collection, detail)
            if norm is None:
                continue
            rec = EntityRecord(
                kind=norm["kind"],
                external_id=norm["external_id"],
                name=norm["name"],
                aliases=norm["aliases"],
                summary=norm["summary"],
                url=norm["url"],
                source="blizzard",
                payload=norm["payload"],
                relations=norm["relations"],
                fetched_at=utc_now_iso(),
            )
            try:
                result = store.upsert_entity(rec)
            except Exception as exc:  # noqa: BLE001
                summary["failed"] += 1
                bucket["failed"] += 1
                summary["errors"].append({"kind": kind, "external_id": ext_id, "error": str(exc)})
                store.record_error(run_id, "blizzard", kind, ext_id, str(exc))
                continue
            summary[result.status] += 1
            bucket[result.status] += 1

    store.set_sync_state("blizzard", "*", utc_now_iso())
    return summary


# --------------------------------------------------------------------------- #
# top-level run
# --------------------------------------------------------------------------- #
def run_sync(
    db_path: str | Path,
    sources: Sequence[str] = ("seed",),
    fixtures_path: Optional[Path | str] = None,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    region: str = "us",
    locale: str = "en_US",
    namespace: Optional[str] = None,
    kinds: Optional[Sequence[str]] = None,
    max_pages: Optional[int] = None,
    max_details: Optional[int] = None,
    ttl_days: float = 0.0,
    transport=None,
) -> Dict[str, Any]:
    """Run one sync across the requested sources; return the full summary.

    ``sources`` may contain ``seed`` and/or ``blizzard`` (or ``all``). A
    Blizzard sync without credentials is skipped with a warning, not an error,
    so ``--source all`` stays safe on machines without ``BNET_*`` env vars.
    """
    run_id = uuid.uuid4().hex[:12]
    store = WowStore(db_path)
    report: Dict[str, Any] = {"run_id": run_id, "db_path": str(db_path), "sources": {}}
    try:
        for source in sources:
            if source == "seed":
                path = fixtures_path or DEFAULT_SEED_PATH
                records = load_seed_records(path)
                report["sources"]["seed"] = sync_records(store, "seed", records, run_id)
            elif source == "blizzard":
                if not client_id or not client_secret:
                    msg = "BNET_CLIENT_ID / BNET_CLIENT_SECRET not set; skipping blizzard source"
                    report["sources"]["blizzard"] = {
                        "source": "blizzard", "skipped": msg, "added": 0, "updated": 0,
                        "unchanged": 0, "failed": 0, "by_kind": {}, "errors": [],
                    }
                    logger.warning(msg)
                    continue
                client = BlizzardClient(
                    client_id=client_id,
                    client_secret=client_secret,
                    region=region,
                    locale=locale,
                    namespace=namespace,
                    **({"transport": transport} if transport else {}),
                )
                report["sources"]["blizzard"] = sync_blizzard(
                    store, client, run_id,
                    kinds=kinds, max_pages=max_pages, max_details=max_details, ttl_days=ttl_days,
                )
            else:
                raise ValueError(f"unknown source {source!r} (expected seed|blizzard|all)")
        report["counts"] = store.counts()
        report["total_entities"] = store.total()
        report["errors_this_run"] = store.errors_for_run(run_id)
    finally:
        store.close()
    return report


def _print_summary(report: Dict[str, Any]) -> None:
    for name, s in report.get("sources", {}).items():
        if "skipped" in s:
            logger.warning("[%s] skipped: %s", name, s["skipped"])
            continue
        logger.info(
            "[%s] added=%d updated=%d unchanged=%d failed=%d by_kind=%s",
            name, s["added"], s["updated"], s["unchanged"], s.get("failed", 0),
            json.dumps(s.get("by_kind", {}), sort_keys=True),
        )
        for coll in s.get("collections_skipped", []):
            logger.warning("[%s] collection %s skipped: %s", name, coll["kind"], coll["error"])
    logger.info(
        "sync run %s done: total_entities=%d counts=%s",
        report["run_id"], report["total_entities"], json.dumps(report["counts"], sort_keys=True),
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m wowdata.sync",
        description="Sync the WoW structured data layer (idempotent, re-runnable).",
    )
    parser.add_argument("--db", default="./data/wow.db", help="SQLite database path")
    parser.add_argument(
        "--source", default="all", choices=["seed", "blizzard", "all"],
        help="which source(s) to sync (default: all; blizzard is skipped without creds)",
    )
    parser.add_argument("--fixtures", default=None, help="override seed fixture JSON path")
    parser.add_argument("--region", default="us", help="Blizzard region (us|eu|kr|tw)")
    parser.add_argument("--locale", default="en_US")
    parser.add_argument("--namespace", default=None, help="e.g. dynamic-us (derived from region)")
    parser.add_argument("--kinds", default=None, help="comma-separated kind filter for blizzard")
    parser.add_argument("--max-pages", type=int, default=None, help="cap index pages per collection")
    parser.add_argument("--max-details", type=int, default=None, help="cap detail fetches overall")
    parser.add_argument("--ttl-days", type=float, default=0.0,
                        help="skip detail fetch for rows fetched within this many days (0 = always)")
    parser.add_argument("--json", action="store_true", help="print the JSON summary to stdout")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    sources = ["seed", "blizzard"] if args.source == "all" else [args.source]
    kinds = [k.strip() for k in args.kinds.split(",")] if args.kinds else None
    try:
        report = run_sync(
            db_path=args.db,
            sources=sources,
            fixtures_path=args.fixtures,
            client_id=os.environ.get("BNET_CLIENT_ID"),
            client_secret=os.environ.get("BNET_CLIENT_SECRET"),
            region=args.region,
            locale=args.locale,
            namespace=args.namespace,
            kinds=kinds,
            max_pages=args.max_pages,
            max_details=args.max_details,
            ttl_days=args.ttl_days,
        )
    except Exception as exc:  # noqa: BLE001 — fatal (bad db path / bad fixtures)
        logger.error("sync run failed: %s", exc)
        return 1

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        _print_summary(report)
    # Non-zero exit when every record of a requested source failed — signals
    # a broken pipeline to cron without failing on partial errors.
    hard_fail = any(
        s.get("failed", 0) > 0
        and s.get("added", 0) + s.get("updated", 0) + s.get("unchanged", 0) == 0
        for s in report["sources"].values()
        if "skipped" not in s
    )
    return 2 if hard_fail else 0


if __name__ == "__main__":
    sys.exit(main())