#!/usr/bin/env python3
"""
SpinSleeve Vibe Discovery Prototype Harness (APP-19B "Beyond the Crate")
-------------------------------------------------------------------------
Standalone prototype of the APP-19B discovery pipeline, for prompt & threshold
fine-tuning BEFORE any app integration (no routes, no Datastore, no cache kinds):

  1. Compiler (reuse)   : APP-19 Vibe Compiler intent via services/vibe_llm.py
  2. Recall (new prompt): LLM world-knowledge suggestions (10-15 x {artist, album, year, reason})
  3. Resolve (new)      : sp.search grounding per suggestion; artist equality +
                          difflib similarity >= threshold + year tolerance;
                          owned-album exclusion; dedupe by Spotify id
  4. Report             : yield metrics + resolved/discarded table for manual vibe-fit scoring

Taste fingerprint and owned-exclusion sample are built from the offline catalog
snapshot (scripts/.cache_vibe/catalog_cache.json) exactly as the app will build
them from the in-process catalog cache.

Usage:
  # Full discovery-oriented suite (mistral + gemini when keys are set):
  .venv/bin/python3 scripts/eval_vibe_discovery.py

  # Single query on one provider:
  .venv/bin/python3 scripts/eval_vibe_discovery.py --query "japanese city pop" --provider mistral

  # Recall only (no Spotify calls; pure LLM prompt inspection):
  .venv/bin/python3 scripts/eval_vibe_discovery.py --query "early 80s hardcore" --no-resolve

  # Keep owned albums instead of excluding them (debug the exclusion stage):
  .venv/bin/python3 scripts/eval_vibe_discovery.py --query "blue note hard bop" --include-owned

  # Skip the in-crate APP-19 baseline dig (discovery only):
  .venv/bin/python3 scripts/eval_vibe_discovery.py --query "..." --no-dig

  # Suites: vibe (default), targeted (exact-hit scoring), or both:
  .venv/bin/python3 scripts/eval_vibe_discovery.py --suite targeted
  .venv/bin/python3 scripts/eval_vibe_discovery.py --suite both

  # Persist the raw payload for cross-run comparisons:
  .venbin/python3 scripts/eval_vibe_discovery.py --query "..." --json out.json

  # Interactive mode:
  .venv/bin/python3 scripts/eval_vibe_discovery.py

Ground-truth scoring (PyYAML required locally: .venv/bin/pip install pyyaml):
  # Frozen query set: runs scripts/runs/gt-<provider>-<ts>.jsonl + .score.md
  .venv/bin/python3 scripts/eval_vibe_discovery.py --ground-truth scripts/ground_truth/vibe_queries.yaml

  # Emit vibe-judgment template CSV for Google Sheets grading (see YAML header):
  .venv/bin/python3 scripts/eval_vibe_discovery.py --ground-truth scripts/ground_truth/vibe_queries.yaml --emit-judgment template.csv

  # After grading: export CSV (keep header query_id,query,rank,artist,album,reason,grade,notes),
  # save as scripts/ground_truth/judged_<date>.csv; the harness auto-merges the newest one:
  .venv/bin/python3 scripts/eval_vibe_discovery.py --ground-truth scripts/ground_truth/vibe_queries.yaml

  # End-of-cycle holdout check (never inspected during tuning):
  .venv/bin/python3 scripts/eval_vibe_discovery.py --ground-truth scripts/ground_truth/vibe_queries.yaml --holdout

Environment:
  MISTRAL_API_KEY / GEMINI_API_KEY : LLM recall providers (at least one required)
  SPOTIPY_CLIENT_ID / SPOTIPY_CLIENT_SECRET : Spotify search grounding (unless --no-resolve)
  VIBE_DISCOVERY_MAX_SUGGESTIONS (15), VIBE_DISCOVERY_MAX_RESOLVED (12),
  VIBE_DISCOVERY_MATCH_THRESHOLD (0.60), VIBE_DISCOVERY_LLM_TIMEOUT (30s; recall
  generates ~900 tokens, so unlike the APP-19 compiler it needs its own generous
  budget — VIBE_LLM_TIMEOUT's 2.5-10s compiler clamp will time out)
"""
import os
import re
import sys
import json
import time
import difflib
import argparse
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache_vibe")
CATALOG_CACHE_FILE = os.path.join(CACHE_DIR, "catalog_cache.json")
RUNS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs")
GROUND_TRUTH_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ground_truth")
JUDGED_COLUMNS = ["query_id", "query", "rank", "artist", "album", "reason", "grade", "notes"]

MAX_SUGGESTIONS = int(os.environ.get("VIBE_DISCOVERY_MAX_SUGGESTIONS", "15"))
MAX_RESOLVED = int(os.environ.get("VIBE_DISCOVERY_MAX_RESOLVED", "12"))
MATCH_THRESHOLD = float(os.environ.get("VIBE_DISCOVERY_MATCH_THRESHOLD", "0.60"))
YEAR_TOLERANCE = 2
REASON_CHARS = 80

DISCOVERY_QUERIES = [
    "japanese city pop",
    "early 80s hardcore punk",
    "obscure 70s fusion spiritual jazz",
    "dreamy shoegaze from the 90s",
    "dusty 60s bossa nova on small labels",
    "hypnotic desert blues from Mali",
    "forgotten synth prog with tape textures",
    "sunny West Coast yacht rock deep cuts",
]

# Targeted lookups scored by EXACT-HIT (any expected substring in the suggested or
# resolved album names). Empty expectations are judged manually.
TARGETED_QUERIES = [
    ("talk talk album with butterflies on the cover", ["colour of spring"]),
    ("roxy music album where the band poses with a car", ["for your pleasure"]),
    ("pink floyd album with the prism on the cover", ["dark side of the moon"]),
    ("the smiths album with the butcher holding a slab of meat", ["meat is murder"]),
    ("blue note record with a blue frame cover, 50s hard bop", []),
    ("that 90s album with the crying children photo", []),
]

