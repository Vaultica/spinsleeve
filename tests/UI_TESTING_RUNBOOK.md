# SpinSleeve V2: Manual UI & Integration Testing Runbook

This runbook defines the structured manual verification checklist for testing SpinSleeve V2 locally (or in beta staging environments) after code refactoring, bug fixes, or feature delivery.

---

## 1. Test Environment Setup
1. Start the local Flask development server against your GCP project credentials:
   ```bash
   cd src/report_v2
   export GCP_PROJECT=secret-compass-181513
   export FLASK_DEBUG=1
   python3 app.py
   ```
2. Open your browser at `http://localhost:8080`.

---

## 2. Comprehensive UI & Integration Validation Checklist

### 🚪 Auth & Landing (`/login`)
- [ ] **Rotating Vinyl Platter:** Verify the original 33⅓ RPM spinning vinyl platter SVG (`ICON_A_SVG`) spins smoothly on the landing page.
- [ ] **Spotify OAuth Flow:** Click **"Connect with Spotify"**, authorize via OAuth PKCE callback (`/callback`), and confirm successful redirection to the main library explorer.

### 🏛️ Library Explorer (`/` & `/beta/`) & Logo Home Navigation
- [ ] **Logo Home Button:** Click the **SpinSleeve logo / title block** on the top left from any view (Analytics, SpinPals, or Crate Digger). Verify it acts as a home button, instantly navigating back to the main Library view.
- [ ] **Virtual Record Crate:** Confirm album sleeves load in grid view with normalized play count badges (`🔥 X Plays`).
- [ ] **Sorting Controls:** Test all options in the **Sort dropdown** (*Artist A-Z*, *Albums Year desc*, *Heavy Rotation 30D*).
- [ ] **30-Second Audio Previews:** Hover over album cards to verify needle-drop audio preview snippets play correctly.
- [ ] **12" Gatefold Archival Reader & Zero-Flash Tracklist:** 
  - Click any album sleeve to open the gatefold modal. Verify that archival liner notes, scores, and tracklists appear.
  - **Zero Track Flashing:** Switch rapidly between different albums. Confirm that opening a new gatefold instantly clears the previous album's tracklist and displays the loading pulse placeholder (`"Loading physical vinyl tracklist..."`) with zero visual lingering of old tracks.
  - **In-Memory & Datastore Caching:** Click the same album multiple times. Verify subsequent opens load instantly (<50ms) via in-memory and Cloud Datastore cache (`exclude_from_indexes`, zero 1500-byte property size warnings).

### 🎛️ Crate Digger (`/recommend` & Workspace Switcher)
- [ ] **Unified Workspace Navigation:** Confirm Crate Digger is integrated as a sub-tab / mode inside the Library workspace (`Saved Vinyl` | `Crate Digger` | `Streamed / Unowned`), with no redundant top-level Crate Digger tab in the header.
- [ ] **Full Library Scope:** Switch to Crate Digger mode while the library is sorted by heavy rotation. Verify that recommendations evaluate against the **full library collection** rather than being restricted to the 30-day subset.
- [ ] **Vibe & Era Filters:** Test discovery vibe pills (*Chill, Energetic, Mellow, Vintage*).
- [ ] **Time Horizon Switcher:** Toggle between *🔥 Heavy Rotation (Last 30 Days)* and *🏛️ All-Time Collection*, verifying recommendation weights and pool updates.
- [ ] **Spin Again:** Click **"Spin Again"** to verify recommendation shuffling.

### 🔮 LLM Vibe Digger (`APP-19`, vibe-search on `/` & `/recommend`)

Mechanics (apply before running the prompt kit below):
- [ ] **Deep Rerank Toggle:** On Explorer and Recommender, find the **⚡ Deep Rerank** checkbox at the right end of the inspiration-chips row. Unchecked = `compiler` mode; checked = `mode=rerank`.
- [ ] **Engine Status Chips:** After each search, the intent banner shows `🤖 <provider:mode>` plus `· cached` on repeat searches; a failed LLM call shows an amber `⚠️ LLM fallback` chip (hover for the reason).
- [ ] **Cache Behavior:** Repeat an identical search within 6h — expect the `· cached` chip and a near-instant response. Changing query text, scope, or horizon produces a fresh result.
- [ ] **Server Log:** Each search logs one line — `Vibe LLM (<provider>/<mode>) ok: Xms, cached=False`, `... served from cache: Xms`, or a fallback warning with latency and reason.
- [ ] **Provider Override:** Explicit URL params win over env defaults: `&provider=mistral|gemini|heuristic&mode=compiler|rerank`.

Prompt kit (compare toggle off vs on per prompt; run each twice to verify the cache):

*Negation & exclusions (weakest skill of the heuristic baseline):*
1. `rainy Tokyo midnight jazz that isn't sleepy`
2. `punk albums that are actually fun, not angry`
3. `ambient music with rhythm, but no beats`
4. `warm acoustic guitar on a sunny porch, nothing electronic` (any electronic top-pick = fail)
5. `harpsichord or prepared piano that isn't baroque`

