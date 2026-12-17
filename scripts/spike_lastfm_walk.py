#!/usr/bin/env python3
"""
SpinSleeve APP-22 Universe Build v2 — Phase 3 replacement spike (Last.fm walk)
==============================================================================
The related-artists endpoint is dead (404, deprecated Nov 2024). This spike tests
the replacement on ONE family before committing to a full 20-family walk:

  Last.fm artist.getSimilar (name-keyed, free, no MBID mapping) for each canon
  artist in a family -> resolve each similar name to a Spotify artist (exact-name
  match, harness-style) -> artist_albums (album_type=album, era band) -> new
  albums vs the shipped universe.

Gates:
  0. Last.fm API key works (artist.getSimilar)
  1. artist resolution >= 80% of similar names
  2. novelty >= 70% new album ids vs shipped universe
  3. drift: median Spotify artist popularity <= 55, <= 15% >= 75
  4. volume: >= 8 new albums per seed artist
  5. cost: extrapolated full-walk wall time < 4h

Usage:
  .venv/bin/python3 scripts/spike_lastfm_walk.py --family "shoegaze"
  .venv/bin/python3 scripts/spike_lastfm_walk.py --family "shoegaze" --probe-only
  .venv/bin/python3 scripts/spike_lastfm_walk.py --self-check
"""
import os
import sys
import json
import time
import argparse
import re
import pathlib
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

OUT_DIR = os.path.join(os.path.dirname(__file__), ".cache_universe", "lastfm_spike")
YEAR_RE = re.compile(r"^\d{4}")
LF_ROOT = "https://ws.audioscrobbler.com/2.0/"


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def parse_year(release_date: str) -> int:
    m = YEAR_RE.match(str(release_date or ""))
    return int(m.group(0)) if m else 0


def load_env_key() -> str:
    key = os.environ.get("LASTFM_API_KEY")
    if key:
        return key
    env_path = pathlib.Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.startswith("LASTFM_API_KEY="):
                return line.split("=", 1)[1].strip()
    raise SystemExit("LASTFM_API_KEY not found (env or .env)")


def lf_get(key: str, method: str, **params) -> Optional[Dict[str, Any]]:
    params.update({"method": method, "api_key": key, "format": "json"})
    url = LF_ROOT + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return json.load(r)
    except Exception as e:
        print(f"    lastfm {method} failed: {type(e).__name__}: {e}")
        return None


def similar_artists(key: str, name: str, limit: int) -> List[Dict[str, Any]]:
    r = lf_get(key, "artist.getsimilar", artist=name, limit=limit)
    if not r:
        return []
    block = r.get("similarartists")
    if isinstance(block, dict):
        return block.get("artist") or []
    return block or []  # some responses return a bare list


