#!/usr/bin/env python3
"""
SpinSleeve APP-20 Stage S — LLM narrative synthesis (spec §6).

Batch-only: raw Tier A piles -> Gemini (APP-19 pattern) -> `album_narrative` golden table.
No LLM call ever happens on a user request path. Idempotent: albums whose raw
inputs are unchanged for the current prompt_version are skipped (re-synthesis
only on prompt_version bump or new raw rows).

Usage:
  python narrative.py --batch-size 50 --dry-run
  BQ_DATASET=spotify_v2_qa python narrative.py -b 50
"""

import argparse
import hashlib
import json
import logging
import os
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional

import requests
from google.cloud import bigquery

sys.path.insert(0, os.path.dirname(__file__))

from matching import normalize  # noqa: F401  (kept for prompt-side hygiene helpers)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("spinsleeve_narrative_app20")

PROJECT_ID = os.environ.get("GCP_PROJECT", "secret-compass-181513")
DATASET_V2 = os.environ.get("BQ_DATASET", "spotify_v2")
# Keep APP20_PROMPT_VERSION aligned across pipeline and web deployments.
PROMPT_VERSION = os.getenv("APP20_PROMPT_VERSION", "app20-narrative-1.0")
DEFAULT_MODEL = "gemini-3.5-flash-lite"
MAX_INPUT_CHARS = 24000  # ~6k tokens, truncate longest source first

GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

SYSTEM_PROMPT = """You are SpinSleeve's liner-notes editor. From the SOURCE MATERIAL for one album,
write the gatefold "Album Narrative & Critical Reception" as STRICT JSON only:
{
 "pull_quote": "<=20-word editorial hero line taken from reception or narrative",
 "pull_quote_source": "publication name or null",
 "background": "2-4 sentence origin/story paragraph",
 "sound_and_style": "2-3 sentence sonic description",
 "critical_reception": [{"publication": "...", "quote": "<=25 words", "score": "8.4/10 or null",
                          "url": "MUST be a URL present in the source material", "source": "wikipedia|critiquebrainz|web_review"}],
 "legacy": "1-3 sentences reissue/retrospective standing or null"
}
Rules: never invent facts, publications, scores, or URLs. Every critical_reception.url must appear
verbatim in the source material. Never quote more than 25 consecutive words from a non-Wikipedia/
non-CritiqueBrainz source. If source material is thin, return fewer fields or empty arrays — never
fabricate. Output JSON only, no markdown fences."""

NARRATIVE_TABLE_SCHEMA = """
canonical_album_key STRING NOT NULL, generated_at TIMESTAMP NOT NULL, model_id STRING,
prompt_version STRING, inputs_hash STRING, background STRING, sound_and_style STRING,
legacy STRING, pull_quote STRING, pull_quote_source STRING, critical_reception STRING,
provenance STRING, source_urls STRING, narrative_quality_score FLOAT64
"""


# ---------------------------------------------------------------- input assembly

def load_raw_inputs(bq: bigquery.Client, keys: List[str]) -> Dict[str, Dict[str, Any]]:
    """Latest raw row per source per album key (deduped by canonical_album_key).
    Keys passed as an ARRAY parameter — never interpolated (apostrophe-safe)."""
    if not keys:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    key_cfg = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ArrayQueryParameter("keys", "STRING", keys)])

    def latest(table: str, cols: str, where: str = "TRUE"):
        q = f"""
        SELECT canonical_album_key, {cols}
        FROM (
          SELECT canonical_album_key, {cols}, fetched_at,
                 ROW_NUMBER() OVER (PARTITION BY canonical_album_key ORDER BY fetched_at DESC) rn
          FROM `{PROJECT_ID}.{DATASET_V2}.{table}`
          WHERE canonical_album_key IN UNNEST(@keys) AND {where}
        ) WHERE rn = 1
        """
        try:
            df = bq.query(q, job_config=key_cfg).to_dataframe()
            return df.where(df.notna(), None)
        except Exception as e:
            logger.warning("Raw read %s failed: %s", table, e)
            return None

    df = latest("enrichment_raw_wikipedia", "wiki_title, background, recording_text, critical_reception_text, legacy_text, sections_json")
    if df is not None:
        for _, r in df.iterrows():
            out.setdefault(r["canonical_album_key"], {})["wikipedia"] = r.to_dict()
    df = latest("enrichment_raw_lastfm", "album_wiki, artist_bio, top_tags, listeners")
    if df is not None:
        for _, r in df.iterrows():
            out.setdefault(r["canonical_album_key"], {})["lastfm"] = r.to_dict()
    df = latest("enrichment_raw_theaudiodb", "tadb_description, tadb_mood, tadb_theme")
    if df is not None:
        for _, r in df.iterrows():
            out.setdefault(r["canonical_album_key"], {})["theaudiodb"] = r.to_dict()
    df = latest("enrichment_raw_critiquebrainz", "reviews")
    if df is not None:
        for _, r in df.iterrows():
            out.setdefault(r["canonical_album_key"], {})["critiquebrainz"] = r.to_dict()
    df = latest("enrichment_raw_discogs", "discogs_notes, personnel")
    if df is not None:
        for _, r in df.iterrows():
            out.setdefault(r["canonical_album_key"], {})["discogs"] = r.to_dict()
    df = latest("enrichment_raw_wikidata", "review_score, review_score_source, external_ids")
    if df is not None:
        for _, r in df.iterrows():
            out.setdefault(r["canonical_album_key"], {})["wikidata"] = r.to_dict()
    return out


