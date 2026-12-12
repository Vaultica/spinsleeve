# APP-26 — Negation Handling & the Qwen3 Embedder Spike: Fixing "energetic without guitars"

**Status:** Proposed
**Depends on:** APP-19 (vibe engine), APP-25 (description backfill — shipped, PR #38)
**Related:** APP-22 §2/§7 (deferred embedder swap), APP-23 (golden panel)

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

## 2. Fix A — negation-aware query preprocessing (cheap, ships first)

Inside `vibe_search.py` (query side only, no re-embedding, no deploy of assets):

1. Detect exclusion patterns in the raw query: `without X`, `with no X`,
   `no X`, `X-free` (regex over 1–3 token instrument/genre terms).
2. Strip the exclusion clause from the text sent to the embedder
   (the positive vector becomes just "energetic").
3. Apply a **lexical penalty** to candidates whose vibe document
   (styles, artist_genres, description snippet) contains the excluded term
   ("guitar" also matches "guitars", "guitarist"): score × (1 − λ·hit),
   λ ≈ 0.3, tunable on the golden panel.

*Referee:* the repro query returns energetic non-guitar records in top-5
(e.g. drum-heavy jazz/electronic/soul); all 32 golden queries unchanged or
better (no regression — exclusions only activate on negation patterns).
Add 2–3 negation queries to the golden panel so this never regresses silently.

*Effort:* ~0.5 day • Complexity: Low • Cost: zero.

## 3. Fix B — Qwen3-Embedding-0.6B A/B spike (the structural fix)

The already-deferred lens upgrade (APP-22 §2/§7). Qwen3-Embedding-0.6B handles
compositional/negated queries far better than MiniLM and its 1024-dim vectors
carry more sonic nuance.

Spike plan (all local, `scripts/ab_vibe_pipelines.py` already provides the A/B
harness):

1. `pip install` model (~1.2 GB, one-time HF download, runs on CPU).
2. Re-embed both corpora offline: crate (2,197 × 1024) and universe
   (16,159 × 1024). CPU estimate: ~0.1–0.3 s/album → ~1–1.5 h total, unattended.
3. Re-run the golden eval with Qwen3 vectors vs MiniLM vectors (same panel,
   including the new negation queries from Fix A).
4. Ship only on a clear win: **Qwen3 must beat MiniLM on the full panel, with
   negation queries flipping from fail to pass, and no panel regression.**
   If the win is marginal, keep MiniLM + Fix A (simpler, 4× smaller matrix).

*Costs if shipped:* matrix file grows ~3.2 MB → ~13 MB (crate) and universe
~25 MB → ~100 MB (GCS-served, OPS-06 covers this); in-app latency unchanged
(dot product); container memory +~1 GB model weights — needs a Cloud Run
memory bump and the model pre-baked into the image (DEBT-03 pattern).

*Effort:* ~1 day for the spike (mostly unattended embedding time) • 1–2 days
total if shipped. **Decision gate, not a commitment.**

## 4. Rollout order

Fix A first (same-day, no risk, fixes the immediate UX failure).
Fix B is a measured spike whose ship decision belongs to the A/B numbers.
Both are independent; Fix A's golden queries become Fix B's acceptance bar.
