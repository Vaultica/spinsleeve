#!/usr/bin/env python3
"""
SpinSleeve APP-22 Universe Build v2 — full Last.fm walk (Phase 3 replacement)
=============================================================================
For every grid family: top-8 canon artists -> Last.fm getSimilar (10 each) ->
resolve each similar name to a Spotify artist (exact-name match) ->
artist_albums (album_type=album, 1950..2026) -> remaster-collapse ->
merge with the shipped universe, re-embed, ship.

Checkpointed per family (scripts/.cache_universe/walk/<slug>.json): reruns skip
completed families. The MiniLM coherence filter was tried and dropped: title
embeddings carry lexical noise, not genre (see spike notes); drift is handled by
the popularity floor + the LLM rerank at dig time.

Usage:
  .venv/bin/python3 scripts/build_universe_walk.py            # resume/checkpointed
  .venv/bin/python3 scripts/build_universe_walk.py --fresh    # ignore checkpoints
  .venv/bin/python3 scripts/build_universe_walk.py --families "shoegaze,ambient"
"""
import os
import re
import sys
import json
import time
import argparse
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from spike_lastfm_walk import (norm, parse_year, load_env_key,
                               similar_artists, seeds_for_family)

WALK_DIR = os.path.join(os.path.dirname(__file__), ".cache_universe", "walk")
OUT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data"))
NOISE_RE = re.compile(r"\((?:[^()]*(?:remaster|deluxe|expanded|edition|version|anniversary|bonus|"
                      r"mono|stereo|remixed)[^()]*)\)|\[(?:[^\[\]]*(?:remaster|deluxe|expanded|"
                      r"edition|version|anniversary|bonus|mono|stereo|remixed)[^\[\]]*)\]", re.I)


