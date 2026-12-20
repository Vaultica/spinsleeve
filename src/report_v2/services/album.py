"""
SpinSleeve APP-20 Album Page Service (`services/album.py`)
----------------------------------------------------------
Data assembly for the full-page gatefold at /album/<album_id> (spec §3.2).
Route layer (routes/album.py) stays HTTP-only.
"""
import json
import logging
from datetime import datetime, timezone
from google.cloud import bigquery
from google.api_core.exceptions import NotFound

from app_config import PROJECT_ID, DATASET_V2, PROMPT_VERSION, logger

_narrative_memory_cache = {}  # (user_id, album_id) -> cache entry
_page_memory_cache = {}  # (user_id, album_id) -> cache entry
PAGE_CACHE_TTL_SECONDS = 300
MAX_ALBUM_QUERY_BYTES = 1024**3  # 1 GiB cap for album-page reads
_NARRATIVE_FIELDS = (
    "background", "sound_and_style", "legacy", "pull_quote", "pull_quote_source",
    "critical_reception", "provenance", "source_urls", "narrative_quality_score",
)


def _version(row):
    # A missing narrative is cacheable too; tie it to the current recipe.
    if not row or not row.get("prompt_version"):
        return (PROMPT_VERSION, None)
    return (row.get("prompt_version"), row.get("generated_at"))


def _cache_is_fresh(entry, now):
    # shortcut: same-version raw updates wait for TTL, <when to upgrade: use inputs_hash>
    return (
        isinstance(entry, dict)
        and now - entry.get("fetched_at", 0) < PAGE_CACHE_TTL_SECONDS
        and entry.get("version", (None, None))[0] == PROMPT_VERSION
    )


def _parse_narrative(row):
    if not row:
        return None
    row = dict(row)
    if not any(row.get(field) for field in ("background", "sound_and_style", "legacy", "pull_quote", "critical_reception")):
        return None
    narrative = {field: row.get(field) for field in _NARRATIVE_FIELDS}
    reception = narrative.get("critical_reception")
    if isinstance(reception, str):
        try:
            narrative["critical_reception"] = json.loads(reception) or []
        except (ValueError, TypeError):
            narrative["critical_reception"] = []
    return narrative


def _fetch_narrative_row(bq, canon):
    rows = list(bq.query(f"""
        SELECT * FROM `{PROJECT_ID}.{DATASET_V2}.album_narrative`
        WHERE canonical_album_key = @key
        ORDER BY generated_at DESC LIMIT 1
    """, job_config=bigquery.QueryJobConfig(
        maximum_bytes_billed=MAX_ALBUM_QUERY_BYTES,
        query_parameters=[bigquery.ScalarQueryParameter("key", "STRING", canon)])).result())
    return dict(rows[0]) if rows else None


def _fetch_album_label(bq, album_id, user_id):
    """Use the crate's deduplicated label only when the saved row has none."""
    try:
        rows = list(bq.query(f"""
            SELECT album_label FROM `{PROJECT_ID}.{DATASET_V2}.user_albums_features_table`
            WHERE user_id = @user_id AND album_id = @album_id
              AND album_label IS NOT NULL AND album_label != ''
            LIMIT 1
        """, job_config=bigquery.QueryJobConfig(
            maximum_bytes_billed=MAX_ALBUM_QUERY_BYTES,
            query_parameters=[
                bigquery.ScalarQueryParameter("album_id", "STRING", album_id),
                bigquery.ScalarQueryParameter("user_id", "STRING", user_id),
            ])).result())
    except NotFound:
        return None
    return rows[0]["album_label"] if rows else None


