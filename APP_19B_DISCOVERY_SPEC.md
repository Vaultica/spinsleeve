# APP-19B: Vibe Discovery — "Beyond the Crate"

> **Status:** Design spec, ready for build. Feature id `APP-19B` (propose `APP-20` in the
> ledger at session close — numbering is the session-closer's call).
> **Parent:** APP-19 LLM Vibe Digger (PR #13). This spec reuses its provider adapters,
> compiler, reranker, cache, fallback chain, and UI patterns.
> **Amendment:** §16 extends APP-19 with entity-attribute search (personnel, track
> names); its APP-19B-scoped piece rides this build.
> **Guardrails for the build:** do NOT edit `CHANGELOG.md`, `PROJECT_ROADMAP.md`,
> `src/report_v2/app_config.py`, or `firebase.json`. No `gcloud run deploy`, no
> `firebase deploy`, no live BigQuery/Datastore mutations outside the documented cache
> kinds. Routes stay HTTP-only (GEMINI.md invariant).

---

## 1. Problem & Goal

APP-19 vibe search only ranks albums **inside the user's crate** (saved + streamed-unowned).
When the crate lacks material for the query ("japanese city pop", "early 80s hardcore"),
every engine returns graceful near-misses. There is no way to ask SpinSleeve
*"what should I be hunting for that isn't on my shelf?"*

**Goal:** a deliberate second action — **"Dig Beyond the Crate" 🔭** — that runs the vibe
query against the global Spotify catalog, using LLM world knowledge for candidate recall
and the catalog API for grounding. Every rendered sleeve is a **real, resolvable Spotify
album**; LLM suggestions that fail resolution are silently discarded.

**Non-goals (v1):** Apple Music link resolution for discovered albums (existing AM
plumbing maps *saved* albums only); background enrichment of discovered albums into the
full archival pipeline (see §8 for the on-click tier); discovery inside `/analytics`.

## 2. Why not Spotify search alone

`sp.search(type="album")` is literal text matching — no semantic/vibe ranking. It is used
here purely as a **grounding resolver**, never as the candidate source of truth. The LLM
supplies candidates from world knowledge; the catalog API proves they exist and yields
renderable IDs, images, and metadata. This division of labor eliminates album
hallucination by construction.

## 3. User Experience

1. User runs a normal vibe search (in-crate results render as today).
2. A **"🔭 Dig Beyond the Crate"** button appears next to the Deep Rerank toggle.
3. Click → intent banner shows `🔍 Hunting beyond your crate…` (see §6 for how this is
   usually instant via pre-warm).
4. Results render in a **collapsible section below the default dig results** (collapsed
   by default; the 🔍 click expands it). Rows are **full album sleeve cards** — the same
   presentation as crate results: full-bleed cover art, hover-scale, 30-second hover
   audio preview, click → the full gatefold — each wearing a **🔍 Discovery** corner
   badge instead of a play-count badge, with `llm_reason` as the fit line. *(Supersedes
   the §7.5 tiered spotlight layout; see the §7.5 amendment note.)*
5. Every card links out to Spotify (existing `album_url` behavior) and offers the
   existing **1-click save** (`POST /api/save-album`) — discovered albums arrive as real
   Spotify IDs, so the conversion loop works with zero new backend.
6. Empty state (resolution yield < 3): *"Couldn't ground enough real albums for this vibe
   — try a different phrasing."* Never render an ungrounded suggestion.

## 4. Pipeline Architecture

New module: `src/report_v2/services/vibe_discovery.py`. All orchestration lives in the
service layer; `routes/crate.py` gains one thin route.

```
query ──► [Compiler reuse]  vibe_llm compiler intent (cached; already built)
        ──► [Recall]        LLM world-knowledge suggestions (10–15 × {artist, album, year, reason})
        ──► [Resolve]       sp.search(q="album:X artist:Y", type="album") per suggestion;
                            fuzzy-match filter; owned-album exclusion; dedupe by Spotify id
        ──► [Rerank opt.]   Option-3 reranker over resolved pool (mode=discovery+rerank variant)
        ──► [Cache]         VibeSearchCache with mode="discovery"
        ──► [Fallback]      degraded but never empty: see §9
```

### 4.1 Stage: Compiler (reuse)
Call the existing APP-19 compiler exactly as `vibe_llm` does (same prompt, same cache).
Its `expanded_terms`, `macro_genres`, `decade_range`, `excluded_moods` feed the recall
prompt; its `detected_intent` enriches the response payload. If compiler output is
already cached for `(user, query, provider)` — the common case, since the user just ran
an in-crate search — this stage costs 0 ms and $0.

### 4.2 Stage: Recall (new prompt)
**Model:** provider's compiler-tier model (`DEFAULT_MISTRAL_COMPILER_MODEL` /
`DEFAULT_GEMINI_MODEL`). **Timeout:** `VIBE_LLM_TIMEOUT` (same clamp). **max_tokens:**
900 (suggestions are small; generous budget for thinking tokens on Gemini 3.5).

System prompt (abridged; full text lives in the module):
- Expert vinyl crate-digger persona; deep label/scene/discography knowledge.
- Input: normalized query, compiler intent JSON, **taste fingerprint**, **owned exclusion
  sample**.
- Output: STRICT JSON, no markdown:
  `{"suggestions": [{"artist": str, "album": str, "year": int, "reason": str ≤80 chars}]}`
- 10–15 suggestions; real albums only (no bootlegs/white labels/region-locked exclusives);
  diverse across artists and labels; respect `decade_range` when present; avoid the
  excluded albums; lean into the query's mood over its literal genre words.

**Taste fingerprint** (built from the in-process user catalog cache — no BigQuery at
request time, per the no-re-embedding invariant): top 15 artists by play score, top 8
macro_genres, decade histogram, 5 sample favourite album names. Keeps the LLM inside the
user's taste neighborhood while remaining query-driven.

**Owned exclusion sample:** 40 owned `(artist, album)` name pairs (name-level, not IDs —
the LLM reasons over names). Exact-ID exclusion happens in Resolve regardless.

### 4.3 Stage: Resolve (new, deterministic)
For each suggestion:
1. `sp.search(q=f"album:{album} artist:{artist}", type="album", limit=3)` — the same
   query shape `catalog.py` already uses for AM→Spotify resolution.
2. Score the 3 hits: artist-name equality (case/punctuation-insensitive) required;
   album-name similarity via `difflib.SequenceMatcher ≥ 0.60` (handles "The", remaster
   suffixes, ampersand variants). Year within ±2 of the suggestion when provided.
3. Best hit wins; no qualifying hit → **discard the suggestion** (target yield ≥ 60%).
4. Drop hits whose `canonical_album_key` is in the user's owned set (fingerprint-based
   in-memory check; the owned-pairs query pattern from `fetch_unowned_album_data`
   reused against the in-process catalog, not BigQuery).
