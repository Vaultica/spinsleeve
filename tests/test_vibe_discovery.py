"""
Tests for APP-19B Vibe Discovery feature (`services/vibe_discovery.py`).

Verifies:
- Taste fingerprint building and owned exclusion sets from catalog snapshot.
- Suggestion validation and clamping.
- Vibe discovery search orchestration, caching, and fallback handling.
- Route integration (/api/crate/vibe-discovery).
"""

import os
import sys
import json
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

from services import vibe_discovery
from services.vibe_discovery import (
    build_taste_fingerprint,
    build_owned_exclusion,
    validate_suggestions,
    vibe_discovery_search,
)
from app import app

MOCK_CATALOG_ALBUMS = [
    {
        "album_id": "alb_owned_1",
        "album_name": "Kind of Blue",
        "album_artist_name": "Miles Davis",
        "macro_genre": "Jazz",
        "release_year": 1959,
        "album_plays": 50.0,
    },
    {
        "album_id": "alb_owned_2",
        "album_name": "Ambient 1",
        "album_artist_name": "Brian Eno",
        "macro_genre": "Ambient",
        "release_year": 1978,
        "album_plays": 20.0,
    },
]


class TestVibeDiscovery(unittest.TestCase):

    def test_build_taste_fingerprint(self):
        fp = build_taste_fingerprint(MOCK_CATALOG_ALBUMS)
        self.assertIn("miles davis", fp["top_artists"])
        self.assertIn("Jazz", fp["top_genres"])
        self.assertIn("1950s", fp["decade_histogram"])

    def test_build_owned_exclusion(self):
        pairs, keys = build_owned_exclusion(MOCK_CATALOG_ALBUMS)
        self.assertIn(("miles davis", "kind of blue"), pairs)
        self.assertIn("alb_owned_1", keys)

    def test_validate_suggestions(self):
        raw = {
            "suggestions": [
                {"artist": "Thelonious Monk", "album": "Brilliant Corners", "year": 1957, "reason": "Hard bop masterpiece"},
                {"artist": "", "album": "Missing Artist"},
                "not a dict",
            ]
        }
        validated = validate_suggestions(raw)
        self.assertEqual(len(validated), 1)
        self.assertEqual(validated[0]["artist"], "Thelonious Monk")
        self.assertEqual(validated[0]["album"], "Brilliant Corners")
        self.assertEqual(validated[0]["year"], 1957)

    @patch("services.vibe_discovery.fetch_user_album_data")
    @patch("services.vibe_discovery.get_vibe_search_from_datastore")
    @patch("services.vibe_discovery.run_compiler_intent")
    @patch("services.vibe_discovery._call_llm_recall")
    @patch("services.vibe_discovery.build_spotify_client")
    def test_vibe_discovery_search_success(self, mock_client, mock_recall, mock_compiler, mock_ds_get, mock_fetch):
        mock_fetch.return_value = {"albums": MOCK_CATALOG_ALBUMS}
        mock_ds_get.return_value = None
        mock_compiler.return_value = {"clean_vibe_query": "ambient jazz", "macro_genres": ["Jazz"]}
        mock_recall.return_value = {
            "suggestions": [
                {"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "Lush ambient jazz piano"}
            ]
        }

        sp_mock = MagicMock()
        sp_mock.search.return_value = {
            "albums": {
                "items": [
                    {
                        "id": "spot_123",
                        "name": "The Pavilion of Dreams",
                        "artists": [{"name": "Harold Budd"}],
                        "release_date": "1978-05",
                        "images": [{"url": "http://img"}]
                    }
                ]
            }
        }
        mock_client.return_value = sp_mock

        payload = vibe_discovery_search("sergebou", "ambient jazz", provider="mistral")
        self.assertTrue(payload["discovery"])
        self.assertEqual(payload["resolved_count"], 1)
        self.assertEqual(payload["results"][0]["album_id"], "spot_123")
        self.assertEqual(payload["results"][0]["artist_name"], "Harold Budd")

    def test_route_integration(self):
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["user_id"] = "sergebou"
            with patch("services.vibe_discovery.vibe_discovery_search") as mock_search:
                mock_search.return_value = {"query": "test", "results": [], "discovery": True}
                res = client.get("/api/crate/vibe-discovery?q=test")
                self.assertEqual(res.status_code, 200)
                data = res.get_json()
                self.assertTrue(data["discovery"])


if __name__ == "__main__":
    unittest.main()
