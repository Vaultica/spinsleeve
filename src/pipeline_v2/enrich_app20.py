#!/usr/bin/env python3
"""
SpinSleeve APP-20 Deep Gatefold Enrichment — Stage R1 raw collectors (spec §4, §5).

Fetches Tier A sources per album and appends to new append-only raw tables:
  - enrichment_raw_wikipedia     (adds full-section payload columns, additive)
  - enrichment_raw_wikidata      (new: review score P444 + external IDs)
  - enrichment_raw_lastfm        (new: album wiki, artist bio, tags, listeners)
  - enrichment_raw_theaudiodb    (new: editorial description, moods, community score)
  - enrichment_raw_critiquebrainz(new: CC-licensed reviews keyed by MBID)

Run AFTER/ALONGSIDE enrich.py (APP-16) — reuses its candidate selection and
MusicBrainz fetcher for the ID-first MBID path. Test against the QA dataset via
BQ_DATASET env var. Provision schema once: python enrich_app20.py --setup-schema
"""

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime
from typing import Any, Dict, List, Optional

import requests
from google.cloud import bigquery

sys.path.insert(0, os.path.dirname(__file__))

from matching import match_candidates
from sync import compute_canonical_album_key

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("spinsleeve_enrichment_app20")

PROJECT_ID = os.environ.get("GCP_PROJECT", "secret-compass-181513")
DATASET_V2 = os.environ.get("BQ_DATASET", "spotify_v2")
EXTRACTOR_VERSION = "app20-1.0"

HEADERS = {"User-Agent": "SpinSleeveEnrichment/2.0 (serge.bouschet@gmail.com)"}
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")
TADB_API_KEY = os.environ.get("TADB_API_KEY", "2")  # TheAudioDB public test key

SECTION_MAP = [
    ("background", ("background", "history", "conception", "genesis")),
    ("recording_text", ("recording", "production", "writing and recording")),
    ("critical_reception_text", ("critical reception", "reception", "reviews", "accclaim", "acclaim")),
    ("legacy_text", ("legacy", "influence", "retrospective")),
]


# ---------------------------------------------------------------- collectors

def _get(url: str, params: Optional[dict] = None, headers: dict = HEADERS, timeout: int = 5) -> Optional[dict]:
    try:
        r = requests.get(url, params=params, headers=headers, timeout=timeout)
        if r.status_code == 429:
            time.sleep(1.5)
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        logger.debug("GET %s failed: %s", url, e)
        return None


def resolve_wikipedia_title(artist: str, album: str) -> tuple:
    """Same search logic as enrich.fetch_wikipedia_data but returns (title, match_meta)."""
    from enrich import clean_search_term  # reuse edition stripping

    q = f"{clean_search_term(artist)} {clean_search_term(album)} album"
    res = _get("https://en.wikipedia.org/w/api.php", {"action": "query", "list": "search", "srsearch": q, "format": "json"})
    matches = (res or {}).get("query", {}).get("search", [])
    if not matches:
        return None, {"match_status": "none", "match_score": 0.0, "top2": []}

    # Score on stripped titles ("Doll Creature (album)" → "Doll Creature"), keep raw for API calls
    cands = [
        {"artist": artist, "wiki_title": m["title"],
         "title": re.sub(r"\s*\([^)]*\)", "", m["title"]).strip()}
        for m in matches if "discography" not in m["title"].lower()
    ][:5]
    status, best, score, top2 = match_candidates(artist, album, cands)
    return (best or {}).get("wiki_title"), {"match_status": status, "match_score": score, "top2": top2}


def fetch_wikipedia_full_sections(artist: str, album: str) -> Dict[str, Any]:
    """Fetch full plaintext extract and split into APP-20 narrative sections."""
    title, meta = resolve_wikipedia_title(artist, album)
    data: Dict[str, Any] = {
        "wiki_title": title,
        "sections_json": None,
        "background": None,
        "recording_text": None,
        "critical_reception_text": None,
        "legacy_text": None,
        **meta,
    }
    if not title:
        return data

    res = _get("https://en.wikipedia.org/w/api.php", {
        "action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "format": "json"
    })
    pages = (res or {}).get("query", {}).get("pages", {})
    text = next(iter(pages.values()), {}).get("extract", "")
    if not text:
        return data

    # Split plaintext extract on "== Section ==" headings
    sections: Dict[str, str] = {}
    current = "lead"
    for line in text.splitlines():
        m = re.match(r"^==+\s*(.+?)\s*==+$", line.strip())
        if m:
            current = m.group(1)
            sections.setdefault(current, "")
        elif sections:
            sections[current] = (sections.get(current, "") + line).strip()

    picked: Dict[str, str] = {}
    for field, keys in SECTION_MAP:
        for name, body in sections.items():
            if name.lower() in keys and body:
                picked[field] = body[:4000]
                break
    data.update(picked)
    data["sections_json"] = json.dumps({k: v[:2000] for k, v in sections.items() if v})
    return data


