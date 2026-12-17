# APP-20: Deep Gatefold — Album Narrative & Critical Reception Enrichment

> Status: **Spec (not yet built)** | Depends on: `APP-16` (two-tier enrichment, `canonical_album_key`), `APP-18` (semantic classification), `APP-19` LLM secrets/runbook pattern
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

### Tier B — Long-tail review retrieval (in scope, Phase 3)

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

### 3.1 Gatefold Layout & Metadata Presentation (UI Contract)

The goal is a gatefold that *visually organizes* the additional metadata instead of appending
another prose blob. The current layout renders one italic paragraph (`#modalDescription`), a
flat score-chip row (`#modalScores`), tracklisting, and personnel — see the live structure in
`src/report_v2/templates/explorer.html` (`<!-- Liner Notes & Reordered Sections (APP-01 Sequence) -->`)
and the same block in `pals.html` / `recommend.html`. A static design mockup accompanies this
spec: `spinsleeve_gatefold_narrative_mockup.html`.

**Narrative block layout (replaces the single paragraph):**

1. **Hero pull-quote** — `pull_quote` in larger italic serif-feel type with em-dash attribution
   ("— Pitchfork"). Rendered only when a quote exists; the visual anchor of the block.
2. **"The Story"** (`background`) — regular prose under the existing mono-uppercase section
   header style (`text-[10px] font-mono uppercase tracking-wider text-gray-400`).
3. **"The Sound"** (`sound_and_style`) — prose directly beneath, with the APP-16 semantic tag
   strip (`#modalSemanticTags`, currently recommend.html-only) relocated here in **all three
   templates** for parity.
4. **Critical Reception panel** — an inset card (`bg-gray-800/40 rounded-lg border border-gray-800 p-3`)
   containing: (a) the existing score-badge chip row (Metacritic / Pitchfork / AllMusic /
   Guardian / Discogs), and (b) up to 3 reception entries, each a one-line quote fragment with
   publication, score, and an external-link icon opening `url`. The right-side anchor rail's
   ⭐ anchor retargets from `#modalScores` to this panel (`#modalReceptionSection`); the 📖
   anchor keeps targeting the narrative block.
5. **Legacy note** (`legacy`) — single short italic line under the reception panel, hidden when null.
6. **Provenance footer** — compact mono line: `Compiled from Wikipedia · Pitchfork · Last.fm · CritiqueBrainz`
   with links, derived from the `provenance` JSON. Liner-notes-ethics made visible (spec §7).

**Progressive disclosure & degradation:**

- Sections render/hide independently (no placeholders); templates must not depend on the
  golden narrative existing.
- **Fallback parity:** when only the legacy `APP-16` description exists (no golden row), the
  block renders exactly today's single-italic-paragraph layout — zero regression for
  un-enriched albums.
- Narrative > ~900 chars truncates behind an inline "Read full liner notes" toggle
  (no new modal; expands in place, consistent with gatefold interaction patterns).
- Mobile: reception entries stack; the anchor rail is already `hidden lg:flex` and unchanged.

### 3.2 Full-Page Gatefold Migration (`/album/<album_id>`)

