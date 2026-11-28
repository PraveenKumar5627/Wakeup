"""Multi-pack Offline A* & Reference Dijkstra Router over Memory-Mapped OSM Graph Packs.

Supports:
  - Manifest-driven regional packs + All-India National Highway Backbone
  - Zero-copy mmap loading via MappedGraphPack (millisecond startup, minimal RAM)
  - GPS Map Matching with heading/one-way awareness & multi-candidate snapping
  - Bidirectional same-edge routing fix & speed-based travel duration estimation
  - Cross-region local -> backbone -> local stitching via shared OSM IDs
  - Strict failure reporting ("unavailable"): never disguises Haversine as road distance
"""

from __future__ import annotations

import heapq
import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .map_matcher import (
    GpsMapMatcher,
    MapMatchResult,
    PrevMatchState,
    haversine_meters,
    is_valid_coordinate,
)
from .mapped_pack import DEFAULT_SPEED_KMH, MappedGraphPack
from .road_pathfinder import (
    PathfinderResult,
    find_shortest_route,
    format_duration,
)


def _compute_cumulative_remaining_km(coords_lon_lat: List[List[float]]) -> List[float]:
    n = len(coords_lon_lat)
    if n == 0:
        return []
    cum = [0.0] * n
    running = 0.0
    for i in range(n - 2, -1, -1):
        lon1, lat1 = coords_lon_lat[i]
        lon2, lat2 = coords_lon_lat[i + 1]
        running += haversine_meters(lat1, lon1, lat2, lon2) / 1000.0
        cum[i] = round(running, 3)
    cum[-1] = 0.0
    return cum


@dataclass
class AStarRouteResult:
    success: bool
    distance_km: Optional[float]
    duration_min: Optional[float]
    duration_text: str
    route_type: str
    coordinates: List[List[float]] = field(default_factory=list)  # [[lng, lat], ...]
    cumulative_remaining_km: List[float] = field(default_factory=list)
    edge_count: int = 0
    calculation_time_ms: float = 0.0
    message: str = ""
    route_source: str = "unavailable"
    pack_id: str = ""
    edge_ids: List[int] = field(default_factory=list)
    matched_start: Optional[Tuple[float, float]] = None
    matched_dest: Optional[Tuple[float, float]] = None
    error_reason: str = ""
    nodes_explored: int = 0

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "distance_km": self.distance_km,
            "road_distance_km": self.distance_km if self.success else None,
            "duration_min": self.duration_min,
            "duration_text": self.duration_text,
            "route_type": self.route_type,
            "route_source": self.route_source,
            "coordinates": self.coordinates,
            "cumulative_remaining_km": self.cumulative_remaining_km,
            "edge_count": self.edge_count,
            "calculation_time_ms": round(self.calculation_time_ms, 2),
            "message": self.message,
            "pack_id": self.pack_id,
            "edge_ids": self.edge_ids,
            "matched_start": list(self.matched_start) if self.matched_start else None,
            "matched_dest": list(self.matched_dest) if self.matched_dest else None,
            "error_reason": self.error_reason,
            "nodes_explored": self.nodes_explored,
        }


