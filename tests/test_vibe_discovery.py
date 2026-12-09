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
import datetime
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

from services import vibe_discovery
from services.vibe_llm import VibeLLMError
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

    def setUp(self):
        # hermetic: real Datastore state and the universe resolve cache must not leak in
        self._uni = vibe_discovery._UNIVERSE_RESOLVE_INDEX
        vibe_discovery._UNIVERSE_RESOLVE_INDEX = {}
        self.addCleanup(setattr, vibe_discovery, "_UNIVERSE_RESOLVE_INDEX", self._uni)
        self._j = patch("services.vibe_discovery.get_vibe_discovery_job", return_value=None)
        self._j.start()
        self.addCleanup(self._j.stop)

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

    @patch("services.vibe_discovery.save_vibe_discovery_job")
    @patch("services.vibe_discovery.save_vibe_search_to_datastore")
    @patch("services.vibe_discovery.fetch_user_album_data")
    @patch("services.vibe_discovery.get_vibe_search_from_datastore")
    @patch("services.vibe_discovery.run_compiler_intent")
    @patch("services.vibe_discovery._call_llm_recall")
    @patch("services.vibe_discovery.build_spotify_client")
    def test_vibe_discovery_search_success(self, mock_client, mock_recall, mock_compiler, mock_ds_get, mock_fetch,
                                           mock_ds_save, mock_job_save):
        mock_fetch.return_value = {"albums": MOCK_CATALOG_ALBUMS}
        mock_ds_get.return_value = None
        mock_compiler.return_value = {"clean_vibe_query": "ambient jazz", "macro_genres": ["Jazz"]}
        suggestions = [
            {"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "Lush ambient jazz piano"},
            {"artist": "Harold Budd", "album": "Ambient 2", "year": 1978, "reason": "Sparse cathedral tones"},
            {"artist": "Harold Budd", "album": "The White Arcades", "year": 1988, "reason": "Hazy minimal piano"},
        ]
        mock_recall.return_value = {"suggestions": suggestions}

        catalog = {
            "The Pavilion of Dreams": ("spot_123", "1978-05"),
            "Ambient 2": ("spot_124", "1978-06"),
            "The White Arcades": ("spot_125", "1988-03"),
        }

        def _search(q, type, limit):
            name = q.split("album:", 1)[1].rsplit(" artist:", 1)[0]
            album_id, date = catalog[name]
            return {"albums": {"items": [{
                "id": album_id,
                "name": name,
                "artists": [{"name": "Harold Budd"}],
                "release_date": date,
                "images": [{"url": "http://img"}],
                "label": "All Saints",
                "total_tracks": 9,
                "genres": ["ambient"],
            }]}}

        sp_mock = MagicMock()
        sp_mock.search.side_effect = _search
        mock_client.return_value = sp_mock

        payload = vibe_discovery_search("sergebou", "ambient jazz", provider="mistral")
        self.assertTrue(payload["discovery"])
        self.assertEqual(payload["resolved_count"], 3)
        self.assertEqual(payload["results"][0]["album_id"], "spot_123")
        self.assertEqual(payload["results"][0]["artist_name"], "Harold Budd")
        row = payload["results"][0]
        self.assertEqual(row["album_artist_name"], "Harold Budd")
        self.assertEqual(row["album_label"], "All Saints")
        self.assertEqual(row["album_tracks_total"], 9)
        self.assertEqual(row["album_genres"], ["ambient"])
        self.assertTrue(row["is_discovery"])
        mock_ds_save.assert_called_once()
        mock_job_save.assert_called_once()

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

MOCK_SP_HIT = {
    "id": "spot_abc",
    "name": "The Pavilion of Dreams",
    "artists": [{"name": "Harold Budd"}],
    "release_date": "1978-05",
    "images": [{"url": "http://img"}],
}


def _sp_client(hits):
    sp = MagicMock()
    sp.search.return_value = {"albums": {"items": hits}}
    return sp


class TestUniverseResolveCache(unittest.TestCase):
    """APP-23 lever 3: universe resolve cache ahead of Spotify; misses fall through."""

    def setUp(self):
        self._uni_backup = vibe_discovery._UNIVERSE_RESOLVE_INDEX
        vibe_discovery._UNIVERSE_RESOLVE_INDEX = {
            ("harold budd", "the pavilion of dreams"): {
                "album_id": "uni_123", "album_name": "The Pavilion of Dreams",
                "album_artist_name": "Harold Budd", "album_image_url": "http://img",
                "release_year": 1978, "label": "Obscure",
            }}

    def tearDown(self):
        vibe_discovery._UNIVERSE_RESOLVE_INDEX = self._uni_backup

    def _suggestion(self):
        return [{"artist": "Harold Budd", "album": "The Pavilion of Dreams",
                 "year": 1978, "reason": "r"}]

    def test_cache_hit_resolves_without_spotify(self):
        resolved = vibe_discovery.resolve_suggestions(self._suggestion(), None, set(), set())
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["resolved_via"], "universe-cache")
        self.assertEqual(resolved[0]["album_id"], "uni_123")
        self.assertEqual(resolved[0]["album_image_url"], "http://img")
        self.assertEqual(resolved[0]["release_year"], 1978)

    def test_cache_miss_falls_through_to_spotify(self):
        sp_hit = dict(MOCK_SP_HIT, id="spot_boc", name="Music Has the Right to Children",
                      artists=[{"name": "Boards of Canada"}], release_date="1998")
        resolved = vibe_discovery.resolve_suggestions(
            [{"artist": "Boards of Canada", "album": "Music Has the Right to Children",
              "year": 1998, "reason": "r"}],
            _sp_client([sp_hit]), set(), set())
        self.assertEqual(len(resolved), 1)
        self.assertNotEqual(resolved[0]["resolved_via"], "universe-cache")

    def test_cache_record_missing_image_falls_through(self):
        vibe_discovery._UNIVERSE_RESOLVE_INDEX = {
            ("harold budd", "the pavilion of dreams"): {
                "album_id": "uni_123", "album_name": "The Pavilion of Dreams",
                "album_artist_name": "Harold Budd", "album_image_url": "", "release_year": 1978}}
        resolved = vibe_discovery.resolve_suggestions(
            self._suggestion(), _sp_client([MOCK_SP_HIT]), set(), set())
        self.assertEqual(resolved[0]["album_id"], "spot_abc")

    def test_kill_switch_disables_cache(self):
        with patch.dict(os.environ, {"VIBE_DISCOVERY_UNIVERSE_CACHE": "0"}):
            resolved = vibe_discovery.resolve_suggestions(self._suggestion(), None, set(), set())
        self.assertEqual(resolved, [])


