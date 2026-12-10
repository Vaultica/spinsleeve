#!/usr/bin/env python3
"""
SpinSleeve APP-22 Unified Dig — Golden Eval Runner (Stage A gate)
=================================================================
Runs scripts/ground_truth/unified_vibes.yaml against the deterministic unified
retrieval (crate + universe), fully offline: catalog snapshot + universe assets,
no LLM calls, no network (rerank/LLM layers are gated separately).

Usage:
  .venv/bin/python3 scripts/eval_vibe_unified.py                 # full suite
  .venv/bin/python3 scripts/eval_vibe_unified.py --query "..."   # one query, verbose
Exit code 1 on any failure (CI-friendly).

Scoring rules:
  - counts        : crate/beyond result floors & ceilings
  - expected_any  : >=1 substring hit in the scoped origin's results
  - forbidden_any : substring absent everywhere
  - leakage       : beyond results must not contain albums owned by the snapshot user
  - diversity     : beyond results span >= 3 distinct artists when min_beyond >= 3
  - latency       : max_ms ceiling on the warm pass
"""
import os
import sys
import json
import time
import argparse
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

CATALOG_FILE = os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data", "catalog_cache.json")
GOLDEN_FILE = os.path.join(os.path.dirname(__file__), "ground_truth", "unified_vibes.yaml")


def _text_of(r: Dict[str, Any]) -> str:
    return " ".join(str(r.get(k, "")) for k in
                    ("album_artist_name", "album_name", "family", "era", "macro_genre", "label"))


def run_query(search_user_crate, pool, q: Dict[str, Any]) -> Dict[str, Any]:
    # warm pass for latency
    search_user_crate("eval-user", q["query"], candidate_pool=pool)
    t0 = time.perf_counter()
    results, _intent = search_user_crate("eval-user", q["query"], candidate_pool=pool)
    ms = (time.perf_counter() - t0) * 1000

    crate = [r for r in results if r.get("origin") == "crate"]
    beyond = [r for r in results if r.get("origin") == "beyond"]
    owned = {str(a.get("album_id", "")) for a in pool if a.get("album_id")}
    failures = []

    min_crate = q.get("min_crate", 0)
    if len(crate) < min_crate:
        failures.append(f"crate {len(crate)} < min {min_crate}")
    min_beyond = q.get("min_beyond", 0)
    if len(beyond) < min_beyond:
        failures.append(f"beyond {len(beyond)} < min {min_beyond}")
    max_beyond = q.get("max_beyond")
    if max_beyond is not None and len(beyond) > max_beyond:
        failures.append(f"beyond {len(beyond)} > max {max_beyond}")

    for exp in q.get("expected_any", []) or []:
        scope_rows = {"crate": crate, "beyond": beyond, "any": results}.get(exp.get("scope", "any"), results)
        if not any(any(sub.lower() in _text_of(r).lower() for sub in exp["any"]) for r in scope_rows):
            failures.append(f"expected_any[{exp.get('scope', 'any')}] no hit from {exp['any']}")

    for sub in q.get("forbidden_any", []) or []:
        if any(sub.lower() in _text_of(r).lower() for r in results):
            failures.append(f"forbidden_any hit: {sub!r}")

    leak = [r["album_name"] for r in beyond if str(r.get("album_id", "")) in owned]
    if leak:
        failures.append(f"owned leakage into beyond: {leak[:3]}")

    if min_beyond >= 3:
        artists = {str(r.get("album_artist_name", "")).lower() for r in beyond}
        if len(artists) < 3:
            failures.append(f"diversity: only {len(artists)} distinct beyond artists")

    max_ms = q.get("max_ms")
    if max_ms is not None and ms > max_ms:
        failures.append(f"latency {ms:.0f}ms > {max_ms}ms")

    return {"id": q["id"], "query": q["query"], "ms": round(ms), "crate": len(crate),
            "beyond": len(beyond), "ok": not failures, "failures": failures,
            "beyond_results": beyond[:5]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="", help="run a single ad-hoc query (verbose)")
    ap.add_argument("--golden", default=GOLDEN_FILE)
    args = ap.parse_args()

    import yaml
    from services.vibe_search import search_user_crate, _load_universe_assets

    with open(CATALOG_FILE, encoding="utf-8") as f:
        pool = json.load(f)
    _load_universe_assets()
    from services import vibe_search as vs
    print(f"Catalog snapshot: {len(pool)} albums | universe: "
          f"{len(vs._UNIVERSE_CATALOG) if vs._UNIVERSE_MATRIX is not None else 'DISABLED'}")

    if args.query:
        results = search_user_crate("eval-user", args.query, candidate_pool=pool)[0]
        for r in results:
            reasons = "; ".join(r.get("vibe_reasons") or [])
            artist = r.get('album_artist_name') or r.get('artist_name') or '?'
            print(f"  [{r.get('origin', 'crate'):6s}] {artist} - "
                  f"{r.get('album_name','?')}  ({r.get('vibe_score')})  {reasons}")
        print(json.dumps(run_query(search_user_crate, pool, {"id": "adhoc", "query": args.query}), indent=2))
        return

    with open(args.golden, encoding="utf-8") as f:
        golden = yaml.safe_load(f)
    queries = golden["queries"]
    known_failures = set(golden.get("known_failures") or [])
    rows, skipped = [], []
    universe_families = {a.get("family", "") for a in vs._UNIVERSE_CATALOG}
    for q in queries:
        req = q.get("requires_universe_family")
        if req and req not in universe_families:
            skipped.append(f"{q['id']} ({req} not in universe yet)")
            continue
        rows.append(run_query(search_user_crate, pool, q))

    print(f"\n{'id':8s} {'ok':4s} {'ms':>6s} {'crate':>5s} {'beyond':>6s}  failures")
    for r in rows:
        known = r["id"] in known_failures and not r["ok"]
        print(f"{r['id']:8s} {'KNOWN' if known else ('PASS' if r['ok'] else 'FAIL'):4s} {r['ms']:6d} "
              f"{r['crate']:5d} {r['beyond']:6d}  {'; '.join(r['failures']) or '-'}")
    n_ok = sum(1 for r in rows if r["ok"])
    n_known = sum(1 for r in rows if r["id"] in known_failures and not r["ok"])
    # known failures are tripwires: they gate the exit code only if they start PASSING
    # (meaning the behavior shifted) — not when they fail as documented.
    shifted = [r["id"] for r in rows if r["id"] in known_failures and r["ok"]]
    print(f"\n{n_ok}/{len(rows)} passed"
          + (f" | known failures: {n_known}" if n_known else "")
          + (f" | skipped: {', '.join(skipped)}" if skipped else ""))
    # per-query result dump for eyeballing (the numbers alone don't compare digs)
    for r in rows:
        if r["ok"] and r["id"] not in known_failures:
            continue
        print(f"\n{r['id']} ({r['query']}) — top beyond results:")
        for t in r.get("beyond_results") or []:
            reasons = "; ".join(t.get("vibe_reasons") or [])
            print(f"  {t.get('album_artist_name') or t.get('artist_name') or '?'} - {t.get('album_name','?')} "
                  f"({t.get('release_year') or '?'})  {reasons}")
    sys.exit(0 if n_ok + n_known == len(rows) and not shifted else 1)


if __name__ == "__main__":
    main()
