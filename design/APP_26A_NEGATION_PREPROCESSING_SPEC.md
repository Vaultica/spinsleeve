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

- The repro query must not *invert* intent: literal-token negation matches
  (Roger Eno-style "Without Wind...") are penalized out of the top ranks —
  gated by `forbidden_any: ["Without Wind"]` on `uni-33`.
- All 32 pre-existing golden queries unchanged (verified: identical results
  pre/post fix, 30/32 pass on both sides with the same 2 documented known
  failures).
- 3 negation queries added to `scripts/ground_truth/unified_vibes.yaml`
  (`uni-33`..`uni-35`) so negation never regresses silently.
- Offline unit tests (`tests/test_vibe_negation.py`) cover detection, clause
  stripping, vocabulary guarding, and the penalty arithmetic; they run in CI.

### 3.1 Honest scope note (from the manual assessment)

The automated gates above only encode "negation no longer inverts intent" —
they do NOT gate the full APP-26 referee ("energetic non-guitar records in
top-5"). A manual assessment of `uni-33`..`uni-35` correctly judged the visible
results as not significantly improved. The manual failure decomposes into
three causes, only the first of which Fix A addresses:

1. Negation inversion (FIXED by this PR — literal token match gone).
2. **"Energetic" dilution** — the corpus rarely uses the word; semantic, Fix B
   territory.
3. **Vocabulary starvation of the in-crate exclusion targets** — Fix A's
   penalty reads `enriched_styles`/`album_genres`, whose real coverage and
   naming are the subject of APP-27 (see `APP_27_GENRE_VOCABULARY_BACKFILL_SPEC.md`).
   Key correction discovered during the assessment: the corpus is NOT empty of
   styles/genres/labels — `styles` is 22% filled, `label` 100%, `artist_genres`
   74% — but the engine reads feature-table aliases (`enriched_styles`,
   `album_genres`) that the eval snapshot does not carry, and `album_genres`
   itself is dead by construction (aliased from Spotify album `genres`, which
   Spotify does not populate). Fix A's in-crate penalty therefore bites only
   via descriptions (87.5%) today; it reaches full strength when APP-27 lands.

## 4. Explicitly NOT in this PR (Fix B territory)

- No embedder change, no matrix re-encoding, no new assets, no Cloud Run change.
- Semantic negation beyond the regex patterns ("something that isn't jazz")
  stays with the Qwen3 spike — if Fix A's panel results leave robustness gaps,
  that is the evidence that reopens Fix B.

*Effort:* ~0.5 day • Complexity: Low • Cost: zero.

## 5. Follow-up: APP-27 (required for Fix A to reach full strength)

The manual assessment showed Fix A's ceiling on the current corpus. APP-27
(`APP_27_GENRE_VOCABULARY_BACKFILL_SPEC.md`) — schema alignment + styles
backfill + macro-genre repair — is the follow-up that gives the exclusion
penalty and the `+Inst`/intensity boosts real in-crate vocabulary to work
with. Fix B (Qwen3) stays parked until APP-27 lands and the panel is
re-measured.