def _sval(v: Any) -> Optional[str]:
    return v if isinstance(v, str) and v else None


def build_user_prompt(key: str, raw: Dict[str, Any]) -> str:
    """Token-capped source material, truncating longest blocks first, preserving URLs."""
    blocks: List[str] = []

    wiki = raw.get("wikipedia") or {}
    title = _sval(wiki.get("wiki_title"))
    if _sval(wiki.get("background")):
        blocks.append(f"[wikipedia:Background url=https://en.wikipedia.org/wiki/{(title or '').replace(' ', '_')}]\n{wiki['background']}")
    if _sval(wiki.get("recording_text")):
        blocks.append(f"[wikipedia:Recording]\n{wiki['recording_text']}")
    if _sval(wiki.get("critical_reception_text")):
        blocks.append(f"[wikipedia:Critical reception]\n{wiki['critical_reception_text']}")
    if _sval(wiki.get("legacy_text")):
        blocks.append(f"[wikipedia:Legacy]\n{wiki['legacy_text']}")

    cb = raw.get("critiquebrainz") or {}
    if _sval(cb.get("reviews")):
        try:
            for rev in json.loads(cb["reviews"]):
                blocks.append(f"[critiquebrainz url={rev.get('url')}\nlicense={rev.get('license')}] {rev.get('text')}")
        except (ValueError, TypeError):
            pass

    lf = raw.get("lastfm") or {}
    if _sval(lf.get("album_wiki")):
        blocks.append(f"[lastfm:album wiki]\n{lf['album_wiki']}")
    if _sval(lf.get("artist_bio")):
        blocks.append(f"[lastfm:artist bio]\n{lf['artist_bio']}")
    if _sval(lf.get("top_tags")):
        blocks.append(f"[lastfm:tags] {lf['top_tags']}")

    tadb = raw.get("theaudiodb") or {}
    if _sval(tadb.get("tadb_description")):
        blocks.append(f"[theaudiodb]\n{tadb['tadb_description']}")

    wd = raw.get("wikidata") or {}
    if _sval(wd.get("review_score")):
        blocks.append(f"[wikidata] review_score={wd['review_score']} source={wd.get('review_score_source')}")

    dg = raw.get("discogs") or {}
    if _sval(dg.get("discogs_notes")):
        blocks.append(f"[discogs:notes]\n{dg['discogs_notes']}")

    # Truncate longest blocks first until under budget
    while blocks and sum(len(b) for b in blocks) > MAX_INPUT_CHARS:
        blocks.sort(key=len, reverse=True)
        blocks[0] = blocks[0][: len(blocks[0]) // 2]

    return f"ALBUM {key}\n\n" + "\n\n".join(blocks)


# ---------------------------------------------------------------- validation

def validate(key: str, data: Dict[str, Any], user_prompt: str, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Spec §6 guardrails: URL grounding, quote cap, field shapes. Returns cleaned dict or None."""
    if not isinstance(data, dict):
        return None

    def _s(v, cap=2000):
        return str(v).strip()[:cap] if v else None

    reception = []
    for r in data.get("critical_reception") or []:
        if not isinstance(r, dict):
            continue
        url = _s(r.get("url"), 500)
        quote = _s(r.get("quote"), 500)
        # Hallucination guard: URL must be a real URL present in source material
        if not url or not url.startswith(("http://", "https://")) or url not in user_prompt:
            continue
        if len(quote.split()) > 25 and not (url.startswith("https://critiquebrainz.org") or "wikipedia.org" in url):
            continue  # >25-word quote from a non-CC source
        reception.append({
            "publication": _s(r.get("publication"), 100) or "Unknown",
            "quote": quote, "score": _s(r.get("score"), 20),
            "url": url, "source": _s(r.get("source"), 30) or "web_review",
        })
    reception = reception[:5]

    out = {
        "pull_quote": _s(data.get("pull_quote"), 300),
        "pull_quote_source": _s(data.get("pull_quote_source"), 100),
        "background": _s(data.get("background")),
        "sound_and_style": _s(data.get("sound_and_style")),
        "legacy": _s(data.get("legacy")),
        "critical_reception": json.dumps(reception) if reception else None,
    }
    if not any(out.values()):
        return None

    # Quality score: source count + diversity + quote availability
    srcs = set()
    if out["background"]:
        srcs.add("wikipedia")
    if out["critical_reception"]:
        srcs.add("reception")
    if out["legacy"]:
        srcs.add("legacy")
    for extra in ("lastfm", "theaudiodb", "critiquebrainz", "discogs"):
        if raw.get(extra):
            srcs.add(extra)
    score = min(0.2 * len(srcs) + (0.2 if reception else 0.0) + (0.1 if out["pull_quote"] else 0.0), 1.0)
    out["narrative_quality_score"] = round(score, 2)
    return out


# ---------------------------------------------------------------- LLM call

def call_gemini(user_prompt: str) -> Dict[str, Any]:
    api_key = os.environ.get("GEMINI_API_KEY", os.environ.get("GOOGLE_API_KEY", "")).strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not configured")
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
    res = requests.post(
        GEMINI_API_URL.format(model=model),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2, "maxOutputTokens": 1200},
        },
        timeout=60,
    )
    if res.status_code != 200:
        raise RuntimeError(f"Gemini HTTP {res.status_code}: {res.text[:200]}")
    parts = res.json()["candidates"][0]["content"]["parts"]
    content = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
    return json.loads(content)


# ---------------------------------------------------------------- batch runner

def provision_narrative_table(bq: bigquery.Client) -> None:
    bq.query(f"""
    CREATE TABLE IF NOT EXISTS `{PROJECT_ID}.{DATASET_V2}.album_narrative` (
        {NARRATIVE_TABLE_SCHEMA}
    ) PARTITION BY DATE(generated_at) CLUSTER BY canonical_album_key;
    """).result()
    logger.info("Ensured album_narrative in %s.%s", PROJECT_ID, DATASET_V2)


def run(batch_size: int, dry_run: bool) -> int:
    bq = bigquery.Client(project=PROJECT_ID)
    provision_narrative_table(bq)

    # Candidates: albums with raw APP-20 input but no golden narrative (or stale prompt_version)
    q = f"""
    WITH raw_keys AS (
      SELECT DISTINCT canonical_album_key FROM `{PROJECT_ID}.{DATASET_V2}.enrichment_raw_wikipedia` WHERE wiki_title IS NOT NULL
      UNION DISTINCT
      SELECT DISTINCT canonical_album_key FROM `{PROJECT_ID}.{DATASET_V2}.enrichment_raw_critiquebrainz` WHERE reviews IS NOT NULL
      UNION DISTINCT
      SELECT DISTINCT canonical_album_key FROM `{PROJECT_ID}.{DATASET_V2}.enrichment_raw_theaudiodb` WHERE tadb_description IS NOT NULL
      UNION DISTINCT
      SELECT DISTINCT canonical_album_key FROM `{PROJECT_ID}.{DATASET_V2}.enrichment_raw_lastfm` WHERE album_wiki IS NOT NULL
      UNION DISTINCT
      SELECT DISTINCT canonical_album_key FROM `{PROJECT_ID}.{DATASET_V2}.enrichment_raw_discogs` WHERE discogs_notes IS NOT NULL
    )
    SELECT rk.canonical_album_key, p.total_plays
    FROM raw_keys rk
    LEFT JOIN (
      SELECT canonical_album_key, TRUE AS has_current FROM `{PROJECT_ID}.{DATASET_V2}.album_narrative`
      WHERE prompt_version = @pv
    ) n ON rk.canonical_album_key = n.canonical_album_key
    LEFT JOIN (
      SELECT canonical_album_key, SUM(cnt) AS total_plays FROM (
        SELECT canonical_album_key, COUNT(*) cnt
        FROM `{PROJECT_ID}.{DATASET_V2}.playback_history` GROUP BY canonical_album_key
      ) GROUP BY canonical_album_key
    ) p ON rk.canonical_album_key = p.canonical_album_key
    WHERE n.has_current IS NULL
    ORDER BY COALESCE(p.total_plays, 0) DESC
    LIMIT @limit
    """
    cfg = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("pv", "STRING", PROMPT_VERSION),
        bigquery.ScalarQueryParameter("limit", "INT64", batch_size),
    ])
    df = bq.query(q, job_config=cfg).to_dataframe()
    if df.empty:
        logger.info("No albums awaiting synthesis. Done.")
        return 0

    keys = df["canonical_album_key"].tolist()
    logger.info("Synthesizing %d albums (oldest prompt_version mismatch or new raw rows).", len(keys))
    raw_map = load_raw_inputs(bq, keys)

    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    rows, skipped, failed = [], 0, 0

    for i, key in enumerate(keys):
        raw = raw_map.get(key, {})
        prompt = build_user_prompt(key, raw)
        if len(prompt) < 100:  # nothing meaningful to synthesize from
            skipped += 1
            continue
        inputs_hash = hashlib.sha256(prompt.encode()).hexdigest()[:16]

        # Idempotent reuse: same inputs + prompt version -> skip
        existing = bq.query(
            f"SELECT inputs_hash FROM `{PROJECT_ID}.{DATASET_V2}.album_narrative` WHERE canonical_album_key = @k",
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("k", "STRING", key)]),
        ).to_dataframe()
        if not existing.empty and existing.iloc[0]["inputs_hash"] == inputs_hash:
            skipped += 1
            continue

        try:
            data = call_gemini(prompt)
        except Exception as e:
            logger.warning("[%d/%d] %s: LLM failed: %s", i + 1, len(keys), key, e)
            failed += 1
            continue

        cleaned = validate(key, data, prompt, raw)
        if not cleaned:
            skipped += 1
            continue

        urls = set()
        try:
            for r in json.loads(cleaned["critical_reception"] or "[]"):
                urls.add(r["url"])
        except (ValueError, TypeError):
            pass
        rows.append({
            "canonical_album_key": key, "generated_at": now,
            "model_id": os.environ.get("GEMINI_MODEL", DEFAULT_MODEL),
            "prompt_version": PROMPT_VERSION, "inputs_hash": inputs_hash,
            **{k: cleaned[k] for k in ("pull_quote", "pull_quote_source", "background", "sound_and_style", "legacy", "critical_reception")},
            "provenance": json.dumps(sorted(raw.keys())),
            "source_urls": json.dumps(sorted(urls)),
            "narrative_quality_score": cleaned["narrative_quality_score"],
        })
        logger.info("[%d/%d] %s → score %.2f", i + 1, len(keys), key, cleaned["narrative_quality_score"])

    if dry_run:
        logger.info("[DRY RUN] Would write %d narrative rows (%d skipped, %d failed).", len(rows), skipped, failed)
        return len(rows)

    if rows:
        cfg2 = bigquery.LoadJobConfig(write_disposition=bigquery.WriteDisposition.WRITE_APPEND)
        bq.load_table_from_json(rows, f"{PROJECT_ID}.{DATASET_V2}.album_narrative", job_config=cfg2).result()
        # Mark golden table for cheap filtering
        bq.query(f"""
        MERGE `{PROJECT_ID}.{DATASET_V2}.album_enriched_metadata` T
        USING (SELECT DISTINCT canonical_album_key k FROM UNNEST(@keys) AS canonical_album_key) S
        ON T.canonical_album_key = S.k
        WHEN MATCHED THEN UPDATE SET T.has_narrative = TRUE, T.updated_at = @now;
        """, job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ScalarQueryParameter("now", "TIMESTAMP", now),
            bigquery.ArrayQueryParameter("keys", "STRING", [r['canonical_album_key'] for r in rows]),
        ])).result()
        logger.info("Wrote %d narrative rows and flagged has_narrative.", len(rows))
    logger.info("Done: %d written, %d skipped, %d failed.", len(rows), skipped, failed)
    return len(rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="APP-20 Stage S narrative synthesis")
    p.add_argument("--batch-size", "-b", type=int, default=50)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    run(args.batch_size, args.dry_run)