def fetch_album_page(album_id: str, user_id: str = None) -> dict:
    """Assembles everything the album page renders. Sections are independently
    nullable — templates hide empty ones (spec §3.2 'no empty sections')."""
    if not album_id:
        return {"status": "error", "message": "Missing album_id"}
    if not user_id:
        return {"status": "error", "message": "Missing user_id"}

    import time as _time
    t0 = _time.monotonic()
    page_cache_key = (user_id, album_id)
    cached = _page_memory_cache.get(page_cache_key)
    if isinstance(cached, dict) and cached.get("payload") and _cache_is_fresh(cached, _time.monotonic()):
        logger.info("album page cache hit %s", album_id)
        return cached["payload"]

    bq = bigquery.Client(project=PROJECT_ID)

    q = f"""
    SELECT
      ANY_VALUE(a.album_name) AS album_name,
      ANY_VALUE(a.artist_name) AS artist_name,
      ANY_VALUE(a.image_url) AS image_url,
      ANY_VALUE(a.release_year) AS release_year,
      MAX(NULLIF(a.label, '')) AS label,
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
      AND a.user_id = @user_id
    GROUP BY a.album_id
    """
    job = bq.query(q, job_config=bigquery.QueryJobConfig(
        maximum_bytes_billed=MAX_ALBUM_QUERY_BYTES,
        query_parameters=[
            bigquery.ScalarQueryParameter("album_id", "STRING", album_id),
            bigquery.ScalarQueryParameter("user_id", "STRING", user_id),
        ]))
    rows = list(job.result())
    if not rows:
        return {"status": "not_found", "message": f"Album {album_id} not in catalog"}

    r = rows[0]
    canon = r["canonical_album_key"]
    album_label = r["label"] or _fetch_album_label(bq, album_id, user_id)

    n_row = _fetch_narrative_row(bq, canon)
    narrative = _parse_narrative(n_row)
    version = _version(n_row)
    _narrative_memory_cache[page_cache_key] = {
        "fetched_at": _time.monotonic(),
        "version": version,
        "narrative": narrative,
    }

    # Listening history: plays per month (async endpoint, NOT in the page path —
    # this scans full playback_history and is too slow to block render)
    # total_plays now comes from the async endpoint too; page shows it when it arrives.

    reception = (narrative.get("critical_reception") or []) if narrative else []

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
        "label": album_label,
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
    _page_memory_cache[page_cache_key] = {
        "fetched_at": _time.monotonic(),
        "version": version,
        "payload": result,
    }
    if len(_page_memory_cache) > 200:
        _page_memory_cache.clear()
    return result


def _monotonic():
    import time as _t
    return _t.monotonic()


def fetch_album_narrative(album_id: str, user_id: str = None) -> dict:
    """Golden narrative row for an album — the one thing the crate doesn't hold client-side.
    Single joined read + memory cache; powers the soft-nav gatefold overlay (spec §3.2)."""
    if not album_id:
        return {"status": "error", "message": "Missing album_id"}
    if not user_id:
        return {"status": "error", "message": "Missing user_id"}
    cache_key = (user_id, album_id)
    cached = _narrative_memory_cache.get(cache_key)
    if _cache_is_fresh(cached, _monotonic()):
        logger.info("narrative cache hit %s", album_id)
        return {"status": "success", "narrative": cached.get("narrative")}

    # A refresh here must not leave the full-page payload stale.
    _page_memory_cache.pop(cache_key, None)
    t0 = _monotonic()
    bq = bigquery.Client(project=PROJECT_ID)
    n_rows = list(bq.query(f"""
        SELECT n.*, k.canonical_album_key AS album_key
        FROM (
          SELECT ANY_VALUE(COALESCE(NULLIF(a.canonical_album_key, ''),
            CONCAT(LOWER(TRIM(a.artist_name)), '::', LOWER(TRIM(a.album_name))))) AS canonical_album_key
          FROM `{PROJECT_ID}.{DATASET_V2}.user_saved_albums` a
          WHERE a.album_id = @album_id
            AND a.user_id = @user_id
        ) k
        LEFT JOIN `{PROJECT_ID}.{DATASET_V2}.album_narrative` n
          ON n.canonical_album_key = k.canonical_album_key
        ORDER BY n.generated_at DESC LIMIT 1
    """, job_config=bigquery.QueryJobConfig(
        maximum_bytes_billed=MAX_ALBUM_QUERY_BYTES,
        query_parameters=[
            bigquery.ScalarQueryParameter("album_id", "STRING", album_id),
            bigquery.ScalarQueryParameter("user_id", "STRING", user_id),
        ])).result())
    if not n_rows or not n_rows[0]["album_key"]:
        logger.info("narrative lookup %s: album not found (%.0fms)", album_id, (_monotonic() - t0) * 1000)
        return {"status": "not_found", "narrative": None}

    n_row = dict(n_rows[0])
    narrative = _parse_narrative(n_row)
    if len(_narrative_memory_cache) > 500:
        _narrative_memory_cache.clear()
    _narrative_memory_cache[cache_key] = {
        "fetched_at": _monotonic(),
        "version": _version(n_row),
        "narrative": narrative,
    }
    logger.info("narrative fetched %s (%.0fms)", album_id, (_monotonic() - t0) * 1000)
    return {"status": "success", "narrative": narrative}
