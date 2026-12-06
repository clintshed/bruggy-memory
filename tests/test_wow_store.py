"""Unit tests for the WoW structured store (t_347f8adb).

Covers: schema init idempotency, entity upsert states (added/updated/
unchanged), alias + relation upserts, the error journal, and sync-state
bookkeeping. All against ``:memory:`` — no network, no fixture files.
"""
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_TESTS_DIR, os.path.dirname(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from wowdata.store import EntityRecord, WowStore, content_hash


def _rec(**kw):
    base = dict(kind="item", external_id="1", name="Test Item", source="seed")
    base.update(kw)
    return EntityRecord(**base)


class TestWowStore(unittest.TestCase):
    def setUp(self):
        self.store = WowStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_schema_is_idempotent(self):
        # Re-running init on the same connection must not raise or duplicate.
        self.store.init_schema()
        self.store.init_schema()
        n = self.store.conn.execute(
            "SELECT COUNT(*) c FROM sqlite_master WHERE type='table' AND name LIKE 'wow_%'"
        ).fetchone()["c"]
        self.assertEqual(n, 5)  # entity, alias, relation, sync_state, error

    def test_upsert_added_then_unchanged(self):
        r1 = self.store.upsert_entity(_rec(summary="first"))
        self.assertEqual(r1.status, "added")
        r2 = self.store.upsert_entity(_rec(summary="first"))
        self.assertEqual(r2.status, "unchanged")
        self.assertEqual(self.store.total(), 1)

    def test_upsert_updated_on_content_change(self):
        self.store.upsert_entity(_rec(summary="first"))
        r2 = self.store.upsert_entity(_rec(summary="second"))
        self.assertEqual(r2.status, "updated")
        self.assertEqual(self.store.total(), 1)
        ent = self.store.get_entity("item", "1")
        self.assertEqual(ent["summary"], "second")

    def test_kind_and_id_uniqueness(self):
        self.store.upsert_entity(_rec(kind="item", external_id="1"))
        self.store.upsert_entity(_rec(kind="quest", external_id="1"))
        self.assertEqual(self.store.total(), 2)

    def test_invalid_record_raises_before_write(self):
        with self.assertRaises(ValueError):
            self.store.upsert_entity(_rec(kind="spaceship"))
        with self.assertRaises(ValueError):
            self.store.upsert_entity(_rec(name=""))
        with self.assertRaises(ValueError):
            self.store.upsert_entity(_rec(external_id=""))
        self.assertEqual(self.store.total(), 0)

    def test_aliases_upserted_deduped(self):
        self.store.upsert_entity(_rec(aliases=["Foo", "foo", "Bar", ""]))
        aliases = self.store.get_aliases("item", "1")
        # case-insensitive dedup on alias_lower: "foo" upserts over "Foo"
        # (last-write-wins), the empty alias is dropped, "Bar" survives.
        self.assertEqual(sorted(aliases), ["Bar", "foo"])

    def test_relations_upserted_and_idempotent(self):
        rels = [{"rel_type": "reward_of", "dst_kind": "quest", "dst_external_id": "7787"}]
        self.store.upsert_entity(_rec(relations=rels))
        self.store.upsert_entity(_rec(relations=rels, summary="changed"))
        n = self.store.conn.execute("SELECT COUNT(*) c FROM wow_relation").fetchone()["c"]
        self.assertEqual(n, 1)

    def test_error_journal_does_not_kill_run(self):
        self.store.record_error("run1", "seed", "item", "x", "boom")
        self.store.record_error("run1", "seed", "item", "y", "kaboom")
        errs = self.store.errors_for_run("run1")
        self.assertEqual(len(errs), 2)
        self.assertEqual(errs[0]["error"], "boom")

    def test_sync_state_roundtrip(self):
        self.assertIsNone(self.store.get_sync_state("seed", "*"))
        self.store.set_sync_state("seed", "*", "2026-12-06T00:00:00Z")
        self.assertEqual(self.store.get_sync_state("seed", "*"), "2026-12-06T00:00:00Z")
        self.store.set_sync_state("seed", "*", "2026-12-07T00:00:00Z")
        self.assertEqual(self.store.get_sync_state("seed", "*"), "2026-12-07T00:00:00Z")

    def test_counts(self):
        self.store.upsert_entity(_rec(kind="item"))
        self.store.upsert_entity(_rec(kind="item", external_id="2"))
        self.store.upsert_entity(_rec(kind="npc", external_id="9"))
        self.assertEqual(self.store.counts(), {"item": 2, "npc": 1})

    def test_content_hash_ignores_bookkeeping(self):
        h1 = content_hash("A", "s", "u", {"x": 1})
        h2 = content_hash("A", "s", "u", {"x": 1})
        h3 = content_hash("A", "s", "u", {"x": 2})
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)


if __name__ == "__main__":
    unittest.main()