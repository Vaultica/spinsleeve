# APP-27 — Genre & Style Vocabulary Backfill + Schema Alignment

**Status:** Proposed
**Depends on:** APP-25 (description backfill — shipped, PR #38), APP-16 pipeline, APP-26A (PR #41)
**Related:** APP-22 (universe corpus shows the model works), APP-26 (Fix B parked until this lands)

---

## 1. Problem (measured, and corrected during the APP-26A manual assessment)

The crate's deterministic search levers — the APP-26A exclusion penalty, the
`+Inst` instrument boost, the intensity/genre boosts, the lexical fallback
corpus — read genre/style fields that are misaligned or underfilled. The gap
is **not** "we don't carry styles/genres/labels" (we do); it is schema drift
between three data planes plus one dead source:

### 1.1 The three data planes and their real fill rates (2,197-row crate snapshot)

| Plane | Field | Fill | Notes |
|---|---|---|---|
| Golden table `album_enriched_metadata` | `styles` (Discogs styles) | **22%** (485) | real vocabulary, exists |
| | `album_description` | 87.5% | post-APP-25 |
| | `personnel` | 17.1% | |
| | `macro_genre`, `derived_moods` | 100% | coarse buckets, see 1.3 |
| Features table `user_albums_features_table` (live app) | `enriched_styles` ← `e.styles` | **22%** | alias of golden styles |
| | `album_label` ← `d.label` | **100%** | Spotify provides it; works |
| | `album_genres` ← `d.genres` | **~0%** | dead by construction, see 1.2 |
| Eval snapshot `catalog_cache.json` | `styles`, `label`, `artist_genres` | 22% / 100% / **74%** | raw names, **not** the feature-table aliases |

### 1.2 Three concrete defects

1. **`album_genres` is dead by construction.** The rematerialize query
   (`sync.py`) maps `d.genres → album_genres` from `user_saved_albums` —
   Spotify's *album-level* genres, which Spotify almost never populates
   (artist-level is what they fill; the snapshot's `artist_genres` is 74%).
   No engine read of `album_genres` can ever return data. The genres shown in
   the app today come from `macro_genre`/`top_genres`, not this field.
2. **Schema drift blinds the evals (and any code reading aliases).** The
   engine (`vibe_search.py`) reads `enriched_styles`/`album_genres`; the
   snapshot carries `styles`/`artist_genres`. `album_label` has a fallback to
   `label` (label lever works); `enriched_styles` has **no fallback** — so
   evals under-report what production sees, and `artist_genres` (74%) is
   wired into nothing anywhere.
3. **Styles coverage is 22%.** The Discogs styles vocabulary — the best
   structured genre signal we own — exists for only 485 of 2,197 rows, which
   is why "warm acoustic, no electronics" surfaces Jon Hopkins in-crate
   (his rows have no styles entry) while the same penalty fires correctly
   beyond-crate (universe docs carry `artist_genres`).

### 1.3 Bonus defect in scope: coarse/inconsistent `macro_genre`

188 rows (8.6%) sit in `Other / Unclassified`; per-artist classification is
inconsistent (Four Tet: 1× `Electronic`, 2× `Ambient`; Murcof: 12× `Ambient`,
1× `Electronic`; Shabazz Palaces: 1× `Other / Unclassified` + 6× `Hip-Hop`;
CAN classified `Punk / Alternative` — which let the intensity boost float
*Future Days*, their mellowest album, to the top of an "aggressive" dig).

## 2. Plan — half code alignment, half targeted backfill

### Phase 1 — Schema alignment (code only, free, no LLM)

* `vibe_search.py` fallbacks so the engine reads vocabulary that exists:
  `enriched_styles` → `styles`, `album_genres` → `artist_genres` (mirroring
  the existing `album_label` → `label` fallback). Applies to the `+Inst`
  boost, the APP-26A exclusion penalty, and the lexical fallback corpus.
* Snapshot builder (`eval_vibe_search.py` projection) additionally emits the
  feature-table aliases (`enriched_styles`, `album_genres`, `album_label`)
  so evals measure exactly what production sees.
* Decide `album_genres`' fate: populate it deterministically at
  rematerialization from `artist_genres` (COALESCE), or standardize the
  engine on `styles` + `artist_genres` and drop the dead alias from the
  features query. (Recommend: populate at rematerialization — cheapest,
  no engine change beyond Phase 1 fallbacks.)

### Phase 2 — Styles backfill 22% → high (APP-16-inside, PR #38 playbook)

* Deterministic first: re-run the APP-16 scrapers' *tag* surfaces (Discogs
  styles/genres, MusicBrainz tags) for golden rows with empty `styles` —
  many scrapes succeeded but only summaries were persisted; tags are free.
* LLM fallback (opt-in flag like `--llm-fallback`, scheduled runs never
  spend): 2–4 factual style tags per album in Discogs vocabulary, only when
  scrapers return nothing. Checkpointed + provenance-audited at
  `~/.cache_spinsleeve/` keyed `artist::album`, same honest-empty rules as
  APP-25.
* Write through the existing golden MERGE (`COALESCE` never overwrites) →
  rematerialize → rebuild `catalog_cache.json` + `embeddings_minilm.npy`.

### Phase 3 — `macro_genre` repair (small LLM pass)

* The 188 `Other / Unclassified` rows get a macro genre.
* Per-artist consistency: each artist's albums collapse to one primary macro
  genre unless genuinely split (leave genuinely dual-genre artists split;
  document each change in the checkpoint audit).

### Phase 4 — Verification gate (written before running)

* Styles coverage ≥ 90% of golden rows; `Other / Unclassified` ≤ 2%.
* The APP-26A exclusion penalty demonstrably fires in-crate (re-run the
  manual assessment queries: "warm acoustic, no electronics" must demote
  electronic rows; "energetic without guitars" top-5 visibly non-guitar).
* `+Inst` boost engagement rate up (currently starved by the same fields).
* Full golden panel: no regression on the existing queries; `uni-33..35` re-measured.

## 3. Costs & effort

Phase 1: ~0.5 day, zero cost • Phase 2: ~1 day incl. rebuild, pennies of
flash-lite spend (~1.7k albums max, most covered deterministically) •
Phase 3: ~0.5 day, pennies • **Complexity: Low–Medium**.

## 4. Explicitly out of scope

* Fix B (Qwen3-Embedding-0.6B swap) — stays parked behind its measurement
  gate in `APP_26_NEGATION_AND_QWEN3_SPEC.md` §3; re-evaluate only after
  APP-27 lands and the panel is re-measured.
* "Energetic"-family intensity-lexicon extensions — separate experiment,
  needs its own eval (it changes behavior on non-negation queries).
