# APP-20: Deep Gatefold — Album Narrative & Critical Reception Enrichment

> Status: **In progress (PR #42): Tier A pipeline, album page/overlay, shared turntable, and version-aware caching built; Tier B deferred; prod rollout pending sign-off** | Depends on: `APP-16` (two-tier enrichment, `canonical_album_key`), `APP-18` (semantic classification), `APP-19` LLM secrets/runbook pattern
> Owner: Serge Bouschet

---

## 1. Problem & Goal

The gatefold section **"Album Narrative & Critical Reception"** (rendered in
`src/report_v2/templates/explorer.html`, `pals.html`, `recommend.html`) is currently fed by
`APP-16` enrichment, which has three structural weaknesses:

1. **Shallow narrative.** `fetch_wikipedia_data()` in `src/pipeline_v2/enrich.py` only fetches the
   MediaWiki REST summary (intro extract). The full article — `Background`, `Recording`,
   `Critical reception`, `Legacy` sections — is never retrieved, even though it is the single
   richest free source of album narrative and review digest.
2. **Winner-takes-most coverage.** Wikipedia covers best-selling albums well; less-known artists
   frequently have no article at all, leaving the gatefold to fall back on a 500-char Discogs
   `notes` string.
3. **Scores without prose.** Pitchfork/Metacritic/AllMusic/Guardian scores are scraped out of
   wikitext tables, but no review *text* (quotes, consensus, critic perspective) is captured.

**Goal:** extend the `APP-16` two-tier architecture with additional raw sources and an LLM
synthesis stage that composes a structured, fully attributed gatefold narrative
(`background`, `sound_and_style`, `critical_reception`, `legacy`) with per-publication quotes
and scores — with materially better coverage for long-tail artists.

**Explicit non-goals:** scraping sources whose ToS prohibit it (Metacritic, RateYourMusic,
Album of the Year, AllMusic direct); real-time enrichment on hot read paths; replacing
`APP-16` classification (`macro_genre`, `derived_moods`, `descriptive_tags`).

---

## 2. Source Landscape (research summary)

How commercial streaming does it: Spotify/Apple-class services license editorial from
**TiVo Music Metadata (Xperi, formerly Rovi/AMG/AllMusic)** — staff-written bios and album
reviews across 5M+ albums — and historically used **Genius** for lyric-context features.
Coverage is editor's discretion, which is why long-tail artists are underserved there too.
Licensing TiVo is the quality ceiling but is contract/paid; it is listed as a future option,
not in scope for `APP-20`.

### Tier A — Free/open sources (in scope, Phase 1–2)

| Source | Adds | Access | Keying |
|---|---|---|---|
| **Wikipedia full article** | `Background`, `Recording`, `Critical reception`, `Legacy` section extracts | MediaWiki `action=query&prop=extracts&explaintext` (full) and `action=parse&prop=sections` (section targeting) | Already resolved title in `enrichment_raw_wikipedia` |
| **Wikidata** | Review score (P444) with source qualifier, external IDs (Metacritic / AllMusic / Pitchfork / Discogs deep links) | `wbgetentities` / SPARQL, free | Wikipedia page → `pageprops.wikibase_item` |
| **Last.fm API** (free key) | Album wiki, artist bio, top tags, listener counts (tag vocabulary for un-wikipedied albums) | `album.getInfo`, `artist.getInfo` | Artist+album, or MusicBrainz ID |
| **TheAudioDB** (free key, ~30 req/min) | Album/artist editorial descriptions, moods, themes, community scores | `album.php`, `searchalbum.php` | Artist+album search |
| **CritiqueBrainz** (MetaBrainz) | CC-licensed community reviews (safe to store & display verbatim) | Free Web API | **MusicBrainz release-group ID — already stored** by `fetch_musicbrainz_data()` |
| **ListenBrainz** (optional) | Coverage/popularity signal for ranking which albums deserve long-tail fetch | Free API | MBID / recording-msid |

### Tier B — Long-tail review retrieval (deferred)

**Deferred in PR #42:** no search provider/key is configured; this is not part of the current deployment.

No single database covers obscure artists. For albums still uncovered after Tier A:

- Use an **LLM-oriented web-search API** (Exa / Tavily / Brave Search API — decision in §12)
  with a bounded query, e.g. `"<artist>" "<album>" review pitchfork OR quietus OR stereogum OR popmatters OR exclaim`.
- Fetch the top **N=3** result pages (HTML → text), truncate to a token budget, and hand to the
  synthesis stage as candidate review material **with URLs**.
- Outlets with genuine long-tail depth and no APIs: The Quietus, Stereogum, PopMatters,
  Exclaim!, Dusted, Sputnikmusic, Tiny Mix Tapes (archived), Bandcamp Daily. **Bandcamp**
  album pages additionally carry artist-written liner notes/credits for indie releases;
  MusicBrainz URL relations can supply the link.
- One fetch per album, then cached permanently in BigQuery — request volume stays negligible
  and is materially gentler than crawler-based approaches.

### Tier C — Prohibited / out of scope

| Source | Why out |
|---|---|
| **Metacritic, RateYourMusic, Album of the Year** | No public API; ToS prohibit scraping; RYM actively blocks bots. Sonemic data access (register-interest) is the legitimate future route |
| **AllMusic direct** | Cloudflare-protected; editorial owned by TiVo/Xperi. Route via licensing or skip |
| **TiVo/Xperi Music Metadata** | Commercial licensing; revisit only if budget justifies Spotify-parity copy |
| **1001 Albums-style book content** | Copyrighted print editorial |

---

## 3. Feature Overview & Gatefold Contract

The gatefold's "Album Narrative & Critical Reception" block switches from one blob of text to
composable, attributed sections. All sections are optional and independently hidden when absent
(never render "no data" placeholders).

```json
{
  "pull_quote":         "<=20-word editorial hero line (from reception or narrative)",
  "pull_quote_source":  "Pitchfork",
  "background":         "2–4 sentence origin/story paragraph",
  "sound_and_style":    "2–3 sentence sonic description with genre/mood vocabulary",
  "critical_reception": [
    {"publication": "Pitchfork", "quote": "<=25 words", "score": "8.4/10",
     "url": "https://...", "source": "wikipedia|web_review"}
  ],
  "legacy":             "1–3 sentences on reissue/retrospective standing (may be null)",
  "provenance":         {"background": ["wikipedia:Background"], "...": ["..."]},
  "narrative_quality_score": 0.0-1.0,
  "narrative_extractor_version": "app20-1.0"
}
```

### 3.1 Album Page & Overlay Narrative Presentation

**As-built scope (PR #42):** this contract applies to the server-rendered `/album/<id>` page and the crate's client-side overlay. Pals and recommend retain their existing APP-16 modal layout and album links; no shared gatefold-partial migration is implied.

- **Hero pull-quote:** render `pull_quote` and its attribution only when present.
- **The Story / The Sound:** render `background` and `sound_and_style` independently, with APP-16 genre/mood/tag chips when available.
- **Critical reception:** render score chips and linked publication entries when present. The album page has no right-side anchor rail.
- **Legacy and provenance:** render optional legacy text and source links; do not render an empty provenance block.
- **Fallback:** use the APP-16 description when no golden narrative exists, and hide empty sections. The current implementation does not add a separate long-narrative toggle.

### 3.2 Full-Page Gatefold and Crate Overlay (`/album/<album_id>`)

**As-built decision (PR #42): dual entry points; modal and page coexist.** Direct deep links and refreshes use the authenticated, server-rendered `/album/<album_id>` route (plus `/beta` alias). The route delegates data assembly to `services/album.py`; both album queries are scoped by the session `user_id`.

- **Crate navigation:** sleeve/artwork clicks call `openAlbumPage()` in `explorer.html`. The existing crate DOM stays alive, the URL is updated with `history.pushState`, and the overlay fetches the narrative and tracklist APIs. Back/`popstate` closes the overlay and restores the crate state. This is a client-side overlay, not a server-rendered fragment fetch-swap.
- **Modal:** the existing `openGatefold()` quick-glance modal remains. Pals and recommend keep their existing album links and modal behavior; the overlay/turntable is not ported to those templates.
- **Shared partials:** only `partials/turntable.html` and `partials/turntable.js` are shared by the album page and explorer. The broader `partials/gatefold/*` extraction is deferred.
- **Page content:** artwork, title/artist/year/label, score chips, SpinSleeve full-album playback, Spotify/Apple links, narrative sections, linked reception, tracklist with 30-second previews, personnel, and provenance when present. The listening-history/monthly-plays chart is intentionally omitted from the page load; `total_plays` and `monthly_plays` remain null until a cached implementation is chosen.
- **Cache freshness:** page and narrative memory caches are keyed by `(user_id, album_id)`, retain a 300-second TTL, and store `(prompt_version, generated_at)`. The fast path compares the cached prompt version with the shared `APP20_PROMPT_VERSION` before any BigQuery read, so repeat loads do not query BigQuery. Pipeline and web deployments must use the same `APP20_PROMPT_VERSION` value. A prompt bump rebuilds both page and overlay data; same-version raw updates wait for TTL (`shortcut: use inputs_hash for immediate detection`).
- **Deferred rollout:** no `?gatefold_page=1` flag, fetch-swap migration, modal slimming, or modal deletion is implemented. Those require a separate product decision.

---

## 4. Pipeline Architecture (extends `APP-16` two-tier model)

```
Cloud Run Job (enrich.py, daily batch)
  │
  ├─ Stage R1: Raw collectors (per album, deduped by canonical_album_key)
  │    ├─ fetch_wikipedia_full_sections()   → enrichment_raw_wikipedia (new section payloads)
  │    ├─ fetch_wikidata_album()            → enrichment_raw_wikidata      (new)
  │    ├─ fetch_lastfm_album()              → enrichment_raw_lastfm        (new)
  │    ├─ fetch_theaudiodb_album()          → enrichment_raw_theaudiodb    (new)
  │    └─ fetch_critiquebrainz_reviews()    → enrichment_raw_critiquebrainz(new)
  │
  ├─ Stage R2 (deferred): Long-tail review fetch (ONLY if Tier A yields no review prose)
  │    └─ fetch_web_reviews(search_api)     → enrichment_raw_web_reviews   (new, N=3 pages)
  │
  └─ Stage S:  LLM synthesis job (separate batch, budgeted)
       └─ raw piles → Gemini (APP-19 secrets/provider pattern)
            → album_narrative golden table + recompute enrichment_quality_score
```

Key decisions:

1. **New raw tables, not new columns on existing raw tables.** Each source stays append-only,
   partitioned by `DATE(fetched_at)`, clustered by `canonical_album_key` — same shape as
   `enrichment_raw_discogs` (schema in §5). This keeps `APP-16` tables untouched and lets
   Tier-2 synthesis re-run without re-fetching.
2. **`enrichment_raw_wikipedia` gains full-section payloads** (`background_text`,
   `recording_text`, `critical_reception_text`, `legacy_text`, `sections_json`) as additive,
   NULL-able columns. Existing summary columns remain populated for backward compatibility.
3. **Synthesis is a separate job** (`src/pipeline_v2/narrative.py`) run after enrichment:
   selects albums with raw input but no golden narrative, batches LLM calls, writes
   `album_narrative`. No LLM call ever happens on a user request path (mirrors `APP-19B`
   pre-warm discipline).
4. **Long-tail budget control (deferred with Tier B):** Stage R2 runs only for albums with zero review prose after
   Tier A, ordered by listener weight (plays + Last.fm listeners + ListenBrainz), capped at
   `APP20_WEB_FETCH_DAILY_BUDGET` (default 100 albums/day). Cache hit = never re-fetch.
5. **Rate limiting:** Tier A collectors use timeouts, a 429 retry, and source-specific sleeps. The shared token-bucket and search-api quota work is deferred with Tier B; no `ratelimit.py` is currently shipped.

### 4.1 Album ↔ Source Matching & Candidate Resolution

**Problem:** the current fetchers resolve sources by taking the first search hit
(`results[0]` in `fetch_discogs_data()`, `rgs[0]` in `fetch_musicbrainz_data()`, substring
title matching in `fetch_wikipedia_data()`). For badge data a wrong join is a cosmetic bug;
for `APP-20` it is fatal — a wrong match feeds the LLM synthesizer, which will confidently
write a narrative about **the wrong album** and the gatefold presents it as editorial truth.
Every added source multiplies the risk.

**Matching ladder (per source, in order — never search when an ID path exists):**

1. **ID-first joins (zero ambiguity):**
   - Spotify/Apple Music `album_id` → `album_provider_ids` → `canonical_album_key` (existing `APP-16` bridge).
   - MusicBrainz release-group ID (already stored by `fetch_musicbrainz_data()`) → CritiqueBrainz,
     Last.fm (`mbid` parameter), TheAudioDB, ListenBrainz.
   - Wikipedia title (already resolved) → `pageprops.wikibase_item` → Wikidata → review scores + external IDs.
2. **Scored search fallback** (only when no ID path): a shared matcher module
   (`src/pipeline_v2/matching.py`) normalizes both sides (diacritics folded, punctuation
   stripped, leading `The ` dropped, `clean_search_term()` edition stripping reused, editions
   normalized via `compute_canonical_album_key()` semantics) and scores candidates on **both
   artist and title**: exact normalized equality > token-set match > fuzzy ratio
   (`rapidfuzz`/`difflib`, ≥0.85 threshold). Penalties for `live`, `greatest hits`,
   `soundtrack`, `tribute`, `karaoke`, `various artists`; MusicBrainz candidates additionally
   filtered by `primary-type: album` (unless the album is known to be otherwise) and
   artist-name disambiguation checked.
3. **Reject-on-ambiguity:** if the top two candidates score within a small margin (≤0.03),
   resolve to **no match** — a missing narrative beats a wrong one (fallback chain §8 handles
   the empty case). Wrong-match is strictly worse than no-match by design.
4. **Consensus boost:** when two independent sources resolve to the same release via ID
   (e.g. MBID shared by CritiqueBrainz and Last.fm), the match is confirmed and
   `confidence_score` raised; sources that only agree via search get no boost.

**Auditability & reprocessing:**

- Every raw-table row gains `match_status` (`id | search | ambiguous | none`) and
  `match_score FLOAT64`; ambiguous candidates keep their top-2 records in `raw_payload` for
  admin review. Synthesis **refuses** rows with `match_status in ('ambiguous', 'none')` for
  that source — partial source coverage is fine, wrong coverage is not.
- Matching is versioned with `extractor_version`; bumping it re-runs matching over cached
  `raw_payload` without refetching sources.
- The existing `results[0]` behaviours in Discogs/MusicBrainz fetchers remain unchanged in the
  current deployment; migrating them to the shared matcher is deferred.

---

## 5. BigQuery Schemas (feature-suffixed during build per guardrails)

New Tier-1 raw tables share the `APP-16` raw shape:
`canonical_album_key STRING`, `fetched_at TIMESTAMP NOT NULL`, `extractor_version STRING`,
`confidence_score FLOAT64`, `raw_payload JSON`, `match_status STRING` (`id | search | ambiguous | none`, §4.1),
`match_score FLOAT64`, plus source columns:

- `enrichment_raw_wikidata`: `wikidata_qid`, `review_score`, `review_score_source`,
  `external_ids JSON` (metacritic/allmusic/pitchfork/discogs links)
- `enrichment_raw_lastfm`: `lastfm_url`, `album_wiki`, `artist_bio`, `top_tags STRING`,
  `listeners INT64`, `playcount INT64`
- `enrichment_raw_theaudiodb`: `tadb_album_id`, `tadb_description`, `tadb_score`,
  `tadb_mood`, `tadb_theme`, `tadb_url`
- `enrichment_raw_critiquebrainz`: `cb_release_group_id`, `reviews JSON`
  (`[{text, rating, license, author, url}]`)
- `enrichment_raw_web_reviews` (deferred with Tier B): `search_query`, `results JSON`
  (`[{url, title, published_on, extracted_text}]`), `fetch_status`

New Tier-2 golden table `album_narrative`:

- `canonical_album_key STRING` (clustered), `generated_at TIMESTAMP NOT NULL`,
  `model_id STRING`, `prompt_version STRING`
- `background STRING`, `sound_and_style STRING`, `legacy STRING`
- `critical_reception JSON` (publication/quote/score/url/source records)
- `provenance JSON`, `source_urls JSON`
- `narrative_quality_score FLOAT64` (function of source count, diversity, quote availability)

Golden `album_enriched_metadata` gains one additive column `has_narrative BOOL` for cheap
filtering; the narrative itself is served from `album_narrative`.

---

## 6. LLM Synthesis Contract

- Provider/secret handling: reuse the `APP-19` LLM runbook (secret mounting + provider switch).
- Input per album: full Wikipedia sections, Last.fm wiki/tags, TheAudioDB description,
  CritiqueBrainz reviews, web-review extracts (if any), existing Discogs notes. Token-capped
  (~6k input tokens; truncate longest first, preserve all URLs).
- Output: strict JSON matching §3, no free prose outside fields. Hallucination guardrails:
  - Every `critical_reception` entry **must** carry a `url` present in the input material;
    entries without a matching source URL are dropped by a post-validation step.
  - `background`/`legacy` claims are synthesis-only (no new facts invented); validator checks
    claim-entity overlap against input text (token overlap heuristic) and flags low overlap
    for `narrative_quality_score` penalty.
  - Never quote >25 words from non-CC sources; reject synthesis output that embeds
    unattributed quotes by re-running once, then falling back to raw extracts.
- Idempotent: same inputs + prompt version → deterministic reuse; re-synthesis only on
  `prompt_version` bump or new raw rows.

---

## 7. Attribution & Licensing Rules (liner-notes ethics)

- Every rendered section displays compact source chips with links ("Wikipedia · Pitchfork ·
  CritiqueBrainz") — the gatefold behaves like a properly credited booklet.
- Verbatim reproduction limits: CC-BY(-SA) sources (Wikipedia, CritiqueBrainz) may be shown at
  length with attribution; all other sources only via ≤25-word quotes plus link.
- Store `license` alongside each CritiqueBrainz review in raw payload.
- No ToS-prohibited scraping (Tier C list) at any stage.

---

## 8. Fallback Chain (never fail, never empty)

1. `album_narrative` golden row (best)
2. `APP-16` `description` + scraped review scores (current behaviour, unchanged)
3. Discogs `notes` (current behaviour)
4. Empty gatefold section (as today) — UI unchanged when nothing exists

---

## 9. Cost & Latency Model

Assume ~200 albums/day in enrichment backlog, ~10k album catalog:

- Raw Tier A: free APIs, ~5 req/album, well inside limits; zero direct cost.
- Stage R2 long-tail (deferred): ≤100 search+fetch/day × ~8k tokens pages ≈ 0.8M tokens/day ceiling if reopened.
- Synthesis: ~1.5k input + 500 output tokens/album × 200/day ≈ 0.4M tokens/day with the
  `APP-19` configured provider (Gemini Flash tier) — pennies/day; hard stop via daily budget flag.
- Serving: user-scoped page assembly with version-aware memory caches; cached loads perform a lightweight latest-version read.

---

## 10. Files Changed / Created

| Path | Change |
|---|---|
| `src/pipeline_v2/enrich_app20.py` | Tier A collectors, raw-table setup, and QA batch runner |
| `src/pipeline_v2/matching.py` | Shared candidate normalization, scoring, and ambiguity matching |
| `src/pipeline_v2/narrative.py` | Batch LLM synthesis, validation, `album_narrative` writer, and `PROMPT_VERSION` |
| `src/report_v2/routes/album.py` | Authenticated album page and narrative API routes |
| `src/report_v2/services/album.py` | User-scoped page assembly and version-aware memory caches |
| `src/report_v2/templates/album.html` | Full album page |
| `src/report_v2/templates/explorer.html` | Crate overlay, dual entry, and retained quick-glance modal |
| `src/report_v2/templates/partials/turntable.*` | Shared SpinSleeve player partials |
| `src/report_v2/app.py`, `app_config.py` | Blueprint registration, QA dataset, and import-path support |
| `src/report_v2/templates/pals.html`, `recommend.html` | Existing album links retained; no overlay port |
| `tests/test_app20_*.py` | Mocked pipeline, template, tenant/auth, and cache regression tests |
| `spinsleeve_gatefold_page_mockup.html` | Static design reference; not a runtime dependency |

---

## 11. Test Plan (unit, all mocked HTTP/SDK)

1. `fetch_wikipedia_full_sections` — section split on fixture wikitext; discography/redirect guards; remaster-name cleaning (reuse `clean_search_term`).
2. Each new collector — fixture JSON → typed dict; 429/timeout → `{}` (never raises).
2b. Matcher (`matching.py`) — fixture candidate sets cover exact/token/fuzzy scoring, edition penalties, ambiguity rejection, and ID-first behavior. Migration of legacy Discogs/MusicBrainz fetchers to the shared matcher is deferred.
3. Long-tail gate — deferred with Tier B; no current deployment coverage is claimed.
4. Synthesis validator — fabricated URL without matching source is dropped; >25-word non-CC quote rejected; valid fixture passes end-to-end into `album_narrative` row (mock BQ client).
5. Gatefold page/overlay — route renders with/without golden narrative; crate overlay updates the URL via `pushState` and preserves the crate DOM on back; direct deep links render the full page. Tenant filtering, API auth, and cache-version behavior have focused mocked tests.
6. Template rendering — narrative sections render/hide correctly; source chips link correctly; shared turntable partials render on the album page and explorer. Pals/recommend retain their existing album links.
7. Guardrail compliance — no writes to production tables in tests (feature-suffixed fixtures only).

---

## 12. Rollout

1. **Phase 1/2 (Tier A):** collectors, synthesis, album page, and crate overlay are implemented; focused tests pass, with live QA and production rollout still pending.
2. **Phase 3 (Tier B):** deferred; no search provider/key is configured.
3. **Cache freshness:** implemented with TTL plus shared `APP20_PROMPT_VERSION` invalidation in both page and overlay paths; same-version raw updates use TTL expiry.
4. **Backfill:** production backfill/enrichment remains pending explicit human sign-off and must use the QA dataset first.
5. **Gatefold rollout:** dual page/overlay entry with the existing modal is the current behavior. A future fetch-swap migration, broader shared partials, or modal slimming requires separate approval.
6. Explicit human sign-off is required before any production BigQuery DDL/DML or live deployment.

---

## 13. Open Questions (block nothing; resolve during build)

1. Search-API provider for deferred Stage R2 (Exa vs. Tavily vs. Brave): revisit only if Tier B is reopened.
2. Sonemic (RYM) data-access registration — worth pursuing for community ratings at scale?
3. TiVo/Xperi licensing — defer until a funding model exists.
4. Non-English albums: synthesize in English from native sources, or preserve source language?
