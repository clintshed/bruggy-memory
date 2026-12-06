"""Path helpers for the wowdata package (schema.sql location).

Kept separate so ``store.py`` stays import-light and testable.
"""
from __future__ import annotations

from pathlib import Path

_HERE = Path(__file__).resolve().parent
SCHEMA_SQL_PATH = _HERE / "schema.sql"
FIXTURES_DIR = _HERE / "fixtures"
DEFAULT_SEED_PATH = FIXTURES_DIR / "wow_seed.json"