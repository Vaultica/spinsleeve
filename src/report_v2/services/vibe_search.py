"""
SpinSleeve Vibe Search & Natural Language Crate Discovery Engine (APP-19 Phase 3).

Provides in-memory semantic retrieval and hybrid ranking across user vinyl crates:
- Multi-intent query deconstruction (labels, telemetry scope, acclaim, intensity, instruments, era).
- Fast NumPy dot-product vector scoring against precomputed catalog embeddings.
- Layered hybrid boosts ensuring precision ranking for authentic labels and critical masterworks.
- Graceful lexical fallback if sentence-transformers is unavailable.
- LLM integration surface (APP-19 LLM upgrade): public candidate-pool fetcher, query/album
  embedding helpers, and optional precomputed-intent injection used by services/vibe_llm.py
  (Option 1 Vibe Compiler) and Top-N reranking (Option 3). This module remains the single
  deterministic scoring engine and the guaranteed fallback path.

Key exports: search_user_crate, fetch_candidate_pool, extract_query_intent,
normalize_query, get_query_embedding, get_album_embedding, warmup_vibe_engine.
"""

import os
import re
import json
import time
import logging
import threading
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional

import numpy as np

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CATALOG_CACHE_FILE = DATA_DIR / "catalog_cache.json"
EMBEDDINGS_FILE = DATA_DIR / "embeddings_minilm.npy"

_EMBEDDINGS_MATRIX: Optional[np.ndarray] = None
_CATALOG_KEY_INDEX: Dict[str, int] = {}
_CATALOG_METADATA: List[Dict[str, Any]] = []
_TRANSFORMER_MODEL = None
_MODEL_INIT_LOCK = threading.Lock()
_UNIVERSE_MATRIX = None
_UNIVERSE_CATALOG = []
_UNIVERSE_CANON_MASK = None  # 1.0 for seed-canon rows, 0.0 for walked rows
_UNIVERSE_LOADED = False
CANON_BOOST = 0.15

ICONIC_LABELS = {
    "blue note": "Blue Note",
    "blue notes": "Blue Note",
    "warp": "Warp",
    "4ad": "4AD",
    "impulse": "Impulse",
    "ecm": "ECM",
    "sub pop": "Sub Pop",
    "motown": "Motown",
    "def jam": "Def Jam",
    "rough trade": "Rough Trade",
    "ninja tune": "Ninja Tune",
    "thrill jockey": "Thrill Jockey",
    "dead oceans": "Dead Oceans",
    "jagjaguwar": "Jagjaguwar",
    "matador": "Matador",
    "domino": "Domino",
    "xl recordings": "XL",
    "xl": "XL",
    "mute": "Mute",
    "brainfeeder": "Brainfeeder",
    "kranky": "Kranky",
    "columbia": "Columbia",
    "atlantic": "Atlantic",
    "verve": "Verve",
    "deutsche grammophon": "Deutsche Grammophon",
    "bella union": "Bella Union",
    "city slang": "City Slang",
    "anti": "Anti",
    "epitaph": "Epitaph",
    "parlophone": "Parlophone",
}

TYPO_CORRECTIONS = {
    r"\baggresive\b": "aggressive",
    r"\bchaotique\b": "chaotic",
    r"\bpsychedlic\b": "psychedelic",
    r"\bjazzy\b": "jazz",
    r"\baccoustic\b": "acoustic",
    r"\bambienty\b": "ambient",
    r"\belectonico\b": "electronic",
}


def _load_data_assets():
    """Lazily loads precomputed embeddings matrix and catalog index on first query."""
    global _EMBEDDINGS_MATRIX, _CATALOG_KEY_INDEX, _CATALOG_METADATA
    if _EMBEDDINGS_MATRIX is not None:
        return

    if EMBEDDINGS_FILE.exists() and CATALOG_CACHE_FILE.exists():
        try:
            _EMBEDDINGS_MATRIX = np.load(EMBEDDINGS_FILE)
            with open(CATALOG_CACHE_FILE, "r", encoding="utf-8") as f:
                _CATALOG_METADATA = json.load(f)

            for idx, a in enumerate(_CATALOG_METADATA):
                key = a.get("key") or f"{a.get('artist_name', '').lower()}::{a.get('album_name', '').lower()}"
                _CATALOG_KEY_INDEX[key.strip().lower()] = idx

            logger.info("Loaded precomputed vibe embeddings matrix %s with %d catalog keys",
                        _EMBEDDINGS_MATRIX.shape, len(_CATALOG_KEY_INDEX))
        except Exception as e:
            logger.warning("Could not load vibe embeddings file: %s", e)
            _EMBEDDINGS_MATRIX = None

    _load_universe_assets()


