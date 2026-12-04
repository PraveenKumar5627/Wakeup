"""
Travel Destination Alarm - Backend API
FastAPI backend that calculates the straight-line distance between the user's
current GPS location and their destination using the Haversine formula, and
determines if the user has reached their chosen alert distance threshold.
"""

import concurrent.futures
import hashlib
import json
import logging
import math
import os
import re
import struct
import sys
import time
import urllib.parse
import urllib.request
from typing import Optional, Tuple, List, Dict, Any
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, AliasChoices

# Ensure backend directory is in python path for absolute imports regardless of invocation cwd
_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

# Initialize Custom Offline A* Routing Engine (Multi-Pack Manifest + State Directories + Single-Pack Fallback)
_OFFLINE_ROUTER = None
try:
    _dist_dir = os.path.join(_BACKEND_DIR, "offline_routing", "dist")
    _manifest_json = os.path.join(_dist_dir, "manifest.json")
    _states_dir = os.path.join(_dist_dir, "states")
    _roads_bin = os.path.join(_dist_dir, "india_roads.bin")
    _spatial_bin = os.path.join(_dist_dir, "india_spatial_index.bin")
    if os.path.isfile(_manifest_json) or os.path.isdir(_states_dir):
        from offline_routing.astar_router import AStarRouter
        _candidate_router = AStarRouter(dist_dir=_dist_dir)
        if _candidate_router.is_loaded:
            _OFFLINE_ROUTER = _candidate_router
            logging.info("Offline AStarRouter loaded %d pack(s): %s", len(_OFFLINE_ROUTER.packs), list(_OFFLINE_ROUTER.packs.keys()))
    elif os.path.exists(_roads_bin) and os.path.exists(_spatial_bin):
        from offline_routing.astar_router import AStarRouter
        _candidate_router = AStarRouter(_roads_bin, _spatial_bin)
        if _candidate_router.is_loaded:
            _OFFLINE_ROUTER = _candidate_router
            logging.info("Offline AStarRouter loaded single binary pack in backend.")
except Exception as _e:
    logging.warning("Offline AStarRouter initialization notice: %s", _e)

# -----------------------------------------------------------------------------
# 1. Initialize FastAPI Application
# -----------------------------------------------------------------------------
app = FastAPI(
    title="Travel Destination Alarm API",
    description="Calculates distance between current GPS position and destination using the Haversine formula.",
    version="1.0.0",
)

# -----------------------------------------------------------------------------
# 2. Configure CORS (Cross-Origin Resource Sharing)
#    Allows the React frontend running on localhost:5173 (or any port) to call
#    this backend API without browser security blockage.
# -----------------------------------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_origin_regex=r".*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -----------------------------------------------------------------------------
# 3. Pydantic Models for Request and Response Validation
# -----------------------------------------------------------------------------
class DistanceRequest(BaseModel):
    """
    Input schema sent from the React frontend or mobile client.
    Accepts standard snake_case, camelCase, or short coordinate aliases.
    Validates latitude (-90 to 90) and longitude (-180 to 180).
    """
    current_latitude: float = Field(
        ...,
        ge=-90.0,
        le=90.0,
        validation_alias=AliasChoices(
            "current_latitude", "currentLat", "current_lat", "lat", "latitude"
        ),
        description="Current latitude of the user in degrees",
    )
    current_longitude: float = Field(
        ...,
        ge=-180.0,
        le=180.0,
        validation_alias=AliasChoices(
            "current_longitude", "currentLng", "current_lng", "current_lon", "lng", "lon", "longitude"
        ),
        description="Current longitude of the user in degrees",
    )
    destination_latitude: float = Field(
        ...,
        ge=-90.0,
        le=90.0,
        validation_alias=AliasChoices(
            "destination_latitude", "dest_lat", "destLat", "dest_latitude", "destination_lat"
        ),
        description="Destination latitude in degrees",
    )
    destination_longitude: float = Field(
        ...,
        ge=-180.0,
        le=180.0,
        validation_alias=AliasChoices(
            "destination_longitude", "dest_lng", "destLng", "dest_lon", "dest_longitude", "destination_lng"
        ),
        description="Destination longitude in degrees",
    )
    alert_distance: float = Field(
        default=3.0,
        gt=0.0,
        validation_alias=AliasChoices(
            "alert_distance", "alert_distance_km", "alertDistance", "alert_dist", "threshold"
        ),
        description="Alert trigger distance in kilometers (e.g., 1, 2, 3, 5)",
    )
    start_latitude: Optional[float] = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        validation_alias=AliasChoices(
            "start_latitude", "start_lat", "startLat", "initial_latitude", "initial_lat"
        ),
        description="Trip start latitude (optional, for calculating travelled distance)",
    )
    start_longitude: Optional[float] = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        validation_alias=AliasChoices(
            "start_longitude", "start_lng", "startLng", "initial_longitude", "initial_lng"
        ),
        description="Trip start longitude (optional, for calculating travelled distance)",
    )
    previous_latitude: Optional[float] = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        validation_alias=AliasChoices(
            "previous_latitude", "prev_lat", "prevLat", "previous_lat"
        ),
        description="Previous GPS latitude for step-by-step consecutive Haversine calculation",
    )
    previous_longitude: Optional[float] = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        validation_alias=AliasChoices(
            "previous_longitude", "prev_lng", "prevLng", "previous_lng"
        ),
        description="Previous GPS longitude for step-by-step consecutive Haversine calculation",
    )
    accumulated_travelled_km: Optional[float] = Field(
        default=None,
        ge=0.0,
        validation_alias=AliasChoices(
            "accumulated_travelled_km", "travelled_distance_km", "travelledKm", "accumulated_km"
        ),
        description="Total distance travelled so far accumulated by consecutive GPS movement",
    )
    accuracy: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="GPS accuracy in meters",
    )
    timestamp: Optional[str] = Field(
        default=None,
        description="Timestamp of the GPS fix (ISO 8601 or formatted string)",
    )
    trip_id: Optional[str] = Field(
        default=None,
        description="Active trip ID for session association",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "current_latitude": 13.0827,
                "current_longitude": 80.2707,
                "destination_latitude": 13.0878,
                "destination_longitude": 80.2785,
                "alert_distance": 3.0,
                "start_latitude": 13.0500,
                "start_longitude": 80.2500,
            }
        },
    }


class DistanceResponse(BaseModel):
    """
    Output schema returned to the React frontend or mobile client.
    """
    distance_km: Optional[float] = Field(default=None, description="Calculated verified road distance in kilometers, or null when unavailable")
    road_distance_km: Optional[float] = Field(default=None, description="Authoritative driving road distance in kilometers")
    alert: bool = Field(..., description="True if verified road distance <= alert_distance, otherwise False")
    message: str = Field(..., description="Human-readable description of current trip status")
    route_type: str = Field(default="road", description="'road' for driving distance, 'unavailable' when unverified")
    duration_min: Optional[float] = Field(default=None, description="Estimated driving time in minutes")
    duration_text: Optional[str] = Field(default=None, description="Formatted driving time (e.g. '5 hr 1 min')")
    straight_line_km: Optional[float] = Field(default=None, description="Straight-line spherical distance for reference only")
    travelled_distance_km: float = Field(default=0.0, description="Distance travelled from start in km")
    initial_distance_km: Optional[float] = Field(default=None, description="Initial total distance in km")
    progress_percentage: float = Field(default=0.0, description="Percentage of trip completed (0-100%)")
    current_latitude: Optional[float] = Field(default=None, description="Origin latitude used for this calculation")
    current_longitude: Optional[float] = Field(default=None, description="Origin longitude used for this calculation")
    destination_latitude: Optional[float] = Field(default=None, description="Destination latitude used for this calculation")
    destination_longitude: Optional[float] = Field(default=None, description="Destination longitude used for this calculation")
    calculation_timestamp: Optional[float] = Field(default=None, description="Unix timestamp of when the calculation occurred")
    calculation_source: Optional[str] = Field(default="offline_astar", description="Source of distance ('offline_astar', 'osrm', 'unavailable')")
    is_valid: bool = Field(default=True, description="True if verified road distance, False if unavailable")
    route_geometry: Optional[List[List[float]]] = Field(default=None, description="GeoJSON coordinates [[lon, lat], ...] of the planned driving road route")
    cumulative_remaining_km: Optional[List[float]] = Field(default=None, description="Precalculated remaining road distance at each vertex along route")
    route_metadata: Optional[Dict[str, Any]] = Field(default=None, description="Metadata including point count, total distance, cached status")


