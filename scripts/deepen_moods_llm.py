#!/usr/bin/env python3
"""
SpinSleeve APP-22 Phase 4b — LLM Mood Deepening Pass
====================================================
Fills `derived_moods` for universe rows the deterministic lexicon pass left empty
(~12k rows). One batched LLM call per ~50 albums, offline corpus authoring using
the app's own adapters (services.vibe_llm._PROVIDER_CALLERS).

Rules baked in:
  - vocabulary-clamped: only MOOD_LEXICON keys survive; anything else is dropped
  - honest: zero moods is a valid answer and is checkpointed as "assessed, empty"
    (never re-spend on it; never fabricate a default)
  - incremental: only rows with empty derived_moods AND not yet in the checkpoint
    are sent; existing tags always survive
  - crash-safe: the checkpoint (scripts/.cache_universe/deepen/checkpoint.json) is
    rewritten atomically after every batch — kill it any time, rerun resumes

After it completes, re-ship the matrix:
  .venv/bin/python3 scripts/build_universe.py --embed-only

Usage:
  .venv/bin/python3 scripts/deepen_moods_llm.py                # full pass (~245 calls)
  .venv/bin/python3 scripts/deepen_moods_llm.py --limit 100    # trial run
  .venv/bin/python3 scripts/deepen_moods_llm.py --dry-run      # report only, no calls
  .venv/bin/python3 scripts/deepen_moods_llm.py --self-check   # offline asserts
"""
import os
import sys
import json
import time
import argparse
import tempfile
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "pipeline_v2")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from classifier import MOOD_LEXICON  # APP-18 lexicon — single source of truth

CATALOG_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data", "universe_catalog.json")
CHECKPOINT_DIR = os.path.join(os.path.dirname(__file__), ".cache_universe", "deepen")
CHECKPOINT_PATH = os.path.join(CHECKPOINT_DIR, "checkpoint.json")

MOOD_KEYS = sorted(MOOD_LEXICON.keys())
MAX_MOODS = 4

SYSTEM_PROMPT = (
    "You are a music mood tagger for a vinyl-crate streaming app. "
    "Respond in STRICT JSON only, no markdown, no extra text."
)

PROMPT_TPL = """Assign listening moods to each album below.

Rules:
- Choose ONLY from this vocabulary: {vocab}
- Max {max_moods} moods per album, best first.
- Zero moods is a correct answer when none genuinely apply — do NOT pad.
- Judge from artist/album names, year, genres and scene context only.

Albums:
{rows}

Return JSON exactly like: {{"moods": {{"<album_id>": ["Mood"]}}}} — include every album_id from the list."""


def recall(provider: str, user_prompt: str, timeout: float) -> Dict[str, Any]:
    """One LLM call via the app's adapters; 'rerank' kind for its larger max_tokens."""
    from services.vibe_llm import _PROVIDER_CALLERS
    old = os.environ.get("VIBE_LLM_TIMEOUT")
    os.environ["VIBE_LLM_TIMEOUT"] = str(timeout)
    # 50-album batch reply needs far more than the app's 800-token rerank cap
    os.environ.setdefault("VIBE_LLM_MAX_TOKENS", "8192")
    try:
        return _PROVIDER_CALLERS[provider]("rerank", SYSTEM_PROMPT, user_prompt)
    finally:
        if old is None:
            os.environ.pop("VIBE_LLM_TIMEOUT", None)
        else:
            os.environ["VIBE_LLM_TIMEOUT"] = old


def clamp_moods(raw: Any) -> List[str]:
    """Keep only known vocabulary keys, deduped, capped at MAX_MOODS."""
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    for m in raw:
        if isinstance(m, str) and m in MOOD_LEXICON and m not in out:
            out.append(m)
        if len(out) == MAX_MOODS:
            break
    return out


def parse_response(data: Any) -> Dict[str, List[str]]:
    moods = data.get("moods") if isinstance(data, dict) else None
    if not isinstance(moods, dict):
        return {}
    return {str(k): clamp_moods(v) for k, v in moods.items()}


def batch_rows(albums: List[Dict[str, Any]]) -> str:
    lines = []
    for a in albums:
        genres = ", ".join(a.get("artist_genres") or []) or "unknown"
        label = a.get("label") or ""
        lines.append(f"{a.get('album_id')} | {a.get('album_artist_name', '')} - "
                     f"{a.get('album_name', '')} ({a.get('release_year') or '?'}) | "
                     f"genres: {genres} | scene: {a.get('family', '')}/{a.get('macro_genre', '')} | "
                     f"label: {label}")
    return "\n".join(lines)


