"""
SpinSleeve V2 Library & Crate Blueprint (`routes/crate.py`)
-----------------------------------------------------------
Encapsulates Flask Blueprint routes for the Virtual Record Crate / Library Explorer (`/`),
Unowned Crate ("You Should Save These") API, and 1-click album saving (`/api/save-album`).
"""
import datetime
import logging
import threading
import urllib.parse
import requests
from flask import Blueprint, render_template, request, jsonify, session
import spotipy

from app_config import PROJECT_ID, DATASET_V2, ICON_A_SVG, ICON_GATEFOLD_SVG, logger
from routes.auth import login_required
from services.bigquery import get_bigquery_client
from services.datastore import get_datastore_client
from services.spotify import get_token_for_user
from services.catalog import safe_int

crate_bp = Blueprint("crate", __name__)

_preview_cache = {}


@crate_bp.route("/api/turntable/token")
@crate_bp.route("/beta/api/turntable/token")
@login_required
def api_turntable_token():
    """Fresh Spotify access token for the Web Playback SDK (needs streaming scope)."""
    token_info = get_token_for_user(session["user_id"], request)
    if not token_info or not token_info.get("access_token"):
        return jsonify({"status": "error", "message": "No Spotify token available"}), 401
    return jsonify({"status": "success", "access_token": token_info["access_token"]})


@crate_bp.route("/api/turntable/play", methods=["POST"])
@crate_bp.route("/beta/api/turntable/play", methods=["POST"])
@login_required
def api_turntable_play():
    """Start full album playback on the SpinSleeve Turntable Connect device."""
    data = request.get_json(silent=True) or {}
    album_id = str(data.get("album_id", "")).strip()
    device_id = str(data.get("device_id", "")).strip()
    if not album_id or album_id.startswith(("mock_", "am_mock_")):
        return jsonify({"status": "error", "message": "No playable album id"}), 400
    token_info = get_token_for_user(session["user_id"], request)
    if not token_info or not token_info.get("access_token"):
        return jsonify({"status": "error", "message": "No Spotify token available"}), 401
    try:
        sp = spotipy.Spotify(auth=token_info["access_token"], requests_timeout=10)
        track_uri = str(data.get("track_uri", "")).strip()
        offset = {"uri": track_uri} if track_uri else None
        sp.start_playback(device_id=device_id, context_uri=f"spotify:album:{album_id}", offset=offset)
        return jsonify({"status": "success"})
    except spotipy.exceptions.SpotifyException as se:
        # 403 = Free tier or missing streaming scope; 404 = device not ready
        return jsonify({"status": "error", "message": se.http_status}), 502
    except Exception as e:
        logger.error("Turntable playback failed for %s: %s", album_id, e, exc_info=True)
        return jsonify({"status": "error", "message": "Playback failed"}), 502


@crate_bp.route("/api/turntable/devices", methods=["GET", "POST"])
@crate_bp.route("/beta/api/turntable/devices", methods=["GET", "POST"])
@login_required
def api_turntable_devices():
    """List active Spotify Connect devices and transfer playback between them (APP-08)."""
    token_info = get_token_for_user(session["user_id"], request)
    if not token_info or not token_info.get("access_token"):
        return jsonify({"status": "error", "message": "No Spotify token available"}), 401
    sp = spotipy.Spotify(auth=token_info["access_token"], requests_timeout=10)

    if request.method == "POST":
        device_id = str((request.get_json(silent=True) or {}).get("device_id", "")).strip()
        if not device_id:
            return jsonify({"status": "error", "message": "Missing device_id"}), 400
        try:
            sp.transfer_playback(device_id=device_id, force_play=True)
            return jsonify({"status": "success"})
        except spotipy.exceptions.SpotifyException as se:
            return jsonify({"status": "error", "message": se.http_status}), 502

    try:
        devices = [
            {"id": d["id"], "name": d["name"], "type": d.get("type", ""), "is_active": d.get("is_active", False)}
            for d in sp.devices().get("devices", []) if d.get("id")
        ]
        return jsonify({"status": "success", "devices": devices})
    except spotipy.exceptions.SpotifyException as se:
        return jsonify({"status": "error", "message": se.http_status}), 502


