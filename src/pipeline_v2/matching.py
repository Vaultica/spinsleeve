"""
SpinSleeve APP-20 shared album<->source matcher (spec §4.1).

Resolves a (artist, album) query against a list of candidate titles/ids.
Design rule: wrong-match is strictly worse than no-match — the top two
candidates scoring within AMBIGUITY_MARGIN resolve to 'ambiguous'.
"""

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

AMBIGUITY_MARGIN = 0.03
MATCH_THRESHOLD = 0.85

# Edition/live keywords that penalize a candidate when absent from the query
_PENALTY_WORDS = ("live", "greatest hits", "soundtrack", "tribute", "karaoke", "various artists")


def normalize(text: Optional[str]) -> str:
    """Fold diacritics, strip punctuation, drop leading 'The ', lowercase."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", " ", text.lower())
    text = re.sub(r"\s+", " ", text).strip()
    if text.startswith("the "):
        text = text[4:]
    return text


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def _token_set_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    sa, sb = set(a.split()), set(b.split())
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    return inter / max(len(sa), len(sb))


def match_score(query_artist: str, query_album: str, cand_artist: Optional[str], cand_album: str) -> float:
    """Score a candidate 0..1: title-weighted (0.6) artist+title combined (0.4)."""
    qa, qb = normalize(query_artist), normalize(query_album)
    ca, cb = normalize(cand_artist), normalize(cand_album)

    t = max(_ratio(qb, cb), _token_set_ratio(qb, cb))
    a = 1.0 if qa == ca else max(_ratio(qa, ca), _token_set_ratio(qa, ca)) if cand_artist else 0.75
    score = 0.6 * t + 0.4 * a

    qlow = f"{qa} {qb}"
    for w in _PENALTY_WORDS:
        if w in cb.lower() and w not in qlow:
            score -= 0.10
    return min(max(score, 0.0), 1.0)


def match_candidates(
    query_artist: str,
    query_album: str,
    candidates: List[Dict[str, Any]],
    artist_key: str = "artist",
    title_key: str = "title",
) -> Tuple[str, Optional[Dict[str, Any]], float, List[Dict[str, Any]]]:
    """
    Returns (match_status, best|None, match_score, top2_for_audit).
    match_status: 'search' | 'ambiguous' | 'none'.
    """
    scored = []
    for c in candidates:
        s = match_score(query_artist, query_album, c.get(artist_key), c.get(title_key, ""))
        scored.append((s, c))
    scored.sort(key=lambda x: -x[0])
    top2 = [
        {**c, "_score": round(s, 4)}
        for s, c in scored[:2]
        if s >= MATCH_THRESHOLD
    ]
    if not scored or scored[0][0] < MATCH_THRESHOLD:
        return "none", None, round(scored[0][0], 4) if scored else 0.0, top2
    if len(scored) > 1 and (scored[0][0] - scored[1][0]) <= AMBIGUITY_MARGIN:
        return "ambiguous", None, round(scored[0][0], 4), top2
    return "search", scored[0][1], round(scored[0][0], 4), top2
