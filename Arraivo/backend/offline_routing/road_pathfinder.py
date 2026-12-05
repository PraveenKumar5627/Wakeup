"""Multi-candidate A* & Reference Dijkstra Pathfinder over MappedGraphPack.

Mirrors RoadPathfinder.java identically:
  - Fixes bidirectional same-edge reverse travel without endpoint round-tripping
  - Multi-candidate origin & destination snapping (handles dual carriageways & junctions)
  - Real speed-limit based edge duration calculation
  - Strictly admissible heuristic h(u) = max(0, haversine(u, dest) - max_dest_perp_m)
  - Zero Haversine fallback on failure; reports explicit unavailability reasons
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .map_matcher import (
    CandidateProjection,
    GpsMapMatcher,
    haversine_meters,
    is_valid_coordinate,
)
from .mapped_pack import DEFAULT_SPEED_KMH, MappedGraphPack


DEFAULT_MAX_SETTLED_NODES = 1_500_000
DEFAULT_SNAP_RADIUS_M = 600.0


@dataclass
class PathfinderResult:
    valid: bool
    distance_km: Optional[float]
    duration_min: Optional[float]
    duration_text: str
    geometry: List[Tuple[float, float]] = field(default_factory=list)
    edge_ids: List[int] = field(default_factory=list)
    matched_start: Optional[Tuple[float, float]] = None
    matched_dest: Optional[Tuple[float, float]] = None
    pack_id: str = ""
    route_source: str = "unavailable"
    error_reason: str = ""
    settled_nodes: int = 0


def format_duration(minutes: float) -> str:
    if not math.isfinite(minutes) or minutes < 0:
        return "Unavailable"
    total_m = max(0, int(round(minutes)))
    hrs, mins = divmod(total_m, 60)
    return f"{hrs} hr {mins} min" if hrs > 0 else f"{mins} min"


def compute_edge_duration_sec(length_m: float, hw_type: int, max_speed_kmh: int) -> float:
    kmh = max_speed_kmh if max_speed_kmh > 0 else DEFAULT_SPEED_KMH.get(hw_type, 30)
    eff_kmh = max(10.0, kmh * 0.85)
    return length_m / (eff_kmh / 3.6)


def _append_pt(pts: List[Tuple[float, float]], lat: float, lng: float) -> None:
    if pts:
        plat, plng = pts[-1]
        if abs(plat - lat) < 1e-6 and abs(plng - lng) < 1e-6:
            return
    pts.append((lat, lng))


def _build_same_edge_geometry(
    pack: MappedGraphPack,
    sc: CandidateProjection,
    dc: CandidateProjection,
    reverse: bool,
) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    _append_pt(pts, sc.snapped_lat, sc.snapped_lng)
    rec = pack.edges[sc.edge_idx]
    off = int(rec["geom_offset"])
    cnt = int(rec["geom_length"])
    if not reverse:
        for p in range(sc.seg_idx + 1, min(dc.seg_idx + 1, cnt)):
            gp = pack.geom[off + p]
            _append_pt(pts, float(gp["lat"]), float(gp["lng"]))
    else:
        for p in range(sc.seg_idx, max(dc.seg_idx, -1), -1):
            if 0 <= p < cnt:
                gp = pack.geom[off + p]
                _append_pt(pts, float(gp["lat"]), float(gp["lng"]))
    _append_pt(pts, dc.snapped_lat, dc.snapped_lng)
    return pts


def find_shortest_route(
    pack: MappedGraphPack,
    matcher: Optional[GpsMapMatcher],
    origin_lat: float,
    origin_lng: float,
    dest_lat: float,
    dest_lng: float,
    bearing_deg: Optional[float] = None,
    use_dijkstra_reference: bool = False,
    max_snap_radius_m: float = DEFAULT_SNAP_RADIUS_M,
    max_settled_nodes: Optional[int] = None,
) -> PathfinderResult:
    if pack is None or pack.closed:
        return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", error_reason="graph_not_loaded")
    if not is_valid_coordinate(origin_lat, origin_lng) or not is_valid_coordinate(dest_lat, dest_lng):
        return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", pack_id=pack.pack_id, error_reason="invalid_coordinates")
    if not pack.in_coverage(origin_lat, origin_lng) or not pack.in_coverage(dest_lat, dest_lng):
        return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", pack_id=pack.pack_id, error_reason="out_of_coverage")

    active_matcher = matcher or GpsMapMatcher(max_snap_radius_m=max_snap_radius_m)

    s_match = active_matcher.match(
        origin_lat,
        origin_lng,
        in_coverage_fn=pack.in_coverage,
        query_candidates_fn=pack.query_candidates,
        get_edge_geom_fn=pack.get_edge_geom,
        accuracy_m=15.0,
        bearing_deg=bearing_deg,
        speed_mps=10.0 if bearing_deg is not None else 0.0,
        max_radius_m=max_snap_radius_m,
        top_k=8,
    )
    if not s_match.valid or not s_match.candidates:
        return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", pack_id=pack.pack_id, error_reason=f"start_{s_match.status.value}")

    d_match = active_matcher.match(
        dest_lat,
        dest_lng,
        in_coverage_fn=pack.in_coverage,
        query_candidates_fn=pack.query_candidates,
        get_edge_geom_fn=pack.get_edge_geom,
        accuracy_m=15.0,
        max_radius_m=max_snap_radius_m,
        top_k=8,
    )
    if not d_match.valid or not d_match.candidates:
        return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", pack_id=pack.pack_id, error_reason=f"dest_{d_match.status.value}")

    return route_between_candidates(
        pack,
        s_match.candidates,
        d_match.candidates,
        dest_lat,
        dest_lng,
        use_dijkstra_reference,
        max_settled_nodes=max_settled_nodes,
    )


def route_between_candidates(
    pack: MappedGraphPack,
    start_cands: List[CandidateProjection],
    dest_cands: List[CandidateProjection],
    dest_lat: float,
    dest_lng: float,
    use_dijkstra_reference: bool = False,
    max_settled_nodes: Optional[int] = None,
) -> PathfinderResult:
    if not start_cands or not dest_cands:
        return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", pack_id=pack.pack_id, error_reason="no_candidates")

    if max_settled_nodes is not None:
        settled_limit = max(1, int(max_settled_nodes))
    elif use_dijkstra_reference:
        # Full-graph Dijkstra verification expands radially across dense basins (>1.5M nodes in large states like UP)
        settled_limit = max(DEFAULT_MAX_SETTLED_NODES, int(pack.num_nodes) * 2 + 250_000)
    else:
        settled_limit = DEFAULT_MAX_SETTLED_NODES

    best_direct_dist = float("inf")
    best_direct_dur = 0.0
    best_direct_sc: Optional[CandidateProjection] = None
    best_direct_dc: Optional[CandidateProjection] = None
    direct_reverse = False

    for sc in start_cands:
        for dc in dest_cands:
            if sc.edge_id == dc.edge_id:
                if sc.u_to_proj_m <= dc.u_to_proj_m:
                    d = dc.u_to_proj_m - sc.u_to_proj_m
                    if d < best_direct_dist:
                        best_direct_dist = d
                        best_direct_dur = compute_edge_duration_sec(d, sc.hw_type, sc.max_speed_kmh)
                        best_direct_sc = sc
                        best_direct_dc = dc
                        direct_reverse = False
                elif sc.oneway == 0:
                    d = sc.u_to_proj_m - dc.u_to_proj_m
                    if d < best_direct_dist:
                        best_direct_dist = d
                        best_direct_dur = compute_edge_duration_sec(d, sc.hw_type, sc.max_speed_kmh)
                        best_direct_sc = sc
                        best_direct_dc = dc
                        direct_reverse = True

    dest_by_u: Dict[int, List[Tuple[int, CandidateProjection]]] = {}
    max_dest_perp = 0.0
    for di, dc in enumerate(dest_cands):
        dest_by_u.setdefault(dc.u_node_idx, []).append((di, dc))
        if dc.perp_distance_m > max_dest_perp:
            max_dest_perp = dc.perp_distance_m

    has_tr = bool(getattr(pack, "restricted_from_edges", None))
    via_nodes = getattr(pack, "restricted_via_nodes", ()) if has_tr else ()

    g_dist: Dict[object, float] = {}
    dur_sec: Dict[object, float] = {}
    parent_state: Dict[object, object] = {}
    parent_edge: Dict[object, int] = {}
    start_cand_map: Dict[object, int] = {}
    closed: set = set()

    # heap entry: (f_cost, g_cost, node_idx, incoming_edge_state, dest_cand_idx); node_idx == -2 marks GOAL
    pq: List[Tuple[float, float, int, int, int]] = []
    if math.isfinite(best_direct_dist):
        heapq.heappush(pq, (best_direct_dist, best_direct_dist, -2, -1, -1))

    roads_mm = pack._roads_mm
    nodes_base = pack._nodes_off
    offsets_base = pack._offsets_off
    edges_base = pack._edges_off
    from .mapped_pack import _UNPACK_NODE_LL, _UNPACK_U32, _UNPACK_EDGE_ROUTE

    for si, sc in enumerate(start_cands):
        v = sc.v_node_idx
        st_e = sc.edge_idx if (has_tr and v in via_nodes) else -1
        sk = (v, st_e) if has_tr else v
        if sc.proj_to_v_m < g_dist.get(sk, float("inf")):
            g_dist[sk] = sc.proj_to_v_m
            dur_sec[sk] = compute_edge_duration_sec(sc.proj_to_v_m, sc.hw_type, sc.max_speed_kmh)
            parent_state[sk] = -1
            parent_edge[sk] = sc.edge_idx
            start_cand_map[sk] = si
            if use_dijkstra_reference:
                h = 0.0
            else:
                vlat, vlng = _UNPACK_NODE_LL(roads_mm, nodes_base + v * 16 + 8)
                h = max(0.0, haversine_meters(vlat, vlng, dest_lat, dest_lng) - max_dest_perp)
            heapq.heappush(pq, (sc.proj_to_v_m + h, sc.proj_to_v_m, v, st_e, -1))

    settled = 0
    best_goal_dist = best_direct_dist
    best_goal_dur = best_direct_dur
    won_end_state: object = -1
    won_dest_cand_idx = -1
    goal_is_direct = False

    while pq:
        f_cost, g_cost, u, u_st_e, dc_idx = heapq.heappop(pq)
        if u == -2:
            if g_cost <= best_goal_dist + 1e-6:
                if dc_idx == -1 and best_direct_sc is not None:
                    goal_is_direct = True
                    best_goal_dist = g_cost
                    best_goal_dur = best_direct_dur
                elif dc_idx >= 0:
                    goal_is_direct = False
                    best_goal_dist = g_cost
                    won_dest_cand_idx = dc_idx
                break
            continue

        sk_u = (u, u_st_e) if has_tr else u
        if sk_u in closed or g_cost > g_dist.get(sk_u, float("inf")) + 1e-6:
            continue
        closed.add(sk_u)
        settled += 1
        u_prev_edge = parent_edge.get(sk_u, -1)

        if u in dest_by_u:
            for di, dc in dest_by_u[u]:
                if has_tr and u_prev_edge >= 0 and u_prev_edge != dc.edge_idx and not pack.is_turn_allowed(u_prev_edge, dc.edge_idx):
                    continue
                total_d = g_dist[sk_u] + dc.u_to_proj_m
                if total_d < best_goal_dist:
                    best_goal_dist = total_d
                    best_goal_dur = dur_sec[sk_u] + compute_edge_duration_sec(dc.u_to_proj_m, dc.hw_type, dc.max_speed_kmh)
                    won_end_state = sk_u
                    won_dest_cand_idx = di
                    goal_is_direct = False
                    heapq.heappush(pq, (total_d, total_d, -2, -1, di))

        if settled >= settled_limit:
            return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", pack_id=pack.pack_id, error_reason="search_limit_exceeded", settled_nodes=settled)

        e_start = _UNPACK_U32(roads_mm, offsets_base + u * 4)[0]
        e_end = _UNPACK_U32(roads_mm, offsets_base + (u + 1) * 4)[0]
        u_g = g_dist[sk_u]
        u_dur = dur_sec[sk_u]
        sc_u = start_cand_map[sk_u]

        for e_idx in range(e_start, e_end):
            if has_tr and u_prev_edge >= 0 and not pack.is_turn_allowed(u_prev_edge, e_idx):
                continue
            _eid, v, elen, hw_type, _ow, max_spd = _UNPACK_EDGE_ROUTE(roads_mm, edges_base + e_idx * 24)
            if elen <= 0.0:
                continue
            v_st_e = e_idx if (has_tr and v in via_nodes) else -1
            sk_v = (v, v_st_e) if has_tr else v
            if sk_v in closed:
                continue
            next_g = u_g + elen
            if next_g < g_dist.get(sk_v, float("inf")):
                g_dist[sk_v] = next_g
                dur_sec[sk_v] = u_dur + compute_edge_duration_sec(elen, hw_type, max_spd)
                parent_state[sk_v] = sk_u
                parent_edge[sk_v] = e_idx
                start_cand_map[sk_v] = sc_u
                if use_dijkstra_reference:
                    h = 0.0
                else:
                    vlat, vlng = _UNPACK_NODE_LL(roads_mm, nodes_base + v * 16 + 8)
                    h = max(0.0, haversine_meters(vlat, vlng, dest_lat, dest_lng) - max_dest_perp)
                heapq.heappush(pq, (next_g + h, next_g, v, v_st_e, -1))

    if goal_is_direct and best_direct_sc is not None and best_direct_dc is not None:
        geom = _build_same_edge_geometry(pack, best_direct_sc, best_direct_dc, direct_reverse)
        km = round(best_goal_dist / 1000.0, 2)
        mins = round(best_goal_dur / 60.0, 1)
        return PathfinderResult(
            valid=True,
            distance_km=km,
            duration_min=mins,
            duration_text=format_duration(mins),
            geometry=geom,
            edge_ids=[best_direct_sc.edge_id],
            matched_start=(best_direct_sc.snapped_lat, best_direct_sc.snapped_lng),
            matched_dest=(best_direct_dc.snapped_lat, best_direct_dc.snapped_lng),
            pack_id=pack.pack_id,
            route_source="offline_astar",
            settled_nodes=settled,
        )

    if won_end_state != -1 and won_dest_cand_idx >= 0:
        edges_arr = pack.edges
        dc = dest_cands[won_dest_cand_idx]
        traversed: List[int] = []
        curr: object = won_end_state
        sc_idx = 0
        start_edge_idx = -1
        while curr != -1:
            p_st = parent_state.get(curr, -1)
            p_edge = parent_edge.get(curr, -1)
            if p_st == -1:
                sc_idx = start_cand_map.get(curr, 0)
                start_edge_idx = p_edge
                break
            traversed.append(p_edge)
            curr = p_st

        traversed.reverse()
        sc = start_cands[sc_idx] if 0 <= sc_idx < len(start_cands) else start_cands[0]

        geom: List[Tuple[float, float]] = []
        _append_pt(geom, sc.snapped_lat, sc.snapped_lng)
        if start_edge_idx >= 0:
            srec = edges_arr[start_edge_idx]
            soff = int(srec["geom_offset"])
            scnt = int(srec["geom_length"])
            for p in range(sc.seg_idx + 1, scnt):
                gp = pack.geom[soff + p]
                _append_pt(geom, float(gp["lat"]), float(gp["lng"]))

        edge_ids = [sc.edge_id]
        for e_idx in traversed:
            erecs = edges_arr[e_idx]
            edge_ids.append(int(erecs["edge_id"]))
            goff = int(erecs["geom_offset"])
            gcnt = int(erecs["geom_length"])
            for p in range(gcnt):
                gp = pack.geom[goff + p]
                _append_pt(geom, float(gp["lat"]), float(gp["lng"]))

        edge_ids.append(dc.edge_id)
        drec = edges_arr[dc.edge_idx]
        doff = int(drec["geom_offset"])
        dcnt = int(drec["geom_length"])
        for p in range(min(dc.seg_idx + 1, dcnt)):
            gp = pack.geom[doff + p]
            _append_pt(geom, float(gp["lat"]), float(gp["lng"]))
        _append_pt(geom, dc.snapped_lat, dc.snapped_lng)

        km = round(best_goal_dist / 1000.0, 2)
        mins = round(best_goal_dur / 60.0, 1)
        return PathfinderResult(
            valid=True,
            distance_km=km,
            duration_min=mins,
            duration_text=format_duration(mins),
            geometry=geom,
            edge_ids=edge_ids,
            matched_start=(sc.snapped_lat, sc.snapped_lng),
            matched_dest=(dc.snapped_lat, dc.snapped_lng),
            pack_id=pack.pack_id,
            route_source="offline_astar",
            settled_nodes=settled,
        )

    return PathfinderResult(valid=False, distance_km=None, duration_min=None, duration_text="Unavailable", pack_id=pack.pack_id, error_reason="disconnected_no_path", settled_nodes=settled)