5. Dedupe by Spotify album id; cap at 12 resolved candidates.

Batching: sequential is fine at 10–15 lookups (~15–25 ms each against warm Spotify API);
no fan-out concurrency in v1 to stay well clear of rate limits.

### 4.4 Stage: Rerank (optional, reuse)
If the request carries `&rerank=1` (or a future `mode=discovery_rerank`), run the
existing Option-3 reranker over the resolved pool. The recall step's `reason` strings
pass through as the default fit line when rerank is off. Rerank reuses `_call_*` with
`kind="rerank"` unchanged.

### 4.5 Stage: Cache & response
Cache key: `build_cache_key(user, q, scope, horizon, provider, mode="discovery")` — the
mode slot carries `discovery`, so the existing 6h TTL, gzip, in-process hot cache, and
invalidation hook all apply unchanged. Response payload mirrors the vibe-search shape
plus:
```json
{
  "engine": "mistral:discovery",
  "discovery": true,
  "resolved_count": 9,
  "suggested_count": 14,
  "yield": 0.64,
  "results": [ { ...album row..., "is_discovery": true, "llm_reason": "..." } ]
}
```
All fields through `safe_str/safe_int/safe_float`; `_sanitize_payload` applied; zero raw
NaN (existing invariant). *(§7.5 defines the UI-facing sectioned reshape of this
payload; the flat `results` list remains the cache/storage shape.)*