@crate_bp.route("/api/turntable/state")
@crate_bp.route("/beta/api/turntable/state")
@login_required
def api_turntable_state():
    """Currently-playing snapshot so the bar tracks progress on remote Connect devices (APP-08)."""
    token_info = get_token_for_user(session["user_id"], request)
    if not token_info or not token_info.get("access_token"):
        return jsonify({"status": "error", "message": "No Spotify token available"}), 401
    try:
        sp = spotipy.Spotify(auth=token_info["access_token"], requests_timeout=10)
        pb = sp.current_playback()
        if not pb or not pb.get("item"):
            return jsonify({"status": "success", "name": ""})
        item = pb["item"]
        images = (item.get("album") or {}).get("images") or [{}]
        return jsonify({
            "status": "success",
            "playing": bool(pb.get("is_playing")),
            "uri": item.get("uri", ""),
            "name": item.get("name", ""),
            "artist": ", ".join(a["name"] for a in item.get("artists", [])),
            "art": (images[-1] or {}).get("url", ""),
            "position_ms": pb.get("progress_ms") or 0,
            "duration_ms": item.get("duration_ms", 0)
        })
    except spotipy.exceptions.SpotifyException as se:
        return jsonify({"status": "error", "message": se.http_status}), 502


@crate_bp.route("/api/turntable/transport", methods=["POST"])
@crate_bp.route("/beta/api/turntable/transport", methods=["POST"])
@login_required
def api_turntable_transport():
    """Transport controls for remote Connect devices, where the Web Playback SDK can't reach (APP-08)."""
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    device_id = str(data.get("device_id", "")).strip() or None
    if action not in ("toggle", "next", "previous", "seek"):
        return jsonify({"status": "error", "message": "Unknown action"}), 400
    token_info = get_token_for_user(session["user_id"], request)
    if not token_info or not token_info.get("access_token"):
        return jsonify({"status": "error", "message": "No Spotify token available"}), 401
    try:
        sp = spotipy.Spotify(auth=token_info["access_token"], requests_timeout=10)
        if action == "toggle":
            pb = sp.current_playback()
            if pb and pb.get("is_playing"):
                sp.pause_playback(device_id=device_id)
            else:
                sp.start_playback(device_id=device_id)
        elif action == "next":
            sp.next_track(device_id=device_id)
        elif action == "seek":
            position_ms = int(data.get("position_ms") or 0)
            sp.seek_track(position_ms=position_ms, device_id=device_id)
        else:
            sp.previous_track(device_id=device_id)
        return jsonify({"status": "success"})
    except spotipy.exceptions.SpotifyException as se:
        return jsonify({"status": "error", "message": se.http_status}), 502


@crate_bp.route("/api/preview")
@crate_bp.route("/beta/api/preview")
def api_preview():
    """
    On-demand iTunes audio preview & Apple Music direct URL lookup.
    Cached in-memory to provide instantaneous repeated responses.
    """
    artist = request.args.get("artist", "").strip()
    album = request.args.get("album", "").strip()
    if not artist and not album:
        return jsonify({"status": "error", "message": "Missing artist or album"})

    key = f"{artist.lower()}::{album.lower()}"
    if key in _preview_cache:
        return jsonify(_preview_cache[key])

    term = f"{artist} {album}"
    try:
        res = requests.get(
            "https://itunes.apple.com/search",
            params={"term": term, "entity": "song", "limit": 1},
            timeout=3.5
        )
        data = res.json()
        if data.get("resultCount", 0) > 0:
            result = data["results"][0]
            am_url = result.get("collectionViewUrl") or result.get("trackViewUrl")
            payload = {
                "status": "success",
                "preview_url": result.get("previewUrl"),
                "apple_music_url": am_url,
                "track_name": result.get("trackName", "Preview Snippet")
            }
        else:
            payload = {
                "status": "not_found",
                "preview_url": None,
                "apple_music_url": f"https://music.apple.com/us/search?term={urllib.parse.quote(term)}",
                "track_name": None
            }
    except Exception as e:
        payload = {
            "status": "error",
            "message": str(e),
            "preview_url": None,
            "apple_music_url": f"https://music.apple.com/us/search?term={urllib.parse.quote(term)}",
            "track_name": None
        }

    _preview_cache[key] = payload
    return jsonify(payload)


