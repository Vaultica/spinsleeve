#!/usr/bin/env python3
"""One-time backfill of stale canonical_album_key values (PR #22 follow-up).

Rows written before the mix-edition normalization fix (commit 4894303) carry
stored canonical keys with unstripped edition suffixes (e.g.
"hiroshi yoshimura::green (sfx version)"). The materialization SQL no longer
reads stored keys, but Datastore consumers and ad-hoc queries do, so stored
values should match compute_canonical_album_key().

Uses compute_canonical_album_key() extracted directly from
src/pipeline_v2/sync.py (single source of truth, no secret-fetching import).

Usage:
    python scripts/backfill_canonical_keys.py                # dry-run (default)
    python scripts/backfill_canonical_keys.py --execute      # batched write
    python scripts/backfill_canonical_keys.py --execute --invalidate-cache
"""

import argparse
import ast
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

PROJECT_ID = os.environ.get("GCP_PROJECT", "secret-compass-181513")
DATASET_V2 = "spotify_v2"
BATCH_SIZE = 200

TABLES = {
    "user_saved_albums": ("user_id", "album_id"),
    "playback_history": ("user_id", "track_uri"),
}


def load_key_function():
    """Extract compute_canonical_album_key + EDITION_BLACKLIST from sync.py via AST.

    Avoids importing pipeline_v2.sync, which fetches secrets at module import.
    """
    sync_path = os.path.join(os.path.dirname(__file__), "..", "src", "pipeline_v2", "sync.py")
    tree = ast.parse(open(sync_path).read())
    wanted = {"EDITION_BLACKLIST", "compute_canonical_album_key"}
    namespace = {"re": __import__("re")}
    extracted = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in wanted for t in node.targets
        ):
            code = ast.get_source_segment(open(sync_path).read(), node)
            exec(compile(code, sync_path, "exec"), namespace)
            extracted |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.FunctionDef) and node.name in wanted:
            code = ast.get_source_segment(open(sync_path).read(), node)
            exec(compile(code, sync_path, "exec"), namespace)
            extracted.add(node.name)
    missing = wanted - extracted
    if missing:
        raise RuntimeError(f"Could not extract from sync.py: {missing}")
    return namespace["compute_canonical_album_key"]


def fetch_rows(bq, table, id_cols):
    cols = ", ".join(id_cols + ["album_name", "artist_name", "canonical_album_key"])
    rows = list(bq.query(f"SELECT {cols} FROM `{PROJECT_ID}.{DATASET_V2}.{table}`").result())
    return [dict(r) for r in rows]


def build_fixes(rows, compute_key):
    fixes, unchanged, unfixable = [], 0, []
    for r in rows:
        correct = compute_key(r.get("artist_name"), r.get("album_name"))
        stored = r.get("canonical_album_key") or ""
        if not correct:
            if not stored:
                continue
            unfixable.append(r)
            continue
        if correct != stored:
            fixes.append({
                "user_id": r["user_id"],
                "row_id": r["track_uri"] if "track_uri" in r else r["album_id"],
                "stored_key": stored,
                "new_key": correct,
            })
        else:
            unchanged += 1
    return fixes, unchanged, unfixable


def apply_fixes(bq, table, id_col, fixes):
    for i in range(0, len(fixes), BATCH_SIZE):
        batch = fixes[i:i + BATCH_SIZE]
        sql = f"""
        UPDATE `{PROJECT_ID}.{DATASET_V2}.{table}` t
        SET canonical_album_key = k.new_key
        FROM UNNEST(@fixes) AS k
        WHERE t.user_id = k.user_id
          AND t.{id_col} = k.row_id
          AND IFNULL(t.canonical_album_key, '') != k.new_key
        """
        job = bq.query(
            sql,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ArrayQueryParameter(
                        "fixes",
                        "STRUCT<user_id STRING, row_id STRING, new_key STRING>",
                        [{"user_id": f["user_id"], "row_id": f["row_id"], "new_key": f["new_key"]} for f in batch],
                    )
                ]
            ),
        )
        job.result()
        print(f"  [{table}] batch {i // BATCH_SIZE + 1}: {job.num_dml_affected_rows} rows updated")


def invalidate_caches(user_ids):
    from google.cloud import datastore
    ds = datastore.Client(project=PROJECT_ID)
    for user_id in sorted(user_ids):
        ds.delete(ds.key("UserCatalogCache", user_id))
    print(f"Invalidated UserCatalogCache for {len(user_ids)} user(s).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Apply fixes (default: dry-run)")
    parser.add_argument("--invalidate-cache", action="store_true",
                        help="After --execute, delete UserCatalogCache entities for affected users")
    parser.add_argument("--skip-playback-history", action="store_true",
                        help="Only fix user_saved_albums")
    args = parser.parse_args()

    from google.cloud import bigquery
    bq = bigquery.Client(project=PROJECT_ID)
    compute_key = load_key_function()

    tables = dict(TABLES)
    if args.skip_playback_history:
        tables.pop("playback_history")

    total_fixes = 0
    affected_users = set()
    for table, id_cols in tables.items():
        print(f"=== {table} ===")
        rows = fetch_rows(bq, table, id_cols)
        fixes, unchanged, unfixable = build_fixes(rows, compute_key)
        id_col = id_cols[1]
        print(f"  scanned {len(rows)} rows: {len(fixes)} to fix, {unchanged} already correct, {len(unfixable)} unfixable")
        for f in fixes[:15]:
            stored = f["stored_key"] or "<empty>"
            print(f"    {stored}\n      -> {f['new_key']}")
        if len(fixes) > 15:
            print(f"    ... and {len(fixes) - 15} more")
        if not fixes:
            continue
        total_fixes += len(fixes)
        affected_users |= {f["user_id"] for f in fixes}
        if args.execute:
            apply_fixes(bq, table, id_col, fixes)
        else:
            print("  dry-run: no writes performed (pass --execute to apply)")

    print(f"\nTotal rows to fix: {total_fixes} across {len(affected_users)} user(s)")
    if args.execute and args.invalidate_cache and affected_users:
        invalidate_caches(affected_users)
    if not args.execute:
        print("Dry-run complete. Re-run with --execute to apply.")


if __name__ == "__main__":
    main()