## 5. Datastore Job Record (background execution)

New kind **`VibeDiscoveryJob`**, key `user::LOWER(TRIM(q))`, entity fields:
`status` (`pending|done|failed`), `payload` (gzipped JSON, written on `done`),
`error` (short string, on `failed`), `created_ts`, TTL 6h (matches cache TTL).

Lifecycle:
- **Pre-warm:** at the end of every successful `llm_vibe_search()`, if the query
  qualifies (§6), spawn a daemon thread that computes discovery and writes the job
  record + cache. Fire-and-forget: thread failure is logged and ignored.
- **Click-time route:** `GET /api/crate/vibe-discovery?q=...&provider=...&rerank=0|1`
  1. Cache hit (`mode=discovery`) → 200 immediately.
  2. Job record `done` → 200.
  3. Job record `pending` → **202** `{job_id}` → client polls ≤ 8s.
  4. No record → compute synchronously (bounded by `VIBE_LLM_TIMEOUT` + resolve) and
     write record + cache. Worst case ≈ 3–5s, identical to a no-pre-warm world.

**Cloud Run caveat (explicit):** request-scoped CPU may be throttled after the response
returns, so pre-warm threads can die silently. This is acceptable by design — the
click-time synchronous path covers every loss — but production hardening (phase 2) is a
Cloud Tasks hand-off, not always-allocated CPU.

## 6. Pre-warm Trigger Rules (cost control)

Pre-warm only when ALL hold:
1. The just-completed vibe search was **not** a fallback and **not** a cache hit
   (fallback results are low-confidence; cached queries were already warmed).
2. Compiler intent flags "discovery-worthiness": any of — `clean_vibe_query` non-empty
   AND (moods present OR ≥2 expanded_terms OR macro_genres present). Pure
   artist/label lookups ("4ad records from the 80s") do not pre-warm.
