# Secret Configuration Runbook — PR #43 Follow-up

Post-merge steps to configure `FLASK_SECRET_KEY` and `ADMIN_RESCUE_KEY` in GCP Secret Manager
and bind them to the Cloud Run service. Resolves operational risks identified in PR #43 review.

## Project Details

| Attribute | Value |
| :--- | :--- |
| **GCP Project ID** | `secret-compass-181513` |
| **Region** | `europe-west2` |
| **Cloud Run Service** | `spotify-dashboard-beta` |
| **Service Account** | `spotify-data@secret-compass-181513.iam.gserviceaccount.com` |

## Prerequisites

- `gcloud` CLI installed and authenticated
- Permissions to manage secrets and update Cloud Run services in `secret-compass-181513`

```bash
gcloud auth login
gcloud config set project secret-compass-181513
```

---

## Issue 2: FLASK_SECRET_KEY (Session Persistence)

**Problem:** Without this secret, the app falls back to an ephemeral key on each cold start,
invalidating all user sessions. With `--min-instances=0`, this means frequent logouts.

### Step 1: Generate and store the secret

```bash
# Generate a strong random secret (run locally, do not share output)
FLASK_SECRET=$(openssl rand -hex 32)

# Create the secret (skip if already exists)
gcloud secrets create FLASK_SECRET_KEY \
  --replication-policy="automatic" \
  --project=secret-compass-181513 2>/dev/null || true

# Add the secret value as a new version
echo -n "$FLASK_SECRET" | gcloud secrets versions add FLASK_SECRET_KEY \
  --data-file=- \
  --project=secret-compass-181513

# Clear the shell variable
unset FLASK_SECRET
```

### Step 2: Grant the runtime service account access

```bash
gcloud secrets add-iam-policy-binding FLASK_SECRET_KEY \
  --member="serviceAccount:spotify-data@secret-compass-181513.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor" \
  --project=secret-compass-181513
```

### Step 3: Bind to Cloud Run

```bash
gcloud run services update spotify-dashboard-beta \
  --region=europe-west2 \
  --update-secrets=FLASK_SECRET_KEY=FLASK_SECRET_KEY:latest \
  --project=secret-compass-181513
```

### Step 4: Verify

```bash
# Confirm the secret is mounted on the service
gcloud run services describe spotify-dashboard-beta \
  --region=europe-west2 \
  --project=secret-compass-181513 \
  --format="value(spec.template.spec.containers[0].env[?name=='FLASK_SECRET_KEY'].valueFrom.secretKeyRef.name)"

# Expected output: FLASK_SECRET_KEY
```

After this, sessions will persist across cold starts. No code deploy needed — the app reads
the secret at startup via `get_secret("FLASK_SECRET_KEY")`.

---

## Issue 3: ADMIN_RESCUE_KEY (Admin Recovery Endpoint)

**Problem:** The hardcoded fallback `"spin2026"` was removed. The `/admin/rescue` endpoint
now fails closed (returns 403) when the key is unset. This is acceptable short-term since
the rescue path is not critical, but should be configured for emergency access.

### Step 1: Check if the old weak key is still set

```bash
# Check current value (if secret exists)
gcloud secrets versions access latest --secret=ADMIN_RESCUE_KEY \
  --project=secret-compass-181513 2>/dev/null && echo "SECRET EXISTS" || echo "SECRET NOT FOUND"
```

If the output is `spin2026`, rotation is **mandatory**. If it's a strong key already, skip to Step 4.

### Step 2: Generate and store a new key

```bash
# Generate a strong random key (run locally, do not share output)
ADMIN_KEY=$(openssl rand -hex 32)

# Create the secret (skip if already exists)
gcloud secrets create ADMIN_RESCUE_KEY \
  --replication-policy="automatic" \
  --project=secret-compass-181513 2>/dev/null || true

# Add the new key as a new version (rotates if old versions exist)
echo -n "$ADMIN_KEY" | gcloud secrets versions add ADMIN_RESCUE_KEY \
  --data-file=- \
  --project=secret-compass-181513

# Store the key somewhere safe (e.g. password manager) — you'll need it for /admin/rescue?key=...
echo "Save this key securely: $ADMIN_KEY"

# Clear the shell variable
unset ADMIN_KEY
```

### Step 3: Grant the runtime service account access

```bash
gcloud secrets add-iam-policy-binding ADMIN_RESCUE_KEY \
  --member="serviceAccount:spotify-data@secret-compass-181513.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor" \
  --project=secret-compass-181513
```

### Step 4: Bind to Cloud Run

```bash
gcloud run services update spotify-dashboard-beta \
  --region=europe-west2 \
  --update-secrets=ADMIN_RESCUE_KEY=ADMIN_RESCUE_KEY:latest \
  --project=secret-compass-181513
```

### Step 5: Verify

```bash
# Confirm the secret is mounted
gcloud run services describe spotify-dashboard-beta \
  --region=europe-west2 \
  --project=secret-compass-181513 \
  --format="value(spec.template.spec.containers[0].env[?name=='ADMIN_RESCUE_KEY'].valueFrom.secretKeyRef.name)"

# Expected output: ADMIN_RESCUE_KEY
```

### Step 6: Destroy old weak versions (if rotating from "spin2026")

```bash
# List all versions
gcloud secrets versions list ADMIN_RESCUE_KEY --project=secret-compass-181513

# Destroy any version that contained "spin2026" (replace N with the version number)
gcloud secrets versions destroy N --secret=ADMIN_RESCUE_KEY --project=secret-compass-181513
```

---

## Summary Checklist

- [ ] `FLASK_SECRET_KEY` created in Secret Manager
- [ ] `FLASK_SECRET_KEY` access granted to `spotify-data` SA
- [ ] `FLASK_SECRET_KEY` bound to `spotify-dashboard-beta`
- [ ] `ADMIN_RESCUE_KEY` created/rotated in Secret Manager
- [ ] `ADMIN_RESCUE_KEY` access granted to `spotify-data` SA
- [ ] `ADMIN_RESCUE_KEY` bound to `spotify-dashboard-beta`
- [ ] Old `spin2026` version destroyed (if applicable)
- [ ] Admin rescue key saved in a secure location (password manager)

## Rollback

If issues arise after binding secrets:

```bash
# Remove secret bindings (reverts to ephemeral key / disabled rescue)
gcloud run services update spotify-dashboard-beta \
  --region=europe-west2 \
  --clear-secrets \
  --project=secret-compass-181513
```

Note: `--clear-secrets` removes ALL secret bindings including Spotify credentials.
To remove only specific secrets, redeploy with the full `--update-secrets` list minus
the ones to remove.
