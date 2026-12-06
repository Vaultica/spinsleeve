# Technical Spec: Vibe Discovery — Don't Cache Failed/Empty Results, Don't Serve Stale Cache During Pre-Warm

**Issue:** [#26](https://github.com/Vaultica/spinsleeve/issues/26)
**Scope:** `src/report_v2/services/vibe_discovery.py` (+ tests)
**Status:** Draft
**Observed in:** production `spotify-dashboard-beta`, after PR #16 (APP-19B)

---

## 1. Problem statement

Two production defects in the APP-19B "Dig Beyond the Crate" (Vibe Discovery) pipeline:

### 1.1 Failed/empty discovery payloads are cached in Datastore

`_compute_discovery_payload()` never raises (spec 9 contract): on any exception
(`ReadTimeout` from `api.mistral.ai`, missing `SPOTIPY_CLIENT_ID`, etc.) it returns a
fallback payload:

```python
{
  "results": [], "results_count": 0, "resolved_count": 0,   # absent on fallback
  "crate_fallback": True, "fallback": True, "error": "<exception text>",
}
```

Every caller then caches this payload **unconditionally**:

| Call site | Write path |
|---|---|
| `vibe_discovery_search()` (click-time) | `save_vibe_search_to_datastore(user_id, cache_key, payload)` + `save_vibe_discovery_job(..., "done", payload=...)` |
| `maybe_prewarm_discovery._worker()` (pre-warm) | `save_vibe_discovery_job(..., "done", payload=...)` + `save_vibe_search_to_datastore(...)` |

A *successful* LLM call with `resolved_count == 0` (Spotify grounding failure) also
produces a cacheable-but-useless `low_yield` empty payload.

Result: a ~0.3 KB poisoned `VibeSearchCache` entry
(`<user>::<query>::discovery::...`) is served on every subsequent click, and the
`VibeDiscoveryJob` `done` record (a second read path in `vibe_discovery_search`)
serves the same failure. No retry ever happens.

### 1.2 Stale cache served while a `pending` pre-warm job is in flight

Order of checks in `vibe_discovery_search()` today:

```
1. Datastore cache (VibeSearchCache)   <-- short-circuits, served even if...
2. Job record status == "done"
3. Job record status == "pending"      <-- 202 polling path
4. Synchronous compute
```

When a query is re-run and starts a fresh background pre-warm
(`VibeDiscoveryJob status=pending`), clicking "Dig Beyond the Crate" hits step 1
first and serves the older cached entry instead of returning
`202 {"pending": true, ...}`. Combined with 1.1, a cached *failure* shadows the
pending job indefinitely.

---

## 2. Goals & non-goals

**Goals**
- G1: Never write failed (`fallback=True` / `crate_fallback=True`) or empty
  (`resolved_count == 0`) discovery payloads to `VibeSearchCache` or to a
  `VibeDiscoveryJob` `done` record.
- G2: While a fresh (`non-stale`) `pending` pre-warm job exists for the query,
  `vibe_discovery_search()` returns the `202` pending payload instead of serving
  a stale cache entry.
- G3: Already-poisoned production entries self-heal (read-side guard) or are
  cleaned up.
- G4: Preserve the "never raises" contract of `_compute_discovery_payload` and
  the existing API shapes (`200` payload / `202` pending) consumed by
  `routes/crate.py` and the front-end poller.

**Non-goals**
- No change to cache TTLs, cache-key scheme, pre-warm triggering conditions,
  daily caps, or the provider/rerank pipeline.
- No negative-caching with short TTL (explicitly rejected for now — see §7).

---

## 3. Design

### 3.1 Cacheability predicate (new helper)

Single source of truth used by all write sites:

```python
def _is_cacheable_discovery_payload(payload: Any) -> bool:
    """A discovery payload may be persisted only if the full pipeline succeeded
    and Spotify grounding resolved at least MIN_RESULTS albums."""
    return (
        isinstance(payload, dict)
        and not payload.get("fallback")
        and not payload.get("crate_fallback")
        and _safe_int(payload.get("resolved_count"), 0) >= MIN_RESULTS
    )
```

> Threshold choice: `resolved_count >= MIN_RESULTS` (existing constant) rather
> than `> 0`, so the `low_yield` empty/half-empty state is never persisted
> either — a `low_yield` payload with `results: []` is exactly the "resolved=0"
> failure state from the issue. Payloads that resolved *some* but fewer than
> `MIN_RESULTS` still contain real results and remain cacheable; adjust to
> `> 0` if the team prefers caching low-yield-but-non-empty results.

### 3.2 Click-time path (`vibe_discovery_search`) — reorder checks

New order:

```python
def vibe_discovery_search(...):
    ...
    cache_key = build_cache_key(...)
    job_key = discovery_job_key(user_id, query)

    # 1. Fresh pending pre-warm job wins over everything (fix 1.2)
    job = get_vibe_discovery_job(user_id, job_key)
    if job and job.get("status") == "pending":
        created_ts = job.get("created_ts")
        age = time.time() - created_ts.timestamp() if hasattr(created_ts, "timestamp") else 0.0
        if age < JOB_PENDING_STALE_SECONDS:
            return {"pending": True, "job_id": job_key, "discovery": True, "query": query}
        logger.info("Stale pending discovery job %s (age=%.0fs); recomputing", user_id, job_key, age)
        job = None

    # 2. Datastore cache (now guaranteed not to shadow a live pre-warm)
    cached = get_vibe_search_from_datastore(user_id, cache_key)
    if cached and isinstance(cached, dict):
        # 3.3 read-side guard for pre-existing poisoned entries
        if not cached.get("fallback") and not cached.get("crate_fallback") \
                and _safe_int(cached.get("resolved_count"), 0) > 0:
            return cached
        logger.info("Ignoring poisoned discovery cache entry %s; recomputing", cache_key)

    # 4. Job done record (same guard as the cache)
    if job and job.get("status") == "done" and isinstance(job.get("payload"), dict) \
            and _is_cacheable_discovery_payload(job["payload"]):
        return job["payload"]

    # 5. Synchronous compute (unchanged)
    payload = _compute_discovery_payload(...)

    # 6. Persist only if cacheable (fix 1.1)
    if _is_cacheable_discovery_payload(payload):
        try:
            save_vibe_discovery_job(user_id, job_key, "done", payload=payload)
            save_vibe_search_to_datastore(user_id, cache_key, payload)
        except Exception as e:
            logger.warning("Vibe discovery cache/job write failed (serving payload anyway): %s", e)
    return payload
```

Behavior change: after a failure the user gets the `crate_fallback` payload for
that click (same UX as today's first failure), but the **next** click retries
the LLM/Spotify pipeline instead of serving the cached failure.

### 3.3 Read-side guard (self-healing production data)

The cache check in §3.2 step 2 skips entries with `fallback=True`,
`crate_fallback=True`, or `resolved_count == 0`, and recomputes instead. This
covers entries already poisoned in production without a migration. Because the
guard recomputes but never rewrites a non-cacheable payload, each click on a
poisoned query performs one live pipeline run until it succeeds, at which point
the good payload overwrites the bad one (`save_vibe_search_to_datastore` is an
upsert on the same key).

### 3.4 Pre-warm worker (`maybe_prewarm_discovery._worker`)

```python
payload = _compute_discovery_payload(user_id, query, provider, precomputed_intent=intent)
if _is_cacheable_discovery_payload(payload):
    save_vibe_discovery_job(user_id, job_key, "done", payload=payload)
    cache_key = build_cache_key(...)
    save_vibe_search_to_datastore(user_id, cache_key, payload)
else:
    save_vibe_discovery_job(user_id, job_key, "failed", payload=payload)
    logger.warning("Vibe discovery pre-warm failed for %s; job marked failed", job_key)
```

- The job flips to `"failed"` instead of `"done"` with a failure payload, so the
  click-time `done` read path can never serve a failure (defense in depth
  against §3.2's guard).
- `"failed"` is a terminal state for the job record: no click-time code path
  branches on it today; the pending check only matches `"pending"` and the done
  check only matches `"done"` with a cacheable payload. The next click falls
  through to synchronous compute (retry), which is the desired behavior.
- Confirm `save_vibe_discovery_job` accepts `"failed"` as a status string (it
  writes a plain string property — no enum validation exists today; add a
  comment/assertion if the schema is tightened later).

### 3.5 Error taxonomy (logging only, no behavior change)

Keep the existing `logger.error(..., exc_info=True)` in
`_compute_discovery_payload`. Add the payload's `error` field content to the
pre-warm failure log (§3.4) so `ReadTimeout` vs `missing SPOTIPY_CLIENT_ID` is
distinguishable in Cloud Logging without payloads.

---

## 4. Files changed

| File | Change |
|---|---|
| `src/report_v2/services/vibe_discovery.py` | Add `_is_cacheable_discovery_payload`; reorder checks in `vibe_discovery_search`; add read-side guard; gate writes in click-time path; gate writes + `failed` status in pre-warm `_worker` |
| `tests/test_vibe_discovery_cache.py` (new) | Regression tests per §5 |
| `scripts/cleanup_vibe_discovery_cache.py` (optional) | One-time sweep deleting `VibeSearchCache` discovery entries with `fallback=True`/`resolved_count==0` and `VibeDiscoveryJob` `done` records with non-cacheable payloads. The §3.3 read-side guard makes this optional; include only if we want to reclaim Datastore quota immediately |

No changes to `routes/crate.py` (route already maps `pending -> 202`), the front
end, or `services/vibe_llm.py`.

---

## 5. Test plan

Unit tests (mock Datastore + Spotify + LLM):

1. **Failure not cached:** LLM raises → `vibe_discovery_search` returns
   `fallback=True` payload; assert no `VibeSearchCache` write and no
   `VibeDiscoveryJob` `done` write.
2. **resolved=0 not cached:** LLM succeeds, Spotify resolves 0 → payload has
   `resolved_count=0`; assert no cache/job write.
3. **Success cached:** happy path → both writes happen with the payload.
4. **Pending job beats cache:** existing cache entry + fresh (`age < 30s`)
   `pending` job → returns `{"pending": True, ...}` (the 202 shape), not the
   cache.
5. **Stale pending job:** `pending` job older than
   `JOB_PENDING_STALE_SECONDS` → falls through to compute (unchanged behavior).
6. **Poisoned cache self-heals:** cached entry with `fallback=True` (or
   `resolved_count=0`) → recompute path runs; on success the good payload
   overwrites the entry.
7. **Poisoned `done` job ignored:** job `status=done` with fallback payload →
   falls through to compute.
8. **Pre-warm failure → `failed` status:** `_compute_discovery_payload`
   (mocked to fail) inside the worker → job status is `"failed"`, cache not
   written.
9. **Low-yield non-empty payload cached:** `resolved_count` between 1 and
   `MIN_RESULTS - 1` → payload cached (documents the threshold choice in §3.1).

Manual/production verification (post-deploy, `spotify-dashboard-beta`):
- Trigger a discovery query with `SPOTIPY_CLIENT_ID` temporarily unset in a
  staging service → confirm no new `VibeSearchCache` discovery entity; confirm
  the follow-up click retries rather than serving `resolved=0`.
- Re-run a query, immediately click "Dig Beyond the Crate" → confirm `202`
  poll path (network tab) rather than an instant stale result.

---

## 6. Rollout & risk

- **Risk:** extra LLM calls when users click repeatedly during a Mistral
  outage. Mitigation: failures are the exception, the pre-warm cap
  (`_prewarm_daily_cap`) is unaffected, and the request path is user-triggered.
  If this ever matters, §7's negative cache is the pre-agreed follow-up.
- **Risk:** reordered checks add one `VibeDiscoveryJob` read before the cache
  read on every cold query. Negligible (single-point Datastore read) and only
  on the discovery route.
- **Rollout:** normal Cloud Build deploy; no schema migration; no
  feature flag (behavioral fix, not a feature). The read-side guard makes the
  fix effective for existing poisoned keys on first click after deploy.

---

## 7. Rejected alternatives

- **Negative caching (short-TTL failure entries, e.g. 60–120 s):** protects the
  LLM budget during outages but reintroduces a window of serving failures;
  revisit only if retry cost becomes observable.
- **Caching fallback payloads with a `soft_failure` marker + skip on read:**
  equivalent to §3.3 with extra writes and no benefit.
- **Raising from `_compute_discovery_payload` on failure:** breaks the spec-9
  "never raises" contract consumed by both the route and the pre-warm thread;
  larger blast radius than warranted.
- **Deleting the pending `VibeDiscoveryJob` before reading the cache:**
  destroys the 202 polling contract the client depends on.