def _load_universe_assets():
    """APP-22: lazily loads the beyond-crate universe (build_universe.py output).
    Kill switch: missing/empty files -> universe search silently disabled."""
    global _UNIVERSE_MATRIX, _UNIVERSE_CATALOG, _UNIVERSE_CANON_MASK
    if _UNIVERSE_MATRIX is not None or _UNIVERSE_LOADED:
        return
    u_emb = DATA_DIR / "universe_embeddings.npy"
    u_cat = DATA_DIR / "universe_catalog.json"
    if not (u_emb.exists() and u_cat.exists()):
        logger.info("Universe assets not present; beyond-crate retrieval disabled")
        return
    try:
        matrix = np.load(u_emb)
        with open(u_cat, "r", encoding="utf-8") as f:
            catalog = json.load(f)
        if len(catalog) and matrix.shape[0] == len(catalog):
            _UNIVERSE_MATRIX = matrix
            _UNIVERSE_CATALOG = catalog
            _UNIVERSE_CANON_MASK = np.array(
                [1.0 if str(a.get("source", "")).startswith("seed") else 0.0 for a in catalog])
            logger.info("Loaded universe: %d albums, matrix %s", len(catalog), matrix.shape)
        else:
            logger.warning("Universe assets mismatched (%d albums vs %s); disabled",
                           len(catalog), matrix.shape)
    except Exception as e:
        logger.warning("Could not load universe assets: %s", e)
    finally:
        globals()["_UNIVERSE_LOADED"] = True


def _get_transformer_model():
    """Lazily instantiates all-MiniLM-L6-v2 model with safe fallback.

    Double-checked locking: concurrent first callers (boot warm-up thread and an
    early vibe request) share one load instead of racing duplicate loads.
    """
    global _TRANSFORMER_MODEL
    if _TRANSFORMER_MODEL is None:
        with _MODEL_INIT_LOCK:
            if _TRANSFORMER_MODEL is None:
                try:
                    from sentence_transformers import SentenceTransformer
                    _started = time.monotonic()
                    _TRANSFORMER_MODEL = SentenceTransformer("all-MiniLM-L6-v2")
                    logger.info("Initialized in-memory SentenceTransformer('all-MiniLM-L6-v2') for Vibe Digger in %dms",
                                int((time.monotonic() - _started) * 1000))
                except Exception as e:
                    logger.warning("SentenceTransformer unavailable for Vibe Search (%s); using lexical fallback", e)
                    _TRANSFORMER_MODEL = False
    return _TRANSFORMER_MODEL


def normalize_query(query: str) -> str:
    """Corrects common musical search typos."""
    q = query
    for pat, repl in TYPO_CORRECTIONS.items():
        q = re.sub(pat, repl, q, flags=re.IGNORECASE)
    return q


# --- APP-26A: negation-aware exclusion handling (query side only) -----------------
# Instruments/genres a listener can ask to EXCLUDE. Singular stems; prefix matching
# with a word boundary at hit time ("guitar" matches "guitars", "guitarist").
EXCLUSION_VOCAB = {
    # instruments (mirrors extract_query_intent + common plural/derived stems)
    "guitar", "acoustic guitar", "electric guitar", "bass", "drum", "piano",
    "trumpet", "sax", "saxophone", "synth", "synthesizer", "modular", "strings",
    "cello", "violin", "flute", "organ", "harmonica", "banjo", "mandolin",
    "pedal steel", "harp", "accordion", "vocal", "vocalist", "singer", "screaming",
    "fuzz", "brass", "woodwind", "percussion", "turntable",
    # genres/scene words that make sense as exclusions
    "screamo", "metal", "punk", "country", "polka", "edm", "techno", "trance",
    "reggaeton", "electronic",
}

# Trigger phrases that introduce an exclusion clause (spec: without X / with no X /
# with zero X / minus X / free of X / no X / X-free over 1-3 token terms). Group 1 =
# optional modifier words, group 2 = the head term.
_EXCL_TRIGGERS = r"(?:without|with\s+no|with\s+zero|minus|free\s+of|no)"
_EXCL_SCAN = [
    # 'without guitars', 'with no vocals', 'minus drums', 'no synth' ...
    (rf"\b{_EXCL_TRIGGERS}\s+((?:[a-z]+\s+){{0,2}})([a-z]+)\b", True),
    # 'guitar-free', 'acoustic guitar-free' — strip only '<head>-free': the modifier
    # words belong to the positive clause ('driving drum-free' keeps 'driving').
    (r"\b((?:[a-z]+\s+){0,2})([a-z]+)-free\b", False),
]


