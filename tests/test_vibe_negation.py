"""
Tests for APP-26A — Negation-Aware Query Preprocessing (Fix A).

Verifies:
- Exclusion detection across all trigger patterns, with vocabulary guarding
  ('no idea' / 'nothing else' never trigger).
- Exclusion clauses are stripped from the text sent to the embedder, while
  positive modifiers survive ('driving drum-free' embeds as 'driving').
- Excluded instruments never become positive intent (+Inst boost stays idle).
- The lexical penalty arithmetic (word-boundary prefix matching, hit cap).
- End-to-end ranker behavior: a candidate whose vibe document mentions the
  excluded term is penalized and flagged with a '-Excluded' reason.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

from services import vibe_search
from services.vibe_search import (
    _album_vocab_fields,
    detect_exclusions,
    extract_query_intent,
    exclusion_penalty_factor,
    search_user_crate,
)


class TestEraParsing(unittest.TestCase):
    """APP-28 Phase 1: era-lever coverage. The old `[5-9]0s` regex could not match
    '2020s'/'20s' — the crate's largest decade (946 rows, 43%) — so those queries
    silently lost the +Era boost."""

    def _decade(self, query):
        intent = extract_query_intent(query)
        return intent.get("decade_range")

    def test_2020s_full_form(self):
        self.assertEqual(self._decade("2020s ambient"), (2020, 2029))

    def test_20s_short_form(self):
        self.assertEqual(self._decade("20s jazz"), (2020, 2029))

    def test_00s_and_10s_unchanged(self):
        self.assertEqual(self._decade("00s indie"), (2000, 2009))
        self.assertEqual(self._decade("10s house"), (2010, 2019))

    def test_explicit_prefix_wins(self):
        # '1900s' must be 1900s, not misread as bare '00s' -> 2000s
        self.assertEqual(self._decade("1900s blues"), (1900, 1909))
        self.assertEqual(self._decade("1990s trip hop"), (1990, 1999))

    def test_bare_legacy_decades_unchanged(self):
        self.assertEqual(self._decade("60s bossa nova"), (1960, 1969))
        self.assertEqual(self._decade("90s slowcore"), (1990, 1999))
        self.assertEqual(self._decade("40s jazz"), (1940, 1949))

    def test_specific_year_still_works(self):
        # Bare years keep their exact +Year boost (0.20) and do NOT imply a decade
        intent = extract_query_intent("1974 krautrock")
        self.assertEqual(intent.get("specific_year"), 1974)
        self.assertIsNone(intent.get("decade_range"))


class TestVocabAlignment(unittest.TestCase):
    """APP-28 Phase 1: cross-plane field fallbacks (feature-table vs snapshot names)."""

    def test_feature_table_shape(self):
        row = {"enriched_styles": "krautrock, motorik", "album_genres": ""}
        self.assertEqual(_album_vocab_fields(row), "krautrock, motorik")

    def test_snapshot_shape(self):
        row = {"styles": "", "artist_genres": "electronic, ambient"}
        self.assertEqual(_album_vocab_fields(row), "electronic, ambient")

    def test_album_genres_dead_source_falls_through(self):
        # album_genres present but empty (Spotify quirk) -> artist_genres used
        row = {"album_genres": "", "artist_genres": "jazz"}
        self.assertEqual(_album_vocab_fields(row), "jazz")
        # non-empty album_genres wins over artist_genres
        row = {"album_genres": "jazz", "artist_genres": "electronic"}
        self.assertEqual(_album_vocab_fields(row), "jazz")

    def test_exclusion_penalty_sees_snapshot_vocab(self):
        # the exact production failure: row with only snapshot-name vocab must be penalized
        factor, hits = exclusion_penalty_factor(["electronic"], " ambient artist_genres: electronic ")
        self.assertEqual(hits, ["electronic"])

    def test_ranker_uses_snapshot_vocab_for_exclusion(self):
        albums = [
            {
                "album_id": "alb_elec",
                "album_name": "Synth Landscapes",
                "album_artist_name": "Modular Works",
                "macro_genre": "Ambient",
                "artist_genres": "electronic, ambient",  # snapshot-name field only
                "album_description": "Warm synthesizer drift for late nights.",
                "album_plays": 3.0,
                "album_plays_30d": 0.0,
                "release_year": "2015",
            },
            {
                "album_id": "alb_ac",
                "album_name": "Front Porch Songs",
                "album_artist_name": "Wood & Wire",
                "macro_genre": "Folk / Country",
                "artist_genres": "folk, acoustic",
                "album_description": "Warm acoustic songs recorded live to tape.",
                "album_plays": 3.0,
                "album_plays_30d": 0.0,
                "release_year": "2015",
            },
        ]
        with patch.object(vibe_search, "_TRANSFORMER_MODEL", False), \
             patch.object(vibe_search, "_EMBEDDINGS_MATRIX", None):
            results, intent = search_user_crate(
                "eval-user", "warm acoustic, no electronics", candidate_pool=albums)
        crate = [r for r in results if r.get("origin") == "crate"]
        by_name = {r["album_name"]: r for r in crate}
        self.assertEqual(intent["excluded_terms"], ["electronic"])
        self.assertIn("-Excluded [electronic]",
                      by_name["Synth Landscapes"]["vibe_reasons"])
        self.assertLess(
            by_name["Synth Landscapes"]["vibe_score"],
            by_name["Front Porch Songs"]["vibe_score"])



class TestExclusionDetection(unittest.TestCase):

    def test_repro_query(self):
        self.assertEqual(detect_exclusions("energetic without guitars"), ["guitar"])

    def test_trigger_variants(self):
        self.assertEqual(detect_exclusions("moody without vocals"), ["vocal"])
        self.assertEqual(detect_exclusions("aggressive with no guitars"), ["guitar"])
        self.assertEqual(detect_exclusions("jazzy with zero synth"), ["synth"])
        self.assertEqual(detect_exclusions("warm minus drums"), ["drum"])
        self.assertEqual(detect_exclusions("driving drum-free"), ["drum"])
        self.assertEqual(detect_exclusions("warm acoustic, no electronics"), ["electronic"])

    def test_plural_and_multiword_terms(self):
        self.assertEqual(detect_exclusions("with no pedal steel"), ["pedal steel"])
        self.assertEqual(detect_exclusions("without heavy guitars"), ["guitar"])

    def test_vocabulary_guard(self):
        # negation words in other roles must stay inert
        self.assertEqual(detect_exclusions("no idea what to play"), [])
        self.assertEqual(detect_exclusions("nothing else matters"), [])
        self.assertEqual(detect_exclusions("energetic funky records"), [])

    def test_no_negation_no_exclusions(self):
        self.assertEqual(detect_exclusions("smoky late night jazz"), [])
        self.assertEqual(detect_exclusions(""), [])


class TestIntentWiring(unittest.TestCase):

    def test_clause_stripped_from_embed_text(self):
        intent = extract_query_intent("energetic without guitars")
        self.assertEqual(intent["excluded_terms"], ["guitar"])
        self.assertEqual(intent["clean_vibe_query"], "energetic")

    def test_positive_modifier_survives_x_free(self):
        intent = extract_query_intent("driving drum-free")
        self.assertEqual(intent["clean_vibe_query"], "driving")

    def test_excluded_instrument_not_positive_intent(self):
        # 'without guitars' must not +Inst-boost guitar albums
        intent = extract_query_intent("energetic without guitars")
        self.assertNotIn("guitar", intent["instruments"])
        # a different instrument still counts positively
        intent2 = extract_query_intent("energetic without guitars, lots of drums")
        self.assertNotIn("guitar", intent2["instruments"])
        self.assertIn("drums", intent2["instruments"])

    def test_unrelated_intent_untouched(self):
        intent = extract_query_intent("jazz albums I have been listening to recently")
        self.assertEqual(intent["excluded_terms"], [])
        self.assertEqual(intent["clean_vibe_query"], "jazz")


class TestExclusionPenalty(unittest.TestCase):

    def test_prefix_word_boundary_match(self):
        # 'guitar' hits 'guitars' and 'guitarist' ...
        factor, hits = exclusion_penalty_factor(["guitar"], "twelve-string guitarist over drone")
        self.assertEqual(len(hits), 1)
        self.assertAlmostEqual(factor, 1.0 - 0.3, places=6)
        # ... but 'bass' must not hit 'embassy'
        factor, hits = exclusion_penalty_factor(["bass"], "ambassadorial embassy recital")
        self.assertEqual(hits, [])
        self.assertEqual(factor, 1.0)

    def test_hit_cap_at_two(self):
        factor, hits = exclusion_penalty_factor(["guitar", "drum"], "guitars, drummer, guitar synth")
        self.assertEqual(len(hits), 2)
        self.assertAlmostEqual(factor, 1.0 - 0.6, places=6)

    def test_disabled_or_empty(self):
        self.assertEqual(exclusion_penalty_factor([], "guitar hero"), (1.0, []))
        self.assertEqual(exclusion_penalty_factor(["guitar"], ""), (1.0, []))
        with patch.object(vibe_search, "_EXCLUSION_LAMBDA", 0.0):
            self.assertEqual(exclusion_penalty_factor(["guitar"], "guitar"), (1.0, []))


class TestRankerIntegration(unittest.TestCase):
    """End-to-end: lexical fallback path (no model), penalty reorders results."""

    def setUp(self):
        self.albums = [
            {
                "album_id": "alb_gtr",
                "album_name": "Shimmering Six Strings",
                "album_artist_name": "The Axe Collective",
                "macro_genre": "Rock",
                "album_description": "Energetic electric guitar workouts with soaring leads.",
                "album_plays": 3.0,
                "album_plays_30d": 0.0,
                "release_year": "2015",
            },
            {
                "album_id": "alb_drums",
                "album_name": "Percussion Fury",
                "album_artist_name": "Kit & Sticks",
                "macro_genre": "Jazz",
                "album_description": "Energetic drum-led sessions, brass stabs and hand percussion.",
                "album_plays": 3.0,
                "album_plays_30d": 0.0,
                "release_year": "2015",
            },
        ]

    def _run(self, query):
        with patch.object(vibe_search, "_TRANSFORMER_MODEL", False), \
             patch.object(vibe_search, "_EMBEDDINGS_MATRIX", None):
            results, intent = search_user_crate("eval-user", query, candidate_pool=self.albums)
        return [r for r in results if r.get("origin") == "crate"], intent

    def test_excluded_candidate_penalized_and_flagged(self):
        crate, intent = self._run("energetic without guitars")
        self.assertEqual(intent["excluded_terms"], ["guitar"])
        by_name = {r["album_name"]: r for r in crate}
        self.assertIn("-Excluded [guitar]", by_name["Shimmering Six Strings"]["vibe_reasons"])
        # penalty (x0.7 on an equal base) must demote the guitar album below the drum one
        self.assertLess(
            by_name["Shimmering Six Strings"]["vibe_score"],
            by_name["Percussion Fury"]["vibe_score"],
        )

    def test_no_exclusion_no_penalty(self):
        crate, _ = self._run("energetic sessions")
        by_name = {r["album_name"]: r for r in crate}
        self.assertNotIn("Shimmering Six Strings", [k for k in by_name
                                                    if "-Excluded" in str(by_name[k]["vibe_reasons"])])


if __name__ == "__main__":
    unittest.main()