class TestResolver(unittest.TestCase):

    def setUp(self):
        # These tests assert Spotify-resolver behaviour; neutralize the APP-22
        # universe resolve cache (module-level global, otherwise shared across tests).
        self._uni_backup = vibe_discovery._UNIVERSE_RESOLVE_INDEX
        vibe_discovery._UNIVERSE_RESOLVE_INDEX = {}

    def tearDown(self):
        vibe_discovery._UNIVERSE_RESOLVE_INDEX = self._uni_backup

    def test_accepts_fuzzy_match_with_the_prefix(self):
        hit = dict(MOCK_SP_HIT, name="Pavilion of Dreams")
        resolved = vibe_discovery.resolve_suggestions(
            [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}],
            _sp_client([hit]), set(), set())
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["album_id"], "spot_abc")

    def test_rejects_below_similarity_threshold(self):
        hit = dict(MOCK_SP_HIT, name="Completely Different Record")
        resolved = vibe_discovery.resolve_suggestions(
            [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}],
            _sp_client([hit]), set(), set())
        self.assertEqual(resolved, [])

    def test_rejects_year_outside_tolerance(self):
        hit = dict(MOCK_SP_HIT, release_date="1995-01")
        resolved = vibe_discovery.resolve_suggestions(
            [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}],
            _sp_client([hit]), set(), set())
        self.assertEqual(resolved, [])

    def test_requires_artist_equality(self):
        hit = dict(MOCK_SP_HIT, artists=[{"name": "Someone Else"}])
        resolved = vibe_discovery.resolve_suggestions(
            [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}],
            _sp_client([hit]), set(), set())
        self.assertEqual(resolved, [])

    def test_owned_pair_and_owned_key_excluded(self):
        hit = dict(MOCK_SP_HIT)
        resolved = vibe_discovery.resolve_suggestions(
            [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}],
            _sp_client([hit]), {("harold budd", "the pavilion of dreams")}, set())
        self.assertEqual(resolved, [])
        resolved = vibe_discovery.resolve_suggestions(
            [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}],
            _sp_client([hit]), set(), {"spot_abc"})
        self.assertEqual(resolved, [])

    def test_dedupes_by_spotify_id_and_caps_pool(self):
        hits = [dict(MOCK_SP_HIT, name=f"Album Vol. {i}", id="spot_abc" if i == 1 else f"spot_{i}")
                for i in range(1, 16)]
        suggestions = [{"artist": "Harold Budd", "album": f"Album Vol. {i}", "year": None, "reason": "r"}
                       for i in range(1, 16)]
        with patch("services.vibe_discovery._max_resolved", return_value=3):
            resolved = vibe_discovery.resolve_suggestions(suggestions, _sp_client(hits), set(), set())
        self.assertLessEqual(len(resolved), 3)
        ids = [r["album_id"] for r in resolved]
        self.assertEqual(len(ids), len(set(ids)))


