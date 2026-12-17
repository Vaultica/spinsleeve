"""
SpinSleeve V2 Cloud Datastore Service Module (`services/datastore.py`)
--------------------------------------------------------------------
Manages Cloud Datastore client connections and gzipped document store caching
for user catalogs (`UserCatalogCache`), pal compatibility (`PalCompatibilityCache`),
listening telemetry (`UserAnalyticsCache`), normalized Vibe Digger LLM responses
(`VibeSearchCache`, APP-19 LLM upgrade), out-of-crate discovery job records
(`VibeDiscoveryJob`, APP-19B), and lite gatefold discovery notes (`VibeDiscoveryNotes`,
APP-19B).
"""
import time
import json
import gzip
import datetime
import logging
from google.cloud import datastore
from app_config import PROJECT_ID, logger

DATASTORE_CACHE_TTL = 86400  # 24 hours
VIBE_SEARCH_CACHE_TTL = 21600  # 6 hours (APP-19 LLM Vibe Digger responses)
VIBE_DISCOVERY_JOB_TTL = 21600  # 6 hours (APP-19B discovery job records)
VIBE_DISCOVERY_NOTES_TTL = 2592000  # 30 days (APP-19B lite gatefold notes)

_user_album_cache = {}
_user_album_cache_time = {}


_ds_client = None


def get_datastore_client():
    global _ds_client
    if _ds_client is None:
        _ds_client = datastore.Client(project=PROJECT_ID)
    return _ds_client


def invalidate_user_catalog_cache(user_id):
    """Deletes cached catalog in Datastore when new listening events are synced (INFRA-03b)."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("UserCatalogCache", user_id)
        ds_client.delete(key)
        if user_id in _user_album_cache:
            del _user_album_cache[user_id]
        if user_id in _user_album_cache_time:
            del _user_album_cache_time[user_id]
        invalidate_vibe_search_cache(user_id)
        logger.info("[%s] Invalidated Datastore UserCatalogCache & in-memory cache.", user_id)
    except Exception as e:
        logger.warning("[%s] Failed to invalidate Datastore UserCatalogCache: %s", user_id, e)


def invalidate_user_analytics_cache(user_id):
    """Deletes cached analytics in Datastore and in-memory cache when new listening events are synced (INFRA-03d)."""
    try:
        ds_client = get_datastore_client()
        query = ds_client.query(kind="UserAnalyticsCache")
        keys_to_delete = [e.key for e in query.fetch() if e.key.name and e.key.name.startswith(f"{user_id}::")]
        if keys_to_delete:
            ds_client.delete_multi(keys_to_delete)
            logger.info("[%s] Invalidated %d Datastore UserAnalyticsCache entities.", user_id, len(keys_to_delete))
        
        from services.analytics import _user_analytics_cache, _user_analytics_cache_time
        keys_to_del_mem = [k for k in _user_analytics_cache if k.startswith(f"{user_id}::")]
        for k in keys_to_del_mem:
            _user_analytics_cache.pop(k, None)
            _user_analytics_cache_time.pop(k, None)
    except Exception as e:
        logger.warning("[%s] Failed to invalidate UserAnalyticsCache: %s", user_id, e)


def invalidate_pal_compatibility_cache(user_id):
    """Deletes cached pal compatibility in Datastore when listening events change (INFRA-03c)."""
    try:
        ds_client = get_datastore_client()
        query = ds_client.query(kind="PalCompatibilityCache")
        keys_to_delete = [e.key for e in query.fetch() if e.key.name and (e.key.name.startswith(f"{user_id}::") or f"::{user_id}::" in e.key.name)]
        if keys_to_delete:
            ds_client.delete_multi(keys_to_delete)
            logger.info("[%s] Invalidated %d Datastore PalCompatibilityCache entities.", user_id, len(keys_to_delete))
    except Exception as e:
        logger.warning("[%s] Failed to invalidate PalCompatibilityCache: %s", user_id, e)


def get_catalog_from_datastore(user_id):
    """Retrieves and decompresses user catalog payload from Cloud Datastore (INFRA-03b)."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("UserCatalogCache", user_id)
        entity = ds_client.get(key)
        if not entity:
            return None

        updated_at = entity.get("updated_at")
        if updated_at:
            if hasattr(updated_at, "timestamp"):
                age = time.time() - updated_at.timestamp()
            else:
                age = 0
            if age > DATASTORE_CACHE_TTL:
                logger.info("[%s] Datastore UserCatalogCache expired (age=%.0fs)", user_id, age)
                return None

        raw_bytes = entity.get("compressed_payload")
        if not raw_bytes:
            return None

        decompressed_json = gzip.decompress(raw_bytes).decode("utf-8")
        data = json.loads(decompressed_json)
        logger.info("[%s] Loaded catalog from Cloud Datastore cache (albums=%d)", user_id, len(data.get("albums", [])))
        return data
    except Exception as e:
        logger.warning("[%s] Failed to read catalog from Cloud Datastore cache: %s", user_id, e)
        return None