# -----------------------------------------------------------------------------
# 4. Haversine Distance Calculation Formula (Spherical Fallback)
# -----------------------------------------------------------------------------
def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate the great-circle distance between two points on the Earth's surface
    using the Haversine formula.

    Earth radius (R) = 6371.0 km

    Formula:
      a = sin²(Δlat/2) + cos(lat1) * cos(lat2) * sin²(Δlon/2)
      c = 2 * atan2(√a, √(1−a))
      d = R * c

    Note: Computes straight-line spherical distance ("as the crow flies").
    """
    EARTH_RADIUS_KM = 6371.0

    # If coordinates are identical or practically identical (< 5 meters apart)
    if abs(lat1 - lat2) < 0.00005 and abs(lon1 - lon2) < 0.00005:
        return 0.0

    # Convert decimal degrees to radians
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    # Haversine central angle calculation
    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2)
    )

    # Handle potential floating point imprecision edge case where a > 1.0
    a = min(1.0, max(0.0, a))

    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    distance = EARTH_RADIUS_KM * c

    return round(max(0.0, distance), 2)


# -----------------------------------------------------------------------------
# 5. Road Driving Distance Calculation (OSRM - Matches Google Maps Driving Route)
# -----------------------------------------------------------------------------
_ROUTING_CACHE = {}
_CACHE_TTL_SECONDS = 3.0  # Responsive 3s TTL so each 5-second GPS fix recalculates fresh route
_MAX_CACHE_ENTRIES = 2000


def format_duration(duration_minutes: float) -> str:
    """Format minutes into human-readable duration (e.g. '5 hr 1 min' or '45 min')."""
    total_mins = int(round(duration_minutes))
    if total_mins < 60:
        return f"{total_mins} min"
    hours = total_mins // 60
    mins = total_mins % 60
    if mins == 0:
        return f"{hours} hr"
    return f"{hours} hr {mins} min"


def compute_cumulative_remaining(coords: Optional[List[List[float]]]) -> List[float]:
    """
    coords is list of [lon, lat] pairs.
    Returns list of remaining distances (in km) from each vertex along the road route to the destination.
    """
    if not coords or len(coords) < 2:
        return [0.0] * len(coords) if coords else []
    N = len(coords)
    seg_dists = []
    for i in range(N - 1):
        seg_dists.append(haversine_distance(coords[i][1], coords[i][0], coords[i+1][1], coords[i+1][0]))
    cumulative = [0.0] * N
    running = 0.0
    for i in range(N - 2, -1, -1):
        running += seg_dists[i]
        cumulative[i] = round(running, 2)
    return cumulative


def get_road_route_with_source(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> Tuple[Optional[float], Optional[float], Optional[str], str, Optional[List[List[float]]], str]:
    """
    Calculate actual driving/road distance between two points using:
    1. Local offline India OSM A* router (`offline_astar`)
    2. Live OSRM servers (`osrm`)
    Returns (distance_km, duration_min, duration_text, route_type, geometry_coordinates, source).
    Never fabricates Haversine as verified road distance; returns (None, None, "Unavailable", "unavailable", None, "unavailable")
    when no verified road route can be computed.
    """
    # 1. Validate coordinate validity (and reject (0, 0) null-island GPS default)
    if not (math.isfinite(lat1) and math.isfinite(lon1) and math.isfinite(lat2) and math.isfinite(lon2)):
        return None, None, "Unavailable", "unavailable", None, "unavailable"

    if not (-90.0 <= lat1 <= 90.0 and -180.0 <= lon1 <= 180.0 and -90.0 <= lat2 <= 90.0 and -180.0 <= lon2 <= 180.0):
        return None, None, "Unavailable", "unavailable", None, "unavailable"

    if (abs(lat1) < 1e-6 and abs(lon1) < 1e-6) or (abs(lat2) < 1e-6 and abs(lon2) < 1e-6):
        return None, None, "Unavailable", "unavailable", None, "unavailable"

    # If points are virtually identical (< 15 meters apart), return 0.0
    if abs(lat1 - lat2) < 0.00015 and abs(lon1 - lon2) < 0.00015:
        return 0.0, 0.0, "0 min", "road", [[lon1, lat1], [lon2, lat2]], "offline_astar"

    # Cache lookup by 5-decimal coordinates (~1.1m precision) with 3s TTL
    cache_key = (round(lat1, 5), round(lon1, 5), round(lat2, 5), round(lon2, 5))
    now = time.time()
    if cache_key in _ROUTING_CACHE:
        entry = _ROUTING_CACHE[cache_key]
        if len(entry) == 7:
            cached_time, cached_dist, cached_dur, cached_text, cached_type, cached_coords, cached_src = entry
            if now - cached_time < _CACHE_TTL_SECONDS:
                return cached_dist, cached_dur, cached_text, cached_type, cached_coords, cached_src

    def _store_cache(dist_val, dur_val, text_val, type_val, coords_val, src_val):
        if len(_ROUTING_CACHE) >= _MAX_CACHE_ENTRIES:
            cutoff = now - _CACHE_TTL_SECONDS
            expired = [k for k, v in _ROUTING_CACHE.items() if v[0] < cutoff]
            for k in expired:
                _ROUTING_CACHE.pop(k, None)
            if len(_ROUTING_CACHE) >= _MAX_CACHE_ENTRIES:
                oldest = sorted(_ROUTING_CACHE.keys(), key=lambda k: _ROUTING_CACHE[k][0])
                for k in oldest[: len(oldest) // 5]:
                    _ROUTING_CACHE.pop(k, None)
        _ROUTING_CACHE[cache_key] = (now, dist_val, dur_val, text_val, type_val, coords_val, src_val)

    # 1. Custom A* Routing Engine using local India road graph (100% offline, 0ms network dependency)
    if _OFFLINE_ROUTER is not None and getattr(_OFFLINE_ROUTER, "is_loaded", False):
        try:
            res = _OFFLINE_ROUTER.route_astar(lat1, lon1, lat2, lon2)
            if res.success and res.distance_km is not None and res.distance_km >= 0:
                _store_cache(res.distance_km, res.duration_min, res.duration_text, "road", res.coordinates, "offline_astar")
                return res.distance_km, res.duration_min, res.duration_text, "road", res.coordinates, "offline_astar"
        except Exception as _r_err:
            logging.debug("Local AStarRouter evaluation notice: %s", _r_err)

    # 2. Online OSRM routing fallback when offline graph is out-of-coverage or cannot snap
    routing_urls = [
        f"https://router.project-osrm.org/route/v1/driving/{lon1:.6f},{lat1:.6f};{lon2:.6f},{lat2:.6f}?overview=full&geometries=geojson",
        f"https://routing.openstreetmap.de/routed-car/route/v1/driving/{lon1:.6f},{lat1:.6f};{lon2:.6f},{lat2:.6f}?overview=full&geometries=geojson",
    ]

    for url in routing_urls:
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "TravelDestinationAlarm/2.0 (FastAPI Backend; GPS Navigation)",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                if resp.status == 200:
                    raw_data = resp.read().decode("utf-8")
                    data = json.loads(raw_data)
                    if data.get("code") == "Ok" and data.get("routes") and len(data["routes"]) > 0:
                        primary_route = data["routes"][0]
                        distance_meters = float(primary_route.get("distance", -1.0))
                        duration_seconds = float(primary_route.get("duration", 0.0))
                        geometry = primary_route.get("geometry", {})
                        geometry_coords = geometry.get("coordinates", []) if isinstance(geometry, dict) else []

                        if math.isfinite(distance_meters) and distance_meters >= 0.0:
                            distance_km = round(distance_meters / 1000.0, 2)
                            duration_min = round(max(0.0, duration_seconds) / 60.0, 1)
                            duration_text = format_duration(duration_min)
                            _store_cache(distance_km, duration_min, duration_text, "road", geometry_coords, "osrm")
                            return distance_km, duration_min, duration_text, "road", geometry_coords, "osrm"
        except Exception as exc:
            logging.debug("OSRM routing endpoint %s error: %s", url, exc)
            continue

    # 3. Strict unavailability: never disguise Haversine as road distance
    return None, None, "Unavailable", "unavailable", None, "unavailable"


def get_road_route_full(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> Tuple[Optional[float], Optional[float], Optional[str], str, Optional[List[List[float]]]]:
    """
    Calculate actual driving/road distance between two points.
    Returns (distance_km, duration_min, duration_text, route_type, geometry_coordinates).
    """
    dist, dur, text, rtype, geom, _src = get_road_route_with_source(lat1, lon1, lat2, lon2)
    return dist, dur, text, rtype, geom


def get_road_distance(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> Tuple[Optional[float], Optional[float], Optional[str], str]:
    """
    Backward-compatible wrapper returning (distance_km, duration_min, duration_text, route_type).
    """
    dist, dur, text, rtype, _, _ = get_road_route_with_source(lat1, lon1, lat2, lon2)
    return dist, dur, text, rtype


# -----------------------------------------------------------------------------
# 6. API Endpoints
# -----------------------------------------------------------------------------
@app.get("/")
def read_root():
    """
    Root endpoint to confirm the Travel Alarm backend is running.
    """
    return {
        "service": "Travel Destination Alarm Backend",
        "status": "online",
        "endpoints": {
            "calculate_distance": "POST /calculate-distance",
            "health": "GET /health",
            "docs": "/docs",
        },
    }


@app.get("/health")
def health_check():
    """
    Health check endpoint for monitoring service status.
    """
    return {"status": "healthy"}


@app.post("/calculate-distance", response_model=DistanceResponse)
@app.post("/api/calculate-distance", response_model=DistanceResponse)
def calculate_distance(payload: DistanceRequest):
    """
    Main endpoint called by the React frontend while a trip is active.
    Receives current GPS coordinates, destination coordinates, and alert distance.
    Calculates actual road driving distance (matching Google Maps) and checks
    if an alert should trigger.
    Optionally calculates distance travelled from start coordinates.
    """
    try:
        straight_km = haversine_distance(
            payload.current_latitude,
            payload.current_longitude,
            payload.destination_latitude,
            payload.destination_longitude,
        )

        distance_km, duration_min, duration_text, route_type, geometry_coords, calc_source = get_road_route_with_source(
            payload.current_latitude,
            payload.current_longitude,
            payload.destination_latitude,
            payload.destination_longitude,
        )

        # STRICT ALARM REQUIREMENT: Only verified road route distance can satisfy the alarm threshold.
        # Unavailable / unverified distances must NEVER trigger an alarm!
        is_verified_road = (route_type == "road") and (distance_km is not None)
        is_alert = bool(is_verified_road and (distance_km <= payload.alert_distance))

        time_part = f" (~{duration_text})" if (is_verified_road and duration_text) else ""

        # Calculate travelled distance using accumulated consecutive movement or starting coordinates
        travelled_km = 0.0
        initial_total_km: Optional[float] = distance_km if is_verified_road else None
        progress_pct = 0.0

        if payload.accumulated_travelled_km is not None and payload.accumulated_travelled_km >= 0.0:
            travelled_km = float(payload.accumulated_travelled_km)
            # If previous coordinates provided, calculate consecutive step delta
            if payload.previous_latitude is not None and payload.previous_longitude is not None:
                step = haversine_distance(
                    payload.previous_latitude,
                    payload.previous_longitude,
                    payload.current_latitude,
                    payload.current_longitude,
                )
                # Ignore stationary GPS jitter (< 8 meters) or unrealistic teleports (> 200 km/h in 5s = ~280m)
                if 0.008 <= step <= 0.35:
                    travelled_km = round(travelled_km + step, 2)
            if payload.start_latitude is not None and payload.start_longitude is not None:
                start_road_km, _, _, start_rtype = get_road_distance(
                    payload.start_latitude,
                    payload.start_longitude,
                    payload.destination_latitude,
                    payload.destination_longitude,
                )
                if start_rtype == "road" and start_road_km is not None:
                    initial_total_km = start_road_km
            if distance_km is not None:
                initial_total_km = max(initial_total_km or 0.0, travelled_km + distance_km)
            if initial_total_km and initial_total_km > 0:
                progress_pct = round(
                    min(100.0, max(0.0, (travelled_km / initial_total_km) * 100.0)), 1
                )
        elif payload.start_latitude is not None and payload.start_longitude is not None:
            t_km, _, _, t_rtype = get_road_distance(
                payload.start_latitude,
                payload.start_longitude,
                payload.current_latitude,
                payload.current_longitude,
            )
            travelled_km = t_km if (t_rtype == "road" and t_km is not None) else haversine_distance(
                payload.start_latitude,
                payload.start_longitude,
                payload.current_latitude,
                payload.current_longitude,
            )
            i_km, _, _, i_rtype = get_road_distance(
                payload.start_latitude,
                payload.start_longitude,
                payload.destination_latitude,
                payload.destination_longitude,
            )
            if i_rtype == "road" and i_km is not None:
                initial_total_km = i_km
            elif distance_km is not None:
                initial_total_km = travelled_km + distance_km
            if initial_total_km and initial_total_km > 0:
                progress_pct = round(
                    min(100.0, max(0.0, (travelled_km / initial_total_km) * 100.0)), 1
                )

        if is_alert:
            message = (
                f"WAKE UP! Your destination is approximately {distance_km} km away{time_part} "
                f"(alert threshold: {payload.alert_distance} km). Get ready to get down!"
            )
        elif is_verified_road:
            message = (
                f"On the way. You are {distance_km} km (road driving distance){time_part} from destination. "
                f"Alarm will trigger at {payload.alert_distance} km."
            )
        else:
            message = (
                f"Road distance unavailable. Offline graph and online routing unreachable. "
                f"Straight-line reference: {straight_km} km. Alarm paused at {payload.alert_distance} km."
            )

        cum_rem = compute_cumulative_remaining(geometry_coords) if geometry_coords else None
        route_meta = {
            "point_count": len(geometry_coords) if geometry_coords else 0,
            "total_distance_km": distance_km,
            "total_duration_min": duration_min,
            "route_type": route_type,
            "calculation_source": calc_source,
            "cached_at": time.time(),
        }

        resp = DistanceResponse(
            distance_km=distance_km,
            road_distance_km=distance_km if is_verified_road else None,
            alert=is_alert,
            message=message,
            route_type=route_type,
            duration_min=duration_min,
            duration_text=duration_text,
            straight_line_km=straight_km,
            travelled_distance_km=travelled_km,
            initial_distance_km=initial_total_km,
            progress_percentage=progress_pct,
            current_latitude=payload.current_latitude,
            current_longitude=payload.current_longitude,
            destination_latitude=payload.destination_latitude,
            destination_longitude=payload.destination_longitude,
            calculation_timestamp=time.time(),
            calculation_source=calc_source,
            is_valid=is_verified_road,
            route_geometry=geometry_coords,
            cumulative_remaining_km=cum_rem,
            route_metadata=route_meta,
        )

        # Persist active trip state if trip_id is supplied (or during active updates)
        if payload.trip_id:
            _store_active_trip_state(
                payload.trip_id,
                payload.current_latitude,
                payload.current_longitude,
                payload.accuracy,
                payload.timestamp,
                resp,
            )

        return resp

    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Failed to calculate distance: {str(exc)}"
        )


_ACTIVE_TRIP_STATE: Dict[str, Dict[str, Any]] = {}
ACTIVE_TRIP_FILE = os.path.join(os.path.dirname(__file__), "active_trips_state.json")


def _load_active_trip_states():
    global _ACTIVE_TRIP_STATE
    if os.path.isfile(ACTIVE_TRIP_FILE):
        try:
            with open(ACTIVE_TRIP_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                _ACTIVE_TRIP_STATE = loaded
        except Exception:
            pass


def _persist_active_trip_states():
    try:
        tmp = ACTIVE_TRIP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_ACTIVE_TRIP_STATE, f, indent=2)
        os.replace(tmp, ACTIVE_TRIP_FILE)
    except Exception as exc:
        logging.debug("Active trip state persistence notice: %s", exc)


def _store_active_trip_state(
    trip_id: Optional[str],
    lat: float,
    lng: float,
    accuracy: Optional[float],
    timestamp: Optional[str],
    resp: DistanceResponse,
):
    tid = trip_id or "active-trip"
    _ACTIVE_TRIP_STATE[tid] = {
        "trip_id": tid,
        "last_update": time.time(),
        "latitude": lat,
        "longitude": lng,
        "accuracy": accuracy,
        "timestamp": timestamp or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "destination_latitude": resp.destination_latitude,
        "destination_longitude": resp.destination_longitude,
        "distance_km": resp.distance_km,
        "road_distance_km": resp.road_distance_km,
        "route_type": resp.route_type,
        "calculation_source": resp.calculation_source,
        "is_valid": resp.is_valid,
        "travelled_distance_km": resp.travelled_distance_km,
        "duration_min": resp.duration_min,
        "duration_text": resp.duration_text,
        "alert": resp.alert,
    }
    _persist_active_trip_states()


_load_active_trip_states()


class TripLocationUpdate(BaseModel):
    trip_id: Optional[str] = Field(default="active-trip", description="Active trip session ID")
    latitude: float = Field(..., ge=-90.0, le=90.0, description="Current GPS latitude")
    longitude: float = Field(..., ge=-180.0, le=180.0, description="Current GPS longitude")
    accuracy: Optional[float] = Field(default=None, description="GPS accuracy in meters")
    timestamp: Optional[str] = Field(default=None, description="ISO timestamp")
    destination_latitude: float = Field(..., ge=-90.0, le=90.0)
    destination_longitude: float = Field(..., ge=-180.0, le=180.0)
    alert_distance: float = Field(default=3.0, gt=0.0)
    start_latitude: Optional[float] = None
    start_longitude: Optional[float] = None
    accumulated_travelled_km: Optional[float] = 0.0
    previous_latitude: Optional[float] = None
    previous_longitude: Optional[float] = None


@app.post("/api/trip/update-location", response_model=DistanceResponse)
def update_trip_location(payload: TripLocationUpdate):
    """
    Synchronizes real-time GPS location updates from native Android foreground service
    or React frontend. Maintains live trip session status, calculates step delta,
    road distance, and ETA.
    """
    req = DistanceRequest(
        current_latitude=payload.latitude,
        current_longitude=payload.longitude,
        destination_latitude=payload.destination_latitude,
        destination_longitude=payload.destination_longitude,
        alert_distance=payload.alert_distance,
        start_latitude=payload.start_latitude,
        start_longitude=payload.start_longitude,
        previous_latitude=payload.previous_latitude,
        previous_longitude=payload.previous_longitude,
        accumulated_travelled_km=payload.accumulated_travelled_km,
        accuracy=payload.accuracy,
        timestamp=payload.timestamp,
        trip_id=payload.trip_id or "active-trip",
    )
    return calculate_distance(req)


@app.get("/api/trip/active-status")
def get_active_trip_status(trip_id: str = "active-trip"):
    """
    Returns latest stored real-time tracking status for an active trip.
    """
    status = _ACTIVE_TRIP_STATE.get(trip_id)
    if not status:
        return {"active": False}
    return {"active": True, **status}


class StopTripRequest(BaseModel):
    trip_id: Optional[str] = Field(default="active-trip")


@app.post("/api/trip/stop")
def stop_active_trip(payload: Optional[StopTripRequest] = None, trip_id: str = "active-trip"):
    """Clears active real-time trip state when trip stops."""
    tid = (payload.trip_id if payload and payload.trip_id else None) or trip_id or "active-trip"
    removed = _ACTIVE_TRIP_STATE.pop(tid, None)
    _persist_active_trip_states()
    return {"stopped": True, "had_active": removed is not None, "trip_id": tid}


class CacheRouteRequest(BaseModel):
    start_latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    start_longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    destination_latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    destination_longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    destination_name: Optional[str] = "Destination"
    alert_distance: float = 2.5


@app.post("/api/trip/cache-route")
@app.get("/api/trip/cache-route")
def cache_trip_route_endpoint(
    payload: Optional[CacheRouteRequest] = None,
    start_lat: Optional[float] = None,
    start_lng: Optional[float] = None,
    dest_lat: Optional[float] = None,
    dest_lng: Optional[float] = None,
    destination_name: Optional[str] = "Destination",
    alert_distance: float = 2.5,
):
    """
    Computes driving road route geometry, segment coordinates, cumulative remaining
    distances, and metadata for offline trip caching.
    """
    s_lat = (payload.start_latitude if payload and payload.start_latitude is not None else start_lat)
    s_lng = (payload.start_longitude if payload and payload.start_longitude is not None else start_lng)
    d_lat = (payload.destination_latitude if payload and payload.destination_latitude is not None else dest_lat)
    d_lng = (payload.destination_longitude if payload and payload.destination_longitude is not None else dest_lng)
    d_name = (payload.destination_name if payload and payload.destination_name else destination_name) or "Destination"
    a_dist = (payload.alert_distance if payload and payload.alert_distance else alert_distance)

    if s_lat is None or s_lng is None or d_lat is None or d_lng is None:
        raise HTTPException(
            status_code=400,
            detail="Missing required coordinates: start_latitude, start_longitude, destination_latitude, destination_longitude"
        )

    distance_km, duration_min, duration_text, route_type, geometry_coords = get_road_route_full(
        s_lat, s_lng, d_lat, d_lng
    )
    cum_rem = compute_cumulative_remaining(geometry_coords) if geometry_coords else []

    return {
        "success": True,
        "destination_name": d_name,
        "destination_latitude": d_lat,
        "destination_longitude": d_lng,
        "start_latitude": s_lat,
        "start_longitude": s_lng,
        "alert_distance_km": a_dist,
        "total_distance_km": distance_km,
        "total_duration_min": duration_min,
        "total_duration_text": duration_text,
        "route_type": route_type,
        "point_count": len(geometry_coords) if geometry_coords else 0,
        "coordinates": geometry_coords or [],
        "cumulative_remaining_km": cum_rem,
        "cached_at": time.time(),
    }


@app.get("/calculate-distance", response_model=DistanceResponse)
@app.get("/api/calculate-distance", response_model=DistanceResponse)
def calculate_distance_get(
    current_lat: Optional[float] = None,
    current_lng: Optional[float] = None,
    dest_lat: Optional[float] = None,
    dest_lng: Optional[float] = None,
    current_latitude: Optional[float] = None,
    current_longitude: Optional[float] = None,
    destination_latitude: Optional[float] = None,
    destination_longitude: Optional[float] = None,
    alert_distance: float = 3.0,
    start_lat: Optional[float] = None,
    start_lng: Optional[float] = None,
    start_latitude: Optional[float] = None,
    start_longitude: Optional[float] = None,
):
    """
    GET endpoint to calculate user location to destination distance via query parameters.
    Supports current_latitude / current_lat, destination_latitude / dest_lat, etc.
    """
    c_lat = current_latitude if current_latitude is not None else current_lat
    c_lng = current_longitude if current_longitude is not None else current_lng
    d_lat = destination_latitude if destination_latitude is not None else dest_lat
    d_lng = destination_longitude if destination_longitude is not None else dest_lng
    s_lat = start_latitude if start_latitude is not None else start_lat
    s_lng = start_longitude if start_longitude is not None else start_lng

    if c_lat is None or c_lng is None or d_lat is None or d_lng is None:
        raise HTTPException(
            status_code=422,
            detail="Missing required coordinates: current_latitude, current_longitude, destination_latitude, destination_longitude",
        )

    payload = DistanceRequest(
        current_latitude=c_lat,
        current_longitude=c_lng,
        destination_latitude=d_lat,
        destination_longitude=d_lng,
        alert_distance=alert_distance,
        start_latitude=s_lat,
        start_longitude=s_lng,
    )
    return calculate_distance(payload)


# -----------------------------------------------------------------------------
# 7. Trip Persistence (CRUD Endpoints)
# -----------------------------------------------------------------------------
import os
import uuid

DATA_FILE = os.path.join(os.path.dirname(__file__), "trips_data.json")

class TripItem(BaseModel):
    id: Optional[str] = Field(default=None, description="Unique trip identifier")
    destination_name: str = Field(..., description="Destination location name")
    destination_city: Optional[str] = Field(default="", description="State / City or address")
    destination_latitude: float = Field(..., description="Destination latitude")
    destination_longitude: float = Field(..., description="Destination longitude")
    start_latitude: Optional[float] = Field(default=None, description="Trip start latitude")
    start_longitude: Optional[float] = Field(default=None, description="Trip start longitude")
    alert_distance_km: float = Field(..., description="Alert threshold in kilometers")
    distance_at_start_km: Optional[float] = Field(default=None, description="Initial total distance")
    status: str = Field(default="completed", description="Trip status: 'active', 'completed', 'cancelled'")
    start_time: Optional[str] = Field(default=None, description="Trip start timestamp")
    end_time: Optional[str] = Field(default=None, description="Trip end timestamp")
    duration_text: Optional[str] = Field(default="~ 20 min", description="Trip duration text")
    alarm_triggered: bool = Field(default=True, description="Whether alert was triggered during trip")
    created_at: Optional[str] = Field(default=None, description="Creation timestamp")


def _get_seed_trips():
    return [
        {
            "id": "trip-cbe-1",
            "destination_name": "Coimbatore",
            "destination_city": "Tamil Nadu",
            "destination_latitude": 11.0168,
            "destination_longitude": 76.9558,
            "start_latitude": 11.0503,
            "start_longitude": 77.0310,
            "alert_distance_km": 3.0,
            "distance_at_start_km": 5.0,
            "status": "completed",
            "start_time": "Today, 09:55 AM",
            "end_time": "Today, 10:15 AM",
            "duration_text": "~ 20 min",
            "alarm_triggered": True,
            "created_at": "Today, 10:15 AM",
        },
        {
            "id": "trip-chn-2",
            "destination_name": "Chennai",
            "destination_city": "Tamil Nadu",
            "destination_latitude": 13.0827,
            "destination_longitude": 80.2707,
            "start_latitude": 13.0067,
            "start_longitude": 80.2206,
            "alert_distance_km": 2.0,
            "distance_at_start_km": 14.5,
            "status": "completed",
            "start_time": "Yesterday, 06:10 PM",
            "end_time": "Yesterday, 06:45 PM",
            "duration_text": "~ 35 min",
            "alarm_triggered": True,
            "created_at": "Yesterday, 6:45 PM",
        },
        {
            "id": "trip-mdu-3",
            "destination_name": "Madurai",
            "destination_city": "Tamil Nadu",
            "destination_latitude": 9.9252,
            "destination_longitude": 78.1198,
            "start_latitude": 9.9800,
            "start_longitude": 78.1500,
            "alert_distance_km": 3.0,
            "distance_at_start_km": 8.4,
            "status": "completed",
            "start_time": "12 Oct 2025, 02:00 PM",
            "end_time": "12 Oct 2025, 02:30 PM",
            "duration_text": "~ 30 min",
            "alarm_triggered": True,
            "created_at": "12 Oct 2025, 2:30 PM",
        },
        {
            "id": "trip-try-4",
            "destination_name": "Tiruchirappalli",
            "destination_city": "Tamil Nadu",
            "destination_latitude": 10.7905,
            "destination_longitude": 78.7047,
            "start_latitude": 10.8500,
            "start_longitude": 78.7200,
            "alert_distance_km": 5.0,
            "distance_at_start_km": 12.0,
            "status": "completed",
            "start_time": "5 Oct 2025, 10:40 AM",
            "end_time": "5 Oct 2025, 11:20 AM",
            "duration_text": "~ 40 min",
            "alarm_triggered": True,
            "created_at": "5 Oct 2025, 11:20 AM",
        },
        {
            "id": "trip-slm-5",
            "destination_name": "Salem",
            "destination_city": "Tamil Nadu",
            "destination_latitude": 11.6643,
            "destination_longitude": 78.1460,
            "start_latitude": 11.7000,
            "start_longitude": 78.1800,
            "alert_distance_km": 2.0,
            "distance_at_start_km": 6.2,
            "status": "completed",
            "start_time": "2 Oct 2025, 04:45 PM",
            "end_time": "2 Oct 2025, 05:10 PM",
            "duration_text": "~ 25 min",
            "alarm_triggered": True,
            "created_at": "2 Oct 2025, 5:10 PM",
        },
    ]


def _read_trips():
    if not os.path.exists(DATA_FILE):
        seeds = _get_seed_trips()
        _write_trips(seeds)
        return seeds
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return _get_seed_trips()


def _write_trips(trips_list):
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(trips_list, f, indent=2)
    except Exception as exc:
        logging.error("Failed to write trips to disk: %s", exc)


@app.get("/trips")
@app.get("/api/trips")
def get_trips():
    """Retrieve all saved past trips."""
    return _read_trips()


@app.get("/trips/{trip_id}")
@app.get("/api/trips/{trip_id}")
def get_trip(trip_id: str):
    """Retrieve a single trip by ID."""
    trips = _read_trips()
    for t in trips:
        if t.get("id") == trip_id:
            return t
    raise HTTPException(status_code=404, detail="Trip not found")


@app.post("/trips")
@app.post("/api/trips")
def create_trip(trip: TripItem):
    """Save a new trip or summary."""
    trips = _read_trips()
    trip_dict = trip.model_dump()
    if not trip_dict.get("id"):
        trip_dict["id"] = f"trip-{uuid.uuid4().hex[:8]}"
    if not trip_dict.get("created_at"):
        trip_dict["created_at"] = time.strftime("%d %b %Y, %I:%M %p")
    # Prepend newest trip to list
    trips.insert(0, trip_dict)
    _write_trips(trips)
    return trip_dict


@app.delete("/trips/{trip_id}")
@app.delete("/api/trips/{trip_id}")
def delete_trip(trip_id: str):
    """Delete a trip by ID."""
    trips = _read_trips()
    new_trips = [t for t in trips if t.get("id") != trip_id]
    if len(new_trips) == len(trips):
        raise HTTPException(status_code=404, detail="Trip not found")
    _write_trips(new_trips)
    return {"message": "Trip deleted", "id": trip_id}


# -----------------------------------------------------------------------------
# 8. Place Search & Geocoding (Google Maps-like multi-source search)
# -----------------------------------------------------------------------------
from destinations_data import search_curated_places, normalize_query

_GEOCODE_CACHE = {}
_GEOCODE_CACHE_TTL = 300.0  # 5 minutes


class PlaceSearchResult(BaseModel):
    name: str = Field(..., description="Place or landmark name")
    city: str = Field(default="", description="City, locality, and state description")
    lat: float = Field(..., description="Latitude coordinate")
    lng: float = Field(..., description="Longitude coordinate")
    country: Optional[str] = Field(default="India", description="Country name")
    source: str = Field(default="geocoder", description="Source provider")
    type: Optional[str] = Field(default="landmark", description="Place category: city, bus_stand, station, etc.")
    district: Optional[str] = Field(default=None, description="Parent district or area")
    is_related: bool = Field(default=False, description="Whether place is related to destination")


@app.get("/search-places", response_model=list[PlaceSearchResult])
def search_places(
    q: str,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    limit: int = 12,
):
    """
    Search places, bus stands, railway stations, colleges, and landmarks
    with instant 0ms curated results, typo normalization (e.g. kallakuruchi -> kallakurichi),
    Google Maps-like related places expansion, and fast parallel online search.
    """
    trimmed = q.strip()
    if len(trimmed) < 2:
        return []

    cache_key = (trimmed.lower(), round(lat or 0.0, 2), round(lng or 0.0, 2), limit)
    now = time.time()
    if cache_key in _GEOCODE_CACHE:
        cached_time, cached_res = _GEOCODE_CACHE[cache_key]
        if now - cached_time < _GEOCODE_CACHE_TTL:
            return cached_res

    results = []
    seen_coords = []

    def is_unique(dest_lat: float, dest_lng: float, dest_name: str = "") -> bool:
        for s_lat, s_lng, s_name in seen_coords:
            # If same name or coordinates closer than 50 meters
            if dest_name and s_name and dest_name.lower().strip() == s_name.lower().strip():
                return False
            if abs(dest_lat - s_lat) < 0.0006 and abs(dest_lng - s_lng) < 0.0006:
                return False
        return True

    # 1. Instant Curated Places (0ms response, handles typos and related places like Google Maps)
    curated_matches = search_curated_places(trimmed, limit=limit)
    if curated_matches:
        for item in curated_matches:
            d_lat = float(item["lat"])
            d_lng = float(item["lng"])
            d_name = item["name"]
            if is_unique(d_lat, d_lng, d_name):
                seen_coords.append((d_lat, d_lng, d_name))
                results.append(
                    PlaceSearchResult(
                        name=d_name,
                        city=item.get("city", "Tamil Nadu"),
                        lat=d_lat,
                        lng=d_lng,
                        country="India",
                        source="curated",
                        type=item.get("type", "landmark"),
                        district=item.get("district"),
                        is_related=item.get("is_related", False),
                    )
                )

    # If curated places provide matches, return immediately (0.001s instant latency!)
    if len(results) >= 3:
        _GEOCODE_CACHE[cache_key] = (now, results[:limit])
        return results[:limit]

    # 2. Fast Parallel Online Geocoding via Photon (Fuzzy & Typo-tolerant) and Nominatim
    norm_query = normalize_query(trimmed)

    def fetch_photon(query_str: str):
        try:
            p_lat = lat if lat is not None else 11.0168
            p_lng = lng if lng is not None else 76.9558
            photon_url = (
                f"https://photon.komoot.io/api/?q={urllib.parse.quote(query_str)}"
                f"&limit=10&lang=en&lat={p_lat}&lon={p_lng}&bbox=68.7,8.4,97.25,37.6"
            )
            req = urllib.request.Request(
                photon_url,
                headers={"User-Agent": "TravelAlarmApp/2.0 (FastAPI GPS Engine)", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=2.2) as resp:
                if resp.status == 200:
                    p_data = json.loads(resp.read().decode("utf-8"))
                    features = p_data.get("features", [])
                    p_items = []
                    for f in features:
                        props = f.get("properties", {})
                        coords = f.get("geometry", {}).get("coordinates", [])
                        if len(coords) >= 2:
                            f_lat = float(coords[1])
                            f_lng = float(coords[0])
                            f_name = props.get("name") or props.get("street") or props.get("city") or query_str
                            addr_parts = [
                                props.get("street"),
                                props.get("locality"),
                                props.get("district") or props.get("suburb"),
                                props.get("city") or props.get("town") or props.get("village"),
                                props.get("state"),
                            ]
                            clean_addr = ", ".join([p for p in addr_parts if p])
                            osm_val = (props.get("osm_value") or props.get("type") or "").lower()
                            c_type = "landmark"
                            if "bus" in osm_val or "bus" in f_name.lower():
                                c_type = "bus_stand"
                            elif "station" in osm_val or "station" in f_name.lower() or "railway" in f_name.lower():
                                c_type = "station"
                            elif osm_val in ["city", "town", "village", "administrative", "suburb", "district"]:
                                c_type = "city"
                            elif "college" in osm_val or "college" in f_name.lower():
                                c_type = "college"
                            elif "hospital" in osm_val or "hospital" in f_name.lower():
                                c_type = "hospital"
                            p_items.append({
                                "name": f_name,
                                "city": clean_addr or "Tamil Nadu, India",
                                "lat": f_lat,
                                "lng": f_lng,
                                "type": c_type,
                            })
                    return p_items
        except Exception as exc:
            logging.debug("Photon geocoding error: %s", exc)
        return []

    # First attempt fuzzy Photon lookup
    photon_matches = fetch_photon(trimmed)
    if not photon_matches and norm_query != trimmed:
        photon_matches = fetch_photon(norm_query)

    for p in photon_matches:
        if is_unique(p["lat"], p["lng"], p["name"]):
            seen_coords.append((p["lat"], p["lng"], p["name"]))
            results.append(
                PlaceSearchResult(
                    name=p["name"],
                    city=p["city"],
                    lat=p["lat"],
                    lng=p["lng"],
                    country="India",
                    source="photon",
                    type=p["type"],
                    is_related=False,
                )
            )

    if len(results) >= 6:
        _GEOCODE_CACHE[cache_key] = (now, results[:limit])
        return results[:limit]

    search_queries = [norm_query]
    if "bus" not in norm_query.lower() and "station" not in norm_query.lower():
        search_queries.append(f"{norm_query} bus stand")

    def fetch_nominatim(query_str: str):
        try:
            nom_url = (
                f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(query_str)}"
                f"&format=json&addressdetails=1&countrycodes=in&limit=6"
            )
            req = urllib.request.Request(
                nom_url,
                headers={"User-Agent": "TravelAlarmApp/2.0 (FastAPI GPS Engine)"},
            )
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    return data if isinstance(data, list) else []
        except Exception:
            return []
        return []

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            future_to_query = {executor.submit(fetch_nominatim, sq): sq for sq in search_queries}
            for future in concurrent.futures.as_completed(future_to_query, timeout=2.2):
                data = future.result()
                for item in data:
                    try:
                        d_lat = float(item["lat"])
                        d_lng = float(item["lon"])
                        if is_unique(d_lat, d_lng):
                            seen_coords.append((d_lat, d_lng))
                            parts = item.get("display_name", "").split(",")
                            short_name = parts[0].strip() if parts else trimmed
                            city_str = ", ".join([p.strip() for p in parts[1:4]]) if len(parts) > 1 else "India"
                            
                            p_type = item.get("type", "")
                            classified_type = "landmark"
                            if "bus" in p_type or "bus" in short_name.lower():
                                classified_type = "bus_stand"
                            elif "station" in p_type or "station" in short_name.lower() or "railway" in short_name.lower():
                                classified_type = "station"
                            elif p_type in ["city", "town", "administrative", "village"]:
                                classified_type = "city"

                            results.append(
                                PlaceSearchResult(
                                    name=short_name,
                                    city=city_str,
                                    lat=d_lat,
                                    lng=d_lng,
                                    country="India",
                                    source="nominatim",
                                    type=classified_type,
                                    is_related=False,
                                )
                            )
                    except (KeyError, ValueError):
                        continue
    except Exception as exc:
        logging.debug("Parallel Nominatim search completed: %s", exc)

    _GEOCODE_CACHE[cache_key] = (now, results[:limit])
    return results[:limit]


@app.get("/api/health")
def api_health():
    """Alias for /health check."""
    return {"status": "healthy"}


# -----------------------------------------------------------------------------
# 9. Offline India Road Graph Download, State Selection, Caching & Releases
# -----------------------------------------------------------------------------
OFFLINE_GRAPH_DIR = os.path.join(_BACKEND_DIR, "offline_routing", "dist")
_ARVG_MAGIC = b"ARVG"
_ARVS_MAGIC = b"ARVS"
_MANIFEST_CACHE_TTL_SECONDS = 600.0  # 10-minute backend manifest cache (Render efficiency)
_MANIFEST_CACHE: Dict[str, Any] = {
    "data": None,
    "fetched_at": 0.0,
    "source": None,
    "mtime": None,
}


def clear_offline_manifest_cache() -> None:
    """Clear the in-memory 10-minute manifest cache (used on manual refresh or tests)."""
    _MANIFEST_CACHE["data"] = None
    _MANIFEST_CACHE["fetched_at"] = 0.0
    _MANIFEST_CACHE["source"] = None
    _MANIFEST_CACHE["mtime"] = None


def _is_binary_proxy_disabled() -> bool:
    val = os.environ.get("ARRAIVO_DISABLE_BINARY_PROXY", "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _decorate_manifest_with_release_urls(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Attach runtime GitHub Releases or Cloudflare R2 URLs if configured."""
    base_url = (
        os.environ.get("ARRAIVO_GITHUB_RELEASE_BASE_URL", "").strip().rstrip("/")
        or os.environ.get("ARRAIVO_R2_PUBLIC_BASE_URL", "").strip().rstrip("/")
    )
    out = json.loads(json.dumps(manifest))
    if not base_url:
        return out

    out["github_release_base_url"] = base_url
    out["release_base_url"] = base_url

    def _patch_file_obj(fobj: Dict[str, Any]) -> None:
        fname = os.path.basename(str(fobj.get("name", "")))
        rel_path = str(fobj.get("path") or fname).lstrip("/")
        if fname:
            gh_url = f"{base_url}/{fname}"
            fobj.setdefault("local_url", f"/api/offline/graph/{rel_path}" if "/" in rel_path else f"/api/offline/graph/{fname}")
            fobj["github_release_url"] = gh_url
            fobj["url"] = gh_url

    for fobj in out.get("files", []):
        _patch_file_obj(fobj)
    for pack in out.get("packs", []):
        for fobj in pack.get("files", []):
            _patch_file_obj(fobj)
    for asset in out.get("release_assets", []):
        aname = os.path.basename(str(asset.get("asset_name", "")))
        if aname and not asset.get("github_url"):
            asset["github_url"] = f"{base_url}/{aname}"
    return out


