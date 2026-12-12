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

### 3.1 Deployment caveats (measured, not assumed — part of the spike)

Of the three deployment risks, only load/latency is real:

| Concern | Verdict | Notes |
|---|---|---|
| Cloud Build size | **Not a concern** | Weights enter as one Docker layer (~1.2 GB fp32 / ~600 MB fp16); +2–4 min build; Artifact Registry unaffected. |
| Image / deploy size | **Manageable** | Slower first pull per new instance only; Cloud Run caches per region. |
| Load time & query latency | **The real risk** | Two flavors: (a) cold-start model load ~10–30 s on Cloud Run CPU (vs ~1–2 s for MiniLM) — needs `min-instances=1` + boot `warmup_vibe_engine`; (b) **per-query embedding latency ~100–500 ms on CPU vs ~10–20 ms for MiniLM** — lands directly on dig latency that APP-24 is already fighting. Plus memory: fp16 weights ~1.2 GB + activations → Cloud Run memory bump (1→2 GiB) and higher hosting cost. |

**Measurement gate (must pass before any ship decision):** on a Cloud Run-shaped
instance (1 vCPU), measure cold-start load time and p95 single-query embedding
latency, fp16 (and int8/ONNX if available). If p95 query-embed > ~150 ms or
cold start > ~15 s without `min-instances`, the in-service swap fails the gate
and fallback options apply:

- **Quantization:** int8/ONNX export cuts both load time and per-query cost substantially.
- **Hosted query embedding:** keep the 1024-dim Qwen3 document matrices (computed offline, free) and embed live queries via a hosted endpoint (e.g. Vertex AI prediction, ~50 ms, pennies/query). Document and query embeddings must share the same model — so the service either runs Qwen3 locally or calls it; there is no mixed-embedder option.

*Effort:* ~1 day for the spike (mostly unattended embedding time) • 1–2 days
total if shipped. **Decision gate, not a commitment.**

## 4. Rollout order

Fix A first (same-day, no risk, fixes the immediate UX failure).
Fix B is a measured spike whose ship decision belongs to the A/B numbers.
Both are independent; Fix A's golden queries become Fix B's acceptance bar.
