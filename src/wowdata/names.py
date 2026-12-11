"""Name normalization and alias resolution for WoW lookups (t_0ae74e35).

Standalone, stdlib-only module. Given a raw user-supplied string, produce
the canonical name(s) the WoW data layer (:class:`wowdata.query.WowQuery`,
``/wow/lookup``) can query with. No dependency on the bot, the network, or
FastAPI — importable and testable in isolation.

Pipeline (:meth:`NameResolver.normalize`):

1. **Realm suffix stripping** — ``"Frostmourne - Area 52"`` /
   ``"Frostmourne (Area 52)"`` resolve the base name and record the realm.
   If the base does not resolve, the full string is retried.
2. **Key normalization** — NFKD accent folding, case folding, punctuation
   and apostrophe stripping, whitespace collapsing
   (``normalize_key`` / :func:`squash_key`).
3. **Match ladder** (first tier that produces hits wins; within a tier all
   hits are kept):
   a. *exact alias* — :data:`names_data.json` plus the ``wow_alias`` table
   b. *exact name*  — canonical spellings from the data file plus
      ``wow_entity`` names (via :meth:`NameResolver.from_store`)
   c. *fuzzy*       — bounded Levenshtein distance <= ``MAX_FUZZY_DIST``
      against the whole index (typos like ``Thuderfury``)
4. **Ranking** — dedupe by canonical name (best confidence wins), sort by
   confidence descending. Ties at the top within :data:`AMBIGUITY_GAP`
   across *different* canonical names are surfaced with ``ambiguous=True``
   on every candidate — the module never silently picks a wrong one.

The alias table lives in ``names_data.json`` (data, not code) so it can be
extended without a code change. Garbage input (empty, non-string, symbols,
random words) returns an empty candidate list and never raises.
"""
from __future__ import annotations

import json
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: Bundled alias/name table (data file — extend it, not the code).
DATA_FILE = Path(__file__).resolve().parent / "names_data.json"

#: Top-two confidence gap below which different canonical names are
#: considered ambiguous and flagged instead of silently resolved.
AMBIGUITY_GAP = 0.15
#: Maximum Levenshtein distance accepted by the fuzzy tier.
MAX_FUZZY_DIST = 2
#: Fuzzy tier only runs for keys at least this long (short keys are noise).
MIN_FUZZY_LEN = 4
#: Confidence assigned to fuzzy matches, by edit distance.
FUZZY_CONFIDENCE = {1: 0.80, 2: 0.65}
#: Small penalty applied when a realm suffix was stripped from the input.
REALM_PENALTY = 0.98
#: Default number of candidates returned.
DEFAULT_LIMIT = 5

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_WS_RE = re.compile(r"\s+")
#: "Name (Realm)" trailing parenthetical.
_REALM_PAREN_RE = re.compile(r"\(([^()]+)\)\s*$")
#: "Name - Realm" / "Name – Realm" / "Name — Realm" dash separator.
_REALM_DASH_RE = re.compile(r"\s+[-\u2013\u2014]\s+")


# --------------------------------------------------------------------------- #
# public result type
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Candidate:
    """One ranked resolution for a raw user string."""

    canonical: str
    """Canonical name to query the data layer with."""
    kind: Optional[str] = None
    """Free-form entity-kind hint (item/npc/instance/expansion/...)."""
    confidence: float = 0.0
    """0..1; higher is better. Ties across canonical names => ambiguous."""
    match_type: str = "exact"
    """One of ``exact`` | ``alias`` | ``fuzzy``."""
    realm: Optional[str] = None
    """Realm suffix that was stripped from the input, if any."""
    ambiguous: bool = False
    """True when multiple canonical names are near-tied at the top."""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "canonical": self.canonical,
            "kind": self.kind,
            "confidence": round(self.confidence, 4),
            "match_type": self.match_type,
            "realm": self.realm,
            "ambiguous": self.ambiguous,
        }


# --------------------------------------------------------------------------- #
# normalization primitives
# --------------------------------------------------------------------------- #
def normalize_key(s: Optional[str]) -> str:
    """Lookup key: NFKD accent-folded, lowercased, punctuation -> space.

    ``"Kil'jaeden"`` -> ``"kil jaeden"``; ``"Zültrax"`` -> ``"zultrax"``.
    """
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = _NON_ALNUM_RE.sub(" ", s.lower())
    return _WS_RE.sub(" ", s).strip()


def squash_key(s: Optional[str]) -> str:
    """Whitespace-free variant of :func:`normalize_key` (apostrophe-free).

    ``"Ahn'Qiraj"`` -> ``"ahnqiraj"``; ``"Naxx 25"`` -> ``"naxx25"``.
    """
    return normalize_key(s).replace(" ", "")


def _both_keys(s: str) -> List[str]:
    """Distinct (normalized, squashed) lookup keys for a name/alias."""
    nk = normalize_key(s)
    sk = squash_key(s)
    keys = [nk] if nk else []
    if sk and sk != nk:
        keys.append(sk)
    return keys


