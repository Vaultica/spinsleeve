"""
SpinSleeve APP-20 Album Page Service (`services/album.py`)
----------------------------------------------------------
Data assembly for the full-page gatefold at /album/<album_id> (spec §3.2).
Route layer (routes/album.py) stays HTTP-only.
"""
import logging
from datetime import datetime, timezone
from google.cloud import bigquery

from app_config import PROJECT_ID, DATASET_V2, logger

_narrative_memory_cache = {}
_page_memory_cache = {}  # album_id -> (fetched_at_monotonic, payload)
PAGE_CACHE_TTL_SECONDS = 300


def fetch_album_page(album_id: str, user_id: str = None) -> dict:
    """Assembles everything the album page renders. Sections are independently
    nullable — templates hide empty ones (spec §3.2 'no empty sections')."""
    if not album_id:
        return {"status": "error", "message": "Missing album_id"}

    import time as _time
    cached = _page_memory_cache.get(album_id)
    if cached and (_time.monotonic() - cached[0]) < PAGE_CACHE_TTL_SECONDS:
        logger.info("album page cache hit %s (%.0fms saved)", album_id, 0)
        return cached[1]

    t0 = _time.monotonic()
    bq = bigquery.Client(project=PROJECT_ID)

    q = f"""
    SELECT
      ANY_VALUE(a.album_name) AS album_name,
      ANY_VALUE(a.artist_name) AS artist_name,
      ANY_VALUE(a.image_url) AS image_url,
      ANY_VALUE(a.release_year) AS release_year,
      ANY_VALUE(a.label) AS label,
      ANY_VALUE(COALESCE(NULLIF(a.canonical_album_key, ''),
        CONCAT(LOWER(TRIM(a.artist_name)), '::', LOWER(TRIM(a.album_name))))) AS canonical_album_key,
      ANY_VALUE(e.album_description) AS album_description,
      ANY_VALUE(e.personnel) AS personnel,
      ANY_VALUE(e.macro_genre) AS macro_genre,
      ANY_VALUE(e.derived_moods) AS derived_moods,
      ANY_VALUE(e.descriptive_tags) AS descriptive_tags,
      ANY_VALUE(e.discogs_rating) AS discogs_rating,
      ANY_VALUE(e.wikipedia_url) AS wikipedia_url,
      ANY_VALUE(e.discogs_url) AS discogs_url,
      ANY_VALUE(e.metacritic_score) AS metacritic_score,
      ANY_VALUE(e.pitchfork_score) AS pitchfork_score,
      ANY_VALUE(e.allmusic_score) AS allmusic_score,
      ANY_VALUE(e.guardian_score) AS guardian_score
    FROM `{PROJECT_ID}.{DATASET_V2}.user_saved_albums` a
    LEFT JOIN `{PROJECT_ID}.{DATASET_V2}.album_enriched_metadata` e
      ON COALESCE(NULLIF(a.canonical_album_key, ''), CONCAT(LOWER(TRIM(a.artist_name)), '::', LOWER(TRIM(a.album_name)))) = e.canonical_album_key
    WHERE a.album_id = @album_id
    GROUP BY a.album_id
    """
    job = bq.query(q, job_config=bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("album_id", "STRING", album_id)]))
    rows = list(job.result())
    if not rows:
        return {"status": "not_found", "message": f"Album {album_id} not in catalog"}

    r = rows[0]
    canon = r["canonical_album_key"]

    # Golden narrative (latest row wins; cheap memory cache)
    cache_key = canon
    if cache_key in _narrative_memory_cache:
        narrative = _narrative_memory_cache[cache_key]
    else:
        n_rows = list(bq.query(f"""
            SELECT background, sound_and_style, legacy, pull_quote, pull_quote_source,
                   critical_reception, provenance, source_urls, narrative_quality_score
            FROM `{PROJECT_ID}.{DATASET_V2}.album_narrative`
            WHERE canonical_album_key = @key
            ORDER BY generated_at DESC LIMIT 1
        """, job_config=bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("key", "STRING", canon)])).result())
        narrative = dict(n_rows[0]) if n_rows else None
        if len(_narrative_memory_cache) > 500:
            _narrative_memory_cache.clear()
        _narrative_memory_cache[cache_key] = narrative

    # Listening history: plays per month (async endpoint, NOT in the page path —
    # this scans full playback_history and is too slow to block render)
    # total_plays now comes from the async endpoint too; page shows it when it arrives.

    reception = []
    if narrative and narrative.get("critical_reception"):
        import json as _json
        try:
            reception = _json.loads(narrative["critical_reception"])
        except (ValueError, TypeError):
            reception = []

    # Score chips: prefer wikidata/discogs over scraped column scores
    search_term = f"{r['artist_name']} {r['album_name']}"
    review_search_urls = {
        "Metacritic": f"https://www.metacritic.com/search/{search_term}?category=13",
        "Pitchfork": f"https://pitchfork.com/search/?query={search_term}",
        "AllMusic": f"https://www.allmusic.com/search/albums/{search_term}",
        "Guardian": f"https://www.theguardian.com/search?q={search_term}+album+review",
    }
    score_chips = []
    for label, val in (
        ("Metacritic", r["metacritic_score"]), ("Pitchfork", r["pitchfork_score"]),
        ("AllMusic", r["allmusic_score"]), ("Guardian", r["guardian_score"]),
    ):
        if val:
            score_chips.append({"label": label, "score": str(val), "url": review_search_urls[label]})
    if r["discogs_rating"]:
        score_chips.append({"label": "Discogs", "score": f"{float(r['discogs_rating']):.1f}/5",
                            "url": r["discogs_url"] or f"https://www.discogs.com/search/?q={search_term}"})
    if narrative and narrative.get("narrative_quality_score") is not None and reception:
        pass  # reception chips render in the reception panel

    result = {
        "status": "success",
        "album_id": album_id,
        "canonical_album_key": canon,
        "album_name": r["album_name"] or "Unknown Album",
        "artist_name": r["artist_name"] or "Unknown Artist",
        "image_url": r["image_url"],
        "release_year": r["release_year"],
        "label": r["label"],
        "album_description": r["album_description"],
        "personnel": r["personnel"],
        "macro_genre": r["macro_genre"],
        "derived_moods": [m for m in (r["derived_moods"] or []) if m] if r["derived_moods"] else [],
        "descriptive_tags": [t for t in (r["descriptive_tags"] or []) if t] if r["descriptive_tags"] else [],
        "score_chips": score_chips,
        "wikipedia_url": r["wikipedia_url"],
        "discogs_url": r["discogs_url"],
        "narrative": narrative,
        "reception": reception,
        "total_plays": None,
        "monthly_plays": None,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    logger.info("album page assembled for %s in %.0fms", album_id, (_time.monotonic() - t0) * 1000)
    _page_memory_cache[album_id] = (_time.monotonic(), result)
    if len(_page_memory_cache) > 200:
        _page_memory_cache.clear()
    return result


def _monotonic():
    import time as _t
    return _t.monotonic()


def fetch_album_narrative(album_id: str) -> dict:
    """Golden narrative row for an album — the one thing the crate doesn't hold client-side.
    Single joined read + memory cache; powers the soft-nav gatefold overlay (spec §3.2)."""
    import json as _json
    t0 = _monotonic()
    bq = bigquery.Client(project=PROJECT_ID)
    n_rows = list(bq.query(f"""
        SELECT n.background, n.sound_and_style, n.legacy, n.pull_quote, n.pull_quote_source,
               n.critical_reception, n.provenance, n.narrative_quality_score,
               k.canonical_album_key
        FROM (
          SELECT ANY_VALUE(COALESCE(NULLIF(a.canonical_album_key, ''),
            CONCAT(LOWER(TRIM(a.artist_name)), '::', LOWER(TRIM(a.album_name))))) AS canonical_album_key
          FROM `{PROJECT_ID}.{DATASET_V2}.user_saved_albums` a
          WHERE a.album_id = @album_id
        ) k
        LEFT JOIN `{PROJECT_ID}.{DATASET_V2}.album_narrative` n
          ON n.canonical_album_key = k.canonical_album_key
        ORDER BY n.generated_at DESC LIMIT 1
    """, job_config=bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("album_id", "STRING", album_id)])).result())
    if not n_rows or not n_rows[0]["canonical_album_key"]:
        logger.info("narrative lookup %s: album not found (%.0fms)", album_id, (_monotonic() - t0) * 1000)
        return {"status": "not_found", "narrative": None}
    canon = n_rows[0]["canonical_album_key"]

    cached = _narrative_memory_cache.get(canon)
    if cached and (_monotonic() - cached[0]) < PAGE_CACHE_TTL_SECONDS:
        narrative = cached[1]
        if narrative and isinstance(narrative.get("critical_reception"), str):
            try:
                narrative["critical_reception"] = _json.loads(narrative["critical_reception"])
            except (ValueError, TypeError):
                narrative["critical_reception"] = []
        logger.info("narrative cache hit %s (%.0fms)", canon, (_monotonic() - t0) * 1000)
        return {"status": "success", "narrative": narrative}

    r = n_rows[0]
    narrative = ({k: r[k] for k in ("background", "sound_and_style", "legacy", "pull_quote",
                                    "pull_quote_source", "critical_reception", "provenance",
                                    "narrative_quality_score")}
                 if (r["pull_quote"] or r["background"]) else None)
    if narrative and narrative.get("critical_reception"):
        try:
            narrative["critical_reception"] = _json.loads(narrative["critical_reception"])
        except (ValueError, TypeError):
            narrative["critical_reception"] = []
    _narrative_memory_cache[canon] = (_monotonic(), narrative)
    logger.info("narrative fetched %s (%.0fms)", canon, (_monotonic() - t0) * 1000)
    return {"status": "success", "narrative": narrative}