def fetch_wikidata_album(wiki_title: Optional[str]) -> Dict[str, Any]:
    """Wikipedia page -> wikibase QID -> P444 review score + external ID claims."""
    data: Dict[str, Any] = {"wikidata_qid": None, "review_score": None, "review_score_source": None, "external_ids": None}
    if not wiki_title:
        return data

    res = _get("https://en.wikipedia.org/w/api.php", {
        "action": "query", "titles": wiki_title, "prop": "pageprops", "ppprop": "wikibase_item", "format": "json"
    })
    pages = (res or {}).get("query", {}).get("pages", {})
    qid = next(iter(pages.values()), {}).get("pageprops", {}).get("wikibase_item")
    if not qid:
        return data
    data["wikidata_qid"] = qid

    ent = _get("https://www.wikidata.org/w/api.php", {
        "action": "wbgetentities", "ids": qid, "props": "claims", "format": "json"
    })
    claims = ((ent or {}).get("entities", {}).get(qid, {}) or {}).get("claims", {})

    # P444 review score with referenced source
    for cl in claims.get("P444", []):
        if not isinstance(cl, dict):
            continue
        dv = ((cl.get("mainsnak") or {}).get("datavalue") or {})
        value = dv.get("value")
        amount = value.get("amount") if isinstance(value, dict) else value
        if amount:
            data["review_score"] = amount.lstrip("+")
            src = cl.get("references", [{}])[0].get("snaks", {})
            for prop_snaks in src.values():
                for snak in prop_snaks:
                    v = (snak.get("datavalue", {}) or {}).get("value", {})
                    title = v.get("title") if isinstance(v, dict) else str(v)
                    if title:
                        data["review_score_source"] = title
                        break
                if data["review_score_source"]:
                    break
            break

    # External IDs: P1712 Metacritic, P434 AllMusic artist, P1724 AllMusic album, P1953 Discogs artist
    ext = {}
    for prop, label in (("P1712", "metacritic"), ("P434", "allmusic_artist"), ("P1724", "allmusic_album"), ("P1953", "discogs_artist")):
        for cl in claims.get(prop, []):
            v = (cl.get("mainsnak", {}).get("datavalue", {}) or {}).get("value")
            if v:
                ext[label] = v
                break
    if ext:
        data["external_ids"] = json.dumps(ext)
    return data


def fetch_lastfm_album(artist: str, album: str, mbid: Optional[str] = None) -> Dict[str, Any]:
    """Last.fm album.getInfo (MBID-first) + artist.getInfo bio."""
    data: Dict[str, Any] = {"lastfm_url": None, "album_wiki": None, "artist_bio": None, "top_tags": None,
                            "listeners": None, "playcount": None}
    if not LASTFM_API_KEY:
        return data

    params = {"method": "album.getinfo", "api_key": LASTFM_API_KEY, "format": "json"}
    if mbid:
        params["mbid"] = mbid
    else:
        params.update({"artist": artist, "album": album})
    res = _get("https://ws.audioscrobbler.com/2.0/", params)
    al = (res or {}).get("album", {})
    if not isinstance(al, dict) or not al:
        return data  # API error payload ({"error": ..., "message": "..."} or empty)
    data["lastfm_url"] = al.get("url")
    wiki = al.get("wiki") or {}
    if isinstance(wiki, dict):
        wiki = wiki.get("content") or wiki.get("summary")
    if isinstance(wiki, str) and wiki:
        data["album_wiki"] = wiki[:4000]
    tags_raw = (al.get("tags", {}) or {}).get("tag", [])
    if isinstance(tags_raw, list):
        tags = [t.get("name") for t in tags_raw if isinstance(t, dict) and t.get("name")]
        if tags:
            data["top_tags"] = ", ".join(tags[:10])
        stats = al.get("stats", {}) or {}
        data["listeners"] = int(stats["listeners"]) if str(stats.get("listeners", "")).isdigit() else None
        data["playcount"] = int(stats["playcount"]) if str(stats.get("playcount", "")).isdigit() else None

    time.sleep(1.0)  # 1 rps
    a_res = _get("https://ws.audioscrobbler.com/2.0/", {
        "method": "artist.getinfo", "api_key": LASTFM_API_KEY, "artist": artist, "format": "json"
    })
    bio = (((a_res or {}).get("artist", {}) or {}).get("bio", {}) or {}).get("content") or {}
    if isinstance(bio, str) and bio:
        data["artist_bio"] = bio[:4000]
    return data


