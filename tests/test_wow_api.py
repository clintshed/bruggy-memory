"""API-layer tests for the /wow/* routes (t_347f8adb).

Uses FastAPI's TestClient with the in-memory Zep backend plus a
fixture-seeded WoW store, so no network and no live sync are involved.
"""
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_TESTS_DIR, os.path.dirname(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fastapi.testclient import TestClient

import api_server
from config import Settings
from in_memory_backend import InMemoryZepBackend
from wowdata.query import WowQuery
from wowdata.store import WowStore
from wowdata.sync import load_seed_records, sync_records

SEED_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "src", "wowdata", "fixtures", "wow_seed.json",
)


def _app():
    store = WowStore(":memory:")
    sync_records(store, "seed", load_seed_records(SEED_PATH), "api-test")
    wq = WowQuery(store)
    settings = Settings()
    return api_server.create_app(backend=InMemoryZepBackend(), settings=settings, wow_query=wq)


class TestWowAPI(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(_app())

    def test_lookup_exact(self):
        r = self.client.get("/wow/lookup", params={"name": "Thunderfury"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["entity"]["external_id"], "19019")
        self.assertEqual(body["entity"]["match_type"], "alias")
        # relations are included by default on the API path
        self.assertIn("relations", body["entity"])

    def test_lookup_404(self):
        r = self.client.get("/wow/lookup", params={"name": "zzz-no-such-thing-zzz"})
        self.assertEqual(r.status_code, 404)

    def test_lookup_kind_filter(self):
        r = self.client.get(
            "/wow/lookup", params={"name": "Illidan", "kind": "realm"}
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["entity"]["kind"], "realm")

    # ---- /wow/resolve : name normalization (t_0ae74e35) ----
    def test_resolve_alias(self):
        r = self.client.get("/wow/resolve", params={"raw": "naxx"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["ambiguous"])
        self.assertEqual(body["candidates"][0]["canonical"], "Naxxramas")
        self.assertEqual(body["candidates"][0]["match_type"], "alias")

    def test_resolve_typo_and_realm(self):
        r = self.client.get(
            "/wow/resolve", params={"raw": "Thuderfury - Area 52"}
        )
        body = r.json()
        self.assertEqual(body["count"], 1)
        top = body["candidates"][0]
        self.assertEqual(top["canonical"], "Thunderfury, Blessed Blade of the Windseeker")
        self.assertEqual(top["match_type"], "fuzzy")
        self.assertEqual(top["realm"], "Area 52")

    def test_resolve_ambiguous(self):
        r = self.client.get("/wow/resolve", params={"raw": "ony"})
        body = r.json()
        self.assertTrue(body["ambiguous"])
        self.assertGreaterEqual(body["count"], 2)

    def test_resolve_garbage_returns_empty(self):
        r = self.client.get("/wow/resolve", params={"raw": "!!! ??? zzz"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["candidates"], [])
        self.assertFalse(body["ambiguous"])

    def test_entity_by_id(self):
        r = self.client.get("/wow/entity/item/19019")
        self.assertEqual(r.status_code, 200)
        ent = r.json()["entity"]
        self.assertEqual(ent["name"], "Thunderfury, Blessed Blade of the Windseeker")
        self.assertIn("relations", ent)

    def test_entity_404(self):
        r = self.client.get("/wow/entity/item/1")
        self.assertEqual(r.status_code, 404)

    def test_entity_relations_endpoint(self):
        r = self.client.get("/wow/entity/item/19364/relations")
        self.assertEqual(r.status_code, 200)
        rels = r.json()["relations"]
        dropped = [x for x in rels["out"] if x["rel_type"] == "dropped_by"]
        self.assertEqual(len(dropped), 1)
        self.assertEqual(dropped[0]["entity"]["name"], "Nefarian")

    def test_search(self):
        r = self.client.get("/wow/search", params={"q": "blackwing"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertGreaterEqual(body["count"], 1)
        self.assertTrue(any("Blackwing" in h["name"] for h in body["results"]))

    def test_search_kind_filter(self):
        r = self.client.get("/wow/search", params={"q": "a", "kind": "profession"})
        body = r.json()
        self.assertTrue(all(h["kind"] == "profession" for h in body["results"]))

    def test_stats(self):
        r = self.client.get("/wow/stats")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["counts"]["item"], 6)
        self.assertEqual(body["total"], 26)

    def test_existing_routes_still_work(self):
        # Regression guard: the wow integration must not break /health.
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")


if __name__ == "__main__":
    unittest.main()