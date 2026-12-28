"""APP-20 album route and service tenant/authentication regression tests."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask
from google.api_core.exceptions import NotFound

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

from routes.album import album_bp
from services import album as album_service


def _job(rows):
    job = MagicMock()
    job.result.return_value = rows
    return job


def _album_row(canonical_key="key-a"):
    return {
        "canonical_album_key": canonical_key,
        "album_name": "Album",
        "artist_name": "Artist",
        "image_url": None,
        "release_year": "2024",
        "label": "Label",
        "album_description": None,
        "personnel": None,
        "macro_genre": None,
        "derived_moods": [],
        "descriptive_tags": [],
        "discogs_rating": None,
        "wikipedia_url": None,
        "discogs_url": None,
        "metacritic_score": None,
        "pitchfork_score": None,
        "allmusic_score": None,
        "guardian_score": None,
    }


def _narrative_row(version="v1", generated_at="generated-1", background="old"):
    return {
        "canonical_album_key": "key-a",
        "album_key": "key-a",
        "prompt_version": version,
        "generated_at": generated_at,
        "background": background,
        "sound_and_style": None,
        "legacy": None,
        "pull_quote": None,
        "pull_quote_source": None,
        "critical_reception": "[]",
        "provenance": None,
        "source_urls": None,
        "narrative_quality_score": 0.5,
    }


class TestAlbumSecurity(unittest.TestCase):
    def setUp(self):
        album_service._page_memory_cache.clear()
        album_service._narrative_memory_cache.clear()

    def test_album_queries_are_scoped_to_user(self):
        for fetch in (album_service.fetch_album_page, album_service.fetch_album_narrative):
            with self.subTest(fetch=fetch.__name__), patch("services.album.bigquery.Client") as client_cls:
                bq = client_cls.return_value
                bq.query.return_value.result.return_value = []
                result = fetch("album-1", user_id="user-1")
                self.assertEqual(result["status"], "not_found")
                query = bq.query.call_args.args[0]
                config = bq.query.call_args.kwargs["job_config"]
                self.assertIn("a.user_id = @user_id", query)
                if fetch is album_service.fetch_album_page:
                    self.assertIn("MAX(NULLIF(a.label, ''))", query)
                    self.assertNotIn("e.label", query)
                self.assertEqual(config.maximum_bytes_billed, album_service.MAX_ALBUM_QUERY_BYTES)
                params = {param.name: param.value for param in config.query_parameters}
                self.assertEqual(params, {"album_id": "album-1", "user_id": "user-1"})

    def test_missing_user_is_rejected_without_query(self):
        with patch("services.album.bigquery.Client") as client_cls:
            for fetch in (album_service.fetch_album_page, album_service.fetch_album_narrative):
                self.assertEqual(fetch("album-1")["status"], "error")
            client_cls.assert_not_called()

    def test_page_cache_is_user_scoped(self):
        with patch("services.album.bigquery.Client") as client_cls:
            bq = client_cls.return_value
            bq.query.side_effect = [
                _job([_album_row("key-a")]), _job([]),
                _job([_album_row("key-b")]), _job([]),
            ]
            album_service.fetch_album_page("album-1", user_id="user-a")
            album_service.fetch_album_page("album-1", user_id="user-b")
        self.assertIn(("user-a", "album-1"), album_service._page_memory_cache)
        self.assertIn(("user-b", "album-1"), album_service._page_memory_cache)

    def test_page_label_falls_back_to_features_table(self):
        row = _album_row()
        row["label"] = None
        with patch("services.album.bigquery.Client") as client_cls, patch(
            "services.album._fetch_narrative_row", return_value=None
        ):
            bq = client_cls.return_value
            bq.query.side_effect = [
                _job([row]), _job([{"album_label": "Domino Recording Co"}]),
            ]
            page = album_service.fetch_album_page("album-1", user_id="user-1")
        self.assertEqual(page["label"], "Domino Recording Co")
        self.assertEqual(bq.query.call_count, 2)

    def test_page_label_fallback_tolerates_missing_features_table(self):
        row = _album_row()
        row["label"] = None
        with patch("services.album.bigquery.Client") as client_cls, patch(
            "services.album._fetch_narrative_row", return_value=None
        ):
            bq = client_cls.return_value
            bq.query.side_effect = [_job([row]), NotFound("missing")]
            page = album_service.fetch_album_page("album-1", user_id="user-1")
        self.assertEqual(page["status"], "success")
        self.assertIsNone(page["label"])

    def test_page_cache_hits_without_bigquery_when_recipe_is_unchanged(self):
        payload = {"canonical_album_key": "key-a"}
        key = ("user-1", "album-1")
        album_service._page_memory_cache[key] = {
            "fetched_at": album_service._monotonic(),
            "version": (album_service.PROMPT_VERSION, "generated-1"),
            "payload": payload,
        }
        with patch("services.album.bigquery.Client") as client_cls:
            result = album_service.fetch_album_page("album-1", user_id="user-1")
        self.assertIs(result, payload)
        client_cls.assert_not_called()

    def test_page_refreshes_old_version_and_shares_narrative_with_overlay(self):
        key = ("user-1", "album-1")
        album_service._page_memory_cache[key] = {
            "fetched_at": album_service._monotonic(),
            "version": ("v1", "generated-1"),
            "payload": {"canonical_album_key": "key-a"},
        }
        row = _narrative_row(album_service.PROMPT_VERSION, "generated-2", "new")
        with patch("services.album.bigquery.Client") as client_cls, patch(
            "services.album._fetch_narrative_row", return_value=row
        ):
            bq = client_cls.return_value
            bq.query.return_value = _job([_album_row()])
            page = album_service.fetch_album_page("album-1", user_id="user-1")
            overlay = album_service.fetch_album_narrative("album-1", user_id="user-1")
        self.assertEqual(page["narrative"]["background"], "new")
        self.assertEqual(overlay["narrative"], page["narrative"])
        self.assertEqual(bq.query.call_count, 1)
        self.assertEqual(
            album_service._narrative_memory_cache[key]["version"],
            (album_service.PROMPT_VERSION, "generated-2"),
        )

    def test_overlay_refreshes_old_version_then_hits_without_bigquery(self):
        key = ("user-1", "album-1")
        album_service._narrative_memory_cache[key] = {
            "fetched_at": album_service._monotonic(),
            "version": ("v1", "generated-1"),
            "narrative": {"background": "old"},
        }
        row = _narrative_row(album_service.PROMPT_VERSION, "generated-1", "new")
        with patch("services.album.bigquery.Client") as client_cls:
            bq = client_cls.return_value
            bq.query.return_value = _job([row])
            refreshed = album_service.fetch_album_narrative("album-1", user_id="user-1")
            cached = album_service.fetch_album_narrative("album-1", user_id="user-1")
        self.assertEqual(refreshed["narrative"]["background"], "new")
        self.assertIs(cached["narrative"], refreshed["narrative"])
        self.assertEqual(bq.query.call_count, 1)
        self.assertEqual(
            album_service._narrative_memory_cache[key]["version"],
            (album_service.PROMPT_VERSION, "generated-1"),
        )

    def test_narrative_api_requires_login_and_passes_user(self):
        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(album_bp)
        with app.test_client() as client, patch("services.album.fetch_album_narrative") as fetch:
            response = client.get("/api/album/album-1/narrative")
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login", response.location)
            fetch.assert_not_called()

            with client.session_transaction() as session:
                session["user_id"] = "user-1"
            fetch.return_value = {"status": "success", "narrative": None}
            response = client.get("/beta/api/album/album-1/narrative")
            self.assertEqual(response.status_code, 200)
            fetch.assert_called_once_with("album-1", user_id="user-1")


if __name__ == "__main__":
    unittest.main()