3. In-process daily counter `< VIBE_DISCOVERY_PREWARM_DAILY_CAP` (default 400;
   resets on instance restart — approximate by design, it's a guardrail not billing).
4. `VIBE_DISCOVERY_PREWARM` env is not `0` (default on).

## 7. Route & UI Contract

- Route: `GET|/beta GET /api/crate/vibe-discovery` — params `q` (required),
  `provider` (auto|mistral|gemini), `rerank` (0|1), `limit` (≤ 20, default 12).
  Thin per invariant: parse → `services.vibe_discovery.vibe_discovery_search(...)` →
  jsonify.
- UI: `🔭 Dig Beyond the Crate` button on Explorer + Recommender vibe consoles,
  enabled after a first in-crate search for the current query. Results render in a
  "Beyond the Crate" section with the 🔎 badge; polling handles the 202 path with the
  `🔍 Hunting beyond your crate…` banner. Reuse the engine/cached/fallback chips.
- Scope/horizon: discovery ignores `scope` (whole catalog) but honors `horizon` only as
  era context via compiler intent.

## 7.5 Discovery Results UI Contract (tiers + sectioned payload)

> **AMENDED (full-sleeve design):** the tiered spotlight layout below was superseded
> during the app build. Discovery results render as ONE collapsible section of full
> album sleeve cards below the default dig results (collapsed by default, expanded on
> the 🔍 click); the flat `results` payload shape is the served contract. The text
> below is retained for history only.
>
> Agreed during the prototype phase (`scripts/eval_vibe_discovery.py` session).
> Refines §3/§7 for the vibe consoles; the flat `results` shape in §4.5 remains the
> cache/storage form — this section defines the service-side reshape served to the UI.

### Tier layout & order (fold-optimized)

After the user clicks `🔍 Dig Beyond the Crate`, the console renders four tiers in this
order — every scroll-stop carries new content:

1. **Spotlight Curated Picks** — top 3 discovery rows (post-rerank when on, else
   recall order). Hero cards: larger art, `llm_reason` as the visible curatorial
   line, 🔎 badge, 1-click save. Rendered only when `len(spotlight) == 3`; never a
   2-card spotlight (low yield demotes the whole section — see Edge cases).
2. **Beyond the Crate** — first band of the remaining discovery rows (standard cards,
   🔎 badge, `llm_reason` fit line).
3. **In Your Crate** (user-facing name; "Crate Candidate Pool" is pipeline jargon and
   stays internal) — the ~18 in-crate dig rows the user just generated. Rendered from
   client-held data (zero latency, no new call), **collapsed by default** to a one-line
   strip (`In Your Crate · 18 matches`) with expand. Preserves the discovery framing
   ("what's missing from this shelf") without pushing new content below the fold.
4. **More Suggestions** — remaining discovery rows below the crate section.

Final tier order and the collapse default are A/B candidates for the UI runbook phase;
the payload contract below keeps re-slicing server-side and cheap.

### Sectioned response payload (server-defined boundaries)

Section semantics are a product decision and live in the service layer, not the client.
`vibe_discovery_search(...)` returns sections by name; the client never slices ranks:

```json
{
  "mode": "vibe",
  "spotlight": [ { ...album row..., "is_discovery": true, "llm_reason": "..." } ],
  "suggestions": [ ...remaining resolved rows, ranked... ],
  "meta": { "suggested_count": 14, "resolved_count": 9, "yield": 0.64,
            "engine": "mistral:discovery", "cached": true }
}
```

- Spotlight selection rules (top-3, per-artist diversity, low-yield demotion) are
  enforced in `services/vibe_discovery.py` — one definition, changed server-side.
- `mode` (§4.2 targeted/vibe classification) lets the UI swap presentation for
  targeted lookups without a second endpoint.
- Same `safe_str/safe_int/safe_float` + `_sanitize_payload` invariants apply.

### Latency choreography (maps to §5)

- **In Your Crate** renders instantly from the just-completed vibe-search payload the
  client already holds — the dig click never blocks on it.
- Discovery request, three paths (§5): pre-warm cache hit → ~100–200ms; job `pending`
  → **202** + poll ≤8s with the `🔍 Hunting beyond your crate…` banner over the
  spotlight slot; no record → synchronous ~3–5s. The crate tier keeps the page useful
  throughout; spotlight + suggestions render together from one payload.

### Edge cases

- **Yield < 3** (§9 empty state): spotlight omitted; "Beyond the Crate" shows the
  empty-state copy; **In Your Crate auto-expands** — it becomes the answer, present it
  intentionally, never as a consolation.
- **Recall fallback** (§9.1): `Discovery unavailable — showing crate matches` chip;
  crate section auto-expands.
- **mode == "targeted"**: no curated-spotlight frame; render a direct
  "Matches for …" presentation (spotlight may be empty).
- Engine/cached/fallback chips live on the section header, not per-card.

## 8. Gatefold for Discovery Results

**AMENDED (full-sleeve design):** discovery results use the full album presentation
end-to-end; the earlier "lite gatefold / never full chrome on unenriched albums"
invariant is retired.

1. **Full sleeve cards.** Discovered albums render exactly like crate sleeves (cover,
   hover-scale, 30-second hover preview, gatefold on click), with a 🔍 Discovery corner
   badge standing in for the play-count badge.
2. **Full gatefold with 30s audio.** Clicking a card opens the standard gatefold modal:
   cover, artist, label + track count (from the Spotify search hit), Side A/B tracklist
   via the existing `/api/album/<id>/tracks`, and the 30-second iTunes preview player
   via the existing `/api/preview`. Unenriched panels (scores, archival liner notes,
   personnel) auto-hide as they already do for sparse crate albums.
3. **LLM liner notes as the description fallback.** For discovery albums the
   "Album Description" panel is filled by the one-paragraph LLM summary generated on
   first open and cached to Datastore (`VibeDiscoveryNotes` kind, key = spotify album
   id, 30d TTL) — served by `GET /api/crate/vibe-discovery/notes` — instead of the
   "No archival liner notes found" placeholder.
4. **v1.5 — Lazy archival (unchanged, future):** once a discovered album is saved into
   the crate, normal APP-16 enrichment takes over and the gatefold gains its archival
   panels on the next visit.

## 9. Fallback Chain (never fail, never empty)

1. Recall fails (timeout/HTTP/JSON) → try resolved-only path is impossible → return
   in-crate results with a banner chip `🔭 Discovery unavailable — showing crate matches`.
2. Recall OK, resolution yield < 3 → empty-state copy (§3.6), HTTP 200 with
   `results_count: 0`, `yield` reported.
3. Rerank (if requested) fails → keep recall-order results (already reason-annotated).
4. Cache/job writes fail → serve payload anyway (existing vibe_llm behavior).
Parity with APP-19: `llm_vibe_search` never raises; neither does discovery.

## 10. Environment & Configuration

| Var | Default | Purpose |
| :-- | :-- | :-- |
| `VIBE_DISCOVERY_PREWARM` | `1` | Master switch for speculative pre-warm |
| `VIBE_DISCOVERY_PREWARM_DAILY_CAP` | `400` | Per-instance daily pre-warm guard |
| `VIBE_DISCOVERY_MAX_SUGGESTIONS` | `15` | Recall prompt cap |
| `VIBE_DISCOVERY_MAX_RESOLVED` | `12` | Post-resolve pool cap |
| `VIBE_DISCOVERY_MATCH_THRESHOLD` | `0.60` | Resolver album-name similarity floor |
| `VIBE_LLM_TIMEOUT`, `VIBE_LLM_PROVIDER`, `GEMINI_MODEL` | (APP-19) | Shared with vibe_llm |

No new secrets. No new dependencies (`difflib` stdlib; spotipy already present).

## 11. Cost & Latency Model (1k vibe searches/day, ~15% discovery clicks)

| Path | Latency to useful UI | LLM cost/mo (uncached) |
| :-- | :-- | :-- |
| Pre-warm hit (target ≥ 60% of clicks) | ~100–200 ms (cache) | $0 (already spent at search time) |
| Pre-warm in-flight → 202 poll | ~2–4 s after click | $0 |
| Cold synchronous | ~3–5 s | recall ~$0.001/call |
| Pre-warm overhead | 0 (background) | ~$1.2/mo (≈130 qualifying × 30d) |
| Datastore | unchanged (6h TTL kinds) | — |

Well inside the APP-19 cost envelope; discovery is a deliberate low-frequency action.

## 12. Files Changed / Created

| File | Change |
| :-- | :-- |
| `src/report_v2/services/vibe_discovery.py` | NEW ~400 lines: prompts, recall/resolve/rerank orchestration, job helpers |
| `src/report_v2/services/vibe_llm.py` | MOD: export compiler helpers for reuse; pre-warm hook at end of `llm_vibe_search` |
| `src/report_v2/services/datastore.py` | MOD: `VibeDiscoveryJob` + `VibeDiscoveryNotes` get/save (same gzip+TTL pattern) |
| `src/report_v2/routes/crate.py` | MOD: one thin route |
| `src/report_v2/templates/explorer.html`, `recommend.html` | MOD: 🔭 button, discovery section, 🔎 badge, polling banner |
| `tests/test_vibe_discovery.py` | NEW: see §13 |
| `scripts/eval_vibe_llm.py` | MOD: `--mode discovery`, resolution-yield metric column |
| `tests/UI_TESTING_RUNBOOK.md` | MOD: 🔭 discovery checklist + prompt kit extension |

## 13. Test Plan (unit, all mocked HTTP/SDK)

- Recall JSON validation: shape, clamping, reason-length caps, truncated-JSON salvage reuse.
- Resolver: fuzzy thresholds (accept/accept-with-the/reject), year tolerance, unresolvable
  discard, owned-ID exclusion, dedupe, cap.
- Fingerprint builder: artists/genres/decades from mock catalog; empty-crate behavior.
- Trigger rules: fallback result no-pre-warm; cache-hit no-pre-warm; label-only query
  no-pre-warm; cap enforcement.
- Job record: pending→done lifecycle, 202 path, failed path, TTL.
- Route: 200/202/empty-state; thin-route assertion (no LLM imports at route level).
- Fallback chain: recall failure → crate banner path; low-yield empty state; rerank
  failure passthrough.
- NaN safety: payload through `_sanitize_payload` with hostile floats.
- Target: ~35–40 new tests; suite must stay green via
  `.venv/bin/python3 -m unittest discover tests`.

**Eval harness:** the 20-query kit runs under `--mode discovery`. New metrics per query:
`resolved_count / suggested_count` (yield) and a manual-vibe-fit column; discovery has no
in-crate ground truth, so relevance is eyeball-judged against the query constraints.

## 14. Rollout

1. Build on `feat/app-19b-vibe-discovery` off post-merge master.
2. Local QA with the UI runbook section + eval harness (`--mode discovery`).
3. Deploy keys: none new. Deploy with `VIBE_DISCOVERY_PREWARM=1`.
4. Watch: Cloud Run logs (`Vibe discovery (provider) ok: Xms`), yield metric in eval,
   Spotify 429s (none expected), Datastore entity counts.
5. Phase 2 candidates: Cloud Tasks for durable pre-warm; Apple Music resolution;
   auto-enrichment of high-click discoveries into the full archive.

## 15. Open Questions (block nothing; resolve during build)

1. Should discovered albums be excludeable by a "not on vinyl / hard-to-find" heuristic
   (Discogs availability), or is out-of-print serendipity a feature? *(Lean: feature.)*
2. Rerank on discovery: default off (reasons from recall) — promote to a second toggle
   only if eval shows ordering gains.
3. `APP-20` vs `APP-19B` numbering — session-closer decides at ledger sync.

---

## 16. Amendment: Entity-Attribute Search in the Vibe Digger (APP-19)

> **Status:** design only — documented on the APP-19B prototype PR (#16) for review;
> implementation lands in APP-19 after the ground-truth baseline cycle. Nothing in this
> section blocks the APP-19B build.

### 16.1 Problem

Entity-attribute queries fail **inside the crate** while discovery resolves them easily,
because the LLM holds world knowledge but the crate corpus does not:

- **Personnel**: "albums with Robert Fripp on guitar" — only 2 of 2,115 crate albums
  mention Fripp anywhere in the searchable corpus (Bowie — *Heroes*, The Roches —
  *The Roches*). Session musicians, producers, and side players are mostly absent.
- **Track names**: "albums with a track called X" — track names are not materialized
  in the album-level corpus at all, so the digger has zero signal.
- **Compiler schema gap**: `_COMPILER_SYSTEM_PROMPT` emits
  `macro_genres / moods / expanded_terms / era_*` only. "Robert Fripp" gets diluted into
  `expanded_terms` as a free-text fragment, where it competes with mood terms and
  reaches the scorer with no dedicated weight.

Discovery (APP-19B) answers these queries via recall + `sp.search` grounding, but a
user who *owns* the right album gets pointed outside their library.

### 16.2 Design Pattern

Compiler emits **structured entities**; the scorer applies **deterministic boosts**
against catalog fields. Same trust model as the rest of APP-19:

```text
query ─▶ compiler ─▶ { ...existing intent..., named_people: [], named_tracks: [] }
                        │
                        ├─ personnel boost   vs album.personnel / album_description
                        ├─ track boost       vs album.track_names (see 16.4)
                        └─ existing genre/mood/term scoring (unchanged weights)
```

- No new LLM calls.
- No catalog re-embedding.
- No request-time BigQuery (all boosts run against the in-process catalog cache).

### 16.3 Compiler Schema Extension (APP-19)

| Field | Type | Prompt instruction |
| :-- | :-- | :-- |
| `named_people` | `string[]`, ≤ 3 | Proper names of musicians, producers, engineers the user names as an attribute of the album ("with Robert Fripp on guitar" → `["Robert Fripp"]`); empty when absent |
| `named_tracks` | `string[]`, ≤ 3 | Song titles the user says appear on the album ("albums with a track called *I Talk to the Wind*" → `["I Talk to the Wind"]`); empty when absent |

- Add both fields to `_COMPILER_SYSTEM_PROMPT` and to `validate_compiler_intent`
  (clamp to 3 entries, `safe_str` each, tolerate missing/extra keys as today).
- One-word artist-like queries ("Fripp") stay in `expanded_terms` — only attribute
  phrasing routes into `named_people`.

### 16.4 Scoring Boosts (`vibe_search.py`)

| Signal | Match | Miss | Applied against |
| :-- | :-- | :-- | :-- |
| `named_people` | `+0.45` | `−0.10` | `album.personnel`, `album_description` (case-insensitive substring) |
| `named_tracks` (exact) | `+0.50` | `−0.10` | materialized `track_names` (exact, case/whitespace-normalized) |
| `named_tracks` (fuzzy) | `+0.30` | — | `difflib` ratio ≥ 0.8 (typos: "tale of the wind") |

- Boost magnitudes sit between mood (+) and macro-genre weights so one named entity
  cannot outweigh a full genre+match conjunction.
- Miss penalties only fire when the entity was emitted; albums with empty
  `personnel`/`track_names` take the miss (sparse data is not a match).
- `mode`/`explanation` surfaces which entity matched, so the UI can show
  "matched: Robert Fripp".

### 16.5 Track-Name Materialization (data change)

Track names must reach the album-level corpus. One-time BigQuery change, executed
QA-table-first per guardrails:

1. `rematerialize_user_albums_features` (`services/bigquery.py`) adds
   `STRING_AGG(DISTINCT track_name) AS track_names` grouped per album.
2. Flows into catalog payload → 3-layer catalog cache → corpus rows exactly like
   `personnel` already does (same row shape extension, `safe_str` on read).
3. Validate on the QA table, compare entity-boost scoring on a frozen query sample,
   then promote to the production table. No re-embedding required (lexical field,
   not vector input).

### 16.6 APP-19B Resolver Hardening (rides this build)

When recall names a track (targeted lookups like "the album with *I Talk to the Wind*")
the resolver currently trusts the suggested album name. Add one verification step:

1. After a candidate album resolves, if the query implies a specific track, call
   `sp.album_tracks(album_id)` (spotipy, already a dependency) and check the track
   name against the album's real tracklist (difflib ≥ 0.8).
2. **Demote, don't discard**: a failed check drops the suggestion below verified ones
   and tags the reason "track_not_verified"; it is not silently dropped — the LLM may
   have cited a compilation or alternate title.
3. Budget: one extra API call per targeted resolution, ≤ 12 per search — inside the
   existing Spotify rate envelope.

### 16.7 Sequencing & Merge Notes

| Order | Piece | Data change? | Notes |
| :-- | :-- | :-- | :-- |
| 1 | Compiler fields + personnel boost | No | Pure `vibe_search.py` + prompt; evalable immediately |
| 2 | Track materialization + track boosts | Yes (BigQuery DDL, QA-first) | Blocked until §16.3 lands so scores are comparable |
| 3 | Resolver track verification | No | Lands with the APP-19B build (this spec §13) |

- PR #15 (vibe warm-up hardening) touches `vibe_search.py`; rebase order matters only
  for conflict hygiene, not semantics — §16.4 boosts are additive.
- Eval: extend `scripts/eval_vibe_search.py` scoring with a
  `entity_hit` column (did the named person/track album rank ≤ 10) before shipping
  §16.4, so the ground-truth sheet can grade the amendment with the same cycle.