def _singularize(term: str) -> str:
    if len(term) > 3 and term.endswith("s") and not term.endswith("ss"):
        return term[:-1]
    return term


def _vocab_hit(candidate: str) -> Optional[str]:
    """Returns the canonical singular vocab stem for a candidate term, else None.

    Resolution order: last word (so 'heavy guitars' -> 'guitar'), its singular,
    then the full candidate (multiword vocab entries like 'pedal steel')."""
    cand = " ".join(candidate.split())
    if not cand:
        return None
    tail = cand.split()[-1]
    for attempt in (tail, _singularize(tail), cand, _singularize(cand)):
        if attempt in EXCLUSION_VOCAB:
            return attempt
    return None


def _scan_exclusions(q: str) -> List[Tuple[str, str]]:
    """Scans a lowercase query for exclusion clauses.

    Returns (span, stem) pairs: span is the exact substring to strip from the
    embedded text, stem is the canonical vocab term used for the lexical penalty.
    A captured term only counts when it resolves against EXCLUSION_VOCAB, so
    'no idea' / 'nothing else' never trigger."""
    out: List[Tuple[str, str]] = []
    seen_spans = set()
    for pat, strip_full in _EXCL_SCAN:
        for m in re.finditer(pat, q):
            modifier, head = m.group(1), m.group(2)
            stem = _vocab_hit(f"{modifier}{head}")
            if not stem:
                continue
            if strip_full:
                span = m.group(0)
            else:
                span = q[m.start(2):m.end()]  # '<head>-free' only
            if span not in seen_spans:
                seen_spans.add(span)
                out.append((span, stem))
    return out


def detect_exclusions(query: str) -> List[str]:
    """APP-26A: extracts instrument/genre terms the listener wants EXCLUDED.

    Recognizes 'without X', 'with no X', 'with zero X', 'minus X', 'free of X',
    'no X' and 'X-free' over 1-3 token terms from EXCLUSION_VOCAB only, so
    negation words in other roles ('no idea', 'nothing else') never trigger.
    Returns canonical singular stems, in query order, deduplicated.
    """
    q = normalize_query(query or "").lower()
    if not re.search(r"\b(?:without|no|minus|zero|free)\b|-free", q):
        return []
    terms: List[str] = []
    for _, stem in _scan_exclusions(q):
        if stem not in terms:
            terms.append(stem)
    return terms


def _exclusion_spans(query: str) -> List[str]:
    """APP-26A: the raw exclusion clause substrings ('without guitars') to strip
    from the text sent to the embedder. Aligns with detect_exclusions()."""
    q = normalize_query(query or "").lower()
    return [span for span, _ in _scan_exclusions(q)]


def exclusion_penalty_factor(excluded_terms: Optional[List[str]], doc_lower: str) -> Tuple[float, List[str]]:
    """APP-26A: multiplicative penalty for candidates whose vibe document mentions
    an excluded term: factor = 1 - LAMBDA*hits (hits capped at 2). Word-boundary
    prefix match so 'guitar' hits 'guitars'/'guitarist' but 'bass' does not hit
    'embassy'. Returns (factor, matched_terms)."""
    lam = _EXCLUSION_LAMBDA
    if not excluded_terms or lam <= 0.0 or not doc_lower:
        return 1.0, []
    hits = []
    for term in excluded_terms:
        if re.search(rf"\b{re.escape(term)}", doc_lower):
            hits.append(term)
    if not hits:
        return 1.0, []
    return max(0.0, 1.0 - lam * min(2, len(hits))), hits


_EXCLUSION_LAMBDA = max(0.0, float(os.environ.get("VIBE_EXCLUSION_LAMBDA", "0.3")))


