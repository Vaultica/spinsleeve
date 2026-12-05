# SpinSleeve V2: System Architecture, Existing Features & "As-Built" Ledger

This document serves as the definitive technical reference for SpinSleeve's **existing ("as-built") features, pipeline mechanics, and architectural rationales**, decoupled from future roadmaps and release specs.

---

## Table of Contents
1. [Core Architectural Invariants](#1-core-architectural-invariants)
2. [Module Topology & Blueprint Separation](#2-module-topology--blueprint-separation)
3. [Existing Features & User Workflows ("As-Built")](#3-existing-features--user-workflows-as-built)
   - [Library Explorer (`/crate`) & Normalized Play Counts](#library-explorer-crate--normalized-play-counts)
   - [Smart Crate Digger (`/recommend`) & Time Horizons](#smart-crate-digger-recommend--time-horizons)
   - [SpinPals Social CrateMates (`/pals`) & Acoustic Chemistry](#spinpals-social-cratemates-pals--acoustic-chemistry)
   - [12" Gatefold Archival Reader & Needle-Drop Preview](#12-gatefold-archival-reader--needle-drop-preview)
   - [Natural Language "Vibe Digger" & Semantic Crate Discovery Engine (`APP-19`)](#natural-language-vibe-digger--semantic-crate-discovery-engine-app-19---v290)
   - [Spotify Full Scrobble Historical Upload (`APP-13`)](#spotify-full-scrobble-historical-upload-app-13)
4. [Deep-Dive: Metadata Enrichment Pipeline (`src/pipeline_v2/enrich.py`)](#4-deep-dive-metadata-enrichment-pipeline-srcpipeline_v2enrichpy)
   - [Pipeline Execution Flow](#pipeline-execution-flow)
   - [Wikipedia & Discogs Scraping Mechanics](#wikipedia--discogs-scraping-mechanics)
   - [Root Causes of Sparse Data & Missing Gatefolds](#root-causes-of-sparse-data--missing-gatefolds)
5. [Architectural & Design Decision Rationale](#5-architectural--design-decision-rationale)
6. [Physical Data Models, Schemas & Constraints](#6-physical-data-models-schemas--constraints)
   - [BigQuery Multi-Tenant Dataset (`spotify_v2`)](#bigquery-multi-tenant-dataset-spotify_v2)
   - [Cloud Datastore Entities (NoSQL Cache & Auth Vault)](#cloud-datastore-entities-nosql-cache--auth-vault)

---

## 1. Core Architectural Invariants

1. **Strict Layer & Blueprint Separation:** Flask route blueprints (`src/report_v2/routes/*.py`) MUST only handle HTTP parsing, session checks, and rendering. All data access and business logic live in `src/report_v2/services/*.py`.
2. **Multi-Tenancy & Partition Guardrails:** Every query and DML operation on tenant tables (`playback_history`, `user_saved_albums`, `user_albums_features_table`) MUST filter and cluster by `user_id`.
3. **Composite Album Key Sibling Deduplication:** Album joins and queries MUST use composite key `(LOWER(TRIM(album_name)), LOWER(TRIM(artist_name)))` and `canonical_album_key` regex normalization to collapse variant releases (*Deluxe*, *Remastered*, *Anniversary*).
4. **Cache Invalidation Discipline:** State-mutating actions (sync completion, GDPR upload, settings toggles) MUST invalidate affected Datastore cache keys (`UserCatalogCache`, `PalCompatibilityCache`, `UserAnalyticsCache`).
5. **Zero `NaN` Serialization:** BigQuery/Pandas outputs MUST pass through sanitization helpers (`safe_str()`, `safe_int()`, `safe_float()`) prior to JSON serialization.

---

## 2. Module Topology & Blueprint Separation

```text
src/report_v2/
├── app.py                  # Flask entrypoint, middleware, error handlers, blueprint registration
├── app_config.py           # Global version constants, admin IDs, asset registry
├── routes/                 # Thin HTTP controllers (auth, crate, analytics, pals, admin)
├── services/               # Core data access, BQ queries, Datastore caching, recommendation engine
└── templates/              # Jinja2 HTML templates and modal components
```

---

## 3. Existing Features & User Workflows ("As-Built")

### Library Explorer (`/crate`) & Normalized Play Counts
* **Workflow:** Displays user's saved albums as a virtual vinyl crate with tactile card covers, eras, and play badges.
* **Normalized Play Calculation:** Computed as $\lfloor \text{track\_plays} / \text{tracks\_total} \rfloor$ with zero-track fallback (`APP-05`), displaying badges like `🔥 X Plays` and hover breakdowns estimating complete album spins.

### Smart Crate Digger (`/recommend`) & Time Horizons
* **Workflow:** Algorithmic discovery engine surfacing albums collectors played but do not own (*"You Should Save These"*), filterable by vibe (*Late Night/Chill, Energetic, Mellow, Vintage*), era, subgenre, and dynamic 2-way time horizon (`🔥 Heavy Rotation (Last 30 Days)` vs `🏛️ All-Time Collection`).

### SpinPals Social CrateMates (`/pals`) & Acoustic Chemistry
* **Workflow:** Community directory and taste compatibility gauge (50% artist overlap + 50% album overlap) assigning kinship badges (*Vinyl Soulmates, Acoustic Kin, Crate Companions*), Top 5 borrow recommendations, and virtual crate comparison (`🤝 Both Own`).

### 12" Gatefold Archival Reader & Needle-Drop Preview
* **Workflow:** Interactive modal opening album liner notes, Wikipedia prose summaries, Discogs personnel credits, critic scores (Pitchfork, Metacritic, AllMusic, Guardian), and 30-second needle-drop audio preview snippets with animated soundwaves and progress scrubbers.

### Spotify Full Scrobble Historical Upload (`APP-13`)
* **Workflow:** In-memory ZIP/JSON streaming history parser supporting Extended and Legacy GDPR formats (`StreamingHistory_music_*.json`), filtering podcasts and short scrobbles (<30s) with year-by-year BigQuery batching and duplicate prevention.

### Apple Music Backend Pipeline & JWT Ingestion (`APP-02a`)
* **Workflow:** Automated ES256 developer JWT token minting and caching via ECDSA P-256 and SHA-256 (`src/pipeline_v2/apple_music.py`), fetching user library albums from Apple Music API (`GET /v1/me/library/albums`) with cursor pagination and rate-limit handling, normalizing into `user_saved_albums`, bridging via `album_provider_ids` (`provider='apple_music'`), and invalidating Cloud Datastore caches.

### Apple MusicKit JS v3 Frontend Client & Onboarding UI (`APP-02b` - In Progress / PR #11)
* **Workflow:** Route-scoped `/beta` isolation (`src/report_v2/routes/apple_music.py`, `src/report_v2/templates/explorer.html`) preserving Spotify-only default root, MusicKit JS v3 script integration, header connection dropdown trigger, Onboarding & Authorization modal with Live and Sandbox/Mock Test Collection toggles (allowing instant offline testing and QA without live Apple Developer subscription), sync progress toasts, platform vinyl badges ( Apple Music), and library source filters. Verified by `tests/test_apple_music_frontend.py` (97/97 total tests passing). Live Apple Developer Program enrollment (£79) currently pending.

### Zero-Shot Semantic Text Classification (`APP-18`)
* **Workflow:** Integrated `sentence-transformers/all-MiniLM-L6-v2` zero-shot semantic text classification into `src/pipeline_v2/classifier.py` with robust regex fallback. Evaluates sentence embeddings to classify genre and mood tags into normalized macro-genres with cosine similarity confidence scoring and threshold analysis. Backed by comparative profiling scripts (`scripts/profile_classifier_comparison.py`) and materialized distribution comparison reports (`classifier_comparison_report.md`). Aligned analytics genre filters (`src/report_v2/services/analytics.py`) and verified 98/98 unit tests passing.

### Dominant-Genre Multi-Vote Classification & Lexicon Expansion (`v2.8.9`)
* **Workflow:** Dominant-Genre Multi-Vote Scoring Engine (`_tally_macro_genre_votes()`, `_pick_dominant_macro_genre()`) replacing brittle sequential first-match classification with multi-vote tallying and hierarchical narrative description fallback (`album_description` / `discogs_notes`). Expanded sub-genre lexicon across Classical, Rock, Electronic, Latin/World, Jazz, and Pop. Executed batched catalog reclassification across 578 records (unclassified share plummeted from 27.0% to 12.4%), pinned `"Other / Unclassified"` at the end of crate filter dropdowns, and verified 105/105 unit tests passing.

### Natural Language "Vibe Digger" & Semantic Crate Discovery Engine (`APP-19` - `v2.9.0`)
* **Workflow:** Conversational and semantic crate exploration engine (`src/report_v2/services/vibe_search.py`, `src/report_v2/routes/crate.py`, `src/report_v2/templates/explorer.html`) powered by Model 2 Multi-Intent Hybrid Ranking. Deconstructs free-form user prompts into structured search intents (`extract_query_intent`):
  - **Entity & Label Extraction:** Identifies iconic record labels (`Blue Note`, `Warp`, `4AD`, `Impulse!`, `ECM`, `Sub Pop`, `Domino`, `XL`, etc.) and boosts authentic label releases (+0.45).
  - **Stateful Listening Telemetry:** Intersects queries with user scrobble history (`album_plays_30d`, `album_plays`) when detecting temporal scopes (`recent` -> +0.40 boost for active 30d scrobbles; `heavy_rotation` -> +0.35 boost for high all-time play volume; `unplayed` -> +0.30 boost for unlistened crate gems).
  - **Critical Acclaim Validation:** Detects quality intent (`critically acclaimed`, `masterpiece`, `essential`) and evaluates synthetic document acclaim tokens against Discogs (>=4.20), Pitchfork (>=8.0/10), and Metacritic (>=80) thresholds (+0.40).
  - **Intensity & Vibe Calibration:** Dynamically penalizes ambient/classical (-0.40) and boosts punk/alternative/metal (+0.35) when high-intensity chaotic queries are detected.
  - **Zero-Database Vector Architecture:** Evaluates residual sonic prompts via in-memory NumPy dot products against a precomputed 384-dimensional flat binary embeddings matrix (`src/report_v2/data/embeddings_minilm.npy`, ~3.1 MB) at ~2.5ms latency and $0.00 BigQuery query cost.
  - **12" Gatefold Modal Record Label Imprint Badge:** Displays the album's record label on the left panel directly underneath the desktop sleeve cover across all views (`explorer.html`, `recommend.html`, `pals.html`), with 0ms instantaneous modal popup and asynchronous background audio/tracklist streaming.
  - **Crate Workspace Redesign:** Unifies navigation with a permanent top navbar link (`🔮 Crate Digger`) and a 3-way segmented workspace switcher (`[ 📁 Saved Vinyl ] [ 🔮 Crate Digger ] [ 📻 Streamed / Unowned ]`), removing obsolete legacy Vibe/Era pills and hiding library search/sort clutter in Digger mode. Verified by 118/118 unit tests passing.
  - **Boot-Time Model Warm-Up Hardening (`v2.9.2`):** Boot warm-up daemon thread (`app.py` → `warmup_vibe_engine()`) races the first user dig no longer: `_get_transformer_model()` uses double-checked locking so the shared `SentenceTransformer` loads exactly once, warm-up failures surface as `WARNING` (previously invisible `DEBUG`), and successful warm-ups log their duration. Lazy init remains the safety net.

---

## 4. Deep-Dive: Metadata Enrichment Pipeline (`src/pipeline_v2/enrich.py`)

### Pipeline Execution Flow
1. **Candidate Query:** Selects unenriched albums from `user_saved_albums` ordered by total play count and collector count.
2. **Search Normalization (`clean_search_term`):** Strips edition suffixes (`(remastered)`, `(deluxe)`, `(anniversary)`, `[edition]`) via regular expressions.
3. **Wikipedia Scraping (`fetch_wikipedia_data`):**
   - Queries MediaWiki search API for `"{clean_artist} {clean_album} album"`.
   - Fetches REST summary and parses wikitext infoboxes for review scores (`MC`, `Pitchfork`, `AllMusic`, `Guardian`).
4. **Discogs Scraping (`fetch_discogs_data`):**
   - Queries Discogs `/database/search` and fetches release details for **`results[0]`** (top hit).
   - Extracts community ratings, genres/styles, release notes, and up to 20 personnel credits (`extraartists`).
5. **BigQuery Append:** Stitches enriched data into `spotify_v2.album_enriched_metadata`.

### Root Causes of Sparse Data & Missing Gatefolds
* **Rigid Wikipedia Infobox Parsing:** Wikipedia articles lacking standard `infobox album` templates or custom rating variables fail regex extraction, resulting in blank critic scores.
* **Discogs First-Result Blindness (`results[0]`):** Automatically picking the top search result without verifying format can land on a compilation, cassette, or foreign edition lacking liner notes or personnel credits.
* **Niche/Independents Gap:** Underground releases often lack dedicated Wikipedia pages and have sparse Discogs contributor entries.
* **Title Variation Mismatches:** Subtitles, special characters, or alternate naming conventions can cause search queries to miss relevant articles.

### Metadata Enrichment Sources & Enriched Attributes Mapping

| Enrichment Source | Storage Table / Bridge | Enriched Attributes | Description & Profiling Focus |
| :--- | :--- | :--- | :--- |
| **Wikipedia** | `enrichment_raw_wikipedia` | `wiki_summary`, `wiki_url`, `pitchfork_score`, `metacritic_score`, `allmusic_score`, `guardian_score` | Editorial prose summaries and critical review scores (Pitchfork, Metacritic, AllMusic, Guardian). **Profiling gaps:** Missing review templates or unmatched Wikipedia search titles. |
| **Discogs** | `enrichment_raw_discogs` | `discogs_release_id`, `personnel` (credits), `discogs_rating`, `discogs_votes`, `discogs_styles`, `discogs_notes`, `discogs_url` | Liner notes, production credits, community ratings, and secondary style tags. **Profiling gaps:** Sparse personnel credits or missing release matches. |
| **MusicBrainz** | `enrichment_raw_musicbrainz` | `mb_release_group_id`, `genres`, `tags` | Canonical release-group identifiers, structured genre taxonomies, and folksonomy tags. **Profiling gaps:** Unlinked release groups or empty tag sets. |
| **NLP Classifier / SpinSleeve Engine** | `album_enriched_metadata` (Tier 2 Synthesized) | `macro_genre`, `derived_moods`, `descriptive_tags`, `era_group`, `enrichment_quality_score` | Semantic normalization, macro-genre categorization (e.g., *Ambient, Electronic, Indie/Alternative, Rock*), mood derivation (*Chill, Energetic*), and aggregate quality scoring. **Profiling accuracy:** Validate macro-genre distribution and confidence scores. |
| **Spotify / External Provider Bridge** | `album_provider_ids` | `canonical_album_key`, `provider`, `provider_album_id` | Foreign ID bridge mapping Spotify/Apple Music album IDs to the canonical key `(artist::album)`. **Profiling completeness:** Cross-platform mapping coverage and unlinked streaming albums. |

---

## 5. Architectural & Design Decision Rationale

* **Composite Album Key Sibling Deduplication:** Merging edition variants (*RAM* vs *RAM (Archive Collection)*) via regex normalization (`canonical_album_key`) prevents telemetry double-counting and clutter in library explorer and recommendations.
* **Cloud Datastore Document Store Cache (`UserCatalogCache`):** Gzip-compressing cached catalog JSON payloads reduced cold load latency from ~3,800ms down to ~50ms (70x speedup) at zero additional infrastructure cost.
* **BigQuery Partition & Cluster Guardrails:** Partitioning and clustering tenant tables by `user_id` ensures O(1) multi-tenant isolation and strict ad-hoc cost limits (`maximum_bytes_billed`).
* **Zero-Lockout Admin Session Assumption & Emergency Rescue (`/admin/assume/<id>`, `/admin/rescue`):** Housing impersonation strictly within the admin portal with persistent revert banners guarantees administrative security without user lockout risk. Supported by an emergency rescue key (`ADMIN_RESCUE_KEY`) endpoint (`/admin/rescue?key=...`) and auto-revert interceptor on `/logout` to prevent accidental admin lockout during testing.

---

## 6. Physical Data Models, Schemas & Constraints

SpinSleeve employs a hybrid persistence tier: **Google BigQuery** for partitioned relational telemetry and materialization, and **Google Cloud Datastore** for transactional user state and gzipped document caching.

```
┌────────────────────────────────────────────────────────┐
│                   Cloud Datastore                      │
│  User (Auth/Flags)  •  UserCatalogCache (Gzip Blob)    │
│  PalCompatibilityCache  •  UserAnalyticsCache          │
└───────────────────────────▲────────────────────────────┘
                            │ (Sub-100ms Read Tier)
┌───────────────────────────┴────────────────────────────┐
│                    Google BigQuery                     │
│  playback_history       (Partition: DATE, Cluster: UID)│
│  user_saved_albums      (Cluster: UID, artist_name)    │
│  album_enriched_metadata(Global Universal Table)       │
│  user_albums_features_table (Materialized Cluster: UID)│
└────────────────────────────────────────────────────────┘
```

### BigQuery Multi-Tenant Dataset (`spotify_v2`)
* **GCP Project:** `secret-compass-181513` | **Location:** `US` Multi-Region | **Dataset:** `spotify_v2`

#### 1. Table `playback_history` (Partitioned Listening Telemetry)
* **Storage Model:** Append-only physical time-series table.
* **Partitioning:** `PARTITION BY DATE(played_at)`
* **Clustering:** `CLUSTER BY user_id, artist_name`
* **Deduplication Key:** Composite `(user_id, track_id, played_at)`

| Column | Type | Mode | Constraints & Notes |
| :--- | :--- | :--- | :--- |
| `user_id` | `STRING` | **`REQUIRED`** | Unique Spotify user ID (e.g., `sergebou`). Tenant isolation partition key. |
| `played_at` | `TIMESTAMP` | **`REQUIRED`** | UTC timestamp of the scrobble event. |
| `track_uri` | `STRING` | `NULLABLE` | Spotify Track URI format: `spotify:track:[A-Za-z0-9]{22}`. |
| `track_id` | `STRING` | `NULLABLE` | Spotify 22-character base62 track identifier. |
| `track_name` | `STRING` | `NULLABLE` | Track title as reported by Spotify Web API. |
| `artist_id` | `STRING` | `NULLABLE` | Primary artist Spotify 22-character identifier. |
| `artist_name` | `STRING` | `NULLABLE` | Display name of the primary performing artist. |
| `album_id` | `STRING` | `NULLABLE` | Spotify 22-character base62 album identifier. |
| `album_name` | `STRING` | `NULLABLE` | Album title associated with the track playback event. |
| `canonical_album_key` | `STRING` | `NULLABLE` | Sibling normalization key format: `{artist}::{album_clean}`. |

* **Ingestion Filters:** Short scrobbles under 30 seconds (`ms_played < 30000`) and podcast/non-music streams (`episode == true`) are filtered out prior to insertion.

---

#### 2. Table `user_saved_albums` (Tenant Library State)
* **Storage Model:** Physical state table representing saved albums in user libraries.
* **Clustering:** `CLUSTER BY user_id, artist_name`
* **Uniqueness Key:** Composite `(user_id, album_id)`

| Column | Type | Mode | Constraints & Notes |
| :--- | :--- | :--- | :--- |
| `user_id` | `STRING` | **`REQUIRED`** | Tenant Spotify ID. |
| `album_id` | `STRING` | **`REQUIRED`** | Spotify 22-character album ID. |
| `album_uri` | `STRING` | `NULLABLE` | Format: `spotify:album:[A-Za-z0-9]{22}`. |
| `album_name` | `STRING` | **`REQUIRED`** | Album display name. |
| `artist_id` | `STRING` | `NULLABLE` | Primary artist Spotify ID. |
| `artist_name` | `STRING` | **`REQUIRED`** | Artist display name. |
| `added_at` | `TIMESTAMP` | `NULLABLE` | UTC timestamp when the user saved the album to Spotify library. |
| `release_date` | `STRING` | `NULLABLE` | Standard release date string (`YYYY`, `YYYY-MM`, or `YYYY-MM-DD`). |
| `release_year` | `INT64` | `NULLABLE` | Range: `[1900, 2100]`. Extracted 4-digit year. |
| `tracks_total` | `INT64` | `NULLABLE` | Range: $\ge 1$. *(Filtered to $> 2$ in vinyl crate views to exclude singles).* |
| `album_type` | `STRING` | `NULLABLE` | Allowed values: `album`, `single`, `compilation`. |
| `label` | `STRING` | `NULLABLE` | Record label, imprint, or copyright owner. |
| `image_url` | `STRING` | `NULLABLE` | High-res album artwork URL (`https://i.scdn.co/image/...`). |
| `genres` | `STRING` | `NULLABLE` | Comma-separated list of artist genres extracted from Spotify catalog. |
| `canonical_album_key` | `STRING` | `NULLABLE` | Sibling normalization key format: `{artist}::{album_clean}`. |

---

#### 3. Table `album_enriched_metadata` (Universal Golden Enriched Catalog)
* **Storage Model:** Global, multi-tenant golden synthesized table clustered by `canonical_album_key`.
* **Clustering:** `CLUSTER BY canonical_album_key`

| Column | Type | Mode | Constraints & Notes |
| :--- | :--- | :--- | :--- |
| `canonical_album_key` | `STRING` | **`REQUIRED`** | Primary Sibling Key: `{artist}::{album_clean}`. |
| `album_id` | `STRING` | `NULLABLE` | Spotify album ID fallback. |
| `album_name` | `STRING` | `NULLABLE` | Canonical album title. |
| `artist_name` | `STRING` | `NULLABLE` | Canonical artist title. |
| `album_description` | `STRING` | `NULLABLE` | Lead paragraph summary from Wikipedia / Discogs notes. |
| `wikipedia_url` | `STRING` | `NULLABLE` | Desktop Wikipedia article URL. |
| `pitchfork_score` | `STRING` | `NULLABLE` | Rating extracted from Wikipedia review box (e.g. `10/10`). |
| `metacritic_score` | `STRING` | `NULLABLE` | Normalized Metacritic rating (e.g. `91/100`). |
| `allmusic_score` | `STRING` | `NULLABLE` | Rating extracted from AllMusic reviews (e.g. `5/5`). |
| `guardian_score` | `STRING` | `NULLABLE` | Star rating extracted from The Guardian (e.g. `5/5`). |
| `discogs_rating` | `FLOAT64` | `NULLABLE` | Range: `[0.0, 5.0]`. Community rating from Discogs. |
| `discogs_votes` | `FLOAT64` | `NULLABLE` | Count of community ratings on Discogs. |
| `personnel` | `STRING` | `NULLABLE` | Bulleted liner notes formatted as `Musician (Role) • Producer (Role)`. |
| `discogs_url` | `STRING` | `NULLABLE` | Discogs release URL (`https://www.discogs.com/release/...`). |
| `styles` | `STRING` | `NULLABLE` | Comma-separated physical styles (e.g., `Shoegaze, Indie Rock, Lo-Fi`). |
| `macro_genre` | `STRING` | `NULLABLE` | High-level macro genre bucket (e.g. `Ambient`, `Electronic`, `Rock`). |
| `derived_moods` | `ARRAY<STRING>` | `REPEATED` | Extracted atmosphere tags (e.g. `["Chill", "Late Night"]`). |
| `descriptive_tags` | `ARRAY<STRING>` | `REPEATED` | Stylistic/production markers (e.g. `["Synthesizers", "Minimalist"]`). |
| `enrichment_quality_score` | `FLOAT64` | `NULLABLE` | Range: `[0.0, 1.0]`. Completeness and fidelity score. |
| `updated_at` | `TIMESTAMP` | `NULLABLE` | Timestamp of latest golden synthesis update. |

---

#### 4. Raw Tier & Bridge Tables (Two-Tier Data Lake Architecture)
* **`album_provider_ids`**: Bridges external streaming IDs to `canonical_album_key`. `CLUSTER BY canonical_album_key, provider`.
* **`enrichment_raw_wikipedia`**: Append-only raw Wikipedia extractions. `PARTITION BY DATE(fetched_at)`, `CLUSTER BY canonical_album_key`.
* **`enrichment_raw_discogs`**: Append-only raw Discogs liner notes and credits. `PARTITION BY DATE(fetched_at)`, `CLUSTER BY canonical_album_key`.
* **`enrichment_raw_musicbrainz`**: Append-only raw MusicBrainz release-group tags and genres. `PARTITION BY DATE(fetched_at)`, `CLUSTER BY canonical_album_key`.

---

#### 5. Table `user_albums_features_table` (Materialized Presentation Layer)
* **Storage Model:** Physical materialized table refreshed by `rematerialize_user_albums_features()`.
* **Clustering:** `CLUSTER BY user_id`
* **Presentation Invariants:**
  - Excludes standalone singles via `WHERE COALESCE(tracks_total, 0) > 2`.
  - Deduplicates edition variants via dynamic SQL regex partitioning on `(user_id, canonical_album_key)`.
  - Calculates normalized play counts: $\lfloor \text{track\_plays} / \text{tracks\_total} \rfloor$.

---

### Cloud Datastore Entities (NoSQL Cache & Auth Vault)

#### 1. Kind `User` (User Authentication & Permission Entity)
* **Key Format:** String Key = `spotify_id` (e.g., `Key('User', 'sergebou')`).

| Property | Datastore Type | Indexing | Allowed Values & Constraints |
| :--- | :--- | :--- | :--- |
| `spotify_id` | `String` | Indexed | Unique Spotify user ID. |
| `display_name` | `String` | Unindexed | User's public display name. |
| `email` | `String` | Unindexed | Spotify account email. |
| `avatar_url` | `String` | Unindexed | URL to active avatar (SVG preset or Spotify CDN image). |
| `spotify_avatar_url` | `String` | Unindexed | Original Spotify profile image URL. |
| `custom_avatar_id` | `String` | Unindexed | Allowed values: `""`, `spotify`, `david_bowie`, `miles_davis`, `daft_punk`, `nina_simone`, `kraftwerk`, `bjork`, `kate_bush`, `joy_division`, `aphex_twin`. |
| `is_approved` | `Boolean` | Indexed | `True` for approved beta access; `False` gates to `/pending`. |
| `role` | `String` | Indexed | Allowed values: `admin`, `user`. |
| `pals_opt_in` | `Boolean` | Indexed | `True` enables directory listing in SpinPals (`/pals`); `False` defaults private. |
| `sync_paused` | `Boolean` | Indexed | `True` causes background sync jobs to skip this user; `False` active. |
| `refresh_token` | `String` | Unindexed | Spotify OAuth 2.0 refresh token used for background ingestion. |
| `sync_status` | `String` | Indexed | Allowed values: `idle`, `pending`, `syncing`, `failed`. |
| `created_at` | `Timestamp` | Unindexed | UTC registration timestamp. |
| `last_login_at` | `Timestamp` | Unindexed | UTC last authentication timestamp. |

---

#### 2. Kind `UserCatalogCache` (Gzip Library Document Cache)
* **Key Format:** String Key = `user_id` (e.g., `Key('UserCatalogCache', 'sergebou')`).
* **TTL Policy:** 86,400 seconds (24 hours); invalidated on sync completion or `?clear_cache=1`.

| Property | Datastore Type | Indexing | Notes |
| :--- | :--- | :--- | :--- |
| `compressed_payload` | `Blob` (`bytes`) | **Unindexed** | Gzip-compressed UTF-8 JSON payload containing the complete list of albums. |
| `album_count` | `Integer` | Indexed | Count of albums in the cached catalog. |
| `uncompressed_kb` | `Float` | Unindexed | Payload size before gzip compression. |
| `compressed_kb` | `Float` | Unindexed | Payload size stored in Datastore (~7.5x compression ratio). |
| `updated_at` | `Timestamp` | Indexed | UTC cache write timestamp. |

---

#### 3. Kind `PalCompatibilityCache` (Gzip Social Matching Cache)
* **Key Format:** String Key = `{current_user_id}::{pal_id}::{horizon}` (e.g., `sergebou::sarahboosch::30d`).
* **TTL Policy:** 86,400 seconds (24 hours).

| Property | Datastore Type | Indexing | Notes |
| :--- | :--- | :--- | :--- |
| `compressed_payload` | `Blob` (`bytes`) | **Unindexed** | Gzip-compressed JSON payload (acoustic compatibility %, kinship badge, top 5 borrow recommendations, shared albums). |
| `updated_at` | `Timestamp` | Indexed | UTC cache write timestamp. |

---

#### 4. Kind `UserAnalyticsCache` (Gzip Telemetry Cache)
* **Key Format:** String Key = `{user_id}::{range_param}` (e.g., `sergebou::30d`).
* **TTL Policy:** 86,400 seconds (24 hours).

| Property | Datastore Type | Indexing | Notes |
| :--- | :--- | :--- | :--- |
| `compressed_payload` | `Blob` (`bytes`) | **Unindexed** | Gzip-compressed JSON payload (KPI cards, listening heatmap, repeat vs discovery, eras, top artists/albums/tracks). |
| `updated_at` | `Timestamp` | Indexed | UTC cache write timestamp. |

