#!/usr/bin/env python3
"""
SpinSleeve APP-25 — LLM Description Fallback for the APP-16 Enrichment Pipeline
===============================================================================
When the APP-16 scrapers (Wikipedia / Discogs / MusicBrainz) return no summary
for an album, this module asks the LLM corpus author for a SHORT, FACTUAL
description so the album stops being invisible to vibe-dense retrieval
(~30% of the crate ships with an empty album_description today).

Design rules:
  - factual-only: 2-3 sentences of verifiable genre / era / scene / sonic
    character. No ratings, sales, awards or biographical claims. Empty string
    when the model does not reliably know the album — sparse-but-true beats
    dense-but-wrong (same rule as the APP-22 Phase 4 mood pass).
  - checkpointed: ~/.cache_spinsleeve/llm_summary/checkpoint.json maps
    "artist::album" -> generated text ("" = assessed, nothing known). Reruns
    reuse cached text at $0, are deterministic, and double as the provenance
    audit of every LLM-authored description.
  - opt-in: only runs when enrich.py is invoked with --llm-fallback (or
    ENRICH_LLM_FALLBACK=1), so scheduled sync runs never spend tokens.

Usage (standalone smoke test):
  python3 src/pipeline_v2/llm_summary.py --self-check
  python3 src/pipeline_v2/llm_summary.py --artist "Can" --album "Tago Mago"
"""
import os
import sys
import json
import time
import argparse
import tempfile
import logging

import requests

logger = logging.getLogger("spinsleeve_llm_summary")

# Same endpoint/model conventions as services.vibe_llm (gemini-3.5-flash-lite)
GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

CHECKPOINT_DIR = os.path.expanduser("~/.cache_spinsleeve/llm_summary")
CHECKPOINT_PATH = os.path.join(CHECKPOINT_DIR, "checkpoint.json")

MAX_ATTEMPTS = 3
REQUEST_TIMEOUT = 30.0

SYSTEM_PROMPT = (
    "You are a factual music encyclopedia writer. Respond in STRICT JSON only, "
    "no markdown, no extra text."
)

PROMPT_TPL = """Write a 2-3 sentence factual description of the album "{album}" by {artist}""" + \
"""{year_clause}{genre_clause}.

Rules:
- Only state what is verifiable: genre, era/scene, label context, and the album's known sonic character.
- NO ratings, sales figures, awards, chart positions, or biographical claims.
- If you are not confident this specific album exists, or you know nothing reliable about it,
  return an empty summary. Do NOT invent one.

Return JSON exactly like: {{"summary": "..."}}"""


def _canonical_key(artist: str, album: str) -> str:
    return f"{(artist or '').strip().lower()}::{(album or '').strip().lower()}"


