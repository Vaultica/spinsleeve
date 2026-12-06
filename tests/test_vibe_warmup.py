"""
Tests for vibe engine boot warm-up hardening (`services/vibe_search.py`).

Verifies:
- Thread-safe double-checked locking: concurrent first callers trigger exactly one
  SentenceTransformer load (boot warm-up thread + early vibe request race).
- Failure sentinel behavior: a failing model load degrades to the lexical fallback
  without raising, and warmup_vibe_engine surfaces the failure via logging.
- warmup_vibe_engine preloads assets and compiles the model with a warmup encode.
"""

import os
import sys
import unittest
import threading
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

from services import vibe_search


class _VibeModelState(unittest.TestCase):
    """Saves/restores the module-level lazy-singleton state around each test."""

    def setUp(self):
        self._orig_model = vibe_search._TRANSFORMER_MODEL
        vibe_search._TRANSFORMER_MODEL = None

    def tearDown(self):
        vibe_search._TRANSFORMER_MODEL = self._orig_model


class TestThreadSafeModelInit(_VibeModelState):

    def test_concurrent_first_calls_load_model_exactly_once(self):
        calls = []
        fake_model = MagicMock()

        def fake_transformer(name):
            calls.append(name)
            return fake_model

        fake_module = MagicMock(SentenceTransformer=fake_transformer)
        results = []
        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            results.append(vibe_search._get_transformer_model())

        with patch.dict(sys.modules, {"sentence_transformers": fake_module}):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(len(calls), 1, "Model must be constructed exactly once under concurrency")
        self.assertEqual(len(results), 8)
        self.assertTrue(all(r is fake_model for r in results))

    def test_model_load_failure_sets_sentinel_without_raising(self):
        fake_module = MagicMock()
        fake_module.SentenceTransformer.side_effect = RuntimeError("boom")

        with patch.dict(sys.modules, {"sentence_transformers": fake_module}):
            self.assertIs(vibe_search._get_transformer_model(), False)
            self.assertIs(vibe_search._get_transformer_model(), False)

        self.assertEqual(fake_module.SentenceTransformer.call_count, 1,
                         "Failure sentinel must be cached (no repeated load attempts)")


class TestWarmupVibeEngine(_VibeModelState):

    def test_warmup_loads_assets_and_compiles_model(self):
        fake_model = MagicMock()
        fake_module = MagicMock(SentenceTransformer=MagicMock(return_value=fake_model))

        with patch.dict(sys.modules, {"sentence_transformers": fake_module}), \
             patch.object(vibe_search, "_load_data_assets") as mock_assets:
            vibe_search.warmup_vibe_engine()

        mock_assets.assert_called_once()
        fake_model.encode.assert_called_once_with(["warmup"], normalize_embeddings=True)

    def test_warmup_failure_is_logged_not_raised(self):
        fake_module = MagicMock()
        fake_module.SentenceTransformer.side_effect = RuntimeError("load exploded")

        with patch.dict(sys.modules, {"sentence_transformers": fake_module}), \
             patch.object(vibe_search, "_load_data_assets"):
            with patch.object(vibe_search.logger, "warning") as mock_warn:
                vibe_search.warmup_vibe_engine()

        warn_msgs = [str(c.args[0]) for c in mock_warn.call_args_list]
        self.assertTrue(any("lexical fallback" in m for m in warn_msgs),
                        "Model-load failure must surface as a warning, not a debug line")


if __name__ == "__main__":
    unittest.main()