def fetch_theaudiodb_album(artist: str, album: str) -> Dict[str, Any]:
    """TheAudioDB searchalbum.php with shared matcher (ID path needs a TADB id we don't have)."""
    data: Dict[str, Any] = {"tadb_album_id": None, "tadb_description": None, "tadb_score": None,
                            "tadb_mood": None, "tadb_theme": None, "tadb_url": None}
    res = _get(f"https://www.theaudiodb.com/api/v1/json/{TADB_API_KEY}/searchalbum.php",
               {"a": artist, "t": album})
    albums = (res or {}).get("album") or []
    if not albums:
        return data
    cands = [{"artist": (a.get("strArtist") or ""), "title": (a.get("strAlbum") or ""), "_raw": a} for a in albums]
    status, best, score, top2 = match_candidates(artist, album, cands)
    data["match_status"], data["match_score"] = status, score
    if status != "search" or not best:
        data["top2"] = top2
        return data
    a = best["_raw"]
    data.update({
        "tadb_album_id": a.get("idAlbum"),
        "tadb_description": (a.get("strDescriptionEN") or "")[:4000] or None,
        "tadb_score": a.get("intScore"),
        "tadb_mood": a.get("strMood"),
        "tadb_theme": a.get("strTheme"),
        "tadb_url": f"https://www.theaudiodb.com/album/{a.get('idAlbum')}" if a.get("idAlbum") else None,
    })
    return data


def fetch_critiquebrainz_reviews(mbid: Optional[str]) -> Dict[str, Any]:
    """CC-licensed community reviews keyed by MusicBrainz release-group MBID (ID-first)."""
    data: Dict[str, Any] = {"cb_release_group_id": mbid, "reviews": None}
    if not mbid:
        return data
    res = _get(f"https://critiquebrainz.org/ws/1/release-group/{mbid}/reviews",
               {"limit": 5})
    reviews = []
    for r in (res or {}).get("results", []):
        body = r.get("text") or ""
        if body:
            reviews.append({
                "text": body[:2000],
                "rating": r.get("rating"),
                "license": ((r.get("license") or {}) or {}).get("id"),
                "author": ((r.get("user") or {}) or {}).get("display_name"),
                "url": f"https://critiquebrainz.org/release-group/{mbid}",
            })
    if reviews:
        data["reviews"] = json.dumps(reviews)
    return data


# ---------------------------------------------------------------- raw writers

RAW_TABLES = {
    "enrichment_raw_wikidata": """
        canonical_album_key STRING NOT NULL, fetched_at TIMESTAMP NOT NULL, extractor_version STRING,
        confidence_score FLOAT64, raw_payload JSON, match_status STRING, match_score FLOAT64,
        wikidata_qid STRING, review_score STRING, review_score_source STRING, external_ids STRING
    """,
    "enrichment_raw_lastfm": """
        canonical_album_key STRING NOT NULL, fetched_at TIMESTAMP NOT NULL, extractor_version STRING,
        confidence_score FLOAT64, raw_payload JSON, match_status STRING, match_score FLOAT64,
        lastfm_url STRING, album_wiki STRING, artist_bio STRING, top_tags STRING,
        listeners INT64, playcount INT64
    """,
    "enrichment_raw_theaudiodb": """
        canonical_album_key STRING NOT NULL, fetched_at TIMESTAMP NOT NULL, extractor_version STRING,
        confidence_score FLOAT64, raw_payload JSON, match_status STRING, match_score FLOAT64,
        tadb_album_id STRING, tadb_description STRING, tadb_score STRING, tadb_mood STRING,
        tadb_theme STRING, tadb_url STRING
    """,
    "enrichment_raw_critiquebrainz": """
        canonical_album_key STRING NOT NULL, fetched_at TIMESTAMP NOT NULL, extractor_version STRING,
        confidence_score FLOAT64, raw_payload JSON, match_status STRING, match_score FLOAT64,
        cb_release_group_id STRING, reviews STRING
    """,
}