class TestSuggestionClamps(unittest.TestCase):

    def test_reason_length_cap_and_max_suggestions(self):
        raw = {"suggestions": [
            {"artist": f"A{i}", "album": f"B{i}", "year": 1970 + i, "reason": "x" * 200}
            for i in range(25)
        ]}
        with patch("services.vibe_discovery._max_suggestions", return_value=10):
            out = vibe_discovery.validate_suggestions(raw)
        self.assertEqual(len(out), 10)
        self.assertTrue(all(len(s["reason"]) <= 80 for s in out))

    def test_bad_year_becomes_none(self):
        out = vibe_discovery.validate_suggestions({"suggestions": [
            {"artist": "A", "album": "B", "year": "18o2", "reason": "r"}]})
        self.assertEqual(out[0]["year"], None)


class TestTriggerRules(unittest.TestCase):

    def test_discovery_worthy(self):
        self.assertTrue(vibe_discovery._discovery_worthy(
            {"clean_vibe_query": "japanese city pop", "moods": ["nocturnal"]}))
        self.assertTrue(vibe_discovery._discovery_worthy(
            {"clean_vibe_query": "japanese city pop", "expanded_terms": ["a", "b"]}))
        self.assertTrue(vibe_discovery._discovery_worthy(
            {"clean_vibe_query": "warm analog", "macro_genres": ["Jazz"]}))
        self.assertFalse(vibe_discovery._discovery_worthy(
            {"clean_vibe_query": "4ad records from the 80s"}))
        self.assertFalse(vibe_discovery._discovery_worthy({"clean_vibe_query": ""}))
        self.assertFalse(vibe_discovery._discovery_worthy(None))

    def _run_prewarm(self, payload, env=None, job_saver=None, compute=None):
        calls = {"thread_started": False, "job": None}
        target_holder = {}

        def fake_thread(target=None, name=None, daemon=None):
            calls["thread_started"] = True
            target_holder["target"] = target

            class _T:
                def start(self):
                    target_holder["target"]()

            return _T()

        saver = job_saver or MagicMock()
        with patch("services.vibe_discovery.threading.Thread", side_effect=fake_thread), \
             patch.dict(os.environ, env or {}, clear=False), \
             patch("services.vibe_discovery.save_vibe_discovery_job", saver), \
             patch("services.vibe_discovery._compute_discovery_payload",
                   compute or MagicMock(return_value={"discovery": True})):
            vibe_discovery.maybe_prewarm_discovery("u1", "japanese city pop", "mistral", payload)
        return calls, saver

    def test_qualifying_search_prewarms(self):
        payload = {"fallback": False, "cached": False,
                   "detected_intent": {"clean_vibe_query": "q", "moods": ["warm"]}}
        calls, saver = self._run_prewarm(payload, env={"VIBE_DISCOVERY_PREWARM": "1"})
        self.assertTrue(calls["thread_started"])
        statuses = [c.args[2] for c in saver.call_args_list]
        self.assertIn("pending", statuses)
        self.assertIn("done", statuses)

    def test_fallback_result_no_prewarm(self):
        calls, saver = self._run_prewarm({"fallback": True, "detected_intent": {"clean_vibe_query": "q", "moods": ["x"]}})
        self.assertFalse(calls["thread_started"])
        self.assertEqual(saver.call_args_list, [])

    def test_cached_result_no_prewarm(self):
        calls, saver = self._run_prewarm({"cached": True, "detected_intent": {"clean_vibe_query": "q", "moods": ["x"]}})
        self.assertFalse(calls["thread_started"])

    def test_label_only_query_no_prewarm(self):
        calls, saver = self._run_prewarm({"fallback": False, "detected_intent": {"clean_vibe_query": "4ad records"}})
        self.assertFalse(calls["thread_started"])

    def test_env_master_switch_off_no_prewarm(self):
        payload = {"fallback": False, "detected_intent": {"clean_vibe_query": "q", "moods": ["x"]}}
        calls, _ = self._run_prewarm(payload, env={"VIBE_DISCOVERY_PREWARM": "0"})
        self.assertFalse(calls["thread_started"])

    def test_daily_cap_enforced(self):
        payload = {"fallback": False, "detected_intent": {"clean_vibe_query": "q", "moods": ["x"]}}
        calls, _ = self._run_prewarm(payload, env={"VIBE_DISCOVERY_PREWARM_DAILY_CAP": "0"})
        self.assertFalse(calls["thread_started"])