def save_catalog_to_datastore(user_id, data):
    """Serializes, gzips, and stores user catalog payload into Cloud Datastore (INFRA-03b)."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("UserCatalogCache", user_id)
        entity = datastore.Entity(key=key, exclude_from_indexes=["compressed_payload"])

        raw_json = json.dumps(data)
        compressed_bytes = gzip.compress(raw_json.encode("utf-8"))

        entity["compressed_payload"] = compressed_bytes
        entity["album_count"] = len(data.get("albums", []))
        entity["updated_at"] = datetime.datetime.now(datetime.timezone.utc)
        entity["uncompressed_kb"] = round(len(raw_json) / 1024, 1)
        entity["compressed_kb"] = round(len(compressed_bytes) / 1024, 1)

        ds_client.put(entity)
        logger.info("[%s] Saved catalog to Cloud Datastore (albums=%d, raw=%.1fKB, compressed=%.1fKB)",
                    user_id, entity["album_count"], entity["uncompressed_kb"], entity["compressed_kb"])
    except Exception as e:
        logger.warning("[%s] Failed to save catalog to Cloud Datastore cache: %s", user_id, e)


def get_vibe_search_from_datastore(user_id, cache_key_name, allow_stale=False):
    """Retrieves a cached Vibe Digger LLM response payload from Cloud Datastore (APP-19).
    allow_stale=True skips the TTL check — used as a last-resort fallback when the
    LLM provider is down (APP-23 lever 1: a stale result beats an empty one)."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("VibeSearchCache", cache_key_name)
        entity = ds_client.get(key)
        if not entity:
            return None
        if not allow_stale:
            updated_at = entity.get("updated_at")
            if updated_at:
                age = time.time() - updated_at.timestamp() if hasattr(updated_at, "timestamp") else 0
                if age > VIBE_SEARCH_CACHE_TTL:
                    return None
        raw_bytes = entity.get("compressed_payload")
        if not raw_bytes:
            return None
        return json.loads(gzip.decompress(raw_bytes).decode("utf-8"))
    except Exception as e:
        logger.warning("[%s] Failed to read vibe search from Datastore cache: %s", user_id, e)
        return None


