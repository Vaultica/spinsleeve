"""APP-20 album page template regression tests."""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from jinja2 import Environment, FileSystemLoader

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "templates")


def render(a: dict, sides: dict) -> str:
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR))
    env.filters["upper"] = str.upper
    return env.get_template("album.html").render(a=a, sides=sides)


RICH = {
    "status": "success", "album_id": "a1", "canonical_album_key": "x::y",
    "album_name": "Rifts", "artist_name": "Oneohtrix Point Never",
    "image_url": "http://img/1.jpg", "release_year": "2012", "label": "Software",
    "album_description": "legacy desc", "personnel": "Dan Lopatin (everything)",
    "macro_genre": "Electronic", "descriptive_tags": ["Ambient", "Experimental"],
    "score_chips": [{"label": "Discogs", "score": "4.1/5"}],
    "wikipedia_url": "https://en.wikipedia.org/wiki/Rifts", "discogs_url": None,
    "narrative": {
        "pull_quote": "A fine record.", "pull_quote_source": "Pitchfork",
        "background": "It is a compilation.", "sound_and_style": "Synths.",
        "legacy": "Cult classic.",
        "critical_reception": '[{"publication": "Pitchfork", "quote": "Great.", "url": "https://pitchfork.com/x", "source": "web_review"}]',
        "narrative_quality_score": 0.9,
    },
    "reception": [{"publication": "Pitchfork", "quote": "Great.", "score": "8.4/10", "url": "https://pitchfork.com/x", "source": "web_review"}],
    "total_plays": 42,
    "monthly_plays": [{"month": "2026-01", "plays": 3}, {"month": "2026-02", "plays": 9}],
}
RICH_SIDES = {"Side A": [{"name": "Track One"}], "Side B": [{"name": "Track Two"}]}


class TestAlbumPageTemplate(unittest.TestCase):
    def test_rich_page_renders_all_sections(self):
        html = render(RICH, RICH_SIDES)
        self.assertIn("Album Narrative", html)
        self.assertIn("A fine record.", html)
        self.assertIn("The Story", html)
        self.assertIn("Critical Reception", html)
        self.assertIn("SIDE A", html)
        self.assertIn("Personnel", html)
        self.assertIn("/album/a1", html)
        self.assertIn("Software · 2012", html)

    def test_album_page_divs_are_balanced(self):
        html = render(RICH, RICH_SIDES)
        self.assertEqual(html.count("<div"), html.count("</div>"))

    def test_full_play_uses_shared_turntable(self):
        html = render(RICH, RICH_SIDES)
        self.assertIn('id="turntableBar"', html)
        self.assertIn("async function spinAlbum", html)
        self.assertIn('spinAlbum("a1"', html)
        self.assertIn('title="Play full album on SpinSleeve"', html)
        self.assertIn("Play on Spotify", html)
        self.assertIn("Open in Apple Music", html)
        with open(os.path.join(TEMPLATES_DIR, "explorer.html"), encoding="utf-8") as f:
            explorer = f.read()
        self.assertIn("{% include 'partials/turntable.js' %}", explorer)
        self.assertIn("{% include 'partials/turntable.html' %}", explorer)

    def test_overlay_renders_semantic_tags_from_crate_data(self):
        with open(os.path.join(TEMPLATES_DIR, "explorer.html"), encoding="utf-8") as f:
            explorer = f.read()
        self.assertIn("function gfSemanticTagsHTML", explorer)
        self.assertIn("${gfSemanticTagsHTML(a)}", explorer)
        for field in ("macro_genre", "derived_moods", "descriptive_tags"):
            self.assertIn(field, explorer)

    def test_sparse_page_hides_empty_sections(self):
        sparse = {
            "status": "success", "album_id": "a2", "canonical_album_key": "p::q",
            "album_name": "Rare Album", "artist_name": "Nobody",
            "image_url": None, "release_year": None, "label": None,
            "album_description": None, "personnel": None, "macro_genre": None,
            "descriptive_tags": [], "score_chips": [], "wikipedia_url": None,
            "discogs_url": None, "narrative": None, "reception": [],
            "total_plays": 0, "monthly_plays": None,
        }
        html = render(sparse, {})
        self.assertIn("Rare Album", html)  # page still renders
        self.assertNotIn("The Story", html)
        self.assertNotIn('id="section-reception"', html)
        self.assertNotIn('id="section-plays"', html)  # listening history dropped from page
        self.assertNotIn('id="section-personnel"', html)
        self.assertNotIn("SIDE A", html)

    def test_fallback_description_shows_when_no_narrative(self):
        album = dict(RICH, narrative=None, reception=[], album_description="Old APP-16 blurb")
        html = render(album, RICH_SIDES)
        self.assertIn("Old APP-16 blurb", html)
        self.assertNotIn("The Story", html)


if __name__ == "__main__":
    unittest.main()
