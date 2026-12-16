# APP-28 — In-Crate Dig Accuracy: genre, era & mood selection that honors the query

**Status:** In review (Phase 1) — single program spec, supersedes APP-26/26A/27
**Goal (one sentence):**
> In-crate digs return albums that match the query's genre, era, and mood — including negated and description-based queries — with no regression on the existing golden panel.

Everything this program needs to know is in this file. There are no parallel
tracks; the only external references are shipped history (APP-19 engine,
APP-25 description backfill) and one parked escalation (§5).

---

## 1. Measured baseline (all numbers from the shipped 2,197-row crate snapshot, 2026-12)

### 1.1 Failure evidence

| Failure | Evidence |
|---|---|
| Negated queries invert intent | "energetic without guitars" returned ambient/classical; top-1 was Roger Eno *"Without Wind, Without Air"* — a literal token match on the negation |
| Exclusions don't bite in-crate | "warm acoustic, no electronics" surfaces Jon Hopkins / Astralsynth in-crate while the identical penalty fires correctly beyond-crate |
| Genre boost can float wrong albums | "aggressive" surfaced CAN's *Future Days* (their mellowest album) at 0.6 — CAN is macro-classified `Punk / Alternative`, and its rows are un-embedded (remaster key mismatch), so the genre boost dominates with no dense signal |
| Description search misses part of the crate | 298 rows (13.6%) embed as documents < 100 chars; 274 rows have empty `album_description` (post-APP-25) |

### 1.2 The vocabulary the levers read — three data planes, one dead source

The deterministic levers (exclusion penalty, `+Inst` boost, intensity/genre
boosts, lexical fallback) read fields whose real state is:

| Plane | Field | Fill | State |
|---|---|---|---|
| Golden table `album_enriched_metadata` | `styles` (Discogs) | **22%** (485) | exists, underfilled |
| | `album_description` | 87.5% | ✓ |
| | `macro_genre` / `derived_moods` | 100% | coarse/inconsistent, see 1.3 |
| Features table `user_albums_features_table` (live app) | `enriched_styles` ← `e.styles` | 22% | alias of golden styles |
| | `album_label` ← `d.label` | 100% | ✓ (label lever works) |
| | `album_genres` ← `d.genres` | **~0%** | **dead by construction** — Spotify does not populate album-level genres |
| Eval snapshot `catalog_cache.json` | `styles` / `label` / `artist_genres` | 22% / 100% / **74%** | raw names — the engine's `enriched_styles`/`album_genres` reads see 0% here |

Three defects follow:

1. **`album_genres` can never return data** — it aliases Spotify's album
   `genres`, which Spotify doesn't populate (artist genres are what's filled:
   `artist_genres` 74%). The genres shown in the app come from
   `macro_genre`/`top_genres`, not this field.
2. **Schema drift blinds evals** — the engine reads feature-table aliases;
   the snapshot carries raw names. `album_label` survives via its fallback to
   `label`; `enriched_styles` has no fallback; `artist_genres` (74%) is read
   by nothing anywhere.
3. **Styles coverage is 22%** — the best structured genre signal we own
   exists for only 485 rows, which is exactly why in-crate exclusions fail
   while beyond-crate ones work (universe docs carry `artist_genres`).

### 1.3 Classifier quality

188 rows (8.6%) are `Other / Unclassified`; per-artist classification is
inconsistent (Four Tet 1×`Electronic`/2×`Ambient`; Murcof 12×`Ambient`/1×
`Electronic`; Shabazz Palaces 1×`Other / Unclassified`+6×`Hip-Hop`; CAN in
`Punk / Alternative` — which is what let the intensity boost float *Future
Days*).

## 2. Phase 1 — Query-side correctness + vocabulary alignment (code, free)

*Shipped in PR #41. No re-embedding, no new assets, no Cloud Run change.*

