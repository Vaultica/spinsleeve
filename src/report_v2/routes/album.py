"""
SpinSleeve APP-20 Album Page Blueprint (`routes/album.py`)
----------------------------------------------------------
Full-page gatefold at /album/<album_id> (spec §3.2). Server-rendered,
deep-linkable, dual entry: crate sleeve click → page, open-book icon → modal.
"""
import logging
from flask import Blueprint, render_template, session, abort

from app_config import ICON_A_SVG
from routes.auth import login_required

album_bp = Blueprint("album", __name__)


@album_bp.route("/api/album/player-token")
@album_bp.route("/beta/api/album/player-token")
@login_required
def api_player_token():
    """Access token for the Spotify Web Playback SDK (APP-08 turntable)."""
    from services.spotify import get_token_for_user
    token_info = get_token_for_user(session.get("user_id"), request)
    if not token_info or not token_info.get("access_token"):
        return {"status": "error", "message": "Spotify token unavailable"}, 401
    return {"status": "success", "access_token": token_info["access_token"]}


@album_bp.route("/api/album/play/<album_id>", methods=["PUT"])
@album_bp.route("/beta/api/album/play/<album_id>", methods=["PUT"])
@login_required
def api_album_play(album_id):
    """Starts full-length album playback on the SpinSleeve Connect device (APP-08)."""
    import requests as _requests
    from services.spotify import get_token_for_user
    token_info = get_token_for_user(session.get("user_id"), request)
    if not token_info or not token_info.get("access_token"):
        return {"status": "error", "message": "Spotify token unavailable"}, 401
    device_id = (request.get_json(silent=True) or {}).get("device_id") or request.args.get("device_id", "")
    res = _requests.put(
        "https://api.spotify.com/v1/me/player/play",
        params={"device_id": device_id} if device_id else {},
        headers={"Authorization": f"Bearer {token_info['access_token']}"},
        json={"context_uri": f"spotify:album:{album_id}"},
        timeout=8,
    )
    return ({"status": "success"} if res.status_code in (200, 202, 204)
            else ({"status": "error", "message": res.text[:200]}, res.status_code))


@album_bp.route("/api/album/<album_id>/plays")
@album_bp.route("/beta/api/album/<album_id>/plays")
def api_album_plays(album_id):
    """Async listening-history for the album page (slow scan, cached, never blocks render)."""
    from services.album import fetch_album_monthly_plays
    return fetch_album_monthly_plays(album_id)


@album_bp.route("/album/<album_id>")
@album_bp.route("/beta/album/<album_id>")
@login_required
def album_page(album_id):
    from services.album import fetch_album_page
    from services.catalog import fetch_album_tracks

    page = fetch_album_page(album_id, user_id=session.get("user_id"))
    if page.get("status") != "success":
        abort(404, description=page.get("message", "Album not found"))

    tracks = fetch_album_tracks(album_id, user_id=session.get("user_id"))
    sides = tracks.get("sides", {}) if tracks.get("status") == "success" else {}

    return render_template(
        "album.html",
        a=page,
        sides=sides,
        user=session,
        brand_icon=ICON_A_SVG,
    )
