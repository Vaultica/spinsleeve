#!/usr/bin/env python3
"""
SpinSleeve APP-22 Universe Inspector
====================================
Offline report over the shipped universe asset (no network, no LLM):
variety (families x eras), duplication (artist/album variants), and quality
(missing fields, fill rates, year spread, label coverage).

Usage:
  .venv/bin/python3 scripts/universe_report.py               # full report
  .venv/bin/python3 scripts/universe_report.py --family shoegaze
  .venv/bin/python3 scripts/universe_report.py --self-check  # offline asserts
"""
import os
import sys
import json
import argparse
import random
import difflib
from collections import Counter, defaultdict
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

CATALOG_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data", "universe_catalog.json")


def load_catalog() -> List[Dict[str, Any]]:
    with open(CATALOG_PATH, encoding="utf-8") as f:
        return json.load(f)


def duplicate_variants(albums: List[Dict[str, Any]], threshold: float = 0.88) -> List[Dict[str, str]]:
    """Same artist with two near-identical album names (remasters/deluxe/editions)."""
    by_artist: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in albums:
        by_artist[a["album_artist_name"].strip().lower()].append(a)
    out = []
    for artist, rows in by_artist.items():
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                r = difflib.SequenceMatcher(None, rows[i]["album_name"].lower(),
                                            rows[j]["album_name"].lower()).ratio()
                if r >= threshold and rows[i]["album_name"].lower() != rows[j]["album_name"].lower():
                    out.append({"artist": artist, "a": rows[i]["album_name"],
                                "b": rows[j]["album_name"], "ratio": round(r, 2)})
    return out


def report(albums: List[Dict[str, Any]], family: str = "") -> str:
    if family:
        albums = [a for a in albums if a.get("family") == family]
        if not albums:
            return f"no albums for family {family!r}"
    lines = [f"== Universe report: {len(albums)} albums" + (f" (family: {family})" if family else "")]

    artists = Counter(a["album_artist_name"] for a in albums)
    lines.append(f"distinct artists: {len(artists)} "
                 f"(median albums/artist: {sorted(artists.values())[len(artists) // 2]}, "
                 f"max: {artists.most_common(1)[0][1]})")
    lines.append(f"years: {min(a['release_year'] for a in albums if a.get('release_year'))}-"
                 f"{max(a['release_year'] for a in albums if a.get('release_year'))}")

    lines.append("\n-- per family (albums, eras covered, top 3 artists)")
    fam: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in albums:
        fam[a.get("family", "?")].append(a)
    for f, rows in sorted(fam.items(), key=lambda kv: -len(kv[1])):
        eras = Counter(r["era"] for r in rows)
        top = ", ".join(f"{n}x {name}" for name, n in Counter(r["album_artist_name"] for r in rows).most_common(3))
        lines.append(f"  {len(rows):4d}  {f:28s} eras: {dict(sorted(eras.items()))}")
        lines.append(f"       top: {top}")

    lines.append("\n-- albums per artist (top 10 — canon backbone vs walk-tail shape)")
    for name, n in artists.most_common(10):
        lines.append(f"  {n:3d}  {name}")

    lines.append("\n-- decades")
    dec = Counter(f"{(a['release_year'] // 10) * 10}s" for a in albums if a.get("release_year"))
    lines.append("  " + ", ".join(f"{d}: {n}" for d, n in sorted(dec.items())))

    lines.append("\n-- quality / fill rates")
    n = len(albums)
    for field in ("release_year", "label", "macro_genre", "derived_moods", "album_image_url", "album_url"):
        filled = sum(1 for a in albums if a.get(field) not in (None, ""))
        lines.append(f"  {field:16s}: {filled}/{n} ({100 * filled // max(1, n)}%)")

    exact = [k for k, c in Counter((a["album_artist_name"].lower(), a["album_name"].lower())
                                   for a in albums).items() if c > 1]
    lines.append(f"  exact (artist,album) duplicates: {len(exact)}")
    variants = duplicate_variants(albums)
    lines.append(f"  near-duplicate album-name variants (same artist): {len(variants)}")
    for v in variants[:10]:
        lines.append(f"    [{v['ratio']}] {v['artist']}: '{v['a']}' vs '{v['b']}'")

    lines.append("\n-- sample (2 random albums per family, seeded)")
    rng = random.Random(22)
    for f, rows in sorted(fam.items()):
        for a in rng.sample(rows, min(2, len(rows))):
            lines.append(f"  [{f}] {a['album_artist_name']} - {a['album_name']} ({a.get('release_year') or '?'})")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--family", default="", help="restrict report to one family")
    ap.add_argument("--self-check", action="store_true")
    args = ap.parse_args()

    albums = load_catalog()
    if args.self_check:
        assert len(albums) > 0
        assert duplicate_variants([{"album_artist_name": "a tribe called quest", "album_name": "the low end theory"},
                                   {"album_artist_name": "a tribe called quest", "album_name": "the low end theor"}])
        assert report(albums, "Krautrock") and "Krautrock" in report(albums, "Krautrock")
        print("self-check OK")
        return
    print(report(albums, args.family))


if __name__ == "__main__":
    main()
