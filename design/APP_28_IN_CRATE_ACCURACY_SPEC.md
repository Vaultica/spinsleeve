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

### 1.4 Matchable-vocabulary baseline (what the levers can reach)

Token frequencies extracted from the shipped snapshot (`catalog_cache.json`,
2,197 rows) and `universe_catalog.json` (16,159 rows). "Easily matched" means
the token is present in a field the levers or the embedder actually read —
this is the baseline any accuracy improvement must move.

**Eras (strongest lever — regex-parsed, `+Era` boost):**

| Era token | Crate rows | Note |
|---|---|---|
| `2020s` / `20s` | 946 (43%) | parser gap fixed in Phase 1 (item 4) — was silently unmatched |
| `2010s` / `10s` | 793 (36%) | deepest parsed decade |
| `2000s` / `00s` | 161 (7%) | |
| `90s` (incl. `late-90s`) | 106 (5%) | |
| `70s` (incl. `early-70s`) | 78 (4%) | |
| `60s` | 53 (2%) | |
| `80s` (incl. `early-80s`) | 49 (2%) | |
| `50s` | 10 | |
| bare years `19xx`/`20xx` | any | exact `specific_year` lever |

Golden-panel-verified passing: 60s, early-70s, early-80s, late-90s, 90s, 2010s.

**Genres:**

- **Tier 1 — exact `macro_genre` levers (100% coverage):** rock (390), pop
  (291), folk/country (229), jazz (229), electronic (228), ambient (198),
  classical (165), punk (98), soul/r&b (80), hip hop/rap (41), latin (37),
  reggae/dub (12), blues (10), metal (1). Caveats: reggae/dub, blues, metal
  are exact levers over near-empty shelves; 188 rows (8.6%) sit in
  `Other / Unclassified` and are invisible to every macro lever.
- **Tier 2 — subgenres via `artist_genres` (74% coverage, now wired by the
  Phase 1 fallback):** ambient (140), jazz (116), baroque pop (110),
  neo-psychedelic (107), art pop (105), minimalism (93), dream pop (93),
  art rock (88), drone (83), idm (82), french pop (80), nu jazz (75),
  hard bop (72), krautrock (65), cool jazz (65), ambient jazz (62),
  neoclassical (61), french house (60), slowcore (59), alt country (58),
  bebop (57), singer-songwriter (54), indie rock (50), free jazz (47),
  americana (44), post-punk (43), space rock (42), jangle pop (42),
  electroacoustic (42), glam rock (42); plus `styles`-only terms:
  synth-pop, funk, downtempo, lo-fi, psychedelic rock, contemporary jazz.
  Data artifacts: 48 rows carry the literal genre string `"nan"`;
  subgenres beyond this list await the Phase 2 styles backfill.

**Moods:**

- **Tier 1 — intensity lexicon (deterministic):** high = aggressive,
  chaotic, furious, hardcore, abrasive, heavy, intense, harsh, noisy;
  calm = calm, peaceful, relaxing, quiet, serene, mellow. Note: the
  high-intensity boost is gated to `Punk / Alternative` + `Metal` macro
  genres, so "aggressive jazz" gets the label but little ranking effect.
- **Tier 1 — `derived_moods` tokens (100% coverage, but only 11 values
  exist):** chill (1,613), psychedelic (172), vintage (150), atmospheric
  (136), mellow (116), introspective (76), gritty (76), melancholic (47),
  late night (34), energetic (17), uplifting (6). This is the entire exact
  mood vocabulary.
- **Tier 2 — semantic via description prose (87% coverage):** texture
  adjectives (dark, lush, warm, cinematic, raw, sparse, delicate,
  hypnotic, epic…) match through embedding similarity, not literal tokens
  — the recall ceiling is low, and this is where the parked §5 embedder
  escalation claims its gains.

**Fill-in template (user-supplied values pending):**

> Easily matched = `[macro genre]` + `[decade 60s–2010s]` + one of the 11
> mood tokens or the intensity words, with Tier-2 subgenres (`slowcore`,
> `krautrock`, `dream pop`, `hard bop`…) and texture adjectives as semantic
> padding. Weakest corners: `metal`/`blues`/`reggae` (empty shelves),
> `Other / Unclassified` (188 albums), moods beyond the 11 tokens.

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
4. **Era-lever gap fix** (`vibe_search.py` + eval builder): the decade regex
   `(19|20)?[5-9]0s` could not match `2020s`/`20s` — the crate's largest
   decade (946 rows, 43%, see §1.4) — so those queries silently lost the
   `+Era` boost. Extended to `(19|20)?[0-9]0s`: an explicit 19/20 prefix
   wins, bare two-digit decades disambiguate at 40 (40s–90s → 1900s,
   00s–30s → 2000s); the now-dead 2000s/2010s special-case branches were
   removed.
