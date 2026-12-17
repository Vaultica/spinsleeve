#!/usr/bin/env python3
"""
SpinSleeve APP-22 Universe Builder
==================================
Builds the out-of-crate candidate corpus ("the universe") as static assets:

  1. Seed    : LLM recalls canonical albums per grid cell (families x eras)
  2. Ground  : resolve every seed to a real Spotify album once, offline
               (reuses the APP-19B harness grounding: strict artist equality,
               difflib >= threshold, year +/-2)
  3. Embed   : all-MiniLM-L6-v2 embeddings over album text
  4. Ship    : src/report_v2/data/universe_catalog.json + universe_embeddings.npy
               (row i of the matrix IS entry i of the JSON)

Offline by design: no timeouts, no user data, rerun quarterly or when a shelf
is added to scripts/universe_grid.yaml.

Usage:
  # 3-family spike (first run, measures grounding yield):
  .venv/bin/python3 scripts/build_universe.py --families "canonical jazz,post-punk,dub / reggae"

  # Full grid:
  .venv/bin/python3 scripts/build_universe.py

  # Skip LLM cost: re-ground a cached seed file from a previous run:
  .venv/bin/python3 scripts/build_universe.py --seeds scripts/.cache_universe/seeds.json

  # Embedding stage only (matrix rebuild after catalog fix):
  .venv/bin/python3 scripts/build_universe.py --embed-only
"""
import os
import sys
import json
import time
import argparse
from typing import Any, Dict, List, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

GRID_PATH = os.path.join(os.path.dirname(__file__), "universe_grid.yaml")
SEEDS_CACHE = os.path.join(os.path.dirname(__file__), ".cache_universe", "seeds.json")
OUT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data"))
REPORT_PATH = os.path.join(os.path.dirname(__file__), ".cache_universe", "yield_report.json")

ERA_DESCRIPTIONS = {
    "pre-1970": "released before 1970",
    "1960s": "released in the 1960s",
    "1970s": "released in the 1970s",
    "1980s": "released in the 1980s",
    "1990s": "released in the 1990s",
    "2000s": "released in the 2000s",
    "2010s+": "released in the 2010s or later",
}


