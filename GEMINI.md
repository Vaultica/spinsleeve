# SpinSleeve: Project Memory & Architectural Constitution

Automatically loaded by Gemini CLI at session start. Defines non-negotiable architectural invariants, module boundaries, and active project state. Historical release notes live in `CHANGELOG.md`.

`AGENTS.md` (ponytail lazy-senior-dev ruleset) also applies to every session and every agent working in this repo.

---

## 1. Project Overview & Environments

* **Application:** **SpinSleeve** — Virtual vinyl crate, 12" gatefold archival reader, listening telemetry engine, and friend-to-friend taste compatibility platform.
* **Production URL:** `https://spinsleeve.cc` (routes `/**` via Firebase Hosting `secret-compass-181513` to Cloud Run `spotify-dashboard-beta`; `/beta/*` routes remain backwards-compatible).
* **GCP Project:** `secret-compass-181513` | **Compute:** `europe-west2` | **BigQuery:** `US` (`spotify_v2`) | **Vault & Cache:** Cloud Datastore (`User`, `UserCatalogCache`, `PalCompatibilityCache`, `UserAnalyticsCache`).

---

## 2. Non-Negotiable Architectural Invariants

1. **Strict Layer & Blueprint Separation:**
   - Flask route blueprints (`src/report_v2/routes/*.py`) MUST ONLY handle HTTP request/response parsing, session checks, and template/JSON rendering.
   - Route handlers MUST NEVER import BigQuery or Datastore clients directly; all data access and business logic live in `src/report_v2/services/*.py`.
2. **Multi-Tenancy & BigQuery Cost/Partition Guardrails:**
   - Every query or DML operation on tenant tables (`playback_history`, `user_saved_albums`, `user_albums_features_table`) MUST filter and cluster by `user_id`.
   - Album title joins MUST use composite key `(LOWER(TRIM(album_name)), LOWER(TRIM(artist_name)))`.
   - Shared metadata (`album_enriched_metadata`) is global across tenants keyed by `album_id`.
   - DML writes/merges to partitioned BigQuery tables MUST batch by year/partition (preventing `400 Too many partitions` errors) and set `maximum_bytes_billed` on ad-hoc/analytics queries.
3. **Cache Invalidation Discipline:**
   - Mutations that alter user library, scrobbles, or privacy settings (sync completion, GDPR upload, `/settings` toggles, `?clear_cache=1`) MUST explicitly invalidate affected Datastore cache keys (`UserCatalogCache`, `PalCompatibilityCache`, `UserAnalyticsCache`).
4. **Data Cleanliness & Zero `NaN`s:**
   - BigQuery/Pandas outputs MUST be sanitized via `safe_str()`, `safe_int()`, and `safe_float()`. Never serialize raw `NaN` or `NaT` into JSON responses.
5. **Session Cookie & OAuth PKCE:**
   - Flask session cookie MUST be named `__session` with `path="/"` (Firebase Hosting strips all other cookies).
   - Always instantiate `SpotifyOAuth(..., show_dialog=True)` to prevent cross-account token pollution.
6. **Admin Impersonation & Zero-Lockout:**
   - `/admin/assume/<id>` enforces the assumed user's permission flags while `admin_required` checks `session["admin_user_id"] in ADMIN_USER_IDS`. Locked views MUST render escape links to `/admin/revert` and `/admin`.
7. **SpinPals Privacy & Sync Pause Guards:**
   - New users default to `pals_opt_in: False`. `fetch_pals_directory()` strictly filters `pals_opt_in == True`.
   - `pipeline_v2/sync.py` MUST skip users where `sync_paused == True`.
8. **Python Module Headers & Modularity:**
   - Every `.py` file MUST begin with a module docstring stating its architectural purpose, responsibilities, and key exports. Keep modules focused (<400 lines where practical).
9. **Parallel Agent & Dev/QA Isolation (`AGENT_WORKFLOW_GUARDRAILS.md`):**
  - Parallel or unattended sessions MUST run in an isolated git worktree/branch (`feat/<feature-id>-<slug>`) with declared file ownership; never edit `CHANGELOG.md`, `app_config.py` (`APP_VERSION`), or `firebase.json` inside parallel feature branches.
  - Pipeline, schema, and backfill changes MUST target feature-suffixed BigQuery QA tables (e.g., `*_app_16`) and mocked or namespaced Datastore keys—never live production tables or live `User`/cache entities.

---

## 3. Modular Project Map

