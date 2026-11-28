"""GPS Map Matching Engine for Arraivo Offline Road Graph.

Projects noisy GPS coordinates onto real OpenStreetMap road polylines using
spatial grid candidates, segment-level projection, directional/one-way heading
consistency, Viterbi/continuity preference, and GPS glitch/jump detection.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, List, Optional, Sequence, Tuple


EARTH_RADIUS_M = 6371000.0
METERS_PER_DEG_LAT = 111320.0

MAX_ACCEPTABLE_ACCURACY_M = 150.0
MAX_SNAP_RADIUS_M = 600.0
DEFAULT_URBAN_SNAP_RADIUS_M = 250.0
BEARING_MIN_SPEED_MPS = 2.0
MAX_PLAUSIBLE_SPEED_MPS = 72.0  # ~259 km/h jump cutoff


class MatchStatus(str, Enum):
    MATCHED = "matched"
    UNAVAILABLE_NO_COVERAGE = "unavailable_no_coverage"
    UNAVAILABLE_POOR_ACCURACY = "unavailable_poor_accuracy"
    UNAVAILABLE_OFF_NETWORK = "unavailable_off_network"
    UNAVAILABLE_INVALID_GPS = "unavailable_invalid_gps"
    GLITCH_REJECTED = "glitch_rejected"


@dataclass
class CandidateProjection:
    edge_id: int
    u_node_idx: int
    v_node_idx: int
    hw_type: int
    oneway: int
    max_speed_kmh: int
    edge_length_m: float
    snapped_lat: float
    snapped_lng: float
    perp_distance_m: float
    seg_idx: int
    seg_bearing_deg: float
    u_to_proj_m: float
    proj_to_v_m: float
    score: float
    bearing_diff_deg: Optional[float] = None
    edge_idx: int = -1


@dataclass
class MapMatchResult:
    valid: bool
    status: MatchStatus
    snapped_lat: Optional[float] = None
    snapped_lng: Optional[float] = None
    edge_id: int = -1
    u_node_idx: int = -1
    v_node_idx: int = -1
    u_to_proj_m: float = 0.0
    proj_to_v_m: float = 0.0
    perp_distance_m: float = 0.0
    seg_bearing_deg: float = -1.0
    confidence: float = 0.0
    candidates: List[CandidateProjection] = field(default_factory=list)
    reason: str = ""


@dataclass
class PrevMatchState:
    raw_lat: float
    raw_lng: float
    snapped_lat: float
    snapped_lng: float
    edge_id: int
    u_node_idx: int
    v_node_idx: int
    timestamp_ms: int
    consecutive_glitches: int = 0


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    rlat1 = math.radians(lat1)
    rlat2 = math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat * 0.5) ** 2 + math.cos(rlat1) * math.cos(rlat2) * math.sin(dlng * 0.5) ** 2
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(max(0.0, a))))


def initial_bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    if abs(lat2 - lat1) < 1e-11 and abs(lng2 - lng1) < 1e-11:
        return -1.0
    rlat1 = math.radians(lat1)
    rlat2 = math.radians(lat2)
    dlng = math.radians(lng2 - lng1)
    y = math.sin(dlng) * math.cos(rlat2)
    x = math.cos(rlat1) * math.sin(rlat2) - math.sin(rlat1) * math.cos(rlat2) * math.cos(dlng)
    brg = math.degrees(math.atan2(y, x))
    return (brg + 360.0) % 360.0


def angular_diff_deg(a: float, b: float) -> float:
    diff = abs((a % 360.0) - (b % 360.0))
    return 360.0 - diff if diff > 180.0 else diff


def is_valid_coordinate(lat: float, lng: float) -> bool:
    if not (math.isfinite(lat) and math.isfinite(lng)):
        return False
    if lat < -90.0 or lat > 90.0 or lng < -180.0 or lng > 180.0:
        return False
    if abs(lat) < 1e-6 and abs(lng) < 1e-6:
        return False
    return True


def project_point_to_polyline(
    lat: float,
    lng: float,
    coords: Sequence[Tuple[float, float]],
    edge_length_m: float,
) -> Tuple[float, float, float, int, float, float, float]:
    """Project (lat, lng) onto a polyline [(lat0, lng0), ...].

    Returns:
        (perp_dist_m, snapped_lat, snapped_lng, best_seg_idx, u_to_proj_m, proj_to_v_m, seg_bearing_deg)
    """
    n_pts = len(coords)
    if n_pts == 0:
        return float("inf"), lat, lng, 0, 0.0, edge_length_m, -1.0
    if n_pts == 1:
        p0 = coords[0]
        return haversine_meters(lat, lng, p0[0], p0[1]), p0[0], p0[1], 0, 0.0, edge_length_m, -1.0

    cos_lat = max(0.05, math.cos(math.radians(lat)))
    scale_lng = METERS_PER_DEG_LAT * cos_lat

    best_dist_sq = float("inf")
    best_lat = coords[0][0]
    best_lng = coords[0][1]
    best_seg = 0
    best_cum_before = 0.0
    best_seg_proj_m = 0.0
    best_bearing = -1.0

    cum_geom_len = 0.0
    for i in range(n_pts - 1):
        lat1, lng1 = coords[i]
        lat2, lng2 = coords[i + 1]

        dx = (lng2 - lng1) * scale_lng
        dy = (lat2 - lat1) * METERS_PER_DEG_LAT
        seg_len_sq = dx * dx + dy * dy
        seg_len_m = math.sqrt(seg_len_sq)

        px = (lng - lng1) * scale_lng
        py = (lat - lat1) * METERS_PER_DEG_LAT

        if seg_len_sq < 1e-6:
            t = 0.0
        else:
            t = max(0.0, min(1.0, (px * dx + py * dy) / seg_len_sq))

        proj_x = t * dx
        proj_y = t * dy
        dist_sq = (px - proj_x) ** 2 + (py - proj_y) ** 2

        if dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            best_lat = lat1 + t * (lat2 - lat1)
            best_lng = lng1 + t * (lng2 - lng1)
            best_seg = i
            best_cum_before = cum_geom_len
            best_seg_proj_m = t * seg_len_m
            best_bearing = initial_bearing_deg(lat1, lng1, lat2, lng2)

        cum_geom_len += seg_len_m

    perp_dist_m = math.sqrt(best_dist_sq)
    raw_u_to_proj = best_cum_before + best_seg_proj_m
    if cum_geom_len > 1e-3 and edge_length_m > 0.0:
        ratio = max(0.0, min(1.0, raw_u_to_proj / cum_geom_len))
        u_to_proj_m = ratio * edge_length_m
    else:
        u_to_proj_m = max(0.0, min(edge_length_m, raw_u_to_proj))
    proj_to_v_m = max(0.0, edge_length_m - u_to_proj_m)

    return perp_dist_m, best_lat, best_lng, best_seg, u_to_proj_m, proj_to_v_m, best_bearing


class GpsMapMatcher:
    """Stateless-per-call + optional state-tracking map matcher over a GraphData interface."""

    def __init__(
        self,
        max_accuracy_m: float = MAX_ACCEPTABLE_ACCURACY_M,
        max_snap_radius_m: float = MAX_SNAP_RADIUS_M,
    ):
        self.max_accuracy_m = max_accuracy_m
        self.max_snap_radius_m = max_snap_radius_m

    def match(
        self,
        lat: float,
        lng: float,
        *,
        in_coverage_fn: Callable[[float, float], bool],
        query_candidates_fn: Callable[[float, float, float], Sequence[Any]],
        get_edge_geom_fn: Callable[[Any], Sequence[Tuple[float, float]]],
        accuracy_m: Optional[float] = None,
        bearing_deg: Optional[float] = None,
        speed_mps: Optional[float] = None,
        timestamp_ms: Optional[int] = None,
        prev_state: Optional[PrevMatchState] = None,
        max_radius_m: Optional[float] = None,
        top_k: int = 6,
    ) -> MapMatchResult:
        if not is_valid_coordinate(lat, lng):
            return MapMatchResult(
                valid=False,
                status=MatchStatus.UNAVAILABLE_INVALID_GPS,
                reason="Invalid or zero GPS coordinate",
            )

        if accuracy_m is not None and math.isfinite(accuracy_m) and accuracy_m > self.max_accuracy_m:
            return MapMatchResult(
                valid=False,
                status=MatchStatus.UNAVAILABLE_POOR_ACCURACY,
                reason=f"GPS accuracy {accuracy_m:.1f}m exceeds {self.max_accuracy_m:.0f}m threshold",
            )

        # Jump / Glitch check against previous matched state (run before coverage so transient teleports don't drop tracking)
        if prev_state is not None and timestamp_ms is not None and timestamp_ms > prev_state.timestamp_ms:
            dt_sec = (timestamp_ms - prev_state.timestamp_ms) / 1000.0
            if dt_sec >= 0.5:
                jump_m = haversine_meters(prev_state.raw_lat, prev_state.raw_lng, lat, lng)
                implied_mps = jump_m / dt_sec
                if implied_mps > MAX_PLAUSIBLE_SPEED_MPS and prev_state.consecutive_glitches < 2:
                    # Reject single anomalous GPS jump (tunnel exits recover cleanly once consecutive fixes confirm)
                    return MapMatchResult(
                        valid=False,
                        status=MatchStatus.GLITCH_REJECTED,
                        reason=f"Implausible GPS jump {jump_m:.0f}m in {dt_sec:.1f}s ({implied_mps:.1f} m/s)",
                    )

        if not in_coverage_fn(lat, lng):
            return MapMatchResult(
                valid=False,
                status=MatchStatus.UNAVAILABLE_NO_COVERAGE,
                reason=f"Coordinate ({lat:.5f}, {lng:.5f}) outside loaded graph bounds",
            )

        search_limit = (
            min(2500.0, float(max_radius_m))
            if (max_radius_m is not None and max_radius_m > 0.0)
            else self.max_snap_radius_m
        )
        radii = [search_limit] if search_limit <= 150.0 else [min(150.0, search_limit), search_limit]
        raw_edges: Sequence[Any] = []
        used_limit = search_limit

        for rad in radii:
            raw_edges = query_candidates_fn(lat, lng, rad)
            used_limit = rad
            if raw_edges and rad < search_limit:
                # Quick verification that at least one edge falls closely within inner radius before stopping expansion
                cos_lat = max(0.1, math.cos(math.radians(lat)))
                found_close = False
                for e in raw_edges:
                    pts = get_edge_geom_fn(e)
                    if pts:
                        pm, *_ = project_point_to_polyline(lat, lng, pts, e.length_m)
                        if pm <= rad:
                            found_close = True
                            break
                if found_close:
                    break
            elif raw_edges:
                break

        if not raw_edges:
            return MapMatchResult(
                valid=False,
                status=MatchStatus.UNAVAILABLE_OFF_NETWORK,
                reason=f"No road edges found within {search_limit:.0f}m",
            )
        search_limit = max(search_limit, used_limit)

        eff_acc = accuracy_m if (accuracy_m is not None and math.isfinite(accuracy_m) and accuracy_m > 0) else 20.0
        sigma_dist = max(15.0, min(eff_acc * 1.15, 50.0))
        has_heading = (
            bearing_deg is not None
            and math.isfinite(bearing_deg)
            and 0.0 <= bearing_deg <= 360.0
            and (speed_mps is None or not math.isfinite(speed_mps) or speed_mps >= BEARING_MIN_SPEED_MPS)
        )

        scored: List[CandidateProjection] = []
        for edge in raw_edges:
            coords = get_edge_geom_fn(edge)
            if not coords:
                continue
            (
                perp_m,
                slat,
                slng,
                _seg_idx,
                u_to_proj,
                proj_to_v,
                seg_brg,
            ) = project_point_to_polyline(lat, lng, coords, edge.length_m)

            if perp_m > search_limit:
                continue

            # Lower score is better
            dist_cost = (perp_m / sigma_dist) ** 2
            dir_cost = 0.0
            b_diff = None

            if has_heading and seg_brg >= 0.0:
                b_diff = angular_diff_deg(bearing_deg, seg_brg)
                # Penalize heading mismatch strongly so divided carriageways & cross-streets disambiguate
                if b_diff > 135.0:
                    if edge.oneway == 1 and (speed_mps or BEARING_MIN_SPEED_MPS) >= 3.0:
                        dir_cost = 18.0  # Strong penalty against wrong-way travel on one-way divided highway
                    else:
                        dir_cost = 6.0
                elif b_diff > 75.0:
                    dir_cost = ((b_diff - 35.0) / 40.0) ** 2 * 1.5
                else:
                    dir_cost = (b_diff / 60.0) ** 2 * 0.4

            trans_cost = 0.0
            if prev_state is not None:
                if edge.edge_id == prev_state.edge_id:
                    trans_cost = -2.5
                elif edge.u_node_idx == prev_state.v_node_idx:
                    trans_cost = -1.8
                elif edge.u_node_idx == prev_state.u_node_idx and edge.v_node_idx == prev_state.v_node_idx:
                    trans_cost = -1.2
                elif edge.u_node_idx == prev_state.v_node_idx and edge.v_node_idx == prev_state.u_node_idx:
                    trans_cost = 0.8
                else:
                    # Check if far jump between unconnected parallel roads when previous edge is still very close
                    move_m = haversine_meters(prev_state.snapped_lat, prev_state.snapped_lng, slat, slng)
                    if move_m < 45.0:
                        trans_cost = 1.5

            # Mild hierarchy prior favoring main roads (motorway=1, trunk=2, primary=3) on near-ties
            hw_prior = -0.15 if edge.hw_type in (1, 2, 3) else 0.0

            total_score = dist_cost + dir_cost + trans_cost + hw_prior

            scored.append(
                CandidateProjection(
                    edge_id=edge.edge_id,
                    u_node_idx=edge.u_node_idx,
                    v_node_idx=edge.v_node_idx,
                    hw_type=edge.hw_type,
                    oneway=edge.oneway,
                    max_speed_kmh=edge.max_speed_kmh,
                    edge_length_m=edge.length_m,
                    snapped_lat=slat,
                    snapped_lng=slng,
                    perp_distance_m=perp_m,
                    seg_idx=_seg_idx,
                    seg_bearing_deg=seg_brg,
                    u_to_proj_m=u_to_proj,
                    proj_to_v_m=proj_to_v,
                    score=total_score,
                    bearing_diff_deg=b_diff,
                    edge_idx=getattr(edge, "edge_idx", edge.edge_id),
                )
            )

        if not scored:
            return MapMatchResult(
                valid=False,
                status=MatchStatus.UNAVAILABLE_OFF_NETWORK,
                reason=f"No road edges within {search_limit:.0f}m of ({lat:.5f}, {lng:.5f})",
            )

        scored.sort(key=lambda c: c.score)
        best = scored[0]
        confidence = max(0.05, min(1.0, math.exp(-best.perp_distance_m / max(40.0, sigma_dist * 1.5))))

        return MapMatchResult(
            valid=True,
            status=MatchStatus.MATCHED,
            snapped_lat=best.snapped_lat,
            snapped_lng=best.snapped_lng,
            edge_id=best.edge_id,
            u_node_idx=best.u_node_idx,
            v_node_idx=best.v_node_idx,
            u_to_proj_m=best.u_to_proj_m,
            proj_to_v_m=best.proj_to_v_m,
            perp_distance_m=best.perp_distance_m,
            seg_bearing_deg=best.seg_bearing_deg,
            confidence=round(confidence, 3),
            candidates=scored[:top_k],
            reason="matched",
        )