class TestJobLifecycle(unittest.TestCase):

    def setUp(self):
        self._patches = [
            patch("services.vibe_discovery.get_vibe_search_from_datastore", return_value=None),
            patch("services.vibe_discovery.fetch_user_album_data", return_value={"albums": MOCK_CATALOG_ALBUMS}),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def test_pending_job_returns_pending_marker(self):
        fresh = MagicMock()
        fresh.timestamp.return_value = datetime.datetime.now(datetime.timezone.utc).timestamp() - 1
        with patch("services.vibe_discovery.get_vibe_discovery_job",
                   return_value={"status": "pending", "created_ts": fresh}):
            payload = vibe_discovery_search("u1", "ambient jazz", provider="mistral")
        self.assertTrue(payload.get("pending"))

    def test_done_job_serves_payload(self):
        stored = {"query": "ambient jazz", "discovery": True, "results": [{"album_id": "x"}]}
        with patch("services.vibe_discovery.get_vibe_discovery_job",
                   return_value={"status": "done", "payload": stored}):
            payload = vibe_discovery_search("u1", "ambient jazz", provider="mistral")
        self.assertEqual(payload["results"][0]["album_id"], "x")

    def test_stale_pending_job_recomputes(self):
        stale = MagicMock()
        stale.timestamp.return_value = datetime.datetime.now(datetime.timezone.utc).timestamp() - 999
        with patch("services.vibe_discovery.get_vibe_discovery_job",
                   return_value={"status": "pending", "created_ts": stale}), \
             patch("services.vibe_discovery._compute_discovery_payload",
                   return_value={"discovery": True, "results": [], "resolved_count": 0}), \
             patch("services.vibe_discovery.save_vibe_discovery_job") as saver, \
             patch("services.vibe_discovery.save_vibe_search_to_datastore"):
            payload = vibe_discovery_search("u1", "ambient jazz", provider="mistral")
        self.assertTrue(payload.get("discovery"))
        self.assertTrue(any(c.args[2] == "done" for c in saver.call_args_list))

    def test_failed_job_recomputes(self):
        with patch("services.vibe_discovery.get_vibe_discovery_job",
                   return_value={"status": "failed", "error": "boom"}), \
             patch("services.vibe_discovery._compute_discovery_payload",
                   return_value={"discovery": True, "results": []}), \
             patch("services.vibe_discovery.save_vibe_discovery_job"), \
             patch("services.vibe_discovery.save_vibe_search_to_datastore"):
            payload = vibe_discovery_search("u1", "ambient jazz", provider="mistral")
        self.assertTrue(payload.get("discovery"))


class TestFallbackChain(unittest.TestCase):

    def setUp(self):
        self._p = patch("services.vibe_discovery.get_vibe_search_from_datastore", return_value=None)
        self._p.start()
        self.addCleanup(self._p.stop)
        # hermetic: no stale pre-warm job records from real Datastore, no universe cache
        self._j = patch("services.vibe_discovery.get_vibe_discovery_job", return_value=None)
        self._j.start()
        self.addCleanup(self._j.stop)
        self._uni = vibe_discovery._UNIVERSE_RESOLVE_INDEX
        vibe_discovery._UNIVERSE_RESOLVE_INDEX = {}
        self.addCleanup(setattr, vibe_discovery, "_UNIVERSE_RESOLVE_INDEX", self._uni)

    def test_recall_failure_returns_crate_fallback_banner(self):
        with patch("services.vibe_discovery.fetch_user_album_data", return_value={"albums": []}), \
             patch("services.vibe_discovery.run_compiler_intent", return_value={"clean_vibe_query": "q"}), \
             patch("services.vibe_discovery._call_llm_recall", side_effect=VibeLLMError("timeout")):
            payload = vibe_discovery_search("u1", "ambient jazz", provider="mistral")
        self.assertTrue(payload["crate_fallback"])
        self.assertIn("crate matches", payload["banner"])
        self.assertEqual(payload["results"], [])

    def test_low_yield_reports_empty_state_with_counts(self):
        with patch("services.vibe_discovery.fetch_user_album_data", return_value={"albums": MOCK_CATALOG_ALBUMS}), \
             patch("services.vibe_discovery.run_compiler_intent", return_value={"clean_vibe_query": "q"}), \
             patch("services.vibe_discovery._call_llm_recall",
                   return_value={"suggestions": [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}]}), \
             patch("services.vibe_discovery.build_spotify_client", return_value=_sp_client([MOCK_SP_HIT])), \
             patch("services.vibe_discovery.save_vibe_discovery_job"), \
             patch("services.vibe_discovery.save_vibe_search_to_datastore"):
            payload = vibe_discovery_search("u1", "ambient jazz", provider="mistral")
        self.assertTrue(payload["low_yield"])
        self.assertEqual(payload["resolved_count"], 1)
        # APP-23 lever 3b: partial results are returned even under the floor
        self.assertEqual(len(payload["results"]), 1)

    def test_rerank_failure_keeps_recall_order(self):
        resolved = [{"album_id": "a", "album_name": "A", "artist_name": "X", "release_year": 1978, "llm_reason": "first"},
                    {"album_id": "b", "album_name": "B", "artist_name": "Y", "release_year": 1979, "llm_reason": "second"}]
        broken_callers = {"mistral": MagicMock(side_effect=VibeLLMError("rerank down"))}
        with patch.dict(vibe_discovery._PROVIDER_CALLERS, broken_callers, clear=True):
            out = vibe_discovery._rerank_resolved("q", resolved, "mistral")
        self.assertEqual([r["album_id"] for r in out], ["a", "b"])

    def test_nan_payload_sanitized(self):
        with patch("services.vibe_discovery.fetch_user_album_data", return_value={"albums": MOCK_CATALOG_ALBUMS}), \
             patch("services.vibe_discovery.run_compiler_intent", return_value={"clean_vibe_query": "q"}), \
             patch("services.vibe_discovery._call_llm_recall",
                   return_value={"suggestions": [{"artist": "Harold Budd", "album": "The Pavilion of Dreams", "year": 1978, "reason": "r"}]}), \
             patch("services.vibe_discovery.build_spotify_client", return_value=_sp_client([MOCK_SP_HIT])), \
             patch("services.vibe_discovery.resolve_suggestions",
                   return_value=[{"album_id": "x", "match_similarity": float("nan")}]), \
             patch("services.vibe_discovery.save_vibe_discovery_job"), \
             patch("services.vibe_discovery.save_vibe_search_to_datastore"):
            payload = vibe_discovery_search("u1", "ambient jazz", provider="mistral")
        self.assertNotIn("NaN", json.dumps(payload))


