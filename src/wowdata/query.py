"""Query API for the WoW structured data layer (t_347f8adb).

The bot-facing surface over :class:`~wowdata.store.WowStore`:

* :meth:`WowQuery.lookup`    — name -> entity, with exact / alias / prefix /
                               fuzzy (difflib) matching.
* :meth:`WowQuery.get_by_id` — kind + external_id -> entity (+ aliases).
* :meth:`WowQuery.search`    — substring search across names, aliases, summaries.
* :meth:`WowQuery.relations` — cross-entity relations in both directions,
                               with destination entities resolved by name.

All methods are synchronous and read-only; the store is injected so tests can
point them at a fixture-backed SQLite file (or ``:memory:``).
"""
from __future__ import annotations

import difflib
import re
from typing import Any, Dict, List, Optional

from .store import WowStore, _norm

#: Below this similarity ratio a fuzzy candidate is discarded.
FUZZY_THRESHOLD = 0.72
#: Cap on how many candidate names the fuzzy pass scans per lookup.
FUZZY_CANDIDATE_CAP = 20000

_WS_RE = re.compile(r"\s+")


def _squash(s: str) -> str:
    return _WS_RE.sub(" ", (s or "").strip().lower())


class WowQuery:
    def __init__(self, store: WowStore):
        self.store = store

    # ------------------------------------------------------------------ #
    # helpers
    # ------------------------------------------------------------------ #
    def _with_aliases(self, entity: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if entity is None:
            return None
        entity = dict(entity)
        entity["aliases"] = self.store.get_aliases(entity["kind"], entity["external_id"])
        return entity

    # ------------------------------------------------------------------ #
    # get-by-id
    # ------------------------------------------------------------------ #
    def get_by_id(self, kind: str, external_id: str) -> Optional[Dict[str, Any]]:
        """Exact get by (kind, external_id); includes aliases, or None."""
        return self._with_aliases(self.store.get_entity(kind, str(external_id)))

    # ------------------------------------------------------------------ #
    # lookup by name (exact -> alias -> prefix -> fuzzy)
    # ------------------------------------------------------------------ #
    def lookup(
        self,
        name: str,
        kind: Optional[str] = None,
        include_relations: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Best-match lookup for a human-typed name.

        Match ladder (first hit wins):
        1. exact ``name`` (case/whitespace-insensitive), optionally kind-filtered
        2. exact alias
        3. name/alias prefix (longest-first among candidates)
        4. fuzzy (difflib ratio >= :data:`FUZZY_THRESHOLD`)

        Returns the entity dict (with ``aliases`` and ``match_type``) or None.
        """
        q = _squash(name)
        if not q:
            return None

        kinds = (kind,) if kind else None

        def _kinds_ok(row_kind: str) -> bool:
            return kinds is None or row_kind in kinds

        conn = self.store.conn
        # 1. exact name
        sql = "SELECT * FROM wow_entity WHERE name_lower=?"
        args: List[Any] = [q]
        if kinds:
            sql += " AND kind IN (%s)" % ",".join("?" * len(kinds))
            args += list(kinds)
        sql += " ORDER BY length(name) LIMIT 1"
        row = conn.execute(sql, args).fetchone()
        if row:
            ent = self._with_aliases(self.store._row_to_entity(row))
            assert ent is not None  # row exists => entity dict is built
            ent["match_type"] = "exact"
            if include_relations:
                ent["relations"] = self.relations(ent["kind"], ent["external_id"])
            return ent

        # 2. exact alias
        asql = "SELECT a.kind, a.external_id FROM wow_alias a WHERE a.alias_lower=?"
        aargs: List[Any] = [q]
        if kinds:
            asql += " AND a.kind IN (%s)" % ",".join("?" * len(kinds))
            aargs += list(kinds)
        for arow in conn.execute(asql, aargs):
            ent = self.get_by_id(arow["kind"], arow["external_id"])
            if ent:
                assert ent is not None
                ent["match_type"] = "alias"
                if include_relations:
                    ent["relations"] = self.relations(ent["kind"], ent["external_id"])
                return ent

        # 3. prefix match on names, then aliases
        prow = conn.execute(
            "SELECT * FROM wow_entity WHERE name_lower LIKE ? ORDER BY length(name_lower) LIMIT 5",
            (q + "%",),
        ).fetchall()
        if prow:
            ent = self._with_aliases(self.store._row_to_entity(prow[0]))
            ent["match_type"] = "prefix"
            return ent
        aprow = conn.execute(
            "SELECT a.kind, a.external_id FROM wow_alias a WHERE a.alias_lower LIKE ? LIMIT 5",
            (q + "%",),
        ).fetchall()
        for arow in aprow:
            ent = self.get_by_id(arow["kind"], arow["external_id"])
            if ent:
                ent["match_type"] = "prefix"
                return ent

        # 4. fuzzy over names + aliases
        best: Optional[tuple] = None  # (ratio, kind, external_id, matched_text)
        rows = conn.execute(
            "SELECT kind, external_id, name FROM wow_entity LIMIT ?", (FUZZY_CANDIDATE_CAP,)
        ).fetchall()
        for r in rows:
            ratio = difflib.SequenceMatcher(None, q, _squash(r["name"])).ratio()
            if ratio >= FUZZY_THRESHOLD and (best is None or ratio > best[0]):
                best = (ratio, r["kind"], r["external_id"], r["name"])
        for r in conn.execute(
            "SELECT kind, external_id, alias FROM wow_alias LIMIT ?", (FUZZY_CANDIDATE_CAP,)
        ):
            ratio = difflib.SequenceMatcher(None, q, _squash(r["alias"])).ratio()
            if ratio >= FUZZY_THRESHOLD and (best is None or ratio > best[0]):
                best = (ratio, r["kind"], r["external_id"], r["alias"])
        if best:
            ent = self.get_by_id(best[1], best[2])
            if ent:
                ent["match_type"] = "fuzzy"
                ent["fuzzy_ratio"] = round(best[0], 3)
                return ent
        return None

    # ------------------------------------------------------------------ #
    # search
    # ------------------------------------------------------------------ #
    def search(
        self,
        query: str,
        kind: Optional[str] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """Substring search across names, aliases and summaries."""
        q = _squash(query)
        if not q or limit <= 0:
            return []
        like = f"%{q}%"
        conn = self.store.conn
        sql = """
            SELECT DISTINCT e.* FROM wow_entity e
            LEFT JOIN wow_alias a ON a.kind = e.kind AND a.external_id = e.external_id
            WHERE (e.name LIKE ? OR e.summary LIKE ? OR a.alias LIKE ?)
        """
        args: List[Any] = [like, like, like]
        if kind:
            sql += " AND e.kind = ?"
            args.append(kind)
        sql += " ORDER BY e.name LIMIT ?"
        args.append(max(1, min(int(limit), 100)))
        rows = conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            ent = self._with_aliases(self.store._row_to_entity(r))
            out.append(ent)
        return out

    # ------------------------------------------------------------------ #
    # relations (both directions, destinations resolved)
    # ------------------------------------------------------------------ #
    def relations(self, kind: str, external_id: str) -> Dict[str, List[Dict[str, Any]]]:
        """``{"out": [...], "in": [...]}`` with destination entities resolved.

        Each side lists ``{rel_type, direction, entity}`` where ``entity`` is
        the resolved target (or None if the target was never ingested).
        """
        ext = str(external_id)
        conn = self.store.conn
        out_rels, in_rels = [], []
        for r in conn.execute(
            "SELECT * FROM wow_relation WHERE src_kind=? AND src_external_id=? ORDER BY rel_type, dst_kind",
            (kind, ext),
        ):
            dst = self.get_by_id(r["dst_kind"], r["dst_external_id"])
            out_rels.append(
                {
                    "rel_type": r["rel_type"],
                    "direction": "out",
                    "note": r["note"],
                    "dst_kind": r["dst_kind"],
                    "dst_external_id": r["dst_external_id"],
                    "entity": dst,
                }
            )
        for r in conn.execute(
            "SELECT * FROM wow_relation WHERE dst_kind=? AND dst_external_id=? ORDER BY rel_type, src_kind",
            (kind, ext),
        ):
            src = self.get_by_id(r["src_kind"], r["src_external_id"])
            in_rels.append(
                {
                    "rel_type": r["rel_type"],
                    "direction": "in",
                    "note": r["note"],
                    "src_kind": r["src_kind"],
                    "src_external_id": r["src_external_id"],
                    "entity": src,
                }
            )
        return {"out": out_rels, "in": in_rels}