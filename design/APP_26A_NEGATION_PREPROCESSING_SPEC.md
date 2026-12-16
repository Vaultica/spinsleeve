# APP-26A — Negation-Aware Query Preprocessing (Fix A of APP-26)

**Status:** Implemented (this PR)
**Parent:** APP-26 — `APP_26_NEGATION_AND_QWEN3_SPEC.md` (PR #39, spec-only). This is Fix A
extracted into its own implementation PR; Fix B (Qwen3-Embedding-0.6B swap) stays parked
there as a decision gate.
**Depends on:** APP-19 (vibe engine), APP-25 (description backfill — shipped, PR #38)
**Related:** APP-23 (golden panel)

---

## 1. Problem (reproduced, not guessed)

Query: **"energetic without guitars"** — Model 1 and Model 2 both return
ambient/classical (Roger Eno, Brian Eno, Steve Reich, Messiaen): the *opposite*
of the requested energy. Three compounding causes:

1. **MiniLM cannot represent negation.** `all-MiniLM-L6-v2` encodes text roughly
   as a weighted bag of meanings: "without guitars" lands the query vector
   *near* guitar-associated music. Smoking gun: result #1 is
   *"Roger Eno — Without Wind, Without…"* — a match on the literal negation token.
2. **"Energetic" is too diluted to win.** One word vs two guitar-anchored ones,
   and the corpus almost never uses the word "energetic" in descriptions, so the
   query settles in the textually-nearest (gentle/ambient) neighborhood.
3. **The ranker has no exclusion mechanism.** The intent detector extracted no
   genre token, so every hybrid interceptor stayed idle and the dig fell back to
   pure cosine — the mode where negation failure is worst. The corpus has no
   vocabulary for instrument *absence*; no album is described as "guitar-free".

The golden panel never caught this: none of its 32 queries use negation.

## 2. Fix — query side only (no re-embedding, no asset deploy)

All inside `src/report_v2/services/vibe_search.py`:

1. **Detect** exclusion patterns in the raw query: `without X`, `with no X`,
   `with zero X`, `minus X`, `free of X`, `no X`, `X-free` (1–3 token
   instrument/genre terms). A captured term only counts when it (singularized)
   is in a static instrument/genre vocabulary — so "no idea" or "nothing else"
   never trigger, but "no vocals", "without guitars", "guitar-free" do.
2. **Strip** the exclusion clause from the text sent to the embedder —
   "energetic without guitars" embeds as "energetic". Implemented in
   `extract_query_intent` via a new `excluded_terms` intent key plus clause
   removal from `clean_vibe_query`; `_merge_intents` in `vibe_llm.py` copies
   heuristic intent keys, so the LLM Vibe Compiler path inherits both for free.
3. **Lexical penalty** on candidates whose vibe document (description,
   enriched styles, genres, personnel; for the universe corpus: macro genre,
   family, artist genres, moods) contains an excluded term with word-boundary
   prefix matching (`guitar` also matches `guitars`, `guitarist`):
   `score × (1 − λ·hits)`, λ = 0.3 (env-tunable `VIBE_EXCLUSION_LAMBDA`),
   hits capped at 2. Applied to the final score of both the in-crate hybrid
   ranker and the APP-22 universe retrieval, with a `-Excluded [...]` reason.

Kill switch: set `VIBE_EXCLUSION_LAMBDA=0` to disable the penalty entirely
(detection/stripping alone is harmless — stripping only removes negation
clauses that currently *hurt* the embedding).

## 3. Referee

- The repro query returns energetic non-guitar records at the top (drum-heavy
  jazz/electronic/soul); Roger Eno-style literal-token ambient matches are
  penalized out of the top ranks.
- All 32 existing golden queries unchanged or better — exclusions only activate
  on negation patterns, which none of them contain.
- 3 negation queries added to `scripts/ground_truth/unified_vibes.yaml`
  (`uni-33`..`uni-35`, including the repro with a `forbidden_any` tripwire on
  the Roger Eno literal match) so this never regresses silently.
- Offline unit tests (`tests/test_vibe_negation.py`) cover detection, clause
  stripping, vocabulary guarding, and the penalty arithmetic; they run in CI.

## 4. Explicitly NOT in this PR (Fix B territory)

- No embedder change, no matrix re-encoding, no new assets, no Cloud Run change.
- Semantic negation beyond the regex patterns ("something that isn't jazz")
  stays with the Qwen3 spike — if Fix A's panel results leave robustness gaps,
  that is the evidence that reopens Fix B.

*Effort:* ~0.5 day • Complexity: Low • Cost: zero.
