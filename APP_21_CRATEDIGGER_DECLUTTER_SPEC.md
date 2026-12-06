# APP-21: Crate Digger Declutter & "Dig Beyond" UX Refinement

**Status:** Draft spec for review
**Source:** Post-ship feedback from hands-on testing of the Vibe Digger + Beyond the Crate experience (screenshot 2026-12-06)
**Related:** APP-19 (Vibe Digger, `v2.9.0`), APP-19B (Vibe Discovery "Beyond the Crate", shipped via PR #16), APP-20 (Deep Gatefold Narrative Enrichment, open PR #17)
**Documents in this file:**
1. **§A — Product Spec** (review of the raw feedback, decisions, requirements)
2. **§B — Design Spec** (target UI anatomy, states, interactions)
3. **§C — Technical Capability Document** (end-to-end current-state architecture of the Crate Digger feature family: flows, ML/AI stack, caching, cost)

---

## §A. Product Spec

### A.1 Context

The Crate Digger page currently stacks four interactive layers vertically:

1. **Natural Language Vibe Digger console** — search input, six "Inspiration" chips, a "⚡ Deep Rerank" checkbox, a "🔍 Dig Beyond the Crate" pill button, and a "Matched Vibe" intent banner with a "Reset to Full Crate" link.
2. **"Beyond the Crate" discovery section** — a collapsible row plus a 6-per-row compact grid, rendered *below* the crate results after the pill button is pressed.
3. **Spotlight Curated Picks** — the top 3 crate matches rendered as large gatefold cards.
4. **Crate Candidate Pool** — the remaining matches (up to 45 albums, 8+ rows) in a compact grid.

The result is a page with three separate search-triggering controls, two toggle/checkbox controls, and two grids of small sleeve art. Testing confirms the core engine works; the problem is presentation: too many affordances compete for attention, and low-relevance tail content crowds out the strong head of results.

### A.2 Feedback review (item by item)

Each raw feedback item is restated, checked against the shipped implementation, and given a disposition. Nothing is accepted blindly — where feedback conflicts with cost control or capability, the spec says so.

---

**Item 1 — "Overall I want to start decluttering the CrateDigger page"**

- **Assessment:** Agree — this is the umbrella goal, and items 2–7 are the concrete levers.
- **Disposition:** Accepted as the guiding principle: one search input, one passive status banner, two result tiers (spotlight + pool), one discovery entry point. Every control that does not change what the user hears is a candidate for removal or hiding.
- **Success signal:** The console card fits without horizontal chip wrapping on desktop; a first-time user can complete a dig in one obvious interaction.

---

**Item 2 — Remove "Inspiration" chips below the search; keep them in the search bar instead**

- **What ships today:** Six preset chips ("Rainy Jazz", "90s Slowcore", "Blue Note Vintage", "Recent Jazz", "Acclaimed Classics", "Aggressive & Chaotic") sit in a row *below* the input (`explorer.html` "Quick Vibe Inspiration Chips"). They share that row with the Deep Rerank checkbox and the Dig Beyond button, which is why the row feels noisy and wraps on smaller screens.
- **Assessment:** Agree. The chips are genuinely useful (they teach the prompt vocabulary the engine responds to), but they don't need permanent visibility.
- **Disposition:** **Accepted, with one guard.** Move the six presets *into* the search bar: on focus of an empty input, render them as a dropdown suggestion panel anchored to the input; selecting one fills and submits. The guard: on first visit (no successful dig yet this session), the panel opens by default so the "what do I type?" moment is still covered. The dedicated chip row is deleted.
- **Risk:** None functional; the presets are unchanged strings.

---

**Item 3 — "Deep Rerank" seems to always improve results; make rerank the default and remove the checkbox**

- **What ships today:** The in-crate search has two LLM modes in `vibe_llm.py`: **compiler** (default) — the LLM converts the prompt into structured intent that a deterministic scorer applies; and **rerank** — fast retrieval selects the top-30, then the LLM reorders them with strict `album_id` grounding. The checkbox (`vibeRerankToggle`) is off by default. The discovery API accepts a `rerank` param but the frontend never sends it, so Beyond-the-Crate results are *never* reranked today.
- **Assessment:** Agree with the direction, with one nuance. Rerank adds one LLM call (~latency, ~cost) but every path is already guarded: strict 2.5 s timeout, deterministic fallback to the heuristic ranker on any failure, and full response caching in Datastore + memory (repeat digs are free and instant). Because of caching and fallback, the downside of always-on rerank is small and bounded; the upside (consistently better ordering, per the tester's experience) is user-visible every dig.
- **Disposition:** **Accepted.** Rerank becomes the default and only in-crate mode; the checkbox is removed. Details:
  - `mode=rerank` becomes the server default for `/api/crate/vibe-search`; keep the `compiler` mode reachable via API param for benchmarking, but the UI never exposes it.
  - Keep an environment kill-switch (`VIBE_LLM_MODE`, plus existing provider env) so rerank can be turned off in prod without a deploy of code.
  - Enable the existing `rerank=1` param for `/api/crate/vibe-discovery` as well — same reasoning applies, and it is currently dead weight.
  - Keep the `engine` / `cached` / fallback telemetry for observability, but surfaced only inside the FR-9 Insights popover (see Item 8) — never in the default layout.
  - **Not** doing (named per the lazy-senior rule): an A/B toggle, per-user preference storage, or compiler→rerank chaining. If rerank evidence weakens, revisit with data from the `engine` badge.

---

**Item 4 — Remove the "Dig Beyond the Crate" button; show the collapsed "Beyond the Crate" row by default; expanding the row *is* the intent to search**

- **What ships today:** There are actually **two** discovery affordances: the indigo pill button in the chip row, and (after a dig) the collapsible "🔍 Beyond the Crate" section header further down the page. The button triggers the hunt, auto-expands the section, and re-renders itself back to its resting label.
- **Assessment:** Agree — this is the clearest redundancy on the page. One collapsible row that is always present (once a vibe query is active) is simpler and communicates more: collapsed = "not interested", expanded = "dig beyond my crate".
- **Disposition:** **Accepted, with cost guardrails.** Beyond-the-Crate is a paid LLM call (recall) plus Spotify catalog resolution — expansion must remain a deliberate act, not a scroll accident:
  - The collapsed row renders (collapsed) whenever a vibe dig is active; it is hidden when no query is active — discovery without a vibe has no input to work from.
  - Expanding the row triggers the dig, shows the existing "Hunting…" loading state inside the row body, and resolves into results. Collapsing again never re-triggers; re-expanding after results exist does not re-dig.
  - A new dig (changed query) invalidates prior discovery results and re-arms the row.
  - Keep the existing speculative pre-warm (`maybe_prewarm_discovery`) and the 202/polling path — with expansion as the trigger, pre-warm becomes even more valuable because the first expanded dig is likely warm.
  - Guard against accidental cost: one in-flight discovery job per user (already enforced by the `VibeDiscoveryJob` Datastore record); a repeat expansion within the same query serves cache.

---

**Item 5 — First row of Beyond-the-Crate results as large gatefolds (3 per row), like Spotlight Curated Picks**

- **What ships today:** Discovery results render as a uniform compact grid (2/3/4/6 columns) with tiny title/artist/reason lines. Spotlight uses large gatefold cards with richer metadata.
- **Assessment:** Agree. Discovery is the marquee output of the page — albums the user *doesn't own* — and it currently gets the smallest visual treatment. Matching Spotlight's visual language also creates one consistent grammar: "big cards = the best picks" everywhere on the page.
- **Disposition:** **Accepted.** Top 3 discovered albums render as Spotlight-style large gatefolds (3 per row, full reason line); the remaining results (up to 9 of the 12 resolved) stay in the compact grid below. The discovery yield text and count badge are unchanged.

---

**Item 6 — "Why do we need users to 'Reset the Full Crate'? Should a reset happen after each dig? Explain, and consider removing"**

- **Why it exists (the explanation requested):** A vibe dig replaces the page's *default* content — the unfiltered recommender ("Spotlight + Candidate Pool" driven by filters/Spin Again) — with query-filtered results. The "Matched Vibe" banner exists so users can see they are in a filtered state (the parsed intent chips: label, era, genres, engine) and the "Reset to Full Crate" link is the labeled way back to the default recommender (`clearVibeSearch()` re-runs the recommender and clears all state, including discovery).
- **Should reset happen after each dig?** **No.** Each new dig already *replaces* the previous results wholesale — there is no accumulation to undo. An automatic reset between digs would render the default recommender for a moment and then overwrite it, which is flicker plus wasted work, and it would also tear down the discovery row the user may still be reading.
- **Assessment of removal:** The labeled link is redundant. The **×** clear button inside the search input already performs the exact same full reset (clears input, banner, discovery, restores the recommender). Two controls, one behavior.
- **Disposition:** **Accepted — remove the labeled "Reset to Full Crate" link.** Exit paths: the input **×** (explicit reset) or simply typing a new vibe (implicit replace). Per Item 8, the banner itself is removed from the default layout and its content moves into the Insights popover, so the "am I in a filtered mode?" state costs zero permanent chrome; the popover is where a curious user (or QA) can see the parsed intent and engine that produced these results.

---

**Item 7 — "I never find good matches beyond 2 rows of crate digger results — remove them to declutter"**

- **What ships today:** The dig requests `limit=48`; 3 go to Spotlight and up to 45 render in the Candidate Pool (6-column grid ⇒ ~8 rows). Relevance decays fast down that ranking.
- **Assessment:** Agree with the observation and the decluttering goal; **partially** agree with the mechanism. Hard-removing results would silently shrink search capability: for large crates or broad queries ("jazz albums I've been listening to recently"), rows 3–4 do contain relevant records, and the engine is doing the same work either way (retrieval covers the whole crate regardless of how much we render).
- **Disposition:** **Accepted with a safety valve.** Cap the Candidate Pool *display* at 2 rows (12 albums) and append a low-emphasis "Show all N matches" expander that reveals the rest on click. This declutters the default view exactly as requested without deleting capability. Measure the expander's click rate; if it stays under ~5% after a few weeks, drop the server `limit` to 15 and delete the expander entirely (per the lazy-senior rule: deletion beats addition once data agrees).

---

**Item 8 — The "Matched Vibe" banner is developer telemetry, not user experience; make it on-demand (screenshot 2)**

- **What ships today:** After every dig, a persistent banner renders above the results: the parsed intent chips (label, era, genres, intensity, acclaim, telemetry scope), the **full expanded query string** (e.g. `"with a vintage sound blue notes vintage jazz vintage blues warm vinyl sound retro jazz records soulful vintage grooves"` — often longer than the user's own query), and an engine chip (`mistral:compiler · cached`), plus a `⚠️ LLM fallback` chip when degraded. It was built while debugging the APP-19/19B pipelines and never got a user-facing pass.
- **Assessment:** Agree — this is the clearest "why am I seeing this?" surface on the page. A user cannot act on any of it: the expanded query is engine-internal vocabulary, `cached` is a plumbing fact, and the engine name is meaningless outside development. It also occupies a permanent visual row between the search console and the results, directly working against the Item 1 goal. The information itself remains valuable for QA and debugging — the problem is *placement* (always-on) and *audience* (everyone), not existence.
- **Disposition:** **Accepted — banner removed from the default layout; all of its content moves into an on-demand "Dig Insights" panel.**
  - A small, quiet **Insights icon button** appears in the search console only while a dig is active (same visibility rule as the Item 4 Beyond-the-Crate row: no dig, no chrome).
  - Clicking it (or pressing `i` while the search input is not focused) opens a lightweight popover panel showing: parsed intent chips, the expanded query, engine + `cached` status, discovery yield/engine when available, and the `⚠️ LLM fallback` reason when degraded.
  - **Degraded digs surface on the Insights icon itself, not as new chrome.** "⚠️ LLM fallback" as a banner chip is internals vocabulary users cannot act on — but the icon can carry a silent, per-dig state: when `fallback === true`, the icon swaps from ⓘ to an **amber ⚠** (same footprint, same position — nothing new appears, the existing element changes shape). Shape change means the signal is never color-only. Hover/aria label in user language ("Ranked with the backup engine this time"). Details, including the raw `fallback_reason` for QA, stay inside the popover, which phrases it as *"Ranked with the backup engine — precise vibe matching was briefly unavailable"*. Honest and discoverable without a single word of jargon in the layout.
  - The panel is read-only and non-modal; it closes on outside click, `Esc`, or a new dig.
  - **Not** doing: a persistent settings toggle ("always show telemetry"), per-chip dismissals, or an admin-only gating layer — the popover plus icon is the whole feature.

---

### A.3 Goals & Non-Goals

**Goals**
- One obvious way to dig, one obvious way to go beyond the crate, one consistent card grammar.
- Rerank quality as the default experience at bounded, cached cost.
- Head-of-results prominence; tail results available but not ambient.

**Non-Goals**
- No changes to ranking algorithms, prompts, or the discovery recall/grounding pipeline (APP-20 gatefold narrative work is a separate spec).
- No new navigation, tabs, or pages; this is in-place decluttering of the Crate Digger view.
- No per-user UI preference persistence.

### A.4 Requirements

| # | Requirement | Priority |
|---|---|---|
| FR-1 | Inspiration presets become a focus-triggered dropdown inside the search input; the chip row is removed; panel auto-opens on first visit before any successful dig. | Must |
| FR-2 | In-crate vibe search defaults to LLM rerank; "⚡ Deep Rerank" checkbox removed; env kill-switch retained; discovery API called with `rerank=1`. | Must |
| FR-3 | "Dig Beyond the Crate" pill button removed; a collapsed "Beyond the Crate" row is present whenever a vibe dig is active; expanding triggers the hunt with in-row loading state; results cached per query; new dig re-arms the row. | Must |
| FR-4 | Top 3 discovery results render as large Spotlight-style gatefolds (3/row); remaining results in the compact grid. | Must |
| FR-5 | "Reset to Full Crate" link removed; input **×** is the single explicit reset; new dig replaces state implicitly (banner removal handled by FR-9). | Must |
| FR-6 | Candidate Pool displays max 12 albums (2 rows) by default with "Show all N matches" expander. | Must |
| FR-7 | `engine` / `cached` / fallback / intent telemetry retained for observability, surfaced only inside the FR-9 Insights panel (never in the default layout). | Should |
| FR-8 | Expander click-rate instrumentation (analytics event) to inform the FR-6 follow-up decision. | Should |
| FR-9 | "Matched Vibe" banner removed from the default layout; content moves to an on-demand Insights popover (icon button in the search console, visible only while a dig is active; `i` keyboard shortcut). On LLM fallback the icon swaps to an amber ⚠ (shape change, same footprint) with a user-language tooltip; details live in the popover only. | Must |

### A.5 Success Metrics

- Time-to-first-result and interactions-per-dig decrease (target: one interaction per dig, one per discovery).
- No regression in dig → discovery conversion (expanding the row should not reduce discovery usage vs. the pill button baseline).
- Discovery result open-rate ≥ current (large gatefolds should lift, not dip, engagement).
- Expander click rate < 5% after 2–4 weeks ⇒ proceed with hard limit removal of the tail.

---

## §B. Design Spec

### B.1 Target page anatomy (desktop)

```
┌────────────────────────────────────────────────────────────────────────┐
│  🔮 Natural Language Vibe Digger                        [🎲 Spin Again]│
│  Describe any sound, era, instruments, mood, or record label           │
│                                                                        │
│  ┌──────────────────────────────────────────────────────────────┐ [Dig]│
│  │ Describe a vibe…                                        ✕    │      │
│  └──────────────────────────────────────────────────────────────┘      │
│   ▸ (on focus / first visit) ┌─────────────────────────────┐           │
│   │ ☕ Rainy Jazz            │  🎸 90s Slowcore            │           │
│   │ 🎷 Blue Note Vintage     │  🔥 Recent Jazz             │           │
│   │ ⭐ Acclaimed Classics    │  ⚡ Aggressive & Chaotic     │           │
│   └─────────────────────────────┘                                     │
│                                                                        │
│  (Insights ⓘ icon, right-aligned under the input — only while a dig    │
│   is active; opens the telemetry popover, FR-9. Swaps to amber ⚠ when  │
│   a dig fell back to the backup engine. No permanent banner row.)      │
└──────────────────────────────────────────────────────────────────────────┘

  ▸ Insights popover (on demand):
    ┌─────────────────────────────────────────────┐
    │ Matched intent                              │
    │ 🏷️ Blue Note · 📼 1970s · 🎵 Jazz, Blues     │
    │ Expanded query: "…vintage jazz warm vinyl…" │
    │ Engine: mistral:rerank · cached · 240ms     │
    │ ⚠ Ranked with the backup engine (degraded)  │
    └─────────────────────────────────────────────┘
└────────────────────────────────────────────────────────────────────────┘

  ✨ Spotlight Curated Picks                          3 Vibe Matches
  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
  │  LARGE       │  │  LARGE       │  │  LARGE       │      ← in-crate top 3
│  │  GATEFOLD    │  │  GATEFOLD    │  │  GATEFOLD    │
└──────────────┘  └──────────────┘  └──────────────┘

┌────────────────────────────────────────────────────────────────────────┐
│ 🔍 Beyond the Crate        (3 albums)                          ▼      │  ← collapsed by default;
└────────────────────────────────────────────────────────────────────────┘     expand = dig

  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
│  │  LARGE       │  │  LARGE       │  │  LARGE       │      ← discovery top 3 (FR-4)
│  │  GATEFOLD    │  │  GATEFOLD    │  │  GATEFOLD    │
└──────────────┘  └──────────────┘  └──────────────┘
  ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐              ← remaining discovery,
  ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐                compact grid

  🗂️ Crate Candidate Pool                        12 more matching records
  ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐
  ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐ ┌────┐              ← max 2 rows (FR-6)
        Show all 38 matches                                                    ← expander
```

Removed vs. today: chip row, Deep Rerank checkbox, Dig Beyond pill button, "Reset to Full Crate" link, and any candidate-pool rows past 12.

### B.2 Component behaviors

**Search console (FR-1, FR-5)**
- Empty + focused ⇒ dropdown panel with the six presets; Enter/click submits. Panel closes on blur or selection; does not reopen on focus if the input has text.
- First visit this session (no successful dig yet): panel renders open beneath the input until the first dig.
- The **×** appears only when the input has text; clicking it is the full reset (input, insights panel, discovery row, recommender restore) — identical to today's `clearVibeSearch()`.
- **Intent banner: removed from the layout.** All telemetry moves to the Insights popover below.
- **Insights popover:** ⓘ icon button (quiet, gray, right-aligned beneath the input) rendered only while a dig is active. Click or `i` (search input not focused) toggles it; outside click, `Esc`, input **×**, or a new dig closes it. Content (read-only): intent chips, expanded query, engine + `cached`, discovery yield/engine when available. **Degraded state:** when `fallback === true` the icon itself swaps ⓘ → amber ⚠ (no new element, same footprint), its tooltip/`aria-label` becomes "Ranked with the backup engine this time", and the popover adds the user-language line *"Ranked with the backup engine — precise vibe matching was briefly unavailable"* plus the raw `fallback_reason` for QA.

**Beyond the Crate row (FR-3)**
- Rendered collapsed directly below Spotlight whenever `isVibeSearchActive` is true; hidden otherwise.
- Collapsed content: 🔍 title, count badge (only after results exist), one-line subtitle ("Expand to hunt for real Spotify albums matching '<query>'").
- Expand ⇒ dig: in-body loading state ("Hunting beyond your crate…"), then either results, the crate-fallback amber notice, the grounding-failure empty state, or the slow-hunt message — all existing states, now rendered inside the row.
- Once resolved for a query, expand/collapse is purely visual. Editing the query and re-digging clears prior discovery content and re-arms the trigger.
- Pending-job path: unchanged 202 + ≤8 s poll; failure path unchanged.

**Discovery results (FR-4)**
- Top 3: Spotlight card component reused as-is (aspect-square large gatefold, name, artist, full LLM reason, hover audio pulse, 🔍 discovery badge instead of gatefold badge).
- Remaining ≤9: current compact discovery card, 6-col grid.

**Candidate pool (FR-6)**
- Default render: first 12 of the remaining pool. Expander: quiet text button, "Show all N matches"; on click renders the rest and disappears. State resets on new dig/reset.

### B.3 States & edge cases

| State | Behavior |
|---|---|
| No query yet | Discovery row hidden; recommender content; (first visit) presets panel open |
| Query with 0 in-crate matches | Existing alert/empty behavior; discovery row hidden (no vibe to expand on) — or, if kept, expansion may still run discovery; decide in build review |
| Discovery in flight | In-row loading; Spin Again and new digs allowed; a returned stale response for a superseded query is discarded |
| Discovery grounding failure (< 3 grounded albums) | Existing amber crate-fallback message inside the row |
| LLM fallback | Results still render (deterministic ranker); Insights icon swaps ⓘ → amber ⚠ with user-language tooltip; note + raw reason shown inside the Insights popover |
| Slow hunt (> 8 s) | Existing "still digging" message; row stays expanded |

### B.4 Accessibility & responsiveness
- Preset dropdown: keyboard navigable (↑/↓ + Enter), `aria-expanded` on the input, focus trap not required (non-modal).
- Beyond-the-Crate row: `<button>` header with `aria-expanded`/`aria-controls`; loading state announced via `aria-live="polite"`.
- All removed controls must leave no orphan tab stops.
- Insights popover: `aria-expanded` on the icon button; `Esc` closes. Degraded state is conveyed by glyph change (ⓘ → ⚠) plus an updated `aria-label` — never color alone; the in-popover note is plain text.
- Mobile: presets panel full-width; discovery large gatefolds stack 1-per-row (matching Spotlight's `grid-cols-1 md:grid-cols-3`).

---

## §C. Technical Capability Document — Crate Digger, End to End

*Current-state (pre-APP-21) capability reference: every flow, model, library, cache, and fallback involved in "describe a vibe → get records".*

### C.1 System context

SpinSleeve is a Flask app (`src/report_v2`) on **Google Cloud Run** (`europe-west2`) behind **Firebase Hosting**, backed by **BigQuery** (analytics + golden catalog tables), **Cloud Datastore** (caches/jobs), and the **Spotify Web API** (user catalogs + out-of-crate grounding). All Crate Digger routes live in `routes/crate.py` (HTTP-only blueprint; orchestration lives in services).

```
Browser (explorer.html, digger tab)
   │  /beta/api/crate/vibe-search          (in-crate dig)
   │  /beta/api/crate/vibe-discovery       (beyond-crate dig; 202+poll)
   │  /beta/api/crate/vibe-discovery/notes (gatefold notes)
   ▼
routes/crate.py ──► services/vibe_llm.py      (LLM layer: compiler | rerank)
                        │                └──► services/vibe_search.py (deterministic MiniLM+NumPy ranker)
                        └──► services/vibe_discovery.py (recall → Spotify grounding → optional rerank)
                                 └──► spotipy (sp.search), Datastore (jobs, notes, caches)
Catalog data: BigQuery golden tables ──► services/catalog.py ──► in-process user catalog cache
```

### C.2 In-crate dig: end-to-end flow

`GET /api/crate/vibe-search?q=…&scope=saved&horizon=all_time&provider=auto&mode=…&limit=…`

1. **Route** (`crate.py::api_vibe_search`): auth via session, `limit` clamped ≤ 50, delegates to `vibe_llm.llm_vibe_search`. Never raises.
2. **Provider/mode resolution** (`resolve_provider_mode`): `provider=auto` → `VIBE_LLM_PROVIDER` (default `mistral`); unknown/off → deterministic heuristic mode with no LLM call.
3. **Two-tier cache lookup**: in-process LRU-ish dict (cap 256, TTL-shared) → Datastore `VibeSearchCache`, keyed `LOWER(TRIM(user_id))::LOWER(TRIM(q))::scope::horizon::provider::mode`. Cache hits (~80–130 ms) skip the LLM entirely.
4. **Rerank pipeline** (mode=`rerank`, APP-21 target default): deterministic retrieval selects the **top-30** candidate albums → compact metadata rows (~1.5 k tokens for 30: id, artist, album, year, macro_genre, derived_moods, plays) → LLM reranks with strict `album_id` grounding → hallucinated/blank IDs deterministically discarded → up to 10 ranked entries returned, remainder appended in base order.
5. **Compiler pipeline** (mode=`compiler`, today's default): LLM call runs on a background thread **in parallel** with candidate-pool fetch; the prompt yields strict JSON intent (`macro_genres` from a fixed 14-genre menu, `moods`, `excluded_moods`, `era_min/max`, `expanded_terms` ≤ 8); validated and merged into the heuristic intent; the merged intent drives the deterministic scorer.
6. **Deterministic scoring** (`vibe_search.search_user_crate`): multi-intent query deconstruction (labels, telemetry scope, acclaim, intensity, instruments, era, typo correction) → **NumPy dot-product** of the query embedding against the precomputed, in-memory catalog embedding matrix → layered hybrid boosts (iconic label imprints, critical acclaim, moods, era, play telemetry) → results with `vibe_score` + `vibe_reasons`. Lexical fallback if the transformer model is unavailable.
7. **Sanitization & cache write**: every payload passes `_sanitize_payload` (zero NaN/inf guarantee); result written to memory + Datastore with TTL.
8. **Pre-warm hook**: `maybe_prewarm_discovery(user_id, query, provider, payload)` speculatively starts the beyond-crate job for the just-dug vibe (daily-capped).

**Frontend split**: results → top 3 to Spotlight gatefolds, remainder to Candidate Pool (APP-21 caps display at 12 + expander).

### C.3 Beyond-the-Crate discovery: end-to-end flow

`GET /api/crate/vibe-discovery?q=…&limit=…&provider=auto&rerank=0|1`

1. **Pre-warm / job layer**: if a `VibeDiscoveryJob` Datastore record is in flight for `(user_id, query)`, the route returns **202 + job_id** and the client polls ≤ 8 × 1 s; stale pending jobs (> 30 s, Cloud Run throttling) are considered dead and re-run. Jobs are pre-warmed after in-crate digs (`maybe_prewarm_discovery`) under a per-instance daily cap (default 400, `VIBE_DISCOVERY_PREWARM_DAILY_CAP`).
2. **Vibe Compiler reuse**: same provider adapters and compiler prompt extract structured intent (genre/mood/era anchors) to steer recall.
3. **LLM world-knowledge recall**: an "expert vinyl crate-digger and archivist" system prompt asks for **10–15 real, published albums** matching the vibe, excluding the user's owned set (taste fingerprint + exclusion list from `fetch_user_album_data`). Strict JSON: `suggestions[{artist, album, year, reason ≤ 80 chars}]`.
4. **Spotify catalog grounding** (`sp.search` via spotipy): each suggestion resolved to a real Spotify album; **fuzzy match** (`difflib` ratio ≥ 0.60, `VIBE_DISCOVERY_MATCH_THRESHOLD`) on artist+album with **year tolerance ±2**; dedupe; owned albums filtered out; up to `MAX_RESOLVED` (12, env-clamped 1–20) kept. `yield` = resolved/suggested is surfaced to the UI.
5. **Optional rerank** (`_rerank_resolved`): same Option-3 reranker over the resolved pool; on failure, recall order is kept (never fails).
6. **Caching**: results cached in `VibeSearchCache` with `mode=discovery`.
7. **Lite gatefold notes**: `GET /api/crate/vibe-discovery/notes?album_id=…` returns short LLM notes per discovered album, cached 30 d in Datastore (`VibeDiscoveryNotes`).
8. **Fallback chain (never fail, never empty)**: fewer than 3 grounded albums ⇒ empty state with rephrase guidance; provider failure ⇒ `crate_fallback` banner ("showing crate matches"); no crash path to the user.

**Frontend**: poll loop → render (APP-21: top 3 large gatefolds + compact remainder, inside the always-present collapsed row).

### C.4 ML / AI stack (libraries and models)

| Layer | Library / Model | Role |
|---|---|---|
| Dense semantic retrieval | `sentence-transformers` ≥ 2.2 — **`all-MiniLM-L6-v2`** (384-dim) | Query + catalog embeddings; same model family reused for APP-18 zero-shot classification of liner notes (`derived_moods`, `macro_genre`, descriptive tags in BigQuery golden tables) |
| Vector math | `numpy` ≥ 1.24 | In-memory flat embedding matrix, normalized dot-product scoring; catalog vectors precomputed (per-request cost = 1 query encode) |
| LLM provider A | **Mistral AI** Chat Completions — `mistral-small-latest` compiler & default reranker (`MISTRAL_COMPILER_MODEL` / `MISTRAL_RERANKER_MODEL`; reranker can be pointed at Ministral 3 14B) | Vibe Compiler (intent JSON), Option-3 reranker, discovery recall, discovery rerank, gatefold notes |
| LLM provider B | **Google Gemini** `gemini-3.5-flash-lite` (`GEMINI_MODEL`) via `generativelanguage.googleapis.com` | Drop-in alternative adapter; JSON mime enforced; thought-token handling |
| Out-of-crate grounding | `spotipy` ≥ 2.24 (Spotify Web API `sp.search`) | Real-album resolution, artwork, Spotify URLs |
| Fuzzy matching | stdlib `difflib` | Suggestion → catalog match (threshold 0.60, ±2 years) |
| Intent heuristics | stdlib `re`, custom lexicons | Multi-intent deconstruction, typo correction, iconic-label dictionary (Blue Note, Warp, 4AD, ECM, …), intensity/acclaim detection |
| Data layer | `google-cloud-bigquery` (+Storage accelerator), `pandas`/`pyarrow`, `google-cloud-datastore` | Golden catalog tables (partitioned/clustered by user), cache & job records |
| Serving | `flask` ≥ 3.0, `gunicorn` on Cloud Run | Routes; blueprint keeps HTTP thin |

**LLM guardrails common to all calls:** strict timeout (2.5 s default, `VIBE_LLM_TIMEOUT`, clamp 1–10 s; discovery recall override `VIBE_DISCOVERY_LLM_TIMEOUT`), `temperature 0.2`, `response_format=json_object` (Mistral) / JSON mime (Gemini), markdown-fence-tolerant JSON extraction, token-truncation salvage (`_repair_truncated_json` keeps complete entries only), schema validation with clamps, and deterministic fallback on every failure mode.

### C.5 Caching tiers (latency & cost control)

| Tier | Key | TTL / Cap | Serves |
|---|---|---|---|
| In-process dict | vibe cache key | cap 256 entries, TTL from Datastore setting | Repeat digs on same instance, ~80–130 ms |
| Datastore `VibeSearchCache` | `user::q::scope::horizon::provider::mode` (discovery adds `mode=discovery`) | TTL config (`VIBE_SEARCH_CACHE_TTL`) | Cross-instance repeat digs/discoveries; LLM skipped |
| Datastore `VibeDiscoveryJob` | `(user_id, query)` | 30 s staleness | 202 pre-warm dedupe; single in-flight job per user+query |
| Datastore `VibeDiscoveryNotes` | album | 30 d | Gatefold notes |
| User catalog | in-process `_user_album_cache` + `UserCatalogCache` entity | warmed by `/api/crate/warm` on app open | Candidate pool & exclusion list without BQ round-trips |
| Embeddings | `data/embeddings_minilm.npy` + `catalog_cache.json` loaded at boot (`warmup_vibe_engine`, thread-safe model init) | process lifetime | <200 ms first dig |

### C.6 API contract summary

| Endpoint | Params | Returns |
|---|---|---|
| `GET /api/crate/vibe-search` | `q`, `scope`, `horizon`, `provider`, `mode`, `limit` | `{query, detected_intent, results_count, results[{album_id, album_name, album_artist_name, album_image_url, vibe_score, vibe_reasons, …}], engine, fallback, cached, fallback_reason?}` |
| `GET /api/crate/vibe-discovery` | `q`, `limit`, `provider`, `rerank` | `200 {results[{artist/album resolved fields, llm_reason, album_image_url, album_url}], yield, banner?}` or `202 {pending, job_id}`; `crate_fallback` on degradation |
| `GET /api/crate/vibe-discovery/notes` | `album_id`, `album_name`, `artist_name`, `provider` | `{album_id, notes}` (30 d cache) |
| `GET /api/crate/warm` | — | `{status: warming}`; primes catalog + vibe engine |

### C.7 Configuration surface

`VIBE_LLM_PROVIDER`, `VIBE_LLM_MODE` (APP-21 kill-switch), `VIBE_LLM_TIMEOUT`, `MISTRAL_API_KEY`, `MISTRAL_COMPILER_MODEL`, `MISTRAL_RERANKER_MODEL`, `GEMINI_API_KEY`/`GOOGLE_API_KEY`, `GEMINI_MODEL`, `VIBE_DISCOVERY_MAX_SUGGESTIONS`, `VIBE_DISCOVERY_MAX_RESOLVED`, `VIBE_DISCOVERY_MATCH_THRESHOLD`, `VIBE_DISCOVERY_PREWARM`, `VIBE_DISCOVERY_PREWARM_DAILY_CAP`, `VIBE_DISCOVERY_LLM_TIMEOUT`, `VIBE_SEARCH_CACHE_TTL`. Secrets via Secret Manager.

### C.8 Cost & latency model (order of magnitude, per APP-19B)

- In-crate dig (rerank): 1 LLM call (~≤1.5 k tokens in / ≤500 out) + 1 query embed; cached repeats ~free. p50 well under the 2.5 s timeout; fallback keeps p100 bounded.
- Discovery: 1 compiler call + 1 recall call (longer budget) + ≤12 `sp.search` calls (+1 optional rerank); amortized by pre-warm (most first expansions hit a warm job) and Datastore caching; daily pre-warm cap bounds worst case.
- APP-21 effect: rerank-always adds ~1 small LLM call per uncached dig (bounded by timeout + fallback + cache); expansion-triggered discovery is expected to *reduce* cost vs. the always-visible button by removing accidental/redundant presses.

### C.9 APP-21 touch points on this machinery (implementation map)

| Change | Files |
|---|---|
| Rerank default, checkbox removal, env kill-switch | `services/vibe_llm.py` (mode resolution default), `routes/crate.py` (param defaults), `templates/explorer.html` |
| Discovery `rerank=1` | `templates/explorer.html` (fetch param) |
| Button → collapsed-row trigger | `templates/explorer.html` (markup + `executeVibeDiscovery`/`toggleDiscoverySection` merge) |
| Discovery spotlight row | `templates/explorer.html` (reuse Spotlight card renderer for top 3) |
| Presets-in-search dropdown | `templates/explorer.html` (markup + `applyVibeChip` rework) |
| Intent banner → on-demand Insights popover (FR-9) | `templates/explorer.html` (`vibeIntentBanner`/`vibeIntentBadges` markup replaced by popover rendering from existing `lastVibeIntent` / `lastVibeResults` JS state; degraded state = icon glyph/color swap + user-language tooltip from existing `fallback` payload field) |
| Pool cap + expander, analytics event | `templates/explorer.html`, analytics route if FR-8 instrumented server-side |
| Tests | Extend `tests/` vibe search/discovery suites for default-mode behavior; UI states verified via existing test style (mocked HTTP/SDK) |

### C.10 Open questions (block nothing; resolve in build review)

1. Zero-match digs: hide the Beyond-the-Crate row (strict) or allow discovery when the crate has nothing? (Design leans hide; discovery-with-empty-input is still a valid use case worth one line of copy.)
2. Rerank-always: confirm cost delta in prod logs for one week via the `engine` badge before removing the `compiler` API mode entirely.
3. Expander analytics: reuse the existing analytics route or log client-side only?

---

*End of APP-21 spec.*