def _load_manifest_dict(force_refresh: bool = False) -> Tuple[Dict[str, Any], str]:
    """Load manifest with a 10-minute cache from ARRAIVO_MANIFEST_URL or local dist/manifest.json."""
    now = time.time()
    remote_url = os.environ.get("ARRAIVO_MANIFEST_URL", "").strip()
    local_manifest_path = os.path.join(OFFLINE_GRAPH_DIR, "manifest.json")

    if remote_url:
        if (
            not force_refresh
            and _MANIFEST_CACHE["data"] is not None
            and _MANIFEST_CACHE["source"] == remote_url
            and (now - float(_MANIFEST_CACHE["fetched_at"])) < _MANIFEST_CACHE_TTL_SECONDS
        ):
            return _decorate_manifest_with_release_urls(_MANIFEST_CACHE["data"]), "cache_remote"
        try:
            req = urllib.request.Request(
                remote_url,
                headers={"User-Agent": "ArraivoBackend/3.0", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                if resp.status == 200:
                    parsed = json.loads(resp.read().decode("utf-8"))
                    _MANIFEST_CACHE.update({
                        "data": parsed,
                        "fetched_at": now,
                        "source": remote_url,
                        "mtime": None,
                    })
                    return _decorate_manifest_with_release_urls(parsed), "remote_url"
        except Exception as exc:
            logging.warning("Remote manifest fetch failed (%s), falling back to cache/local: %s", remote_url, exc)
            if _MANIFEST_CACHE["data"] is not None and _MANIFEST_CACHE["source"] == remote_url:
                return _decorate_manifest_with_release_urls(_MANIFEST_CACHE["data"]), "stale_cache_remote"

    if not os.path.isfile(local_manifest_path):
        raise HTTPException(status_code=404, detail="Manifest not found")

    local_mtime = os.path.getmtime(local_manifest_path)
    if (
        not force_refresh
        and _MANIFEST_CACHE["data"] is not None
        and _MANIFEST_CACHE["source"] == local_manifest_path
        and _MANIFEST_CACHE["mtime"] == local_mtime
        and (now - float(_MANIFEST_CACHE["fetched_at"])) < _MANIFEST_CACHE_TTL_SECONDS
    ):
        return _decorate_manifest_with_release_urls(_MANIFEST_CACHE["data"]), "cache_local"

    try:
        with open(local_manifest_path, "r", encoding="utf-8") as f:
            parsed = json.load(f)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Invalid manifest JSON: {exc}")

    _MANIFEST_CACHE.update({
        "data": parsed,
        "fetched_at": now,
        "source": local_manifest_path,
        "mtime": local_mtime,
    })
    return _decorate_manifest_with_release_urls(parsed), "local_file"


def _resolve_manifest_file_path(fobj: Dict[str, Any], pack_id: str = "") -> Optional[str]:
    """Safely resolve a declared manifest file path (supporting states/<id>/... and legacy root bins)."""
    base_real = os.path.realpath(OFFLINE_GRAPH_DIR)
    candidates: List[str] = []

    raw_path = str(fobj.get("path") or "").strip().lstrip("/\\").replace("\\", "/")
    safe_name = os.path.basename(str(fobj.get("name") or "")).strip()
    effective_pid = str(fobj.get("pack_id") or pack_id or "").strip()

    if raw_path and ".." not in raw_path.split("/"):
        candidates.append(os.path.join(OFFLINE_GRAPH_DIR, raw_path.replace("/", os.sep)))
    if safe_name:
        if effective_pid:
            candidates.append(os.path.join(OFFLINE_GRAPH_DIR, "states", effective_pid, safe_name))
        candidates.append(os.path.join(OFFLINE_GRAPH_DIR, safe_name))

    for cand in candidates:
        real_cand = os.path.realpath(cand)
        if real_cand != base_real and real_cand.startswith(base_real + os.sep) and os.path.isfile(real_cand):
            return real_cand
    return None


def _verify_binary_file_quick(path: Optional[str], role: str, expected_size: int, verify_sha: bool = False, expected_sha: str = "") -> Tuple[bool, str]:
    if not path or not os.path.isfile(path):
        return False, "missing_file"
    actual_size = os.path.getsize(path)
    if actual_size <= 0:
        return False, "empty_file"
    if expected_size > 0 and actual_size != expected_size:
        return False, f"size_mismatch:{actual_size}!={expected_size}"
    try:
        with open(path, "rb") as fh:
            hdr = fh.read(36)
        if len(hdr) < 8:
            return False, "truncated_header"
        magic, ver = struct.unpack("<4sI", hdr[:8])
        expected_magic = _ARVG_MAGIC if role == "roads" else (_ARVS_MAGIC if role == "spatial" else None)
        if expected_magic is not None and magic != expected_magic:
            return False, f"bad_magic:{magic!r}"
        if ver != 2:
            return False, f"unsupported_version:{ver}"
    except Exception as exc:
        return False, f"read_error:{exc}"
    if verify_sha and expected_sha:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1048576)
                if not chunk:
                    break
                h.update(chunk)
        if h.hexdigest().lower() != expected_sha.lower():
            return False, "sha256_mismatch"
    return True, "ok"


def _point_in_pack_bbox(lat: float, lng: float, bbox: Dict[str, Any], pad: float = 0.05) -> bool:
    try:
        return (
            float(bbox["min_lat"]) - pad <= lat <= float(bbox["max_lat"]) + pad
            and float(bbox["min_lng"]) - pad <= lng <= float(bbox["max_lng"]) + pad
        )
    except Exception:
        return False


def _bboxes_overlap(b1: Dict[str, Any], b2: Dict[str, Any], pad: float = 0.03) -> bool:
    try:
        return not (
            float(b1["max_lat"]) + pad < float(b2["min_lat"])
            or float(b2["max_lat"]) + pad < float(b1["min_lat"])
            or float(b1["max_lng"]) + pad < float(b2["min_lng"])
            or float(b2["max_lng"]) + pad < float(b1["min_lng"])
        )
    except Exception:
        return False


def _lookup_states_for_point(lat: Optional[float], lng: Optional[float]) -> List[str]:
    if lat is None or lng is None:
        return []
    try:
        from offline_routing.state_boundaries import find_states_containing_point
        return find_states_containing_point(lat, lng, use_buffer=True)
    except Exception:
        return []


def _find_corridor_states_bfs(
    orig_states: List[str],
    dest_states: List[str],
    manifest: Dict[str, Any],
    built_non_bb_states: set,
) -> Tuple[List[str], bool]:
    """Compute shortest connecting state chain (origin -> intermediate -> destination) via adjacency/bboxes."""
    from collections import deque

    if not orig_states or not dest_states:
        combined = []
        for s in orig_states + dest_states:
            if s not in combined:
                combined.append(s)
        return combined, bool(combined)

    if set(orig_states) & set(dest_states):
        common = next(s for s in orig_states if s in dest_states)
        return [common], True

    geo_nbrs: Dict[str, List[str]] = {}
    adj_meta = manifest.get("state_adjacency") or {}
    for sa, mp in adj_meta.items():
        if isinstance(mp, dict):
            geo_nbrs.setdefault(sa, [])
            for sb in mp.keys():
                if sb not in geo_nbrs[sa]:
                    geo_nbrs[sa].append(sb)
    try:
        from offline_routing.state_boundaries import load_state_boundaries
        from offline_routing.state_config import BOUNDARIES_FILE
        if os.path.isfile(BOUNDARIES_FILE):
            bdata = load_state_boundaries(BOUNDARIES_FILE).get("states", {})
            sids = list(bdata.keys())
            for i in range(len(sids)):
                sa = sids[i]
                ba = bdata[sa]["bbox"]
                for j in range(i + 1, len(sids)):
                    sb = sids[j]
                    bb = bdata[sb]["bbox"]
                    if not (
                        ba["max_lat"] + 0.02 < bb["min_lat"]
                        or bb["max_lat"] + 0.02 < ba["min_lat"]
                        or ba["max_lng"] + 0.02 < bb["min_lng"]
                        or bb["max_lng"] + 0.02 < ba["min_lng"]
                    ):
                        geo_nbrs.setdefault(sa, [])
                        geo_nbrs.setdefault(sb, [])
                        if sb not in geo_nbrs[sa]:
                            geo_nbrs[sa].append(sb)
                        if sa not in geo_nbrs[sb]:
                            geo_nbrs[sb].append(sa)
    except Exception:
        pass

    def _bfs(allowed: Optional[set]) -> Optional[List[str]]:
        dest_set = set(dest_states)
        q: deque = deque()
        seen = set()
        for s in orig_states:
            if allowed is None or s in allowed:
                q.append([s])
                seen.add(s)
        while q:
            path = q.popleft()
            cur = path[-1]
            if cur in dest_set:
                return path
            for nb in geo_nbrs.get(cur, []):
                if nb in seen:
                    continue
                if allowed is not None and nb not in allowed:
                    continue
                seen.add(nb)
                q.append(path + [nb])
        return None

    built_chain = _bfs(built_non_bb_states)
    if built_chain:
        return built_chain, True

    full_chain = _bfs(None)
    if full_chain:
        return full_chain, False

    combined = []
    for s in orig_states + dest_states:
        if s not in combined:
            combined.append(s)
    return combined, False


def _select_pack_ids_detailed(
    manifest: Dict[str, Any],
    lat: Optional[float],
    lng: Optional[float],
    dest_lat: Optional[float],
    dest_lng: Optional[float],
    include_backbone: bool = True,
) -> Dict[str, Any]:
    """Select exact minimal state packages (including intermediate corridor states) via official OSM polygons."""
    packs = manifest.get("packs", [])
    pack_map = {p.get("pack_id"): p for p in packs if p.get("pack_id")}

    if lat is None and lng is None and dest_lat is None and dest_lng is None:
        defaults = [pid for pid in manifest.get("default_pack_ids", []) if pid in pack_map]
        if not defaults and packs:
            defaults = [packs[0]["pack_id"]]
        return {
            "recommended_pack_ids": defaults,
            "needed_state_ids": defaults,
            "missing_state_ids": [],
            "missing_ut_ids": [],
        }

    orig_states = _lookup_states_for_point(lat, lng)
    dest_states = _lookup_states_for_point(dest_lat, dest_lng)
    missing_uts: List[str] = []
    try:
        from offline_routing.state_boundaries import find_union_territories_containing_point
        from offline_routing.state_config import UNION_TERRITORIES_CONFIG

        import logging
        for pt_la, pt_ln, pt_states in ((lat, lng, orig_states), (dest_lat, dest_lng, dest_states)):
            if pt_la is not None and pt_ln is not None and not pt_states:
                ut_hits = find_union_territories_containing_point(pt_la, pt_ln, use_buffer=True)
                for uid in ut_hits:
                    ucfg = UNION_TERRITORIES_CONFIG.get(uid)
                    if ucfg and ucfg.integration_strategy == "multi_enclave_with_host_states":
                        # Host-enclave UT inside built surrounding state (e.g. Puducherry <-> Tamil Nadu)
                        for hs in ucfg.adjacent_states:
                            if hs in pack_map and hs not in pt_states:
                                pt_states.append(hs)
                                break
                    if uid not in pack_map and uid not in missing_uts:
                        missing_uts.append(uid)
    except Exception as exc:
        logging.getLogger(__name__).warning("UT lookup failed in select-packs: %s", exc)

    built_non_bb_set = {pid for pid, p in pack_map.items() if not p.get("is_backbone")}

    needed_states, corridor_connected_in_built = _find_corridor_states_bfs(
        orig_states, dest_states, manifest, built_non_bb_set
    )

    built_state_matches = [sid for sid in needed_states if sid in pack_map and not pack_map[sid].get("is_backbone")]
    missing_states = [sid for sid in needed_states if sid not in pack_map]

    orig_covered_by_built = any(s in built_state_matches for s in orig_states) if (lat is not None and lng is not None) else True
    dest_covered_by_built = any(s in built_state_matches for s in dest_states) if (dest_lat is not None and dest_lng is not None) else True

    selected: List[str] = list(built_state_matches)
    fully_covered_directly = (
        orig_covered_by_built
        and dest_covered_by_built
        and not missing_states
        and bool(selected)
        and corridor_connected_in_built
    )

    if not fully_covered_directly:
        # Check non-backbone legacy regional packs only for points not covered by a built state pack
        def _add_best_legacy_non_backbone(pt_lat: Optional[float], pt_lng: Optional[float]) -> None:
            if pt_lat is None or pt_lng is None:
                return
            matches = []
            for p in packs:
                pid = p.get("pack_id", "")
                if p.get("is_backbone") or pid in built_state_matches:
                    continue
                bbox = p.get("bbox") or {}
                if _point_in_pack_bbox(pt_lat, pt_lng, bbox):
                    area = max(0.01, (float(bbox["max_lat"]) - float(bbox["min_lat"])) * (float(bbox["max_lng"]) - float(bbox["min_lng"])))
                    matches.append((area, pid))
            matches.sort(key=lambda x: x[0])
            if matches and matches[0][1] not in selected:
                selected.append(matches[0][1])

        if not orig_covered_by_built:
            _add_best_legacy_non_backbone(lat, lng)
        if not dest_covered_by_built:
            _add_best_legacy_non_backbone(dest_lat, dest_lng)

        if include_backbone:
            for p in packs:
                if p.get("is_backbone") and p.get("pack_id") not in selected:
                    selected.insert(0, p["pack_id"])

    if not selected and not needed_states and not missing_uts:
        for pid in manifest.get("default_pack_ids", []):
            if pid in pack_map and pid not in selected:
                selected.append(pid)

    return {
        "recommended_pack_ids": selected,
        "needed_state_ids": needed_states,
        "missing_state_ids": missing_states,
        "missing_ut_ids": missing_uts,
    }


def _select_pack_ids_for_coordinates(
    manifest: Dict[str, Any],
    lat: Optional[float],
    lng: Optional[float],
    dest_lat: Optional[float],
    dest_lng: Optional[float],
    include_backbone: bool = True,
) -> List[str]:
    return _select_pack_ids_detailed(
        manifest, lat, lng, dest_lat, dest_lng, include_backbone=include_backbone
    )["recommended_pack_ids"]


def _allowed_graph_filenames(manifest: Dict[str, Any]) -> Dict[str, Tuple[Dict[str, Any], str]]:
    """Map filename OR relative path -> `(file_obj, pack_id)` for all manifest-declared files."""
    allowed: Dict[str, Tuple[Dict[str, Any], str]] = {}
    for fobj in manifest.get("files", []):
        name = os.path.basename(str(fobj.get("name", "")))
        rel = str(fobj.get("path") or "").strip().lstrip("/\\").replace("\\", "/")
        pid = str(fobj.get("pack_id") or "")
        if name:
            allowed[name] = (fobj, pid)
        if rel:
            allowed[rel] = (fobj, pid)
    for p in manifest.get("packs", []):
        pid = str(p.get("pack_id") or "")
        for fobj in p.get("files", []):
            name = os.path.basename(str(fobj.get("name", "")))
            rel = str(fobj.get("path") or "").strip().lstrip("/\\").replace("\\", "/")
            if name:
                allowed[name] = (fobj, pid)
            if rel:
                allowed[rel] = (fobj, pid)
    return allowed


@app.api_route("/api/offline/graph/manifest", methods=["GET", "HEAD"])
@app.api_route("/api/offline/graph/manifest.json", methods=["GET", "HEAD"])
def get_graph_manifest(
    request: Request,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    dest_lat: Optional[float] = None,
    dest_lng: Optional[float] = None,
    pack_ids: Optional[str] = None,
    refresh: bool = False,
    include_backbone: bool = True,
):
    manifest, cache_source = _load_manifest_dict(force_refresh=refresh)

    if lat is None and lng is None and dest_lat is None and dest_lng is None and not pack_ids:
        payload_bytes = json.dumps(manifest, indent=2).encode("utf-8")
        if request.method == "HEAD":
            return Response(
                status_code=200,
                media_type="application/json",
                headers={
                    "Content-Length": str(len(payload_bytes)),
                    "Accept-Ranges": "bytes",
                    "X-Manifest-Source": cache_source,
                    "Cache-Control": "public, max-age=600",
                },
            )
        return Response(
            content=payload_bytes,
            status_code=200,
            media_type="application/json",
            headers={
                "X-Manifest-Source": cache_source,
                "Cache-Control": "public, max-age=600",
            },
        )

    if pack_ids:
        requested = [x.strip() for x in pack_ids.split(",") if x.strip()]
        sel_detail = {"needed_state_ids": requested, "missing_state_ids": []}
    else:
        sel_detail = _select_pack_ids_detailed(
            manifest, lat, lng, dest_lat, dest_lng, include_backbone=include_backbone
        )
        requested = sel_detail["recommended_pack_ids"]

    filtered_packs = [p for p in manifest.get("packs", []) if p.get("pack_id") in requested]
    filtered_files = []
    for p in filtered_packs:
        filtered_files.extend(p.get("files", []))
    out = dict(manifest)
    out["selected_pack_ids"] = requested
    out["needed_state_ids"] = sel_detail["needed_state_ids"]
    out["missing_state_ids"] = sel_detail["missing_state_ids"]
    out["packs"] = filtered_packs
    out["files"] = filtered_files
    return JSONResponse(content=out, headers={"X-Manifest-Source": cache_source})


@app.get("/api/offline/graph/select-packs")
def select_regional_graph_packs(
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    dest_lat: Optional[float] = None,
    dest_lng: Optional[float] = None,
    installed_packs: Optional[str] = None,
    include_backbone: bool = True,
    refresh: bool = False,
):
    """Returns selective pack IDs needed for origin->intermediate->dest corridor, skipping already-installed packs."""
    manifest, _ = _load_manifest_dict(force_refresh=refresh)
    sel_detail = _select_pack_ids_detailed(
        manifest, lat, lng, dest_lat, dest_lng, include_backbone=include_backbone
    )
    installed_set = {x.strip() for x in (installed_packs or "").split(",") if x.strip()}
    required_ids = sel_detail["recommended_pack_ids"]
    already_installed = [pid for pid in required_ids if pid in installed_set]
    download_ids = [pid for pid in required_ids if pid not in installed_set]
    pack_ids = download_ids if installed_packs is not None else required_ids

    pack_map = {p["pack_id"]: p for p in manifest.get("packs", [])}
    selected_packs = []
    total_bytes = 0
    for pid in pack_ids:
        p = pack_map.get(pid)
        if not p:
            continue
        files_ready = all(
            _resolve_manifest_file_path(f, pid) is not None
            for f in p.get("files", [])
        )
        total_bytes += int(p.get("total_size_bytes", 0))
        selected_packs.append({
            "pack_id": pid,
            "state": p.get("state", pid),
            "is_backbone": bool(p.get("is_backbone", False)),
            "bbox": p.get("bbox"),
            "adjacent_states": p.get("adjacent_states", []),
            "total_size_bytes": p.get("total_size_bytes", 0),
            "available_on_server": files_ready,
            "files": p.get("files", []),
        })
    ut_hits: List[str] = []
    try:
        from offline_routing.state_boundaries import find_union_territories_containing_point
        for pt_la, pt_ln in ((lat, lng), (dest_lat, dest_lng)):
            if pt_la is not None and pt_ln is not None:
                for uid in find_union_territories_containing_point(pt_la, pt_ln, use_buffer=True):
                    if uid not in ut_hits:
                        ut_hits.append(uid)
    except Exception:
        pass
    return {
        "recommended_pack_ids": pack_ids,
        "required_pack_ids": required_ids,
        "already_installed_pack_ids": already_installed,
        "download_pack_ids": download_ids,
        "needed_state_ids": sel_detail["needed_state_ids"],
        "missing_state_ids": sel_detail["missing_state_ids"],
        "missing_ut_ids": sel_detail.get("missing_ut_ids", []),
        "union_territories": ut_hits,
        "total_size_bytes": total_bytes,
        "total_size_mb": round(total_bytes / (1024 * 1024), 2),
        "packs": selected_packs,
    }


@app.api_route("/api/offline/graph/metadata", methods=["GET", "HEAD"])
@app.api_route("/api/offline/graph/metadata.json", methods=["GET", "HEAD"])
def get_graph_metadata(request: Request):
    meta_path = os.path.join(OFFLINE_GRAPH_DIR, "metadata.json")
    if not os.path.isfile(meta_path):
        raise HTTPException(status_code=404, detail="Metadata not found")
    if request.method == "HEAD":
        return Response(
            status_code=200,
            media_type="application/json",
            headers={"Content-Length": str(os.path.getsize(meta_path)), "Accept-Ranges": "bytes"},
        )
    return FileResponse(meta_path, media_type="application/json")


@app.get("/api/offline/graph/states")
def list_configured_states(refresh: bool = False):
    """List all 28 configured Indian states + 8 union territories and live built/validated availability."""
    from offline_routing.state_config import (
        REQUIRED_STATE_IDS,
        REQUIRED_UT_IDS,
        STATES_CONFIG,
        UNION_TERRITORIES_CONFIG,
    )

    built_map: Dict[str, Dict[str, Any]] = {}
    manifest_error = None
    try:
        manifest, _ = _load_manifest_dict(force_refresh=refresh)
        built_map = {p.get("pack_id"): p for p in manifest.get("packs", []) if p.get("pack_id")}
    except HTTPException as exc:
        manifest_error = exc.detail

    states_out = []
    for sid in REQUIRED_STATE_IDS:
        cfg = STATES_CONFIG[sid]
        mp = built_map.get(sid)
        is_built = bool(mp and mp.get("available", True))
        states_out.append({
            "state_id": sid,
            "state_name": cfg.state_name,
            "iso_code": cfg.iso_code,
            "osm_relation_id": cfg.osm_relation_id,
            "default_download": cfg.default_download,
            "built": is_built,
            "validated": bool(mp.get("validated", False)) if mp else False,
            "validation_status": mp.get("validation_status", "validated" if (mp and mp.get("validated")) else "unbuilt") if mp else "unbuilt",
            "adjacent_states": mp.get("adjacent_states", []) if mp else [],
            "required_state_packages": mp.get("required_state_packages", []) if mp else [],
            "turn_restriction_count": mp.get("turn_restriction_count", 0) if mp else 0,
            "bbox": mp.get("bbox") if mp else None,
            "total_size_bytes": mp.get("total_size_bytes", 0) if mp else 0,
            "boundary_connection_count": mp.get("boundary_connection_count", 0) if mp else 0,
            "files": mp.get("files", []) if mp else [],
        })
    uts_out = [
        {
            **UNION_TERRITORIES_CONFIG[uid].to_dict(),
            "built": bool(built_map.get(uid)),
            "status": "built" if built_map.get(uid) else "planned_or_host_enclave",
        }
        for uid in REQUIRED_UT_IDS
    ]
    return {
        "total_configured_states": len(REQUIRED_STATE_IDS),
        "total_configured_union_territories": len(REQUIRED_UT_IDS),
        "built_state_count": sum(1 for s in states_out if s["built"]),
        "unbuilt_state_count": sum(1 for s in states_out if not s["built"]),
        "manifest_notice": manifest_error,
        "states": states_out,
        "union_territories": uts_out,
    }


@app.get("/api/offline/graph/status")
def get_graph_package_status(
    verify_sha256: bool = Query(default=False, description="Perform full SHA-256 hash verification of binary packs"),
    refresh: bool = Query(default=False, description="Bypass 10-minute manifest cache"),
):
    """
    Validates actual installed binary graph files on disk against manifest.json
    (existence, exact byte size, ARVG/ARVS v2 headers, and optional SHA-256).
    """
    manifest_path = os.path.join(OFFLINE_GRAPH_DIR, "manifest.json")
    has_remote = bool(os.environ.get("ARRAIVO_MANIFEST_URL", "").strip())
    if not os.path.isfile(manifest_path) and not has_remote:
        return {
            "ready": False,
            "status": "not_built",
            "installed_packs": [],
            "missing_packs": [],
            "corrupt_packs": [],
            "router_loaded": bool(_OFFLINE_ROUTER and getattr(_OFFLINE_ROUTER, "is_loaded", False)),
        }
    try:
        manifest, cache_source = _load_manifest_dict(force_refresh=refresh)
        packs = manifest.get("packs", [])
        default_ids = set(manifest.get("default_pack_ids", []))
        installed_packs: List[str] = []
        missing_packs: List[str] = []
        corrupt_packs: List[str] = []
        pack_details: Dict[str, Any] = {}

        for p in packs:
            pid = p.get("pack_id", "")
            files = p.get("files", [])
            if not pid or len(files) < 2:
                continue
            pack_ok = True
            pack_missing = False
            file_errors: Dict[str, str] = {}
            for fo in files:
                fname = os.path.basename(str(fo.get("name", "")))
                fpath = _resolve_manifest_file_path(fo, pid)
                role = fo.get("role", "")
                exp_sz = int(fo.get("size_bytes", 0))
                exp_sha = str(fo.get("sha256", ""))
                ok, reason = _verify_binary_file_quick(fpath, role, exp_sz, verify_sha=verify_sha256, expected_sha=exp_sha)
                if not ok:
                    pack_ok = False
                    if reason == "missing_file":
                        pack_missing = True
                    file_errors[fname] = reason
            if pack_ok:
                installed_packs.append(pid)
                pack_details[pid] = {
                    "status": "installed",
                    "state": p.get("state", pid),
                    "is_backbone": bool(p.get("is_backbone", False)),
                    "boundary_connection_count": p.get("boundary_connection_count", 0),
                }
            elif pack_missing and not any(v != "missing_file" for v in file_errors.values()):
                missing_packs.append(pid)
                pack_details[pid] = {"status": "missing", "errors": file_errors}
            else:
                corrupt_packs.append(pid)
                pack_details[pid] = {"status": "corrupt", "errors": file_errors}

        defaults_ok = bool(installed_packs) and all(d in installed_packs for d in default_ids)
        router_loaded = bool(_OFFLINE_ROUTER and getattr(_OFFLINE_ROUTER, "is_loaded", False))
        return {
            "ready": defaults_ok,
            "default_packs_ready": defaults_ok,
            "status": "ready" if defaults_ok else ("incomplete" if installed_packs else "missing_binaries"),
            "graph_version": manifest.get("graph_version"),
            "format_version": manifest.get("format_version"),
            "cache_ttl_seconds": int(_MANIFEST_CACHE_TTL_SECONDS),
            "manifest_source": cache_source,
            "binary_proxy_disabled": _is_binary_proxy_disabled(),
            "installed_packs": installed_packs,
            "missing_packs": missing_packs,
            "corrupt_packs": corrupt_packs,
            "unbuilt_state_ids": manifest.get("unbuilt_state_ids", []),
            "pack_details": pack_details,
            "router_loaded": router_loaded,
            "router_packs": list(_OFFLINE_ROUTER.packs.keys()) if router_loaded else [],
            "manifest": manifest,
        }
    except Exception as e:
        return {"ready": False, "status": "error", "error": str(e)}


def _stream_file_range(file_path: str, start: int, end: int, chunk_size: int = 1048576):
    remaining = end - start + 1
    with open(file_path, "rb") as f:
        f.seek(start)
        while remaining > 0:
            to_read = min(chunk_size, remaining)
            data = f.read(to_read)
            if not data:
                break
            remaining -= len(data)
            yield data


def _serve_graph_artifact(
    target_path: Optional[str],
    safe_name: str,
    request: Request,
    file_entry: Optional[Dict[str, Any]] = None,
    redirect_to_release: bool = False,
):
    ext_url = (file_entry or {}).get("github_release_url")
    if not ext_url and file_entry:
        cand_url = str(file_entry.get("url") or "")
        if cand_url.startswith("http://") or cand_url.startswith("https://"):
            ext_url = cand_url

    if _is_binary_proxy_disabled() and safe_name.endswith(".bin"):
        if ext_url:
            return RedirectResponse(url=ext_url, status_code=302)
        raise HTTPException(
            status_code=503,
            detail="Binary proxy disabled on backend; configure GitHub Release external download URL",
        )

    if redirect_to_release and ext_url:
        return RedirectResponse(url=ext_url, status_code=302)

    if not target_path or not os.path.isfile(target_path):
        raise HTTPException(status_code=404, detail=f"{safe_name} missing on server")

    media_type = "application/json" if safe_name.endswith(".json") else "application/octet-stream"
    file_size = os.path.getsize(target_path)
    base_headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'attachment; filename="{safe_name}"',
    }
    if ext_url:
        base_headers["X-GitHub-Release-Url"] = ext_url

    if request.method == "HEAD":
        return Response(
            status_code=200,
            media_type=media_type,
            headers={**base_headers, "Content-Length": str(file_size)},
        )

    range_header = request.headers.get("range") or request.headers.get("Range")
    if range_header:
        m = re.match(r"bytes=(\d*)-(\d*)$", range_header.strip())
        if not m or (m.group(1) == "" and m.group(2) == ""):
            raise HTTPException(status_code=416, detail="Invalid Range header", headers={"Content-Range": f"bytes */{file_size}"})
        start_str, end_str = m.group(1), m.group(2)
        if start_str == "":
            suffix = int(end_str)
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_str)
            end = int(end_str) if end_str != "" else file_size - 1
        if start >= file_size or start > end or end >= file_size:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{file_size}", "Accept-Ranges": "bytes"},
            )
        content_len = end - start + 1
        return StreamingResponse(
            _stream_file_range(target_path, start, end),
            status_code=206,
            media_type=media_type,
            headers={
                **base_headers,
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_len),
            },
        )

    return StreamingResponse(
        _stream_file_range(target_path, 0, file_size - 1),
        status_code=200,
        media_type=media_type,
        headers={**base_headers, "Content-Length": str(file_size)},
    )


