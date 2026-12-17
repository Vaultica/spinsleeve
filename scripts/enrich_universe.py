#!/usr/bin/env python3
"""
SpinSleeve APP-22 Phase 4 — Incremental Universe Enrichment
===========================================================
Tags the universe catalog in place, offline and for $0, reusing the APP-18
classifier taxonomy (src/pipeline_v2/classifier.py):

  1. era backfill        : walked rows get `era` from release_year (deterministic)
  2. macro_genre         : grid family -> APP-18 macro genre (deterministic map;
                           family is the walk provenance, so it outranks genre regex)
  3. derived_moods       : APP-18 MOOD_LEXICON over artist_genres + family + era +
                           album_name + label; empty when no lexicon hits (no
                           fabricated "Chill" defaults — sparse-but-true beats dense-but-wrong)

Incremental by design: rows are keyed by album_id and only missing fields are
filled; existing tags always survive. A later LLM pass can deepen derived_moods
on still-empty rows without touching these.

After enriching, re-ship the embedding matrix (embed text now includes the tags):
  .venv/bin/python3 scripts/build_universe.py --embed-only

Usage:
  .venv/bin/python3 scripts/enrich_universe.py             # enrich + write
  .venv/bin/python3 scripts/enrich_universe.py --dry-run   # report only, no write
  .venv/bin/python3 scripts/enrich_universe.py --self-check
"""
import os
import sys
import json
import argparse
import re
from collections import Counter
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "pipeline_v2")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from classifier import MOOD_LEXICON  # APP-18 lexicon — single source of truth

CATALOG_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data", "universe_catalog.json")

# Grid family -> APP-18 macro genre (MACRO_GENRE_ANCHORS taxonomy). The family is
# the shelf the album was seeded/walked from, so it is the authoritative signal.
FAMILY_MACRO = {
    "canonical jazz": "Jazz",
    "spiritual jazz": "Jazz",
    "bossa nova / latin jazz": "Latin / World",
    "Afrobeat": "Latin / World",
    "ambient": "Ambient",
    "metal": "Metal",
    "post-punk": "Punk / Alternative",
    "shoegaze": "Rock",
    "slowcore / sadcore": "Rock",
    "Krautrock": "Rock",
    "post-rock": "Rock",
    "chamber pop / baroque pop": "Pop",
    "synth-pop / new wave": "Electronic",
    "minimal techno / electronica": "Electronic",
    "dub / reggae": "Reggae / Dub",
    "boom bap hip-hop": "Hip-Hop",
    "soul / funk": "R&B / Soul",
    "folk": "Folk / Country",
    "americana / alt-country": "Folk / Country",
    "singer-songwriter": "Folk / Country",
}


def era_bucket(year: int) -> str:
    if not year or year < 1960:
        return "pre-1970"
    if year >= 2010:
        return "2010s+"
    return f"{(year // 10) * 10}s"


def moods_corpus(a: Dict[str, Any]) -> str:
    # era label doubles as a fact-based Vintage trigger; the lexicon matches short
    # decade tokens (\b70s\b), so add the short form of e.g. "1970s" alongside it
    era = a.get("era") or ""
    short_decade = f"{era[2:4]}s" if re.fullmatch(r"\d{4}s", era) else ""
    return " ".join(filter(None, [
        " ".join(a.get("artist_genres") or []),
        a.get("family") or "",
        era,
        short_decade,
        a.get("album_name") or "",
        a.get("label") or "",
    ])).lower()


def derive_moods(a: Dict[str, Any], max_moods: int = 4) -> List[str]:
    corpus = moods_corpus(a)
    if not corpus.strip():
        return []
    scores: Dict[str, int] = {}
    for mood, patterns in MOOD_LEXICON.items():
        hits = sum(len(re.findall(p, corpus)) for p in patterns)
        if hits:
            scores[mood] = hits
    if not scores:
        return []
    return [m for m, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))][:max_moods]


def enrich(albums: List[Dict[str, Any]]) -> Dict[str, int]:
    changed = {"era": 0, "macro_genre": 0, "derived_moods": 0}
    unmapped_families = set()
    for a in albums:
        if not a.get("era") and a.get("release_year"):
            a["era"] = era_bucket(int(a["release_year"]))
            changed["era"] += 1
        if not a.get("macro_genre"):
            fam = a.get("family", "")
            mg = FAMILY_MACRO.get(fam)
            if mg is None:
                unmapped_families.add(fam)
                mg = "Other / Unclassified"
            a["macro_genre"] = mg
            changed["macro_genre"] += 1
        if not a.get("derived_moods"):
            moods = derive_moods(a)
            if moods:
                a["derived_moods"] = moods
                changed["derived_moods"] += 1
    changed["unmapped_families"] = len(unmapped_families)
    return changed


def fill_rates(albums: List[Dict[str, Any]]) -> Dict[str, str]:
    n = len(albums)
    return {f: f"{sum(1 for a in albums if a.get(f))}/{n}"
            for f in ("era", "macro_genre", "derived_moods")}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--dry-run", action="store_true", help="report what would change, write nothing")
    ap.add_argument("--self-check", action="store_true", help="offline asserts, no network")
    args = ap.parse_args()

    with open(CATALOG_PATH, encoding="utf-8") as f:
        albums = json.load(f)

    if args.self_check:
        assert era_bucket(1955) == "pre-1970" and era_bucket(1965) == "1960s"
        assert era_bucket(1974) == "1970s" and era_bucket(2024) == "2010s+"
        assert all(fam in FAMILY_MACRO for fam in {a.get("family", "") for a in albums}), \
            "catalog has families missing from FAMILY_MACRO"
        assert "Psychedelic" in derive_moods({"artist_genres": ["psychedelic rock", "acid folk"]})
        assert "Vintage" in derive_moods({"era": "1970s", "album_name": "x"})
        assert "Vintage" not in derive_moods({"era": "2010s+", "album_name": "x"})
        assert derive_moods({"album_name": "untitled"}) == []  # no fabricated defaults
        row = {"album_id": "x", "release_year": 1974, "family": "Krautrock", "era": "", "macro_genre": "", "derived_moods": ""}
        before = json.dumps(row, sort_keys=True)
        enrich([row])
        assert row["era"] == "1970s" and row["macro_genre"] == "Rock"
        row2 = dict(row)
        enrich([row2])
        assert json.dumps(row2, sort_keys=True) == json.dumps(row, sort_keys=True), "not idempotent"
        print("self-check OK")
        return

    before = fill_rates(albums)
    changed = enrich(albums)
    after = fill_rates(albums)
    print(f"rows changed: {changed}")
    print(f"fill rates before: {before}")
    print(f"fill rates after:  {after}")
    moods = Counter(m for a in albums for m in (a.get("derived_moods") or []))
    print(f"top moods: {moods.most_common(10)}")

    if args.dry_run:
        print("dry-run: catalog NOT written")
        return
    with open(CATALOG_PATH, "w", encoding="utf-8") as f:
        json.dump(albums, f, ensure_ascii=False)
    print(f"wrote {CATALOG_PATH}")
    print("next: re-ship the matrix -> .venv/bin/python3 scripts/build_universe.py --embed-only")


if __name__ == "__main__":
    main()
