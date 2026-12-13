# SpinSleeve Technical Specification: Cloud Build Optimization & Pre-Built Base Image Architecture (`OPS-05`)

## 1. Overview & Problem Statement
- **Problem:** Monolithic container builds for the web app (`src/report_v2`) and pipeline (`src/pipeline_v2`) previously installed heavy machine learning and numerical computing dependencies (`torch`, `sentence-transformers`, `pandas`, `numpy`) from scratch during every Cloud Build execution.
- **Impact:** Builds routinely took **11+ minutes**, exceeding Cloud Build's default 600s timeout and blocking deployments.
- **Solution:** A two-tier architecture combining a **pre-built base image (`spotify-base`)** with **Artifact Registry Docker layer caching (`--cache-from`)** in a single root `cloudbuild.yaml`.

---

## 2. Architecture: Pre-Built Base Image Strategy

Heavy dependencies are decoupled from application code into a shared base image.

### A. Base Image (`src/base/Dockerfile`)
- **Contents:** Python 3.11-slim, PyTorch (CPU-only wheel), Sentence-Transformers, Pandas, NumPy, and the pre-cached `all-MiniLM-L6-v2` model.
- **Target Image:** `europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-base:latest`
- **Rebuild cadence:** Only when `src/base/` or core ML dependencies change (e.g., quarterly or during major upgrades), via `_BUILD_BASE=true` (see §4).

### B. Application Images (`src/report_v2/Dockerfile`, `src/pipeline_v2/Dockerfile`)
- **Base Reference:** `FROM europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-base:latest`
- **Contents:** Application requirements (only deltas install on top of the base) plus application source code and configuration.
- **Build Time:** ~15–60 seconds when the base image and requirements are unchanged.

---

## 3. Orchestration: Root `cloudbuild.yaml`

The root `cloudbuild.yaml` builds **both** containers in one pipeline:

- **Base image steps (opt-in):** built and pushed only when `_BUILD_BASE=true`.
- **Cache pull steps:** pull the existing `:latest` image per container. A pull failure on an image that *exists* in Artifact Registry fails the build loudly (auth/permission problems can no longer silently degrade into full rebuilds).
- **Build steps:** `docker build --cache-from=<existing :latest image>`.
- **Push steps:** push `:latest` **and** an immutable `<SHORT_SHA>` tag for deterministic rollback (falling back to a timestamp tag when no commit SHA is available).
- **Guardrails:** `timeout: 1800s` (above the default 600s) and `options.machineType: E2_HIGHCPU_8`; the redundant trailing `images:` re-push was removed.

---

## 4. Operational Guardrails & Execution

- **Standard builds (both containers, cached):**
  ```bash
  gcloud builds submit --config=cloudbuild.yaml . --async
  ```
- **Base image rebuild (after `src/base` or core ML dependency changes):**
  ```bash
  gcloud builds submit --config=cloudbuild.yaml . --substitutions=_BUILD_BASE=true --async
  ```
- **First run:** the base image does not exist yet — run the `_BUILD_BASE=true` command once before the standard build.
- **Monitoring:** Track build status and logs via `gcloud builds list` or the Google Cloud Build console.
- **Rollback:** Deploy a previous commit-SHA tag (e.g., `spotify-dashboard-v2:<short-sha>`) instead of `:latest`.
