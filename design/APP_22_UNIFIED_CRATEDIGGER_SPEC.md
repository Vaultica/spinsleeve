# APP-22: Unified Crate Digger — One Pipeline, In and Beyond the Crate

**Status:** Draft spec for review
**Source:** Post-APP-21 architecture review of the Crate Digger feature family (see APP-21 §C for current-state reference).
**Related:** APP-19 (Vibe Digger), APP-19B (Beyond the Crate), APP-21 (Declutter & Dig Beyond UX), APP-18 (liner-note enrichment)
**Feasibility (checked 2026-12-06):** golden tables are per-user only — no global album corpus exists. A ~15–30 MB static universe asset built offline replaces LLM recall. Memory and latency budgets verified against existing `data/` assets.

---

## 1. Goal

> **Describe a vibe → get the best ~12 records, from my shelf or beyond it, and always know which.**

One pipeline, one API contract, one degradation mode. The LLM stops being the source of truth about the music world (recall + fuzzy grounding) and becomes what it is good at: an editor of a real candidate list.

## 2. Non-goals

- Playlist generation, track-level search, social features.
- Any change to the APP-21 UI layout (spotlight + pool + collapsed discovery row stay).
- Migrating golden tables or adding BigQuery infrastructure — the universe is a static data file.

## 3. Architecture: one pipeline over two corpora

Today: two pipelines (in-crate deterministic ranker; beyond-crate LLM recall + `difflib` grounding funnel) wearing one feature name. Target: one pipeline.

```
free-text vibe
   → 1. Intent step        (LLM, cached; single mode — no compiler/rerank fork)
   → 2. Retrieval          (MiniLM dot product over TWO in-memory matrices:
                             user catalog (~2k) + universe (~10–20k))
   → 3. LLM rerank         (top-N merged pool, owned-flagged, bounded, cached)
   → 4. Response           results[{origin: "crate"|"beyond", ...}]
```

- **Universe = new static asset.** `data/universe_embeddings.npy` + `data/universe_catalog.json` (same shape as `embeddings_minilm.npy` / `catalog_cache.json`). ~10–20k canonical albums across ~20 genre families × eras/scenes; each record: spotify album_id, artist, album, year, label, macro_genre, derived_moods (APP-18 tags).
- **Grounding becomes unnecessary** in the runtime path: candidates were real before the LLM saw them. The entire `difflib`/year-tolerance/artist-equality repair funnel is deleted from the request path (it survives only inside the offline build script, where strictness is free).
- **Owned exclusion:** albums present in the user catalog are flagged, not retrieved from the universe pool; rerank is told to exclude them. Cross-query repeat suppression (last ~30 suggested album ids, per user, 7-day window) to kill the Hammock bias.
- **LLM budget:** rerank keeps the existing 2.5 s `VIBE_LLM_TIMEOUT`; the intent step for discovery-quality runs gets `VIBE_DISCOVERY_LLM_TIMEOUT` (async budget — the 2.5 s value was tuned for the interactive path and inherited wrongly; it is one of the causes of the "new folk" failure).

## 4. API contract

One endpoint, one payload, one degradation flag.

```
GET /beta/api/crate/dig?q=…&scope=saved&horizon=all_time&limit=12
→ 200 {
    query, engine, degraded, degraded_reason?,
    results[{
      origin: "crate" | "beyond",
      album_id, album_name, album_artist_name, album_image_url, album_url,
      vibe_score, vibe_reason
    }]
  }
→ 202 {job_id}   (only in the rare escape hatch below)
```

- `origin` drives the UI split: `crate` → spotlight + pool; `beyond` → collapsed discovery section. The frontend makes **one fetch** and filters; no second endpoint, no second poll loop in the common case.
- **One degradation mode:** `degraded: true` + `degraded_reason`. Heuristic-intent fallback, default-intent fallback, `crate_fallback`, and `low_yield` collapse into this single flag. Empty state copy states *why* (no universe candidates match / all owned / rerank timed out), never "try different phrasing".

## 5. The universe build script (`scripts/build_universe.py`)

Offline, run locally, quarterly at most. No user data.

1. **Seed:** LLM generates canonical albums per genre family × era band, multiple samples at higher temperature, deduped (canonical key = the existing `artist::album` normalization in `services/bigquery.py`).
2. **Ground:** resolve every seed against Spotify once, reusing `resolve_suggestions` logic (strictness offline is a feature). Yield is measured and logged per family.
3. **Enrich:** run the existing APP-18 classifier (`pipeline_v2/enrich.py`) for `macro_genre` / `derived_moods`.
4. **Embed + ship:** `all-MiniLM-L6-v2` embeddings → `data/universe_*.npy|.json`; boot loader (`warmup_vibe_engine`) loads it alongside the user matrix.