def extract_query_intent(query: str, catalog: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Deconstructs user prompt into structured search criteria."""
    norm_q = normalize_query(query)
    q_lower = norm_q.lower()

    intent: Dict[str, Any] = {
        "raw_query": query,
        "normalized_query": norm_q,
        "decade_range": None,
        "specific_year": None,
        "macro_genres": [],
        "instruments": [],
        "label": None,
        "telemetry_scope": None,
        "critical_acclaim": False,
        "intensity_mode": None,
        "artist": None,
        "moods": [],
        "excluded_moods": [],
        "excluded_terms": detect_exclusions(query),  # APP-26A
        "clean_vibe_query": norm_q
    }

    # 1. Decade & Year
    # APP-28 Phase 1: the old `(19|20)?[5-9]0s` pattern could not match '2020s'/'20s' —
    # the crate's largest decade (946 rows, 43%) — so those queries silently lost the
    # +Era boost. Extended to [0-9]0s: an explicit 19/20 prefix wins; bare two-digit
    # decades disambiguate at d >= 40 (40s-90s -> 1900s, 00s-30s -> 2000s).
    m_decade = re.search(r'\b(?:(19|20))?([0-9]0)s\b', q_lower)
    if m_decade:
        d = int(m_decade.group(2))
        if m_decade.group(1):
            base_century = int(m_decade.group(1)) * 100
        else:
            base_century = 1900 if d >= 40 else 2000
        start = base_century + d
        intent["decade_range"] = (start, start + 9)

    m_year = re.search(r'\b(19\d\d|20\d\d)\b', q_lower)
    if m_year:
        intent["specific_year"] = int(m_year.group(1))

    # 2. Record Label
    for lbl_key, lbl_canonical in ICONIC_LABELS.items():
        if re.search(rf'\b{re.escape(lbl_key)}\b', q_lower):
            intent["label"] = lbl_canonical
            break

    # 3. Listening Telemetry
    if re.search(r'\b(recent|recently|lately|last month|30 days|past few weeks)\b', q_lower):
        intent["telemetry_scope"] = "recent"
    elif re.search(r'\b(heavy rotation|most played|top played|favorite|frequently)\b', q_lower):
        intent["telemetry_scope"] = "heavy_rotation"
    elif re.search(r'\b(never played|unheard|unplayed|fresh|zero plays)\b', q_lower):
        intent["telemetry_scope"] = "unplayed"

    # 4. Critical Acclaim
    if re.search(r'\b(critically acclaimed|critical acclaim|acclaimed|masterpiece|highest rated|top rated|essential|classic|best albums)\b', q_lower):
        intent["critical_acclaim"] = True

    # 5. Intensity Mode
    if re.search(r'\b(aggressive|chaotic|furious|hardcore|abrasive|heavy|intense|harsh|noisy)\b', q_lower):
        intent["intensity_mode"] = "high"
    elif re.search(r'\b(calm|peaceful|relaxing|quiet|serene|mellow)\b', q_lower):
        intent["intensity_mode"] = "calm"

    # 6. Macro Genres
    macro_map = {
        "rock": "Rock", "jazz": "Jazz", "ambient": "Ambient", "electronic": "Electronic",
        "folk": "Folk / Country", "country": "Folk / Country", "pop": "Pop",
        "classical": "Classical", "punk": "Punk / Alternative", "metal": "Metal",
        "hip hop": "Hip-Hop", "hip-hop": "Hip-Hop", "rap": "Hip-Hop",
        "soul": "R&B / Soul", "r&b": "R&B / Soul", "blues": "Blues",
        "reggae": "Reggae / Dub", "dub": "Reggae / Dub", "latin": "Latin / World"
    }
    for kw, mg in macro_map.items():
        if re.search(rf'\b{re.escape(kw)}\b', q_lower):
            if mg not in intent["macro_genres"]:
                intent["macro_genres"].append(mg)

    # 7. Instruments (APP-26A: excluded terms are never positive intent — asking for
    # 'energetic without guitars' must not +Inst-boost guitar albums)
    instruments = ["trumpet", "saxophone", "sax", "piano", "guitar", "synthesizer", "synth",
                   "modular", "strings", "cello", "violin", "flute", "drums", "bass", "fuzz",
                   "acoustic guitar", "pedal steel", "organ"]
    excluded_stems = set(intent["excluded_terms"])
    for inst in instruments:
        if re.search(rf'\b{re.escape(inst)}\b', q_lower):
            if _singularize(inst) in excluded_stems or inst in excluded_stems:
                continue
            intent["instruments"].append(inst)

    # 8. Artist Matching
    if catalog:
        artists = sorted(list(set(a.get("album_artist_name", a.get("artist_name", "")) for a in catalog if len(a.get("album_artist_name", a.get("artist_name", ""))) >= 4)), key=len, reverse=True)
        for art in artists:
            if re.search(rf'\b{re.escape(art.lower())}\b', q_lower):
                intent["artist"] = art
                break

    # 9. Clean Residual Vibe Query
    stopwords = [
        r'\b(?:i(?:\'ve| have)? been listening to|listening to|listened to)\b',
        r'\b(?:recently|recent|lately|in my library|in my crate)\b',
        r'\b(?:critically acclaimed|critical acclaim|masterpiece|best albums)\b',
        r'\b(?:album|albums|record|records|music|tracks|sleeve|cover)\b',
    ]
    if intent["label"]:
        stopwords.append(rf'\b{re.escape(intent["label"].lower())}\b')
        stopwords.append(r'\bblue notes?\b')

    clean_q = norm_q
    for pat in stopwords:
        clean_q = re.sub(pat, " ", clean_q, flags=re.IGNORECASE)
    # APP-26A: strip the exclusion clause from the embedded text — 'energetic
    # without guitars' embeds as 'energetic' (MiniLM lands negations NEAR the
    # negated term, so the clause must never reach the encoder).
    for span in _exclusion_spans(norm_q):
        clean_q = re.sub(re.escape(span), " ", clean_q, flags=re.IGNORECASE)
    clean_q = re.sub(r'\s+', ' ', clean_q).strip()

    intent["clean_vibe_query"] = clean_q if clean_q else norm_q
    return intent


def warmup_vibe_engine():
    """Preloads embeddings and SentenceTransformer model so queries execute in <200ms."""
    try:
        _started = time.monotonic()
        _load_data_assets()
        m = _get_transformer_model()
        if m and m is not False:
            m.encode(["warmup"], normalize_embeddings=True)
            logger.info("Vibe engine fully warmed up in %dms (embeddings + model + compile)",
                        int((time.monotonic() - _started) * 1000))
    except Exception as e:
        logger.warning("Vibe engine warmup failed (first vibe search will lazy-init instead): %s", e)


def fetch_candidate_pool(user_id: str, scope: str = "saved", horizon: str = "all_time") -> List[Dict[str, Any]]:
    """
    Builds the ranked-search candidate pool for a user (APP-19 LLM upgrade surface).

    Combines the user's owned library with unowned borrow candidates depending on scope
    ("saved", "unowned", or "all"), flagging unowned records with is_unowned=True.
    Shared by the deterministic hybrid ranker and the LLM Vibe Compiler / reranker paths
    so both operate over one identical, cached candidate pool.
    """
    from services.catalog import fetch_user_album_data, fetch_unowned_album_data

    catalog_data = fetch_user_album_data(user_id) or {}
    candidate_albums = list(catalog_data.get("albums", []))

    if scope in ("unowned", "all"):
        try:
            unowned = fetch_unowned_album_data(user_id, horizon=horizon)
            if unowned:
                for u in unowned:
                    u_copy = dict(u)
                    u_copy["is_unowned"] = True
                    candidate_albums.append(u_copy)
        except Exception as e:
            logger.warning("Could not fetch unowned albums for vibe search: %s", e)
    return candidate_albums


def get_query_embedding(text: str) -> Optional[np.ndarray]:
    """Encodes a single free-text query into a normalized MiniLM vector (None if unavailable)."""
    _load_data_assets()
    model = _get_transformer_model()
    if not model or model is False or _EMBEDDINGS_MATRIX is None:
        return None
    try:
        return model.encode([text], normalize_embeddings=True)[0]
    except Exception as e:
        logger.warning("Query embedding failed: %s", e)
        return None


def get_album_embedding(canon_key: str) -> Optional[np.ndarray]:
    """Returns the precomputed catalog embedding for a canonical album key (None if missing)."""
    _load_data_assets()
    if _EMBEDDINGS_MATRIX is None:
        return None
    idx = _CATALOG_KEY_INDEX.get(str(canon_key).strip().lower())
    if idx is None or idx < 0 or idx >= len(_EMBEDDINGS_MATRIX):
        return None
    return _EMBEDDINGS_MATRIX[idx]


def _album_vocab_fields(album: Dict[str, Any]) -> str:
    """APP-28 Phase 1: style/genre vocabulary with cross-plane fallbacks.

    Feature-table rows (production) carry `enriched_styles`/`album_genres`;
    the eval snapshot carries raw `styles`/`artist_genres`. `album_genres` is
    dead by construction (aliased from Spotify album genres, which Spotify
    does not populate), so `artist_genres` is the real genre source."""
    styles = str(album.get("enriched_styles") or album.get("styles") or "")
    genres = str(album.get("album_genres") or album.get("artist_genres") or "")
    return f"{styles} {genres}".strip()


def _album_mood_tokens(album: Dict[str, Any]) -> List[str]:
    """Normalizes derived_moods / descriptive_tags (list or comma string) into lowercase tokens."""
    tokens: List[str] = []
    for field in ("derived_moods", "descriptive_tags"):
        raw = album.get(field)
        if isinstance(raw, (list, tuple)):
            tokens.extend(str(x) for x in raw)
        elif raw:
            tokens.extend(str(raw).split(","))
    return [t.strip().lower() for t in tokens if t and t.strip()]


def _mood_overlap(album_moods: List[str], intent_moods: Any) -> List[str]:
    """Returns intent moods matched against album mood tokens via bidirectional substring containment."""
    matched = []
    for m in intent_moods or []:
        m_low = str(m).strip().lower()
        if len(m_low) >= 4 and any(m_low in t or t in m_low for t in album_moods):
            matched.append(m_low)
    return matched


def search_user_crate(
    user_id: str,
    query: str,
    scope: str = "saved",
    horizon: str = "all_time",
    top_k: int = 15,
    candidate_pool: Optional[List[Dict[str, Any]]] = None,
    precomputed_intent: Optional[Dict[str, Any]] = None
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Executes Model 2 Multi-Intent Hybrid Search across the user's crate.
    Returns: (ranked_albums_list, detected_intent_dict)

    Optional injection points for the LLM pipeline (services/vibe_llm.py): a pre-fetched
    candidate_pool avoids a second catalog lookup, and a precomputed_intent (heuristic
    intent merged with validated LLM "Vibe Compiler" output) drives the deterministic
    scorer directly. Both parameters default to None for unchanged heuristic behavior.
    """
    candidate_albums = list(candidate_pool) if candidate_pool is not None else fetch_candidate_pool(user_id, scope, horizon)

    if not candidate_albums:
        return [], {"error": "No albums in library"}

    _load_data_assets()
    intent = precomputed_intent if precomputed_intent is not None else extract_query_intent(query, catalog=candidate_albums)
    vibe_query = intent["clean_vibe_query"]

    model = _get_transformer_model()
    use_dense = (model and model is not False and _EMBEDDINGS_MATRIX is not None)

    q_emb = None
    if use_dense:
        try:
            q_emb = model.encode([vibe_query], normalize_embeddings=True)[0]
        except Exception as e:
            logger.warning("Error encoding vibe query vector: %s; falling back to lexical", e)
            use_dense = False

    q_tokens = set(re.findall(r'\b\w{3,}\b', vibe_query.lower()))

    scored_items = []
    for a in candidate_albums:
        ar_name = a.get("album_artist_name", a.get("artist_name", ""))
        al_name = a.get("album_name", "")
        canon_key = a.get("canonical_album_key") or f"{ar_name.lower()}::{al_name.lower()}".strip()

        # Base similarity score
        base_sim = 0.20  # Neutral baseline
        reasons = []

        if use_dense and q_emb is not None:
            idx = _CATALOG_KEY_INDEX.get(canon_key.lower())
            if idx is not None and idx < len(_EMBEDDINGS_MATRIX):
                alb_emb = _EMBEDDINGS_MATRIX[idx]
                sim = float(np.dot(alb_emb, q_emb))
                base_sim = max(0.0, sim)
                reasons.append(f"Vibe Match: {base_sim:.2f}")
            else:
                # Text token overlap baseline for un-embedded records
                text_corpus = f"{al_name} {ar_name} {a.get('macro_genre', '')} {_album_vocab_fields(a)} {a.get('album_description', '')}".lower()
                doc_tokens = set(re.findall(r'\b\w{3,}\b', text_corpus))
                overlap = q_tokens.intersection(doc_tokens)
                if q_tokens:
                    base_sim = 0.25 + (len(overlap) / len(q_tokens)) * 0.45
        else:
            # Lexical overlap
            text_corpus = f"{al_name} {ar_name} {a.get('macro_genre', '')} {_album_vocab_fields(a)} {a.get('album_description', '')}".lower()
            doc_tokens = set(re.findall(r'\b\w{3,}\b', text_corpus))
            overlap = q_tokens.intersection(doc_tokens)
            if q_tokens:
                base_sim = (len(overlap) / len(q_tokens)) * 0.60
            if overlap:
                reasons.append(f"Matched: {', '.join(list(overlap)[:3])}")

        boost = 0.0

        # 1. Telemetry Scope
        plays_30d = float(a.get("album_plays_30d", a.get("play_count_30d", 0.0)))
        total_plays = float(a.get("album_plays", a.get("total_plays", 0.0)))
        scope_intent = intent["telemetry_scope"]

        if scope_intent == "recent":
            if plays_30d > 0:
                boost += 0.40 + min(0.15, plays_30d * 0.05)
                reasons.append(f"+Recent [{plays_30d:.1f} plays 30d]")
            else:
                boost -= 0.35
                reasons.append("-No recent plays")
        elif scope_intent == "heavy_rotation":
            if total_plays >= 5.0:
                boost += 0.35 + min(0.15, total_plays * 0.02)
                reasons.append(f"+Rotation [{total_plays:.1f} plays]")
            else:
                boost -= 0.20
        elif scope_intent == "unplayed":
            if total_plays == 0.0:
                boost += 0.30
                reasons.append("+Unplayed in crate")
            else:
                boost -= 0.25

        # 2. Record Label Match
        alb_label = str(a.get("album_label", a.get("label", "")))
        if intent["label"]:
            target_lbl = intent["label"].lower()
            if target_lbl in alb_label.lower():
                boost += 0.50
                reasons.append(f"+Label [{alb_label}]")
            else:
                boost -= 0.15

        # 3. Critical Acclaim Validation
        if intent["critical_acclaim"]:
            d_rat = float(a.get("discogs_rating", 0.0) or 0.0)
            pf = str(a.get("pitchfork_score", "") or "")
            is_acclaimed = (d_rat >= 4.20) or any(k in pf for k in ["8.", "9.", "10", "Best New Music"])
            if is_acclaimed:
                boost += 0.40
                reasons.append(f"+Acclaimed [{d_rat:.2f}★, pf:{pf}]" if d_rat > 0 else f"+Acclaimed [pf:{pf}]")
            elif d_rat >= 4.0:
                boost += 0.15
                reasons.append(f"+High Rating [{d_rat:.2f}★]")
            else:
                boost -= 0.25
                reasons.append("-Not Acclaimed")

        # 4. Artist Entity Boost
        if intent["artist"]:
            art_target = intent["artist"].lower()
            if art_target == ar_name.lower():
                boost += 0.50
                reasons.append(f"+Artist [{ar_name}]")
            elif art_target in ar_name.lower():
                boost += 0.25
                reasons.append(f"+Partial Artist [{ar_name}]")

        # 5. Intensity Calibration (Aggressive vs Calm)
        alb_mg = a.get("macro_genre", "")
        if intent["intensity_mode"] == "high":
            if alb_mg in ["Punk / Alternative", "Metal"]:
                boost += 0.35
                reasons.append(f"+Intense Genre [{alb_mg}]")
            elif alb_mg == "Rock":
                boost += 0.15
                reasons.append(f"+Rock [{alb_mg}]")
            elif alb_mg in ["Ambient", "Classical"]:
                boost -= 0.40
                reasons.append(f"-Calm Genre [{alb_mg}]")
        elif intent["intensity_mode"] == "calm":
            if alb_mg in ["Ambient", "Classical"]:
                boost += 0.30
                reasons.append(f"+Calm Genre [{alb_mg}]")
            elif alb_mg in ["Metal", "Punk / Alternative"]:
                boost -= 0.40
                reasons.append(f"-Intense Genre [{alb_mg}]")

        # 6. Temporal / Era Boost
        year_str = str(a.get("release_year", a.get("year", "")) or "")
        if year_str.isdigit():
            y = int(year_str)
            if intent["decade_range"]:
                d_start, d_end = intent["decade_range"]
                if d_start <= y <= d_end:
                    boost += 0.15
                    reasons.append(f"+Era [{d_start}s]")
            elif intent["specific_year"]:
                sy = intent["specific_year"]
                if y == sy:
                    boost += 0.20
                    reasons.append(f"+Year [{sy}]")

        # 7. Macro Genre Boost
        if intent["macro_genres"] and alb_mg in intent["macro_genres"]:
            boost += 0.15
            reasons.append(f"+Genre [{alb_mg}]")

        # 8. Instruments Overlap (APP-28 Phase 1: vocab fields read with cross-plane fallbacks)
        doc_lower = (
            str(a.get("album_description", "")) + " " +
            _album_vocab_fields(a) + " " +
            str(a.get("personnel", ""))
        ).lower()
        matched_insts = [inst for inst in intent["instruments"] if inst in doc_lower]
        if matched_insts:
            boost += 0.08 * len(matched_insts)
            reasons.append(f"+Inst [{', '.join(matched_insts)}]")

        # 10. APP-26A: lexical exclusion penalty — score × (1 − λ·hits) for candidates
        # whose vibe document mentions a term the query asked to exclude.
        excl_factor, excl_hits = exclusion_penalty_factor(intent.get("excluded_terms"), doc_lower)
        if excl_hits:
            reasons.append(f"-Excluded [{', '.join(excl_hits)}]")

        # 9. LLM Vibe Compiler Mood Alignment (APP-19 LLM upgrade)
        alb_moods = _album_mood_tokens(a)
        excluded_hits = _mood_overlap(alb_moods, intent.get("excluded_moods"))
        if excluded_hits:
            boost -= 0.30
            reasons.append(f"-Excluded Mood [{', '.join(excluded_hits)}]")
        mood_hits = _mood_overlap(alb_moods, intent.get("moods"))
        if mood_hits:
            boost += 0.12 * min(2, len(mood_hits))
            reasons.append(f"+Mood [{', '.join(mood_hits)}]")

        final_score = max(0.01, min(0.99, base_sim + boost)) * excl_factor
        a_result = dict(a)
        a_result["vibe_score"] = round(final_score, 3)
        a_result["vibe_reasons"] = reasons
        a_result["origin"] = "crate"
        scored_items.append((final_score, a_result))

    scored_items.sort(key=lambda x: x[0], reverse=True)
    top_results = [item[1] for item in scored_items[:top_k]]

    # APP-22: beyond-crate results from the universe corpus, appended after the crate
    if use_dense and q_emb is not None:
        owned_ids = {str(a.get("album_id", "")) for a in candidate_albums if a.get("album_id")}
        top_results.extend(_search_universe(q_emb, intent, owned_ids, top_k=12))
    return top_results, intent


def _search_universe(q_emb: "np.ndarray", intent: Dict[str, Any],
                     owned_ids: set, top_k: int = 12) -> List[Dict[str, Any]]:
    """Scores the precomputed universe matrix against the vibe query (APP-22).
    Candidates are real by construction (grounded at build time), so no grounding
    funnel here — dot product + light era/genre boosts, owned albums excluded."""
    if _UNIVERSE_MATRIX is None or not len(_UNIVERSE_CATALOG):
        return []
    # Canon-weighted ranking (APP-22): walked albums outnumber the vetted seed canon
    # ~10:1, and a flat dot product lets lexically-lucky titles bury canonical records
    # (the 16k dilution regression, eval 19/20 -> 13/20). A fixed +CANON_BOOST for
    # seed-canon rows restores them without a mainstream-popularity bias.
    sims_flat = _UNIVERSE_MATRIX @ q_emb
    if _UNIVERSE_CANON_MASK is not None:
        scores = sims_flat + CANON_BOOST * _UNIVERSE_CANON_MASK
    else:
        scores = sims_flat
    d_start, d_end = intent.get("decade_range") or (None, None)
    order = np.argsort(-scores)
    out = []
    for idx in order[: top_k * 6]:  # small over-fetch so boosts/filters can reshuffle
        a = _UNIVERSE_CATALOG[int(idx)]
        if str(a.get("album_id", "")) and str(a["album_id"]) in owned_ids:
            continue
        sim = float(sims_flat[idx])
        if sim < 0.25:
            continue
        boost = 0.0
        reasons = [f"Vibe Match: {sim:.2f}"]
        if a.get("macro_genre") and a["macro_genre"] in (intent.get("macro_genres") or []):
            boost += 0.15
            reasons.append(f"+Genre [{a['macro_genre']}]")
        year = a.get("release_year")
        y = int(year) if str(year or "").isdigit() else None
        if d_start and y and d_start <= y <= d_end:
            boost += 0.15
            reasons.append(f"+Era [{d_start}s]")
        score = min(0.99, max(0.01, sim + boost))
        # APP-26A: exclusion penalty also applies beyond the crate
        uni_doc = f"{a.get('macro_genre', '')} {a.get('family', '')} {a.get('artist_genres', '')} {a.get('derived_moods', '')}".lower()
        excl_factor, excl_hits = exclusion_penalty_factor(intent.get("excluded_terms"), uni_doc)
        if excl_hits:
            reasons.append(f"-Excluded [{', '.join(excl_hits)}]")
        score = round(score * excl_factor, 3)
        out.append({
            "origin": "beyond",
            "album_id": a.get("album_id", ""),
            "album_name": a.get("album_name", ""),
            "album_artist_name": a.get("album_artist_name", ""),
            "artist_name": a.get("album_artist_name", ""),
            "album_image_url": a.get("album_image_url", ""),
            "album_url": a.get("album_url", ""),
            "release_year": y,
            "macro_genre": a.get("macro_genre", ""),
            "vibe_score": score,
            "vibe_reasons": reasons,
            "family": a.get("family", ""),
            "era": a.get("era", ""),
        })
        if len(out) >= top_k:
            break
    return out
