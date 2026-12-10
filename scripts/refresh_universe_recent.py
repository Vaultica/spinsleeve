#!/usr/bin/env python3
"""
SpinSleeve APP-23 — Universe freshness refresh (Spotify-only, manual)
=====================================================================
Refreshes the beyond-crate universe with RECENT releases from artists it
already knows. No Last.fm (breadth expansion is a separate, occasional job):
for each unique artist in the universe, pull their latest albums from
Spotify, keep anything newer than --years, remaster-collapse, dedupe,
re-embed everything with MiniLM and ship the paired data assets.

~1 Spotify request per artist (~1.5k artists => ~13 min at the default 2 rps).
Checkpointed per run: re-running only fetches artists missing from the
checkpoint, so an interrupted run resumes for free.

Usage:
  .venv/bin/python3 scripts/refresh_universe_recent.py                # 2-year window
  .venv/bin/python3 scripts/refresh_universe_recent.py --years 3
  .venv/bin/python3 scripts/refresh_universe_recent.py --dry-run      # no ship
"""
import os
import re
import sys
import json
import time
import argparse

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2")))

OUT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "report_v2", "data"))
CATALOG = os.path.join(OUT_DIR, "universe_catalog.json")
CKPT = os.path.join(os.path.dirname(__file__), ".cache_universe", "refresh_recent.json")

NOISE_RE = re.compile(r"\((?:[^()]*(?:remaster|deluxe|expanded|edition|version|anniversary|bonus|"
                      r"mono|stereo|remixed)[^()]*)\)|\[(?:[^\[\]]*(?:remaster|deluxe|expanded|"
                      r"edition|version|anniversary|bonus|mono|stereo|remixed)[^\[\]]*)\]", re.I)


def collapse_name(name: str) -> str:
    return NOISE_RE.sub("", str(name)).strip().lower()


def era_for(year: int) -> str:
    if not year:
        return ""
    return f"{(year // 10) * 10}s"


def parse_year(release_date: str):
    m = re.match(r"(\d{4})", str(release_date or ""))
    return int(m.group(1)) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=2, help="keep albums released within N years")
    ap.add_argument("--rate", type=float, default=2.0, help="Spotify requests per second")
    ap.add_argument("--dry-run", action="store_true", help="report findings, do not ship")
    args = ap.parse_args()

    with open(CATALOG, encoding="utf-8") as f:
        existing = json.load(f)
    known_keys = {a["key"] for a in existing}
    # artist_id -> {family, artist_genres} from what the universe already knows
    artists = {}
    for a in existing:
        aid = a.get("artist_id")
        if not aid:
            continue
        rec = artists.setdefault(aid, {"family": "", "artist_genres": [], "name": a["album_artist_name"]})
        if not rec["family"] and a.get("family"):
            rec["family"] = a["family"]
        if not rec["artist_genres"] and a.get("artist_genres"):
            rec["artist_genres"] = a["artist_genres"]
    print(f"Universe: {len(existing)} albums, {len(artists)} unique artists")

    cutoff = time.gmtime().tm_year - args.years
    ckpt_state = {"albums": [], "done_artists": []}
    if os.path.exists(CKPT):
        with open(CKPT, encoding="utf-8") as f:
            ckpt_state = json.load(f)
    done = set(ckpt_state["done_artists"])
    pending = [aid for aid in artists if aid not in done]
    print(f"Resuming: {len(done)} artists already fetched, {len(pending)} to go (cutoff {cutoff})")

    from eval_vibe_discovery import build_spotify_client
    sp = build_spotify_client()
    req_n = 0

    def pace(n: int = 1) -> None:
        nonlocal req_n
        req_n += n
        time.sleep(1.0 / args.rate * n)

    def save_ckpt():
        os.makedirs(os.path.dirname(CKPT), exist_ok=True)
        with open(CKPT, "w", encoding="utf-8") as f:
            json.dump(ckpt_state, f, ensure_ascii=False)

    new_albums = ckpt_state["albums"]
    t0 = time.monotonic()
    for i, aid in enumerate(pending):
        meta = artists[aid]
        try:
            pace()
            resp = sp.artist_albums(aid, album_type="album", limit=50)
            recent = []
            for alb in resp.get("items", []):
                y = parse_year(alb.get("release_date"))
                if y is None or y < cutoff:
                    # artist_albums is reverse-chronological: past the window, stop
                    break
                recent.append(alb)
            for alb in recent:
                key_artist = meta["name"].strip().lower()
                base = collapse_name(alb.get("name", ""))
                if not base or f"{key_artist}::{base}" in known_keys:
                    continue
                y = parse_year(alb.get("release_date"))
                imgs = alb.get("images") or [{}]
                new_albums.append({
                    "key": f"{key_artist}::{base}",
                    "album_id": alb.get("id", ""),
                    "album_name": alb.get("name", ""),
                    "album_artist_name": meta["name"],
                    "album_image_url": imgs[0].get("url", ""),
                    "album_url": f"https://open.spotify.com/album/{alb.get('id', '')}",
                    "release_year": y,
                    "release_date": alb.get("release_date", ""),
                    "label": (alb.get("label") or "") if "label" in alb else "",
                    "album_type": alb.get("album_type", ""),
                    "artist_id": aid,
                    "artist_genres": meta["artist_genres"],
                    "source": "refresh_recent_v1",
                    "family": meta["family"],
                    "era": era_for(y),
                    "macro_genre": "",
                    "derived_moods": "",
                })
                known_keys.add(f"{key_artist}::{base}")
            ckpt_state["done_artists"].append(aid)
        except Exception as e:
            print(f"  [{meta['name']}] failed: {type(e).__name__}: {e} (will retry next run)")
        if (i + 1) % 100 == 0:
            save_ckpt()
            print(f"  {i + 1}/{len(pending)} artists, {len(new_albums)} new albums so far "
                  f"({time.monotonic() - t0:.0f}s)")
    save_ckpt()

    print(f"{len(new_albums)} new recent albums from {req_n} requests "
          f"({time.monotonic() - t0:.0f}s)")
    if args.dry_run or not new_albums:
        print("Dry run / nothing new — not shipping.")
        return

    # ship: existing + new, re-embed everything (same text recipe as the build script)
    albums = existing + new_albums
    from sentence_transformers import SentenceTransformer
    import numpy as np
    model = SentenceTransformer("all-MiniLM-L6-v2")
    texts = [
        " ; ".join(filter(None, [
            a.get("album_artist_name") or a.get("artist_name"), a.get("album_name"),
            f"({a.get('release_year') or ''})" if a.get("release_year") else "",
            a.get("family"), a.get("era"),
            ", ".join(a.get("artist_genres") or []),
        ]))
        for a in albums
    ]
    matrix = model.encode(texts, batch_size=64, show_progress_bar=True,
                          normalize_embeddings=True).astype("float32")
    np.save(os.path.join(OUT_DIR, "universe_embeddings.npy"), matrix)
    with open(CATALOG, "w", encoding="utf-8") as f:
        json.dump(albums, f, ensure_ascii=False)
    print(f"Shipped {len(albums)} albums, matrix {list(matrix.shape)} -> {OUT_DIR}")
    print("Clearing refresh checkpoint (shipped state is the new baseline)")
    os.remove(CKPT)


if __name__ == "__main__":
    main()