class AStarRouter:
    """Multi-pack offline router backing FastAPI and Python verification suites."""

    def __init__(
        self,
        roads_bin_path: Optional[str] = None,
        spatial_bin_path: Optional[str] = None,
        dist_dir: Optional[str] = None,
    ):
        self.packs: Dict[str, MappedGraphPack] = {}
        self.pack_meta: Dict[str, Dict[str, Any]] = {}
        self.backbone_id: Optional[str] = None
        self.matcher = GpsMapMatcher()
        self.is_loaded: bool = False
        self.num_nodes: int = 0
        self.num_edges: int = 0
        self.load_errors: List[str] = []

        resolved_dist = dist_dir
        if not resolved_dist and roads_bin_path:
            resolved_dist = os.path.dirname(roads_bin_path)
        if not resolved_dist:
            resolved_dist = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist")

        manifest_path = os.path.join(resolved_dist, "manifest.json")
        if os.path.isfile(manifest_path):
            self._load_from_manifest(resolved_dist, manifest_path)

        # Fallback explicit single-file constructor load (used by cross-lang or isolated graph tests)
        if not self.packs and roads_bin_path and spatial_bin_path:
            if os.path.isfile(roads_bin_path) and os.path.isfile(spatial_bin_path):
                try:
                    p = MappedGraphPack("default", roads_bin_path, spatial_bin_path)
                    self.packs["default"] = p
                    self.pack_meta["default"] = {
                        "pack_id": "default",
                        "is_backbone": p.is_backbone,
                        "bbox": {
                            "min_lat": p.min_lat,
                            "min_lng": p.min_lng,
                            "max_lat": p.max_lat,
                            "max_lng": p.max_lng,
                        },
                    }
                    if p.is_backbone:
                        self.backbone_id = "default"
                except Exception as exc:
                    self.load_errors.append(f"default:{exc}")

        self._refresh_totals()

    def _load_from_manifest(self, dist_dir: str, manifest_path: str) -> None:
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception as exc:
            self.load_errors.append(f"manifest_read:{exc}")
            return

        for pinfo in manifest.get("packs", []):
            pid = pinfo.get("pack_id")
            files = pinfo.get("files", [])
            roads_rel = next((fl["name"] for fl in files if fl.get("role") == "roads"), None)
            spatial_rel = next((fl["name"] for fl in files if fl.get("role") == "spatial"), None)
            if not pid or not roads_rel or not spatial_rel:
                continue
            r_path = os.path.join(dist_dir, roads_rel)
            s_path = os.path.join(dist_dir, spatial_rel)
            if not (os.path.isfile(r_path) and os.path.isfile(s_path)):
                continue
            try:
                pack = MappedGraphPack(pid, r_path, s_path)
                self.packs[pid] = pack
                self.pack_meta[pid] = pinfo
                if pinfo.get("is_backbone") or pack.is_backbone:
                    self.backbone_id = pid
            except Exception as exc:
                self.load_errors.append(f"{pid}:{exc}")

    def _refresh_totals(self) -> None:
        self.is_loaded = len(self.packs) > 0
        self.num_nodes = sum(p.num_nodes for p in self.packs.values())
        self.num_edges = sum(p.num_edges for p in self.packs.values())

    def _select_pack_for_point(self, lat: float, lng: float, prefer_regional: bool = True) -> Optional[MappedGraphPack]:
        regional_matches: List[MappedGraphPack] = []
        backbone_pack = self.packs.get(self.backbone_id) if self.backbone_id else None
        for pid, pack in self.packs.items():
            if pid == self.backbone_id:
                continue
            if pack.in_coverage(lat, lng):
                regional_matches.append(pack)
        if regional_matches and prefer_regional:
            # Prefer smallest area bounding box containing the point cleanly
            regional_matches.sort(key=lambda p: (p.max_lat - p.min_lat) * (p.max_lng - p.min_lng))
            return regional_matches[0]
        if backbone_pack and backbone_pack.in_coverage(lat, lng):
            return backbone_pack
        return regional_matches[0] if regional_matches else None

    def _packs_covering_both(self, lat1: float, lng1: float, lat2: float, lng2: float) -> List[MappedGraphPack]:
        regional: List[MappedGraphPack] = []
        for pid, pack in self.packs.items():
            if pid == self.backbone_id:
                continue
            if pack.in_coverage(lat1, lng1) and pack.in_coverage(lat2, lng2):
                regional.append(pack)
        regional.sort(key=lambda p: (p.max_lat - p.min_lat) * (p.max_lng - p.min_lng))
        bb = self.packs.get(self.backbone_id) if self.backbone_id else None
        if bb and bb.in_coverage(lat1, lng1) and bb.in_coverage(lat2, lng2):
            regional.append(bb)
        return regional

    def match_gps(
        self,
        lat: float,
        lng: float,
        *,
        accuracy_m: Optional[float] = None,
        bearing_deg: Optional[float] = None,
        speed_mps: Optional[float] = None,
        timestamp_ms: Optional[int] = None,
        prev_state: Optional[PrevMatchState] = None,
    ) -> Optional[MapMatchResult]:
        pack = self._select_pack_for_point(lat, lng, prefer_regional=True)
        if pack is None:
            return None
        return self.matcher.match(
            lat,
            lng,
            in_coverage_fn=pack.in_coverage,
            query_candidates_fn=pack.query_candidates,
            get_edge_geom_fn=pack.get_edge_geom,
            accuracy_m=accuracy_m,
            bearing_deg=bearing_deg,
            speed_mps=speed_mps,
            timestamp_ms=timestamp_ms,
            prev_state=prev_state,
        )

    def _to_result(self, pf: PathfinderResult, elapsed_ms: float) -> AStarRouteResult:
        if not pf.valid or pf.distance_km is None:
            return AStarRouteResult(
                success=False,
                distance_km=None,
                duration_min=None,
                duration_text="Unavailable",
                route_type="unavailable",
                calculation_time_ms=elapsed_ms,
                message=pf.error_reason or "No offline route available",
                route_source="unavailable",
                pack_id=pf.pack_id,
                error_reason=pf.error_reason,
                nodes_explored=pf.settled_nodes,
            )
        coords_lon_lat = [[round(lng, 6), round(lat, 6)] for (lat, lng) in pf.geometry]
        cum_rem = _compute_cumulative_remaining_km(coords_lon_lat)
        return AStarRouteResult(
            success=True,
            distance_km=round(pf.distance_km, 2),
            duration_min=round(pf.duration_min or 0.0, 1),
            duration_text=pf.duration_text,
            route_type="road",
            coordinates=coords_lon_lat,
            cumulative_remaining_km=cum_rem,
            edge_count=len(pf.edge_ids),
            calculation_time_ms=elapsed_ms,
            message=f"Offline OSM A* via pack '{pf.pack_id}'",
            route_source="offline_astar",
            pack_id=pf.pack_id,
            edge_ids=pf.edge_ids,
            matched_start=pf.matched_start,
            matched_dest=pf.matched_dest,
            error_reason="",
            nodes_explored=pf.settled_nodes,
        )

    def _find_backbone_portal(
        self, lat: float, lng: float, local_pack: Optional[MappedGraphPack], backbone: MappedGraphPack
    ) -> Optional[Tuple[float, float]]:
        """Find nearest major highway junction present in backbone within 15km using bounded spatial lookup."""
        for rad in (1200.0, 4000.0, 12000.0, 25000.0):
            cands = backbone.query_candidates(lat, lng, rad)
            if not cands:
                continue
            best_pt: Optional[Tuple[float, float]] = None
            best_d = float("inf")
            for ev in cands:
                nrec = backbone.nodes[ev.u_node_idx]
                plat, plng = float(nrec["lat"]), float(nrec["lng"])
                d = haversine_meters(lat, lng, plat, plng)
                if d < best_d:
                    best_d = d
                    best_pt = (plat, plng)
            if best_pt is not None:
                return best_pt
        return None

    def route_astar(
        self,
        lat1: float,
        lon1: float,
        lat2: float,
        lon2: float,
        bearing_deg: Optional[float] = None,
        use_dijkstra_reference: bool = False,
    ) -> AStarRouteResult:
        t0 = time.time()
        if not self.is_loaded:
            return AStarRouteResult(
                success=False,
                distance_km=None,
                duration_min=None,
                duration_text="Unavailable",
                route_type="unavailable",
                message="Offline road graph not loaded",
                error_reason="graph_not_loaded",
            )

        if not is_valid_coordinate(lat1, lon1) or not is_valid_coordinate(lat2, lon2):
            return AStarRouteResult(
                success=False,
                distance_km=None,
                duration_min=None,
                duration_text="Unavailable",
                route_type="unavailable",
                message="Invalid coordinates",
                error_reason="invalid_coordinates",
            )

        # 1. Try single pack covering both points (regional all-roads preferred, then backbone)
        last_error = "out_of_coverage"
        candidates = self._packs_covering_both(lat1, lon1, lat2, lon2)
        for pack in candidates:
            snap_lim = 1500.0 if pack.is_backbone else 750.0
            pf = find_shortest_route(
                pack,
                self.matcher,
                lat1,
                lon1,
                lat2,
                lon2,
                bearing_deg=bearing_deg,
                use_dijkstra_reference=use_dijkstra_reference,
                max_snap_radius_m=snap_lim,
            )
            if pf.valid:
                return self._to_result(pf, (time.time() - t0) * 1000.0)
            last_error = f"{pack.pack_id}:{pf.error_reason}"

        # 2. Cross-region stitch via National Backbone if origin and destination sit in separate packs
        bb = self.packs.get(self.backbone_id) if self.backbone_id else None
        p_orig = self._select_pack_for_point(lat1, lon1, prefer_regional=True)
        p_dest = self._select_pack_for_point(lat2, lon2, prefer_regional=True)
        if bb is not None and bb.in_coverage(lat1, lon1) and bb.in_coverage(lat2, lon2):
            portal_o = self._find_backbone_portal(lat1, lon1, p_orig, bb)
            portal_d = self._find_backbone_portal(lat2, lon2, p_dest, bb)
            if portal_o and portal_d:
                legs: List[PathfinderResult] = []
                ok_stitch = True
                need_orig_leg = False
                need_dest_leg = False
                orig_gap_m = haversine_meters(lat1, lon1, portal_o[0], portal_o[1])
                dest_gap_m = haversine_meters(portal_d[0], portal_d[1], lat2, lon2)

                if p_orig and p_orig.pack_id != bb.pack_id and orig_gap_m > 250.0:
                    need_orig_leg = True
                    l1 = find_shortest_route(
                        p_orig, self.matcher, lat1, lon1, portal_o[0], portal_o[1],
                        bearing_deg=bearing_deg, use_dijkstra_reference=use_dijkstra_reference, max_snap_radius_m=800.0
                    )
                    if not l1.valid:
                        ok_stitch = False
                    else:
                        legs.append(l1)
                elif orig_gap_m > 250.0 and (p_orig is None or p_orig.pack_id == bb.pack_id):
                    # Origin has no regional pack and is >250m from backbone portal: route directly on backbone only if snappable
                    if orig_gap_m > 1500.0:
                        ok_stitch = False

                if ok_stitch:
                    if p_dest and p_dest.pack_id != bb.pack_id and dest_gap_m > 250.0:
                        need_dest_leg = True
                    elif dest_gap_m > 1500.0 and (p_dest is None or p_dest.pack_id == bb.pack_id):
                        ok_stitch = False

                if ok_stitch:
                    bb_start = portal_o if need_orig_leg else (lat1, lon1)
                    bb_end = portal_d if need_dest_leg else (lat2, lon2)
                    l2 = find_shortest_route(
                        bb, self.matcher, bb_start[0], bb_start[1], bb_end[0], bb_end[1],
                        bearing_deg=None if need_orig_leg else bearing_deg,
                        use_dijkstra_reference=use_dijkstra_reference,
                        max_snap_radius_m=1500.0,
                    )
                    if not l2.valid:
                        ok_stitch = False
                    else:
                        legs.append(l2)

                if ok_stitch and need_dest_leg and p_dest is not None:
                    l3 = find_shortest_route(
                        p_dest, self.matcher, portal_d[0], portal_d[1], lat2, lon2,
                        use_dijkstra_reference=use_dijkstra_reference, max_snap_radius_m=800.0
                    )
                    if not l3.valid:
                        ok_stitch = False
                    else:
                        legs.append(l3)
                if ok_stitch and legs:
                    total_km = round(sum(lg.distance_km or 0.0 for lg in legs), 2)
                    total_min = round(sum(lg.duration_min or 0.0 for lg in legs), 1)
                    merged_geom: List[Tuple[float, float]] = []
                    merged_edges: List[int] = []
                    total_settled = sum(lg.settled_nodes for lg in legs)
                    for lg in legs:
                        merged_edges.extend(lg.edge_ids)
                        for pt in lg.geometry:
                            if not merged_geom or abs(merged_geom[-1][0] - pt[0]) > 1e-6 or abs(merged_geom[-1][1] - pt[1]) > 1e-6:
                                merged_geom.append(pt)
                    combined_pf = PathfinderResult(
                        valid=True,
                        distance_km=total_km,
                        duration_min=total_min,
                        duration_text=format_duration(total_min),
                        geometry=merged_geom,
                        edge_ids=merged_edges,
                        matched_start=legs[0].matched_start,
                        matched_dest=legs[-1].matched_dest,
                        pack_id="+".join(lg.pack_id for lg in legs),
                        route_source="offline_astar",
                        settled_nodes=total_settled,
                    )
                    return self._to_result(combined_pf, (time.time() - t0) * 1000.0)

        return AStarRouteResult(
            success=False,
            distance_km=None,
            duration_min=None,
            duration_text="Unavailable",
            route_type="unavailable",
            calculation_time_ms=(time.time() - t0) * 1000.0,
            message=f"Offline route unavailable ({last_error})",
            route_source="unavailable",
            error_reason=last_error,
        )

    def route_dijkstra_reference(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        res = self.route_astar(lat1, lon1, lat2, lon2, use_dijkstra_reference=True)
        return float(res.distance_km) if (res.success and res.distance_km is not None) else -1.0

    def close(self) -> None:
        for pack in self.packs.values():
            pack.close()
        self.packs.clear()
        self.is_loaded = False