_DISCOVERY_SYSTEM_PROMPT = (
    "You are SpinSleeve's expert vinyl crate-digger with deep label, scene, and "
    "discography knowledge. A listener is hunting for real albums OUTSIDE their "
    "collection that match the vibe request. You receive the vibe request, the "
    "compiled vibe intent, a taste fingerprint of the listener's collection, and a "
    "sample of albums they already own. Suggest 10 to 15 REAL, widely-distributed "
    "albums (no bootlegs, white labels, region-locked exclusives, or compilations "
    "that do not exist). Respect the era range when given. Never suggest albums from "
    "the owned sample. "
    "First classify the request mode. TARGETED: the user names an artist, label, or "
    "describes a concrete artifact they half-remember (cover artwork, sleeve imagery "
    "like butterflies or a tree, a specific year, an exact title fragment). For "
    "TARGETED requests, literal attributes dominate: if an artist is named, list that "
    "artist's actual discography entries matching the described attribute before "
    "anything else; only then suggest other artists' albums whose concrete attribute "
    "matches (e.g. other famous butterfly covers). Do NOT substitute same-vibe albums "
    "from different artists while the named artist's catalog is unexhausted. VIBE: the "
    "user seeks a mood, genre, or scene. For VIBE requests, lean into the mood and "
    "sonic character over literal genre words, diversify across artists and labels, "
    "and stay inside the listener's taste neighborhood. "
    'Return strict JSON, no markdown: {"suggestions": [{"artist": str, "album": str, '
    '"year": integer or null, "reason": str under 80 characters}]}. Return ONLY the JSON object.'
)

_COMPILER_SYSTEM_PROMPT_DISCOVERY = (
    "You are the SpinSleeve Vibe Compiler for a personal vinyl crate app. "
    "Convert the user's free-text music request into strict JSON with EXACTLY these keys: "
    "macro_genres (array; empty if unclear), "
    "moods (array of lowercase mood adjectives), "
    "era_min (integer year or null), era_max (integer year or null), "
    "excluded_moods (array), "
    "expanded_terms (array of short search phrases), "
    'mode (string: "targeted" when the request names an artist or label or describes a '
    'concrete artifact like cover artwork, sleeve imagery, or a specific year; "vibe" '
    'otherwise), '
    "named_artists (array of artist names explicitly mentioned in the request; empty if none). "
    "Never invent album or artist names. Return ONLY the JSON object."
)

_TARGETED_HINT_RE = re.compile(
    r"\b(cover|sleeve|artwork|image|photo|picture|who (?:sang|made|recorded|did)|"
    r"which album|that album|the one with)\b", re.I)


def _looks_targeted(query: str) -> bool:
    """Heuristic fallback when the compiler omits the mode field."""
    return bool(_TARGETED_HINT_RE.search(query or ""))


# ---------------------------------------------------------------------------
# Catalog, fingerprint, owned exclusion (mirrors the app's in-process path)
# ---------------------------------------------------------------------------

def load_catalog(offline: bool = True) -> List[Dict[str, Any]]:
    """Loads the offline catalog snapshot (same file eval_vibe_llm.py reuses)."""
    if offline and os.path.exists(CATALOG_CACHE_FILE):
        with open(CATALOG_CACHE_FILE, "r", encoding="utf-8") as f:
            albums = json.load(f)
        if albums and len(albums) > 100:
            print(f"[✓] Loaded catalog snapshot: {len(albums)} albums from {CATALOG_CACHE_FILE}")
            return albums
    print(f"[!] Catalog snapshot missing or thin: {CATALOG_CACHE_FILE}")
    print("    Run first: .venv/bin/python3 scripts/eval_vibe_search.py --refresh-cache")
    sys.exit(1)


