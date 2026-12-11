"""bruggy-memory WoW structured data layer (t_347f8adb).

Normalized entity store (items, quests, NPCs, achievements, professions,
talents, realms) with an idempotent sync (Blizzard Game Data API + offline
seed fixtures) and a query API (name lookup w/ fuzzy+alias matching,
get-by-id, search, cross-entity relations).

See ``docs/wow-data-layer.md`` for the full operating guide.
"""
from .names import Candidate, NameResolver, normalize
from .query import WowQuery
from .store import EntityRecord, UpsertResult, WowStore, content_hash, utc_now_iso

__all__ = [
    "WowQuery",
    "WowStore",
    "EntityRecord",
    "UpsertResult",
    "content_hash",
    "utc_now_iso",
    "Candidate",
    "NameResolver",
    "normalize",
]
# NOTE: wowdata.sync is intentionally NOT re-exported here: `python -m
# wowdata.sync` would emit a runpy "found in sys.modules" warning if the
# package __init__ imported it. Import it as `from wowdata.sync import ...`.