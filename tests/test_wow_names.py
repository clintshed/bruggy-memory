"""Unit tests for wowdata.names — name normalization & alias resolution (t_0ae74e35).

Covers: exact names, aliases, typos (bounded edit distance), realm suffixes,
mixed case, accent/punctuation folding, whitespace, ambiguity surfacing,
store integration, and the garbage-input contract (never raises, returns []).
Runs fully offline against the bundled data file and an in-memory store.
"""
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (_TESTS_DIR, os.path.dirname(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from wowdata.names import (
    AMBIGUITY_GAP,
    Candidate,
    NameResolver,
    _levenshtein_bounded,
    normalize,
    normalize_key,
    squash_key,
)
from wowdata.store import WowStore
from wowdata.sync import load_seed_records, sync_records

SEED_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "src", "wowdata", "fixtures", "wow_seed.json",
)


def seeded_resolver() -> NameResolver:
    store = WowStore(":memory:")
    sync_records(store, "seed", load_seed_records(SEED_PATH), "names-test")
    return NameResolver.from_store(store)


class TestNormalizationPrimitives(unittest.TestCase):
    def test_accent_folding(self):
        self.assertEqual(normalize_key("Zültrax"), "zultrax")
        self.assertEqual(squash_key("Frostmourne"), "frostmourne")

    def test_apostrophe_and_punctuation(self):
        self.assertEqual(normalize_key("Kil'jaeden"), "kil jaeden")
        self.assertEqual(squash_key("Ahn'Qiraj"), "ahnqiraj")
        self.assertEqual(normalize_key("Naxxramas!!!"), "naxxramas")

    def test_case_and_whitespace(self):
        self.assertEqual(normalize_key("  ThUndErFuRy   " ), "thunderfury")
        self.assertEqual(squash_key("Naxx  25"), "naxx25")

    def test_empty_and_none(self):
        self.assertEqual(normalize_key(None), "")
        self.assertEqual(normalize_key(""), "")
        self.assertEqual(squash_key("!!! ???"), "")

    def test_levenshtein_bounded(self):
        self.assertEqual(_levenshtein_bounded("kitten", "sitting", 3), 3)
        self.assertEqual(_levenshtein_bounded("naxxramas", "naxxramas", 2), 0)
        self.assertEqual(_levenshtein_bounded("thunderfury", "thuderfury", 2), 1)
        # transposition costs 2 under plain Levenshtein
        self.assertEqual(_levenshtein_bounded("naxxramas", "naxxramsa", 2), 2)
        # exceeds bound -> None (early exit)
        self.assertIsNone(_levenshtein_bounded("abc", "xyzzy", 2))
        self.assertIsNone(_levenshtein_bounded("a", "abcdefgh", 2))


class TestDataFileResolution(unittest.TestCase):
    """Resolution against names_data.json alone (no database)."""

    @classmethod
    def setUpClass(cls):
        cls.r = NameResolver.from_data_file()

    def _top(self, raw):
        cands = self.r.normalize(raw)
        self.assertTrue(cands, f"expected candidates for {raw!r}")
        return cands[0]

    # -- exact names --
    def test_exact_name(self):
        top = self._top("Naxxramas")
        self.assertEqual(top.canonical, "Naxxramas")
        self.assertEqual(top.match_type, "exact")
        self.assertEqual(top.confidence, 1.0)

    def test_exact_name_mixed_case(self):
        top = self._top("nAxXrAmAs")
        self.assertEqual(top.canonical, "Naxxramas")
        self.assertEqual(top.match_type, "exact")

    def test_exact_name_extra_whitespace(self):
        self.assertEqual(self._top("  Naxxramas  ").canonical, "Naxxramas")
        # squashed-key matching collapses internal whitespace runs
        self.assertEqual(self._top("Naxx  ram as").canonical, "Naxxramas")

    # -- aliases --
    def test_alias_naxx(self):
        top = self._top("Naxx")
        self.assertEqual(top.canonical, "Naxxramas")
        self.assertEqual(top.match_type, "alias")
        self.assertGreaterEqual(top.confidence, 0.9)

    def test_alias_lowercase(self):
        self.assertEqual(self._top("naxx").canonical, "Naxxramas")

    def test_alias_with_size(self):
        self.assertEqual(self._top("Naxx 25").canonical, "Naxxramas")

    def test_alias_expansion_wod(self):
        top = self._top("WoD")
        self.assertEqual(top.canonical, "Warlords of Draenor")
        self.assertEqual(top.kind, "expansion")

    def test_alias_expansion_bfa(self):
        self.assertEqual(self._top("BfA").canonical, "Battle for Azeroth")

    def test_alias_expansion_tbc(self):
        self.assertEqual(self._top("tbc").canonical, "The Burning Crusade")

    def test_alias_bis(self):
        top = self._top("BiS")
        self.assertEqual(top.canonical, "Best in Slot")
        self.assertEqual(top.kind, "concept")

    def test_alias_item_thunderfury(self):
        top = self._top("thunderfury")
        self.assertEqual(top.canonical, "Thunderfury, Blessed Blade of the Windseeker")
        self.assertEqual(top.kind, "item")

    def test_alias_ahnqiraj_apostrophe(self):
        # both the apostrophe form and the squashed form must hit
        self.assertEqual(self._top("Ahn'Qiraj").canonical, "Ahn'Qiraj")
        self.assertEqual(self._top("ahnqiraj").canonical, "Ahn'Qiraj")

    # -- typos (fuzzy tier) --
    def test_typo_one_edit(self):
        top = self._top("Thuderfury")  # missing 'n'
        self.assertEqual(top.canonical, "Thunderfury, Blessed Blade of the Windseeker")
        self.assertEqual(top.match_type, "fuzzy")

    def test_typo_transposition(self):
        top = self._top("Naxxramsa")  # last two chars transposed
        self.assertEqual(top.canonical, "Naxxramas")
        self.assertEqual(top.match_type, "fuzzy")

    def test_typo_missing_apostrophe_word(self):
        # "kelthuzad" is an exact alias row; the typo form still resolves
        top = self._top("keltuzad")
        self.assertEqual(top.canonical, "Kel'Thuzad")

    def test_fuzzy_confidence_order(self):
        cands = self.r.normalize("Thuderfury")
        self.assertGreater(cands[0].confidence, 0.0)
        self.assertEqual(cands[0].match_type, "fuzzy")

    # -- ambiguity --
    def test_ambiguity_surfaced_not_picked(self):
        # 'ony' maps to both Onyxia's Lair (instance) and Onyxia (npc)
        cands = self.r.normalize("ony")
        self.assertGreaterEqual(len(cands), 2)
        self.assertTrue(all(c.ambiguous for c in cands))
        canon = {c.canonical for c in cands}
        self.assertIn("Onyxia's Lair", canon)
        self.assertIn("Onyxia", canon)

    def test_no_ambiguity_flag_on_single_hit(self):
        cands = self.r.normalize("Naxxramas")
        self.assertEqual(len(cands), 1)
        self.assertFalse(cands[0].ambiguous)

    def test_unambiguous_alias_pair_not_flagged(self):
        # 'wod' has one canonical target -> confident, not ambiguous
        cands = self.r.normalize("wod")
        self.assertFalse(cands[0].ambiguous)

    # -- garbage input contract --
    def test_empty_string(self):
        self.assertEqual(self.r.normalize(""), [])

    def test_whitespace_only(self):
        self.assertEqual(self.r.normalize("     "), [])

    def test_none_input(self):
        self.assertEqual(self.r.normalize(None), [])

    def test_non_string_input(self):
        self.assertEqual(self.r.normalize(12345), [])
        self.assertEqual(self.r.normalize(["naxx"]), [])
        self.assertEqual(self.r.normalize({"raw": "naxx"}), [])

    def test_punctuation_garbage(self):
        self.assertEqual(self.r.normalize("!!! ??? ..."), [])

    def test_unrelated_words_no_fuzzy_hits(self):
        self.assertEqual(self.r.normalize("xylophone flurb quantum"), [])

    def test_control_chars_no_raise(self):
        self.assertEqual(self.r.normalize("\x00\x07\u200b\ufffd"), [])

    def test_very_long_input_no_raise(self):
        self.assertEqual(self.r.normalize("naxx" * 5000), [])


class TestRealmSuffixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = NameResolver.from_data_file()

    def test_dash_realm_suffix(self):
        cands = self.r.normalize("Naxxramas - Area 52")
        self.assertTrue(cands)
        self.assertEqual(cands[0].canonical, "Naxxramas")
        self.assertEqual(cands[0].realm, "Area 52")

    def test_paren_realm_suffix(self):
        cands = self.r.normalize("Naxxramas (Area 52)")
        self.assertTrue(cands)
        self.assertEqual(cands[0].canonical, "Naxxramas")
        self.assertEqual(cands[0].realm, "Area 52")

    def test_realm_suffix_with_typo(self):
        cands = self.r.normalize("Thuderfury - Illidan")
        self.assertTrue(cands)
        self.assertEqual(cands[0].canonical, "Thunderfury, Blessed Blade of the Windseeker")
        self.assertEqual(cands[0].realm, "Illidan")

    def test_realm_penalty_applied(self):
        plain = self.r.normalize("Naxxramas")[0].confidence
        with_realm = self.r.normalize("Naxxramas - Area 52")[0].confidence
        self.assertLess(with_realm, plain)

    def test_unresolvable_base_falls_back_to_full_string(self):
        # 'Area 52' is a known realm name in the data file; the dash form
        # must not prevent resolving when the base alone fails.
        cands = self.r.normalize("zzz-no-such-thing")
        self.assertEqual(cands, [])

    def test_realm_stripped_base_still_resolves(self):
        # 'Illidan' resolves as realm; with a suffix the base still hits.
        cands = self.r.normalize("Illidan - Area 52")
        canon = {c.canonical for c in cands}
        self.assertIn("Illidan", canon)  # realm entry
        self.assertIn("Illidan Stormrage", canon)  # npc alias entry


class TestAccentIndex(unittest.TestCase):
    """Accents fold away in both directions with a custom index."""

    def test_accented_known_name_matches_ascii_input(self):
        r = NameResolver(known_names={"zultrax": ("Zültrax", "npc")})
        cands = r.normalize("Zultrax")
        self.assertEqual(cands[0].canonical, "Zültrax")

    def test_ascii_known_name_matches_accented_input(self):
        r = NameResolver(known_names={"zultrax": ("Zultrax", "npc")})
        cands = r.normalize("Zültrax")
        self.assertEqual(cands[0].canonical, "Zultrax")


class TestStoreIntegration(unittest.TestCase):
    """Data file + synced seed store (the real production shape)."""

    @classmethod
    def setUpClass(cls):
        cls.r = seeded_resolver()

    def test_store_alias_tf(self):
        top = self.r.normalize("TF")[0]
        self.assertEqual(top.canonical, "Thunderfury, Blessed Blade of the Windseeker")

    def test_store_alias_rag(self):
        top = self.r.normalize("Rag")[0]
        self.assertEqual(top.canonical, "Ragnaros")

    def test_store_exact_name(self):
        top = self.r.normalize("Glory of the Ulduar Raider")[0]
        self.assertEqual(top.canonical, "Glory of the Ulduar Raider")
        self.assertEqual(top.match_type, "exact")

    def test_store_illidan_ambiguous_npc_vs_realm(self):
        cands = self.r.normalize("illidan")
        canon = {c.canonical for c in cands}
        self.assertIn("Illidan Stormrage", canon)
        self.assertIn("Illidan", canon)  # the realm
        self.assertTrue(cands[0].ambiguous)

    def test_store_bwl(self):
        self.assertEqual(self.r.normalize("BWL")[0].canonical, "Blackwing Lair")

    def test_store_typo(self):
        top = self.r.normalize("Askandi")[0]  # typo: missing 'h'
        self.assertEqual(top.canonical, "Ashkandi, Greatsword of the Brotherhood")
        self.assertEqual(top.match_type, "fuzzy")

    def test_empty_store_falls_back_to_data_file(self):
        r = NameResolver.from_store(WowStore(":memory:"))
        self.assertEqual(r.normalize("naxx")[0].canonical, "Naxxramas")


class TestModuleLevelAPI(unittest.TestCase):
    def test_module_normalize_convenience(self):
        cands = normalize("naxx")
        self.assertTrue(cands)
        self.assertEqual(cands[0].canonical, "Naxxramas")

    def test_candidate_as_dict(self):
        d = normalize("Naxx")[0].as_dict()
        self.assertEqual(d["canonical"], "Naxxramas")
        self.assertEqual(d["match_type"], "alias")
        self.assertIsNone(d["realm"])
        self.assertFalse(d["ambiguous"])

    def test_limit_is_respected(self):
        cands = normalize("ony", limit=1)
        self.assertEqual(len(cands), 1)


class TestTierSetAliases(unittest.TestCase):
    """Tier-set shorthand ('t3', 'tier 7') is a documented alias case."""

    def test_bare_tier_shorthand(self):
        for n in range(1, 11):
            cands = normalize(f"t{n}")
            self.assertTrue(cands, f"t{n} resolved to nothing")
            self.assertEqual(cands[0].canonical, f"Tier {n}")
            self.assertEqual(cands[0].match_type, "alias")

    def test_spelled_out_tier(self):
        for n in (3, 7, 10):
            cands = normalize(f"tier {n}")
            self.assertTrue(cands, f"'tier {n}' resolved to nothing")
            self.assertEqual(cands[0].canonical, f"Tier {n}")

    def test_mixed_case_and_whitespace(self):
        cands = normalize("  T7  ")
        self.assertEqual(cands[0].canonical, "Tier 7")


if __name__ == "__main__":
    unittest.main(verbosity=2)