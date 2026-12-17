# APP-25 — Crate Description Backfill: Closing the In-Crate Recall Gap

**Status:** Proposed
**Depends on:** APP-16 (enrichment pipeline), APP-19/21 (vibe dig scoring)
**Related:** APP-22 §11 (universe enrichment — same principle, different corpus)

---

## 1. Problem (measured, not guessed)

In-crate dense retrieval scores every owned album against the vibe query using a
precomputed MiniLM matrix built from `build_vibe_document()`. Coverage measured on
the shipped catalog (`src/report_v2/data/catalog_cache.json`, 2,115 rows):

| Field | Fill | Scoring role |
|---|---|---|
| `derived_moods`, `macro_genre`, `label`, `release_year` | 100% | boosts ✅ |
| `album_description` | **70%** (632 empty) | dense base score + `+Inst` instrument boost |
| `enriched_styles` | **0%** | `+Inst` boost — dead code |
| `album_genres` | **0%** | `+Inst` boost — dead code |
| `personnel` | 17% | `+Inst` boost |

Consequences:

1. **632 albums are nearly invisible to vibe-dense retrieval.** Their entire embed
   document is ~143 chars (`"Name by Artist (year) Genre: X | Record Label: Y"`).
   A query like *"smoky late night jazz for a rainy evening"* cannot reach a third
   of the crate semantically.
2. **The `+Inst` instrument boost runs on one leg**: of its four corpus fields
   (`album_description`, `enriched_styles`, `album_genres`, `personnel`), two are
   empty on every row.
3. The gap originates upstream: APP-16 scrapers (Wikipedia / Discogs /
   MusicBrainz) return no summary for these albums (obscure, non-Western, or
   scraper-miss), and nothing fills the void.

**Why these albums are empty:** they are exactly the candidates where all three
scrapers failed. The pipeline already prioritizes them (`--missing-gatefolds`
targets missing description + personnel), but has no authoring fallback.

## 2. Goal

Every owned album gets a *factual* `album_description` so that:

- the dense base score can match vibe/sonic language against the full crate;
- the `+Inst` instrument boost has a real corpus;
- future enrichment (moods, tags) has text to derive from.

**Non-goal (explicitly deferred):** embedder swap (MiniLM → Qwen3-Embedding-0.6B).
Same sequencing principle as APP-22 Phase 4: enrich the text first, then A/B the
lens with the golden eval. Truncation is a non-issue (only 24/2,115 docs exceed
MiniLM's 256-token window).

## 3. Design: fallback inside APP-16, not a parallel writer

The lazy-senior-dev rule: one source of truth. Descriptions are authored *inside*
`src/pipeline_v2/enrich.py`'s `run_enrichment()` so they flow through the
existing, already-correct machinery:

```
candidate (--missing-descriptions: golden row missing OR album_description = '')
  → 1. Wikipedia  → 2. Discogs → 3. MusicBrainz      (factual sources first)
  → 4. if description STILL empty AND --llm-fallback:
         llm_summary.describe_album(...)             (APP-25 fallback, checkpointed)
  → 5. classify_album_metadata (moods/tags/quality)
  → 6. raw tables + MERGE into album_enriched_metadata
       (COALESCE(NULLIF(S.album_description,''), T.album_description) — never
        overwrites existing text)
  → 7. rematerialize_user_albums_features            (existing)
  → 8. invalidate Datastore UserCatalogCache         (existing)
```

Because steps 6–8 are the pipeline's existing behavior, no new propagation code
is needed: the app's live per-user catalogs pick descriptions up on next fetch.

### 3.1 New module: `src/pipeline_v2/llm_summary.py`

- Gemini REST call with the app's conventions (`gemini-3.5-flash-lite`,
  `GEMINI_MODEL` override, JSON response mime, thought-part skipping).
