import os
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

from app import app
from services import bigquery as bq_mod
from services import datastore as ds_mod


class TestGcpClientSingletons(unittest.TestCase):

    def tearDown(self):
        bq_mod._bq_client = None
        ds_mod._ds_client = None

    def test_bigquery_client_reused(self):
        bq_mod._bq_client = None
        with patch.object(bq_mod.bigquery, "Client", return_value=MagicMock()) as mock_client:
            first = bq_mod.get_bigquery_client()
            second = bq_mod.get_bigquery_client()
        self.assertIs(first, second)
        mock_client.assert_called_once()

    def test_datastore_client_reused(self):
        ds_mod._ds_client = None
        with patch.object(ds_mod.datastore, "Client", return_value=MagicMock()) as mock_client:
            first = ds_mod.get_datastore_client()
            second = ds_mod.get_datastore_client()
        self.assertIs(first, second)
        mock_client.assert_called_once()


class TestWarmRoute(unittest.TestCase):

    def _run_route(self, client, mock_thread):
        with patch("threading.Thread", mock_thread):
            return client.get("/api/crate/warm")

    def test_warm_route_returns_immediately(self):
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["user_id"] = "sergebou"
            res = self._run_route(client, MagicMock())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["status"], "warming")

    def test_warm_route_primes_catalog_and_engine(self):
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["user_id"] = "sergebou"
            mock_thread = MagicMock()
            with patch("services.catalog.fetch_user_album_data") as mock_fetch, \
                 patch("services.vibe_search.warmup_vibe_engine") as mock_engine:
                res = self._run_route(client, mock_thread)
                self.assertEqual(res.status_code, 200)
                kwargs = mock_thread.call_args[1]
                self.assertEqual(kwargs.get("name"), "crate-warmup")
                kwargs["target"]()
        mock_fetch.assert_called_once_with("sergebou")
        mock_engine.assert_called_once()

    def test_warm_route_needs_login(self):
        with app.test_client() as client:
            res = self._run_route(client, MagicMock())
        self.assertIn(res.status_code, (301, 302, 401, 403))


class TestCompilerPoolOverlap(unittest.TestCase):

    @patch("services.datastore.save_vibe_search_to_datastore")
    @patch("services.datastore.get_vibe_search_from_datastore", return_value=None)
    @patch("services.vibe_search.fetch_candidate_pool", return_value=[])
    @patch("services.vibe_llm.requests.post")
    def test_empty_pool_returns_heuristic_while_compiler_in_flight(
            self, mock_post, mock_pool, mock_ds_get, mock_ds_save):
        from services.vibe_llm import llm_vibe_search
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
        mock_post.return_value = resp

        with patch.dict(os.environ, {"MISTRAL_API_KEY": "test-key"}):
            payload = llm_vibe_search("u1", "smoky jazz", provider="mistral", mode="compiler", top_k=3)

        self.assertEqual(payload["engine"], "heuristic")
        self.assertTrue(mock_pool.called)

    @patch("services.datastore.save_vibe_search_to_datastore")
    @patch("services.datastore.get_vibe_search_from_datastore", return_value=None)
    @patch("services.vibe_search.search_user_crate")
    @patch("services.vibe_search.fetch_candidate_pool")
    @patch("services.vibe_llm.requests.post")
    def test_compiler_failure_propagates_to_fallback(
            self, mock_post, mock_pool, mock_search, mock_ds_get, mock_ds_save):
        from services.vibe_llm import llm_vibe_search
        import requests as requests_mod
        from services.vibe_search import extract_query_intent
        mock_pool.return_value = [{
            "album_id": "alb1", "album_name": "Sunburst", "album_artist_name": "Sky",
            "release_year": 1977, "album_plays": 10.0, "macro_genre": "Jazz",
        }]
        mock_search.return_value = ([{
            "album_id": "alb1", "album_name": "Sunburst", "album_artist_name": "Sky",
            "release_year": 1977, "album_plays": 10.0,
        }], extract_query_intent("smoky jazz"))
        mock_post.side_effect = requests_mod.exceptions.Timeout

        with patch.dict(os.environ, {"MISTRAL_API_KEY": "test-key"}):
            payload = llm_vibe_search("u1", "smoky jazz", provider="mistral", mode="compiler", top_k=3)

        self.assertTrue(payload["fallback"])
        self.assertEqual(payload["engine"], "heuristic")


if __name__ == "__main__":
    unittest.main()