* **`src/report_v2/` (Cloud Run Web Application):**
  * `app.py`: Thin Flask entrypoint, middleware, error handlers, and blueprint registration.
  * `app_config.py`: Single source of truth for `APP_VERSION`, environment constants, `ADMIN_USER_IDS`, and static SVG/icon assets.
  * `routes/`: Modular Flask blueprints (`auth`, `crate`, `analytics`, `pals`, `admin`).
  * `services/`: Data access, BigQuery queries, Datastore caching, and recommendation/compatibility engines.
  * `templates/`: Jinja2 HTML views and shared navigation/audio components.
* **`src/pipeline_v2/` (Cloud Run Jobs):**
  * `sync.py`: Multi-tenant token refresh & incremental Spotify play/library sync into `spotify_v2`.
  * `enrich.py`: Wikipedia/Discogs scraper + NLP mood/genre classifier populating `album_enriched_metadata`.
* **`tests/`:** `unittest` suite covering invariants, caching, routes, and pipelines.
* **`.gemini/agents/`:** Specialized subagents (`reviewer`, `session_reviewer`, `tester`, `scribe`, `deploy_assistant`, `session_closer`).
* **Docs:** `VIBE_CODING_MANUAL.md` (Agent Orchestration), `AGENT_WORKFLOW_GUARDRAILS.md` (Parallel & Autonomous Safety), `PROJECT_ROADMAP.md` (What/Why & Backlog), `ROADMAP_TECHNICAL_SPECS.md` (Schemas/Contracts), `ARCHITECTURE_AND_FEATURES.md` (As-Built Ledger), `CHANGELOG.md` (Full Release History), `INFRASTRUCTURE_RUNBOOK.md` (DR & DDL).

---

## 4. Active State & Next Milestones