def collapse_name(name: str) -> str:
    """Strip remaster/deluxe/edition decorations for dedupe (keep the base title)."""
    return norm(NOISE_RE.sub("", str(name)))


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--families", default="", help="comma-separated subset (default: all 20)")
    ap.add_argument("--max-seeds", type=int, default=8)
    ap.add_argument("--similar-per-seed", type=int, default=10)
    ap.add_argument("--popularity-floor", type=int, default=20)
    ap.add_argument("--era-min", type=int, default=1950)
    ap.add_argument("--era-max", type=int, default=2026)
    ap.add_argument("--rate", type=int, default=60, help="requests/min across both APIs")
    ap.add_argument("--fresh", action="store_true", help="ignore family checkpoints")
    args = ap.parse_args()

    import yaml
    with open(os.path.join(os.path.dirname(__file__), "universe_grid.yaml"), encoding="utf-8") as f:
        grid = yaml.safe_load(f)
    families = grid["families"]
    if args.families:
        wanted = {f.strip().lower() for f in args.families.split(",")}
        families = [f for f in families if f["name"].lower() in wanted]
        if not families:
            raise SystemExit(f"no families matched: {args.families}")

    with open(os.path.join(OUT_DIR, "universe_catalog.json"), encoding="utf-8") as f:
        existing = json.load(f)
    known_ids = {str(a["album_id"]) for a in existing if a.get("album_id")}
    os.makedirs(WALK_DIR, exist_ok=True)

    from eval_vibe_discovery import build_spotify_client
    sp = build_spotify_client()
    key = load_env_key()
    t_start, req_n = time.monotonic(), 0

    def pace(n: int = 1) -> None:
        nonlocal req_n
        req_n += n
        time.sleep(60.0 / args.rate * n)

    for fam in families:
        name = fam["name"]
        ckpt = os.path.join(WALK_DIR, slug(name) + ".json")
        if os.path.exists(ckpt) and not args.fresh:
            print(f"[{name}] checkpoint exists, skipping (--fresh to redo)")
            continue
        t_fam = time.monotonic()
        seeds = seeds_for_family(existing, name, args.max_seeds)
        if not seeds:
            print(f"[{name}] no canon seeds, skipping")
            continue
        seen, albums = set(), []
        for seed in seeds:
            pace()
            for sim in similar_artists(key, seed, args.similar_per_seed):
                sname = sim.get("name", "")
                if not sname or norm(sname) in seen:
                    continue
                seen.add(norm(sname))
                pace()
                try:
                    items = (sp.search(q=sname, type="artist", limit=3)
                             .get("artists") or {}).get("items") or []
                except Exception as e:
                    print(f"    search failed for {sname}: {type(e).__name__}")
                    time.sleep(5)
                    continue
                hit = ([a for a in items if norm(a.get("name")) == norm(sname)]
                       or items or [None])[0]
                if not hit or not hit.get("id") or (hit.get("popularity") or 0) < args.popularity_floor:
                    continue
                pace()
                try:
                    page = (sp.artist_albums(hit["id"], album_type="album", limit=50)
                            .get("items") or [])
                except Exception as e:
                    print(f"    albums failed for {sname}: {type(e).__name__}")
                    time.sleep(5)
                    continue
                kept: Dict[str, Dict[str, Any]] = {}
                for alb in page:
                    y = parse_year(alb.get("release_date"))
                    if not (args.era_min <= y <= args.era_max):
                        continue
                    ck = (norm(hit.get("name", "")), collapse_name(alb.get("name", "")))
                    prev = kept.get(ck[1])
                    if prev and y >= prev["release_year"]:
                        continue  # keep the earliest issue of a remaster family
                    kept[ck[1]] = {
                        "album_id": str(alb.get("id") or ""),
                        "album_name": alb.get("name", ""),
                        "album_artist_name": hit.get("name", ""),
                        "artist_popularity": hit.get("popularity"),
                        "release_year": y, "family": name, "walked_from": seed,
                    }
                for a in kept.values():
                    if a["album_id"] and a["album_id"] not in known_ids \
                            and not any(x["album_id"] == a["album_id"] for x in albums):
                        albums.append(a)
        json.dump({"family": name, "seeds": seeds, "albums": albums}, open(ckpt, "w", encoding="utf-8"),
                  ensure_ascii=False)
        print(f"[{name}] {len(seeds)} seeds -> {len(seen)} similar -> "
              f"{len(albums)} new albums ({time.monotonic() - t_fam:.0f}s)")

    # merge all checkpoints + existing, enrich new rows, ship
    walked = []
    for fn in sorted(os.listdir(WALK_DIR)):
        if fn.endswith(".json"):
            walked.extend(json.load(open(os.path.join(WALK_DIR, fn), encoding="utf-8"))["albums"])
    known_keys = {a["key"] for a in existing}
    walked = [a for a in walked
              if f"{a['album_artist_name'].strip().lower()}::{a['album_name'].strip().lower()}" not in known_keys]
    print(f"{len(walked)} walked albums survive remaster-collapse + canon dedupe")

    import build_universe as bu
    if walked:
        import eval_vibe_discovery as harness
        harness.MAX_RESOLVED = len(walked)
        sp2 = sp
        ids = [a["album_id"] for a in walked]
        by_id = {a["album_id"]: a for a in walked}
        artist_ids = {}
        for i in range(0, len(ids), 20):
            pace()
            for alb in sp2.albums(ids[i:i + 20])["albums"]:
                a = by_id.get(alb.get("id"))
                if not a:
                    continue
                a["album_type"] = alb.get("album_type", "")
                a["release_date"] = alb.get("release_date", "")
                ar = (alb.get("artists") or [{}])[0].get("id") or ""
                a["artist_id"] = ar
                if ar:
                    artist_ids[ar] = a
        for i in range(0, len(artist_ids), 50):
            pace()
            for ar in sp2.artists(list(artist_ids)[i:i + 50])["artists"]:
                a = artist_ids.get(ar.get("id"))
                if a:
                    a["artist_genres"] = ar.get("genres") or []
        for a in walked:
            a.setdefault("album_type", "")
            a.setdefault("release_date", "")
            a.setdefault("artist_id", "")
            a.setdefault("artist_genres", [])
            a["source"] = "lastfm_walk_v1"
            a["label"] = ""
            a["key"] = f"{a['album_artist_name'].strip().lower()}::{a['album_name'].strip().lower()}"
        albums = [dict(a, key=a["key"]) for a in existing] + walked
    else:
        albums = existing

    merged = []
    seen_keys = set()
    for a in albums:
        if a["key"] in seen_keys:
            continue
        seen_keys.add(a["key"])
        merged.append(a)
    counts = bu.embed_and_ship(merged)
    print(f"Shipped {counts['albums']} albums, matrix {counts['matrix']} -> {OUT_DIR}")
    print(f"{req_n} requests, {time.monotonic() - t_start:.0f}s total")


if __name__ == "__main__":
    main()