**Decision (user-approved on PR #17): dual entry points, modal and page coexist.** Clicking
the album artwork/sleeve anywhere opens the full album narrative page at `/album/<album_id>`;
the existing open-book (📖) gatefold icon keeps opening the in-page modal for a quick glance.
The gatefold modal survives cutover but stops accumulating new surfaces: all deep content
(APP-20 narrative, reception, listening history) is page-only. This ends the
pattern of bolting every new metadata surface (APP-01, APP-16, APP-19B, APP-20) onto a cramped
three-times-duplicated modal.

* **Route & layers (strict invariants):**
  - New blueprint `src/report_v2/routes/album.py`: `GET /album/<album_id>` + `/beta/album/<album_id>`
    alias (same dual-registration pattern as existing crate routes). Renders `templates/album.html`.
  - Data assembly in `src/report_v2/services/album.py`: golden `album_narrative` +
    `album_enriched_metadata` joins on `canonical_album_key`, per-user overlay (plays, saved
    state, inscriptions) filtered by `user_id`, preview/tracklist reuse of existing services.
    Route handles HTTP only.
  - Authentication follows the app-wide session model (no public unauthenticated album pages;
    `BRAND-01` landing page remains the public surface).
* **Modal cutover (slim, don't delete):**
  - The full sleeve on crate cards becomes a navigation target: `click` on the artwork opens
    `location.assign('/album/' + album.album_id)` (soft-navigated per the model below), while
    the existing open-book icon retains `openGatefold(album)` → modal. Both are real
    `<button>`s/links with distinct accessible names; the sleeve target must not conflict with
    hover-preview or play interactions (stop propagation ordering documented in the build).
  - After cutover: strip the modal back to its current APP-01/APP-16 surfaces (no narrative or
    reception additions); remove the mobile compact header block only if unused.
    Hover-preview cards are untouched.
  - The §3.1 layout contract (hero pull-quote, Story/Sound, reception panel, provenance footer)
    transfers to the page verbatim.
* **Shared partials (dedupe 3 templates):**
  - Extract gatefold sections into `src/report_v2/templates/partials/gatefold/`:
    `hero.html` (cover, title, artist, platter/player, score badges, Spotify/Apple links),
    `narrative.html` (pull-quote, Story, Sound + tag strip), `reception.html` (panel per §3.1),
    `tracklist.html` (APP-01 side splits), `personnel.html`, `provenance.html`.
  - The album page composes these partials; templates import only what they still need.
* **Page layout:**
  - Desktop two-column: left sticky rail — artwork, virtual platter + 30s needle-drop player,
    score badges, external deep links; right column — narrative sections, critical reception,
    legacy, tracklisting, listening history (plays per month), personnel, provenance, and room
    for future surfaces (related albums via Crate Digger hooks, APP-11 inscriptions).
  - **No sticky section index (user-approved on PR #17):** the right-edge anchor rail is not
    carried over — a single page scrolls naturally; browser find/scroll suffices.
  - **No empty sections (user-approved on PR #17):** every section (reception, listening
    history, personnel, etc.) renders only when its data exists for the album — a section
    header with no content is never displayed. Per-album pages therefore vary in length;
    the fallback chain (§8) decides what remains.
* **Navigation model — soft navigation over a fully server-rendered page (user-approved):**
  - The page MUST be fully server-renderable at `GET /album/<album_id>` (deep links, refresh,
    no-JS fallback all land here). This is the baseline and the link-sharing mechanism:
    album URLs are real, copy-pasteable, and shareable.
  - On crate→gatefold clicks, the client fetches the server-rendered gatefold (same shared
    partials, standalone fragment) and swaps it into a container, updating the URL via
    `history.pushState`. The crate page never unloads.
  - **Hard requirement — zero audio interruption:** the page-level `activeAudio` element
    (APP-08 30s needle-drop) is untouched by the swap; playback continues exactly as it does
    with today's modal (`currentHoverKey` continuity preserved).
  - **Hard requirement — lossless crate state:** filters, sort, view scope, digger results
    (`currentCandidateAlbums`), and scroll position are never destroyed by navigation. Back
    (browser back via `popstate`, forward re-swap, or the in-app `← Back to Crate` button)
    restores the exact crate state — same filters applied, same dig results rendered — with a
    post-return hook to refresh visible card badges (owned/played) if the gatefold mutated them.
  - `history.state` carries the minimal swap context (`{gatefold: album_id}`) so back/forward
    re-swap deterministically; the crate grid snapshot stays in the live DOM.
  - The in-app `← Back to Crate` button and deep-link arrivals default to `← Back to Explorer`;
    deep-link loads bootstrap the full page (no swap layer needed).
  - Edge handling: single history level per crate⇄gatefold pair (no double-push); `pageshow`
    bfcache restores identically; virtual pageview emitted on each swap for analytics.
* **Performance & cost:**
  - Zero-latency target preserved: golden tables are global (no per-user scans); Datastore
    caches reused; `maximum_bytes_billed` on any ad-hoc query; APP-19B three-tier gatefold
    support for unowned/discovery albums with the same fallback chain (§8).
  - Per-album `<title>` / meta description for shareable links (authenticated audience only).
* **Rollout:** Phase 4 in §12 — page behind `?gatefold_page=1` opt-in flag → cutover default →
  modal deletion commit. Feature-suffixed validation before sign-off per guardrails.

**Data plumbing:** all of the above is served from the golden `album_narrative` row joined in
`src/report_v2/services/catalog.py` / `services/album.py` (§4); the page template receives the
structured object server-side — no additional client fetches beyond preview/tracklist reuse.

Serving rules:

- Read path joins `album_narrative` (golden, §4) on `canonical_album_key` in
  `src/report_v2/services/catalog.py`; zero additional BigQuery calls beyond the existing join.
- Templates render `critical_reception` as chips: publication + score + quoted fragment,
  each linking to `url` (full attribution, like a liner-notes credits page).
- Quotes are capped at ≤25 words per publication; only **CC-licensed** sources
  (CritiqueBrainz, Wikipedia text) may be reproduced at greater length.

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
  ├─ Stage R2: Long-tail review fetch (ONLY if Tier A yields no review prose)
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
4. **Long-tail budget control:** Stage R2 runs only for albums with zero review prose after
   Tier A, ordered by listener weight (plays + Last.fm listeners + ListenBrainz), capped at
   `APP20_WEB_FETCH_DAILY_BUDGET` (default 100 albums/day). Cache hit = never re-fetch.
5. **Rate limiting:** per-source token-bucket (Wikipedia 1 rps w/ polite UA, TheAudioDB 0.5 rps,
   Last.fm 1 rps, search API per provider quota); exponential backoff on 429/5xx; all timeouts
   5s like existing fetchers.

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
- The existing `results[0]` behaviours in Discogs/MusicBrainz fetchers are migrated onto the
  shared matcher as part of Phase 1 (behavior-preserving for exact hits, safer for the rest).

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
- `enrichment_raw_web_reviews`: `search_query`, `results JSON`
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
- Stage R2 long-tail: ≤100 search+fetch/day × ~8k tokens pages ≈ 0.8M tokens/day ceiling.
- Synthesis: ~1.5k input + 500 output tokens/album × 200/day ≈ 0.4M tokens/day with the
  `APP-19` configured provider (Gemini Flash tier) — pennies/day; hard stop via daily budget flag.
- Serving: one pre-joined golden row per album; no added read-path latency.

---

## 10. Files Changed / Created

| Path | Change |
|---|---|
| `src/pipeline_v2/enrich.py` | Upgrade `fetch_wikipedia_data()` to full-section extraction; add collectors for wikidata/lastfm/theaudiodb/critiquebrainz + raw-table writes; Stage R2 long-tail fetcher |
| `src/pipeline_v2/matching.py` | **New** — shared album↔source matcher (normalization, artist+title scoring, ambiguity rejection, `match_status`) used by all fetchers (§4.1) |
| `src/pipeline_v2/narrative.py` | **New** — LLM synthesis job, validation, `album_narrative` writer |
| `src/pipeline_v2/ratelimit.py` | **New** — shared token bucket + backoff helper for fetchers |
| `src/report_v2/services/catalog.py` | Join `album_narrative` into gatefold payload builders |
| `src/report_v2/templates/explorer.html`, `pals.html`, `recommend.html` | §3.1 narrative layout during transition; after cutover: gatefold modal markup + JS removed, `openGatefold()` becomes a fetch-swap + `pushState` navigation (§3.2) |
| `src/report_v2/routes/album.py`, `src/report_v2/services/album.py`, `src/report_v2/templates/album.html` | **New** — full-page gatefold route + data assembly + page template (§3.2) |
| `src/report_v2/templates/partials/gatefold/*.html` | **New** — shared gatefold section partials (hero, narrative, reception, tracklist, personnel, provenance) |
| `spinsleeve_gatefold_narrative_mockup.html` | **New** — standalone static design mockup (Tailwind CDN, two sample albums: rich long-tail + sparse fallback) mirroring the live gatefold classes |
| `spinsleeve_gatefold_page_mockup.html` | **New** — static full-page gatefold mockup (two-column layout, back button, listening-history chart) |
| `tests/` | Unit tests (all HTTP mocked) per §11 |

---

## 11. Test Plan (unit, all mocked HTTP/SDK)

1. `fetch_wikipedia_full_sections` — section split on fixture wikitext; discography/redirect guards; remaster-name cleaning (reuse `clean_search_term`).
2. Each new collector — fixture JSON → typed dict; 429/timeout → `{}` (never raises).
2b. Matcher (`matching.py`) — fixture candidate sets: exact/token/fuzzy scoring on artist+title; edition/compilation penalties; ambiguity margin → `no match`; ID-first path bypasses search; `match_status`/`match_score` written to raw rows; Discogs/MusicBrainz fixtures previously resolved via `results[0]` verified against the shared matcher.
3. Long-tail gate — no review prose triggers R2; existing prose skips; daily budget enforced.
4. Synthesis validator — fabricated URL without matching source is dropped; >25-word non-CC quote rejected; valid fixture passes end-to-end into `album_narrative` row (mock BQ client).
5. Gatefold page — route renders with/without golden narrative row; unowned three-tier fallback; crate→gatefold swap updates URL via `pushState` and does not interrupt `activeAudio`; popstate back/forward re-swap; crate state (filters, sort, dig results, scroll) intact after return; direct deep-link load renders the full page.
6. Template rendering — narrative sections render/hide correctly; source chips link correctly; shared partials render identically on the page.
7. Guardrail compliance — no writes to production tables in tests (feature-suffixed fixtures only).

---

## 12. Rollout

1. **Phase 1 (Tier A):** Wikipedia full sections + Wikidata + CritiqueBrainz (zero new keys needed beyond free registrations).
2. **Phase 2:** Last.fm + TheAudioDB collectors; narrative synthesis job; gatefold UI sections.
3. **Phase 3:** Long-tail web review fetch (choose provider in open questions), budgeted.
4. **Backfill:** nightly job order = heavy-rotation albums → owned albums → unowned; feature-suffixed tables until sign-off, then promote per `APP-16` pattern.
5. **Phase 4 — Gatefold page cutover (§3.2):** ship `/album/<album_id>` behind `?gatefold_page=1` → validate narrative/reception rendering + crate state restoration + dual entry (sleeve click → page, 📖 icon → modal) → flip default → slim the modal in the three crate templates (§3.2).
6. Explicit human sign-off required before any BigQuery DDL/DML or live deployment (guardrails §1).

---

## 13. Open Questions (block nothing; resolve during build)

1. Search-API provider for Stage R2 (Exa vs. Tavily vs. Brave): pick on price/quote-quality after Phase 2.
2. Sonemic (RYM) data-access registration — worth pursuing for community ratings at scale?
3. TiVo/Xperi licensing — defer until a funding model exists.
4. Non-English albums: synthesize in English from native sources, or preserve source language?
