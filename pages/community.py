"""
pages/community.py — Community User mode for PawTemp MVP.
Enhanced with two-layer photo verification:
  1. EXIF GPS extraction (Pillow)
  2. OSM reverse geocoding city match (requests + Nominatim)
"""
import io
import os
from datetime import datetime

import requests
import streamlit as st
from PIL import Image, ExifTags

from services.weather_service import get_weather_for_location
from services.risk_engine import compute_community_heat_score
from services.citizen_task_engine import select_task, get_best_task_time
from services.storage_service import log_task_completion, get_total_points, get_streak_days
from components.styles import RISK_COLORS, RISK_BG
from components.ui import (
    render_page_header,
    render_section_label,
    render_weather_metric,
    render_error_banner,
)


# ── LAYER 1: EXIF GPS EXTRACTION ─────────────────────────────────────────────

def _dms_to_decimal(dms_tuple) -> float:
    """
    Convert a Pillow EXIF DMS tuple to decimal degrees.
    Each element may be an IFDRational object or a (numerator, denominator) tuple.
    Formula: decimal = degrees + (minutes / 60) + (seconds / 3600)
    """
    def to_float(val) -> float:
        try:
            return float(val)
        except TypeError:
            num, den = val
            return num / den if den != 0 else 0.0

    degrees = to_float(dms_tuple[0])
    minutes = to_float(dms_tuple[1])
    seconds = to_float(dms_tuple[2])
    return degrees + (minutes / 60) + (seconds / 3600)


def _extract_gps_coordinates(image_bytes: bytes) -> tuple | None:
    """
    Parse EXIF data from image bytes.
    Returns (latitude, longitude) in decimal degrees, or None if GPS is absent.
    """
    try:
        img = Image.open(io.BytesIO(image_bytes))
        exif_data = img._getexif()
        if exif_data is None:
            return None

        named_exif = {
            ExifTags.TAGS.get(tag_id, tag_id): value
            for tag_id, value in exif_data.items()
        }
        gps_info = named_exif.get("GPSInfo")
        if not gps_info:
            return None

        # GPS IFD tags: 1=LatRef, 2=Latitude, 3=LonRef, 4=Longitude
        if not (2 in gps_info and 4 in gps_info):
            return None

        lat = _dms_to_decimal(gps_info[2])
        lon = _dms_to_decimal(gps_info[4])

        # Apply hemisphere reference flags
        if gps_info.get(1, "N") == "S":
            lat = -lat
        if gps_info.get(3, "E") == "W":
            lon = -lon

        return lat, lon

    except Exception:
        return None


# ── LAYER 2: OSM REVERSE GEOCODING VALIDATION ────────────────────────────────

def _verify_location_with_osm(lat: float, lon: float, expected_city: str) -> tuple:
    """
    Call Nominatim reverse geocoding and check whether the returned address
    matches the user-supplied location string.

    Handles flexible inputs like "Pune, Maharashtra" by splitting on commas 
    and testing each part independently against all OSM address fields.
    """
    url = "https://nominatim.openstreetmap.org/reverse"
    params = {
        "lat": lat,
        "lon": lon,
        "format": "json",
        "zoom": 10,
        "addressdetails": 1,
    }
    headers = {"User-Agent": "PawTemp-MVP/1.0 (pawtemp-app)"}

    try:
        resp = requests.get(url, params=params, headers=headers, timeout=8)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return False, "OSM lookup failed (network error)"

    address = data.get("address", {})

    # 1. Collect all address fields Nominatim may use for identification
    osm_place_candidates = [
        address.get("city", "").strip().lower(),
        address.get("town", "").strip().lower(),
        address.get("village", "").strip().lower(),
        address.get("suburb", "").strip().lower(),
        address.get("county", "").strip().lower(),
        address.get("state_district", "").strip().lower(),
        address.get("state", "").strip().lower(),
        address.get("country", "").strip().lower(),
    ]
    osm_place_candidates = [p for p in osm_place_candidates if p]

    # 2. Get original casing for UI display
    display_keys = ["city", "town", "village", "suburb", "county", "state_district"]
    detected_place = next(
        (address[k] for k in display_keys if address.get(k)), "Unknown location"
    )

    # 3. Handle the comma exception: Split "Pune, Maharashtra" -> ["pune", "maharashtra"]
    query_parts = [part.strip().lower() for part in expected_city.split(",") if part.strip()]

    # 4. A match occurs if ANY part of user input matches ANY part of the map data
    matched = any(
        query_part in osm_candidate
        for query_part in query_parts
        for osm_candidate in osm_place_candidates
    )

    return matched, detected_place