def provision_schema(bq_client: bigquery.Client) -> None:
    for table, schema in RAW_TABLES.items():
        full = f"{PROJECT_ID}.{DATASET_V2}.{table}"
        sql = f"CREATE TABLE IF NOT EXISTS `{full}` ({schema}) PARTITION BY DATE(fetched_at) CLUSTER BY canonical_album_key;"
        bq_client.query(sql).result()
        logger.info("Ensured %s", full)
    # APP-20 full-section payloads: additive columns on the existing APP-16 table (spec §4.2)
    alter_wiki = f"""
    ALTER TABLE `{PROJECT_ID}.{DATASET_V2}.enrichment_raw_wikipedia`
    ADD COLUMN IF NOT EXISTS match_status STRING,
    ADD COLUMN IF NOT EXISTS match_score FLOAT64,
    ADD COLUMN IF NOT EXISTS wiki_title STRING,
    ADD COLUMN IF NOT EXISTS background STRING,
    ADD COLUMN IF NOT EXISTS recording_text STRING,
    ADD COLUMN IF NOT EXISTS critical_reception_text STRING,
    ADD COLUMN IF NOT EXISTS legacy_text STRING,
    ADD COLUMN IF NOT EXISTS sections_json STRING;
    """
    bq_client.query(alter_wiki).result()
    logger.info("Added APP-20 section columns to enrichment_raw_wikipedia")
    alter = f"""
    ALTER TABLE `{PROJECT_ID}.{DATASET_V2}.album_enriched_metadata`
    ADD COLUMN IF NOT EXISTS has_narrative BOOL;
    """
    bq_client.query(alter).result()
    logger.info("APP-20 raw tables + has_narrative column ready in %s.%s", PROJECT_ID, DATASET_V2)


# ---------------------------------------------------------------- batch runner

def latest_mbids(bq_client: bigquery.Client, keys: List[str]) -> Dict[str, str]:
    """ID-first: MB release-group ids already stored by APP-16."""
    if not keys:
        return {}
    q = f"""
    SELECT canonical_album_key, musicbrainz_release_id
    FROM (
      SELECT canonical_album_key, musicbrainz_release_id, fetched_at,
             ROW_NUMBER() OVER (PARTITION BY canonical_album_key ORDER BY fetched_at DESC) rn
      FROM `{PROJECT_ID}.{DATASET_V2}.enrichment_raw_musicbrainz`
      WHERE canonical_album_key IN UNNEST(@keys) AND musicbrainz_release_id IS NOT NULL
    ) WHERE rn = 1
    """
    try:
        cfg = bigquery.QueryJobConfig(query_parameters=[
            bigquery.ArrayQueryParameter("keys", "STRING", keys)])
        df = bq_client.query(q, job_config=cfg).to_dataframe()
        return dict(zip(df["canonical_album_key"], df["musicbrainz_release_id"]))
    except Exception as e:
        logger.warning("MBID lookup failed (%s); falling back to live MusicBrainz search.", e)
        return {}


