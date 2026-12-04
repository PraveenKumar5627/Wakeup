"""Dynamic Route Rerouting & 4-Tier Routing Priority Manager for Arraivo.

Routing Priority:
  1. offline_astar  (local real OSM graph)
  2. online_osrm    (online OSRM fallback when offline graph unavailable/out-of-coverage)
  3. cached_road    (last verified route trimmed along cached polyline)
  4. unavailable    (explicitly blocks false straight-line alarm triggering)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .map_matcher import (
    GpsMapMatcher,
    MapMatchResult,
    MatchStatus,
    PrevMatchState,
    haversine_meters,
    project_point_to_polyline,
)


class RouteSource(str, Enum):
    OFFLINE_ASTAR = "offline_astar"
    ONLINE_OSRM = "online_osrm"
    CACHED_ROAD = "cached_road"
    UNAVAILABLE = "unavailable"


def source_to_route_type(source: RouteSource) -> str:
    if source in (RouteSource.OFFLINE_ASTAR, RouteSource.ONLINE_OSRM):
        return "road"
    if source == RouteSource.CACHED_ROAD:
        return "cached_road"
    return "unavailable"


@dataclass
class RouteResponse:
    valid: bool
    distance_km: Optional[float]
    duration_min: Optional[float]
    duration_text: str
    route_source: RouteSource
    route_type: str
    is_verified_road: bool
    geometry: List[Tuple[float, float]] = field(default_factory=list)
    edge_ids: List[int] = field(default_factory=list)
    matched_start: Optional[Tuple[float, float]] = None
    matched_dest: Optional[Tuple[float, float]] = None
    error_reason: str = ""
    rerouted: bool = False
    off_route_distance_m: float = 0.0
    match_status: str = ""
    pack_id: str = ""
    required_states: List[str] = field(default_factory=list)
    missing_state_packs: List[str] = field(default_factory=list)


@dataclass
class ActiveRouteState:
    dest_lat: float
    dest_lng: float
    geometry: List[Tuple[float, float]]
    total_distance_m: float
    duration_sec: float
    route_source: RouteSource
    edge_ids: List[int] = field(default_factory=list)
    last_progress_m: float = 0.0
    last_reroute_ts_ms: int = 0
    consecutive_off_route: int = 0
    prev_match: Optional[PrevMatchState] = None


class TripRouteManager:
    """Manages active trip routing, on-route progress tracking, deviation detection, and fallback."""

    ON_ROUTE_BASE_TOLERANCE_M = 45.0
    OFF_ROUTE_BASE_THRESHOLD_M = 75.0
    EXTREME_DEVIATION_M = 350.0
    REROUTE_COOLDOWN_MS = 10_000
    OFF_ROUTE_HYSTERESIS_COUNT = 2
    CACHED_MAX_OFF_CORRIDOR_M = 1_500.0

    def __init__(
        self,
        matcher: Optional[GpsMapMatcher] = None,
        offline_route_fn: Optional[Callable[[float, float, float, float, Optional[float]], Optional[Dict]]] = None,
        online_route_fn: Optional[Callable[[float, float, float, float], Optional[Dict]]] = None,
        cached_route_getter: Optional[Callable[[], Optional[Dict]]] = None,
        required_states_fn: Optional[Callable[[float, float, float, float], Dict]] = None,
    ):
        self.matcher = matcher or GpsMapMatcher()
        self.offline_route_fn = offline_route_fn
        self.online_route_fn = online_route_fn
        self.cached_route_getter = cached_route_getter
        self.required_states_fn = required_states_fn
        self.active_state: Optional[ActiveRouteState] = None

    def reset(self) -> None:
        self.active_state = None

    def compute_route_with_priority(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
        bearing_deg: Optional[float] = None,
        offline_precondition_error: str = "",
    ) -> RouteResponse:
        """Execute strict 4-tier routing priority without Haversine disguise."""
        errors: List[str] = []
        if offline_precondition_error:
            errors.append(offline_precondition_error)

        req_states: List[str] = []
        miss_states: List[str] = []
        if self.required_states_fn is not None:
            try:
                st_info = self.required_states_fn(origin_lat, origin_lng, dest_lat, dest_lng) or {}
                req_states = list(st_info.get("required_states") or [])
                miss_states = list(st_info.get("missing_states") or [])
            except Exception:
                pass

        # Tier 1: Offline India Graph + A*
        if self.offline_route_fn is not None:
            try:
                res = self.offline_route_fn(origin_lat, origin_lng, dest_lat, dest_lng, bearing_deg)
                if res and res.get("valid") and res.get("distance_km", 0) >= 0:
                    dist_km = round(float(res["distance_km"]), 2)
                    dur_min = round(float(res.get("duration_min", 0.0)), 1)
                    return RouteResponse(
                        valid=True,
                        distance_km=dist_km,
                        duration_min=dur_min,
                        duration_text=str(res.get("duration_text") or self._format_duration(dur_min)),
                        route_source=RouteSource.OFFLINE_ASTAR,
                        route_type="road",
                        is_verified_road=True,
                        geometry=list(res.get("geometry") or []),
                        edge_ids=list(res.get("edge_ids") or []),
                        matched_start=res.get("matched_start"),
                        matched_dest=res.get("matched_dest"),
                        rerouted=True,
                        pack_id=str(res.get("pack_id") or ""),
                        required_states=req_states,
                        missing_state_packs=[],
                    )
                if res and res.get("error_reason"):
                    err_r = str(res["error_reason"])
                    errors.append(f"offline:{err_r}")
                    if err_r.startswith("missing_state_pack:"):
                        ms = err_r.split(":", 1)[1].strip()
                        if ms and ms not in miss_states:
                            miss_states.append(ms)
            except Exception as exc:
                errors.append(f"offline_err:{exc}")

        # Tier 2: Online OSRM fallback
        if self.online_route_fn is not None:
            try:
                res = self.online_route_fn(origin_lat, origin_lng, dest_lat, dest_lng)
                if res and res.get("valid") and res.get("distance_km", 0) >= 0:
                    dist_km = round(float(res["distance_km"]), 2)
                    dur_min = round(float(res.get("duration_min", 0.0)), 1)
                    return RouteResponse(
                        valid=True,
                        distance_km=dist_km,
                        duration_min=dur_min,
                        duration_text=str(res.get("duration_text") or self._format_duration(dur_min)),
                        route_source=RouteSource.ONLINE_OSRM,
                        route_type="road",
                        is_verified_road=True,
                        geometry=list(res.get("geometry") or []),
                        rerouted=True,
                    )
                if res and res.get("error_reason"):
                    errors.append(f"online:{res['error_reason']}")
            except Exception as exc:
                errors.append(f"online_err:{exc}")

        # Tier 3: Cached verified road route (trimmed along cached geometry if nearby)
        cached = self.cached_route_getter() if self.cached_route_getter else None
        if cached and cached.get("geometry") and cached.get("total_distance_km", 0) > 0:
            geom = cached["geometry"]
            total_m = float(cached["total_distance_km"]) * 1000.0
            perp_m, _, _, _, prog_m, rem_m, _ = project_point_to_polyline(
                origin_lat, origin_lng, geom, total_m
            )
            if perp_m <= self.CACHED_MAX_OFF_CORRIDOR_M:
                rem_km = round(max(0.0, rem_m / 1000.0), 2)
                total_min = float(cached.get("duration_min") or (cached["total_distance_km"] / 45.0 * 60.0))
                rem_ratio = (rem_m / total_m) if total_m > 0 else 1.0
                dur_min = round(max(0.0, total_min * rem_ratio), 1)
                return RouteResponse(
                    valid=True,
                    distance_km=rem_km,
                    duration_min=dur_min,
                    duration_text=self._format_duration(dur_min),
                    route_source=RouteSource.CACHED_ROAD,
                    route_type="cached_road",
                    is_verified_road=True,
                    geometry=list(geom),
                    error_reason="; ".join(errors),
                )
            errors.append(f"cached_too_far:{perp_m:.0f}m")

        # Tier 4: Explicit unavailable — never fabricate straight-line distance as road distance
        return RouteResponse(
            valid=False,
            distance_km=None,
            duration_min=None,
            duration_text="Unavailable",
            route_source=RouteSource.UNAVAILABLE,
            route_type="unavailable",
            is_verified_road=False,
            error_reason="; ".join(errors) if errors else "No verified offline, online, or cached route available",
            required_states=req_states,
            missing_state_packs=miss_states,
        )

    def update_position(
        self,
        lat: float,
        lng: float,
        dest_lat: float,
        dest_lng: float,
        *,
        timestamp_ms: int,
        accuracy_m: Optional[float] = None,
        bearing_deg: Optional[float] = None,
        speed_mps: Optional[float] = None,
        match_fn: Optional[Callable[[float, float, Optional[PrevMatchState]], MapMatchResult]] = None,
    ) -> RouteResponse:
        # Reset if destination changed
        if self.active_state is not None:
            if (
                abs(self.active_state.dest_lat - dest_lat) > 1e-4
                or abs(self.active_state.dest_lng - dest_lng) > 1e-4
            ):
                self.active_state = None

        prev_match = self.active_state.prev_match if self.active_state else None
        match_res: Optional[MapMatchResult] = None
        if match_fn is not None:
            match_res = match_fn(lat, lng, prev_match)
            if match_res.status == MatchStatus.GLITCH_REJECTED and self.active_state is not None:
                if self.active_state.prev_match is not None:
                    self.active_state.prev_match.consecutive_glitches += 1
                rem_km = round(
                    max(0.0, (self.active_state.total_distance_m - self.active_state.last_progress_m) / 1000.0),
                    2,
                )
                return RouteResponse(
                    valid=True,
                    distance_km=rem_km,
                    duration_min=round(self.active_state.duration_sec / 60.0, 1),
                    duration_text=self._format_duration(self.active_state.duration_sec / 60.0),
                    route_source=self.active_state.route_source,
                    route_type=source_to_route_type(self.active_state.route_source),
                    is_verified_road=True,
                    geometry=self.active_state.geometry,
                    edge_ids=self.active_state.edge_ids,
                    match_status=match_res.status.value,
                    error_reason=match_res.reason,
                )

        query_lat = match_res.snapped_lat if (match_res and match_res.valid and match_res.snapped_lat is not None) else lat
        query_lng = match_res.snapped_lng if (match_res and match_res.valid and match_res.snapped_lng is not None) else lng

        # Check active route tracking & hysteresis before firing full reroute
        if self.active_state is not None and len(self.active_state.geometry) >= 2:
            eff_acc = accuracy_m if (accuracy_m is not None and math.isfinite(accuracy_m)) else 20.0
            perp_m, _, _, _, prog_m, rem_m, _ = project_point_to_polyline(
                query_lat,
                query_lng,
                self.active_state.geometry,
                self.active_state.total_distance_m,
            )
            on_tol = max(self.ON_ROUTE_BASE_TOLERANCE_M, eff_acc * 1.5)
            off_thresh = max(self.OFF_ROUTE_BASE_THRESHOLD_M, eff_acc * 2.0)

            if perp_m <= on_tol:
                self.active_state.consecutive_off_route = 0
                self.active_state.last_progress_m = prog_m
                if match_res and match_res.valid:
                    self.active_state.prev_match = PrevMatchState(
                        raw_lat=lat,
                        raw_lng=lng,
                        snapped_lat=query_lat,
                        snapped_lng=query_lng,
                        edge_id=match_res.edge_id,
                        u_node_idx=match_res.u_node_idx,
                        v_node_idx=match_res.v_node_idx,
                        timestamp_ms=timestamp_ms,
                        consecutive_glitches=0,
                    )
                rem_km = round(max(0.0, rem_m / 1000.0), 2)
                rem_ratio = (rem_m / self.active_state.total_distance_m) if self.active_state.total_distance_m > 0 else 1.0
                dur_min = round(max(0.0, (self.active_state.duration_sec / 60.0) * rem_ratio), 1)
                return RouteResponse(
                    valid=True,
                    distance_km=rem_km,
                    duration_min=dur_min,
                    duration_text=self._format_duration(dur_min),
                    route_source=self.active_state.route_source,
                    route_type=source_to_route_type(self.active_state.route_source),
                    is_verified_road=True,
                    geometry=self.active_state.geometry,
                    edge_ids=self.active_state.edge_ids,
                    matched_start=(query_lat, query_lng),
                    matched_dest=self.active_state.geometry[-1],
                    off_route_distance_m=round(perp_m, 1),
                    match_status=match_res.status.value if match_res else "",
                )

            if perp_m > off_thresh:
                self.active_state.consecutive_off_route += 1
            else:
                # Hysteresis band (on_tol .. off_thresh): hold current route cleanly without thrashing
                rem_km = round(max(0.0, rem_m / 1000.0), 2)
                rem_ratio = (rem_m / self.active_state.total_distance_m) if self.active_state.total_distance_m > 0 else 1.0
                dur_min = round(max(0.0, (self.active_state.duration_sec / 60.0) * rem_ratio), 1)
                return RouteResponse(
                    valid=True,
                    distance_km=rem_km,
                    duration_min=dur_min,
                    duration_text=self._format_duration(dur_min),
                    route_source=self.active_state.route_source,
                    route_type=source_to_route_type(self.active_state.route_source),
                    is_verified_road=True,
                    geometry=self.active_state.geometry,
                    edge_ids=self.active_state.edge_ids,
                    off_route_distance_m=round(perp_m, 1),
                    match_status=match_res.status.value if match_res else "",
                )

            cooldown_elapsed = (timestamp_ms - self.active_state.last_reroute_ts_ms) >= self.REROUTE_COOLDOWN_MS
            extreme = perp_m >= self.EXTREME_DEVIATION_M and eff_acc <= 60.0
            should_reroute = extreme or (
                self.active_state.consecutive_off_route >= self.OFF_ROUTE_HYSTERESIS_COUNT and cooldown_elapsed
            )
            if not should_reroute:
                rem_km = round(max(0.0, rem_m / 1000.0), 2)
                rem_ratio = (rem_m / self.active_state.total_distance_m) if self.active_state.total_distance_m > 0 else 1.0
                dur_min = round(max(0.0, (self.active_state.duration_sec / 60.0) * rem_ratio), 1)
                return RouteResponse(
                    valid=True,
                    distance_km=rem_km,
                    duration_min=dur_min,
                    duration_text=self._format_duration(dur_min),
                    route_source=self.active_state.route_source,
                    route_type=source_to_route_type(self.active_state.route_source),
                    is_verified_road=True,
                    geometry=self.active_state.geometry,
                    edge_ids=self.active_state.edge_ids,
                    off_route_distance_m=round(perp_m, 1),
                    match_status=match_res.status.value if match_res else "",
                )

        # Compute fresh route (initial or genuine reroute)
        pre_err = ""
        if match_res is not None and not match_res.valid:
            pre_err = f"map_match:{match_res.status.value}:{match_res.reason}"

        fresh = self.compute_route_with_priority(
            query_lat,
            query_lng,
            dest_lat,
            dest_lng,
            bearing_deg=bearing_deg,
            offline_precondition_error=pre_err,
        )
        if match_res is not None:
            fresh.match_status = match_res.status.value

        # Replace active state ONLY when a valid verified road route is obtained
        if fresh.valid and fresh.is_verified_road and len(fresh.geometry) >= 2 and fresh.distance_km is not None:
            new_pm = None
            if match_res and match_res.valid:
                new_pm = PrevMatchState(
                    raw_lat=lat,
                    raw_lng=lng,
                    snapped_lat=query_lat,
                    snapped_lng=query_lng,
                    edge_id=match_res.edge_id,
                    u_node_idx=match_res.u_node_idx,
                    v_node_idx=match_res.v_node_idx,
                    timestamp_ms=timestamp_ms,
                    consecutive_glitches=0,
                )
            self.active_state = ActiveRouteState(
                dest_lat=dest_lat,
                dest_lng=dest_lng,
                geometry=fresh.geometry,
                total_distance_m=fresh.distance_km * 1000.0,
                duration_sec=(fresh.duration_min or 0.0) * 60.0,
                route_source=fresh.route_source,
                edge_ids=fresh.edge_ids,
                last_progress_m=0.0,
                last_reroute_ts_ms=timestamp_ms,
                consecutive_off_route=0,
                prev_match=new_pm,
            )

        return fresh

    @staticmethod
    def _format_duration(minutes: float) -> str:
        total_m = max(0, int(round(minutes)))
        hrs, mins = divmod(total_m, 60)
        return f"{hrs} hr {mins} min" if hrs > 0 else f"{mins} min"
