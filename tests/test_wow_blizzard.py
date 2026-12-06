"""Blizzard client unit tests against a stub transport (t_347f8adb).

No test touches the network: the transport seam returns canned payloads.
Covers token caching, 429 retry with backoff, index pagination, defensive
index-shape parsing, and detail normalization.
"""
import json
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_TESTS_DIR, os.path.dirname(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from wowdata.blizzard import (
    BlizzardAuthError,
    BlizzardClient,
    BlizzardError,
    extract_index_page,
    normalize_blizzard,
)


def _client(transport, sleep=None, **kw):
    return BlizzardClient(
        client_id="id", client_secret="sec", region=kw.pop("region", "us"),
        transport=transport, min_interval=0.0,
        sleep=sleep if sleep is not None else (lambda s: None), **kw,
    )


class TestBlizzardClient(unittest.TestCase):
    def test_token_cached_across_requests(self):
        calls = {"token": 0, "api": 0}

        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                calls["token"] += 1
                return 200, json.dumps({"access_token": "tok", "expires_in": 3600})
            calls["api"] += 1
            self.assertEqual(headers.get("Authorization"), "Bearer tok")
            return 200, json.dumps({"items": [], "page_count": 1})

        c = _client(transport)
        c.index("item", 1)
        c.index("item", 2)
        c.index("quest", 1)
        self.assertEqual(calls["token"], 1)  # fetched once, reused
        self.assertEqual(calls["api"], 3)

    def test_token_failure_raises_auth_error(self):
        def transport(url, method, params, headers, body):
            return 401, '{"error": "invalid_client"}'

        c = _client(transport)
        with self.assertRaises(BlizzardAuthError):
            c.access_token()

    def test_429_retries_then_succeeds(self):
        state = {"n": 0}
        slept = []

        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                return 200, json.dumps({"access_token": "t", "expires_in": 3600})
            state["n"] += 1
            if state["n"] < 3:
                return 429, '{"retry_after": 7}'
            return 200, json.dumps({"items": [{"id": 1}], "page_count": 1})

        c = _client(transport, sleep=slept.append)
        records, pages = c.index("item", 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(slept, [7, 7])  # honored retry_after from the body

    def test_retry_exhaustion_returns_last_status(self):
        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                return 200, json.dumps({"access_token": "t", "expires_in": 3600})
            return 503, "unavailable"

        c = _client(transport, max_retries=2)
        status, text = c._request("https://us.api.blizzard.com/data/wow/item/1")
        self.assertEqual(status, 503)

    def test_index_pagination_walks_all_pages(self):
        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                return 200, json.dumps({"access_token": "t", "expires_in": 3600})
            page = int(params.get("page", "1"))
            if page == 1:
                return 200, json.dumps({"items": [{"id": 1}, {"id": 2}], "page_count": 2})
            return 200, json.dumps({"items": [{"id": 3}], "page_count": 2})

        c = _client(transport)
        ids = [r["id"] for r in c.iter_index("item")]
        self.assertEqual(ids, [1, 2, 3])

    def test_max_pages_cap(self):
        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                return 200, json.dumps({"access_token": "t", "expires_in": 3600})
            return 200, json.dumps({"items": [{"id": 1}], "page_count": 100})

        c = _client(transport)
        ids = [r["id"] for r in c.iter_index("item", max_pages=2)]
        self.assertEqual(len(ids), 2)

    def test_unknown_collection_raises(self):
        c = _client(lambda *a: (200, "{}"))
        with self.assertRaises(BlizzardError):
            c.index("spaceship")

    def test_unknown_region_raises(self):
        with self.assertRaises(BlizzardError):
            _client(lambda *a: (200, "{}"), region="zz")

    def test_detail_404_returns_none(self):
        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                return 200, json.dumps({"access_token": "t", "expires_in": 3600})
            return 404, "{}"

        c = _client(transport)
        self.assertIsNone(c.detail("item", "999999"))

    def test_realm_index_omits_namespace(self):
        seen = {}

        def transport(url, method, params, headers, body):
            if url.endswith("/oauth/token"):
                return 200, json.dumps({"access_token": "t", "expires_in": 3600})
            seen.update(params)
            return 200, json.dumps({"items": [], "page_count": 1})

        c = _client(transport)
        c.index("realm")
        self.assertNotIn("namespace", seen)


class TestParsing(unittest.TestCase):
    def test_extract_index_page_shapes(self):
        self.assertEqual(extract_index_page({"items": [{"id": 1}], "page_count": 3}),
                         ([{"id": 1}], 3))
        self.assertEqual(extract_index_page({"wow": [{"id": 2}]}), ([{"id": 2}], 1))
        self.assertEqual(extract_index_page({"garbage": True}), ([], 1))
        self.assertEqual(extract_index_page("not-a-dict"), ([], 1))

    def test_normalize_item(self):
        detail = {
            "id": 19019,
            "name": "Thunderfury",
            "_links": {"self": {"href": "https://us.api.blizzard.com/data/wow/item/19019"}},
        }
        rec = normalize_blizzard("item", detail)
        self.assertEqual(rec["kind"], "item")
        self.assertEqual(rec["external_id"], "19019")
        self.assertTrue(rec["url"].endswith("/19019"))

    def test_normalize_quest_reward_relation(self):
        detail = {
            "id": 7787,
            "name": "Rise, Thunderfury!",
            "description": "Present the blade.",
            "reward_items": [
                {"item": {"id": 19019, "_links": {"href": "https://x/data/wow/item/19019"}}}
            ],
        }
        rec = normalize_blizzard("quest", detail)
        self.assertEqual(rec["summary"], "Present the blade.")
        self.assertEqual(rec["relations"], [
            {"rel_type": "reward", "dst_kind": "item", "dst_external_id": "19019"}
        ])

    def test_normalize_missing_id_or_name_skips(self):
        self.assertIsNone(normalize_blizzard("item", {"id": 1}))
        self.assertIsNone(normalize_blizzard("item", {"name": "x"}))
        self.assertIsNone(normalize_blizzard("spaceship", {"id": 1, "name": "x"}))


if __name__ == "__main__":
    unittest.main()