@crate_bp.route("/api/album/<album_id>/tracks")
@crate_bp.route("/beta/api/album/<album_id>/tracks")
def api_album_tracks(album_id):
    """API endpoint to fetch 12" gatefold tracklisting and Side A/B splits (APP-01)."""
    from services.catalog import fetch_album_tracks
    user_id = session.get("user_id")
    result = fetch_album_tracks(album_id, user_id=user_id)
    return jsonify(result)


@crate_bp.route("/api/unowned-albums")
@crate_bp.route("/beta/api/unowned-albums")
@login_required
def api_unowned_albums():
    """API endpoint to fetch unowned albums by time horizon (APP-07)."""
    user_id = session.get("user_id")
    horizon = request.args.get("horizon", "30d")
    from app import fetch_unowned_album_data
    unowned = fetch_unowned_album_data(user_id, horizon=horizon)
    return jsonify({"status": "success", "unowned": unowned, "horizon": horizon})


@crate_bp.route("/api/save-album", methods=["POST"])
@crate_bp.route("/beta/api/save-album", methods=["POST"])
@login_required
def api_save_album():
    """Saves an unowned album to Spotify saved albums and inserts into BigQuery / clears cache (APP-07)."""
    data = request.get_json(silent=True) or {}
    album_id = str(data.get("album_id", "")).strip()
    album_name = str(data.get("album_name", "")).strip()
    artist_name = str(data.get("artist_name", "")).strip()

    user_id = session.get("user_id")
    token_info = get_token_for_user(user_id, request)
    if not token_info:
        return jsonify({"status": "error", "message": "Not authorized with Spotify"}), 401

    try:
        sp = spotipy.Spotify(auth=token_info.get("access_token"), requests_timeout=15)
        if not album_id or album_id == "None":
            if not album_name:
                return jsonify({"status": "error", "message": "Missing album_id or album_name"}), 400
            search_res = sp.search(q=f"album:{album_name} artist:{artist_name}", type="album", limit=1)
            albums_found = search_res.get("albums", {}).get("items", [])
            if not albums_found:
                search_res = sp.search(q=f"{album_name} {artist_name}", type="album", limit=1)
                albums_found = search_res.get("albums", {}).get("items", [])
            if albums_found:
                album_id = albums_found[0]["id"]
            else:
                return jsonify({"status": "error", "message": f"Could not locate '{album_name}' by '{artist_name}' on Spotify"}), 404

        sp.current_user_saved_albums_add(albums=[album_id])

        client = get_bigquery_client()
        album_meta = sp.album(album_id)
        image_url = album_meta["images"][0]["url"] if album_meta.get("images") else ""
        artists = album_meta.get("artists", [])
        artist_name = artists[0]["name"] if artists else "Unknown Artist"
        artist_id = artists[0]["id"] if artists else ""
        rel_date = album_meta.get("release_date", "")
        rel_year = rel_date[:4] if rel_date else ""

        row_to_insert = [{
            "user_id": user_id,
            "album_id": album_id,
            "album_name": album_meta.get("name", "Unknown Album"),
            "artist_id": artist_id,
            "artist_name": artist_name,
            "added_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "release_date": rel_date,
            "release_year": rel_year,
            "tracks_total": album_meta.get("total_tracks", 0),
            "album_type": album_meta.get("album_type", "album"),
            "label": album_meta.get("label", ""),
            "image_url": image_url,
            "genres": ""
        }]
        table_ref = f"{PROJECT_ID}.{DATASET_V2}.user_saved_albums"
        errors = client.insert_rows_json(table_ref, row_to_insert)
        if errors:
            logger.error("Error inserting saved album into BQ for %s: %s", user_id, errors)

        from app import _user_album_cache, _user_album_cache_time
        if user_id in _user_album_cache:
            del _user_album_cache[user_id]
        if user_id in _user_album_cache_time:
            del _user_album_cache_time[user_id]
        try:
            ds_client = get_datastore_client()
            ds_client.delete(ds_client.key("UserCatalogCache", user_id))
        except Exception:
            pass

        return jsonify({
            "status": "success",
            "album_id": album_id,
            "image_url": image_url,
            "message": f"Successfully saved '{album_meta.get('name')}' to your library!"
        })
    except Exception as e:
        logger.error("Error saving album %s: %s", album_id, e, exc_info=True)
        return jsonify({"status": "error", "message": str(e)}), 500


