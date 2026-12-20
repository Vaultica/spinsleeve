import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from pipeline_v2.narrative import build_user_prompt, validate


class TestValidator(unittest.TestCase):
    def test_url_must_exist_in_input(self):
        data = {"critical_reception": [
            {"publication": "Pitchfork", "quote": "Great.", "url": "https://fabricated.example/review", "source": "web_review"},
            {"publication": "CritiqueBrainz", "quote": "Solid record overall.",
             "url": "https://critiquebrainz.org/release-group/abc", "source": "critiquebrainz"},
        ]}
        prompt = "ALBUM k\n[critiquebrainz url=https://critiquebrainz.org/release-group/abc] Solid record overall."
        out = validate("k", data, prompt, {})
        self.assertEqual(len(out["critical_reception"].split('"url"')) - 1, 1)  # only grounded entry kept
        self.assertIn("critiquebrainz", out["critical_reception"])

    def test_long_quote_from_non_cc_source_dropped(self):
        data = {"critical_reception": [
            {"publication": "Quietus", "quote": " ".join(["word"] * 30),
             "url": "https://thequietus.com/x", "source": "web_review"},
        ]}
        prompt = "ALBUM k\nhttps://thequietus.com/x review text here and more"
        out = validate("k", {**data, "background": "A story."}, prompt, {})
        self.assertIsNone(out["critical_reception"])

    def test_long_quote_from_cc_source_kept(self):
        data = {"critical_reception": [
            {"publication": "CB", "quote": " ".join(["word"] * 30),
             "url": "https://critiquebrainz.org/release-group/abc", "source": "critiquebrainz"},
        ]}
        prompt = "ALBUM k\n[critiquebrainz url=https://critiquebrainz.org/release-group/abc] " + "word " * 30
        out = validate("k", data, prompt, {})
        self.assertIsNotNone(out["critical_reception"])

    def test_empty_output_rejected(self):
        self.assertIsNone(validate("k", {"background": None}, "ALBUM k", {}))

    def test_quality_score_reflects_sources(self):
        raw = {"wikipedia": {"background": "x"}, "critiquebrainz": {"reviews": "y"}}
        data = {"background": "A story.", "critical_reception": [
            {"publication": "CB", "quote": "nice", "url": "https://critiquebrainz.org/r", "source": "critiquebrainz"}]}
        prompt = "ALBUM k\nA story.\n[critiquebrainz url=https://critiquebrainz.org/r] nice"
        out = validate("k", data, prompt, raw)
        self.assertGreaterEqual(out["narrative_quality_score"], 0.6)


class TestUserPrompt(unittest.TestCase):
    def test_truncates_longest_block_first(self):
        raw = {
            "wikipedia": {"wiki_title": "T", "background": "b" * 30000},
            "lastfm": {"album_wiki": "l" * 1000},
        }
        prompt = build_user_prompt("k", raw)
        self.assertLessEqual(len(prompt), 24500)
        self.assertIn("ALBUM k", prompt)

    def test_urls_preserved(self):
        raw = {"critiquebrainz": {"reviews": '{"url": "https://critiquebrainz.org/release-group/abc"}'}}
        # reviews is a JSON string of a list; use realistic shape
        import json as _json
        raw["critiquebrainz"]["reviews"] = _json.dumps(
            [{"text": "t", "url": "https://critiquebrainz.org/release-group/abc", "license": "CC-BY-SA-3.0"}])
        prompt = build_user_prompt("k", raw)
        self.assertIn("https://critiquebrainz.org/release-group/abc", prompt)


if __name__ == "__main__":
    unittest.main()