def save_vibe_search_to_datastore(user_id, cache_key_name, payload):
    """Serializes, gzips, and stores a Vibe Digger LLM response in Cloud Datastore (APP-19)."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("VibeSearchCache", cache_key_name)
        entity = datastore.Entity(key=key, exclude_from_indexes=["compressed_payload"])
        raw_json = json.dumps(payload)
        compressed_bytes = gzip.compress(raw_json.encode("utf-8"))
        entity["compressed_payload"] = compressed_bytes
        entity["updated_at"] = datetime.datetime.now(datetime.timezone.utc)
        entity["result_count"] = len(payload.get("results", []))
        ds_client.put(entity)
        logger.info("[%s] Saved vibe search to Datastore cache (key=%s, %.1fKB compressed)",
                    user_id, cache_key_name, len(compressed_bytes) / 1024.0)
    except Exception as e:
        logger.warning("[%s] Failed to save vibe search to Datastore cache: %s", user_id, e)


def invalidate_vibe_search_cache(user_id):
    """Deletes all cached Vibe Digger responses and discovery jobs for a user when their library mutates (APP-19/APP-19B)."""
    try:
        ds_client = get_datastore_client()
        query = ds_client.query(kind="VibeSearchCache")
        keys_to_delete = [e.key for e in query.fetch() if e.key.name and e.key.name.startswith(f"{user_id}::")]
        if keys_to_delete:
            ds_client.delete_multi(keys_to_delete)
            logger.info("[%s] Invalidated %d Datastore VibeSearchCache entities.", user_id, len(keys_to_delete))
    except Exception as e:
        logger.warning("[%s] Failed to invalidate VibeSearchCache: %s", user_id, e)
    try:
        ds_client = get_datastore_client()
        query = ds_client.query(kind="VibeDiscoveryJob")
        job_keys = [e.key for e in query.fetch() if e.key.name and e.key.name.startswith(f"{user_id}::")]
        if job_keys:
            ds_client.delete_multi(job_keys)
            logger.info("[%s] Invalidated %d Datastore VibeDiscoveryJob entities.", user_id, len(job_keys))
    except Exception as e:
        logger.warning("[%s] Failed to invalidate VibeDiscoveryJob records: %s", user_id, e)


def get_vibe_discovery_job(user_id, job_key_name):
    """Retrieves an APP-19B discovery job record; returns None when absent or expired."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("VibeDiscoveryJob", job_key_name)
        entity = ds_client.get(key)
        if not entity:
            return None
        updated_at = entity.get("updated_at")
        if updated_at:
            age = time.time() - updated_at.timestamp() if hasattr(updated_at, "timestamp") else 0
            if age > VIBE_DISCOVERY_JOB_TTL:
                return None
        status = str(entity.get("status") or "")
        record = {"status": status, "created_ts": entity.get("created_ts")}
        if status == "done":
            raw_bytes = entity.get("compressed_payload")
            if not raw_bytes:
                return None
            record["payload"] = json.loads(gzip.decompress(raw_bytes).decode("utf-8"))
        elif status == "failed":
            record["error"] = str(entity.get("error") or "")
        return record
    except Exception as e:
        logger.warning("[%s] Failed to read vibe discovery job from Datastore: %s", user_id, e)
        return None


def save_vibe_discovery_job(user_id, job_key_name, status, payload=None, error=None):
    """Writes an APP-19B discovery job record (pending/done/failed); payload gzipped on done."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("VibeDiscoveryJob", job_key_name)
        entity = datastore.Entity(key=key, exclude_from_indexes=["compressed_payload"])
        now = datetime.datetime.now(datetime.timezone.utc)
        entity["status"] = status
        entity["created_ts"] = now
        entity["updated_at"] = now
        if status == "done" and payload is not None:
            raw_json = json.dumps(payload)
            entity["compressed_payload"] = gzip.compress(raw_json.encode("utf-8"))
        if status == "failed" and error:
            entity["error"] = str(error)[:300]
        ds_client.put(entity)
        logger.info("[%s] Saved vibe discovery job (key=%s, status=%s)", user_id, job_key_name, status)
    except Exception as e:
        logger.warning("[%s] Failed to save vibe discovery job to Datastore: %s", user_id, e)


def get_vibe_discovery_notes(album_id):
    """Retrieves cached lite gatefold notes for a discovered album (APP-19B, 30d TTL)."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("VibeDiscoveryNotes", str(album_id))
        entity = ds_client.get(key)
        if not entity:
            return None
        updated_at = entity.get("updated_at")
        if updated_at:
            age = time.time() - updated_at.timestamp() if hasattr(updated_at, "timestamp") else 0
            if age > VIBE_DISCOVERY_NOTES_TTL:
                return None
        return str(entity.get("notes") or "") or None
    except Exception as e:
        logger.warning("Failed to read vibe discovery notes from Datastore: %s", e)
        return None