class TestDiscoveryNotes(unittest.TestCase):

    def test_cached_notes_served(self):
        with patch("services.vibe_discovery.get_vibe_discovery_notes", return_value="Classic 1978 ambient."):
            out = vibe_discovery.get_discovery_notes("spot_abc", "Album", "Artist")
        self.assertEqual(out["notes"], "Classic 1978 ambient.")
        self.assertTrue(out["cached"])

    def test_notes_generated_and_persisted(self):
        with patch("services.vibe_discovery.get_vibe_discovery_notes", return_value=None), \
             patch("services.vibe_discovery._call_llm_text", return_value="A lush 1978 record.") as gen, \
             patch("services.vibe_discovery.save_vibe_discovery_notes") as saver:
            out = vibe_discovery.get_discovery_notes("spot_abc", "Album", "Artist", provider="mistral")
        self.assertEqual(out["notes"], "A lush 1978 record.")
        self.assertFalse(out.get("cached", False))
        saver.assert_called_once()
        gen.assert_called_once()

    def test_notes_failure_never_raises(self):
        with patch("services.vibe_discovery.get_vibe_discovery_notes", return_value=None), \
             patch("services.vibe_discovery._call_llm_text", side_effect=VibeLLMError("down")):
            out = vibe_discovery.get_discovery_notes("spot_abc", "Album", "Artist", provider="mistral")
        self.assertIsNone(out["notes"])

    def test_notes_route(self):
        from app import app
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["user_id"] = "sergebou"
            with patch("services.vibe_discovery.get_discovery_notes",
                       return_value={"album_id": "spot_abc", "notes": "Nice."}):
                res = client.get("/api/crate/vibe-discovery/notes?album_id=spot_abc&album_name=A&artist_name=B")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["notes"], "Nice.")


class TestRouteContract(unittest.TestCase):

    def test_pending_route_returns_202(self):
        from app import app
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["user_id"] = "sergebou"
            with patch("services.vibe_discovery.vibe_discovery_search",
                       return_value={"pending": True, "job_id": "u1::q", "discovery": True}):
                res = client.get("/api/crate/vibe-discovery?q=test")
            self.assertEqual(res.status_code, 202)
            self.assertTrue(res.get_json()["pending"])

    def test_route_stays_thin_no_llm_imports_at_module_level(self):
        import inspect
        import routes.crate as crate_mod
        src = inspect.getsource(crate_mod)
        header = src.split("@crate_bp.route")[0]
        self.assertNotIn("vibe_llm", header)
        self.assertNotIn("vibe_discovery", header)


if __name__ == "__main__":
    unittest.main()