*Multi-constraint stacking:*
6. `90s slowcore with whispery vocals and sad guitars`
7. `dusty soul 45s with raw horns, pre-1975 only` (era compliance is the test)
8. `aggressive early 80s hardcore punk under 2 minutes`
9. `melancholic orchestral strings for a film noir montage`

*Deep music knowledge (labels, scenes, instruments):*
10. `blue note records with a vintage hard bop sound`
11. `hypnotic kalimba or mbira patterns, modern production`
12. `krautrock that grooves more than it drones`
13. `Arthur Russell-style cello disco dub`
14. `ecm-style spacious jazz that isn't cold or sterile`

*Self-referential / crate-aware (scope + telemetry):*
15. `records I've been playing a lot recently that feel euphoric` (top picks must have high 30d plays)
16. `unplayed ambient albums in my crate for a meditation morning` (top picks must be near-zero plays)
17. `forgotten 90s records in my collection I've overlooked` (reranker should demote heavy-rotation albums)
18. `what should I play at a dinner party with foodie friends` (context inference, no genre words)

*Vague / poetic:*
19. `songs for the blue hour`
20. `records that sound like the cover is beige` (interpretation quality check via `llm_reason`)

Pass criteria: rerank beats compiler/heuristic on negation, instrument-specificity, and label-knowledge prompts without regressing on label/era prompts; zero fallbacks on compiler; rerank timeout rate acceptable with `VIBE_LLM_TIMEOUT=4`.

### 🔍 Dig Beyond the Crate (APP-19B Vibe Discovery)
- [ ] **Button Gating:** Run a vibe search in Library Explorer or Crate Digger; verify the **🔍 Dig Beyond the Crate** button appears next to the Deep Rerank toggle and works on both consoles.
- [ ] **Collapsible Section:** After digging, verify the **🔍 Beyond the Crate** header row appears *below the default dig results*, **collapsed by default** with an album-count badge once results land. Clicking the header toggles the row open/closed with the chevron rotating.
- [ ] **Full Sleeve Cards:** Expand the section. Discovered albums render as full sleeve cards — same presentation as crate results (full-bleed cover, hover-scale, sleeve shadow) — each wearing the 🔍 Discovery corner badge instead of a play-count badge, with the `llm_reason` fit line under the artist.
- [ ] **Hover 30s Preview:** Hover a discovery sleeve; verify the needle-drop 30-second audio snippet plays with the audio-pulse indicator, identical to crate cards.
- [ ] **Full Gatefold with 30s Audio:** Click a discovery sleeve. The standard gatefold modal opens: cover, artist, label + track count, Side A/B tracklist, and the 30-second preview player. Sparse archival panels (scores/personnel) stay hidden. Meta line shows "🔍 Beyond the Crate" instead of play counts.
- [ ] **LLM Liner Notes Fallback:** In the discovery gatefold, the Album Description panel first shows "Writing liner notes…", then the one-paragraph LLM summary. Reopen the same album: notes load instantly from the 30d `VibeDiscoveryNotes` cache.
- [ ] **Pre-warm / Polling:** Click discovery immediately after a fresh vibe search. If the backend pre-warm is still running, verify the `🔍 Hunting beyond your crate…` banner shows and the UI polls (up to ~8s) before rendering results or the still-digging message.
- [ ] **1-Click Save:** Click **Save to Library** on a discovered album; verify it saves via the existing save flow and the library refreshes.
- [ ] **Empty State:** Try an ungroundable phrasing; verify *"Couldn't ground enough real albums for this vibe — try a different phrasing."* and that no ungrounded suggestion ever renders.
- [ ] **Fallback Chip:** With LLM keys removed (or provider down), verify the `🔍 Discovery unavailable — showing crate matches` chip appears and in-crate results remain visible.

### 📊 Telemetry & Analytics (`/analytics`)
- [ ] **Listening Clock Heatmap:** Confirm the listening clock heatmap renders correctly.
- [ ] **Timeframes:** Switch between dynamic date ranges (7d, 30d, This Year, All-Time) and verify listening telemetry updates.

### 🤝 SpinPals CrateMates (`/pals`)
- [ ] **Listening Lounge:** Verify the member directory loads active friend avatars and record counts.
- [ ] **Compatibility Gauge:** Check the hybrid acoustic chemistry gauge and Top 5 borrow recommendations.

### 👑 Admin Control Deck (`/admin`)
- [ ] **Pre-Approvals & Toggles:** Verify whitelist pre-approvals table and SpinPals opt-in toggles.
- [ ] **Admin Impersonation:** Click **"Assume View"** on a test user. Verify the persistent `↩ Revert` escape banner appears in the header. Click `↩ Revert` to return safely to admin mode.

### ⚙️ User Settings & Avatar Picker (`APP-04` & `APP-12`)
- [ ] **Header Profile Dropdown:** Click your avatar in the header to open the dropdown menu.
- [ ] **Music Legend Persona Picker:** Open the avatar picker modal, select a legend (e.g., *Chet Baker* or *David Bowie*), and save. Verify the avatar updates instantly across the header.
- [ ] **Privacy Toggles:** Test the **SpinPals Opt-In/Out** and **Scrobble Sync Pause** toggle switches.
