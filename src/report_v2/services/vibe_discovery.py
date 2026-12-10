"""
SpinSleeve Vibe Discovery Service (`services/vibe_discovery.py`) — APP-19B Vibe Discovery.
------------------------------------------------------------------------------------------
Performs out-of-crate semantic vibe searches ("Beyond the Crate" 🔭) by combining:
  1. The Vibe Compiler (reused from APP-19 `vibe_llm.py`) to extract structured intent.
  2. LLM world-knowledge recall grounded by the user's taste fingerprint and owned exclusion set.
  3. Deterministic Spotify catalog resolution (`sp.search`) with fuzzy matching and deduplication.
  4. Caching via Cloud Datastore (`VibeSearchCache` keyed with `mode=discovery`), with
     speculative pre-warm (`VibeDiscoveryJob` records) and the 202 polling path.
  5. Lite gatefold notes (`VibeDiscoveryNotes`, 30d TTL) for discovered albums.

Key exports: vibe_discovery_search, get_discovery_notes, maybe_prewarm_discovery
"""
import os
import json
import time
import re
import threading
import difflib
import logging
from typing import Dict, Any, List, Tuple, Optional

import requests

from services.vibe_llm import (
    VibeLLMError, _extract_json, _PROVIDER_CALLERS, validate_compiler_intent,
    validate_rerank_output, _sanitize_payload, _llm_timeout, post_with_retry,
    _COMPILER_SYSTEM_PROMPT, _RERANK_SYSTEM_PROMPT, MISTRAL_API_URL, GEMINI_API_URL,
    DEFAULT_MISTRAL_COMPILER_MODEL, DEFAULT_GEMINI_MODEL
)
from services.catalog import fetch_user_album_data
from services.datastore import (
    get_vibe_search_from_datastore, save_vibe_search_to_datastore,
    get_vibe_discovery_job, save_vibe_discovery_job,
    get_vibe_discovery_notes, save_vibe_discovery_notes,
)

logger = logging.getLogger(__name__)

MAX_SUGGESTIONS = 15
MAX_RESOLVED = 12
MATCH_THRESHOLD = 0.60
YEAR_TOLERANCE = 2
REASON_CHARS = 80
MIN_RESULTS = 3          # APP-23 lever 3b: fewer grounded than this -> low_yield flag (partial results still returned)
PREWARM_DAILY_CAP = 400  # spec 6: per-instance daily pre-warm guard
JOB_PENDING_STALE_SECONDS = 30  # a pending job older than this is considered dead (Cloud Run throttling)

_prewarm_counter_lock = threading.Lock()
_prewarm_counter = {"date": "", "count": 0}
_UNIVERSE_RESOLVE_INDEX: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None


def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.environ.get(name, "")).strip())
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(str(os.environ.get(name, "")).strip())
    except (TypeError, ValueError):
        return default


def _max_suggestions() -> int:
    return max(5, min(20, _env_int("VIBE_DISCOVERY_MAX_SUGGESTIONS", MAX_SUGGESTIONS)))


def _max_resolved() -> int:
    return max(1, min(20, _env_int("VIBE_DISCOVERY_MAX_RESOLVED", MAX_RESOLVED)))


def _match_threshold() -> float:
    return max(0.30, min(0.95, _env_float("VIBE_DISCOVERY_MATCH_THRESHOLD", MATCH_THRESHOLD)))


def _prewarm_enabled() -> bool:
    return str(os.environ.get("VIBE_DISCOVERY_PREWARM", "1")).strip() != "0"


def _prewarm_daily_cap() -> int:
    return max(0, _env_int("VIBE_DISCOVERY_PREWARM_DAILY_CAP", PREWARM_DAILY_CAP))


def _recall_llm_timeout() -> float:
    override = str(os.environ.get("VIBE_DISCOVERY_LLM_TIMEOUT", "")).strip()
    if override:
        try:
            return max(1.0, min(60.0, float(override)))
        except ValueError:
            pass
    return _llm_timeout()