def run(batch_size: int, dry_run: bool) -> int:
    from enrich import get_candidate_albums, fetch_musicbrainz_data  # reuse candidate selection + MB fetcher

    logger.info("=== APP-20 Stage R1: Tier A raw collectors → %s.%s ===", PROJECT_ID, DATASET_V2)
    bq = bigquery.Client(project=PROJECT_ID)

    df = get_candidate_albums(bq, batch_limit=batch_size, re_enrich=True)
    if df.empty:
        logger.info("No candidate albums. Done.")
        return 0

    keys = list(dict.fromkeys(df["canonical_album_key"].dropna().tolist()))
    mbids = latest_mbids(bq, keys)
    logger.info("Loaded %d candidates, %d known MBIDs.", len(df), len(mbids))

    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    rows: Dict[str, list] = {t: [] for t in RAW_TABLES}
    rows["enrichment_raw_wikipedia"] = []  # APP-16 table, gains APP-20 section columns

    for i, r in df.iterrows():
        artist, album = str(r["artist_name"]), str(r["album_name"])
        key = r["canonical_album_key"]
        logger.info("[%d/%d] %s — %s", i + 1, len(df), artist, album)
        mbid = mbids.get(key)
        if not mbid:
            mb = fetch_musicbrainz_data(artist, album)
            mbid = mb.get("musicbrainz_release_id")
            time.sleep(1.0)

        wiki = fetch_wikipedia_full_sections(artist, album)
        wikidata = fetch_wikidata_album(wiki.get("wiki_title"))
        time.sleep(1.0)  # wikipedia 1 rps between pages
        lastfm = fetch_lastfm_album(artist, album, mbid)
        tadb = fetch_theaudiodb_album(artist, album)
        cb = fetch_critiquebrainz_reviews(mbid)

        if wiki.get("wiki_title"):
            rows["enrichment_raw_wikipedia"].append({
                "canonical_album_key": key, "fetched_at": now, "extractor_version": EXTRACTOR_VERSION,
                "confidence_score": 0.95, "raw_payload": None,
                "match_status": wiki.get("match_status"), "match_score": wiki.get("match_score"),
                "wiki_title": wiki.get("wiki_title"), "background": wiki.get("background"),
                "recording_text": wiki.get("recording_text"),
                "critical_reception_text": wiki.get("critical_reception_text"),
                "legacy_text": wiki.get("legacy_text"), "sections_json": wiki.get("sections_json"),
            })
        if wikidata.get("wikidata_qid"):
            rows["enrichment_raw_wikidata"].append({
                "canonical_album_key": key, "fetched_at": now, "extractor_version": EXTRACTOR_VERSION,
                "confidence_score": 0.90, "raw_payload": None,
                "match_status": "id", "match_score": 1.0,
                **{k: wikidata.get(k) for k in ("wikidata_qid", "review_score", "review_score_source", "external_ids")},
            })
        if lastfm.get("album_wiki") or lastfm.get("lastfm_url"):
            rows["enrichment_raw_lastfm"].append({
                "canonical_album_key": key, "fetched_at": now, "extractor_version": EXTRACTOR_VERSION,
                "confidence_score": 0.85, "raw_payload": None,
                "match_status": "id" if mbid else "search", "match_score": 1.0 if mbid else 0.9,
                **{k: lastfm.get(k) for k in ("lastfm_url", "album_wiki", "artist_bio", "top_tags", "listeners", "playcount")},
            })
        if tadb.get("tadb_album_id"):
            rows["enrichment_raw_theaudiodb"].append({
                "canonical_album_key": key, "fetched_at": now, "extractor_version": EXTRACTOR_VERSION,
                "confidence_score": 0.85, "raw_payload": None,
                "match_status": tadb.get("match_status"), "match_score": tadb.get("match_score"),
                **{k: tadb.get(k) for k in ("tadb_album_id", "tadb_description", "tadb_score", "tadb_mood", "tadb_theme", "tadb_url")},
            })
        if cb.get("reviews"):
            rows["enrichment_raw_critiquebrainz"].append({
                "canonical_album_key": key, "fetched_at": now, "extractor_version": EXTRACTOR_VERSION,
                "confidence_score": 0.95, "raw_payload": None,
                "match_status": "id", "match_score": 1.0,
                **{k: cb.get(k) for k in ("cb_release_group_id", "reviews")},
            })

    if dry_run:
        counts = {t: len(v) for t, v in rows.items() if v}
        logger.info("[DRY RUN] Would append: %s", counts)
        return sum(counts.values())

    load_cfg = bigquery.LoadJobConfig(write_disposition=bigquery.WriteDisposition.WRITE_APPEND)
    for table, recs in rows.items():
        if not recs:
            continue
        full = f"{PROJECT_ID}.{DATASET_V2}.{table}"
        bq.load_table_from_json(recs, full, job_config=load_cfg).result()
        logger.info("Appended %d rows → %s", len(recs), full)
    return sum(len(v) for v in rows.values())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="APP-20 Stage R1 Tier A raw collectors")
    p.add_argument("--batch-size", "-b", type=int, default=50)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--setup-schema", action="store_true", help="Provision APP-20 raw tables + has_narrative column, then exit")
    args = p.parse_args()

    if args.setup_schema:
        provision_schema(bigquery.Client(project=PROJECT_ID))
    else:
        run(args.batch_size, args.dry_run)