5. **Engine-label disambiguation** (dig UI): the payload's `fallback` /
   `fallback_reason` flags were already rendered (⚠ chip in the intent
   banner, reason in the insights popover), but `engine: "heuristic"` with
   `fallback: false` — the *LLM disabled in config / empty pool* state —
   rendered identically to a normal result. The engine chip now explains
   that state on hover, so "heuristic" is never mistaken for a silent LLM
   failure.

## 2.5 Phase 1.5 — Parsing & vocabulary channels (code + prompt, free)

*Audited 2026-12-17. All costs zero: no new assets, no model changes,
no Cloud Run change. Motivation measured against the shipped corpus:*

| Channel | Audit result |
|---|---|
| Mood (`_mood_overlap`) | only **10/35** realistic LLM adjectives land on any album — the `derived_moods`/`descriptive_tags` token wall (11 + 10 tokens); description prose (87% fill) is not read by this channel at all |
| Genre (compiler menu-lock + `macro_map`) | 15/19 niche terms map to nothing; `dream pop`/`baroque pop` leak to `Pop` (harmful); niche signal is zero by design |
| Dense (`expanded_terms` → MiniLM) | carries **all** niche weight; quality bounded by doc fill (§1.2) |

1. **Mood channel prose matching** (`vibe_search.py`): `_mood_overlap`
   currently matches LLM moods only against `derived_moods` +
   `descriptive_tags` tokens. Extend the album mood document with
   `album_description` prose (word-boundary matching, same ±boost
   arithmetic). Converts ~25 currently-dead adjectives (`warm`, `dark`,
   `hypnotic`, `moody`, `nocturnal`…) into working +Mood/−Excluded-Mood
   signal with zero LLM changes. Risk: the −0.30 `excluded_moods` penalty
   gains reach too — verify no panel regression, especially uni-02's
   `forbidden_any` guard.
2. **Compiler `subgenres` vocabulary field** (`vibe_llm.py` + prompt):
   today niche genres die at the compiler's 14-bucket macro menu and only
   survive buried in `expanded_terms`. Add a `subgenres` output field,
   constrained in the prompt to the corpus's own tier-2 vocabulary (top
   `artist_genres`/`styles` terms from §1.4, injected into the system
   prompt), validated against the same vocabulary server-side so
   hallucinated genres are dropped deterministically (mirrors
   `validate_rerank_output`). Union into intent and boost on it (lighter
   than the macro +0.15; tune once). Also available to universe docs.

**Referee additions:** golden panel no-regression on both changes; probe
set = the 35-adjective mood audit (target: ≥ 20/35 landing, was 10/35);
niche-genre spot checks (`krautrock`, `slowcore`, `hard bop`, `bossa nova`)
produce a `+Subgenre` reason and rank their canonical artists top-5
beyond-crate.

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
- **Era lever now covers the whole crate**: `2020s`/`20s` queries receive
  the `+Era` boost (unit-tested in `tests/test_vibe_negation.py::TestEraParsing`).
- **Known panel blind spots (zero golden coverage)**: `[acclaim]` queries,
  `[telemetry: unplayed]`, bare `[artist name]`, pure `[mood]` — none are
  exercised by `unified_vibes.yaml` today; the fill-in typed baseline in
  §1.4 is the input for closing this. Housekeeping: uni-22 carries the key
  typo `equires_universe_family` (silently ignored by the harness).
- **In-crate penalty must demonstrably fire**: re-run the manual assessment
  queries after Phase 2 — "warm acoustic, no electronics" demotes electronic
  rows in-crate; "energetic without guitars" top-5 visibly non-guitar and
  energetic.
- **Engagement metrics**: `+Inst` boost hit rate up (starved at 0% styles/
  genres reads today); styles coverage ≥ 90%; `Other / Unclassified` ≤ 2%.
- **Unit tests** in CI (`tests/test_vibe_negation.py` + fallback coverage).

### 4.1 Golden-panel strengthening queue

The panel's weakness profile (audited 2026-12): two accepted failures, four
honesty probes with no content gates, and seven queries that pass on count
floors alone (uni-01, uni-08, uni-10, uni-29..32) — i.e. "passing" does not
mean "relevant" (uni-33..35 passed the panel while failing the manual
relevance assessment). Remediation, in order:

1. **Convert count-floor queries to content-asserted** using the user's
   filled-in §1.4 template values (blocked on those values).
2. **Add queries for the zero-coverage types**: `[acclaim]`,
   `[telemetry: unplayed]`, bare `[artist name]`, pure `[mood]`.
3. **Fix the uni-22 key typo** (`equires_universe_family`) — check the
   harness's family gate behavior first so enabling it doesn't surprise us.
4. **Accepted limits stay as tripwires, not fixes**: uni-16 (title-anchored
   albums outrank canonical artists — the live LLM rerank's job, kept
   un-patched to avoid mainstream drift) and uni-21 (no location data plane
   exists in any corpus — out of APP-28 scope; would need a new field).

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