_DISCOVERY_SYSTEM_PROMPT = (
    "You are an expert vinyl record crate-digger and archivist with encyclopedic knowledge of global music "
    "across all genres, eras, labels, and hidden scenes. The user wants recommendations for albums that fit "
    "a specific vibe description but are NOT currently in their personal collection.\n\n"
    "Respond in STRICT JSON format with EXACTLY this structure:\n"
    "{\n"
    '  "suggestions": [\n'
    '    {"artist": "Artist Name", "album": "Album Name", "year": 1984, "reason": "Short fit description (max 80 chars)"}\n'
    "  ]\n"
    "}\n\n"
    "Rules:\n"
    "1. Suggest 10 to 15 real, published albums matching the vibe.\n"
    "2. Do NOT suggest any albums listed in the 'Albums the listener already owns' exclusion list.\n"
    "3. Keep reasons concise, punchy, and informative (under 80 characters).\n"
    "4. Ensure variety across artists, labels, and subgenres.\n"
    "5. Return ONLY valid JSON with no markdown formatting or extra text."
)


def _safe_str(val: Any) -> str:
    return str(val or "").strip()


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _clean_name(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _strip_noise(name: str) -> str:
    name = re.sub(r"\((?:[^)]*(?:remaster|deluxe|expanded|bonus|edition)[^)]*)\)", " ", name, flags=re.I)
    name = re.sub(r"\[(?:[^\]]*(?:remaster|deluxe|expanded|bonus|edition)[^\]]*)\]", " ", name, flags=re.I)
    name = re.sub(r"\b(?:remastered|remaster|deluxe|expanded|bonus tracks?)\b(?:\s+\d{4})?", " ", name, flags=re.I)
    return re.sub(r"\s+", " ", name).strip()


def _punct_free(name: str) -> str:
    return re.sub(r"[^\w\s]", "", name, flags=re.UNICODE).strip()


def _parse_year(value: Any) -> Optional[int]:
    try:
        year = int(str(value).strip()[:4])
    except (ValueError, TypeError):
        return None
    return year if 1900 <= year <= 2100 else None


def build_taste_fingerprint(albums: List[Dict[str, Any]]) -> Dict[str, Any]:
    artist_scores: Dict[str, float] = {}
    genre_counter: Dict[str, int] = {}
    decade_counter: Dict[str, int] = {}
    for a in albums:
        artist = _clean_name(a.get("artist_name") or a.get("album_artist_name"))
        if artist:
            artist_scores[artist] = artist_scores.get(artist, 0.0) + float(a.get("album_plays") or 0.0)
        genre = _safe_str(a.get("macro_genre"))
        if genre and genre != "Other / Unclassified":
            genre_counter[genre] = genre_counter.get(genre, 0) + 1
        year = _parse_year(a.get("release_year") or a.get("year"))
        if year:
            decade_counter[f"{(year // 10) * 10}s"] = decade_counter.get(f"{(year // 10) * 10}s", 0) + 1

    top_artists = [a for a, _ in sorted(artist_scores.items(), key=lambda kv: kv[1], reverse=True)[:15]]
    top_genres = [g for g, _ in sorted(genre_counter.items(), key=lambda kv: kv[1], reverse=True)[:8]]
    decades = [d for d, _ in sorted(decade_counter.items(), key=lambda kv: int(kv[0].replace("s", "")), reverse=True)]
    favourites = [_clean_name(a.get("album_name")) for a in
                  sorted(albums, key=lambda a: float(a.get("album_plays") or 0.0), reverse=True)[:5]]
    return {
        "top_artists": top_artists,
        "top_genres": top_genres,
        "decade_histogram": decades,
        "favourite_albums": [f for f in favourites if f],
    }


def build_owned_exclusion(albums: List[Dict[str, Any]]) -> Tuple[set, set]:
    pairs = set()
    for a in albums:
        artist = _clean_name(a.get("artist_name") or a.get("album_artist_name"))
        album = _clean_name(a.get("album_name"))
        if artist and album:
            pairs.add((artist, album))
    keys = {_clean_name(a.get("album_id")) for a in albums if a.get("album_id")}
    keys.discard("")
    return pairs, keys


def run_compiler_intent(provider: str, query: str) -> Dict[str, Any]:
    try:
        user_prompt = f"Vibe request: {query}\nLibrary scope: discovery\nTime horizon: all_time"
        raw = _PROVIDER_CALLERS[provider]("compiler", _COMPILER_SYSTEM_PROMPT, user_prompt)
        intent = validate_compiler_intent(raw)
        intent["mode"] = "vibe"
        return intent
    except Exception as e:
        logger.warning("Vibe discovery compiler failed: %s; using default intent", e)
        return {"clean_vibe_query": query, "macro_genres": [], "decade_range": None, "excluded_moods": [], "mode": "vibe"}


def _call_llm_recall(provider: str, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
    timeout = _recall_llm_timeout()
    if provider == "mistral":
        api_key = _safe_str(os.environ.get("MISTRAL_API_KEY"))
        if not api_key:
            raise VibeLLMError("MISTRAL_API_KEY not configured")
        model = _safe_str(os.environ.get("MISTRAL_COMPILER_MODEL")) or DEFAULT_MISTRAL_COMPILER_MODEL
        res = post_with_retry(
            MISTRAL_API_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.2,
                "max_tokens": 900,
                "response_format": {"type": "json_object"},
            },
            timeout=timeout,
        )
        if res.status_code != 200:
            raise VibeLLMError(f"Mistral HTTP {res.status_code}")
        content = res.json()["choices"][0]["message"]["content"]
    else:
        api_key = _safe_str(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        if not api_key:
            raise VibeLLMError("GEMINI_API_KEY not configured")
        model = _safe_str(os.environ.get("GEMINI_MODEL")) or DEFAULT_GEMINI_MODEL
        res = post_with_retry(
            GEMINI_API_URL.format(model=model),
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json={
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.2,
                    "maxOutputTokens": 900,
                },
            },
            timeout=timeout,
        )
        if res.status_code != 200:
            raise VibeLLMError(f"Gemini HTTP {res.status_code}")
        parts = res.json()["candidates"][0]["content"]["parts"]
        content = "".join(
            _safe_str(p.get("text")) for p in parts if isinstance(p, dict) and not p.get("thought")
        ).strip()
        if not content:
            raise VibeLLMError("Gemini returned no text content")
    return _extract_json(content)


def validate_suggestions(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    suggestions = data.get("suggestions")
    if not isinstance(suggestions, list):
        return []
    out = []
    for item in suggestions[:_max_suggestions()]:
        if not isinstance(item, dict):
            continue
        artist = _safe_str(item.get("artist"))
        album = _safe_str(item.get("album"))
        if not artist or not album:
            continue
        out.append({
            "artist": artist,
            "album": album,
            "year": _parse_year(item.get("year")),
            "reason": _safe_str(item.get("reason"))[:REASON_CHARS],
        })
    return out


def build_spotify_client():
    try:
        import spotipy
        from spotipy.oauth2 import SpotifyClientCredentials
        client = SpotifyClientCredentials()
        return spotipy.Spotify(client_credentials_manager=client, requests_timeout=10)
    except Exception as e:
        logger.warning("Spotify client credentials unavailable for discovery grounding: %s", e)
        return None


def _search_albums(sp, q: str, limit: int) -> List[Dict[str, Any]]:
    if not sp:
        return []
    try:
        return (sp.search(q=q, type="album", limit=limit).get("albums") or {}).get("items") or []
    except Exception:
        return []


def _candidate_hits(s: Dict[str, Any], sp) -> Tuple[List[Dict[str, Any]], str]:
    hits = _search_albums(sp, f"album:{s['album']} artist:{s['artist']}", 3)
    if hits:
        return hits, "album:artist"
    hits = _search_albums(sp, f"{s['album']} {s['artist']}", 3)
    if hits:
        return hits, "plain-text"
    return _search_albums(sp, f"artist:{s['artist']}", 30), "artist-discography"


def _universe_resolve_index() -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Lazily builds a normalized (artist, album) -> record index over the APP-22
    grounded universe (16k real albums). Used as an instant, free resolution cache
    ahead of Spotify; misses always fall through to Spotify (APP-23 lever 3)."""
    global _UNIVERSE_RESOLVE_INDEX
    if str(os.environ.get("VIBE_DISCOVERY_UNIVERSE_CACHE", "1")).strip() == "0":
        return {}  # kill switch: Spotify-only resolution
    if _UNIVERSE_RESOLVE_INDEX is None:
        try:
            from services.vibe_search import _load_universe_assets
            import services.vibe_search as _vs
            _load_universe_assets()
            idx: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for a in (_vs._UNIVERSE_CATALOG or []):
                ar = _punct_free(_strip_noise(_clean_name(_safe_str(a.get("album_artist_name", "")))))
                al = _punct_free(_strip_noise(_clean_name(_safe_str(a.get("album_name", "")))))
                if ar and al:
                    idx[(ar, al)] = a
            _UNIVERSE_RESOLVE_INDEX = idx
            logger.info("Universe resolve cache ready: %d albums", len(idx))
        except Exception as e:
            logger.warning("Universe resolve cache unavailable, Spotify-only resolution: %s", e)
            _UNIVERSE_RESOLVE_INDEX = {}
    return _UNIVERSE_RESOLVE_INDEX


def _universe_cache_hit(s: Dict[str, Any], want_artist: str, want_album: str) -> Optional[Dict[str, Any]]:
    """Returns a Spotify-shaped hit dict from the universe cache, or None to fall
    through to Spotify. Exact (artist, album) match first, then fuzzy album title
    under the same threshold and year tolerance the Spotify resolver applies."""
    idx = _universe_resolve_index()
    if not idx:
        return None
    rec = idx.get((want_artist, want_album))
    if rec is None:
        year = s.get("year")
        for (ar, al), a in idx.items():
            if ar != want_artist:
                continue
            if difflib.SequenceMatcher(None, want_album, al).ratio() < _match_threshold():
                continue
            y = _parse_year(a.get("release_year"))
            if year and y and abs(year - y) > YEAR_TOLERANCE:
                continue
            rec = a
            break
    if rec is None:
        return None
    album_id = _safe_str(rec.get("album_id"))
    if not album_id or not _safe_str(rec.get("album_image_url")):
        return None  # stale/incomplete record -> let Spotify resolve it
    artist = _safe_str(rec.get("album_artist_name", ""))
    year_val = _parse_year(rec.get("release_year"))
    return {
        "id": album_id,
        "name": _safe_str(rec.get("album_name", "")),
        "artists": [{"name": artist}],
        "release_date": str(year_val) if year_val else "",
        "images": [{"url": _safe_str(rec.get("album_image_url", ""))}] if rec.get("album_image_url") else [],
        "label": _safe_str(rec.get("album_label", rec.get("label", ""))),
        "total_tracks": _safe_int(rec.get("album_tracks_total", rec.get("total_tracks")), 0),
        "genres": rec.get("album_genres") or [],
    }


def _resolved_entry(hit: Dict[str, Any], sim: float, resolved_via: str,
                    s: Dict[str, Any]) -> Dict[str, Any]:
    album_id = _safe_str(hit.get("id"))
    images = hit.get("images") or []
    artist_name = _safe_str((hit.get("artists") or [{}])[0].get("name"))
    return {
        "resolved_via": resolved_via,
        "album_id": album_id,
        "album_name": _safe_str(hit.get("name")),
        "album_artist_name": artist_name,
        "artist_name": artist_name,
        "release_year": _parse_year(hit.get("release_date")),
        "album_image_url": images[0].get("url", "") if images else "",
        "album_url": f"https://open.spotify.com/album/{album_id}",
        "album_label": _safe_str(hit.get("label")),
        "album_tracks_total": _safe_int(hit.get("total_tracks"), 0),
        "album_genres": [g for g in (_safe_str(x) for x in (hit.get("genres") or [])) if g][:4],
        "llm_reason": s["reason"],
        "suggested": f"{s['artist']} - {s['album']}",
        "match_similarity": round(sim, 3),
        "is_discovery": True,
    }


def resolve_suggestions(suggestions: List[Dict[str, Any]], sp,
                        owned_pairs: set, owned_keys: set) -> List[Dict[str, Any]]:
    resolved = []
    seen_ids = set()
    for s in suggestions:
        want_artist = _punct_free(_strip_noise(_clean_name(s["artist"])))
        want_album = _punct_free(_strip_noise(_clean_name(s["album"])))

        # APP-23 lever 3: universe resolve cache first (free, instant); Spotify for misses
        uni_hit = None
        try:
            uni_hit = _universe_cache_hit(s, want_artist, want_album)
        except Exception as e:
            logger.warning("Universe cache lookup failed for %s: %s", s.get("album"), e)
        if uni_hit is not None:
            album_id = _safe_str(uni_hit.get("id"))
            if album_id and album_id not in seen_ids \
                    and (_clean_name(uni_hit.get("artists", [{}])[0].get("name") if uni_hit.get("artists") else ""),
                         _clean_name(uni_hit.get("name"))) not in owned_pairs \
                    and album_id not in owned_keys:
                seen_ids.add(album_id)
                resolved.append(_resolved_entry(uni_hit, 1.0, "universe-cache", s))
                if len(resolved) >= _max_resolved():
                    break
                continue

        if not sp:
            continue
        try:
            hits, resolved_via = _candidate_hits(s, sp)
        except Exception:
            continue
        if not hits:
            continue

        best = None
        for hit in hits:
            hit_artists = {_punct_free(_strip_noise(_clean_name(ar.get("name")))) for ar in hit.get("artists") or []}
            if want_artist not in hit_artists:
                continue
            hit_name = _punct_free(_strip_noise(_clean_name(hit.get("name"))))
            sim = difflib.SequenceMatcher(None, want_album, hit_name).ratio()
            hit_year = _parse_year(hit.get("release_date"))
            if sim < _match_threshold():
                continue
            if s["year"] and hit_year and abs(s["year"] - hit_year) > YEAR_TOLERANCE:
                continue
            if best is None or sim > best[0]:
                best = (sim, hit)
        if best is None:
            continue

        sim, hit = best
        album_id = _safe_str(hit.get("id"))
        if not album_id or album_id in seen_ids:
            continue
        hit_year = _parse_year(hit.get("release_date"))
        hit_pair = (_clean_name(hit.get("artists", [{}])[0].get("name") if hit.get("artists") else ""),
                    _clean_name(hit.get("name")))
        if hit_pair in owned_pairs or album_id in owned_keys:
            continue

        seen_ids.add(album_id)
        resolved.append(_resolved_entry(hit, sim, resolved_via, s))
        if len(resolved) >= _max_resolved():
            break
    return resolved


def discovery_job_key(user_id: str, query: str) -> str:
    """VibeDiscoveryJob key: user::LOWER(TRIM(q)) (spec 5)."""
    return f"{user_id}::{_safe_str(query).strip().lower()}"


def _discovery_worthy(intent: Optional[Dict[str, Any]]) -> bool:
    """Spec 6 rule 2: compiler intent flags discovery-worthiness; pure label/artist lookups do not qualify."""
    if not isinstance(intent, dict):
        return False
    clean_query = _safe_str(intent.get("clean_vibe_query"))
    if not clean_query:
        return False
    moods = intent.get("moods") or []
    expanded = intent.get("expanded_terms") or intent.get("llm_expanded_terms") or []
    genres = intent.get("macro_genres") or []
    return bool(moods) or len(expanded) >= 2 or bool(genres)


def _prewarm_under_cap() -> bool:
    today = time.strftime("%Y-%m-%d")
    with _prewarm_counter_lock:
        if _prewarm_counter["date"] != today:
            _prewarm_counter["date"] = today
            _prewarm_counter["count"] = 0
        return _prewarm_counter["count"] < _prewarm_daily_cap()


def _bump_prewarm_counter() -> None:
    today = time.strftime("%Y-%m-%d")
    with _prewarm_counter_lock:
        if _prewarm_counter["date"] != today:
            _prewarm_counter["date"] = today
            _prewarm_counter["count"] = 0
        _prewarm_counter["count"] += 1


def _compute_discovery_payload(user_id: str, query: str, resolved_provider: str,
                               rerank: int = 0, limit: int = 12,
                               precomputed_intent: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Runs the full recall -> resolve -> (optional) rerank pipeline. Never raises (spec 9)."""
    started = time.perf_counter()
    try:
        catalog_data = fetch_user_album_data(user_id)
        albums = catalog_data.get("albums", []) if isinstance(catalog_data, dict) else []
        fingerprint = build_taste_fingerprint(albums)
        owned_pairs, owned_keys = build_owned_exclusion(albums)

        intent = precomputed_intent if isinstance(precomputed_intent, dict) and precomputed_intent else \
            run_compiler_intent(resolved_provider, query)
        owned_sample = sorted(f"{a} :: {b}" for a, b in list(owned_pairs)[:40])
        user_prompt = (
            f"Vibe request: {query}\n"
            f"Compiled intent: {json.dumps(intent, ensure_ascii=False)}\n"
            f"Taste fingerprint: {json.dumps(fingerprint, ensure_ascii=False)}\n"
            f"Albums listener owns (do NOT suggest): {json.dumps(owned_sample, ensure_ascii=False)}"
        )

        raw_recall = _call_llm_recall(resolved_provider, _DISCOVERY_SYSTEM_PROMPT, user_prompt)
        suggestions = validate_suggestions(raw_recall)

        sp = build_spotify_client()
        resolved = resolve_suggestions(suggestions, sp, owned_pairs, owned_keys)

        # APP-23 lever 3b: graceful grounding decay — one broadened recall retry, then
        # return whatever grounded (partial beats empty); the hard floor only marks
        # low_yield for the UI banner instead of wiping results.
        if len(resolved) < MIN_RESULTS and suggestions:
            broadened = user_prompt + (
                "\nIMPORTANT: too few suggestions could be verified. Retry with "
                f"{_max_suggestions()} DIFFERENT, canonical, widely-available albums that best fit "
                "the vibe (well-known recordings resolve more reliably than obscurities)."
            )
            try:
                retry_raw = _call_llm_recall(resolved_provider, _DISCOVERY_SYSTEM_PROMPT, broadened)
                retry_suggestions = [s for s in validate_suggestions(retry_raw)
                                     if (s["artist"], s["album"]) not in {(x["artist"], x["album"]) for x in suggestions}]
                resolved.extend(resolve_suggestions(retry_suggestions, sp, owned_pairs, owned_keys))
                # dedupe by album_id, keep first occurrence order
                seen, deduped = set(), []
                for r in resolved:
                    if r["album_id"] in seen:
                        continue
                    seen.add(r["album_id"])
                    deduped.append(r)
                resolved = deduped
                suggestions = suggestions + retry_suggestions
            except Exception as e:
                logger.warning("Broadened recall retry failed (keeping partial results): %s", e)

        if rerank and resolved:
            resolved = _rerank_resolved(query, resolved, resolved_provider)

        elapsed = (time.perf_counter() - started) * 1000.0
        low_yield = len(resolved) < MIN_RESULTS
        payload = {
            "query": query,
            "engine": f"{resolved_provider}:discovery",
            "discovery": True,
            "detected_intent": intent,
            "suggested_count": len(suggestions),
            "resolved_count": len(resolved),
            "yield": round(len(resolved) / len(suggestions), 2) if suggestions else 0.0,
            "results": resolved[:limit],
            "low_yield": low_yield,
            "fallback": False,
            "cached": False,
            "latency_ms": round(elapsed, 0),
        }
        return _sanitize_payload(payload)
    except Exception as e:
        logger.error("[%s] Vibe discovery failed (%s): %s", user_id, type(e).__name__, e, exc_info=True)
        # APP-23 lever 1: a stale cached discovery beats the crate-fallback banner
        try:
            from services.vibe_llm import build_cache_key
            stale = get_vibe_search_from_datastore(
                user_id, build_cache_key(user_id, query, "discovery", "all_time",
                                         resolved_provider, mode="discovery"),
                allow_stale=True)
            if stale and isinstance(stale, dict) and stale.get("results"):
                logger.info("[%s] Vibe discovery served stale cache after failure", user_id)
                stale = dict(stale)
                stale["stale"] = True
                return _sanitize_payload(stale)
        except Exception as cache_err:
            logger.warning("[%s] Stale discovery cache fallback failed: %s", user_id, cache_err)
        elapsed = (time.perf_counter() - started) * 1000.0
        return _sanitize_payload({
            "query": query,
            "engine": f"{resolved_provider}:discovery",
            "discovery": True,
            "results_count": 0,
            "results": [],
            "crate_fallback": True,
            "banner": "🔍 Discovery unavailable — showing crate matches",
            "fallback": True,
            "error": str(e),
            "latency_ms": round(elapsed, 0),
        })


def _rerank_resolved(query: str, resolved: List[Dict[str, Any]], provider: str) -> List[Dict[str, Any]]:
    """Spec 4.4: Option-3 reranker over the resolved pool; failure keeps recall order (spec 9.3)."""
    try:
        caller = _PROVIDER_CALLERS[provider]
        rows = [{k: r[k] for k in ("album_id", "album_name", "artist_name", "release_year") if k in r}
                for r in resolved]
        valid_ids = {row["album_id"] for row in rows if row.get("album_id")}
        user_prompt = f"Vibe request: {query}\nCandidates:\n{json.dumps(rows, ensure_ascii=False)}"
        ranked = validate_rerank_output(caller("rerank", _RERANK_SYSTEM_PROMPT, user_prompt), valid_ids)
        if not ranked:
            return resolved
        by_id = {r["album_id"]: r for r in resolved}
        ordered, seen = [], set()
        for entry in ranked:
            item = dict(by_id[entry["album_id"]])
            item["llm_reason"] = entry["reason"]
            ordered.append(item)
            seen.add(entry["album_id"])
        ordered.extend(r for r in resolved if r["album_id"] not in seen)
        return ordered
    except Exception as e:
        logger.warning("Vibe discovery rerank failed (keeping recall order): %s", e)
        return resolved


def vibe_discovery_search(user_id: str, query: str, provider: str = "auto",
                          rerank: int = 0, limit: int = 12,
                          precomputed_intent: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Click-time entry point (spec 5): cache -> job record -> synchronous compute. Never raises."""
    query = _safe_str(query)
    if not query:
        return {"query": "", "engine": "discovery", "discovery": True, "results_count": 0, "results": []}

    from services.vibe_llm import resolve_provider_mode, build_cache_key
    resolved_provider, _ = resolve_provider_mode(provider, "compiler")
    cache_key = build_cache_key(user_id, query, "discovery", "all_time", resolved_provider, mode="discovery")
    job_key = discovery_job_key(user_id, query)

    cached = get_vibe_search_from_datastore(user_id, cache_key)
    if cached and isinstance(cached, dict):
        logger.info("[%s] Vibe discovery served from Datastore cache: %s", user_id, cache_key)
        return cached

    job = get_vibe_discovery_job(user_id, job_key)
    if job and job.get("status") == "done" and isinstance(job.get("payload"), dict):
        logger.info("[%s] Vibe discovery served from pre-warm job record: %s", user_id, job_key)
        return job["payload"]
    if job and job.get("status") == "pending":
        created_ts = job.get("created_ts")
        age = time.time() - created_ts.timestamp() if hasattr(created_ts, "timestamp") else 0.0
        if age < JOB_PENDING_STALE_SECONDS:
            return {"pending": True, "job_id": job_key, "discovery": True, "query": query}
        logger.info("[%s] Stale pending discovery job %s (age=%.0fs); recomputing synchronously",
                    user_id, job_key, age)

    payload = _compute_discovery_payload(user_id, query, resolved_provider,
                                         rerank=rerank, limit=limit,
                                         precomputed_intent=precomputed_intent)
    try:
        save_vibe_discovery_job(user_id, job_key, "done", payload=payload)
        save_vibe_search_to_datastore(user_id, cache_key, payload)
    except Exception as e:
        logger.warning("[%s] Vibe discovery cache/job write failed (serving payload anyway): %s", user_id, e)
    return payload


def maybe_prewarm_discovery(user_id: str, query: str, provider: str,
                            vibe_payload: Dict[str, Any]) -> None:
    """Spec 5-6: fire-and-forget pre-warm of discovery after a qualifying fresh vibe search."""
    try:
        if not _prewarm_enabled() or not _prewarm_under_cap():
            return
        if not isinstance(vibe_payload, dict) or vibe_payload.get("fallback") or vibe_payload.get("cached"):
            return
        intent = vibe_payload.get("detected_intent")
        if not _discovery_worthy(intent):
            return
        _bump_prewarm_counter()

        def _worker():
            try:
                job_key = discovery_job_key(user_id, query)
                save_vibe_discovery_job(user_id, job_key, "pending")
                payload = _compute_discovery_payload(user_id, query, provider,
                                                     precomputed_intent=intent)
                save_vibe_discovery_job(user_id, job_key, "done", payload=payload)
                from services.vibe_llm import build_cache_key
                cache_key = build_cache_key(user_id, query, "discovery", "all_time", provider, mode="discovery")
                save_vibe_search_to_datastore(user_id, cache_key, payload)
                logger.info("[%s] Vibe discovery pre-warm done (%s): suggested=%s resolved=%s",
                            user_id, provider, payload.get("suggested_count"), payload.get("resolved_count"))
            except Exception as e:
                logger.warning("[%s] Vibe discovery pre-warm thread failed (ignored): %s", user_id, e)

        threading.Thread(target=_worker, name="vibe-discovery-prewarm", daemon=True).start()
    except Exception as e:
        logger.debug("[%s] Vibe discovery pre-warm hook skipped: %s", user_id, e)


def get_discovery_notes(album_id: str, album_name: str, artist_name: str,
                        provider: str = "auto") -> Dict[str, Any]:
    """Spec 8 v1 lite gatefold: one-paragraph LLM summary, generated on first open, 30d TTL. Never raises."""
    album_id = _safe_str(album_id)
    if not album_id:
        return {"album_id": "", "notes": None}

    cached = get_vibe_discovery_notes(album_id)
    if cached:
        return {"album_id": album_id, "notes": cached, "cached": True}

    try:
        from services.vibe_llm import resolve_provider_mode
        resolved_provider, _ = resolve_provider_mode(provider, "compiler")
        system_prompt = (
            "You are a concise vinyl-liner-notes writer for a personal crate app. Write ONE paragraph "
            "(max 120 words) introducing the album for a collector: its style, era, and why it matters. "
            "Plain prose only, no markdown, no headings, no album or artist name repetition at the start."
        )
        user_prompt = f"Album: {album_name}\nArtist: {artist_name}"
        notes = _call_llm_text(resolved_provider, system_prompt, user_prompt)
        if not notes:
            return {"album_id": album_id, "notes": None}
        save_vibe_discovery_notes(album_id, notes)
        return {"album_id": album_id, "notes": notes, "cached": False}
    except Exception as e:
        logger.warning("Vibe discovery notes generation failed for %s: %s", album_id, e)
        return {"album_id": album_id, "notes": None}


def _call_llm_text(provider: str, system_prompt: str, user_prompt: str) -> str:
    """Plain-text LLM call (no JSON contract) for lite gatefold notes."""
    if provider == "mistral":
        api_key = _safe_str(os.environ.get("MISTRAL_API_KEY"))
        if not api_key:
            raise VibeLLMError("MISTRAL_API_KEY not configured")
        model = _safe_str(os.environ.get("MISTRAL_COMPILER_MODEL")) or DEFAULT_MISTRAL_COMPILER_MODEL
        res = post_with_retry(
            MISTRAL_API_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.4,
                "max_tokens": 400,
            },
            timeout=_recall_llm_timeout(),
        )
        if res.status_code != 200:
            raise VibeLLMError(f"Mistral HTTP {res.status_code}")
        return _safe_str(res.json()["choices"][0]["message"]["content"])

    api_key = _safe_str(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    if not api_key:
        raise VibeLLMError("GEMINI_API_KEY not configured")
    model = _safe_str(os.environ.get("GEMINI_MODEL")) or DEFAULT_GEMINI_MODEL
    res = post_with_retry(
        GEMINI_API_URL.format(model=model),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 400},
        },
        timeout=_recall_llm_timeout(),
    )
    if res.status_code != 200:
        raise VibeLLMError(f"Gemini HTTP {res.status_code}")
    parts = res.json()["candidates"][0]["content"]["parts"]
    return "".join(
        _safe_str(p.get("text")) for p in parts if isinstance(p, dict) and not p.get("thought")
    ).strip()
