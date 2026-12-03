# SpinSleeve Technical Specification: Cloud Build Optimization & Pre-Built Base Image Architecture (`OPS-05`)

## 1. Overview & Problem Statement
- **Problem:** Monolithic container builds for the web app (`src/report_v2`) and pipeline (`src/pipeline_v2`) previously installed heavy machine learning and numerical computing dependencies (`torch`, `sentence-transformers`, `pandas`, `numpy`) from scratch during every Cloud Build execution.
- **Impact:** Builds routinely took **11+ minutes**, frequently triggering local CLI timeouts and blocking deployments.
- **Solution:** A two-tier optimization strategy combining **Artifact Registry Docker Layer Caching (`--cache-from`)** and a **Pre-Built Base Image Architecture (`spotify-base`)**.

---

## 2. Architecture: Pre-Built Base Image Strategy

To ensure builds remain under 30 seconds even when application code or requirements change, heavy dependencies are decoupled from application code into a shared base image.

### A. Base Image (`src/base/Dockerfile` or root base)
- **Contents:** Python 3.11-slim, PyTorch (CPU), Hugging Face Transformers, Sentence-Transformers, Pandas, NumPy, and pre-cached Hugging Face models (`all-MiniLM-L6-v2`).
- **Target Image:** `europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-base:latest`
- **Cadence:** Built and pushed only when core ML/runtime dependencies (`requirements.txt`) change (e.g., quarterly or during major upgrades).

### B. Application Images (`src/report_v2/Dockerfile`, `src/pipeline_v2/Dockerfile`)
- **Base Reference:** `FROM europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-base:latest`
- **Contents:** Only application source code (`app.py`, `routes/`, `services/`, `pipeline_v2/`) and configuration files.
- **Build Time:** ~15–30 seconds (skipping all package downloads and compilation).

---

## 3. Orchestration: Optimized `cloudbuild.yaml`

The root `cloudbuild.yaml` orchestrates multi-container builds with incremental layer caching:

```yaml
steps:
  # 1. Pull existing web app image for cache reference
  - name: 'gcr.io/cloud-builders/docker'
    entrypoint: 'bash'
    args:
      - '-c'
      - 'docker pull europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-dashboard-v2:latest || exit 0'

  # 2. Build Web App container using cache
  - name: 'gcr.io/cloud-builders/docker'
    args:
      - 'build'
      - '--cache-from=europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-dashboard-v2:latest'
      - '-t'
      - 'europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-dashboard-v2:latest'
      - './src/report_v2'

  # 3. Push Web App container
  - name: 'gcr.io/cloud-builders/docker'
    args:
      - 'push'
      - 'europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-dashboard-v2:latest'
...
```

---

## 4. Operational Guardrails & Execution

- **Asynchronous Submissions:** Always submit builds via `gcloud builds submit --config=cloudbuild.yaml . --async` to decouple local terminals from long-running remote builds.
- **Monitoring:** Track build status and logs directly via the Google Cloud Build console or CLI (`gcloud builds list`).