def load_grid() -> Dict[str, Any]:
    import yaml
    with open(GRID_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _recall(provider: str, system_prompt: str, user_prompt: str, timeout: float) -> Dict[str, Any]:
    """One LLM call via the app's adapters; the discovery recall budget, offline.
    Uses the 'rerank' kind for its larger max_tokens (compiler caps at 150/300)."""
    from services.vibe_llm import _PROVIDER_CALLERS
    old = os.environ.get("VIBE_LLM_TIMEOUT")
    os.environ["VIBE_LLM_TIMEOUT"] = str(timeout)
    try:
        return _PROVIDER_CALLERS[provider]("rerank", system_prompt, user_prompt)
    finally:
        if old is None:
            os.environ.pop("VIBE_LLM_TIMEOUT", None)
        else:
            os.environ["VIBE_LLM_TIMEOUT"] = old


def seed_cell(provider: str, family: str, era: str, n: int, prompt_tpl: str,
              timeout: float = 30.0, exclude: List[str] = None) -> List[Dict[str, Any]]:
    """One grid cell -> raw LLM album suggestions (ungrounded).
    With `exclude`, asks for deeper cuts beyond the canon artists already held."""
    system_prompt = (
        "You are a music knowledge database. Respond in STRICT JSON only, "
        "no markdown, no extra text."
    )
    user_prompt = prompt_tpl.format(n=n, family=family, era_label=era,
                                    era_desc=ERA_DESCRIPTIONS.get(era, era))
    if exclude:
        user_prompt += ("\n\nAlready in the collection for this style (do NOT repeat any of "
                        "these artists; suggest deeper cuts and lesser-known classics instead): "
                        + ", ".join(sorted(exclude)))
    try:
        data = _recall(provider, system_prompt, user_prompt, timeout)
    except Exception as e:
        print(f"    seed failed: {type(e).__name__}: {e}")
        return []
    albums = data.get("albums") if isinstance(data, dict) else None
    out = []
    for item in albums or []:
        if not isinstance(item, dict):
            continue
        artist = str(item.get("artist") or "").strip()
        album = str(item.get("album") or "").strip()
        if artist and album:
            year = item.get("year")
            try:
                year = int(str(year).strip()[:4])
            except (ValueError, TypeError):
                year = None
            out.append({"artist": artist, "album": album,
                        "year": year if year and 1900 <= year <= 2100 else None,
                        "family": family, "era": era})
    return out


def ground_seeds(seeds: List[Dict[str, Any]], sp) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Ground every seed against Spotify once. Reuses the harness resolver."""
    import eval_vibe_discovery as harness
    # the harness caps at the live app's MAX_RESOLVED (12); a batch build must not
    harness.MAX_RESOLVED = len(seeds)
    suggestions = [{"artist": s["artist"], "album": s["album"], "year": s["year"],
                    "reason": ""}  # harness resolver expects the discovery field set
                   for s in seeds]
    resolved, discarded = harness.resolve_suggestions(
        suggestions, sp, owned_pairs=set(), owned_keys=set(), include_owned=True)
    # attach grid provenance: fuzzy-match each grounded album back to its seed
    # (Spotify names differ from seed names, so exact keys rarely match)
    import difflib
    seed_keys = [((s["artist"] + " " + s["album"]).strip().lower(), s["family"], s["era"])
                 for s in seeds]
    out = []
    for r in resolved:
        want = (str(r.get("album_artist_name") or r.get("artist_name") or "") + " " +
                str(r.get("album_name") or "")).strip().lower()
        best = max(seed_keys, key=lambda k: difflib.SequenceMatcher(None, want, k[0]).ratio())
        r["family"], r["era"] = best[1], best[2]
        out.append(r)
    return out, discarded


def dedupe(albums: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen, out = set(), []
    for a in albums:
        key = (str(a.get("album_artist_name", "")).strip().lower(),
               str(a.get("album_name", "")).strip().lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out


def embed_and_ship(albums: List[Dict[str, Any]]) -> Dict[str, int]:
    """Embed album text with MiniLM and write the paired data assets."""
    from sentence_transformers import SentenceTransformer
    import numpy as np
    model = SentenceTransformer("all-MiniLM-L6-v2")
    texts = [
        " ; ".join(filter(None, [
            a.get("album_artist_name") or a.get("artist_name"), a.get("album_name"),
            f"({a.get('release_year') or ''})" if a.get("release_year") else "",
            a.get("family"), a.get("era"),
            ", ".join(a.get("artist_genres") or []),  # scene anchors for vibe adjectives
            a.get("macro_genre") or "",  # APP-18 tags (Phase 4) — mood/genre vocabulary for vibe matching
            a.get("derived_moods") if isinstance(a.get("derived_moods"), str)
            else ", ".join(a.get("derived_moods") or []),
        ]))
        for a in albums
    ]
    matrix = model.encode(texts, batch_size=64, show_progress_bar=True,
                          normalize_embeddings=True).astype("float32")
    catalog = [{
        "key": f"{str(a.get('album_artist_name') or a.get('artist_name') or '').strip().lower()}::{str(a.get('album_name', '')).strip().lower()}",
        "album_id": a.get("album_id", ""),
        "album_name": a.get("album_name", ""),
        "album_artist_name": a.get("album_artist_name") or a.get("artist_name", ""),
        "album_image_url": a.get("album_image_url", ""),
        "album_url": a.get("album_url", ""),
        "release_year": a.get("release_year"),
        "release_date": a.get("release_date", ""),
        "label": a.get("label", ""),
        "album_type": a.get("album_type", ""),
        "artist_id": a.get("artist_id", ""),
        "artist_genres": a.get("artist_genres", []),
        "source": a.get("source", "seed_v1"),
        "family": a.get("family", ""),
        "era": a.get("era", ""),
        # APP-18 tags filled by a later enrich pass; empty until then:
        "macro_genre": a.get("macro_genre", ""),
        "derived_moods": a.get("derived_moods", ""),
    } for a in albums]
    os.makedirs(OUT_DIR, exist_ok=True)
    np.save(os.path.join(OUT_DIR, "universe_embeddings.npy"), matrix)
    with open(os.path.join(OUT_DIR, "universe_catalog.json"), "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False)
    return {"albums": len(catalog), "matrix": list(matrix.shape)}


def dedupe_seeds(seeds: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """Drop exact (artist, album) duplicates across cells BEFORE grounding:
    each duplicate is a paid Spotify search that can only return 'duplicate'."""
    seen, out = set(), []
    for s in seeds:
        key = (s["artist"].strip().lower(), s["album"].strip().lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out, len(seeds) - len(out)


def enrich(albums: List[Dict[str, Any]], sp) -> List[Dict[str, Any]]:
    """Rehydrate album metadata the search hit lacks: album_type, release_date,
    artist_id, artist_genres. Batched (20 albums / 50 artists per call)."""
    by_id = {a["album_id"]: a for a in albums if a.get("album_id")}
    ids = list(by_id)
    artist_ids = {}
    for i in range(0, len(ids), 20):
        for alb in sp.albums(ids[i:i + 20])["albums"]:
            a = by_id.get(alb.get("id"))
            if not a:
                continue
            a["album_type"] = alb.get("album_type", "")
            a["release_date"] = alb.get("release_date", "")
            ar = (alb.get("artists") or [{}])[0].get("id")
            a["artist_id"] = ar or ""
            if ar:
                artist_ids[ar] = a
    for i in range(0, len(artist_ids), 50):
        chunk = list(artist_ids)[i:i + 50]
        for ar in sp.artists(chunk)["artists"]:
            a = artist_ids.get(ar.get("id"))
            if a:
                a["artist_genres"] = ar.get("genres") or []
    for a in albums:
        a.setdefault("album_type", "")
        a.setdefault("release_date", "")
        a.setdefault("artist_id", "")
        a.setdefault("artist_genres", [])
        a["source"] = "seed_v2"
    return albums


def yield_report(albums, seeds, discarded=None) -> Dict[str, Any]:
    """Per-cell grounding yield: the completeness evidence for the grid."""
    from collections import defaultdict
    suggested = defaultdict(int)
    for s in seeds:
        suggested[(s["family"], s["era"])] += 1
    grounded = defaultdict(int)
    for a in albums:
        grounded[(a.get("family", ""), a.get("era", ""))] += 1
    cells = []
    for (family, era), n_sugg in sorted(suggested.items()):
        n_g = grounded.get((family, era), 0)
        cells.append({"family": family, "era": era, "suggested": n_sugg,
                      "grounded": n_g, "yield": round(n_g / n_sugg, 2) if n_sugg else 0.0})
    report = {"cells": cells,
              "low_yield_cells": [c for c in cells if c["yield"] < 0.40]}
    if discarded:
        from collections import Counter
        report["discarded_status"] = dict(Counter(d.get("status", "?") for d in discarded))
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--families", default="", help="comma-separated family names (spike mode)")
    ap.add_argument("--provider", default="gemini", choices=["mistral", "gemini"])
    ap.add_argument("--seeds", default="", help="reuse a cached seeds JSON (skip LLM cost)")
    ap.add_argument("--embed-only", action="store_true", help="re-embed existing catalog")
    ap.add_argument("--deepen", default="", metavar="FAMILIES",
                    help="re-seed these families with exclusion lists of existing canon "
                         "artists, ground, and merge into the shipped universe")
    args = ap.parse_args()

    if args.embed_only:
        with open(os.path.join(OUT_DIR, "universe_catalog.json"), encoding="utf-8") as f:
            albums = json.load(f)
        print(json.dumps(embed_and_ship([dict(a) for a in albums]), indent=2))
        return

    grid = load_grid()
    families = grid["families"]
    catalog_path = os.path.join(OUT_DIR, "universe_catalog.json")
    with open(catalog_path, encoding="utf-8") as f:
        existing = json.load(f)
    if args.deepen:
        wanted = {f.strip().lower() for f in args.deepen.split(",")}
        families = [f for f in families if f["name"].lower() in wanted]
        if not families:
            raise SystemExit(f"no families matched: {args.deepen}")
        seeds = []
        for fam in families:
            held = sorted({a["album_artist_name"] for a in existing if a["family"] == fam["name"]})
            for era in fam["eras"]:
                for i in range(int(grid.get("samples_per_cell", 2))):
                    print(f"Deepening [{fam['name']} / {era}] sample {i + 1} "
                          f"({len(held)} artists excluded)...")
                    seeds.extend(seed_cell(args.provider, fam["name"], era,
                                           int(grid.get("albums_per_sample", 30)),
                                           grid["seed_prompt_template"], exclude=held))
                    time.sleep(1.0)
        print(f"Deepen-seeded {len(seeds)} suggestions")
    elif args.seeds:
        with open(args.seeds, encoding="utf-8") as f:
            seeds = json.load(f)
        print(f"Loaded {len(seeds)} cached seeds")
    else:
        if args.families:
            wanted = {f.strip().lower() for f in args.families.split(",")}
            families = [f for f in families if f["name"].lower() in wanted]
            if not families:
                raise SystemExit(f"no families matched: {args.families}")
        seeds = []
        for fam in families:
            for era in fam["eras"]:
                for i in range(int(grid.get("samples_per_cell", 2))):
                    print(f"Seeding [{fam['name']} / {era}] sample {i + 1}...")
                    seeds.extend(seed_cell(args.provider, fam["name"], era,
                                           int(grid.get("albums_per_sample", 30)),
                                           grid["seed_prompt_template"]))
                    time.sleep(1.0)  # polite pacing on the LLM API
        os.makedirs(os.path.dirname(SEEDS_CACHE), exist_ok=True)
        with open(SEEDS_CACHE, "w", encoding="utf-8") as f:
            json.dump(seeds, f, ensure_ascii=False)
        print(f"Seeded {len(seeds)} suggestions -> {SEEDS_CACHE}")

    print("Grounding against Spotify...")
    import eval_vibe_discovery as harness
    sp = harness.build_spotify_client()
    if not sp:
        raise SystemExit("Spotify credentials not configured (SPOTIPY_CLIENT_ID/SECRET)")
    seeds, dupes = dedupe_seeds(seeds)
    print(f"Dropped {dupes} duplicate seeds ({len(seeds)} unique) before grounding")
    albums, discarded = ground_seeds(seeds, sp)
    from collections import Counter
    status_counts = dict(Counter(d.get("status", "?") for d in discarded))
    print(f"Grounded {len(albums)} suggestions; discarded {len(discarded)}: {status_counts}")
    albums = dedupe(albums)
    print(f"{len(albums)} unique albums after name dedupe; enriching...")
    albums = enrich(albums, sp)
    if args.deepen:
        known = {a["key"] for a in existing}
        albums = [a for a in albums
                  if f"{str(a.get('album_artist_name') or a.get('artist_name') or '').strip().lower()}::{str(a.get('album_name', '')).strip().lower()}" not in known]
        print(f"{len(albums)} albums are new vs the shipped universe")
        albums = albums + existing

    report = yield_report(albums, seeds, discarded)
    report["totals"] = {"resolved": len(albums), "discarded": len(discarded),
                        "discarded_status": status_counts, "duplicate_seeds": dupes,
                        "unique_albums": len(albums)}
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    low = report["low_yield_cells"]
    print(f"Yield report -> {REPORT_PATH} ({len(low)} low-yield cells: "
          f"{', '.join(c['family'] + '/' + c['era'] for c in low) or 'none'})")

    counts = embed_and_ship(albums)
    print(f"Shipped {counts['albums']} albums, matrix {counts['matrix']} -> {OUT_DIR}")


if __name__ == "__main__":
    main()