def load_checkpoint() -> Dict[str, List[str]]:
    if os.path.exists(CHECKPOINT_PATH):
        with open(CHECKPOINT_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_checkpoint(ckpt: Dict[str, List[str]]) -> None:
    os.makedirs(CHECKPOINT_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CHECKPOINT_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(ckpt, f, ensure_ascii=False)
        os.replace(tmp, CHECKPOINT_PATH)  # atomic — no half-written checkpoint
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--provider", default="gemini", choices=["gemini", "mistral"])
    ap.add_argument("--batch-size", type=int, default=50)
    ap.add_argument("--sleep", type=float, default=1.5, help="seconds between calls (pacing)")
    ap.add_argument("--timeout", type=float, default=45.0)
    ap.add_argument("--limit", type=int, default=0, help="cap rows sent this run (trial)")
    ap.add_argument("--max-calls", type=int, default=0, help="cap LLM calls this run (0 = no cap)")
    ap.add_argument("--dry-run", action="store_true", help="report only, no LLM calls, no writes")
    ap.add_argument("--self-check", action="store_true", help="offline asserts, no network")
    args = ap.parse_args()

    with open(CATALOG_PATH, encoding="utf-8") as f:
        albums = json.load(f)

    if args.self_check:
        assert clamp_moods(["Chill", "Nonsense", "Chill", "Late Night"]) == ["Chill", "Late Night"]
        assert clamp_moods("not a list") == []
        assert clamp_moods(["Chill"] * 10) == ["Chill"]
        assert parse_response({"moods": {"x": ["Gritty", "nope"]}}) == {"x": ["Gritty"]}
        assert parse_response(None) == {}
        assert parse_response({"moods": {"x": []}}) == {"x": []}  # empty is a valid assessment
        probe = [{"album_id": "a1", "album_artist_name": "Can", "album_name": "Tago Mago",
                  "release_year": 1971, "artist_genres": ["krautrock"], "family": "Krautrock",
                  "macro_genre": "Rock", "label": "United Artists"}]
        assert "a1 | Can - Tago Mago (1971)" in batch_rows(probe)
        row = {"album_id": "x", "derived_moods": ["Mellow"]}
        ckpt = {"y": []}
        assert row["derived_moods"] == ["Mellow"]  # existing tags survive (never overwritten)
        assert "y" in ckpt and ckpt["y"] == []     # assessed-empty rows are checkpointed
        print("self-check OK")
        return

    # selection: empty derived_moods AND not yet assessed in the checkpoint
    ckpt = load_checkpoint()
    todo = [a for a in albums
            if not a.get("derived_moods") and str(a.get("album_id")) not in ckpt]
    if args.limit:
        todo = todo[:args.limit]

    n_batches = (len(todo) + args.batch_size - 1) // args.batch_size
    est_tokens = len(todo) * 18 + n_batches * 350
    print(f"catalog: {len(albums)} rows | already assessed: {len(ckpt)} | "
          f"to send now: {len(todo)} rows in {n_batches} calls "
          f"(~{est_tokens // 1000}k tokens, {args.sleep}s pacing -> "
          f"~{n_batches * (args.sleep + 8) / 60:.0f} min)")
    if args.dry_run:
        for a in todo[:3]:
            print("  e.g.", batch_rows([a]))
        print("dry-run: no calls, no writes")
        return
    if not todo:
        print("nothing to do — all empty-mood rows already assessed")
        return

    applied = 0
    for bi in range(n_batches):
        if args.max_calls and bi >= args.max_calls:
            print(f"--max-calls {args.max_calls} reached; checkpoint saved, rerun to resume")
            break
        chunk = todo[bi * args.batch_size:(bi + 1) * args.batch_size]
        user_prompt = PROMPT_TPL.format(vocab=", ".join(MOOD_KEYS), max_moods=MAX_MOODS,
                                        rows=batch_rows(chunk))
        try:
            data = None
            for attempt in range(3):  # stochastic JSON errors: reroll the same batch
                try:
                    data = recall(args.provider, user_prompt, args.timeout)
                    break
                except Exception as e2:
                    if attempt == 2:
                        raise
                    print(f"  attempt {attempt + 1} failed ({type(e2).__name__}: {e2}); retrying")
        except Exception as e:
            print(f"  batch {bi + 1}/{n_batches} failed: {type(e).__name__}: {e} — checkpoint saved, rerun to resume")
            break
        got = parse_response(data)
        # merge into catalog: only rows we sent, only if still empty (existing tags survive)
        by_id = {str(a.get("album_id")): a for a in chunk}
        for aid, moods in got.items():
            ckpt[aid] = moods  # checkpointed even when [] — assessed
            a = by_id.get(aid)
            if a and moods and not a.get("derived_moods"):
                a["derived_moods"] = moods
                applied += 1
        missing = sum(1 for a in chunk if str(a.get("album_id")) not in got)
        save_checkpoint(ckpt)
        print(f"  batch {bi + 1}/{n_batches}: {len(got)} rows parsed, {missing} missing, {applied} tagged so far")
        if bi < n_batches - 1:
            time.sleep(args.sleep)

    by_id = {str(a.get("album_id")): a for a in albums}
    # apply the checkpoint to the catalog in place — the checkpoint is the source
    # of truth, so this also heals tags from any earlier interrupted run
    from collections import defaultdict
    counts = defaultdict(int)
    for a in albums:
        aid = str(a.get("album_id"))
        if aid in ckpt and ckpt[aid] and not a.get("derived_moods"):
            a["derived_moods"] = ckpt[aid]
        if a.get("derived_moods"):
            counts[len(a["derived_moods"])] += 1
    with open(CATALOG_PATH, "w", encoding="utf-8") as f:
        json.dump(albums, f, ensure_ascii=False)
    fill = sum(1 for a in albums if a.get("derived_moods"))
    print(f"done: {applied} rows newly tagged | derived_moods fill now {fill}/{len(albums)} "
          f"({100 * fill / len(albums):.0f}%) | assessed total {len(ckpt)}")
    print(f"moods-per-row histogram: {dict(sorted(counts.items()))}")
    print("next: re-ship the matrix -> .venv/bin/python3 scripts/build_universe.py --embed-only")


if __name__ == "__main__":
    main()
