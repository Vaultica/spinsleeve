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


@album_bp.route("/api/album/<album_id>/narrative")
@album_bp.route("/beta/api/album/<album_id>/narrative")
@login_required
def api_album_narrative(album_id):
    """Golden narrative for the soft-nav gatefold overlay (crate data covers the rest)."""
    from services.album import fetch_album_narrative
    return fetch_album_narrative(album_id, user_id=session.get("user_id"))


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