def _split_realm(text: str) -> Tuple[str, Optional[str]]:
    """Split ``"Base - Realm"`` / ``"Base (Realm)"`` into (base, realm).

    Returns ``(text, None)`` when no realm-looking suffix is present.
    """
    t = (text or "").strip()
    m = _REALM_PAREN_RE.search(t)
    if m and m.start() > 0:
        base = t[: m.start()].strip()
        realm = m.group(1).strip()
        if base and realm:
            return base, realm
    parts = _REALM_DASH_RE.split(t)
    if len(parts) >= 2:
        base = parts[0].strip()
        realm = parts[1].strip()
        if base and realm:
            return base, realm
    return t, None


def _levenshtein_bounded(a: str, b: str, max_dist: int) -> Optional[int]:
    """Levenshtein distance, or None as soon as it exceeds ``max_dist``."""
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return None
    if la == 0:
        return lb if lb <= max_dist else None
    if lb == 0:
        return la if la <= max_dist else None
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        row_min = cur[0]
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ca == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > max_dist:
            return None
        prev = cur
    return prev[lb] if prev[lb] <= max_dist else None


def _fuzzy_matches(
    query: str, keys: Sequence[str], max_dist: int
) -> List[Tuple[int, str]]:
    """Index keys within ``max_dist`` of ``query``, nearest first."""
    out: List[Tuple[int, str]] = []
    q_len = len(query)
    for key in keys:
        if abs(len(key) - q_len) > max_dist:
            continue
        d = _levenshtein_bounded(query, key, max_dist)
        if d is not None and 0 < d <= max_dist:
            out.append((d, key))
    out.sort()
    return out