# ── VERIFICATION ORCHESTRATOR ─────────────────────────────────────────────────

def _run_photo_verification(image_bytes: bytes, expected_city: str) -> dict:
    """
    Run both verification layers. Returns a result dict:
        {
          "has_gps": bool,
          "coordinates": (lat, lon) | None,
          "location_matched": bool,
          "detected_place": str,
          "passed": bool,   # True only when both layers pass
        }
    """
    result = {
        "has_gps": False,
        "coordinates": None,
        "location_matched": False,
        "detected_place": "",
        "passed": False,
    }

    coords = _extract_gps_coordinates(image_bytes)
    if coords is None:
        return result                       # Layer 1 failed — stop early

    result["has_gps"] = True
    result["coordinates"] = coords

    matched, detected_place = _verify_location_with_osm(coords[0], coords[1], expected_city)
    result["location_matched"] = matched
    result["detected_place"] = detected_place
    result["passed"] = matched

    return result


# ── UI FEEDBACK RENDERER ──────────────────────────────────────────────────────

def _render_verification_result(v: dict, expected_city: str):
    """Render styled inline feedback for the two-layer verification result."""

    # Layer 1: EXIF check result
    if not v["has_gps"]:
        st.markdown(
            """
            <div style="background:rgba(239,68,68,0.10);border:1px solid rgba(239,68,68,0.30);
                 border-radius:10px;padding:10px 16px;display:flex;align-items:center;
                 gap:10px;margin-top:8px;">
                <span style="font-size:1.1rem;">❌</span>
                <div>
                    <div style="color:#f87171;font-size:0.88rem;font-weight:600;">
                        No Geotag Found
                    </div>
                    <div style="color:#94a3b8;font-size:0.80rem;margin-top:2px;">
                        Please enable GPS on your camera app before taking the photo.
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        return

    # Layer 1 passed — show coordinates
    lat, lon = v["coordinates"]
    st.markdown(
        f"""
        <div style="background:rgba(34,197,94,0.08);border:1px solid rgba(34,197,94,0.25);
             border-radius:10px;padding:10px 16px;display:flex;align-items:center;
             gap:10px;margin-top:8px;">
            <span style="font-size:1.1rem;">✅</span>
            <div>
                <div style="color:#4ade80;font-size:0.88rem;font-weight:600;">
                    GPS Metadata Detected
                </div>
                <div style="color:#94a3b8;font-size:0.79rem;margin-top:2px;">
                    Coordinates: {lat:.5f}°, {lon:.5f}°
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Layer 2: OSM city match result
    if v["location_matched"]:
        st.markdown(
            f"""
            <div style="background:rgba(34,197,94,0.08);border:1px solid rgba(34,197,94,0.25);
                 border-radius:10px;padding:10px 16px;display:flex;align-items:center;
                 gap:10px;margin-top:8px;">
                <span style="font-size:1.1rem;">✅</span>
                <div>
                    <div style="color:#4ade80;font-size:0.88rem;font-weight:600;">
                        Location Verified — Photo matches "{v['detected_place']}"
                    </div>
                    <div style="color:#94a3b8;font-size:0.79rem;margin-top:2px;">
                        Confirmed via OpenStreetMap reverse geocoding.
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        detected_label = v["detected_place"] or "an unrecognized location"
        st.markdown(
            f"""
            <div style="background:rgba(239,68,68,0.10);border:1px solid rgba(239,68,68,0.30);
                 border-radius:10px;padding:10px 16px;display:flex;align-items:center;
                 gap:10px;margin-top:8px;">
                <span style="font-size:1.1rem;">❌</span>
                <div>
                    <div style="color:#f87171;font-size:0.88rem;font-weight:600;">
                        Location Mismatch
                    </div>
                    <div style="color:#94a3b8;font-size:0.79rem;margin-top:2px;">
                        Photo is from <strong style="color:#cbd5e1;">{detected_label}</strong>,
                        but your task location is
                        <strong style="color:#cbd5e1;">{expected_city}</strong>.
                        Please submit a photo taken in your registered city.
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )


# ── UNCHANGED RENDER HELPERS ──────────────────────────────────────────────────

def _render_heat_badge(level: str, score: float):
    color = RISK_COLORS.get(level, "#94a3b8")
    bg = RISK_BG.get(level, "rgba(148,163,184,0.1)")
    icons = {"Low": "🟢", "Moderate": "🟡", "High": "🟠", "Critical": "🔴"}
    icon = icons.get(level, "⚪")
    st.markdown(
        f"""
        <div style="background:{bg};border:1px solid {color}40;border-radius:12px;
             padding:14px 20px;display:inline-flex;align-items:center;gap:12px;margin-bottom:16px;">
            <span style="font-size:1.6rem;">{icon}</span>
            <div>
                <div style="font-size:0.68rem;text-transform:uppercase;letter-spacing:0.1em;
                     color:#64748b;font-weight:600;">Community Heat Level</div>
                <div style="font-size:1.3rem;font-weight:700;color:{color};line-height:1.1;">
                    {level} <span style="font-size:0.85rem;font-weight:400;color:#64748b;">
                    ({score:.0f}/100)</span>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_task_card(task: dict, best_time: str):
    st.markdown(
        f"""
        <div class="task-card">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;
                 margin-bottom:14px;flex-wrap:wrap;gap:8px;">
                <div style="font-size:0.68rem;text-transform:uppercase;letter-spacing:0.12em;
                     color:#63b3ed;font-weight:600;">TODAY'S TASK</div>
                <span class="points-badge">+{task.get('points', 10)} pts &nbsp;·&nbsp;
                    ⏱ {task.get('effort', '1 min')}</span>
            </div>
            <div style="font-size:1.1rem;font-weight:600;color:#f1f5f9;
                 line-height:1.5;margin-bottom:10px;">
                {task.get('task', '')}
            </div>
            <div style="font-size:0.85rem;color:#94a3b8;line-height:1.6;margin-bottom:14px;">
                <strong style="color:#64748b;">Why it matters:</strong>
                {task.get('why', '')}
            </div>
            <div style="font-size:0.82rem;color:#63b3ed;border-top:1px solid rgba(255,255,255,0.06);
                 padding-top:12px;margin-top:4px;">
                {best_time}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_stats(points: int, streak: int):
    c1, c2 = st.columns(2)
    with c1:
        st.markdown(
            f"""<div class="metric-card"><div style="font-size:1.2rem;">⭐</div>
            <div class="metric-value">{points}</div><div class="metric-label">Total Points</div></div>""",
            unsafe_allow_html=True,
        )
    with c2:
        st.markdown(
            f"""<div class="metric-card"><div style="font-size:1.2rem;">🔥</div>
            <div class="metric-value">{streak}</div><div class="metric-label">Day Streak</div></div>""",
            unsafe_allow_html=True,
        )


# ── MAIN PAGE ─────────────────────────────────────────────────────────────────

def render():
    render_page_header(
        title="Community",
        subtitle="One small action a day makes a real difference for animals in your city.",
        icon="🤝",
    )

    col_input, col_main = st.columns([1, 2], gap="large")

    with col_input:
        render_section_label("📍 YOUR LOCATION")
        location = st.text_input("City / Area", placeholder="e.g. Pune", key="comm_location")
        fetch = st.button("🌤️ Get Today's Task", use_container_width=True)

        render_section_label("🏆 YOUR IMPACT")
        _render_stats(get_total_points(), get_streak_days())

    if fetch and location.strip():
        with col_main:
            with st.spinner("Fetching conditions..."):
                weather_data = get_weather_for_location(location.strip())
                if "error" not in weather_data:
                    current = weather_data["current"]
                    heat_data = compute_community_heat_score(current)
                    st.session_state["comm_data"] = {
                        "current": current,
                        "location_display": weather_data["location"]["display"],
                        "heat_level": heat_data["level"],
                        "heat_score": heat_data["score"],
                        "task": select_task(heat_data["level"]),
                        "best_time": get_best_task_time(datetime.now().hour),
                        "location_raw": location.strip(),
                        "completed": False,
                    }
                else:
                    render_error_banner(weather_data["error"])

    comm = st.session_state.get("comm_data")

    with col_main:
        if not comm:
            return

        # ── Weather conditions (unchanged) ────────────────────────────────────
        render_section_label(f"🌡️ {comm['location_display'].upper()}")
        w_cols = st.columns(4)
        with w_cols[0]: render_weather_metric("Temp", f"{comm['current']['temperature']}", "°C")
        with w_cols[1]: render_weather_metric("Feels", f"{comm['current']['apparent_temperature']}", "°C")
        with w_cols[2]: render_weather_metric("Humidity", f"{comm['current']['humidity']}", "%")
        with w_cols[3]: render_weather_metric("UV", f"{comm['current'].get('uv_index', 0)}", "")

        st.markdown("<div style='margin-top:16px;'></div>", unsafe_allow_html=True)
        _render_heat_badge(comm["heat_level"], comm["heat_score"])
        _render_task_card(comm["task"], comm["best_time"])

        # ── TWO-LAYER PROOF OF ACTION FLOW ────────────────────────────────────
        if not comm.get("completed"):
            st.markdown("---")
            render_section_label("📸 PROOF OF ACTION")

            method = st.radio("Choose source:", ["Click Photo", "Gallery"], horizontal=True)

            img_bytes = None
            filename = "proof.jpg"

            if method == "Click Photo":
                cam_file = st.camera_input("Take photo")
                if cam_file:
                    img_bytes = cam_file.getvalue()
            else:
                gal_file = st.file_uploader(
                    "Upload photo from gallery", type=["jpg", "jpeg", "png"]
                )
                if gal_file:
                    img_bytes = gal_file.getvalue()
                    filename = gal_file.name

            # Run both verification layers whenever an image is present
            verification = {"passed": False}

            if img_bytes:
                with st.spinner("Verifying photo location…"):
                    verification = _run_photo_verification(img_bytes, comm["location_raw"])
                _render_verification_result(verification, comm["location_raw"])
            else:
                st.info(
                    "Upload or take a geotagged photo to verify your action. "
                    "Make sure GPS is enabled on your camera app."
                )

            st.markdown("<div style='margin-top:12px;'></div>", unsafe_allow_html=True)

            # Button only unlocks when both verification layers pass
            if st.button(
                "✨ Mark as Complete",
                use_container_width=True,
                disabled=not verification["passed"],
            ):
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                save_path = os.path.join("uploads", "community", f"{ts}_{filename}")
                os.makedirs(os.path.dirname(save_path), exist_ok=True)

                with open(save_path, "wb") as f:
                    f.write(img_bytes)

                log_task_completion(
                    task_id=comm["task"].get("id"),
                    task_text=comm["task"].get("task"),
                    points=comm["task"].get("points", 10),
                    location=comm["location_raw"],
                    image_path=save_path,
                )
                st.session_state["comm_data"]["completed"] = True
                st.rerun()

        else:
            st.success(f"🎉 Task complete! +{comm['task'].get('points')} points earned.")
            _render_stats(get_total_points(), get_streak_days())