@app.api_route("/api/offline/graph/states/{state_id}/{filename}", methods=["GET", "HEAD"])
def download_state_graph_file(
    state_id: str,
    filename: str,
    request: Request,
    redirect: bool = False,
):
    """Serves state-specific ARVG/ARVS binaries, metadata.json, or validation_report.json with HTTP 206 resume."""
    if not re.fullmatch(r"[a-z_]+", state_id):
        raise HTTPException(status_code=400, detail="Invalid state ID")
    safe_name = os.path.basename(filename)
    if safe_name != filename or ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    base_state_dir = os.path.realpath(os.path.join(OFFLINE_GRAPH_DIR, "states", state_id))
    cand_path = os.path.realpath(os.path.join(base_state_dir, safe_name))
    if not cand_path.startswith(base_state_dir + os.sep):
        raise HTTPException(status_code=400, detail="Invalid state file path")

    if safe_name in ("metadata.json", "validation_report.json"):
        return _serve_graph_artifact(cand_path, safe_name, request, None, redirect_to_release=False)

    manifest, _ = _load_manifest_dict()
    rel_key = f"states/{state_id}/{safe_name}"
    allowed = _allowed_graph_filenames(manifest)
    entry_tuple = allowed.get(rel_key) or allowed.get(safe_name)
    if not entry_tuple or entry_tuple[1] != state_id:
        raise HTTPException(status_code=404, detail=f"{rel_key} not declared in manifest")

    fobj, pid = entry_tuple
    resolved = _resolve_manifest_file_path(fobj, pid)
    return _serve_graph_artifact(resolved, safe_name, request, fobj, redirect_to_release=redirect)


@app.api_route("/api/offline/graph/{filename}", methods=["GET", "HEAD"])
def download_graph_binary(filename: str, request: Request, redirect: bool = False):
    """
    Serves any binary graph pack listed in manifest.json (with HEAD, HTTP 206 Range resume,
    state-directory path resolution, and optional GitHub Release external redirect).
    """
    safe_name = os.path.basename(filename)
    if safe_name != filename or ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    if safe_name in ("india_roads.bin", "india_spatial_index.bin"):
        direct_path = os.path.join(OFFLINE_GRAPH_DIR, safe_name)
        return _serve_graph_artifact(direct_path, safe_name, request, None, redirect_to_release=False)

    manifest, _ = _load_manifest_dict()
    allowed = _allowed_graph_filenames(manifest)
    if safe_name not in allowed:
        raise HTTPException(status_code=404, detail=f"{safe_name} not declared in manifest")

    fobj, pid = allowed[safe_name]
    target_path = _resolve_manifest_file_path(fobj, pid)
    return _serve_graph_artifact(target_path, safe_name, request, fobj, redirect_to_release=redirect)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)