# --------------------------------------------------------------------------- #
# resolver
# --------------------------------------------------------------------------- #
class NameResolver:
    """Alias + known-name index with :meth:`normalize`.

    Two construction paths:

    * :meth:`from_data_file` — bundled ``names_data.json`` only (default;
      no database required).
    * :meth:`from_store` — data file **plus** the ``wow_entity`` /
      ``wow_alias`` tables of a :class:`wowdata.store.WowStore`, so synced
      entities resolve too.
    """

    def __init__(
        self,
        aliases: Optional[Dict[str, List[Tuple[str, Optional[str], float]]]] = None,
        known_names: Optional[Dict[str, Tuple[str, Optional[str]]]] = None,
    ) -> None:
        # alias key (normalized) -> [(canonical, kind, confidence), ...]
        self.aliases: Dict[str, List[Tuple[str, Optional[str], float]]] = aliases or {}
        # name key (normalized) -> (canonical, kind)
        self.known_names: Dict[str, Tuple[str, Optional[str]]] = known_names or {}
        # unified fuzzy index: squash key -> (canonical, kind)
        self._fuzzy_index: Dict[str, Tuple[str, Optional[str]]] = {}
        self._rebuild_fuzzy_index()

    # -- construction ------------------------------------------------------ #
    @classmethod
    def from_data_file(
        cls, path: Any = DATA_FILE, known_names: Optional[Dict[str, Tuple[str, Optional[str]]]] = None
    ) -> "NameResolver":
        """Build a resolver from the bundled (or given) JSON data file."""
        aliases: Dict[str, List[Tuple[str, Optional[str], float]]] = {}
        names: Dict[str, Tuple[str, Optional[str]]] = dict(known_names or {})
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for entry in data.get("aliases", []) or []:
            alias = entry.get("alias")
            canonical = entry.get("canonical")
            if not alias or not canonical:
                continue
            try:
                conf = float(entry.get("confidence", 0.9))
            except (TypeError, ValueError):
                conf = 0.9
            row = (canonical, entry.get("kind"), conf)
            for key in _both_keys(alias):
                aliases.setdefault(key, []).append(row)
        for entry in data.get("names", []) or []:
            name = entry.get("name")
            if not name:
                continue
            row = (name, entry.get("kind"))
            for key in _both_keys(name):
                names.setdefault(key, row)
        for bucket in aliases.values():
            bucket.sort(key=lambda t: -t[2])
        return cls(aliases=aliases, known_names=names)

    @classmethod
    def from_store(cls, store: Any, path: Any = DATA_FILE) -> "NameResolver":
        """Data-file resolver extended with a WowStore's names and aliases.

        Data-file entries win on key collisions (curated canonical
        spellings). An empty or schema-less store is fine — the data file
        still works.
        """
        resolver = cls.from_data_file(path)
        try:
            conn = store.conn
            for row in conn.execute("SELECT name, kind FROM wow_entity"):
                for key in _both_keys(row["name"]):
                    resolver.known_names.setdefault(key, (row["name"], row["kind"]))
            for row in conn.execute(
                "SELECT a.alias, a.kind, e.name AS entity_name "
                "FROM wow_alias a LEFT JOIN wow_entity e "
                "  ON e.kind = a.kind AND e.external_id = a.external_id"
            ):
                canonical = row["entity_name"] or row["alias"]
                for key in _both_keys(row["alias"]):
                    bucket = resolver.aliases.setdefault(key, [])
                    if not any(c == canonical for c, _k, _f in bucket):
                        bucket.append((canonical, row["kind"], 0.9))
                    bucket.sort(key=lambda t: -t[2])
            resolver._rebuild_fuzzy_index()
        except Exception:
            # Store missing/locked/empty: never break resolution over it.
            pass
        return resolver

    # -- internals ---------------------------------------------------------- #
    def _rebuild_fuzzy_index(self) -> None:
        idx: Dict[str, Tuple[str, Optional[str]]] = {}
        for key, (canonical, kind) in self.known_names.items():
            sk = squash_key(canonical) or key.replace(" ", "")
            if sk:
                idx[sk] = (canonical, kind)
        for key, bucket in self.aliases.items():
            sk = key.replace(" ", "")
            if sk and sk not in idx:
                idx[sk] = (bucket[0][0], bucket[0][1])
        self._fuzzy_index = idx
        self._fuzzy_keys = sorted(idx.keys())

    def _match_base(self, base: str, realm: Optional[str]) -> List[Candidate]:
        nk = normalize_key(base)
        sk = squash_key(base)
        if not nk:
            return []
        penalty = REALM_PENALTY if realm else 1.0
        results: List[Candidate] = []

        # tier a: exact alias (all rows for the key — ambiguity is a feature)
        for canonical, kind, conf in self.aliases.get(nk) or self.aliases.get(sk) or []:
            results.append(
                Candidate(canonical, kind, conf * penalty, "alias", realm)
            )

        # tier b: exact known name
        hit = self.known_names.get(nk) or self.known_names.get(sk)
        if hit:
            results.append(Candidate(hit[0], hit[1], 1.0 * penalty, "exact", realm))

        if results:
            return results

        # tier c: fuzzy (bounded edit distance)
        if len(sk) >= MIN_FUZZY_LEN:
            for dist, key in _fuzzy_matches(sk, self._fuzzy_keys, MAX_FUZZY_DIST):
                canonical, kind = self._fuzzy_index[key]
                conf = FUZZY_CONFIDENCE.get(dist, 0.5) * penalty
                results.append(Candidate(canonical, kind, conf, "fuzzy", realm))
        return results

    # -- public -------------------------------------------------------------- #
    def normalize(
        self,
        raw: Any,
        limit: int = DEFAULT_LIMIT,
        max_fuzzy_dist: int = MAX_FUZZY_DIST,
    ) -> List[Candidate]:
        """Raw user string -> ranked candidates (confidence order).

        Never raises: garbage input returns ``[]``. Ambiguous inputs return
        multiple candidates with ``ambiguous=True``; callers must surface
        the ambiguity, not pick silently.
        """
        try:
            return self._normalize(raw, limit, max_fuzzy_dist)
        except Exception:
            return []

    def _normalize(self, raw: Any, limit: int, max_fuzzy_dist: int) -> List[Candidate]:
        if not isinstance(raw, str):
            return []
        text = raw.strip()
        if not text:
            return []
        try:
            limit = max(1, int(limit))
        except (TypeError, ValueError):
            limit = DEFAULT_LIMIT

        base, realm = _split_realm(text)
        results = self._match_base(base, realm)
        if not results and realm:
            # base name did not resolve; the whole string might be the name
            results = self._match_base(text, None)

        # dedupe by canonical name (best confidence wins), rank descending
        best: Dict[str, Candidate] = {}
        for cand in results:
            prev = best.get(cand.canonical)
            if prev is None or cand.confidence > prev.confidence:
                best[cand.canonical] = cand
        ranked = sorted(best.values(), key=lambda c: (-c.confidence, c.canonical))

        # surface ambiguity: near-tied top candidates across canonical names
        ambiguous = False
        if len(ranked) >= 2:
            top, second = ranked[0], ranked[1]
            if top.canonical != second.canonical and (
                top.confidence - second.confidence < AMBIGUITY_GAP
            ):
                ambiguous = True
        if ambiguous:
            ranked = [
                Candidate(
                    c.canonical, c.kind, c.confidence, c.match_type, c.realm, True
                )
                for c in ranked
            ]
        return ranked[:limit]


# --------------------------------------------------------------------------- #
# module-level convenience API
# --------------------------------------------------------------------------- #
_default_resolver: Optional[NameResolver] = None
_default_lock = threading.Lock()


def default_resolver() -> NameResolver:
    """Lazily-built process-wide resolver over the bundled data file."""
    global _default_resolver
    if _default_resolver is None:
        with _default_lock:
            if _default_resolver is None:
                _default_resolver = NameResolver.from_data_file()
    return _default_resolver


def normalize(
    raw: Any,
    resolver: Optional[NameResolver] = None,
    limit: int = DEFAULT_LIMIT,
) -> List[Candidate]:
    """Convenience wrapper: ``normalize("naxx")`` -> [Candidate(Naxxramas)]."""
    return (resolver or default_resolver()).normalize(raw, limit=limit)


__all__ = [
    "Candidate",
    "NameResolver",
    "normalize",
    "default_resolver",
    "normalize_key",
    "squash_key",
    "DATA_FILE",
    "AMBIGUITY_GAP",
    "MAX_FUZZY_DIST",
]