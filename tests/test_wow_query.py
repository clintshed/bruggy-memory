"""Query-API tests against the seed fixture corpus (t_347f8adb acceptance).

Covers 10+ known-good lookups: exact name, alias, case-insensitive, fuzzy,
prefix, get-by-id, search (name/summary/kind filter), and cross-entity
relations in both directions — all offline against ``wow_seed.json``.
"""
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_TESTS_DIR, os.path.dirname(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from wowdata.query import WowQuery
from wowdata.store import WowStore
from wowdata.sync import load_seed_records, sync_records

SEED_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "src", "wowdata", "fixtures", "wow_seed.json",
)


def _seeded_query() -> WowQuery:
    store = WowStore(":memory:")
    sync_records(store, "seed", load_seed_records(SEED_PATH), "test-run")
    return WowQuery(store)


class TestWowQuery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wq = _seeded_query()

    # ---- lookup: exact / alias / case / fuzzy / prefix (known-good #1-7) ----
    def test_lookup_exact_full_name(self):
        ent = self.wq.lookup("Thunderfury, Blessed Blade of the Windseeker")
        self.assertIsNotNone(ent)
        self.assertEqual(ent["external_id"], "19019")
        self.assertEqual(ent["kind"], "item")
        self.assertEqual(ent["match_type"], "exact")

    def test_lookup_alias(self):
        ent = self.wq.lookup("Thunderfury")
        self.assertEqual(ent["external_id"], "19019")
        self.assertEqual(ent["match_type"], "alias")

    def test_lookup_case_insensitive(self):
        ent = self.wq.lookup("  nEfArIaN  ")
        self.assertEqual(ent["external_id"], "11583")
        self.assertEqual(ent["match_type"], "exact")

    def test_lookup_fuzzy_typo(self):
        ent = self.wq.lookup("thunderfuryy")  # one letter off
        self.assertIsNotNone(ent)
        self.assertEqual(ent["external_id"], "19019")
        self.assertEqual(ent["match_type"], "fuzzy")

    def test_lookup_fuzzy_miss_returns_none(self):
        self.assertIsNone(self.wq.lookup("zzzzqqqqxxxx no such thing"))

    def test_lookup_prefix(self):
        ent = self.wq.lookup("Ashkan")
        self.assertEqual(ent["external_id"], "19364")
        self.assertEqual(ent["match_type"], "prefix")

    def test_lookup_kind_filter(self):
        # "Illidan" is both an NPC and a realm; kind filter disambiguates.
        npc = self.wq.lookup("Illidan", kind="npc")
        realm = self.wq.lookup("Illidan", kind="realm")
        self.assertEqual(npc["kind"], "npc")
        self.assertEqual(realm["kind"], "realm")

    # ---- get-by-id (known-good #8-11) ----
    def test_get_by_id_item(self):
        ent = self.wq.get_by_id("item", "19019")
        self.assertEqual(ent["name"], "Thunderfury, Blessed Blade of the Windseeker")
        self.assertIn("Thunderfury", ent["aliases"])

    def test_get_by_id_quest(self):
        ent = self.wq.get_by_id("quest", "7787")
        self.assertEqual(ent["name"], "Rise, Thunderfury!")

    def test_get_by_id_npc(self):
        ent = self.wq.get_by_id("npc", "11583")
        self.assertEqual(ent["name"], "Nefarian")

    def test_get_by_id_missing(self):
        self.assertIsNone(self.wq.get_by_id("item", "999999999"))

    # ---- search (known-good #12-14) ----
    def test_search_by_name(self):
        hits = self.wq.search("thunderfury")
        names = [h["name"] for h in hits]
        self.assertTrue(any("Thunderfury" in n for n in names))

    def test_search_by_summary(self):
        hits = self.wq.search("Blackwing Lair")
        self.assertTrue(any(h["kind"] == "instance" for h in hits))

    def test_search_kind_filter_and_limit(self):
        hits = self.wq.search("a", kind="realm", limit=50)
        self.assertTrue(hits)
        self.assertTrue(all(h["kind"] == "realm" for h in hits))
        self.assertLessEqual(len(hits), 50)

    # ---- relations (known-good #15-18) ----
    def test_relations_item_reward_of_quest(self):
        rels = self.wq.relations("item", "19019")
        outs = [r for r in rels["out"] if r["rel_type"] == "reward_of"]
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0]["dst_external_id"], "7787")
        self.assertEqual(outs[0]["entity"]["name"], "Rise, Thunderfury!")

    def test_relations_item_dropped_by_npc(self):
        rels = self.wq.relations("item", "19364")
        outs = [r for r in rels["out"] if r["rel_type"] == "dropped_by"]
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0]["entity"]["name"], "Nefarian")

    def test_relations_inbound_direction(self):
        # Nefarian has an inbound contains_boss from Blackwing Lair.
        rels = self.wq.relations("npc", "11583")
        ins = [r for r in rels["in"] if r["rel_type"] == "contains_boss"]
        self.assertEqual(len(ins), 1)
        self.assertEqual(ins[0]["entity"]["name"], "Blackwing Lair")

    def test_relations_quest_reward_item(self):
        rels = self.wq.relations("quest", "7787")
        outs = [r for r in rels["out"] if r["rel_type"] == "reward"]
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0]["dst_external_id"], "19019")

    def test_lookup_include_relations(self):
        ent = self.wq.lookup("Ashkandi", include_relations=True)
        self.assertIn("relations", ent)
        self.assertTrue(ent["relations"]["out"])


if __name__ == "__main__":
    unittest.main()