**Grid definition is versioned data, not code:** the families × era bands and per-cell seed prompts live in `scripts/universe_grid.yaml` next to the script. Rebuilding the universe is reproducible and diffable — adding a shelf (e.g. "Zeuhl", "Baltimore club") is one YAML entry + a rerun, reviewed like any code change. The per-cell yield report (step 2) is keyed to the same grid, so gaps are visible per shelf.

## 6. Golden evaluation set (new asset, the real deliverable)

`tests/fixtures/golden_vibes.json` — ~30 vibe queries with expected outcomes (artist/album sets, origin expectations, e.g. "90s slowcore with whispery vocals" → expected artists, ≥6 results, mix of origins). Every pipeline change must not regress it. This is what would have caught the Hammock bias and the "new folk" grounding collapse mechanically.

## 7. Budgets & kill switches

| Item | Budget |
|---|---|
| Cached dig | p50 < 300 ms |
| Uncached dig (crate origin) | p50 < 1.5 s |
| Beyond-crate heavy run (universe miss → Spotify enrichment) | ≤ 8 s via existing 202+poll |
| LLM calls per uncached dig | 1 (intent) + 1 (rerank) |
| Memory | existing boot assets + ≤ 30 MB universe |
| Kill switch | `VIBE_LLM_PROVIDER=off` → heuristic-only (existing). The `compiler`/`rerank` **mode** fork is deleted, not env-switchable. |

## 8. Deletion list (the point of the exercise)

| Removed | Was |
|---|---|
| LLM recall prompt + `validate_suggestions` | invented albums at runtime |
| Grounding funnel (`_candidate_hits`, `difflib` matching, year gate) in request path | repaired the above |
| `compiler`/`rerank` mode fork (`VIBE_LLM_MODE`) | experiment that ran its course |
| `vibe-discovery` route + separate poll loop | replaced by `/api/crate/dig` |
| 3 of 4 degradation paths | collapsed into `degraded` flag |
| `VibeDiscoveryJob` in common path | only for the escape hatch |

## 9. Staged rollout

- **Stage A:** build script + universe asset; unified retrieval behind the existing routes — in-crate results come from the new path, discovery section keeps the old pipeline. Old path = fallback. Golden eval set authored here.
- **Stage B:** eval set shows unified path ≥ old discovery yield → switch discovery to `/api/crate/dig` payload, execute the deletion list.

## 10. Risks / open questions

1. **Seed yield:** LLM-generated seeds may ground poorly at batch scale (blind spots, famous-album bias). Mitigation: multi-sample seeds + logged per-family yield; a family that grounds < 40% gets re-seeded before ship.
2. **Universe freshness:** static asset won't know brand-new releases. Accepted (non-goal); "new folk" gets an honest degraded answer instead of hallucinated ones. Revisit if it matters in practice.
3. **Escape hatch trigger:** when does a dig hit the 202 path (universe miss + Spotify enrichment)? Define threshold in build review, keep it rare.
4. **APP-21 analytics continuity:** the expander event and engine badge must keep firing through the route rename.

---

## 11. Stage A build log & resume state (2026-12-07)

**Shipped (branch `feat/app-22-unified-cratedigger-stage-a`):**

| Item | State |
|---|---|
| `scripts/universe_grid.yaml` | 20 families × eras, versioned grid; `samples_per_cell: 8` |
| `scripts/build_universe.py` | seed → ground (reuses APP-19B harness resolver) → dedupe → embed → ship; `--families` / `--seeds` / `--embed-only` flags; per-cell yield report |
| Universe asset v1 | `data/universe_catalog.json` + `universe_embeddings.npy` — **1,417 albums**, all 20 families; **grounding yield 20%** (7,080 seeds), cause undiagnosed (duplicates vs search failures — discarded-status logging queued) |
| Unified retrieval | `vibe_search.py` loads universe at boot (kill switch: missing/mismatched files → disabled); `_search_universe()` dot-product + era/genre boosts, owned exclusion by Spotify id, `origin: "crate"|"beyond"` tags; `_keep_beyond()` in `vibe_llm.py` preserves beyond results through rerank slicing |
| UI | `explorer.html` filters out `origin: "beyond"` — zero visible change until Stage B |
| Golden eval | `scripts/ground_truth/unified_vibes.yaml` (10 queries) + `scripts/eval_vibe_unified.py` — **10/10 pass** offline (~20 ms warm); `requires_universe_family` skips gates for not-yet-built cells |
| Known issues | universe lacks `artist_id`/`artist_genres`/`album_type`/`release_date`/`source` fields (schema upgrade queued); two full-suite test failures are pre-existing on `master` (full-suite pollution: `test_fetch_user_album_data_app16_fields`, `test_low_yield_reports_empty_state_with_counts`), verified via stash |

**Next: Universe Build v2 (commit `bd37c68` on the PR branch)**