* **Current Production Release:** `v2.9.3` (Mix edition canonical key normalization PR #18, BigQuery enrichment type fix PR #19, Cloud Build Docker layer caching & pre-built base image spec PR #20, 174/174 unit tests passing).
* **Next Planned Milestone:** `Phase 8` — Live Apple Developer Account Enrollment & Web API Token Exchange (`APP-02c`).

---

## 5. Standard Commands

```bash
# Run full unit test suite (standard across all agents)
.venv/bin/python3 -m unittest discover tests

# Trigger background Cloud Run jobs on-demand
gcloud run jobs execute spotify-v2-pipeline-job --region=europe-west2
gcloud run jobs execute spotify-v2-enrichment-job --region=europe-west2 --args="enrich.py,100"

# Fast test accounts in header
# Admin: sergebou | User: sarahboosch | Test: 31sevhztrcbajfcowsahl7z2p26q
```

---

## 6. Session Closure & Ledger (Last 3 Sessions)

When the user says **"close the build session"**, invoke `@session_closer` to verify `APP_VERSION` in `src/report_v2/app_config.py`, sync `CHANGELOG.md` and `PROJECT_ROADMAP_AND_SPECS.md`, log spend below, and push after confirmation.

| Release | Date | Turns | Est. Input | Est. Output | Est. Spend | Primary Deliverables |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`v2.8.7`** | 2026-11-23 | 5 | ~200,000 | ~4,500 | **~$0.01** | APP-18 Zero-Shot Semantic Text Classification (`sentence-transformers/all-MiniLM-L6-v2`) in `classifier.py`, profiling script & report (`classifier_comparison_report.md`), Analytics page macro-genre filter alignment, 98/98 unit tests passing, deployed Cloud Run revision `spotify-dashboard-beta-00074-9hb`. |
| **`v2.8.8`** | 2026-11-25 | 9 | ~9,985,000 (9.1M cached) | ~28,900 | **~$0.23** | 12" Gatefold Enrichment Diagnostics, `--missing-gatefolds` (`-m`) CLI mode, Play Count Attribution CTE Alignment across editions, Quality Score Guard (`GREATEST`), 102/102 unit tests passing, live batch enrichment (Murcof, Chilly Gonzales, BADBADNOTGOOD), deployed Cloud Run revision `spotify-dashboard-beta-00079-gjd`. |
| **`v2.8.9`** | 2026-11-25 | 7 | ~320,000 | ~6,500 | **~$0.02** | Dominant-Genre Multi-Vote Classification, Lexicon Expansion, BigQuery Catalog Reclassification (578 albums, 319 reclassified, unclassified plummeted 27% -> 12.4%), Crate filter dropdown alignment ("Other / Unclassified" pinned), 105/105 unit tests passing, deployed Cloud Run revision `spotify-dashboard-beta-00080-fvd`. |
| **`v2.9.0`** | 2026-11-26 | 8 | ~450,000 | ~8,500 | **~$0.03** | APP-19 Natural Language "Vibe Digger" & Semantic Crate Discovery Engine (Model 2 Multi-Intent Hybrid Ranker, `vibe_search.py`, precomputed `embeddings_minilm.npy`), 12" Gatefold Record Label Imprint Badge with 0ms instant modal display, Streamlined Crate Digger UI & Navigation Unification (`🔮 Crate Digger` navbar & 3-way workspace switcher), 118/118 unit tests passing, deployed Cloud Run revision `spotify-dashboard-beta-00081-6n7`. |
| **`v2.9.0 (PR #12)`** | 2026-11-28 | 4 | ~250,000 | ~5,500 | **~$0.02** | Admin Emergency Rescue Key (`ADMIN_RESCUE_KEY`) & zero-lockout protocol (`/admin/rescue`), auto-revert on `/logout`, pending screen revert button, gatefold datastore index & track flash fixes, unified crate navigation, `CLOUDSDK_PYTHON` deployment assistant enforcement, 119/119 unit tests passing (`fix/admin-emergency-rescue`). |
| **`v2.9.1 (PR #13)`** | 2026-11-28 | 6 | ~350,000 | ~7,500 | **~$0.03** | APP-19 LLM Vibe Digger upgrade with pluggable Mistral (`mistral-small-latest`) / Gemini (`gemini-3.5-flash-lite`) providers (`vibe_llm.py`), Deep Rerank UI toggle & execution path status chips (`engine`, `cached`, `fallback`), truncation resilience, structured INFO logging per vibe search outcome, APP-19B Vibe Discovery spec (`design/APP_19B_DISCOVERY_SPEC.md`), 169/169 unit tests passing, manual production deployment (`feat/app-19-llm-vibe`). |
| **`v2.9.2 (PR #15)`** | 2026-11-29 | 20 | ~1,400,000 | ~35,000 | **~$0.08** | APP-19 boot-time vibe warm-up hardening (thread-safe `_get_transformer_model()` double-checked locking, WARNING diagnostics, warm-up duration log, `tests/test_vibe_warmup.py`), APP-19 LLM provider secrets runbook (PR #14), APP-19B Vibe Discovery prototype + ground-truth eval harness & §7.5/§16 spec amendments (draft PR #16), 173/173 unit tests passing. |
| **`v2.9.3 (PRs #18, #19)`** | 2026-12-03 | 5 | ~300,000 | ~8,000 | **~$0.02** | Mix edition canonical key normalization (`tests/test_canonical_dedup.py`), enrichment pipeline BigQuery `COALESCE` type mismatch fix (`src/pipeline_v2/enrich.py`), 174/174 unit tests passing. |
| **`v2.9.6 (PR #30)`** | 2026-12-06 | 7 | ~280,000 | ~6,500 | **~$0.03** | APP-21 Crate Digger Declutter & "Dig Beyond" UX Refinement: `rerank` default + `VIBE_LLM_MODE` kill-switch (`vibe_llm.py`, `crate.py`), presets-in-search dropdown, on-demand `ⓘ`/`⚠` Insights popover, collapsed Beyond-the-Crate trigger with `rerank=1` & top-3 Spotlight cards, 12-item candidate pool cap + expander (`explorer.html`), 50/50 + 12/12 vibe tests passing (`feat/app-21-cratedigger-declutter`). |

---

## 7. Agent Autonomy & Operational Workflow

* **Autonomous Code & Test Modifications:**
  - The agent is fully authorized to edit source code (`src/`), test files (`tests/`), and configuration files directly when fulfilling user feature requests or bug fixes during active development sessions.
* **Gated Actions (Explicit Approval Required — Never Execute in Unattended / Non-Interactive Mode):**
  - **Live Deployments & Remote Git:** Pushing code/containers to Cloud Run (`gcloud run deploy`, `gcloud run jobs deploy`), Firebase Hosting (`firebase deploy`), Cloud Scheduler updates, or `git push` require explicit user sign-off.
  - **Data & Schema Changes:** BigQuery DDL/DML on live `spotify_v2` tables (non-suffixed), schema migrations, or production Datastore writes/invalidations require prior user confirmation.
* **Validation Standard:**
  - Every code modification must be verified by running the unit test suite (`.venv/bin/python3 -m unittest discover tests`) to ensure all tests pass successfully prior to reporting completion.
