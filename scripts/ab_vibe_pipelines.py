#!/usr/bin/env python3
"""
SpinSleeve APP-22 — Production vs Unified A/B harness
=====================================================
Measures the old dig pipeline (exact spinsleeve.cc production code, sampled N
times to account for its generative recall) against the new unified pipeline
(deterministic universe retrieval) on the golden query panel.

  emit   : run both, write a BLIND grading sheet (sources hidden in a key file)
  score  : after you fill the `fit` column (1 = fits the vibe, 0 = doesn't),
           compute per-pipeline hit rate + coverage and print the verdict

Usage:
  .venv/bin/python3 scripts/ab_vibe_pipelines.py emit --samples 3
  # -> grade scripts/.cache_universe/ab/grading_<ts>.csv (set fit=1 or 0)
  .venv/bin/python3 scripts/ab_vibe_pipelines.py score --judged <that csv>

Cost: one emit run = ~60 production digs (20 queries x 3 samples) + 0 LLM for
unified. ~10-15 min wall, well under $1 on Gemini.
"""
import os
import sys
import csv
import json
import time
import random
import argparse

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

AB_DIR = os.path.join(os.path.dirname(__file__), ".cache_universe", "ab")
CATALOG = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2",
                                       "data", "catalog_cache.json"))
GOLDEN = os.path.join(os.path.dirname(__file__), "ground_truth", "unified_vibes.yaml")


def load_queries():
    import yaml
    with open(GOLDEN, encoding="utf-8") as f:
        qs = yaml.safe_load(f)["queries"]
    return [(q["id"], q["query"]) for q in qs]


def unified_dig(query, pool):
    from services.vibe_search import search_user_crate, _load_universe_assets
    _load_universe_assets()
    results, _ = search_user_crate("eval-user", query, candidate_pool=pool)
    return [(r.get("album_artist_name") or r.get("artist_name") or "?",
             r.get("album_name", ""), r.get("release_year")) for r in results]


def production_dig_union(query, albums, samples):
    """N generative runs of the exact production dig, unioned (order = first seen)."""
    from eval_vibe_discovery import run_production_dig
    seen, out = set(), []
    for i in range(samples):
        print(f"    production sample {i + 1}/{samples}...")
        try:
            for r in run_production_dig("auto", query, albums, rerank=1, limit=12):
                key = (str(r.get("album_artist_name", "")).lower(),
                       str(r.get("album_name", "")).lower())
                if key in seen:
                    continue
                seen.add(key)
                out.append((r.get("album_artist_name", "?"), r.get("album_name", ""),
                            r.get("release_year")))
        except SystemExit:
            raise
        except Exception as e:
            print(f"    sample failed: {type(e).__name__}: {e}")
        time.sleep(1.0)
    return out


def cmd_emit(args):
    import json as _json
    with open(CATALOG, encoding="utf-8") as f:
        pool = _json.load(f)
    albums = pool
    rows, key = [], {}
    rid = 0
    for qid, query in load_queries():
        print(f"[{qid}] {query}")
        uni = unified_dig(query, pool)
        print(f"    unified: {len(uni)} results")
        prod = production_dig_union(query, albums, args.samples)
        print(f"    production union: {len(prod)} results")
        for artist, album, year in prod:
            rows.append({"row_id": f"r{rid}", "query_id": qid, "query": query,
                         "artist": artist, "album": album, "year": year or "", "fit": ""})
            key[f"r{rid}"] = "production"
            rid += 1
        for artist, album, year in uni:
            rows.append({"row_id": f"r{rid}", "query_id": qid, "query": query,
                         "artist": artist, "album": album, "year": year or "", "fit": ""})
            key[f"r{rid}"] = "unified"
            rid += 1
    random.shuffle(rows)
    os.makedirs(AB_DIR, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    sheet = os.path.join(AB_DIR, f"grading_{ts}.csv")
    with open(sheet, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["row_id", "query_id", "query", "artist",
                                          "album", "year", "fit"])
        w.writeheader()
        w.writerows(rows)
    with open(sheet.replace("grading_", "key_"), "w", encoding="utf-8") as f:
        _json.dump(key, f, indent=1)
    print(f"\nBlind grading sheet -> {sheet}")
    print(f"(source key hidden in {os.path.basename(sheet.replace('grading_', 'key_'))})")
    print("Grade each row: fit=1 if the album fits the vibe, 0 if not. Then:")
    print(f"  .venv/bin/python3 {os.path.abspath(__file__)} score --judged {sheet}")


def cmd_score(args):
    with open(args.judged, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["fit"].strip() != ""]
    key_path = args.judged.replace("grading_", "key_")
    with open(key_path, encoding="utf-8") as f:
        key = json.load(f)
    stats = {}
    for r in rows:
        src = key.get(r["row_id"], "?")
        s = stats.setdefault(src, {"n": 0, "hits": 0})
        s["n"] += 1
        s["hits"] += 1 if r["fit"].strip() in ("1", "1.0", "true", "y") else 0
    print(f"\nGraded {len(rows)} rows across {len({r['query_id'] for r in rows})} queries\n")
    print(f"{'pipeline':12s} {'graded':>7s} {'fit':>5s} {'hit rate':>9s}")
    for src in sorted(stats):
        s = stats[src]
        print(f"{src:12s} {s['n']:7d} {s['hits']:5d} {s['hits'] / max(1, s['n']):8.1%}")
    if "production" in stats and "unified" in stats:
        p = stats["production"]["hits"] / max(1, stats["production"]["n"])
        u = stats["unified"]["hits"] / max(1, stats["unified"]["n"])
        verdict = ("UNIFIED WINS — Stage B gate can open" if u > p + 0.02 else
                   "PRODUCTION WINS — pick one improvement lever and rerun" if p > u + 0.02 else
                   "STATISTICAL TIE — unified wins on speed/determinism alone")
        print(f"\nprecision@graded  production {p:.1%} vs unified {u:.1%}  ->  {verdict}")
        print("coverage check: unique fitting albums per query (dedupe by artist-album):")
        for src in ("production", "unified"):
            fits = {(r["query_id"], r["artist"].lower(), r["album"].lower())
                    for r in rows if key.get(r["row_id"]) == src
                    and r["fit"].strip() in ("1", "1.0", "true", "y")}
            qs = {r["query_id"] for r in rows if key.get(r["row_id"]) == src}
            print(f"  {src:12s} {len(fits)} fitting albums across {len(qs)} queries "
                  f"({len(fits) / max(1, len(qs)):.1f}/query)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("mode", choices=["emit", "score"])
    ap.add_argument("--samples", type=int, default=3,
                    help="production dig samples per query (unioned)")
    ap.add_argument("--judged", help="graded CSV for score mode")
    args = ap.parse_args()
    if args.mode == "emit":
        cmd_emit(args)
    else:
        if not args.judged:
            raise SystemExit("score mode needs --judged <csv>")
        cmd_score(args)


if __name__ == "__main__":
    main()
