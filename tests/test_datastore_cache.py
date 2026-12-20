import os
import sys
import unittest
import gzip
import json
import datetime
from unittest.mock import patch, MagicMock

# Add src to path for testing
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from report_v2.app import (
    get_catalog_from_datastore,
    save_catalog_to_datastore,
    fetch_user_album_data,
    DATASTORE_CACHE_TTL,
    _user_album_cache
)


class TestDatastoreCatalogCache(unittest.TestCase):

    def setUp(self):
        # Clear in-memory caches between tests
        _user_album_cache.clear()

    def test_compression_decompression_roundtrip(self):
        sample_catalog = {
            "albums": [
                {
                    "album_id": "test1",
                    "album_name": "Kid A",
                    "album_artist_name": "Radiohead",
                    "release_year": "2000",
                    "album_tracks_total": 10,
                    "album_track_plays": 50,
                    "album_plays": 5.0,
                    "album_normalized_plays": 5,
                    "album_plays_display": "🔥 5 Plays",
                    "album_plays_tooltip": "Estimated complete album spins based on 50 track plays across 10 tracks",
                    "album_track_plays_30d": 20,
                    "album_plays_30d": 2.0,
                    "album_normalized_plays_30d": 2,
                    "album_plays_display_30d": "🔥 2 Plays (30D)",
                    "album_plays_tooltip_30d": "Estimated complete album spins in last 30 days based on 20 track plays across 10 tracks",
                    "has_gatefold": True
                }
            ],
            "top_genres": ["art rock", "electronic"],
            "kpis": {"total_albums": 1, "played_albums": 1, "total_plays": 50}
        }

        raw_json = json.dumps(sample_catalog)
        compressed = gzip.compress(raw_json.encode("utf-8"))
        self.assertLess(len(compressed), len(raw_json))

        decompressed = json.loads(gzip.decompress(compressed).decode("utf-8"))
        self.assertEqual(decompressed, sample_catalog)

    @patch("services.datastore.get_datastore_client")
    def test_save_and_get_catalog_mocked(self, mock_ds_client_func):
        mock_ds = MagicMock()
        mock_ds_client_func.return_value = mock_ds

        stored_entities = {}

        def mock_put(entity):
            stored_entities[entity.key.name] = entity

        def mock_get(key):
            return stored_entities.get(key.name)

        def make_key(kind, name):
            k = MagicMock()
            k.name = name
            return k

        mock_ds.put.side_effect = mock_put
        mock_ds.get.side_effect = mock_get
        mock_ds.key.side_effect = make_key

        sample_data = {
            "albums": [{"album_name": "In Rainbows"}],
            "top_genres": ["rock"],
            "kpis": {"total_albums": 1}
        }

        # Save to Datastore
        save_catalog_to_datastore("user123", sample_data)
        self.assertIn("user123", stored_entities)
        saved_entity = stored_entities["user123"]
        self.assertIn("compressed_payload", saved_entity)
        self.assertIn("album_count", saved_entity)

        # Retrieve from Datastore
        retrieved = get_catalog_from_datastore("user123")
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved["albums"][0]["album_name"], "In Rainbows")

    @patch("services.datastore.get_datastore_client")
    def test_get_catalog_expired_returns_none(self, mock_ds_client_func):
        mock_ds = MagicMock()
        mock_ds_client_func.return_value = mock_ds

        mock_entity = {
            "compressed_payload": gzip.compress(b'{"albums": []}'),
            # 2 days old
            "updated_at": datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2)
        }
        mock_ds.get.return_value = mock_entity
        mock_ds.key.return_value = MagicMock()

        result = get_catalog_from_datastore("expired_user")
        self.assertIsNone(result)

    @patch("services.catalog.get_catalog_from_datastore")
    @patch("services.catalog.get_bigquery_client")
    def test_fetch_user_album_data_tier2_cache_hit(self, mock_get_bq_client, mock_get_ds_catalog):
        mock_get_ds_catalog.return_value = {
            "albums": [{"album_name": "OK Computer", "album_plays_display": "🔥 10 Plays", "added_at": "2024-05-12T15:30:00Z", "macro_genre": "Alternative", "derived_moods": [], "descriptive_tags": []}],
            "top_genres": ["alternative"],
            "kpis": {"total_albums": 1}
        }

        # Call fetch_user_album_data with empty in-memory cache
        res = fetch_user_album_data("cached_user")

        # Datastore cache was checked and hit
        mock_get_ds_catalog.assert_called_once_with("cached_user")
        # BigQuery client was NEVER instantiated!
        mock_get_bq_client.assert_not_called()
        self.assertEqual(res["albums"][0]["album_name"], "OK Computer")

    @patch("services.catalog.save_catalog_to_datastore")
    @patch("services.catalog.get_catalog_from_datastore")
    @patch("services.catalog.get_bigquery_client")
    def test_fetch_user_album_data_refreshes_legacy_semantic_cache(self, mock_get_bq_client, mock_get_ds_catalog, mock_save):
        import pandas as pd
        mock_get_ds_catalog.return_value = {
            "albums": [{"album_name": "Old", "added_at": "2024-01-01T00:00:00Z"}]
        }
        mock_bq = MagicMock()
        mock_get_bq_client.return_value = mock_bq
        mock_bq.query.return_value.to_dataframe.return_value = pd.DataFrame([{
            "album_id": "aid_legacy", "album_name": "Legacy", "album_artist_name": "Artist",
            "album_image_url": None, "release_year": "2000", "added_at": "2024-01-01T00:00:00Z",
            "album_genres": "rock", "album_track_plays": 0, "album_plays": 0.0,
            "album_track_plays_30d": 0, "album_plays_30d": 0.0, "album_tracks_total": 10,
            "album_label": "Label", "album_description": None, "personnel": None,
            "pitchfork_score": None, "discogs_rating": None, "enriched_styles": None,
            "macro_genre": "Rock", "derived_moods": ["Chill"],
            "descriptive_tags": ["Indie"], "enrichment_quality_score": 0.5,
        }])

        res = fetch_user_album_data("legacy_user")

        mock_get_bq_client.assert_called_once()
        mock_save.assert_called_once()
        self.assertEqual(res["albums"][0]["macro_genre"], "Rock")
        self.assertEqual(res["albums"][0]["derived_moods"], ["Chill"])
        self.assertEqual(res["albums"][0]["descriptive_tags"], ["Indie"])

    @patch("services.catalog.get_catalog_from_datastore")
    @patch("services.catalog.get_bigquery_client")
    def test_fetch_user_album_data_app16_fields(self, mock_get_bq_client, mock_get_ds_catalog):
        mock_get_ds_catalog.return_value = None
        mock_bq = MagicMock()
        mock_get_bq_client.return_value = mock_bq

        import pandas as pd
        df_fake = pd.DataFrame([
            {
                "album_id": "aid_1",
                "album_name": "Kid A",
                "album_artist_name": "Radiohead",
                "album_image_url": "http://img.jpg",
                "release_year": "2000",
                "added_at": "2024-01-01T00:00:00Z",
                "album_genres": "electronic, rock",
                "album_track_plays": 20,
                "album_plays": 2.0,
                "album_track_plays_30d": 10,
                "album_plays_30d": 1.0,
                "album_tracks_total": 10,
                "album_description": "Gatefold notes",
                "personnel": "Nigel Godrich (Producer)",
                "pitchfork_score": "10/10",
                "discogs_rating": 4.9,
                "enriched_styles": "IDM, Experimental",
                "macro_genre": "Electronic",
                "derived_moods": ["Atmospheric", "Late Night"],
                "descriptive_tags": ["Synthesizers", "Minimalist"],
                "enrichment_quality_score": 0.95
            }
        ])
        mock_bq.query.return_value.to_dataframe.return_value = df_fake

        res = fetch_user_album_data("test_app16_user")
        self.assertEqual(len(res["albums"]), 1)
        album = res["albums"][0]
        self.assertEqual(album["macro_genre"], "Electronic")
        self.assertEqual(album["derived_moods"], ["Atmospheric", "Late Night"])
        self.assertEqual(album["descriptive_tags"], ["Synthesizers", "Minimalist"])
        self.assertEqual(album["enrichment_quality_score"], 0.95)

    @patch("services.datastore.get_datastore_client")
    def test_invalidate_user_analytics_and_pal_caches(self, mock_ds_client_func):
        from services.datastore import invalidate_user_analytics_cache, invalidate_pal_compatibility_cache
        mock_ds = MagicMock()
        mock_ds_client_func.return_value = mock_ds

        entity1 = MagicMock()
        entity1.key.name = "sergebou::30d"
        entity2 = MagicMock()
        entity2.key.name = "otheruser::30d"

        entity_pal1 = MagicMock()
        entity_pal1.key.name = "sergebou::pal123::30d"
        entity_pal2 = MagicMock()
        entity_pal2.key.name = "pal123::sergebou::30d"
        entity_pal3 = MagicMock()
        entity_pal3.key.name = "userA::userB::30d"

        mock_ds.query.side_effect = lambda kind: MagicMock(
            fetch=lambda: [entity1, entity2] if kind == "UserAnalyticsCache" else [entity_pal1, entity_pal2, entity_pal3]
        )

        invalidate_user_analytics_cache("sergebou")
        mock_ds.delete_multi.assert_called()

        invalidate_pal_compatibility_cache("sergebou")
        mock_ds.delete_multi.assert_called()


if __name__ == "__main__":
    unittest.main()