@crate_bp.route("/api/crate/warm")
@crate_bp.route("/beta/api/crate/warm")
@login_required
def api_crate_warm():
    """Fire-and-forget cache warmup fired on app open: primes the user catalog
    (in-process + Datastore chain) and the vibe engine so the first dig is not cold."""
    user_id = session.get("user_id")

    def _warm():
        try:
            from services.catalog import fetch_user_album_data
            fetch_user_album_data(user_id)
        except Exception as e:
            logger.debug("[%s] Warmup catalog fetch skipped: %s", user_id, e)
        try:
            from services.vibe_search import warmup_vibe_engine
            warmup_vibe_engine()
        except Exception as e:
            logger.debug("[%s] Warmup vibe engine skipped: %s", user_id, e)

    threading.Thread(target=_warm, name="crate-warmup", daemon=True).start()
    return jsonify({"status": "warming"})


@crate_bp.route("/api/crate/vibe-search")
@crate_bp.route("/beta/api/crate/vibe-search")
@login_required
def api_vibe_search():
    """Natural Language 'Vibe Digger' semantic search across user crate (APP-19, LLM-upgraded).

    Optional params: `provider` (auto|mistral|gemini|heuristic) and `mode`
    (compiler|rerank). All orchestration, caching, and LLM fallback logic lives in
    services/vibe_llm.py; this handler stays HTTP-only per blueprint invariants.
    """
    user_id = session.get("user_id")
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"query": "", "detected_intent": None, "results_count": 0, "results": []})

    limit = min(safe_int(request.args.get("limit", 15), 15), 50)
    scope = request.args.get("scope", "saved")
    horizon = request.args.get("horizon", "all_time")
    provider = request.args.get("provider", "auto")
    mode = request.args.get("mode")

    from services.vibe_llm import llm_vibe_search
    payload = llm_vibe_search(
        user_id, query, scope=scope, horizon=horizon,
        provider=provider, mode=mode, top_k=limit
    )
    return jsonify(payload)


@crate_bp.route("/api/crate/vibe-discovery")
@crate_bp.route("/beta/api/crate/vibe-discovery")
@login_required
def api_vibe_discovery():
    """Out-of-crate Vibe Discovery search ('Beyond the Crate' 🔭, APP-19B).

    Thin route: 200 with payload, or 202 {job_id} while a pre-warm job is in flight (client polls <= 8s).
    """
    user_id = session.get("user_id")
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"query": "", "results_count": 0, "results": []})

    limit = min(safe_int(request.args.get("limit", 12), 12), 20)
    provider = request.args.get("provider", "auto")
    rerank = safe_int(request.args.get("rerank", 0), 0)

    from services.vibe_discovery import vibe_discovery_search
    payload = vibe_discovery_search(user_id, query, provider=provider, rerank=rerank, limit=limit)
    if payload.get("pending"):
        return jsonify(payload), 202
    return jsonify(payload)


@crate_bp.route("/api/crate/vibe-discovery/notes")
@crate_bp.route("/beta/api/crate/vibe-discovery/notes")
@login_required
def api_vibe_discovery_notes():
    """Lite gatefold LLM notes for a discovered album (APP-19B section 8 v1); cached 30d in Datastore."""
    user_id = session.get("user_id")
    album_id = request.args.get("album_id", "").strip()
    if not album_id:
        return jsonify({"album_id": "", "notes": None})

    album_name = request.args.get("album_name", "").strip()
    artist_name = request.args.get("artist_name", "").strip()
    provider = request.args.get("provider", "auto")

    from services.vibe_discovery import get_discovery_notes
    return jsonify(get_discovery_notes(album_id, album_name, artist_name, provider=provider))