def save_vibe_discovery_notes(album_id, notes):
    """Stores lite gatefold notes for a discovered album (APP-19B, 30d TTL)."""
    try:
        ds_client = get_datastore_client()
        key = ds_client.key("VibeDiscoveryNotes", str(album_id))
        entity = datastore.Entity(key=key)
        entity["notes"] = str(notes)[:2000]
        entity["updated_at"] = datetime.datetime.now(datetime.timezone.utc)
        ds_client.put(entity)
        logger.info("Saved vibe discovery notes to Datastore (album_id=%s)", album_id)
    except Exception as e:
        logger.warning("Failed to save vibe discovery notes to Datastore: %s", e)


def get_pal_compatibility_from_datastore(current_user_id, pal_id, horizon):
    """Retrieves and decompresses pal compatibility payload from Cloud Datastore (INFRA-03c)."""
    try:
        ds_client = get_datastore_client()
        cache_key_name = f"{current_user_id}::{pal_id}::{horizon}"
        key = ds_client.key("PalCompatibilityCache", cache_key_name)
        entity = ds_client.get(key)
        if not entity:
            return None
        updated_at = entity.get("updated_at")
        if updated_at:
            age = time.time() - updated_at.timestamp() if hasattr(updated_at, "timestamp") else 0
            if age > DATASTORE_CACHE_TTL:
                return None
        raw_bytes = entity.get("compressed_payload")
        if not raw_bytes:
            return None
        return json.loads(gzip.decompress(raw_bytes).decode("utf-8"))
    except Exception as e:
        logger.warning("Failed to read pal compatibility from Datastore cache: %s", e)
        return None


def save_pal_compatibility_to_datastore(current_user_id, pal_id, horizon, data):
    """Serializes, gzips, and stores pal compatibility payload into Cloud Datastore (INFRA-03c)."""
    try:
        ds_client = get_datastore_client()
        cache_key_name = f"{current_user_id}::{pal_id}::{horizon}"
        key = ds_client.key("PalCompatibilityCache", cache_key_name)
        entity = datastore.Entity(key=key, exclude_from_indexes=["compressed_payload"])
        raw_json = json.dumps(data)
        compressed_bytes = gzip.compress(raw_json.encode("utf-8"))
        entity["compressed_payload"] = compressed_bytes
        entity["updated_at"] = datetime.datetime.now(datetime.timezone.utc)
        ds_client.put(entity)
    except Exception as e:
        logger.warning("Failed to save pal compatibility to Datastore cache: %s", e)


def get_analytics_from_datastore(user_id, range_param):
    """Retrieves and decompresses user analytics telemetry payload from Cloud Datastore (INFRA-03d)."""
    try:
        ds_client = get_datastore_client()
        cache_key_name = f"{user_id}::{range_param}"
        key = ds_client.key("UserAnalyticsCache", cache_key_name)
        entity = ds_client.get(key)
        if not entity:
            return None
        updated_at = entity.get("updated_at")
        if updated_at:
            age = time.time() - updated_at.timestamp() if hasattr(updated_at, "timestamp") else 0
            if age > DATASTORE_CACHE_TTL:
                return None
        raw_bytes = entity.get("compressed_payload")
        if not raw_bytes:
            return None
        return json.loads(gzip.decompress(raw_bytes).decode("utf-8"))
    except Exception as e:
        logger.warning("[%s] Failed to read analytics from Datastore cache: %s", user_id, e)
        return None


def save_analytics_to_datastore(user_id, range_param, data):
    """Serializes, gzips, and stores user analytics telemetry payload into Cloud Datastore (INFRA-03d)."""
    try:
        ds_client = get_datastore_client()
        cache_key_name = f"{user_id}::{range_param}"
        key = ds_client.key("UserAnalyticsCache", cache_key_name)
        entity = datastore.Entity(key=key, exclude_from_indexes=["compressed_payload"])
        raw_json = json.dumps(data)
        compressed_bytes = gzip.compress(raw_json.encode("utf-8"))
        entity["compressed_payload"] = compressed_bytes
        entity["updated_at"] = datetime.datetime.now(datetime.timezone.utc)
        ds_client.put(entity)
    except Exception as e:
        logger.warning("[%s] Failed to save analytics to Datastore cache: %s", user_id, e)
