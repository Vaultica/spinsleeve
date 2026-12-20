import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from pipeline_v2.matching import match_candidates, match_score, normalize
from pipeline_v2.enrich_app20 import (
    fetch_critiquebrainz_reviews,
    fetch_wikidata_album,
    fetch_wikipedia_full_sections,
)


class TestMatching(unittest.TestCase):
    def test_normalize_folds_diacritics_and_the(self):
        self.assertEqual(normalize("The Álbüm"), "album")

    def test_exact_match_wins(self):
        status, best, score, _ = match_candidates(
            "Radiohead", "Kid A", [{"artist": "Radiohead", "title": "Kid A"}]
        )
        self.assertEqual(status, "search")
        self.assertEqual(score, 1.0)

    def test_live_edition_penalized(self):
        exact = match_score("Artist", "Album Name", "Artist", "Album Name")
        live = match_score("Artist", "Album Name", "Artist", "Album Name Live")
        self.assertGreater(exact, live)

    def test_ambiguity_resolves_to_no_match(self):
        status, best, _, _ = match_candidates(
            "Artist", "Greatest Hits",
            [{"artist": "Artist", "title": "Greatest Hits"},
             {"artist": "Artist", "title": "Greatest Hits!"}],
        )
        self.assertEqual(status, "ambiguous")
        self.assertIsNone(best)

    def test_below_threshold_is_none(self):
        status, best, _, _ = match_candidates(
            "Artist", "Completely Different", [{"artist": "Other", "title": "Unrelated Title"}]
        )
        self.assertEqual(status, "none")


def _fake_response(payload):
    m = mock.Mock()
    m.status_code = 200
    m.raise_for_status = mock.Mock()
    m.json = mock.Mock(return_value=payload)
    return m


class TestWikipediaSections(unittest.TestCase):
    def test_section_split(self):
        extract = "Lead text.\n== Background ==\nStory of the record.\n== Critical reception ==\nIt was acclaimed.\n== Track listing ==\nThings."
        search = _fake_response({"query": {"search": [{"title": "Album (band album)"}]}})
        ext = _fake_response({"query": {"pages": {"1": {"extract": extract}}}})
        with mock.patch("pipeline_v2.enrich_app20.requests.get", side_effect=[search, ext]):
            data = fetch_wikipedia_full_sections("Band", "Album")
        self.assertEqual(data["wiki_title"], "Album (band album)")
        self.assertEqual(data["background"], "Story of the record.")
        self.assertEqual(data["critical_reception_text"], "It was acclaimed.")
        self.assertIsNone(data["legacy_text"])

    def test_no_search_results(self):
        search = _fake_response({"query": {"search": []}})
        with mock.patch("pipeline_v2.enrich_app20.requests.get", return_value=search):
            data = fetch_wikipedia_full_sections("Band", "Album")
        self.assertIsNone(data["wiki_title"])
        self.assertEqual(data["match_status"], "none")


class TestWikidata(unittest.TestCase):
    def test_review_score_and_external_ids(self):
        pp = _fake_response({"query": {"pages": {"1": {"pageprops": {"wikibase_item": "Q123"}}}}})
        ent = _fake_response({"entities": {"Q123": {"claims": {
            "P444": [{"mainsnak": {"datavalue": {"value": {"amount": "+84"}}},
                      "references": [{"snaks": {"P248": [{"datavalue": {"value": {"title": "Metacritic"}}}]}}]}],
            "P1712": [{"mainsnak": {"datavalue": {"value": "album-name"}}}],
        }}}})
        with mock.patch("pipeline_v2.enrich_app20.requests.get", side_effect=[pp, ent]):
            data = fetch_wikidata_album("Album (band album)")
        self.assertEqual(data["wikidata_qid"], "Q123")
        self.assertEqual(data["review_score"], "84")
        self.assertEqual(data["review_score_source"], "Metacritic")
        self.assertIn("metacritic", data["external_ids"])

    def test_no_title_short_circuits(self):
        self.assertIsNone(fetch_wikidata_album(None)["wikidata_qid"])


class TestCritiquebrainz(unittest.TestCase):
    def test_reviews_parsed(self):
        res = _fake_response({"results": [
            {"text": "Great record.", "rating": 4, "license": {"id": "CC-BY-SA-3.0"},
             "user": {"display_name": "alex"}},
        ]})
        with mock.patch("pipeline_v2.enrich_app20.requests.get", return_value=res):
            data = fetch_critiquebrainz_reviews("mbid-123")
        self.assertIn("Great record.", data["reviews"])
        self.assertEqual(data["cb_release_group_id"], "mbid-123")

    def test_no_mbid(self):
        self.assertIsNone(fetch_critiquebrainz_reviews(None)["reviews"])


if __name__ == "__main__":
    unittest.main()