@crate_bp.route("/")
@crate_bp.route("/beta")
@crate_bp.route("/beta/")
def beta_index():
    if "user_id" not in session:
        from services.catalog import fetch_landing_showcase_albums
        showcase_albums = fetch_landing_showcase_albums()
        return render_template('landing.html', brand_icon=ICON_A_SVG, showcase_albums=showcase_albums)

    user_id = session["user_id"]
    force_refresh = request.args.get("refresh") in ("1", "true") or request.args.get("clear_cache") in ("1", "true")
    if force_refresh:
        try:
            ds_client = get_datastore_client()
            ds_client.delete(ds_client.key("UserCatalogCache", user_id))
        except Exception:
            pass
    from services.catalog import fetch_user_album_data, fetch_unowned_album_data
    data = fetch_user_album_data(user_id, force_refresh=force_refresh)
    unowned_albums = fetch_unowned_album_data(user_id)
    initial_tab = request.args.get("tab", "saved")

    is_beta = request.path.startswith("/beta")
    albums = data["albums"]
    # Defensive filter: strictly purge any mock albums
    albums = [
        a for a in albums
        if not (
            str(a.get("album_id", "")).startswith("am_mock_")
            or str(a.get("album_id", "")).startswith("mock_")
            or a.get("is_mock") is True
        )
    ]

    return render_template(
        'explorer.html',
        albums=albums,
        unowned_albums=unowned_albums,
        top_genres=data["top_genres"],
        kpis=data.get("kpis", {}),
        user=session,
        brand_icon=ICON_A_SVG,
        gatefold_icon=ICON_GATEFOLD_SVG,
        initial_tab=initial_tab
    )


@crate_bp.route("/recommend")
@crate_bp.route("/beta/recommend")
@login_required
def beta_recommend():
    user_id = session["user_id"]
    force_refresh = request.args.get("refresh") in ("1", "true")
    from services.catalog import fetch_user_album_data, fetch_unowned_album_data
    data = fetch_user_album_data(user_id, force_refresh=force_refresh)
    unowned_albums = fetch_unowned_album_data(user_id)

    is_beta = request.path.startswith("/beta")
    albums = data["albums"]
    albums = [
        a for a in albums
        if not (
            str(a.get("album_id", "")).startswith("am_mock_")
            or str(a.get("album_id", "")).startswith("mock_")
            or a.get("is_mock") is True
        )
    ]

    return render_template(
        'explorer.html',
        albums=albums,
        unowned_albums=unowned_albums,
        top_genres=data["top_genres"],
        kpis=data.get("kpis", {}),
        user=session,
        brand_icon=ICON_A_SVG,
        gatefold_icon=ICON_GATEFOLD_SVG,
        initial_tab="digger"
    )


@crate_bp.route("/beta/clean-explore")
@login_required
def clean_explore_hub():
    """Design exploration hub linking to clean prototypes."""
    return render_template('clean_hub.html', user=session)


@crate_bp.route("/beta/clean-explore/spotify")
@login_required
def clean_explore_spotify():
    """Option A: Spotify Modern Native clean library prototype."""
    user_id = session["user_id"]
    from services.catalog import fetch_user_album_data
    data = fetch_user_album_data(user_id)
    return render_template('clean_spotify.html', albums=data["albums"], user=session)


@crate_bp.route("/beta/clean-explore/glass")
@login_required
def clean_explore_glass():
    """Option B: Audiophile Glass clean library prototype."""
    user_id = session["user_id"]
    from services.catalog import fetch_user_album_data
    data = fetch_user_album_data(user_id)
    return render_template('clean_glass.html', albums=data["albums"], user=session)


@crate_bp.route("/beta/clean-explore/bento")
@login_required
def clean_explore_bento():
    """Option C: Bento Editorial clean library prototype."""
    user_id = session["user_id"]
    from services.catalog import fetch_user_album_data
    data = fetch_user_album_data(user_id)
    return render_template('clean_bento.html', albums=data["albums"], user=session)