- **Phase 0 — DONE (2026-12-08):** `build_universe.py` now dedupes exact (artist, album) seeds before grounding (each dupe was a paid search returning only "duplicate"), logs a discarded-status Counter into `yield_report.json`, and enriches grounded albums with `album_type` / `release_date` / `artist_id` / `artist_genres` (batched `albums?ids=` / `artists?ids=` rehydration) + `source: seed_v2`. Golden eval 10/10; `test_vibe_llm` 50/50. Next re-seed run ships schema-v2 assets.
- **Phase 1 — DONE (2026-12-08):** full re-seed via Gemini (590 calls, 0 failures). 7,061 seeds → **4,838 intra-grid duplicates (69%)** — the old 20%-yield mystery was mostly the LLM repeating itself; dedupe now removes that tax before it costs Spotify calls. 2,223 unique seeds → 1,404 grounded (819 discarded: 771 `no_qualifying_match`, 48 `duplicate`) → **1,393 unique albums**, all schema-v2. Takeaway: the seed canon is saturated at ~1.4k — **scale comes from Phase 3, not more seeds.**
- **Phase 2 — ground canon:** (folded into Phase 1 run; grounding + enrichment now a single pass)
- **Phase 3 — DONE (2026-12-08) as the Last.fm walk, not the Spotify graph walk:** `/related-artists` was dead (404), so expansion runs on Last.fm `artist.getSimilar` (name-keyed, free) → Spotify exact-name resolution → `artist_albums` → remaster-collapse (`build_universe_walk.py`, checkpointed per family in `scripts/.cache_universe/walk/`). **Universe: 1,434 → 16,159 albums** in 76 min / 3,276 requests / $0. A MiniLM "coherence filter" was tried and dropped: title embeddings carry lexical noise, not genre (Melody's *Echo* Chamber 0.46 vs Cocteau Twins 0.02). 
- **Dilution lesson (important):** shipping 16k over a flat dot-product ranker regressed the golden eval 19/20 → 13/20 — walked albums with lexically-lucky titles buried canonical records. Fix: **canon-weighted ranking** in `_search_universe` (`CANON_BOOST = 0.15` for `source: seed*` rows, no mainstream-popularity bias). Eval back to **19/20 + 1 known** on the full 16k corpus. Shelf-aware (family-anchor) retrieval was also tried and dropped: shelf selection misfired on anchors polluted by artist-name lists; the canon boost covers the same failure more simply. A shelf-aware MiLM ranker remains the future lever if canon-boost proves too coarse (uni-16-class failures).
- **Asset size:** catalog 7.6 MB + matrix 24.8 MB (16,159 × 384 float32) — well inside boot budget.
- **Phase 4 — APP-18 enrich pass (incremental; the first reopen lever per §11.2):** tag every album with `macro_genre` / `derived_moods`, keyed by `album_id`; on each universe rebuild only albums without tags are classified, so existing tags persist and LLM spend scales with corpus *growth*, not corpus *size* (~$1–3 initial pass; pennies per rebuild). Spotify artist `genres` harvested during the Phase 3 walk pre-fill `macro_genre`; the LLM pass fills the long tail and all `derived_moods`. An embedder swap (Phase 5) must never re-trigger enrichment.
- **Phase 5 — embed + ship** (~75 MB matrix, boot budget verified)
- **Phase 6 — eval gate:** golden suite must not regress; this is the Stage B go/no-go
- *Resume by:* rerunning Phase 1 from `scripts/build_universe.py` after Phase 0 edits (seeds cache in `scripts/.cache_universe/` is regenerable)
- *Deletion list (§8) still pending — Stage B only after eval says the unified path ≥ old discovery*

### 11.1 Session log 2026-12-08 (evening): evaluation infrastructure — the resume point

**Where we stopped:** all code pushed to PR #31 (head `3aaac6c`). The next action belongs to
the user: **run the blind A/B** (`scripts/ab_vibe_pipelines.py`, below) and grade the sheet.
Stage B's go/no-go is that measurement, nothing else.

**What was built this session (all on PR #31):**

| Item | State |
|---|---|
| Phase 0+1 (builder) | seed dedupe before grounding, discarded-status breakdown, schema v2 (`album_type`/`release_date`/`artist_id`/`artist_genres`/`source`), `--deepen` exclusion-list re-seed. Seed canon saturated at ~1.4k: 69% of raw LLM seeds were intra-grid duplicates |
| Golden eval 20 queries | `unified_vibes.yaml` — one probe per family; `known_failures: [uni-16]` mechanism (expected-fail tripwire, gates only if it starts passing) |
| Phase 3 (expansion) | `/related-artists` is DEAD (404, deprecated Nov 2024) — old spike `spike_graph_walk.py` killed it for $0. Replacement: **Last.fm walk** (`scripts/build_universe_walk.py`, needs `LASTFM_API_KEY` in `.env`): top-8 canon seeds/family → getSimilar(10) → Spotify exact-name resolve → artist_albums → remaster-collapse, checkpointed per family in `scripts/.cache_universe/walk/` (**local only, not committed — regenerable in ~75 min for $0**) |
| Universe asset | **16,159 albums** committed (`data/universe_catalog.json` 7.6 MB + `universe_embeddings.npy` 24.8 MB). Embed text includes artist_genres (scene anchors; recovered 4 eval failures for free) |
| Ranker lesson | 16k over flat dot product regressed eval 19/20 → 13/20 (lexically-lucky walked titles bury canonical records). Fix in `vibe_search._search_universe`: `CANON_BOOST = 0.15` for `source: seed*` rows → 19/20 + 1 known. **Dropped ideas (do not rebuild without new evidence):** MiniLM title-coherence filter (embeddings carry lexical noise, not genre — Melody's *Echo* Chamber 0.46 vs Cocteau Twins 0.02); shelf-anchor family selection (artist-name lists pollute anchors, misselected shelves) |
| Production-faithful A/B | `eval_vibe_discovery.py --production --query "..."`: the OLD harness had drifted (stale pre-APP-21 recall prompt, own resolver). `run_production_dig()` now calls the real `services/vibe_discovery` (compiler intent → APP-21 recall prompt → production resolver → rerank=1) with the snapshot catalog. NOTE: production dig is generative — single runs differ from app digs (LLM dice + 6h Datastore cache). Judge distributions, not single digs |
| **Blind A/B (the Stage B instrument)** | `scripts/ab_vibe_pipelines.py`: `emit --samples 3` runs 20 golden queries × (production ×3 unioned + unified ×1), writes a shuffled blind grading CSV to `scripts/.cache_universe/ab/grading_*.csv` (source key hidden in `key_*.csv`). User grades `fit=1/0`, then `score --judged <csv>` → per-pipeline hit rate, fitting-albums/query coverage, verdict (unified wins / production wins / tie). **This verdict is the Stage B go/no-go** |

**Resume checklist (in order):**
1. Checkout PR #31 branch; `.env` needs `GEMINI_API_KEY`, `SPOTIPY_CLIENT_ID/SECRET`, `LASTFM_API_KEY` (all were present).
2. Run `.venv/bin/python3 scripts/ab_vibe_pipelines.py emit --samples 3` (~15 min, <$1), grade the CSV, run `score`.
3. If unified ≥ production → Stage B: flip the `origin: "beyond"` UI filter (`explorer.html:2234`), delete the old recall/grounding funnel per §8, ship.
4. If production wins → pull ONE lever, rerun A/B: (a) `--deepen` the families where production found gems the universe lacks; (b) tune `CANON_BOOST` / add the §10.3 hybrid escape hatch (universe first, production fallback on weak retrieval); (c) richer seed canon last.
5. Outstanding nits: catalog snapshots diverge (`src/report_v2/data/catalog_cache.json` 2,115 vs `scripts/.cache_vibe/catalog_cache.json` 2,188 — unify); optional `--live` mode for unified (LLM intent+rerank in ad-hoc eval) for full symmetry; local `.venv` has sentence-transformers/spotipy/yaml.

---

*End of APP-22 spec.*

### 11.2 Session log 2026-12-09: A/B verdict — Stage B gate stays shut, experiment parked

**The measurement (blind A/B, 20 golden queries, `scripts/ab_vibe_pipelines.py`):**

| pipeline | graded | hit rate (fit=1) |
|---|---|---|
| production (APP-21 generative dig) | 124–88 rows across runs | ~89–94% |
| unified (deterministic MiniLM over 16k universe) | 361–358 | ~51% |
| unified + LLM rerank of top-30 | 298 (mostly reused grades) | 53.0% |

**Verdict:** production wins decisively. The decisive negative result: adding an LLM
rerank over the unified candidate list moved precision only +1.8pp (51.2% → 53.0%).
The reranker reorders candidates; it cannot fix recall — the deterministic retrieval
is surfacing ~half off-vibe albums into its top-30 in the first place. Ordering was
never the bottleneck.

**Decision:** park the unified pipeline experiment. PR #31 is closed unmerged, keeping
all assets for the record: the 16,159-album grounded universe (`universe_catalog.json`
+ embeddings), schema v2 builder, golden eval panel, and the reusable blind A/B
harness (now with `--pipelines` and `--reuse` so prior grades carry over). In-crate
and beyond-crate digging stay on the production APP-21 pipeline.

**If this is ever reopened**, the evidence points at the lever to pull first: not
reranking, but recall quality — either a much richer universe metadata schema
(descriptions/moods per album) so MiniLM has something to match on, or accepting
LLM-in-the-loop retrieval (which is what production already does, at its known cost).
