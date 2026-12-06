"""Sync-layer tests (t_347f8adb acceptance: idempotency + partial failure).

Covers: seed sync run twice => no duplicate rows and second run all-unchanged;
content change => updated; malformed records => journaled, run continues;
blizzard source without credentials => skipped cleanly; full blizzard sync
against a stub transport (no network).
"""
import json
import os
import sys
import tempfile
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_TESTS_DIR, os.path.dirname(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from wowdata.store import WowStore
from wowdata.sync import load_seed_records, run_sync, sync_records

SEED_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "src", "wowdata", "fixtures", "wow_seed.json",
)


class TestSeedSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "wow.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_seed_sync_twice_no_duplicates(self):
        r1 = run_sync(self.db, sources=["seed"], fixtures_path=SEED_PATH)
        r2 = run_sync(self.db, sources=["seed"], fixtures_path=SEED_PATH)
        self.assertEqual(r1["sources"]["seed"]["added"], 26)
        self.assertEqual(r1["sources"]["seed"]["failed"], 0)
        # Second run: everything unchanged, totals identical, zero dupes.
        self.assertEqual(r2["sources"]["seed"]["added"], 0)
        self.assertEqual(r2["sources"]["seed"]["updated"], 0)
        self.assertEqual(r2["sources"]["seed"]["unchanged"], 26)
        self.assertEqual(r1["total_entities"], r2["total_entities"])
        store = WowStore(self.db)
        try:
            n = store.conn.execute(
                "SELECT COUNT(*) c FROM (SELECT kind, external_id FROM wow_entity "
                "GROUP BY kind, external_id HAVING COUNT(*) > 1)"
            ).fetchone()["c"]
            self.assertEqual(n, 0)
            na = store.conn.execute(
                "SELECT COUNT(*) c FROM (SELECT kind, external_id, alias_lower FROM wow_alias "
                "GROUP BY kind, external_id, alias_lower HAVING COUNT(*) > 1)"
            ).fetchone()["c"]
            self.assertEqual(na, 0)
        finally:
            store.close()

    def test_seed_sync_updates_changed_content(self):
        run_sync(self.db, sources=["seed"], fixtures_path=SEED_PATH)
        # Mutate the fixture copy: change Thunderfury's summary.
        data = json.loads(open(SEED_PATH).read())
        for ent in data["entities"]:
            if ent["external_id"] == "19019":
                ent["summary"] = "CHANGED SUMMARY"
        mutated = os.path.join(self.tmp.name, "mutated.json")
        with open(mutated, "w") as fh:
            json.dump(data, fh)
        r2 = run_sync(self.db, sources=["seed"], fixtures_path=mutated)
        self.assertEqual(r2["sources"]["seed"]["updated"], 1)
        self.assertEqual(r2["sources"]["seed"]["unchanged"], 25)

    def test_partial_failure_journals_and_continues(self):
        records = load_seed_records(SEED_PATH)
        # Inject a bad record (unknown kind) in the middle.
        from wowdata.store import EntityRecord

        records.insert(3, EntityRecord(kind="spaceship", external_id="x", name="Bad"))
        store = WowStore(":memory:")
        try:
            summary = sync_records(store, "seed", records, "run-x")
            errs = store.errors_for_run("run-x")
        finally:
            store.close()
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["added"], 26)
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["kind"], "spaceship")

    def test_blizzard_without_creds_skips_cleanly(self):
        report = run_sync(self.db, sources=["blizzard"])
        bl = report["sources"]["blizzard"]
        self.assertIn("skipped", bl)
        self.assertEqual(bl["failed"], 0)
        # seed still runnable afterwards on the same db
        r = run_sync(self.db, sources=["seed", "blizzard"], fixtures_path=SEED_PATH)
        self.assertEqual(r["sources"]["seed"]["added"], 26)
        self.assertIn("skipped", r["sources"]["blizzard"])

    def test_unknown_source_raises(self):
        with self.assertRaises(ValueError):
            run_sync(self.db, sources=["wat"])


class TestBlizzardSyncStubbed(unittest.TestCase):
    """Full blizzard sync path against a stub transport — no network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "wow.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_sync_blizzard_stub(self):
        from wowdata.blizzard import BlizzardClient
        from wowdata.sync import sync_blizzard

        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                return 200, json.dumps({"access_token": "t", "expires_in": 3600})
            if "/data/wow/item/index" in url:
                return 200, json.dumps({
                    "items": [{"id": 19019, "name": "Thunderfury"}],
                    "page_count": 1,
                })
            if "/data/wow/item/19019" in url:
                return 200, json.dumps({
                    "id": 19019,
                    "name": "Thunderfury, Blessed Blade of the Windseeker",
                    "description": "Legendary sword.",
                    "_links": {"self": {"href": "https://us.api.blizzard.com/data/wow/item/19019"}},
                })
            if "/data/wow/quest/index" in url or "/data/wow/creature/index" in url \
                    or "/data/wow/achievement/index" in url or "/data/wow/realm/index" in url \
                    or "/data/wow/profession/index" in url or "/data/wow/talent/index" in url:
                return 200, json.dumps({"items": [], "page_count": 1})
            return 404, "{}"

        client = BlizzardClient(
            client_id="id", client_secret="secret", region="us",
            transport=transport, min_interval=0.0, sleep=lambda s: None,
        )
        store = WowStore(self.db)
        try:
            summary = sync_blizzard(store, client, "run-b", kinds=["item"])
        finally:
            store.close()
        self.assertEqual(summary["added"], 1)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(summary["collections_skipped"], [])
        store = WowStore(self.db)
        try:
            ent = store.get_entity("item", "19019")
        finally:
            store.close()
        self.assertIsNotNone(ent)
        self.assertEqual(ent["name"], "Thunderfury, Blessed Blade of the Windseeker")
        self.assertEqual(ent["source"], "blizzard")


if __name__ == "__main__":
    unittest.main()