def _clean_name(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _strip_noise(name: str) -> str:
    """Removes remaster/deluxe/parenthetical noise before similarity scoring."""
    name = re.sub(r"\((?:[^)]*(?:remaster|deluxe|expanded|bonus|edition)[^)]*)\)", " ", name, flags=re.I)
    name = re.sub(r"\[(?:[^\]]*(?:remaster|deluxe|expanded|bonus|edition)[^\]]*)\]", " ", name, flags=re.I)
    name = re.sub(r"\b(?:remastered|remaster|deluxe|expanded|bonus tracks?)\b(?:\s+\d{4})?", " ", name, flags=re.I)
    return re.sub(r"\s+", " ", name).strip()


def _punct_free(name: str) -> str:
    return re.sub(r"[^\w\s]", "", name, flags=re.UNICODE).strip()


def build_taste_fingerprint(albums: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Builds the APP-19B taste fingerprint from the catalog snapshot (pure in-memory,
    no BigQuery): top 15 artists by play score, top 8 macro genres, decade histogram,
    5 favourite album names."""
    artist_scores: Dict[str, float] = {}
    genre_counter: Dict[str, int] = {}
    decade_counter: Dict[str, int] = {}
    for a in albums:
        artist = _clean_name(a.get("artist_name") or a.get("album_artist_name"))
        if artist:
            artist_scores[artist] = artist_scores.get(artist, 0.0) + float(a.get("album_plays") or 0.0)
        genre = str(a.get("macro_genre") or "").strip()
        if genre and genre != "Other / Unclassified":
            genre_counter[genre] = genre_counter.get(genre, 0) + 1
        year = _parse_year(a.get("release_year") or a.get("year"))
        if year:
            decade_counter[f"{(year // 10) * 10}s"] = decade_counter.get(f"{(year // 10) * 10}s", 0) + 1

    top_artists = [a for a, _ in sorted(artist_scores.items(), key=lambda kv: kv[1], reverse=True)[:15]]
    top_genres = [g for g, _ in sorted(genre_counter.items(), key=lambda kv: kv[1], reverse=True)[:8]]
    decades = [d for d, _ in sorted(decade_counter.items(), key=lambda kv: _decade_sort(kv[0]), reverse=True)]
    favourites = [_clean_name(a.get("album_name")) for a in
                  sorted(albums, key=lambda a: float(a.get("album_plays") or 0.0), reverse=True)[:5]]
    return {
        "top_artists": top_artists,
        "top_genres": top_genres,
        "decade_histogram": decades,
        "favourite_albums": [f for f in favourites if f],
    }


def _decade_sort(label: str) -> int:
    try:
        return int(label.replace("s", ""))
    except ValueError:
        return 0


def _parse_year(value: Any) -> Optional[int]:
    try:
        year = int(str(value).strip()[:4])
    except (ValueError, TypeError):
        return None
    return year if 1900 <= year <= 2100 else None


def build_owned_exclusion(albums: List[Dict[str, Any]]) -> Tuple[set, set]:
    """Returns (owned name pairs, owned canonical keys). The snapshot is the user's
    crate, so every album counts as known-to-the-user for prototype purposes."""
    pairs = set()
    for a in albums:
        artist = _clean_name(a.get("artist_name") or a.get("album_artist_name"))
        album = _clean_name(a.get("album_name"))
        if artist and album:
            pairs.add((artist, album))
    keys = {_clean_name(a.get("key")) for a in albums if a.get("key")}
    keys.discard("")
    return pairs, keys


# ---------------------------------------------------------------------------
# LLM stages: compiler (reused from APP-19) + recall (new APP-19B prompt)
# ---------------------------------------------------------------------------

def run_compiler(provider: str, query: str) -> Dict[str, Any]:
    """Runs the Vibe Compiler with discovery extensions: mode + named_artists.
    kind='rerank' only selects the larger token budget (same default model)."""
    from services.vibe_llm import _PROVIDER_CALLERS, validate_compiler_intent
    user_prompt = f"Vibe request: {query}\nLibrary scope: discovery\nTime horizon: all_time"
    raw = _PROVIDER_CALLERS[provider]("rerank", _COMPILER_SYSTEM_PROMPT_DISCOVERY, user_prompt)
    intent = validate_compiler_intent(raw)
    mode = str(raw.get("mode") or "").strip().lower()
    if mode not in ("targeted", "vibe"):
        mode = "targeted" if _looks_targeted(query) else "vibe"
    named = []
    for a in (raw.get("named_artists") or [])[:5]:
        artist = str(a or "").strip()
        if artist:
            named.append(artist)
    intent["mode"] = mode
    intent["named_artists"] = named
    print(f"   [Compiler intent: {json.dumps(intent, ensure_ascii=False)}]")
    return intent


def _recall_timeout() -> float:
    """Recall needs its own generous timeout: ~900 output tokens vs the compiler's
    ~150, so the APP-19 VIBE_LLM_TIMEOUT clamp (2.5-10s) reliably times out."""
    timeout = float(os.environ.get("VIBE_DISCOVERY_LLM_TIMEOUT", "30"))
    return max(1.0, min(120.0, timeout))


def _call_llm_recall(provider: str, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
    """Recall LLM adapter mirroring vibe_llm's provider calls, with the discovery
    budget (max_tokens 900). Kept local so the app service stays untouched."""
    import requests
    from services.vibe_llm import (
        VibeLLMError, _extract_json,
        MISTRAL_API_URL, GEMINI_API_URL,
        DEFAULT_MISTRAL_COMPILER_MODEL, DEFAULT_GEMINI_MODEL,
    )
    timeout = _recall_timeout()
    if provider == "mistral":
        api_key = os.environ.get("MISTRAL_API_KEY", "").strip()
        if not api_key:
            raise VibeLLMError("MISTRAL_API_KEY not configured")
        model = os.environ.get("MISTRAL_COMPILER_MODEL", DEFAULT_MISTRAL_COMPILER_MODEL)
        res = requests.post(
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
            raise VibeLLMError(f"Mistral HTTP {res.status_code}: {str(res.text)[:300]}")
        content = res.json()["choices"][0]["message"]["content"]
    else:
        api_key = os.environ.get("GEMINI_API_KEY", os.environ.get("GOOGLE_API_KEY", "")).strip()
        if not api_key:
            raise VibeLLMError("GEMINI_API_KEY not configured")
        model = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        res = requests.post(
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
            raise VibeLLMError(f"Gemini HTTP {res.status_code}: {str(res.text)[:300]}")
        parts = res.json()["candidates"][0]["content"]["parts"]
        content = "".join(
            str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought")
        ).strip()
        if not content:
            raise VibeLLMError("Gemini returned no text content")
    return _extract_json(content)


def validate_suggestions(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Validates and clamps the recall JSON: artist+album required, year optional,
    reason capped. Malformed entries are dropped, never fatal."""
    suggestions = data.get("suggestions")
    if not isinstance(suggestions, list):
        raise ValueError("recall field 'suggestions' must be an array")
    out = []
    for item in suggestions[:MAX_SUGGESTIONS]:
        if not isinstance(item, dict):
            continue
        artist = str(item.get("artist") or "").strip()
        album = str(item.get("album") or "").strip()
        if not artist or not album:
            continue
        out.append({
            "artist": artist,
            "album": album,
            "year": _parse_year(item.get("year")),
            "reason": str(item.get("reason") or "").strip()[:REASON_CHARS],
        })
    return out


def fetch_artist_discography(sp, artist: str, limit: int = 50) -> List[Dict[str, Any]]:
    """Deterministic grounding for targeted queries: the artist's real Spotify
    albums, so recall selects from verified titles instead of world knowledge."""
    if sp is None:
        return []
    try:
        items = (sp.search(q=f"artist:{artist}", type="album", limit=limit).get("albums") or {}).get("items") or []
    except Exception:
        return []
    out = []
    for it in items:
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        out.append({
            "artist": (it.get("artists") or [{}])[0].get("name", artist),
            "album": name,
            "year": _parse_year(it.get("release_date")),
        })
    return out[:30]


def build_recall_prompts(query: str, intent: Dict[str, Any], fingerprint: Dict[str, Any],
                         owned_sample: List[str], discography: Dict[str, List[Dict[str, Any]]]
                         ) -> Tuple[str, str]:
    """Assembles the recall (system, user) prompt pair; discography only injected
    for targeted queries."""
    system_prompt = _DISCOVERY_SYSTEM_PROMPT
    if discography:
        system_prompt += (" A VERIFIED DISCOGRAPHY is provided in the user message: select "
                          "suggestions primarily from those real titles, prioritizing the "
                          "ones matching the described concrete attribute.")
    user_prompt = (
        f"Vibe request: {query}\n"
        f"Request mode: {intent.get('mode', 'vibe')}\n"
        f"Compiled intent: {json.dumps({k: v for k, v in intent.items() if k != 'named_artists'}, ensure_ascii=False)}\n"
        f"Listener taste fingerprint: {json.dumps(fingerprint, ensure_ascii=False)}\n"
        f"Albums the listener already owns (do NOT suggest these): {json.dumps(owned_sample, ensure_ascii=False)}"
    )
    if discography:
        user_prompt += f"\nVerified Spotify discography: {json.dumps(discography, ensure_ascii=False)}"
    return system_prompt, user_prompt


def run_recall(provider: str, query: str, intent: Dict[str, Any],
               fingerprint: Dict[str, Any], owned_pairs: set,
               samples: int = 1, sp=None) -> List[Dict[str, Any]]:
    """Stage 2: LLM world-knowledge recall grounded by fingerprint + owned sample.
    Targeted queries additionally ground the prompt with the named artists' real
    Spotify discographies. With samples > 1, unions and dedupes N independent
    recall passes for higher coverage."""
    owned_sample = sorted(f"{a} :: {b}" for a, b in list(owned_pairs)[:40])
    discography: Dict[str, List[Dict[str, Any]]] = {}
    if intent.get("mode") == "targeted":
        for artist in intent.get("named_artists", []):
            albums = fetch_artist_discography(sp, artist)
            if albums:
                discography[artist] = albums
        if intent.get("named_artists") and not discography:
            print("   [!] Targeted query but no discography resolved; falling back to vibe recall")
    system_prompt, user_prompt = build_recall_prompts(
        query, intent, fingerprint, owned_sample, discography)
    seen = set()
    all_suggestions: List[Dict[str, Any]] = []
    for _ in range(max(1, samples)):
        try:
            data = _call_llm_recall(provider, system_prompt, user_prompt)
        except Exception as e:
            if not all_suggestions:
                raise
            print(f"   [!] Recall sample failed ({e}); continuing with {len(all_suggestions)} unioned")
            continue
        for s in validate_suggestions(data):
            key = (_clean_name(s["artist"]), _clean_name(s["album"]))
            if key in seen:
                continue
            seen.add(key)
            all_suggestions.append(s)
    return all_suggestions[:MAX_SUGGESTIONS * max(1, samples)]


# ---------------------------------------------------------------------------
# Stage 3: Spotify resolution (deterministic grounding, anti-hallucination)
# ---------------------------------------------------------------------------

def build_spotify_client():
    """Client-credentials spotipy client for album search grounding."""
    try:
        import spotipy
        from spotipy.oauth2 import SpotifyClientCredentials
    except ImportError as e:
        raise RuntimeError(f"spotipy unavailable: {e}")
    client = SpotifyClientCredentials()
    return spotipy.Spotify(client_credentials_manager=client, requests_timeout=10)


def _search_albums(sp, q: str, limit: int) -> List[Dict[str, Any]]:
    try:
        return (sp.search(q=q, type="album", limit=limit).get("albums") or {}).get("items") or []
    except Exception as e:
        raise RuntimeError(f"search_error ({type(e).__name__})") from e


def _candidate_hits(s: Dict[str, Any], sp) -> Tuple[List[Dict[str, Any]], str]:
    """Fallback chain mirroring routes/crate.py's save-album resolution: strict
    field-filtered query, then plain text, then the artist's discography scored
    locally (handles long/descriptive titles the strict index misses)."""
    hits = _search_albums(sp, f"album:{s['album']} artist:{s['artist']}", 3)
    if hits:
        return hits, "album:artist"
    hits = _search_albums(sp, f"{s['album']} {s['artist']}", 3)
    if hits:
        return hits, "plain-text"
    return _search_albums(sp, f"artist:{s['artist']}", 50), "artist-discography"


def resolve_suggestions(suggestions: List[Dict[str, Any]], sp,
                        owned_pairs: set, owned_keys: set,
                        include_owned: bool = False) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Resolves each suggestion to a real Spotify album via a three-attempt search
    chain. Artist equality is required, album-name similarity >= MATCH_THRESHOLD,
    year within +/-2 when both known. Non-qualifying suggestions are discarded
    with an explicit reason."""
    resolved: List[Dict[str, Any]] = []
    discarded: List[Dict[str, Any]] = []
    seen_ids = set()
    for s in suggestions:
        if not isinstance(s, dict) or not s.get("artist") or not s.get("album"):
            continue
        try:
            hits, resolved_via = _candidate_hits(s, sp)
        except RuntimeError:
            discarded.append(dict(s, status="search_error"))
            continue
        if not hits:
            discarded.append(dict(s, status="no_search_results"))
            continue

        want_artist = _punct_free(_strip_noise(_clean_name(s["artist"])))
        want_album = _punct_free(_strip_noise(_clean_name(s["album"])))
        best = None
        for hit in hits:
            hit_artists = {_punct_free(_strip_noise(_clean_name(ar.get("name")))) for ar in hit.get("artists") or []}
            if want_artist not in hit_artists:
                continue
            hit_name = _punct_free(_strip_noise(_clean_name(hit.get("name"))))
            sim = difflib.SequenceMatcher(None, want_album, hit_name).ratio()
            hit_year = _parse_year(hit.get("release_date"))
            if sim < MATCH_THRESHOLD:
                continue
            if s["year"] and hit_year and abs(s["year"] - hit_year) > YEAR_TOLERANCE:
                continue
            if best is None or sim > best[0]:
                best = (sim, hit)
        if best is None:
            discarded.append(dict(s, status="no_qualifying_match"))
            continue

        sim, hit = best
        album_id = str(hit.get("id") or "").strip()
        if not album_id:
            discarded.append(dict(s, status="missing_spotify_id"))
            continue
        if album_id in seen_ids:
            discarded.append(dict(s, status="duplicate"))
            continue
        hit_year = _parse_year(hit.get("release_date"))
        hit_pair = (_clean_name(hit.get("artists", [{}])[0].get("name") if hit.get("artists") else ""),
                    _clean_name(hit.get("name")))
        owned_by_key = _clean_name(f"{hit_pair[0]}::{hit_pair[1]}") in owned_keys
        if not include_owned and (hit_pair in owned_pairs or owned_by_key):
            discarded.append(dict(s, status="owned"))
            continue

        seen_ids.add(album_id)
        images = hit.get("images") or []
        resolved.append({
            "resolved_via": resolved_via,
            "album_id": album_id,
            "album_name": hit.get("name", ""),
            "artist_name": (hit.get("artists") or [{}])[0].get("name", ""),
            "release_year": hit_year,
            "album_image_url": images[0].get("url", "") if images else "",
            "album_url": f"https://open.spotify.com/album/{album_id}",
            "llm_reason": s["reason"],
            "suggested": f"{s['artist']} - {s['album']} ({s['year'] or '?'})",
            "match_similarity": round(sim, 3),
            "is_discovery": True,
        })
        if len(resolved) >= MAX_RESOLVED:
            break
    return resolved, discarded


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _osc_link(url: str, text: str) -> str:
    """Wraps text in an OSC 8 terminal hyperlink (rendered as plain text where
    unsupported). Input text is expected pre-padded so column alignment survives."""
    return f"\033]8;;{url}\007{text}\033]8;;\007"


def display_results(query: str, provider: str, suggestions: List[Dict[str, Any]],
                    resolved: List[Dict[str, Any]], discarded: List[Dict[str, Any]],
                    timings: Dict[str, float]):
    suggested_count = len(suggestions)
    resolved_count = len(resolved)
    yield_ratio = round(resolved_count / suggested_count, 2) if suggested_count else 0.0
    print(f"\n{'='*118}")
    print(f"🔎 DISCOVERY: \"{query}\"  [{provider}]  "
          f"suggested={suggested_count} resolved={resolved_count} yield={yield_ratio:.2f}  "
          f"compile={timings.get('compile_ms', 0):.0f}ms recall={timings.get('recall_ms', 0):.0f}ms "
          f"resolve={timings.get('resolve_ms', 0):.0f}ms")
    print(f"{'='*118}")
    print(f"{'#':<4} {'Sim':<6} {'Year':<5} {'Artist - Album (resolved, linked)':<44} {'Why (LLM)'}")
    print("─" * 118)
    for i, r in enumerate(resolved, 1):
        artist_album = f"{r['artist_name']} - {r['album_name']}"
        if len(artist_album) > 42:
            artist_album = artist_album[:40] + ".."
        album_cell = _osc_link(r["album_url"], artist_album.ljust(44))
        print(f"{i:<4} {r['match_similarity']:<6.2f} {str(r.get('release_year') or '—')[:4]:<5} "
              f"{album_cell} {r['llm_reason']}")
    if discarded:
        print(f"\n   Discarded suggestions ({len(discarded)}):")
        for d in discarded:
            print(f"   ✗ {d['artist']} - {d['album']} ({d.get('year') or '?'}) — {d['status']}")
    if resolved:
        print(f"\n   Spotify links (click to assess):")
        for i, r in enumerate(resolved, 1):
            print(f"   {i}. {r['album_url']}  ({r['artist_name']} - {r['album_name']}) via {r.get('resolved_via', '?')}")
    print("─" * 118)


# ---------------------------------------------------------------------------
# Stage 0 (baseline): the in-crate APP-19 dig, for side-by-side comparison
# ---------------------------------------------------------------------------

def patch_catalog_fetchers() -> None:
    """Patches services.catalog fetchers with the local snapshot (same pattern as
    eval_vibe_llm.py) so the in-crate dig reads the same crate as discovery —
    no BigQuery at prototype time."""
    with open(CATALOG_CACHE_FILE, "r", encoding="utf-8") as f:
        albums = json.load(f)
    albums = [dict(a, album_id=a.get("album_id") or a.get("key") or "") for a in albums]

    from services import catalog
    catalog.fetch_user_album_data = lambda user_id, force_refresh=False: {
        "albums": albums, "top_genres": [], "kpis": {}
    }
    catalog.fetch_unowned_album_data = lambda user_id, horizon="all": []


def run_dig(user_id: str, query: str, provider: str, dig_top_k: int) -> Optional[Dict[str, Any]]:
    """Runs the real APP-19 in-crate vibe search (compiler mode) as the baseline."""
    try:
        from services.vibe_llm import llm_vibe_search
        from services.vibe_search import warmup_vibe_engine
        warmup_vibe_engine()
        started = time.perf_counter()
        payload = llm_vibe_search(
            user_id, query, scope="saved", horizon="all_time",
            provider=provider, mode="compiler", top_k=dig_top_k,
        )
        payload["dig_latency_ms"] = round((time.perf_counter() - started) * 1000, 0)
        return payload
    except Exception as e:
        print(f"   [!] In-crate dig unavailable ({type(e).__name__}: {e}); showing discovery only")
        return None


def display_dig_results(query: str, payload: Dict[str, Any]):
    """Renders the in-crate dig baseline next to the discovery table."""
    engine = payload.get("engine", "heuristic")
    latency = payload.get("dig_latency_ms", 0)
    fallback = bool(payload.get("fallback"))
    print(f"\n💿 IN-CRATE DIG (APP-19 baseline): \"{query}\"  [{engine}]  "
          f"{len(payload.get('results', []))} results in {latency:.0f}ms"
          f"{', FALLBACK' if fallback else ''}")
    print(f"{'#':<4} {'Year':<5} {'Genre':<20} {'Plays':<7} {'Artist - Album (in crate, linked)'}")
    print("─" * 118)
    for i, r in enumerate(payload.get("results", []), 1):
        artist = r.get("album_artist_name", r.get("artist_name", "?"))
        artist_album = f"{artist} - {r.get('album_name', '?')}"
        if len(artist_album) > 60:
            artist_album = artist_album[:58] + ".."
        album_url = safe_url(r)
        album_cell = _osc_link(album_url, artist_album) if album_url else artist_album
        year = str(r.get("release_year") or r.get("year") or "—")[:4]
        genre = str(r.get("macro_genre") or "—")[:19]
        plays = r.get("album_plays", r.get("total_plays", r.get("normalized_play_score", 0)))
        try:
            plays_str = f"{float(plays):.0f}"
        except (TypeError, ValueError):
            plays_str = "0"
        print(f"{i:<4} {year:<5} {genre:<20} {plays_str:<7} {album_cell}")
    print("─" * 118)


def safe_url(row: Dict[str, Any]) -> str:
    url = str(row.get("album_url") or "")
    return url if url.startswith("http") else ""


def build_payload(query: str, provider: str, suggestions: List[Dict[str, Any]],
                  resolved: List[Dict[str, Any]], discarded: List[Dict[str, Any]],
                  timings: Dict[str, float], dig_payload: Optional[Dict[str, Any]] = None,
                  intent: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    suggested_count = len(suggestions)
    resolved_count = len(resolved)
    payload = {
        "query": query,
        "engine": f"{provider}:discovery",
        "discovery": True,
        "mode": intent.get("mode", "vibe") if intent else "vibe",
        "named_artists": intent.get("named_artists", []) if intent else [],
        "suggested_count": suggested_count,
        "resolved_count": resolved_count,
        "yield": round(resolved_count / suggested_count, 2) if suggested_count else 0.0,
        "suggestions": suggestions,
        "results": resolved,
        "discarded": discarded,
        "timings_ms": {k: round(v, 0) for k, v in timings.items()},
    }
    if dig_payload is not None:
        payload["dig"] = {
            "engine": dig_payload.get("engine"),
            "fallback": dig_payload.get("fallback", False),
            "results_count": dig_payload.get("results_count", 0),
            "latency_ms": dig_payload.get("dig_latency_ms"),
            "top": [
                {
                    "album_id": r.get("album_id"),
                    "artist": r.get("album_artist_name", r.get("artist_name")),
                    "album": r.get("album_name"),
                    "year": r.get("release_year", r.get("year")),
                    "macro_genre": r.get("macro_genre"),
                    "album_url": safe_url(r),
                }
                for r in dig_payload.get("results", [])
            ],
        }
    return payload


def evaluate_query(query: str, provider: str, albums: List[Dict[str, Any]],
                   fingerprint: Dict[str, Any], owned_pairs: set, owned_keys: set,
                   sp, include_owned: bool, do_resolve: bool, json_path: Optional[str],
                   user_id: str = "sergebou", with_dig: bool = True, dig_top_k: int = 8,
                   samples: int = 1):
    print(f"\n🪙 QUERY: \"{query}\"")
    timings: Dict[str, float] = {}

    started = time.perf_counter()
    intent = run_compiler(provider, query)
    timings["compile_ms"] = (time.perf_counter() - started) * 1000

    started = time.perf_counter()
    try:
        suggestions = run_recall(provider, query, intent, fingerprint, owned_pairs,
                                 samples=samples, sp=sp)
    except Exception as e:
        timings["recall_ms"] = (time.perf_counter() - started) * 1000
        print(f"   [!] Recall failed after {timings['recall_ms']:.0f}ms: {e}")
        print("       (recall emits ~900 tokens; give it room with "
              "VIBE_DISCOVERY_LLM_TIMEOUT=60, or try --provider gemini)")
        return None
    timings["recall_ms"] = (time.perf_counter() - started) * 1000
    print(f"   [Recall: {len(suggestions)} suggestions in {timings['recall_ms']:.0f}ms]")

    resolved, discarded = [], []
    if do_resolve:
        started = time.perf_counter()
        resolved, discarded = resolve_suggestions(suggestions, sp, owned_pairs, owned_keys,
                                                  include_owned=include_owned)
        timings["resolve_ms"] = (time.perf_counter() - started) * 1000
    else:
        discarded = [dict(s, status="resolve_skipped") for s in suggestions]
        resolved = []

    display_results(query, provider, suggestions, resolved, discarded, timings)

    dig_payload = None
    if with_dig:
        dig_payload = run_dig(user_id, query, provider, dig_top_k)
        if dig_payload:
            display_dig_results(query, dig_payload)
            print(f"\n   ➕ Enrichment: {len(resolved)} albums beyond the crate "
                  f"on top of {dig_payload.get('results_count', 0)} in-crate matches "
                  f"(discovered albums are guaranteed NOT in the crate)")

    payload = build_payload(query, provider, suggestions, resolved, discarded, timings,
                            dig_payload=dig_payload, intent=intent)
    if json_path:
        with open(json_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return payload


def run_suite(queries: List[Tuple[str, str]], **kwargs):
    for label, q in queries:
        print(f"\n>>> [{label}]")
        evaluate_query(q, **kwargs)


def _suggested_names(payload: Dict[str, Any]) -> List[str]:
    """All album names the LLM proposed, raw or resolved, lowercased."""
    names = [str(s.get("album") or "").lower() for s in payload.get("suggestions", [])]
    names += [str(r.get("album_name") or "").lower() for r in payload.get("results", [])]
    return [n for n in names if n]


def run_targeted_suite(queries: List[Tuple[str, List[str]]], **kwargs):
    """Runs targeted lookups and scores them by exact-hit, not vibe fit."""
    rows = []
    for i, (q, expect) in enumerate(queries, 1):
        print(f"\n>>> [Targeted {i}]")
        payload = evaluate_query(q, **kwargs)
        rows.append((q, expect, payload))

    print("\n" + "=" * 118)
    print("🎯 TARGETED-QUERY SCORING (exact-hit standard — different metric than vibe discovery yield)")
    print("=" * 118)
    print(f"{'Query':<52} {'Mode':<9} {'Hit':<4} {'Yield':<6} {'Expectation'}")
    print("─" * 118)
    for q, expect, p in rows:
        if p is None:
            print(f"{q[:50]:<52} {'—':<9} {'ERR':<4} {'—':<6} recall failed")
            continue
        names = _suggested_names(p)
        matched = [e for e in expect if any(e in n for n in names)]
        hit = ("✓" if matched else "✗") if expect else "?"
        note = ", ".join(matched) if matched else ("; ".join(expect) if expect else "manual judgment")
        print(f"{q[:50]:<52} {p.get('mode', '?'):<9} {hit:<4} {p.get('yield', 0):<6.2f} {note}")
    scored = [(q, e, p) for q, e, p in rows if p is not None and e]
    if scored:
        hits = sum(1 for _, e, p in scored
                   if any(x in n for x in e for n in _suggested_names(p)))
        print(f"\n   Exact-hit rate: {hits}/{len(scored)} queries with known expectations")
    print("─" * 118)


def interactive_loop(**kwargs):
    print("\n" + "=" * 90)
    print("🎧 SpinSleeve Vibe Discovery Studio (APP-19B prototype)")
    print("   Ask what to hunt for OUTSIDE the crate. ('q' or Ctrl+C to exit)")
    print("=" * 90)
    while True:
        try:
            print("\n" + "─" * 90)
            user_input = input("Beyond-the-crate vibe > ").strip()
            if not user_input:
                continue
            if user_input.lower() in ("q", "quit", "exit"):
                print("\n[✓] Exiting discovery studio. Goodbye!")
                break
            evaluate_query(user_input, **kwargs)
        except (KeyboardInterrupt, EOFError):
            print("\n\n[✓] Session terminated. Goodbye!")
            break


# ---------------------------------------------------------------------------
# Ground-truth scoring (frozen YAML set + judged CSV merge)
# ---------------------------------------------------------------------------

def load_ground_truth(path: str) -> Dict[str, Any]:
    """Loads the frozen ground-truth YAML (PyYAML is a local dev-only dependency;
    the deployed app image never imports this script)."""
    try:
        import yaml
    except ImportError:
        print("[!] PyYAML required for ground-truth files. Install locally:")
        print("    .venv/bin/pip install pyyaml")
        sys.exit(1)
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict) or not data.get("queries"):
        print(f"[!] Ground-truth file has no 'queries': {path}")
        sys.exit(1)
    return data


def _suggestion_rank(payload: Dict[str, Any], expected: List[str]) -> Optional[int]:
    """1-based rank of the first suggestion (raw or resolved) matching any expected
    substring, in served order. None = no hit."""
    ordered = [str(s.get("album") or "") for s in payload.get("suggestions", [])]
    ordered += [str(r.get("album_name") or "") for r in payload.get("results", [])]
    for i, name in enumerate(ordered, 1):
        if any(e in name.lower() for e in expected):
            return i
    return None


def _violations(payload: Dict[str, Any], forbidden: List[str]) -> List[str]:
    """Forbidden substrings found in suggested album names or reasons."""
    if not forbidden:
        return []
    texts = [str(s.get("album") or "") + " | " + str(s.get("reason") or "")
             for s in payload.get("suggestions", [])]
    return [f for f in forbidden
            if any(f in t.lower() for t in texts)]


def load_judged(path: str) -> Dict[str, Dict[int, int]]:
    """Parses a judged_*.csv (G-Sheet export) into {query_id: {rank: grade}}."""
    import csv
    out: Dict[str, Dict[int, int]] = {}
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            qid = str(row.get("query_id") or "").strip()
            try:
                rank = int(float(row.get("rank")))
            except (TypeError, ValueError):
                continue
            try:
                grade = int(float(str(row.get("grade") or "").strip()))
            except (TypeError, ValueError):
                continue  # unjudged row
            if qid:
                out.setdefault(qid, {})[rank] = max(0, min(2, grade))
    return out


def load_latest_judged() -> Optional[str]:
    """Newest judged_*.csv in the ground-truth dir, or None."""
    import glob
    candidates = sorted(glob.glob(os.path.join(GROUND_TRUTH_DIR, "judged_*.csv")))
    return candidates[-1] if candidates else None


def vibe_score(grades: Dict[int, int], top_k: int = 10) -> Optional[float]:
    """score@k for a judged query: (2s + 0.5*1s) / n_judged, over the top-k rows."""
    judged = {r: g for r, g in grades.items() if r <= top_k}
    if not judged:
        return None
    return round(sum(2 if g == 2 else 0.5 if g == 1 else 0.0 for g in judged.values()) / len(judged), 3)


def emit_judgment_template(rows: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
                           path: str) -> None:
    """Writes the G-Sheet grading template: top-10 suggestions per vibe query, grade
    column blank. Import into Sheets, grade, export as CSV with the SAME header."""
    import csv
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(JUDGED_COLUMNS)
        for qd, payload in rows:
            if qd.get("mode", "vibe") != "vibe" or payload is None:
                continue
            for i, s in enumerate(payload.get("suggestions", [])[:10], 1):
                w.writerow([qd["id"], qd["query"], i, s.get("artist", ""),
                            s.get("album", ""), s.get("reason", ""), "", ""])
    print(f"[✓] Judgment template written: {path} (import into Google Sheets, grade, export CSV)")


def score_run(rows: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]],
              judged_path: Optional[str]) -> str:
    """Builds the Markdown scoring report: auto-scored targeted metrics + system
    metrics per query, and merged human vibe scores when a judged CSV exists."""
    judged = load_judged(judged_path) if judged_path else {}
    lines = [
        f"# Ground-truth scoring run — judged source: {judged_path or 'none (vibe queries ungraded)'}",
        "",
        "| id | query | mode | routed | hit | MRR | yield | vibe score@10 | violations |",
        "| :-- | :-- | :-- | :-- | :-- | ---: | ---: | ---: | :-- |",
    ]
    targeted = vibe = 0
    hits = 0
    mrr_sum = 0.0
    vibe_scores = []
    routed_ok = 0
    for qd, p in rows:
        qid, mode = qd["id"], qd.get("mode", "vibe")
        if p is None:
            lines.append(f"| {qid} | {qd['query']} | {mode} | — | ERR | — | — | — | recall failed |")
            continue
        expected = qd.get("expected_any") or []
        forbidden = qd.get("forbidden_any") or []
        viol = ", ".join(_violations(p, forbidden)) or "—"
        yield_v = p.get("yield", 0.0)
        if mode == "targeted":
            targeted += 1
            routed = p.get("mode") == "targeted"
            routed_ok += 1 if routed else 0
            rank = _suggestion_rank(p, expected) if expected else None
            hit = "✓" if rank else ("—" if not expected else "✗")
            if rank:
                hits += 1
                mrr_sum += 1.0 / rank
            lines.append(f"| {qid} | {qd['query']} | {mode} | {'✓' if routed else '✗'} | {hit} | "
                         f"{(1.0/rank if rank else 0):.2f} | {yield_v:.2f} | — | {viol} |")
        else:
            vibe += 1
            score = vibe_score(judged.get(qid, {})) if judged else None
            if score is not None:
                vibe_scores.append(score)
            lines.append(f"| {qid} | {qd['query']} | {mode} | — | — | — | {yield_v:.2f} | "
                         f"{score if score is not None else 'ungraded'} | {viol} |")
    lines.append("")
    lines.append(f"**Aggregates:** targeted {hits}/{targeted} exact-hit, "
                 f"MRR {mrr_sum/targeted:.2f}, routing {routed_ok}/{targeted}"
                 if targeted else "**Aggregates:** no targeted queries")
    if vibe_scores:
        lines[-1] += f", vibe score@10 {sum(vibe_scores)/len(vibe_scores):.2f} (n={len(vibe_scores)} judged)"
    elif vibe:
        lines[-1] += f", {vibe} vibe queries ungraded (emit template, grade, re-run)"
    return "\n".join(lines) + "\n"


def run_ground_truth(args, kwargs_base: Dict[str, Any]):
    """Runs the frozen ground-truth set (or holdout), archives the run JSONL in
    runs/, scores it, and writes the .score.md report alongside."""
    gt = load_ground_truth(args.ground_truth)
    queries = gt.get("holdout", []) if args.holdout else gt.get("queries", [])
    if not queries:
        print("[!] No queries in selected set")
        sys.exit(1)

    provider, _ = resolve_provider_mode(args.provider, None)
    ts = time.strftime("%Y%m%d-%H%M%S")
    label = "holdout" if args.holdout else "gt"
    json_path = args.json_path or os.path.join(RUNS_DIR, f"{label}-{provider}-{ts}.jsonl")
    os.makedirs(RUNS_DIR, exist_ok=True)

    kwargs = dict(kwargs_base)
    kwargs["json_path"] = json_path
    rows = []
    for qd in queries:
        print(f"\n>>> [{qd['id']}] {qd['query']}")
        payload = evaluate_query(qd["query"], **kwargs)
        rows.append((qd, payload))

    judged_path = args.judged or load_latest_judged()
    report = score_run(rows, judged_path)
    report_path = os.path.splitext(json_path)[0] + ".score.md"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report)
    print("\n" + "=" * 118)
    print(report)
    print(f"[✓] Run archived: {json_path}")
    print(f"[✓] Report: {report_path}")
    if args.emit_judgment:
        emit_judgment_template(rows, args.emit_judgment)


def run_production_dig(provider_arg: str, query: str, albums: List[Dict[str, Any]],
                       rerank: int = 1, limit: int = 12) -> List[Dict[str, Any]]:
    """APP-22 A/B: runs the EXACT spinsleeve.cc dig pipeline — the production
    `services.vibe_discovery` module (compiler intent -> APP-21 recall prompt ->
    production resolver -> production reranker), with the offline catalog snapshot
    standing in for fetch_user_album_data. Mirrors routes/crate.py vibe-discovery
    (limit=12, rerank=1)."""
    import services.vibe_discovery as vd
    from services.vibe_llm import resolve_provider_mode
    provider, _ = resolve_provider_mode(provider_arg, "compiler")
    if not provider:
        raise SystemExit("No LLM provider available (set MISTRAL_API_KEY or GEMINI_API_KEY)")
    fingerprint = vd.build_taste_fingerprint(albums)
    owned_pairs, owned_keys = vd.build_owned_exclusion(albums)
    intent = vd.run_compiler_intent(provider, query)
    owned_sample = sorted(f"{a} :: {b}" for a, b in list(owned_pairs)[:40])
    user_prompt = (
        f"Vibe request: {query}\n"
        f"Compiled intent: {json.dumps(intent, ensure_ascii=False)}\n"
        f"Taste fingerprint: {json.dumps(fingerprint, ensure_ascii=False)}\n"
        f"Albums listener owns (do NOT suggest): {json.dumps(owned_sample, ensure_ascii=False)}"
    )
    raw_recall = vd._call_llm_recall(provider, vd._DISCOVERY_SYSTEM_PROMPT, user_prompt)
    suggestions = vd.validate_suggestions(raw_recall)
    print(f"  [production] intent={intent.get('mode', '?')} | "
          f"{len(suggestions)} suggestions recalled")
    sp = vd.build_spotify_client()
    resolved = vd.resolve_suggestions(suggestions, sp, owned_pairs, owned_keys)
    print(f"  [production] grounded {len(resolved)}/{len(suggestions)} suggestions")
    if rerank and resolved:
        resolved = vd._rerank_resolved(query, resolved, provider)
    return resolved[:limit]


def main():
    parser = argparse.ArgumentParser(description="APP-19B Vibe Discovery prototype harness")
    parser.add_argument("--query", "-q", help="Single query instead of the discovery suite")
    parser.add_argument("--production", action="store_true",
                        help="Run the EXACT spinsleeve.cc dig pipeline (services/vibe_discovery: "
                             "APP-21 recall prompt + production resolver + rerank=1) with the "
                             "offline catalog snapshot. Use with --query.")
    parser.add_argument("--provider", "-p", default="auto", help="auto|mistral|gemini")
    parser.add_argument("--no-resolve", action="store_true", help="Skip Spotify grounding; recall only")
    parser.add_argument("--include-owned", action="store_true", help="Do not exclude owned albums")
    parser.add_argument("--json", dest="json_path", help="Append JSONL payloads to this file")
    parser.add_argument("--user", "-u", default="sergebou", help="User id for the in-crate dig baseline")
    parser.add_argument("--no-dig", action="store_true", help="Skip the in-crate APP-19 baseline dig")
    parser.add_argument("--dig-top-k", type=int, default=8, help="Results to show from the in-crate dig")
    parser.add_argument("--samples", type=int, default=1,
                        help="Independent recall passes unioned for higher suggestion coverage")
    parser.add_argument("--suite", default="both", choices=["vibe", "targeted", "both"],
                        help="Which built-in suite to run in non-interactive single-query mode")
    parser.add_argument("--ground-truth", dest="ground_truth",
                        help="Frozen ground-truth YAML (default: scripts/ground_truth/vibe_queries.yaml)")
    parser.add_argument("--holdout", action="store_true", help="Run the holdout set instead of the main queries")
    parser.add_argument("--judged", dest="judged", help="judged_*.csv to merge (default: newest in scripts/ground_truth/)")
    parser.add_argument("--emit-judgment", dest="emit_judgment",
                        help="Write the vibe-judgment template CSV for Google Sheets grading")
    args = parser.parse_args()

    print("[*] Initializing SpinSleeve Vibe Discovery prototype...")
    albums = load_catalog(offline=True)
    fingerprint = build_taste_fingerprint(albums)
    owned_pairs, owned_keys = build_owned_exclusion(albums)
    print(f"   [Fingerprint: artists={len(fingerprint['top_artists'])} "
          f"genres={len(fingerprint['top_genres'])} decades={len(fingerprint['decade_histogram'])} | "
          f"owned pairs={len(owned_pairs)}]")

    from services.vibe_llm import resolve_provider_mode
    provider, _ = resolve_provider_mode(args.provider, None)
    if provider is None:
        print("[!] Provider resolved to heuristic; discovery recall needs mistral or gemini (API key env).")
        sys.exit(1)
    print(f"   [Provider: {provider} | resolve={'on' if not args.no_resolve else 'off'} "
          f"| threshold={MATCH_THRESHOLD} | max_suggestions={MAX_SUGGESTIONS} | max_resolved={MAX_RESOLVED}]")

    sp = None
    if not args.no_resolve:
        try:
            sp = build_spotify_client()
            print("   [✓] Spotify client-credentials client ready")
        except Exception as e:
            print(f"[!] Spotify grounding unavailable ({e}); falling back to --no-resolve.")
            args.no_resolve = True

    if not args.no_dig:
        try:
            patch_catalog_fetchers()
            print("   [✓] In-crate dig baseline enabled (catalog patched to local snapshot)")
        except Exception as e:
            print(f"[!] Dig baseline unavailable ({e}); continuing with discovery only")
            args.no_dig = True

    kwargs_base = dict(
        provider=provider, albums=albums, fingerprint=fingerprint,
        owned_pairs=owned_pairs, owned_keys=owned_keys, sp=sp,
        include_owned=args.include_owned, do_resolve=not args.no_resolve,
        json_path=args.json_path,
        user_id=args.user, with_dig=not args.no_dig, dig_top_k=args.dig_top_k,
        samples=max(1, args.samples),
    )

    if args.ground_truth:
        run_ground_truth(args, kwargs_base)
        return

    if args.query:
        if args.production:
            resolved = run_production_dig(args.provider, args.query, albums)
            print(f"\n  Production dig results for \"{args.query}\":")
            for r in resolved:
                print(f"  {r.get('album_artist_name','?')} - {r.get('album_name','?')} "
                      f"({r.get('release_year') or '?'})  why: {r.get('llm_reason') or '-'}  "
                      f"[sim {r.get('match_similarity')}]")
            return
        evaluate_query(args.query, **kwargs_base)
        return

    ts = time.strftime("%Y%m%d-%H%M%S")
    kwargs_base["json_path"] = args.json_path or os.path.join(
        RUNS_DIR, f"{args.suite}-{provider}-{ts}.jsonl")
    os.makedirs(RUNS_DIR, exist_ok=True)
    print(f"[*] Run archived: {kwargs_base['json_path']}")
    if args.suite in ("vibe", "both"):
        run_suite([(f"Vibe {i+1}", q) for i, q in enumerate(DISCOVERY_QUERIES)], **kwargs_base)
    if args.suite in ("targeted", "both"):
        run_targeted_suite(TARGETED_QUERIES, **kwargs_base)
    interactive_loop(**kwargs_base)


if __name__ == "__main__":
    main()
