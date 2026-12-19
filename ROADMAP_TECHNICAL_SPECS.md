# SpinSleeve Technical Specifications & System Architecture Design

**Target Application:** SpinSleeve (`https://spinsleeve.cc`)  
**Production Platform:** Google Cloud Platform (`europe-west2`, London & `US` Multi-Region)  
**Document Purpose:** Definitive technical design and engineering architecture for all backlog features. This document articulates **HOW** each feature is engineered (schemas, API contracts, caching tiers, algorithms, and security boundaries), cleanly decoupled from the product roadmap's **WHAT** (user value and prioritization).

---

## Table of Contents
1. [Core Architectural Invariants](#1-core-architectural-invariants)
2. [Category: Infrastructure & Cloud Architecture (`INFRA`)](#2-category-infrastructure--cloud-architecture-infra)
   - [`INFRA-01`: Fresh GCP Project Migration & Environment Isolation](#infra-01-fresh-gcp-project-migration--environment-isolation)
   - [`INFRA-02`: Infrastructure as Code via Terraform](#infra-02-infrastructure-as-code-via-terraform)
   - [`INFRA-03`: Sub-100ms Multi-Tier Caching & Query Consolidation](#infra-03-sub-100ms-multi-tier-caching--query-consolidation)
3. [Category: DevOps, CI/CD, Observability & Reliability (`OPS`)](#3-category-devops-cicd-observability--reliability-ops)
   - [`OPS-01`: Automated GitHub Actions CI/CD Pipeline](#ops-01-automated-github-actions-cicd-pipeline)
   - [`OPS-02`: Cloud Monitoring Baseline, Alerting & Health Probes](#ops-02-cloud-monitoring-baseline-alerting--health-probes)
   - [`OPS-03`: Instant Admin Notifications for User Join Requests](#ops-03-instant-admin-notifications-for-user-join-requests)
4. [Category: Core Application & Vinyl Streaming (`APP`)](#4-category-core-application--vinyl-streaming-app)
   - [`APP-01`: 12" Gatefold Tracklisting & Side A / Side B Breakdown](#app-01-12-gatefold-tracklisting--side-a--side-b-breakdown)
   - [`APP-02`: Cross-Platform Apple Music Library Onboarding](#app-02-cross-platform-apple-music-library-onboarding)
   - [`APP-03`: In-App User Feedback & Liner Notes Wishlist Collector](#app-03-in-app-user-feedback--liner-notes-wishlist-collector)
   - [`APP-04`: Music Legend Illustrated Avatar Persona Engine](#app-04-music-legend-illustrated-avatar-persona-engine)
   - [`APP-07`: "Played But Not Owned" Discovery Crate](#app-07-played-but-not-owned-discovery-crate)
   - [`APP-08`: Full-Length Virtual Turntable Player (Spotify Web Playback SDK)](#app-08-full-length-virtual-turntable-player-spotify-web-playback-sdk)
   - [`APP-11`: Collector’s Inscriptions: Personal Album Ratings & Archival Notes](#app-11-collectors-inscriptions-personal-album-ratings--archival-notes)
   - [`APP-17`: Unified Crate Workspace Architecture](#app-17-unified-crate-workspace-architecture)
   - [`APP-20`: Deep Gatefold — Album Narrative & Critical Reception Enrichment](#app-20-deep-gatefold--album-narrative--critical-reception-enrichment)
5. [Category: Tactical Polish & UX Streamlining (`POLISH`)](#5-category-tactical-polish--ux-streamlining-polish)
   - [`POLISH-02`: Library Explorer 30-Day Sort Initialization Fix](#polish-02-library-explorer-30-day-sort-initialization-fix)
   - [`POLISH-03`: Normalized Decimal Play Count & Contextual Badges](#polish-03-normalized-decimal-play-count--contextual-badges)
   - [`POLISH-06`: Admin Portal Table Formatting & Column Alignment](#polish-06-admin-portal-table-formatting--column-alignment)
6. [Category: Brand Identity, Public Landing & Monetization (`BRAND`)](#6-category-brand-identity-public-landing--monetization-brand)
   - [`BRAND-01`: Public Landing Page & Feature Showcase Architecture](#brand-01-public-landing-page--feature-showcase-architecture)
   - [`BRAND-02`: Buy Me a Coffee Supporter Integration](#brand-02-buy-me-a-coffee-supporter-integration)
   - [`BRAND-04`: Software License & IP Protection Architecture (AGPLv3 vs. PolyForm)](#brand-04-software-license--ip-protection-architecture-agplv3-vs-polyform)
7. [Category: Technical Documentation (`DOCS`)](#7-category-technical-documentation-docs)
   - [`DOCS-01`: Comprehensive Architecture Blueprint (Mermaid Topology)](#docs-01-comprehensive-architecture-blueprint-mermaid-topology)
8. [Category: Machine Learning & Semantic Discovery (`ML`)](#8-category-machine-learning--semantic-discovery-ml)
   - [`APP-18`: Zero-Shot Semantic Text Classification Architecture](#app-18-zero-shot-semantic-text-classification-architecture)
   - [`APP-19`: Natural Language "Vibe Digger" & Semantic Crate Discovery Architecture](#app-19-natural-language-vibe-digger--semantic-crate-discovery-architecture)

---

## 1. Core Architectural Invariants

All new features and architectural changes must strictly adhere to these verified invariants:

1. **Multi-Tenancy & Composite Key Isolation:**
   - Every analytical table in BigQuery (`playback_history`, `user_saved_albums`, `user_albums_features_table`) MUST partition and cluster by `user_id`.
   - All joins and aggregations matching album titles MUST join on composite key `(LOWER(TRIM(album_name)), LOWER(TRIM(artist_name)))` to prevent homonymous collision.
   - The archival liner notes table (`album_enriched_metadata`) is universal and keyed strictly by `album_id` to eliminate redundant scraping across tenants.
2. **Session Cookie Naming:**
   - The Flask session cookie MUST be named exactly `__session` with `path="/"`. Firebase Hosting SSL reverse proxy drops all cookies that do not match `__session`.
3. **Data Sanitization & JSON Safety:**
   - BigQuery/Pandas outputs containing `None`, `NaN`, or `NaT` MUST pass through sanitization helpers (`safe_str()`, `safe_int()`, `safe_float()`) prior to serialization. Raw `NaN` values cause fatal browser-side `JSON.parse` exceptions.
4. **Zero-Lockout Admin Guarantee:**
   - Admin routes require `session.get("admin_user_id") in ADMIN_USER_IDS`. Locked user states must always provide an unauthenticated or escape banner linking to `/admin/revert`.

---

## 2. Category: Infrastructure & Cloud Architecture (`INFRA`)

### `INFRA-01`: Fresh GCP Project Migration & Environment Isolation
* **Technical Objective:** Provision a clean, dedicated GCP project (`spinsleeve-prod`), establishing strict IAM boundaries, isolating billing, and shedding legacy test resources.
* **Architecture & Migration Sequence:**
  1. **New GCP Project Provisioning:** Create project `spinsleeve-prod` attached to master billing account.
  2. **API Enablement:**
     ```bash
     gcloud services enable run.googleapis.com \
                            bigquery.googleapis.com \
                            datastore.googleapis.com \
                            secretmanager.googleapis.com \
                            cloudscheduler.googleapis.com \
                            cloudbuild.googleapis.com \
                            artifactregistry.googleapis.com \
                            --project=spinsleeve-prod
     ```
  3. **IAM Least-Privilege Service Accounts:**
     - `spinsleeve-app-sa@spinsleeve-prod.iam.gserviceaccount.com`: Assigned `roles/datastore.user`, `roles/bigquery.dataViewer`, `roles/bigquery.jobUser`, `roles/secretmanager.secretAccessor`.
     - `spinsleeve-pipeline-sa@spinsleeve-prod.iam.gserviceaccount.com`: Assigned `roles/datastore.user`, `roles/bigquery.admin`, `roles/secretmanager.secretAccessor`.
  4. **Data Migration Pipeline:**
     - BigQuery: Copy dataset `secret-compass-181513.spotify_v2` to `spinsleeve-prod.spotify_v2` via BigQuery Data Transfer Service or cross-project table copy:
       ```sql
       CREATE SNAPSHOT TABLE `spinsleeve-prod.spotify_v2.playback_history`
       CLONE `secret-compass-181513.spotify_v2.playback_history`;
       ```
     - Datastore: Export `User` entities to Cloud Storage bucket, import into `spinsleeve-prod` via `gcloud datastore import`.
  5. **Custom Domain Cutover:** Re-link Firebase Hosting site `spinsleeve` to domain `spinsleeve.cc`. Zero downtime achieved via pre-warmed Cloud Run service.

---

### `INFRA-02`: Infrastructure as Code via Terraform
* **Technical Objective:** Codify 100% of cloud resources into declarative, version-controlled HCL configurations under `/terraform`.
* **Module Structure:**
  ```text
  terraform/
  ├── main.tf                 # Provider setup & module orchestration
  ├── variables.tf            # Project ID, region, image tags
  ├── outputs.tf              # Service URLs and resource IDs
  ├── backend.tf              # GCS locked remote state
  └── modules/
      ├── bigquery/           # Datasets, tables, clustering, scheduled views
      ├── cloud_run/          # Cloud Run service & Cloud Run Jobs
      ├── datastore/          # Composite indexes (index.yaml)
      ├── scheduler/          # Cron triggers (Sync every 2h, Enrichment daily)
      ├── secrets/            # Secret Manager placeholders
      └── iam/                # Service accounts & IAM role bindings
  ```
* **State Management:** Remote state stored in Google Cloud Storage bucket `gs://spinsleeve-prod-tfstate` with Cloud Storage object versioning enabled for state locking.

---

### `INFRA-03`: Sub-100ms Multi-Tier Caching & Query Consolidation
* **Technical Objective:** Complete the remaining tiers of `INFRA-03` to drop load times across all views to <50ms.
* **Component Specs:**
  1. **`INFRA-03c`: SpinPals Multi-Query Consolidation & Pal Caching:**
     - *Consolidation:* Eliminate the 3 sequential BigQuery roundtrips in `compute_pal_compatibility()`. Run a single query returning both pal albums and current user library overlap in one pass:
       ```sql
       WITH current_user_albums AS (
         SELECT album_id, 1 as owns
         FROM `spotify_v2.user_saved_albums`
         WHERE user_id = @current_user_id
       )
       SELECT f.*, COALESCE(c.owns, 0) as current_user_owns
       FROM `spotify_v2.user_albums_features_table` f
       LEFT JOIN current_user_albums c ON f.album_id = c.album_id
       WHERE f.user_id = @pal_id;
       ```
     - *Tier 2 Cache:* Store pal compatibility calculations in Datastore `Kind: PalCompatibilityCache` keyed by `f"{user_id}::{pal_id}::{horizon}"` (gzipped binary payload, 24h TTL). Invalidate automatically upon `sync.py` completion.
  2. **`INFRA-03d`: Analytics Listening Telemetry Datastore Cache:**
     - Cache pre-aggregated analytics JSON (listening clock heatmap, era distributions, top artists, fresh vs repeat ratios) in Datastore `Kind: UserAnalyticsCache`.
     - Key format: `f"{user_id}::{range_param}::{genre_param}"`.
     - Invalidate automatically when `sync.py` writes new scrobbles for that user.
  3. **`INFRA-03e`: Browser `sessionStorage` & Instant Client-Side Tab Switching:**
     - Cache serialized user catalog payload in browser `sessionStorage.setItem('spinsleeve_catalog', ...)`.
     - When user switches between `/` (Library) and `/recommend` (Crate Digger), the view renders immediately from local memory (<10ms), eliminating full 2.5 MB HTML re-transfers.

---

### `INFRA-05`: Zero-Cold-Start & High-Concurrency Production Architecture (`--min-instances=1`, 100% Zero-BQ Caching)
* **Technical Objective:** Eliminate Cloud Run scale-to-zero cold starts and ensure sub-50ms response times at scale by maintaining warm container instances and extending Datastore document caching to analytics and social compatibility views.
* **Component Specs:**
  1. **Cloud Run Minimum Warm Instance (`--min-instances=1`):**
     - Maintain at least 1 warm instance 24/7 (`1 vCPU, 512MB RAM`, ~~$5.40/mo idle cost).
     - Eliminates cold starts (2s–4s latency penalty on scale-from-zero) and ensures Python runtime, imports, and GCP client connection pools are permanently warm in memory.
  2. **100% Zero-BQ Analytics & Pal Caching (`INFRA-03d/e` Integration):**
     - Extend background ingestion (`src/pipeline_v2/sync.py`) to pre-compute and store analytics heatmaps (`UserAnalyticsCache`) and pal compatibility payloads (`PalCompatibilityCache`) into Cloud Datastore documents.
     - Live user requests fetch pre-computed JSON documents directly from Datastore with **zero BigQuery queries executed at request time**.
  3. **Global Edge CDN Delivery (Firebase Hosting):**
     - Serve frontend static assets, CSS bundles, and page shells globally across Firebase Hosting CDN edges.
     - Enables instant (<20ms) page shell loading before async API hydration.

---

## 3. Category: DevOps, CI/CD, Observability & Reliability (`OPS`)

### `OPS-01`: Automated GitHub Actions CI/CD Pipeline
* **Technical Objective:** Automate testing, linting, container builds, and deployment on every commit to `master`.
* **Workflow Specifications:**
  1. **Continuous Integration (`.github/workflows/ci.yml`):**
     - Triggers: Pull requests targeting `master`.
     - Matrix: Python 3.10 and 3.11.
     - Steps:
       ```bash
       pip install -r src/report_v2/requirements.txt
       python -m unittest discover -s tests
       ```
     - Enforce branch protection rule: Merges blocked unless all 51+ unit tests pass.
  2. **Continuous Deployment (`.github/workflows/deploy.yml`):**
     - Triggers: Direct push / PR merge to `master`.
     - Authentication: **Google Cloud Workload Identity Federation** (zero static JSON keys stored in GitHub Secrets).
     - Execution:
       ```bash
       gcloud builds submit src/report_v2 --tag=europe-west2-docker.pkg.dev/...
       gcloud run deploy spotify-dashboard-beta --image=...
       ```

---

### `OPS-02`: Cloud Monitoring Baseline, Alerting & Health Probes
* **Technical Objective:** Automated monitoring of service degradation, quotas, and background job failures.
* **Specifications:**
  - **Health Probe:** Add `@app.route("/healthz")` executing lightweight read verification against Datastore and BigQuery (`SELECT 1`).
  - **Uptime Check:** Cloud Monitoring HTTP check probing `https://spinsleeve.cc/healthz` every 60 seconds from 3 worldwide regions.
  - **Alert Policies:**
    - HTTP 5xx Error Rate > 2% over a 5-minute rolling window.
    - Cloud Run CPU saturation > 85% for 10 minutes.
    - Cloud Run Job `spotify-v2-pipeline-job` exit code != 0.
  - **Notification Channels:** Automated email dispatch to `serge.bouschet@gmail.com` with incident runbook link.

---

### `OPS-03`: ✅ ~~Real-Time Admin Email Notifications via Resend~~ (`v2.7.0`)
* **Technical Objective:** Push real-time HTML email notifications to the site administrator when a new user signs in for the first time (`is_approved=False`).
* **Architecture & Flow:**
  - Triggered in `src/report_v2/routes/auth.py` inside the OAuth callback upon initial Datastore `User` entity creation with `is_approved=False`.
  - Service: Resend API (`https://api.resend.com/emails`) via `src/report_v2/services/notifications.py`.
  - Required Environment Secrets / Cloud Run Env Vars:
    - `RESEND_API_KEY`
  - Email Template (`src/report_v2/services/notifications.py`):
    ```html
    <div style="background: #0c0f12; color: #e5e7eb; padding: 20px; border-radius: 10px;">
        <h2 style="color: #1DB954;">🔔 New SpinSleeve Collector Request</h2>
        <p>A new user has signed in and is awaiting approval:</p>
        <ul>
            <li><b>Display Name:</b> {user_name}</li>
            <li><b>Spotify ID:</b> {spotify_id}</li>
            <li><b>Email:</b> {user_email}</li>
        </ul>
        <p><a href="https://spinsleeve.cc/admin" style="background: #1DB954; color: black; padding: 10px 20px; font-weight: bold;">1-Click Approval Portal</a></p>
    </div>
    ```
  - Test Coverage: `tests/test_notifications.py` (verified 66/66 unit tests passing).

---

### `OPS-04`: Monolithic App Modularisation & AI Parsing Optimization
* **Technical Objective:** Decompose monolithic `src/report_v2/app.py` (~7,736 lines) into modular components (`config.py`, `services/`, `routes/`) to maximize AI context efficiency, reduce token consumption by ~70%, and enable fast parallel unit testing.
* **Target Architecture & Directory Structure:**
  ```text
  src/report_v2/
  ├── app.py                 # Thin WSGI entrypoint (< 150 lines: app init, blueprints, error handlers)
  ├── config.py              # Environment variables, GCP project IDs, constants
  ├── routes/
  │   ├── __init__.py
  │   ├── auth.py            # OAuth callbacks, session cookies, logout, avatar picker
  │   ├── crate.py           # Virtual crate browsing, pagination, filtering, unowned crate
  │   ├── pals.py            # SpinPals Lounge, compatibility matching, borrow recs
  │   └── telemetry.py       # Scrobbles, play counts, album spin calculations, historical sync
  └── services/
      ├── bigquery.py        # SQL queries, materialization, telemetry aggregation
      ├── datastore.py       # Token vaults, user metadata, entity caches
      └── spotify.py         # Web API client, token refresh logic
  ```
* **Testing & Regression Protocol:**
  - **Representative Data Fixtures:** Test modularized query and data services against local JSON / Pandas test fixtures mirroring production `playback_history` and `user_saved_albums`.
  - **Automated Unit & Smoke Test Suite:** Execute `.venv/bin/python3 -m unittest discover tests` to verify zero regressions across multi-tenant tenancy isolation, session cookies (`__session`), and NaN sanitization.

---

## 4. Category: Core Application & Vinyl Streaming (`APP`)

### `APP-01`: 12" Gatefold Tracklisting & Side A / Side B Breakdown
* **Technical Objective:** Embed complete vinyl tracklists into the 12" gatefold modal with physical disc breakdown, right-side anchor navigation, gutter padding, and inline audio previews.
* **Data Ingestion & Caching (Approved Hybrid Model & Option A):**
  - **Primary API:** Spotify Web API `sp.album_tracks(album_id)` / Apple Music API.
  - **Endpoint:** `GET /beta/api/album/<album_id>/tracks`
  - **Storage:** Cloud Datastore `Kind: AlbumTracksCache` (shared across all tenants, 30-day TTL). Zero BigQuery DDL migrations.
* **Vinyl Side Splitting Algorithm:**
  ```python
  def split_vinyl_sides(tracks):
      # Discs grouped by disc_number
      discs = {}
      for t in tracks:
          discs.setdefault(t["disc_number"], []).append(t)
      
      sides = {}
      side_letters = ["A", "B", "C", "D", "E", "F"]
      side_idx = 0
      for disc_num in sorted(discs.keys()):
          disc_tracks = discs[disc_num]
          n = len(disc_tracks)
          half = (n + 1) // 2  # Ceiling half
          sides[f"Side {side_letters[side_idx]}"] = disc_tracks[:half]
          side_idx += 1
          sides[f"Side {side_letters[side_idx]}"] = disc_tracks[half:]
          side_idx += 1
      return sides
  ```
* **UI & Viewport Optimizations (Right-Side Anchor Nav & 13" Laptop Fit):**
  - **Floating Anchor Pill:** Right-side vertical panel with tooltips (`📖 Narrative`, `⭐ Reviews`, `🎵 Tracklisting`, `🎷 Vibe & Mood`, `📓 Personal`).
  - **Gutter Clearance (`pr-24`):** Ensures scrollable content never overlaps the floating anchor panel.
  - **Responsive Viewport Height (`max-h-[85vh]`):** Optimized to fit gracefully on 13" laptop screens without vertical overflow.
* **Inline Needle-Drop Auditioning:**
  - Clicking any track name calls `playTrackSnippet(track_id, track_name, artist_name)`.
  - Uses Spotify `preview_url` if present, falling back to `/beta/api/preview?artist={artist}&track={track}` (iTunes Search API).

---

### `APP-02`: Cross-Platform Apple Music Library Onboarding (`APP-02a`, `APP-02b`) [🔄 **In Progress** — PR #11 on `feat/app-02b-musickit-frontend`]
* **Technical Objective:** Support Apple Music subscribers via Apple MusicKit JS v3 and automated backend ingestion, expanding collector community beyond Spotify's 25-user sandbox limit. `APP-02a` (backend pipeline & ingestion) is completed (`v2.8.5`). `APP-02b` (frontend client, mock collection, route isolation) is fully implemented with 97/97 unit tests passing on branch `feat/app-02b-musickit-frontend` (PR #11). Live Apple Developer Program enrollment (£79) is currently pending.
* **Architecture & Authentication:**
  1. **Developer Key & Token Generation (`APP-02a`):**
     - Apple Developer Account MusicKit private key (`.p8`), Team ID, Key ID.
     - Server generates developer bearer JWT (`exp`: 180 days) via ES256 / ECDSA P-256 in `src/pipeline_v2/apple_music.py`.
  2. **Client-Side Authorization & UI (`APP-02b`):**
     - Initialize `MusicKit.configure({ developerToken, app: { name: 'SpinSleeve', build: '2.8.6' } })`.
     - Route-scoped `/beta` isolation preserving Spotify-only default root.
     - Header connection dropdown trigger opening Onboarding & Authorization modal with Live and Sandbox/Mock Test Collection toggles.
     - User authorizes via Apple Music modal (`musicKit.authorize()`), returning `userToken`.
  3. **Data Ingestion, Bridging & Caching (`APP-02a` & `APP-02b`):**
     - Fetch user's saved catalog via `https://api.music.apple.com/v1/me/library/albums`.
     - Ingest albums and scrobbles into BigQuery `spotify_v2.user_saved_albums` tagged with `platform='apple_music'` and bridged into `album_provider_ids`.
     - Sync progress toasts, platform vinyl badges ( Apple Music), and explicit Cloud Datastore cache invalidation (`UserCatalogCache`, `UserAnalyticsCache`, `PalCompatibilityCache`).

---

### `APP-03`: In-App User Feedback & Liner Notes Wishlist Collector
* **Technical Objective:** Provide a seamless, in-app feedback channel for collectors to report missing liner notes, incorrect artwork, or feature ideas.
* **Data Model & Schema:**
  - **Datastore Kind:** `Feedback`
  - **Properties:**
    - `user_id` (STRING)
    - `user_display_name` (STRING)
    - `album_id` (STRING, optional)
    - `category` (STRING: `liner_notes`, `bug`, `feature`, `general`)
    - `message` (TEXT)
    - `created_at` (TIMESTAMP)
    - `resolved` (BOOLEAN, default: False)
* **UI Integration:** Discreet "Suggest Correction" link inside the 12" gatefold back sleeve footer, opening a compact modal.

---

### `APP-04`: Music Legend Illustrated Avatar Persona Engine
* **Technical Objective:** Assign stylized, retro-illustrated music legend avatars (Miles Davis, Kate Bush, David Bowie, Nina Simone) to users who lack Spotify profile photos.
* **Implementation:**
  - Vector SVG avatars housed in `src/report_v2/static/avatars/`.
  - Deterministic fallback algorithm: Hash `user_id` modulo avatar pool size to assign a signature legend avatar automatically.
  - User selection preserved in Datastore `User.custom_avatar_slug`.

---

### `APP-07`: "Played But Not Owned" Discovery Crate
* **Technical Objective:** Surface albums the user streams heavily on Spotify but has not saved to their vinyl collection library.
* **Analytical SQL Query:**
  ```sql
  WITH played_albums AS (
    SELECT 
      album_id,
      album_name,
      artist_name,
      COUNT(*) as total_plays,
      MAX(played_at) as last_played
    FROM `spotify_v2.playback_history`
    WHERE user_id = @user_id AND album_id IS NOT NULL AND album_id != ""
    GROUP BY album_id, album_name, artist_name
    HAVING total_plays >= 5
  )
  SELECT p.*
  FROM played_albums p
  LEFT JOIN `spotify_v2.user_saved_albums` s
    ON s.user_id = @user_id AND p.album_id = s.album_id
  WHERE s.album_id IS NULL
  ORDER BY p.total_plays DESC
  LIMIT 50;
  ```
* **UI Action:** "Save to Shelf" button issuing `PUT https://api.spotify.com/v1/me/albums?ids={album_id}` via user's refresh token.

---

### `APP-08`: Full-Length Virtual Turntable Player (Spotify Web Playback SDK)
* **Technical Objective:** Immersive in-browser full-length record player where the vinyl disc physically slides out of the 12" gatefold sleeve and drops onto a rotating 33⅓ platter.
* **Architecture:**
  1. **SDK Initialization:**
     - Inject `https://sdk.scdn.co/spotify-player.js`.
     - Initialize `Spotify.Player({ name: 'SpinSleeve Turntable', getOAuthToken: cb => ... })`.
  2. **Turntable Canvas & Web Audio Animation:**
     - CSS Keyframes rotating vinyl platter at 33.33 RPM (`animation: spin 1.8s linear infinite`).
     - Needle arm SVG rotates inward dynamically according to track progress:
       $$\theta(t) = \theta_{\text{start}} + \left(\frac{t}{t_{\text{total}}}\right) \cdot (\theta_{\text{end}} - \theta_{\text{start}})$$
  3. **Playback Control:**
     - Clicking any gatefold track transfers playback to the Web SDK device ID via `PUT https://api.spotify.com/v1/me/player/play`.

---

### `APP-11`: Collector’s Inscriptions: Personal Album Ratings & Archival Notes
* **Technical Objective:** Implement a dual-storage rating and qualitative annotation engine providing sub-15ms client writes/reads via Cloud Datastore while asynchronously syncing records to BigQuery for future deep listening analytics, correlation analysis, and friend compatibility modeling.
* **Architecture & Storage Hierarchy:**
  ```text
  ┌────────────────────────────────────────────────────────┐
  │ CLIENT BROWSER (Gatefold Modal / Library / SpinPals)   │
  └───────────────────────────┬────────────────────────────┘
                              │ POST /api/album/<id>/review (<15ms)
                              ▼
  ┌────────────────────────────────────────────────────────┐
  │ FLASK RUNTIME (`src/report_v2/app.py`)                 │
  └───────────────────────────┬────────────────────────────┘
                              │
                              ▼
  ┌────────────────────────────────────────────────────────┐
  │ TIER 1: CLOUD DATASTORE (OLTP Vault)                   │
  │ • Kind: AlbumReview                                    │
  │ • Key:  {user_id}::{album_id}                          │
  └───────────────────────────┬────────────────────────────┘
                              │
                              ▼ (Every 2h via Cloud Run Job: spotify-v2-pipeline-job)
  ┌────────────────────────────────────────────────────────┐
  │ TIER 2: BIGQUERY DATASET `spotify_v2`                  │
  │ • Table: `user_album_reviews`                          │
  │   (Partitioned by DATE(created_at), Clustered by user) │
  │ • View/Materialization: Merged into                    │
  │   `user_albums_features_table`                         │
  └────────────────────────────────────────────────────────┘
  ```
* **Data Models & Schemas:**
  1. **Cloud Datastore Kind `AlbumReview`:**
     - **Key:** String `{user_id}::{album_id}` (e.g., `sergebou::1PjhWoE62908FlVv7L42Pt`)
     - **Properties:**
       - `user_id` (STRING, indexed)
       - `album_id` (STRING, indexed)
       - `album_name` (STRING)
       - `artist_name` (STRING)
       - `rating` (FLOAT, range: `1.0` to `5.0`, step `0.5`, nullable)
       - `notes` (STRING, max 1,000 characters, markdown sanitized)
       - `is_private` (BOOLEAN, default: `False`)
       - `created_at` (TIMESTAMP)
       - `updated_at` (TIMESTAMP)
  2. **BigQuery Table DDL (`spotify_v2.user_album_reviews`):**
     ```sql
     CREATE TABLE IF NOT EXISTS `secret-compass-181513.spotify_v2.user_album_reviews` (
       user_id STRING NOT NULL,
       album_id STRING NOT NULL,
       album_name STRING,
       artist_name STRING,
       rating FLOAT64,
       notes STRING,
       is_private BOOL,
       created_at TIMESTAMP,
       updated_at TIMESTAMP
     )
     PARTITION BY DATE(created_at)
     CLUSTER BY user_id, album_id;
     ```
* **Pipeline Synchronization (`src/pipeline_v2/sync.py`):**
  - **Function `sync_user_reviews_to_bigquery(ds_client, bq_client)`:**
    - Queries Datastore for `AlbumReview` entities modified since the last pipeline run (or full active scan).
    - Executes a batch `MERGE` statement into `spotify_v2.user_album_reviews`:
      ```sql
      MERGE `spotify_v2.user_album_reviews` T
      USING staging_reviews S
      ON T.user_id = S.user_id AND T.album_id = S.album_id
      WHEN MATCHED THEN
        UPDATE SET rating = S.rating, notes = S.notes, is_private = S.is_private, updated_at = S.updated_at
      WHEN NOT MATCHED THEN
        INSERT ROW;
      ```
  - **Materialization Integration:** Update `rematerialize_user_albums_features(bq_client)` to left-join `user_album_reviews` so that `user_rating`, `user_notes`, and `has_user_review` are pre-compiled into `user_albums_features_table`.
* **REST API Endpoints:**
  1. **`POST /beta/api/album/<album_id>/review`** (and `/api/album/<album_id>/review`):
     - **Auth:** Requires active `__session` (`user_id`).
     - **Payload:** `{"rating": 4.5, "notes": "Deep autumn spin.", "is_private": false}`
     - **Validation:** Rating in `[None, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0]`, notes length $\le 1000$ chars, HTML sanitized.
     - **Response:** `200 OK` with updated entity payload.
  2. **`GET /beta/api/album/<album_id>/review?pal_id=<optional>`**:
     - Returns `{ "my_review": {...}, "pal_review": {...} }`.
     - Privacy Gate: If `pal_id` is supplied, `pal_review` is only returned if the target user has `pals_opt_in == True` and the review has `is_private == False`.
  3. **`DELETE /beta/api/album/<album_id>/review`**:
     - Deletes the `AlbumReview` entity in Datastore.
* **Sparse UX & Non-Biased Frontend Logic:**
  - **No Empty Star Clutter:** If `!album.user_rating && !album.user_notes`, no rating elements or empty placeholders are rendered on sleeve cards. Default sleeve badge remains normalized plays (`🔥 X Plays`).
  - **Earned Gold Seal:** If `album.user_rating` exists, render a compact gold badge: `★ ${album.user_rating.toFixed(1)}${album.user_notes ? ' 📝' : ''}`.
  - **Gatefold Inscription Card:** Placed in the back sleeve of `openGatefold(album)`. Displays rating stars and collapsible note area with smooth AJAX save (`💾 Inscribe Sleeve`).
  - **SpinPals Social Reflections:** If viewing a pal's record in `/pals/<pal_id>`, displays pal's star rating and their personal note in an archival quote block.

---

### `APP-14`: Headless API & Firestore/Datastore Catalog Rearchitecture (Phase 1)
* **Technical Objective:** Decouple Flask monolithic templates (`src/report_v2/app.py`) into a clean, token-authenticated REST/JSON API layer (`/api/v1/library`, `/api/v1/recommend`, `/api/v1/analytics`, `/api/v1/pals`). Configure Firebase Hosting reverse proxy (`firebase.json` rewrites) to proxy `/api/**` to Cloud Run while serving frontend static files from CDN. Migrate user catalog and document caching to Cloud Firestore / Datastore for sub-20ms reads.
* **API Endpoints & Contracts:**
  - `GET /api/v1/library`: Returns user saved albums, normalized play counts, release years, cover art URLs, and review metadata as compressed JSON.
  - `GET /api/v1/recommend`: Crate Digger recommendations filtered by vibe, era, and 30D/All-Time horizon.
  - `GET /api/v1/analytics`: Listening telemetry, heatmap matrices, and taste velocity metrics.
  - `GET /api/v1/pals`: Listening Lounge member directory and acoustic compatibility scores.
* **Firebase Hosting Reverse Proxy Configuration (`firebase.json`):**
  ```json
  {
    "hosting": {
      "public": "public",
      "rewrites": [
        {
          "source": "/api/**",
          "run": {
            "serviceId": "spotify-dashboard-beta",
            "region": "europe-west2",
            "pinTag": true
          }
        },
        {
          "source": "**",
          "destination": "/index.html"
        }
      ]
    }
  }
  ```

---

### `APP-15`: Native iOS SwiftUI Companion App & Mobile Crate Browsing (Phase 2)
* **Technical Objective:** Build a native iOS companion app in Swift and SwiftUI, supporting Spotify OAuth PKCE authentication (`ASWebAuthenticationSession`), virtual 33⅓ RPM vinyl crate browsing, 30-second audio previews (`AVPlayer`), 12" gatefold detail sheets, and "Played But Not Owned" unowned crate view.
* **Architecture & Tech Stack:**
  - **Framework:** Swift, SwiftUI, Combine, URLSession async/await, KeychainServices.
  - **Authentication:** Spotify OAuth 2.0 PKCE via `ASWebAuthenticationSession` opening securely in iOS web view and persisting tokens in iOS Keychain.
  - **UI Views:**
    - **Library Explorer:** Lazy-loaded grid (`LazyVGrid`) of album artwork tiles with local image caching (Kingfisher / Nuke).
    - **Gatefold Sheet:** Slide-up sheet presentation displaying Wikipedia summaries, ratings, and tracklists.
    - **Audio Previews:** `AVPlayer` background snippet streaming on tap.
* **Effort & Cost Estimates Summary:**
  - **Phase 1 (Headless API & Firestore):** 12–16 hours engineering • Negligible cloud cost ($0–$5/mo).
  - **Phase 2 (SwiftUI iOS App):** 20–30 hours engineering • Free (Local development / TestFlight).
  - **Total:** 32–46 hours engineering • <$5/month cloud infrastructure cost.

---

### `APP-16`: Two-Tier Album Enrichment & Metadata Architecture & Semantic Classification
* **Scope Boundary (`APP-01` Excluded):**
  - `APP-01` (12" Gatefold Tracklisting & Side A / Side B Breakdown using on-demand `sp.album_tracks(album_id)` + Datastore `AlbumTracksCache` with 30-day TTL, no BigQuery track storage) remains a separate track/build and is NOT bundled into this enrichment/metadata build.
  - This build covers the two-tier raw-to-golden metadata model, `enrich.py` multi-source candidate scoring/resolution, and `APP-16` semantic classification (`macro_genre`, `derived_moods`, `descriptive_tags`, `enrichment_quality_score`).
* **Technical Objective:** Establish a robust two-tier raw-to-golden album metadata architecture in BigQuery (`secret-compass-181513.spotify_v2`, US) combining multi-source ingestion (MusicBrainz, Wikipedia, Discogs) with APP-16 semantic classification (`macro_genre`, `derived_moods`, `descriptive_tags`, `enrichment_quality_score`) to power zero-latency Crate Digger recommendations and gatefold discovery.
* **BigQuery Schema & Two-Tier Architecture:**
  1. **Streaming Provider Bridge (`album_provider_ids`):**
     - Maps external streaming IDs (`provider`, `external_album_id`) to `canonical_album_key` (`raw_album_name`, `raw_artist_name`, `updated_at`).
     - Clustered by `(canonical_album_key, provider)` to support Spotify and Apple Music (`APP-02`).
  2. **Tier 1 — Append-Only Raw Source Tables:**
     - Separate tables: `enrichment_raw_musicbrainz`, `enrichment_raw_wikipedia`, and `enrichment_raw_discogs`.
     - Partitioned by `DATE(fetched_at)` and clustered by `canonical_album_key`.
     - Columns: `canonical_album_key`, `fetched_at TIMESTAMP NOT NULL`, `extractor_version`, `confidence_score`, `raw_payload`, and source-specific IDs/URLs.
  3. **Tier 2 — Golden Serving Table (`album_enriched_metadata`):**
     - Clustered by `canonical_album_key`.
     - Retains backward-compatible gatefold/review/Discogs columns while adding `canonical_album_key`, `macro_genre`, `derived_moods`, `descriptive_tags`, `enrichment_quality_score`, source provenance, and timestamps.
* **Pipeline Materialization & Seeding Strategy (`src/pipeline_v2/enrich.py`):**
  - Seed initial raw source rows directly from existing `album_enriched_metadata` records rather than re-scraping unnecessarily.
  - Synthesize golden rows via multi-source candidate scoring / `QUALIFY ROW_NUMBER() OVER(PARTITION BY canonical_album_key ORDER BY enrichment_quality_score DESC)` + APP-16 classification without hitting raw tables on hot user read paths.
  - Join `user_albums_features_table` to golden `album_enriched_metadata` on `canonical_album_key` (with `album_id` fallback).
* **Operational Invariants & Guardrails:**
  - **Cache Invalidation:** Updates to metadata or sync completion invalidate affected Datastore cache keys (`UserCatalogCache`, `PalCompatibilityCache`, `UserAnalyticsCache`).
  - **Cost & Partition Guardrails:** All queries and DML operations enforce `maximum_bytes_billed` limits and batch by year/partition to prevent `400 Too many partitions` errors.
  - **Data Cleanliness:** All string and numerical values pass through sanitization helpers (`safe_str()`, `safe_int()`, `safe_float()`) to eliminate raw `NaN` or `NaT` values.
  - **Strict Architecture:** Route handlers in `src/report_v2/routes/` handle HTTP I/O only; all data access and business logic live in `src/report_v2/services/`. Explicit human sign-off is required before any BigQuery DDL/DML or live deployment.

---

### `APP-17`: Unified Crate Workspace Architecture
* **Technical Objective:** Unify library browsing, unowned scrobble discovery, and Crate Digger curation into a single client-rendered crate workspace backed by optimized data endpoints and zero-latency caching.
* **Routing & Backwards Compatibility:**
  - Route handlers in `src/report_v2/routes/crate.py` maintain full URL backward compatibility, accepting legacy query parameters (`/recommend`, `/beta/recommend`, `/?tab=unowned`, `/?tab=saved`, `/?view=dig`) and normalizing them into unified workspace view state (`scope=saved|unowned`, `mode=grid|digger`).
* **Data Flow & Caching Architecture:**
  - **Saved Library Scope:** Client-side instant filtering/sorting (<10ms) on cached catalog payloads (`UserCatalogCache` + `sessionStorage`).
  - **Streamed / Unowned Scope:** Async fetch from `/api/unowned-albums` (or unified JSON endpoint) querying BigQuery `playback_history` filtered by `user_id` and excluding `user_saved_albums`.
  - **Crate Digger Mode:** Ranking and spotlight selection (Prime Selection, Vibe Match, Hidden Gem) computed via `src/report_v2/services/catalog.py` using APP-16 semantic tags and time horizons.
* **Invariants & Security:**
  - **Thin Route Handlers:** `src/report_v2/routes/crate.py` handles HTTP request parsing, session checks, and template/JSON rendering only; all data access and ranking logic reside in `src/report_v2/services/catalog.py`.
  - **Data Sanitization:** All BigQuery/Pandas outputs pass through `safe_str()`, `safe_int()`, and `safe_float()` to guarantee zero raw `NaN` or `NaT` values in JSON payloads.
  - **Cache Invalidation:** Saving an unowned album triggers explicit invalidation of affected Datastore cache keys (`UserCatalogCache`, `UserAnalyticsCache`).

---

### `APP-20`: Deep Gatefold — Album Narrative & Critical Reception Enrichment
* **Status:** In progress (PR #17): Phases 1, 2 and 4 built; Tier B long-tail retrieval deferred; production rollout pending sign-off. Full design lives in [`APP_20_NARRATIVE_ENRICHMENT_SPEC.md`](APP_20_NARRATIVE_ENRICHMENT_SPEC.md).
* **Technical Objective:** Extend the `APP-16` two-tier enrichment architecture so the gatefold's "Album Narrative & Critical Reception" section gains depth and long-tail artist coverage: structured `background` / `sound_and_style` / `critical_reception` / `legacy` sections with per-publication quotes, scores, and source attribution.
* **Source Strategy (ToS-compliant):**
  - **Tier A (free APIs):** Wikipedia *full-article* section extraction (upgrade from REST intro summary), Wikidata review scores + external IDs, Last.fm (`album.getInfo`), TheAudioDB editorial descriptions, CritiqueBrainz CC-licensed reviews keyed by existing MusicBrainz release-group IDs.
  - **Tier B (long tail):** Budgeted LLM-oriented web-search retrieval (Exa/Tavily/Brave, ≤3 pages/album, one-time cached in BigQuery) only for albums with no review prose after Tier A, ordered by listener weight.
  - **Tier C (prohibited):** No scraping of Metacritic, RateYourMusic, Album of the Year, or AllMusic (ToS prohibit; Cloudflare-protected). TiVo/Xperi editorial licensing deferred.
* **Architecture Additions:**
  - New append-only raw tables (`enrichment_raw_wikidata`, `enrichment_raw_lastfm`, `enrichment_raw_theaudiodb`, `enrichment_raw_critiquebrainz`, `enrichment_raw_web_reviews`) in the `APP-16` raw shape (plus `match_status`/`match_score` per §4.1); `enrichment_raw_wikipedia` gains additive full-section columns.
* **Album ↔ Source Matching (§4.1):** ID-first join ladder (provider IDs → `canonical_album_key`; MBID → CritiqueBrainz/Last.fm/TheAudioDB; Wikipedia → Wikidata), scored artist+title search fallback via shared `src/pipeline_v2/matching.py` (replaces `results[0]` first-hit resolution), reject-on-ambiguity (missing narrative beats wrong narrative), consensus boost on independent ID agreement, and versioned re-matching over cached payloads.
  - New golden serving table `album_narrative` (clustered by `canonical_album_key`) written by a batch-only LLM synthesis job (`src/pipeline_v2/narrative.py`) with strict JSON contract, source-URL validation of every review entry, ≤25-word quote cap for non-CC sources, and `narrative_quality_score`.
  - No LLM calls or external fetches on user read paths; per-source rate limiting/backoff; daily budgets via flags; feature-suffixed tables until sign-off.
* **Gatefold Page Migration (§3.2, user-approved):** the gatefold modal is **replaced** by a full-page album route `GET /album/<album_id>` (+ `/beta` alias) — new `routes/album.py` / `services/album.py` / `templates/album.html`, shared Jinja partials deduplicating the three crate templates. **Navigation model: soft navigation over the server-rendered page** — crate→gatefold clicks fetch-swap the gatefold fragment + `history.pushState` (crate page never unloads: zero `activeAudio` interruption, lossless filters/sort/dig-results/scroll state on back via `popstate` + in-app `← Back to Crate`), while deep links/refresh render the complete page. Sticky section index, `?gatefold_page=1` opt-in → cutover → modal-deletion rollout phase.

---

## 5. Category: Tactical Polish & UX Streamlining (`POLISH`)

### `POLISH-02`: Library Explorer 30-Day Sort Initialization Fix
* **Technical Problem:** In `BETA_EXPLORER_HTML`, the dropdown shows `🔥 Heavy Rotation (Last 30 Days)` selected by default, but `DOMContentLoaded` runs `renderGrid()` instead of `onFilterChange()`. Because BigQuery returns albums ordered by all-time plays, the initial view is sorted by all-time favorites.
* **Implementation Fix:**
  ```javascript
  document.addEventListener("DOMContentLoaded", () => {
      onFilterChange(); // Evaluates sortSelect and applies plays_30d_desc immediately
  });
  ```
* **Tiebreaker Determinism:** Enforce primary sort on `album_normalized_plays_30d DESC`, secondary on `album_track_plays_30d DESC`, and tertiary on `album_track_plays DESC`.

---

### `POLISH-03`: Normalized Decimal Play Count & Contextual Badges
* **Technical Problem:** Albums with <1 full spin or zero plays show a bare `🔥 0 Plays` badge.
* **Implementation Fix:**
  - Update `compute_normalized_album_plays(track_plays, tracks_total)`:
    - If `track_plays == 0`: return badge `Newly Added` or `Unplayed` (gray badge).
    - If `0 < track_plays < tracks_total`: return decimal spins, e.g. `🔥 0.4 Plays` (amber badge).
    - If `track_plays >= tracks_total`: return integer full spins with fractional precision on hover.

---

### `POLISH-06`: Admin Portal Table Formatting & Column Alignment
* **Technical Objective:** Eliminate text wrapping, misaligned buttons, and inconsistent padding in `/admin`.
* **CSS & Layout Adjustments:**
  - Apply fixed column widths: `w-1/4` (Collector), `w-1/4` (Email), `w-1/6` (Approval Status), `w-1/6` (SpinPals Flag), `w-1/6` (Actions).
  - Add `whitespace-nowrap` to action buttons and truncate user email with native hover tooltip.

---

## 6. Category: Brand Identity, Public Landing & Monetization (`BRAND`)

### `BRAND-01`: Public Landing Page & Feature Showcase Architecture
* **Technical Objective:** Build an editorial, high-converting public landing page at unauthenticated root `/` and `/login` that showcases the physical vinyl ritual while fulfilling corporate firewall and enterprise security crawler classification criteria to prevent workplace domain blocking.
* **Component Architecture & Routing:**
  - **Route Handling:** Unauthenticated requests to `/` or `/login` render `PUBLIC_LANDING_HTML` instead of an abrupt Spotify OAuth redirect. Authenticated sessions continue directly to `/` (Library Explorer).
  - **Interactive Gatefold Showcase:** In-browser mini-gatefold component with CSS 3D transforms, demonstrating sleeve opening, archival liner notes, and 30-second needle-drop preview snippets.
  - **Feature Grid:** Editorial interactive panels for Library Crate, Crate Digger, Listening Telemetry, and SpinPals.
* **Corporate Firewall & Web Crawler Compliance:**
  - **Structured Metadata & Schema.org:**
    ```html
    <meta name="description" content="SpinSleeve - Virtual 12-inch vinyl crate, archival gatefold liner notes, and listening telemetry platform.">
    <meta property="og:title" content="SpinSleeve: The Virtual Vinyl Crate & Liner Notes Archive">
    <meta property="og:type" content="website">
    <meta property="og:url" content="https://spinsleeve.cc">
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "SoftwareApplication",
      "name": "SpinSleeve",
      "applicationCategory": "MultimediaApplication",
      "operatingSystem": "Web",
      "author": { "@type": "Person", "name": "Serge Bouschet" }
    }
    </script>
    ```
  - **Compliance Endpoints:**
    - `/privacy`: Static route rendering zero-tracking privacy disclosure (read-only Spotify API scopes, encrypted Datastore token isolation, no tracking/advertising cookies, strictly functional `__session` cookie).
    - `/terms`: Standard terms of service and acceptable use declaration.
    - `/about`: Platform mission, developer contact (`contact@spinsleeve.cc`), and technical stack summary.
  - **Security Vendor Recategorization Runbook:**
    - Submit domain review to Palo Alto Networks (PAN-DB), Fortinet FortiGuard, Zscaler SiteReview, and Cisco Talos.
    - Target Category: *"Information Technology / Software & Web Applications"* (reclassifying away from *"Personal Sites"*, *"Streaming Media"*, or *"Uncategorized"*).
  - **Dual Domain Aliasing:** Configure Firebase Hosting `firebase.json` rewrites to support secondary commercial TLD aliases (e.g., `spinsleeve.com` or `spinsleeve.app`) alongside `spinsleeve.cc` to bypass corporate country-code TLD heuristics.

---

### `BRAND-02`: Buy Me a Coffee Supporter Integration
* **Technical Objective:** Community support widget to offset Google Cloud BigQuery and Cloud Run hosting costs.
* **Integration Points:**
  - Floating footer widget: `https://cdnjs.buymeacoffee.com/1.0.0/widget.prod.min.js`.
  - Subtle graphic badge embedded in the 12" gatefold archival liner notes reader footer.

---

### `BRAND-04`: Software License & IP Protection Architecture (AGPLv3 vs. PolyForm)
* **Technical Objective:** Conduct an intellectual property audit and migrate the project from permissive MIT to a license that eliminates the "Hosted Web Service / SaaS Loophole" and protects the author's work from unauthorized commercial cloning.
* **Licensing Model Comparison:**
  1. **Option A: AGPLv3 (GNU Affero General Public License v3.0):**
     - **Mechanism:** Section 13 triggers copyleft obligations when software is operated over a computer network. Anyone hosting SpinSleeve as a web service MUST make the complete corresponding source code available to all network users under AGPLv3.
     - **Strengths:** Fully Open Source Initiative (OSI) approved; prevents proprietary hosted forks; guarantees reciprocal community improvements.
  2. **Option B: PolyForm Noncommercial 1.0.0:**
     - **Mechanism:** Source-available license granting unrestricted rights for personal, educational, and testing use, but explicitly prohibiting any commercial use without an express commercial license from Serge.
     - **Strengths:** 100% legal bar against third parties hosting SpinSleeve for commercial gain, subscriptions, or advertising.
* **Transitive Dependency Audit:**
  - All existing dependencies (`Flask` [BSD-3], `spotipy` [MIT], `google-cloud-bigquery` [Apache-2.0], `google-cloud-datastore` [Apache-2.0], `gunicorn` [MIT], `pandas` [BSD-3]) use permissive open-source licenses compatible with both AGPLv3 and PolyForm Noncommercial downstream distribution.
* **Migration Deliverables:**
  - Update root `LICENSE` file with updated copyright (`Copyright (c) 2017–2026 Serge Bouschet`) and chosen license grant.
  - Add standardized SPDX headers to source files (`SPDX-License-Identifier: AGPL-3.0-or-later` or `PolyForm-Noncommercial-1.0.0`).
  - Introduce `CONTRIBUTING.md` outlining IP ownership, contributor licensing, and Developer Certificate of Origin (DCO).

---

## 6.5. Category: Technical Debt (`DEBT`)

### `DEBT-01`: Route Blueprint Data Access Decoupling
* **Technical Objective:** Decouple legacy Flask route handlers (`src/report_v2/routes/*.py`) from direct `google.cloud` BigQuery and Cloud Datastore client calls, migrating all data access and business logic into `src/report_v2/services/*.py` in strict compliance with `GEMINI.md` Invariant #1.
* **Technical Details & Violations (1.):**
  - **`src/report_v2/routes/crate.py` (`api_save_album`):** Directly instantiates `bigquery.Client()`, executes `client.insert_rows_json()` for saved albums, and deletes Datastore cache entities.
  - **`src/report_v2/routes/auth.py` (`oauth_callback`):** Directly queries, instantiates, and saves Datastore user entities (`ds_client.get()`, `datastore.Entity()`, `ds_client.put()`).
  - **`src/report_v2/routes/admin.py` & `src/report_v2/routes/pals.py`:** Directly perform Datastore queries and entity updates inside admin and social route handlers.
* **Risk Assessment (2.):**
  - **Architectural Coupling & Testability:** Route handlers become tightly coupled to database client libraries, complicating unit testing without live GCP connections.
  - **Maintainability & Separation of Concerns:** Mixing I/O transport and rendering with database write logic increases code complexity and violates non-negotiable architectural invariants.
  - **Severity & Mitigation:** Medium severity. Functional correctness is unaffected, but architectural debt must be refactored into dedicated service modules prior to major scaling milestones.

---

## 7. Category: Technical Documentation (`DOCS`)

### `DOCS-01`: Comprehensive Architecture Blueprint (Mermaid Topology)
* **Technical Objective:** Production-grade `README.md` overhaul containing comprehensive architecture diagrams, disaster recovery steps, and module topologies.
* **Mermaid System Diagram:**
  ```mermaid
  graph TD
      A[Client Browser] -->|SSL HTTPS| B[Firebase Hosting Proxy]
      B -->|Forward __session| C[Cloud Run: spotify-dashboard-beta]
      C -->|Read / Write Users| D[Cloud Datastore: User Vault]
      C -->|Sub-50ms Document Cache| E[Cloud Datastore: UserCatalogCache]
      C -->|Clustered Analytics| F[(BigQuery: user_albums_features_table)]
      G[Cloud Scheduler] -->|Every 2h| H[Cloud Run Job: spotify-v2-pipeline-job]
      H -->|Ingest Scrobbles| I[(BigQuery: playback_history)]
      H -->|Ingest Library| J[(BigQuery: user_saved_albums)]
      H -->|Re-materialize| F
      K[Cloud Scheduler] -->|Daily 04:00 UTC| L[Cloud Run Job: spotify-v2-enrichment-job]
      L -->|Scrape Discogs / Wiki| M[(BigQuery: album_enriched_metadata)]
  ```

---

## 8. Category: Machine Learning & Classification (`ML`)

### `APP-18`: Zero-Shot Semantic Text Classification Architecture
* **Technical Objective:** Replace brittle, hand-tuned regex rules (`MACRO_GENRE_RULES`) with zero-shot semantic text classification using lightweight sentence embeddings (`sentence-transformers/all-MiniLM-L6-v2`) against canonical macro-genre anchor descriptions.
* **Architecture & Flow:**
  1. **Canonical Macro-Genre Anchors:** Define rich semantic descriptions for each macro-genre (Electronic, Rock, Pop, Hip-Hop, Jazz, Classical, Folk/Country, R&B/Soul, Ambient, Punk/Alternative, etc.).
  2. **Embedding & Similarity:** Serialize album corpus (Spotify genres + Discogs styles + MusicBrainz tags) into embedding vectors and compute cosine similarity against macro-genre anchor vectors.
  3. **Backward Compatibility:** Maintain API contract `classify_macro_genre(genres_str, styles_str, mb_tags)` so BigQuery DML and Flask routes require zero structural alterations.

---

### `APP-19`: Natural Language "Vibe Digger" & Semantic Crate Discovery Architecture

* **Technical Objective:**
  Build a natural language semantic retrieval and ranking engine that enables users to discover and filter albums by free-form descriptions of mood, weather, setting, era, instrument combinations, or abstract feelings (*e.g., "rainy day jazz piano with trumpet"*, *"90s slowcore with whispery vocals and sad guitars"*, *"upbeat japanese city pop for a summer drive"*). Solves discovery when users do not know exact artist or album names.

* **Empirical Benchmarks & Model Evaluation (`scripts/eval_vibe_search.py`):**
  A live benchmarking prototype was authored and evaluated against 2,115 enriched albums in the SpinSleeve catalog:
  
  | Evaluation Query | Model 1: Pure Vectors (`MiniLM`) | Model 2: Hybrid Vibe Ranker | Model 3: Lexical Baseline (No Vectors) |
  | :--- | :--- | :--- | :--- |
  | **"rainy day jazz piano with trumpet"** | #1 Ibrahim Maalouf - *Trumpets of Michel-Ange*<br>#2 Robohands - *Violet*<br>#3 Ben Webster - *Portrait* | #1 Robohands - *Violet* (+Genre, +Inst)<br>#2 Chet Baker - *In New York* (+Genre, +Inst)<br>#3 Ibrahim Maalouf (+Genre) | #1 BADBADNOTGOOD - *IV* (Hip-Hop)<br>*(Fails: false matches on "day", "with")* |
  | **"90s slowcore with whispery vocals and sad guitars"** | #1 Michelle Gurevich (2016)<br>#2 Idaho - *This Way Out* (1994)<br>#3 Michelle Gurevich (2024) | #1 Idaho - *This Way Out* (1994, +Era [90s])<br>#2 Pulp - *Countdown* (1996, +Era [90s])<br>#3 Michelle Gurevich (2016) | #1 Idaho (Matches text)<br>#2 Radar Brothers (1999)<br>*(Misses implicit semantic mood)* |
  | **"upbeat japanese city pop for a summer drive"** | #1 Haruomi Hosono - *Hana ni Mizu*<br>#2 Haruomi Hosono - *Shoplifters*<br>#3 Haruomi Hosono - *Bara To Yaju* | #1 Haruomi Hosono (+Genre [Pop])<br>#2 Haruomi Hosono (+Genre [Pop])<br>#3 Haruomi Hosono (+Genre [Pop]) | #1 Haruomi Hosono - *Hosono House*<br>#2 Vampire Weekend (Rock)<br>*(Fails: false matches on "city", "pop")* |
  | **"dark hypnotic techno with modular synths"** | #1 Burnt Friedman - *Secret Rhythms 2*<br>#2 Burnt Friedman - *Secret Rhythms 4*<br>#3 Burnt Friedman - *Secret Rhythms* | #1 Burnt Friedman (+Inst [modular])<br>#2 Burnt Friedman (+Inst [modular])<br>#3 Burnt Friedman (+Inst [modular]) | #1 Pink Floyd - *Dark Side of Moon*<br>*(Fails: matches word "dark" only)* |

  **Benchmark Conclusion:**
  * **Lexical keyword search fails completely** on abstract discovery, matching unrelated albums due to stopword and incidental token collisions (*e.g., matching Pink Floyd for techno because of the word "dark"*).
  * **Pure semantic vectors (`all-MiniLM-L6-v2`)** accurately capture nuanced musical style, timbre, and mood across disparate artists.
  * **The Hybrid Ranker** produces the highest subjective quality by combining dense semantic embeddings with temporal decade detection and instrument roster verification.

* **Document Synthesis & Vectorization:**
  Each album is summarized into a dense semantic vibe document prior to encoding:
  ```python
  def build_vibe_document(album: Dict[str, Any]) -> str:
      parts = [f"{album['album_name']} by {album['artist_name']} ({album['release_year']})"]
      if album.get("macro_genre"): parts.append(f"Genre: {album['macro_genre']}")
      if album.get("artist_genres"): parts.append(f"Subgenres: {album['artist_genres']}")
      if album.get("styles"): parts.append(f"Styles: {album['styles']}")
      if album.get("derived_moods"): parts.append(f"Moods: {', '.join(album['derived_moods'])}")
      if album.get("descriptive_tags"): parts.append(f"Tags: {', '.join(album['descriptive_tags'])}")
      if album.get("personnel"): parts.append(f"Personnel: {album['personnel'][:250]}")
      if album.get("album_description"): parts.append(f"Overview: {album['album_description'][:500]}")
      return " | ".join(parts)
  ```

* **Zero-Database Vector Serving Architecture:**
  1. **Zero BigQuery Schema Alterations:** Embeddings do NOT require `ALTER TABLE album_enriched_metadata ADD COLUMN embedding ARRAY<FLOAT64>`. BigQuery remains a clean relational data warehouse.
  2. **Flat Binary Storage (`.npy`):** All 2,115 album vectors are saved into a compact **~3.2 MB** binary file (`embeddings_minilm.npy`).
  3. **In-Memory Boot & Search:**
     - The web server downloads the 3.2 MB matrix on startup (~50ms) into Python memory.
     - When a user issues a query, the query is embedded and evaluated against the user's filtered album slice via NumPy dot product:
       ```python
       scores = np.dot(user_album_embeddings, query_vector)
       ```
     - Vector search execution latency: **~2.5 milliseconds** for 2,000 albums on CPU.
     - Zero BigQuery query costs incurred per search.
     - **Boot warm-up hardening (`v2.9.2`):** the boot daemon warm-up (`app.py` → `warmup_vibe_engine()`) initializes the shared `SentenceTransformer` under double-checked locking, so the first post-deploy dig never pays a duplicate model load; warm-up outcomes log at `WARNING`/`INFO` with duration.

* **Cost Model Breakdown:**
  * **One-Time Catalog Vectorization:** **$0.00** (computed locally or within Cloud Run Enrichment Job using CPU).
  * **Monthly Runtime Query Costs:** **$0.00 / month** (runs in-memory on existing Cloud Run container instances).
  * **Infrastructure & Database Costs:** **$0.00 / month** (zero additional database services or vector database clusters required).

* **API Contract Specification (`/api/crate/vibe-search`):**
  * **Method:** `GET`
  * **Query Parameters:**
    * `q` *(string, required)*: Free-form vibe prompt (*e.g., "warm acoustic guitar on a sunny porch"*).
    * `limit` *(int, optional, default: 15)*: Maximum albums to return.
    * `scope` *(string, optional, default: "all")*: `"saved"`, `"unowned"`, or `"all"`.
    * `horizon` *(string, optional, default: "all_time")*: `"30d"` or `"all_time"`.
  * **Response Payload (JSON):**
    ```json
    {
      "query": "rainy day jazz piano with trumpet",
      "detected_intent": {
        "decade_range": null,
        "macro_genres": ["Jazz"],
        "instruments": ["piano", "trumpet"]
      },
      "results_count": 5,
      "results": [
        {
          "album_id": "4yP0hdKOJ6qH4ZORb85p5r",
          "album_name": "Violet",
          "artist_name": "Robohands",
          "release_year": "2022",
          "macro_genre": "Jazz",
          "image_url": "https://i.scdn.co/image/ab67616d0000b273...",
          "similarity_score": 0.801,
          "match_reasons": ["Cosine sim: 0.521", "+Genre [Jazz]", "+Inst [trumpet, piano]"],
          "derived_moods": ["Chill", "Nocturnal"],
          "enriched_styles": "Contemporary Jazz, Cool Jazz"
        }
      ]
    }
    ```

* **Frontend UI / UX Integration (`explorer.html`):**
  * Add a 2-way toggle beside the search bar in the Unified Crate Control Deck:
    `[ 🔍 Exact Search ]  [ 🔮 Vibe Digger ]`
  * In *Vibe Digger* mode:
    - Input placeholder dynamically updates: *"Describe the vibe (e.g., 'rainy day ambient with acoustic guitar')..."*
    - Real-time debounced search (400ms) calls `/api/crate/vibe-search`.
    - Renders matching vinyl stack with highlighted similarity chips (*e.g., "82% Vibe Match"*) and contextual tags.