1. **Negation preprocessing** (`vibe_search.py`): detect exclusion patterns
   (`without X / with no X / with zero X / minus X / free of X / no X /
   X-free`, 1–3 token instrument/genre terms, vocab-gated so "no idea" never
   triggers); strip the clause from the text sent to the embedder; block
   excluded instruments from the `+Inst` boost; apply a lexical penalty
   `score × (1 − λ·hits)` (λ=0.3, env `VIBE_EXCLUSION_LAMBDA`, 0 = kill
   switch) on candidates whose vibe document mentions an excluded term, in
   both the in-crate ranker and the universe retrieval.
2. **Vocabulary alignment fallbacks** (`vibe_search.py`): every read of
   `enriched_styles` also reads `styles`; every read of `album_genres` also
   reads `artist_genres` (mirroring the existing `album_label` → `label`
   fallback). Applies to the `+Inst` boost, the exclusion penalty, and the
   lexical fallback corpus. Evals and production now see the same fields.
3. **Snapshot aliases** (`eval_vibe_search.py` builder): also emit
   `enriched_styles`/`album_genres`/`album_label` keys so future snapshots
   are shape-compatible with the features table.

## 3. Phase 2 — Corpus repair (operator run on the provisioned machine; needs GCP + `GEMINI_API_KEY`)

The APP-16-inside pattern proven by the APP-25 description backfill:

1. **Styles backfill 22% → ≥90%**: deterministic first — re-run the APP-16
   scrapers' *tag* surfaces (Discogs styles/genres, MusicBrainz tags) for
   golden rows with empty `styles` (many scrapes succeeded but only summaries
   were persisted). LLM fallback (opt-in flag; scheduled runs never spend)
   writes 2–4 factual style tags only where scrapers return nothing;
   checkpointed + provenance-audited; honest-empty allowed.
2. **`album_genres` repopulation**: populate at rematerialization from
   `artist_genres` (COALESCE) so the dead alias starts carrying data.
3. **`macro_genre` repair**: the 188 `Other / Unclassified` rows get a macro
   genre; per-artist consistency pass (one primary macro genre per artist
   unless genuinely split; every change recorded in the checkpoint audit).
4. **Propagation**: golden MERGE (`COALESCE` never overwrites) →
   `rematerialize_user_albums_features` → rebuild `catalog_cache.json` +
   `embeddings_minilm.npy` (identical to the PR #38 flow).

## 4. Standing referee (all phases)

- **Golden panel** (`scripts/eval_vibe_unified.py`, offline): existing 32
  queries must never regress (pre/post parity verified for Phase 1);
  negation queries `uni-33`..`uni-35` must keep passing.
- **In-crate penalty must demonstrably fire**: re-run the manual assessment
  queries after Phase 2 — "warm acoustic, no electronics" demotes electronic
  rows in-crate; "energetic without guitars" top-5 visibly non-guitar and
  energetic.
- **Engagement metrics**: `+Inst` boost hit rate up (starved at 0% styles/
  genres reads today); styles coverage ≥ 90%; `Other / Unclassified` ≤ 2%.
- **Unit tests** in CI (`tests/test_vibe_negation.py` + fallback coverage).

## 5. Parked escalation (not part of this program)

**Embedder swap (MiniLM → Qwen3-Embedding-0.6B)** — the semantic fix for
"energetic"-type dilution and regex-beyond negation ("something that isn't
jazz"). Only reopen if Phase 2 lands and the panel still shows
compositional-query failures. Ship gate (from the original spike spec):
on a 1 vCPU Cloud Run-shaped instance, p95 query-embed ≤ ~150 ms and cold
start ≤ ~15 s without `min-instances`, plus Qwen3 beating MiniLM on the full
golden panel with no regression. Ops cost if shipped: ~1.2 GB fp32/~600 MB
fp16 weights baked into the image (+2–4 min build), Cloud Run memory 1→2 GiB,
matrices 4× larger. Fallbacks if the gate fails: int8/ONNX quantization, or
hosted query embedding (~50 ms, doc/query must share one model).

---

*Effort so far: Phase 1 ~1 day • zero LLM cost. Phase 2 ~1.5 days incl.
rebuild, pennies of flash-lite spend. Complexity: Low–Medium.*