- **Factual-only prompt**: 2–3 sentences of verifiable genre / era / scene /
  sonic character. No ratings, sales, awards, biography. Empty string when the
  model does not reliably know the album — sparse-but-true beats dense-but-wrong
  (same honesty rule as the APP-22 Phase 4 mood pass).
- **Checkpointed** at `~/.cache_spinsleeve/llm_summary/checkpoint.json`, keyed
  `artist::album` → text (`""` = assessed, nothing known). Reruns reuse cached
  text: $0, deterministic, and the file doubles as the **provenance audit** of
  every LLM-authored description (the golden table has no source column; this
  is the audit trail).
- **Opt-in**: runs only with `--llm-fallback` (or `ENRICH_LLM_FALLBACK=1`).
  Scheduled sync runs never spend tokens. Kill switch returns "" *without*
  caching — nothing was assessed, so a later LLM run must still try.
- `--self-check` offline asserts (clamps, refusal rejection, kill switch).

### 3.2 `enrich.py` changes

- `get_candidate_albums(..., missing_descriptions=True)`: new candidate query —
  golden row missing entirely **or** `album_description` empty, prioritized by
  play count (mirrors the `missing_gatefolds` query shape).
- `run_enrichment(..., missing_descriptions, llm_fallback)`: scraper merge →
  LLM fallback hook; run summary logs how many descriptions were LLM-authored.
- CLI: `--missing-descriptions` / `-d`, `--llm-fallback` / `-l`.

## 4. Rollout (on the provisioned machine)

```bash
# 1. one-time backfill, resumable; ~632 candidates ≈ a few batched runs of 50
python3 src/pipeline_v2/enrich.py --missing-descriptions --llm-fallback --batch-size 50

# 2. verify golden-table fill (expect album_description → ~100%)
bq query --use_legacy_sql=false '
  SELECT COUNTIF(album_description IS NULL OR album_description = '') AS empty_desc,
         COUNT(*) AS total
  FROM `secret-compass-181513.spotify_v2.album_enriched_metadata`'

# 3. spot-check ~10 LLM-authored rows against ~/.cache_spinsleeve/llm_summary/
#    checkpoint.json (the provenance audit) — taste-check before shipping

# 4. rematerialization + Datastore invalidation happen automatically at the end
#    of run_enrichment; live digs pick descriptions up on next catalog fetch

# 5. rebuild the shipped snapshot + dense matrix so in-crate vectors encode the
#    new text, then re-run the golden eval before deploying the new assets
```

## 5. Risks & mitigations

| Risk | Mitigation |
|---|---|
| LLM hallucination on obscure albums | conservative prompt + refusal clamp (empty on low confidence); checkpoint = full provenance audit; spot-check before shipping |
| Overwriting good text | golden MERGE `COALESCE(NULLIF(...))` already protects existing descriptions |
| Silent cost growth in scheduled runs | fallback is opt-in per invocation; kill switch env `ENRICH_LLM_FALLBACK=0` |
| Refusal-shaped / junk answers | length + sentence clamps in `parse_summary` |
| Scrapers get fixed later, LLM text now canonical | COALESCE prefers new scraper text over empty, but LLM text won't be *replaced* by later better scraper text — acceptable v1 trade-off, noted here (could add a source column in a schema migration if it ever matters) |

## 6. Cost & effort

- ~632 one-time LLM calls on gemini-flash-lite (short prompts, 300 max output
  tokens) ≈ **pennies**; ~15–30 min paced like the scraper loop.
- Effort: ~1 day including verification. Complexity: **Low–Medium**.
- Referee: golden-table fill count + vibe golden eval (in-crate panel) before/after.

## 7. Follow-ups (not this PR)

- `enriched_styles` / `album_genres` are 0% — backfill or delete from the `+Inst`
  corpus string once descriptions land.
- Rebuild + redeploy of `catalog_cache.json` / `embeddings_minilm.npy` after the
  backfill (ships with the next vector refresh).
- Embedder A/B (MiniLM vs Qwen3-Embedding-0.6B) — only after this lands, per §2.