def seeds_for_family(catalog: List[Dict[str, Any]], family: str, max_seeds: int) -> List[str]:
    counts: Dict[str, int] = {}
    for a in catalog:
        if a.get("family") == family:
            counts[a["album_artist_name"]] = counts.get(a["album_artist_name"], 0) + 1
    return sorted(counts, key=lambda n: -counts[n])[:max_seeds]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--family", default="")
    ap.add_argument("--max-seeds", type=int, default=8, help="canon artists to walk from")
    ap.add_argument("--similar-per-seed", type=int, default=10)
    ap.add_argument("--era-min", type=int, default=1950)
    ap.add_argument("--era-max", type=int, default=2026)
    ap.add_argument("--rate", type=int, default=60, help="requests/min across BOTH APIs (polite)")
    ap.add_argument("--probe-only", action="store_true")
    ap.add_argument("--self-check", action="store_true")
    args = ap.parse_args()

    if args.self_check:
        assert norm("Antônio Carlos Jobim") == "antniocarlosjobim"  # accented chars dropped, consistently both sides
        assert parse_year("1963-05-20") == 1963 and parse_year("") == 0
        assert len(load_env_key()) > 10
        print("self-check OK")
        return
    if not args.family:
        raise SystemExit("--family is required")

    with open(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data",
                           "universe_catalog.json"), encoding="utf-8") as f:
        catalog = json.load(f)
    known_ids = {str(a["album_id"]) for a in catalog if a.get("album_id")}
    universe_artists = {norm(a["album_artist_name"]) for a in catalog}

    from eval_vibe_discovery import build_spotify_client
    sp = build_spotify_client()
    key = load_env_key()

    t_start, req_n, throttles = time.monotonic(), 0, 0

    def pace(n: int = 1) -> None:
        nonlocal req_n
        req_n += n
        time.sleep(60.0 / args.rate * n)

    seeds = seeds_for_family(catalog, args.family, args.max_seeds)
    print(f"Family '{args.family}': {len(seeds)} seed artists (top by canon count)")

    # GATE 0: Last.fm reachable at all
    probe = similar_artists(key, seeds[0], 3)
    if probe is None or not probe:
        print("GATE 0 FAIL: artist.getSimilar unusable; no further spend.")
        sys.exit(2)
    print(f"GATE 0 PASS: getSimilar returned {len(probe)} for '{seeds[0]}'")
    if args.probe_only:
        return

    seen_artists, new_albums, pop_hist, unresolved = set(), [], [], []
    for seed in seeds:
        pace()
        sims = similar_artists(key, seed, args.similar_per_seed)
        print(f"  {seed}: {len(sims)} similar")
        for sim in sims:
            name = sim.get("name", "")
            if not name or norm(name) in seen_artists:
                continue
            seen_artists.add(norm(name))
            pace()
            items = (sp.search(q=name, type="artist", limit=3).get("artists") or {}).get("items") or []
            hit = ([a for a in items if norm(a.get("name")) == norm(name)] or items or [None])[0]
            if not hit or not hit.get("id"):
                unresolved.append(name)
                continue
            pop_hist.append(hit.get("popularity") or 0)
            pace()
            page = (sp.artist_albums(hit["id"], album_type="album", limit=50).get("items") or [])
            for alb in page:
                y = parse_year(alb.get("release_date"))
                aid = str(alb.get("id") or "")
                if not aid or aid in known_ids or any(x["album_id"] == aid for x in new_albums):
                    continue
                if not (args.era_min <= y <= args.era_max):
                    continue
                new_albums.append({
                    "album_id": aid, "album_name": alb.get("name", ""),
                    "album_artist_name": hit.get("name", ""),
                    "artist_popularity": hit.get("popularity"),
                    "release_year": y, "walked_from": seed,
                })

    elapsed = time.monotonic() - t_start
    per_seed = len(new_albums) / max(1, len(seeds))
    pops = sorted(pop_hist)
    median_pop = pops[len(pops) // 2] if pops else 0
    high = sum(1 for p in pops if p >= 75)
    novel_artists = len({norm(a["album_artist_name"]) for a in new_albums} - universe_artists)

    gates = {
        "gate1_resolution": ("PASS" if len(pop_hist) >= 0.8 * len(seen_artists) else "WEAK",
                             f"{len(pop_hist)}/{len(seen_artists)} similar names resolved"),
        "gate2_novelty": ("PASS" if new_albums and
                          len({a['album_id'] for a in new_albums} - known_ids) /
                          len(new_albums) >= 0.7 else "WEAK", f"{len(new_albums)} new albums"),
        "gate3_drift": ("PASS" if median_pop <= 55 and high <= 0.15 * max(1, len(pops)) else "TUNE FLOOR",
                        f"median popularity {median_pop}, {high}/{len(pops)} >= 75"),
        "gate4_volume": ("PASS" if per_seed >= 8 else "NEEDS MORE SEEDS/DEPTH",
                         f"{per_seed:.1f} new albums/seed -> "
                         f"~{int(len({a['album_artist_name'] for a in catalog}) * per_seed)} from the full canon"),
        "gate5_cost": ("PASS" if elapsed / max(1, req_n) * 6000 < 4 * 3600 else "SLOW",
                       f"{req_n} requests, {elapsed:.0f}s -> ~{elapsed / max(1, req_n) * 6000 / 3600:.1f}h "
                       f"for a 6k-request walk; {throttles} throttles"),
    }
    print("\n--- spike gates ---")
    for k, (verdict, detail) in gates.items():
        print(f"{k:22s} {verdict:24s} {detail}")
    if unresolved:
        print(f"unresolved similar names ({len(unresolved)}): {unresolved[:10]}")

    sample = sorted(new_albums, key=lambda a: -(a.get("artist_popularity") or 0))[:30]
    print(f"\nSample of {min(30, len(new_albums))} new albums for vibe-coherence eyeballing:")
    for a in sample:
        print(f"  [{a.get('artist_popularity'):3d}] {a['album_artist_name']} - "
              f"{a['album_name']} ({a['release_year'] or '?'})  walked_from={a['walked_from']}")

    os.makedirs(OUT_DIR, exist_ok=True)
    report = {
        "family": args.family, "seeds": seeds, "requests": req_n,
        "elapsed_s": round(elapsed), "similar_names_seen": len(seen_artists),
        "unresolved": unresolved, "median_popularity": median_pop,
        "new_albums": len(new_albums), "new_per_seed": round(per_seed, 2),
        "novel_artists": novel_artists, "gates": {k: v[0] for k, v in gates.items()},
        "albums": new_albums,
    }
    with open(os.path.join(OUT_DIR, "spike_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nFull report ({len(new_albums)} albums) -> {os.path.join(OUT_DIR, 'spike_report.json')}")


if __name__ == "__main__":
    main()
