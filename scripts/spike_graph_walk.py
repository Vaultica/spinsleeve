#!/usr/bin/env python3
"""
SpinSleeve APP-22 Universe Build v2 — Phase 3 Spike (graph walk feasibility)
============================================================================
Answers, on ONE family and ~1 hop, whether the overnight graph walk will work
BEFORE running it:

  0. Does /related-artists still work for our credentials? (deprecation risk)
  1. Can we resolve universe artists to Spotify artist ids? (catalog lacks them)
  2. How many NEW albums does one hop yield, after dedupe vs the v1 universe?
  3. How bad is mainstream drift, and does the popularity floor hold it?
  4. Requests + wall time per hop -> extrapolate the full 20-family walk.

Usage (needs SPOTIPY_CLIENT_ID/SECRET):
  .venv/bin/python3 scripts/spike_graph_walk.py --family "slowcore / sadcore"
  .venv/bin/python3 scripts/spike_graph_walk.py --family "post-punk" --probe-only
  .venv/bin/python3 scripts/spike_graph_walk.py --self-check   # offline, no creds
"""
import os
import sys
import json
import time
import argparse
import re
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

OUT_DIR = os.path.join(os.path.dirname(__file__), ".cache_universe", "graph_spike")
YEAR_RE = re.compile(r"^\d{4}")


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def parse_year(release_date: str) -> int:
    m = YEAR_RE.match(str(release_date or ""))
    return int(m.group(0)) if m else 0


def seeds_for_family(catalog: List[Dict[str, Any]], family: str, max_seeds: int) -> List[str]:
    counts: Dict[str, int] = {}
    for a in catalog:
        if a.get("family") == family:
            counts[a["album_artist_name"]] = counts.get(a["album_artist_name"], 0) + 1
    ranked = sorted(counts, key=lambda n: -counts[n])
    return ranked[:max_seeds]


def keep_album(album: Dict[str, Any], era_min: int, era_max: int) -> bool:
    if album.get("album_group", album.get("album_type")) not in (None, "", "album"):
        return False
    y = parse_year(album.get("release_date"))
    return era_min <= y <= era_max