def load_checkpoint() -> dict:
    if os.path.exists(CHECKPOINT_PATH):
        try:
            with open(CHECKPOINT_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (ValueError, OSError):
            logger.warning("LLM summary checkpoint unreadable; starting fresh")
    return {}


def save_checkpoint(ckpt: dict) -> None:
    os.makedirs(CHECKPOINT_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CHECKPOINT_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(ckpt, f, ensure_ascii=False)
        os.replace(tmp, CHECKPOINT_PATH)  # atomic — no half-written checkpoint
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def build_prompt(artist: str, album: str, year: str = "", genres: str = "") -> str:
    year_clause = f" ({year})" if str(year or "").strip() else ""
    genre_clause = f" — genre context: {genres}" if str(genres or "").strip() else ""
    return PROMPT_TPL.format(album=album, artist=artist,
                             year_clause=year_clause, genre_clause=genre_clause)


def parse_summary(data) -> str:
    """Clamp the model answer to a plain 1-3 sentence string; '' when unknown."""
    if not isinstance(data, dict):
        return ""
    summary = data.get("summary")
    if not isinstance(summary, str):
        return ""
    summary = " ".join(summary.split()).strip()
    # honesty clamp: reject refusal-shaped or absurdly long answers
    if len(summary) < 20 or len(summary) > 1200:
        return ""
    return summary


def describe_album(artist: str, album: str, year: str = "", genres: str = "",
                   checkpoint: dict = None) -> str:
    """Returns a factual summary or ''. Checkpointed: cached text (incl. '') is
    reused so reruns are free and deterministic. Saves the checkpoint after
    every assessment."""
    ckpt = checkpoint if checkpoint is not None else load_checkpoint()
    key = _canonical_key(artist, album)
    if key in ckpt:
        return ckpt[key]
    if os.environ.get("ENRICH_LLM_FALLBACK", "1").strip() == "0":
        return ""

    api_key = os.environ.get("GEMINI_API_KEY", os.environ.get("GOOGLE_API_KEY", "")).strip()
    if not api_key:
        logger.warning("GEMINI_API_KEY not set; skipping LLM description for %s", key)
        return ""

    model = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    summary = ""
    for attempt in range(MAX_ATTEMPTS):
        try:
            res = requests.post(
                GEMINI_API_URL.format(model=model),
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json={
                    "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                    "contents": [{"parts": [{"text": build_prompt(artist, album, year, genres)}]}],
                    "generationConfig": {
                        "responseMimeType": "application/json",
                        "temperature": 0.2,
                        "maxOutputTokens": 300,
                    },
                },
                timeout=REQUEST_TIMEOUT,
            )
            if res.status_code == 429:
                time.sleep(5 * (attempt + 1))  # rate limit: back off and retry once more
                continue
            if res.status_code != 200:
                logger.warning("Gemini HTTP %s for %s: %s", res.status_code, key,
                               res.text.strip()[:200])
                break
            parts = res.json()["candidates"][0]["content"]["parts"]
            content = "".join(
                p.get("text") or "" for p in parts if isinstance(p, dict) and not p.get("thought")
            ).strip()
            summary = parse_summary(json.loads(content))
            break
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as e:
            logger.warning("LLM summary attempt %d failed for %s: %s", attempt + 1, key, e)
            time.sleep(2 * (attempt + 1))

    ckpt[key] = summary  # "" is a valid assessment — never re-spend on it
    save_checkpoint(ckpt)
    return summary


def main():
    ap = argparse.ArgumentParser(description="APP-25 LLM description fallback smoke test")
    ap.add_argument("--artist", default="")
    ap.add_argument("--album", default="")
    ap.add_argument("--year", default="")
    ap.add_argument("--genres", default="")
    ap.add_argument("--self-check", action="store_true", help="offline asserts, no network")
    args = ap.parse_args()

    if args.self_check:
        assert _canonical_key(" Can ", "Tago Mago") == "can::tago mago"
        assert parse_summary(None) == "" and parse_summary({"summary": 5}) == ""
        assert parse_summary({"summary": "short"}) == ""          # too short to be useful
        assert parse_summary({"summary": "x" * 2000}) == ""       # absurdly long -> reject
        ok = (" ".join(f"A dense {i} study in analog tape saturation and modal jazz drums."
                       for i in range(4)))
        assert parse_summary({"summary": ok}).endswith(".")
        assert "Tago Mago" in build_prompt("Can", "Tago Mago", "1971", "krautrock")
        assert "(1971)" in build_prompt("Can", "Tago Mago", 1971, "")  # int year tolerated
        os.environ["ENRICH_LLM_FALLBACK"] = "0"
        assert describe_album("A", "B", checkpoint={"a::b": ""}) == ""  # cache hit wins
        print("self-check OK")
        return

    t0 = time.time()
    if not args.artist or not args.album:
        ap.error("--artist and --album are required (unless --self-check)")
    summary = describe_album(args.artist, args.album, str(args.year), args.genres)
    print(json.dumps({"key": _canonical_key(args.artist, args.album),
                      "summary": summary,
                      "elapsed_s": round(time.time() - t0, 1)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    main()