def project(total_seed_artists: int, new_per_seed: float) -> int:
    return int(total_seed_artists * new_per_seed)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--family", default="", help="family name from universe_grid.yaml (required for the live run)")
    ap.add_argument("--max-seeds", type=int, default=12, help="canon artists to walk from")
    ap.add_argument("--max-related", type=int, default=8, help="related artists kept per seed")
    ap.add_argument("--popularity-floor", type=int, default=20, help="min artist popularity (mainstream-drift dial)")
    ap.add_argument("--era-min", type=int, default=1950)
    ap.add_argument("--era-max", type=int, default=2026)
    ap.add_argument("--rate", type=int, default=120, help="polite request budget per minute")
    ap.add_argument("--probe-only", action="store_true", help="gate 0 only: related-artists works?")
    ap.add_argument("--self-check", action="store_true", help="offline asserts, no network")
    args = ap.parse_args()

    with open(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data",
                           "universe_catalog.json"), encoding="utf-8") as f:
        catalog = json.load(f)
    known_ids = {str(a["album_id"]) for a in catalog if a.get("album_id")}

    if not args.family and not args.self_check:
        raise SystemExit("--family is required (e.g. --family \"slowcore / sadcore\")")

    if args.self_check:
        assert norm("Can (Deluxe) — remaster") == "candeluxeremaster"
        assert parse_year("1974-11-01") == 1974 and parse_year("") == 0
        assert keep_album({"album_type": "single", "release_date": "1999"}, 1950, 2026) is False
        assert keep_album({"album_type": "album", "release_date": "1974-11-01"}, 1950, 2026) is True
        seeds = seeds_for_family(catalog, "Krautrock", 5)
        assert seeds and len(seeds) <= 5, seeds
        assert project(150, 8.5) == 1275
        print("self-check OK")
        return

    from eval_vibe_discovery import build_spotify_client
    try:
        sp = build_spotify_client()
    except RuntimeError as e:
        raise SystemExit(f"Spotify credentials not configured: {e}")

    t_start, req_n, throttles = time.monotonic(), 0, 0

    def pace(n_new: int = 1) -> None:
        nonlocal req_n
        req_n += n_new
        time.sleep(60.0 / args.rate * n_new)

    def call(fn, *a, **kw):
        nonlocal throttles
        try:
            return fn(*a, **kw)
        except Exception as e:
            status = getattr(e, "http_status", None)
            if status == 429:
                throttles += 1
                time.sleep(60)
                return fn(*a, **kw)
            raise

    def resolve_artist(name: str) -> Dict[str, Any] | None:
        pace()
        items = (call(sp.search, q=name, type="artist", limit=3).get("artists") or {}).get("items") or []
        exact = [a for a in items if norm(a.get("name")) == norm(name)]
        return (exact or items or [None])[0]

    seeds = seeds_for_family(catalog, args.family, args.max_seeds)
    print(f"Family '{args.family}': {len(seeds)} seed artists (top by catalog count)")
    resolved, unresolved = {}, []
    for name in seeds:
        hit = resolve_artist(name)
        if hit and hit.get("id"):
            resolved[name] = hit
        else:
            unresolved.append(name)
    print(f"  resolved {len(resolved)}/{len(seeds)} artist ids"
          + (f"; unresolved: {unresolved}" if unresolved else ""))

    probe_names = list(resolved)[:3]
    try:
        for name in probe_names:
            pace()
            call(sp.related_artists, resolved[name]["id"])
    except Exception as e:
        status = getattr(e, "http_status", None)
        print(f"\nGATE 0 FAIL: related_artists unavailable (http_status={status}: {e})")
        print("Phase 3 as designed is dead; fall back to Last.fm/ListenBrainz similarity "
              "or label-discography walks. No further spend.")
        report = {"gate0": "fail", "http_status": status, "family": args.family}
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(os.path.join(OUT_DIR, "spike_report.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        sys.exit(2)
    print(f"GATE 0 PASS: related_artists OK on {len(probe_names)} probe artists")
    if args.probe_only:
        return

    seen_artists, new_albums, pop_hist = set(), [], []
    for name, seed in resolved.items():
        pace()
        related = (call(sp.related_artists, seed["id"]).get("artists") or [])
        kept = [r for r in related if (r.get("popularity") or 0) >= args.popularity_floor]
        kept = kept[:args.max_related]
        print(f"  {name}: {len(related)} related, {len(kept)} kept (floor {args.popularity_floor})")
        for r in kept:
            rid = r.get("id")
            if not rid or rid in seen_artists:
                continue
            seen_artists.add(rid)
            pop_hist.append(r.get("popularity") or 0)
            pace()
            page = (call(sp.artist_albums, rid, album_type="album", limit=50).get("items") or [])
            for alb in page:
                if not keep_album(alb, args.era_min, args.era_max):
                    continue
                aid = str(alb.get("id") or "")
                if not aid or aid in known_ids or any(x["album_id"] == aid for x in new_albums):
                    continue
                new_albums.append({
                    "album_id": aid,
                    "album_name": alb.get("name", ""),
                    "album_artist_name": r.get("name", ""),
                    "artist_popularity": r.get("popularity"),
                    "release_year": parse_year(alb.get("release_date")),
                    "total_tracks": alb.get("total_tracks"),
                    "walked_from": name,
                })

    elapsed = time.monotonic() - t_start
    per_seed = len(new_albums) / max(1, len(resolved))
    pops = sorted(pop_hist)
    median_pop = pops[len(pops) // 2] if pops else 0
    high = sum(1 for p in pops if p >= 75)
    universe_artists = {norm(a["album_artist_name"]) for a in catalog}
    novel_artists = len({norm(a["album_artist_name"]) for a in new_albums} - universe_artists)

    gates = {
        "gate1_artist_resolution": ("PASS" if len(resolved) >= 0.9 * len(seeds) else "WEAK",
                                    f"{len(resolved)}/{len(seeds)}"),
        "gate2_novelty": ("PASS" if len(new_albums) and
                          len([a for a in new_albums if a["album_id"] not in known_ids]) /
                          len(new_albums) >= 0.7 else "WEAK", f"{len(new_albums)} new albums"),
        "gate3_drift": ("PASS" if median_pop <= 55 and high <= 0.15 * max(1, len(pops)) else "TUNE FLOOR",
                        f"median popularity {median_pop}, {high}/{len(pops)} >= 75"),
        "gate4_volume": ("PASS" if per_seed >= 8 else "NEEDS DEPTH 2 / MORE SEEDS",
                         f"{per_seed:.1f} new albums/seed -> "
                         f"~{project(150, per_seed)} from 150 canon artists, 1 hop"),
        "gate5_cost": ("PASS" if elapsed / max(1, req_n) * 6000 < 4 * 3600 else "SLOW",
                       f"{req_n} requests, {elapsed:.0f}s -> ~{elapsed / max(1, req_n) * 6000 / 3600:.1f}h "
                       f"for a 6k-request walk; {throttles} throttles"),
    }
    print("\n--- spike gates ---")
    for k, (verdict, detail) in gates.items():
        print(f"{k:26s} {verdict:24s} {detail}")

    sample = sorted(new_albums, key=lambda a: -(a.get("artist_popularity") or 0))[:30]
    print(f"\nSample of {min(30, len(new_albums))} new albums for vibe-coherence eyeballing:")
    for a in sample:
        print(f"  [{a.get('artist_popularity'):3d}] {a['album_artist_name']} - "
              f"{a['album_name']} ({a['release_year'] or '?'})  walked_from={a['walked_from']}")

    os.makedirs(OUT_DIR, exist_ok=True)
    report = {
        "family": args.family, "seeds": seeds, "unresolved_seeds": unresolved,
        "requests": req_n, "elapsed_s": round(elapsed), "throttles": throttles,
        "related_artists_seen": len(seen_artists), "median_popularity": median_pop,
        "new_albums": len(new_albums), "new_per_seed": round(per_seed, 2),
        "novel_artists": novel_artists, "gates": {k: v[0] for k, v in gates.items()},
        "sample": sample, "albums": new_albums,
    }
    with open(os.path.join(OUT_DIR, "spike_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nFull report ({len(new_albums)} albums) -> {os.path.join(OUT_DIR, 'spike_report.json')}")


if __name__ == "__main__":
    main()
