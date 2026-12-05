"""Multi-pack Offline A* & Reference Dijkstra Router over Memory-Mapped OSM Graph Packs.

Supports:
  - Independently downloadable Indian state packages (`dist/states/<state_id>/`)
  - Legacy regional packages + optional National Highway Backbone (`india_backbone`)
  - Direct cross-state unified graph routing across shared OSM border nodes (zero backbone required)
  - Polygon-aware pack selection & explicit `missing_state_pack:<state_id>` errors
  - GPS Map Matching with heading/one-way awareness & multi-candidate snapping
  - Strict failure reporting ("unavailable"): never disguises Haversine as road distance
"""

from __future__ import annotations

import heapq
import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

from .map_matcher import (
    CandidateProjection,
    GpsMapMatcher,
    MapMatchResult,
    PrevMatchState,
    haversine_meters,
    is_valid_coordinate,
)
from .mapped_pack import (
    DEFAULT_SPEED_KMH,
    MappedGraphPack,
    _UNPACK_EDGE_ROUTE,
    _UNPACK_NODE_LL,
    _UNPACK_U32,
)
from .road_pathfinder import (
    PathfinderResult,
    compute_edge_duration_sec,
    find_shortest_route,
    format_duration,
)


MAX_MULTI_STATE_SETTLED_NODES = 8_000_000
_LEGACY_COMPOSITE_PACK_IDS = frozenset({"south_tn_kl", "north_east"})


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


def _append_coord(pts: List[Tuple[float, float]], lat: float, lng: float) -> None:
    if pts:
        plat, plng = pts[-1]
        if abs(plat - lat) < 1e-6 and abs(plng - lng) < 1e-6:
            return
    pts.append((lat, lng))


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
    """Multi-pack offline router backing FastAPI, lazy state loading, cross-border routing, and verification."""

    def __init__(
        self,
        roads_bin_path: Optional[str] = None,
        spatial_bin_path: Optional[str] = None,
        dist_dir: Optional[str] = None,
        load_manifest: bool = True,
        lazy_load: bool = False,
    ):
        self.packs: Dict[str, MappedGraphPack] = {}
        self.pack_meta: Dict[str, Dict[str, Any]] = {}
        self.available_pack_specs: Dict[str, Dict[str, Any]] = {}
        self.state_adjacency: Dict[str, Dict[str, Any]] = {}
        self.default_pack_ids: List[str] = []
        self.pack_list: List[MappedGraphPack] = []
        self.pack_ord: Dict[str, int] = {}
        self.backbone_id: Optional[str] = None
        self.matcher = GpsMapMatcher()
        self.lazy_load: bool = lazy_load
        self.is_loaded: bool = False
        self.num_nodes: int = 0
        self.num_edges: int = 0
        self.load_errors: List[str] = []
        # Cross-state border bridges keyed by (pack_ord, node_idx) -> [(other_pack_ord, other_node_idx), ...]
        self.border_bridges: Dict[Tuple[int, int], List[Tuple[int, int]]] = {}
        self._bridged_pairs: Set[Tuple[int, int]] = set()
        self.shared_bridge_edges: int = 0

        resolved_dist = dist_dir
        if not resolved_dist and roads_bin_path:
            resolved_dist = os.path.dirname(roads_bin_path)
        if not resolved_dist:
            resolved_dist = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist")
        self.dist_dir = resolved_dist

        manifest_path = os.path.join(resolved_dist, "manifest.json")
        if load_manifest and os.path.isfile(manifest_path):
            self._load_from_manifest(resolved_dist, manifest_path)

        # Also auto-discover any validated state directories under <dist>/states/<state_id>
        if load_manifest:
            states_dir = os.path.join(resolved_dist, "states")
            if os.path.isdir(states_dir):
                for entry in sorted(os.listdir(states_dir)):
                    if entry in self.available_pack_specs:
                        continue
                    s_dir = os.path.join(states_dir, entry)
                    r_p = os.path.join(s_dir, f"{entry}_roads.bin")
                    sp_p = os.path.join(s_dir, f"{entry}_spatial.bin")
                    if os.path.isfile(r_p) and os.path.isfile(sp_p):
                        spec = {
                            "pack_id": entry,
                            "state": entry,
                            "is_backbone": False,
                            "roads_path": r_p,
                            "spatial_path": sp_p,
                        }
                        self.available_pack_specs[entry] = spec
                        if not self.lazy_load or entry in self.default_pack_ids or not self.default_pack_ids:
                            self._register_pack(entry, r_p, sp_p, spec)

        # Fallback explicit single-file constructor load
        if not self.available_pack_specs and not self.packs and roads_bin_path and spatial_bin_path:
            if os.path.isfile(roads_bin_path) and os.path.isfile(spatial_bin_path):
                spec = {"pack_id": "default", "roads_path": roads_bin_path, "spatial_path": spatial_bin_path}
                self.available_pack_specs["default"] = spec
                self._register_pack("default", roads_bin_path, spatial_bin_path, spec)

        self._refresh_totals()
        self._build_border_bridges()

    def _register_pack(self, pid: str, r_path: str, s_path: str, pinfo: Dict[str, Any]) -> None:
        if pid in self.packs:
            return
        try:
            pack = MappedGraphPack(pid, r_path, s_path)
            self.packs[pid] = pack
            self.pack_meta[pid] = dict(pinfo)
            spec = dict(pinfo)
            spec["roads_path"] = r_path
            spec["spatial_path"] = s_path
            self.available_pack_specs.setdefault(pid, spec)
            if pinfo.get("is_backbone") or pack.is_backbone:
                self.backbone_id = pid
        except Exception as exc:
            self.load_errors.append(f"{pid}:{exc}")

    def available_pack_ids(self) -> List[str]:
        return sorted(set(self.available_pack_specs.keys()) | set(self.packs.keys()))

    def ensure_pack_loaded(self, pid: str) -> Optional[MappedGraphPack]:
        """Lazily memory-map a declared pack on demand and wire its border bridges cleanly."""
        if pid in self.packs:
            return self.packs[pid]
        spec = self.available_pack_specs.get(pid)
        if not spec:
            return None
        r_p = spec.get("roads_path")
        sp_p = spec.get("spatial_path")
        if not r_p or not sp_p or not os.path.isfile(r_p) or not os.path.isfile(sp_p):
            return None
        self._register_pack(pid, r_p, sp_p, spec)
        if pid in self.packs:
            self._refresh_totals()
            self._build_border_bridges()
            return self.packs[pid]
        return None

    def _resolve_pack_files(self, dist_dir: str, pid: str, files: List[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str]]:
        r_obj = next((fl for fl in files if fl.get("role") == "roads"), None)
        s_obj = next((fl for fl in files if fl.get("role") == "spatial"), None)
        if not r_obj or not s_obj:
            return None, None

        def _find_candidate(obj: Dict[str, Any]) -> Optional[str]:
            candidates = []
            rel_p = obj.get("path")
            name = obj.get("name")
            if rel_p:
                candidates.append(os.path.join(dist_dir, rel_p.replace("/", os.sep)))
            if name:
                candidates.append(os.path.join(dist_dir, "states", pid, name))
                candidates.append(os.path.join(dist_dir, name))
            for cand in candidates:
                if os.path.isfile(cand):
                    return cand
            return None

        return _find_candidate(r_obj), _find_candidate(s_obj)

    def _load_from_manifest(self, dist_dir: str, manifest_path: str) -> None:
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception as exc:
            self.load_errors.append(f"manifest_read:{exc}")
            return

        self.default_pack_ids = list(manifest.get("default_pack_ids") or [])
        self.state_adjacency = dict(manifest.get("state_adjacency") or {})

        for pinfo in manifest.get("packs", []):
            pid = pinfo.get("pack_id")
            if not pid or pinfo.get("available") is False:
                continue
            r_path, s_path = self._resolve_pack_files(dist_dir, pid, pinfo.get("files", []))
            if r_path and s_path:
                spec = dict(pinfo)
                spec["roads_path"] = r_path
                spec["spatial_path"] = s_path
                self.available_pack_specs[pid] = spec
                if not self.lazy_load or pid in self.default_pack_ids or pinfo.get("default_download"):
                    self._register_pack(pid, r_path, s_path, spec)

    def _refresh_totals(self) -> None:
        self.pack_list = list(self.packs.values())
        self.pack_ord = {p.pack_id: idx for idx, p in enumerate(self.pack_list)}
        self.is_loaded = len(self.packs) > 0 or len(self.available_pack_specs) > 0
        self.num_nodes = sum(p.num_nodes for p in self.packs.values())
        self.num_edges = sum(p.num_edges for p in self.packs.values())

    def _build_border_bridges(self) -> None:
        """Build verified zero-cost portal edges only across matching OSM border nodes with spatial verification."""
        self.border_bridges.clear()
        self._bridged_pairs.clear()
        self.shared_bridge_edges = 0
        non_bb = [
            (idx, p)
            for idx, p in enumerate(self.pack_list)
            if p.pack_id != self.backbone_id and p.pack_id not in _LEGACY_COMPOSITE_PACK_IDS
        ]
        n_nb = len(non_bb)
        if n_nb < 2:
            return

        for i in range(n_nb):
            ord_a, p_a = non_bb[i]
            lats_a = p_a.nodes["lat"]
            lngs_a = p_a.nodes["lng"]
            oids_a = p_a.nodes["osm_id"]
            for j in range(i + 1, n_nb):
                ord_b, p_b = non_bb[j]
                ov_min_la = max(p_a.min_lat, p_b.min_lat) - 0.025
                ov_max_la = min(p_a.max_lat, p_b.max_lat) + 0.025
                ov_min_ln = max(p_a.min_lng, p_b.min_lng) - 0.025
                ov_max_ln = min(p_a.max_lng, p_b.max_lng) + 0.025
                if ov_min_la > ov_max_la or ov_min_ln > ov_max_ln:
                    continue

                lats_b = p_b.nodes["lat"]
                lngs_b = p_b.nodes["lng"]
                oids_b = p_b.nodes["osm_id"]

                mask_a = (
                    (oids_a > 0)
                    & (lats_a >= ov_min_la) & (lats_a <= ov_max_la)
                    & (lngs_a >= ov_min_ln) & (lngs_a <= ov_max_ln)
                )
                mask_b = (
                    (oids_b > 0)
                    & (lats_b >= ov_min_la) & (lats_b <= ov_max_la)
                    & (lngs_b >= ov_min_ln) & (lngs_b <= ov_max_ln)
                )
                idx_a = np.flatnonzero(mask_a)
                idx_b = np.flatnonzero(mask_b)
                if len(idx_a) == 0 or len(idx_b) == 0:
                    continue

                common, ia_pos, ib_pos = np.intersect1d(
                    oids_a[idx_a], oids_b[idx_b], assume_unique=False, return_indices=True
                )
                for p1, p2 in zip(idx_a[ia_pos].tolist(), idx_b[ib_pos].tolist()):
                    # Coordinate proximity guard prevents bridging unrelated nodes even on hypothetical ID collision
                    if abs(float(lats_a[p1]) - float(lats_b[p2])) > 0.00015 or abs(float(lngs_a[p1]) - float(lngs_b[p2])) > 0.00015:
                        continue
                    k1 = (ord_a, p1)
                    k2 = (ord_b, p2)
                    self.border_bridges.setdefault(k1, []).append(k2)
                    self.border_bridges.setdefault(k2, []).append(k1)
                    self.shared_bridge_edges += 1

    def _identify_point_states(self, lat: float, lng: float) -> List[str]:
        try:
            from .state_boundaries import find_states_containing_point
            from .state_config import BOUNDARIES_FILE

            if os.path.isfile(BOUNDARIES_FILE):
                return find_states_containing_point(lat, lng, use_buffer=True)
        except Exception:
            pass
        return []

    def _select_candidate_packs_for_point(
        self, lat: float, lng: float, prefer_regional: bool = True
    ) -> List[MappedGraphPack]:
        """Select packs covering a coordinate, prioritizing true polygon state matches over bbox overlap."""
        true_states = set(self._identify_point_states(lat, lng))
        backbone_pack = self.packs.get(self.backbone_id) if self.backbone_id else None

        exact_state_packs: List[MappedGraphPack] = []
        other_regional_packs: List[MappedGraphPack] = []
        for pid, pack in self.packs.items():
            if pid == self.backbone_id:
                continue
            if pack.in_coverage(lat, lng):
                if pid in true_states:
                    exact_state_packs.append(pack)
                else:
                    other_regional_packs.append(pack)

        other_regional_packs.sort(key=lambda p: (p.max_lat - p.min_lat) * (p.max_lng - p.min_lng))
        ordered: List[MappedGraphPack] = []
        ordered.extend(exact_state_packs)
        ordered.extend(other_regional_packs)

        if prefer_regional:
            if backbone_pack and backbone_pack.in_coverage(lat, lng):
                ordered.append(backbone_pack)
            return ordered
        if backbone_pack and backbone_pack.in_coverage(lat, lng):
            return [backbone_pack] + ordered
        return ordered

    def _select_pack_for_point(self, lat: float, lng: float, prefer_regional: bool = True) -> Optional[MappedGraphPack]:
        cands = self._select_candidate_packs_for_point(lat, lng, prefer_regional=prefer_regional)
        return cands[0] if cands else None

    def _packs_covering_both(self, lat1: float, lng1: float, lat2: float, lng2: float) -> List[MappedGraphPack]:
        st1 = set(self._identify_point_states(lat1, lng1))
        st2 = set(self._identify_point_states(lat2, lng2))
        same_true_state = st1 & st2
        both_endpoints_have_state_packs = bool(st1 & set(self.packs.keys())) and bool(st2 & set(self.packs.keys())) and not same_true_state

        exact_matches: List[MappedGraphPack] = []
        other_state_or_test: List[MappedGraphPack] = []
        legacy_regional: List[MappedGraphPack] = []
        for pid, pack in self.packs.items():
            if pid == self.backbone_id:
                continue
            if pack.in_coverage(lat1, lng1) and pack.in_coverage(lat2, lng2):
                if pid in same_true_state:
                    exact_matches.append(pack)
                elif pid in _LEGACY_COMPOSITE_PACK_IDS:
                    legacy_regional.append(pack)
                else:
                    other_state_or_test.append(pack)
        other_state_or_test.sort(key=lambda p: (p.max_lat - p.min_lat) * (p.max_lng - p.min_lng))
        legacy_regional.sort(key=lambda p: (p.max_lat - p.min_lat) * (p.max_lng - p.min_lng))
        out = exact_matches + other_state_or_test
        # When both endpoints belong to distinct installed per-state packs, prefer direct cross-state routing
        # before any legacy composite or backbone fallback.
        if not both_endpoints_have_state_packs:
            out.extend(legacy_regional)
            bb = self.packs.get(self.backbone_id) if self.backbone_id else None
            if bb and bb.in_coverage(lat1, lng1) and bb.in_coverage(lat2, lng2):
                out.append(bb)
        return out

    def _get_indian_state_neighbors(self) -> Dict[str, List[str]]:
        """Build state adjacency neighbor map from compiled state_adjacency + official polygon bboxes."""
        cache = getattr(self, "_cached_geo_neighbors", None)
        if cache is not None:
            return cache
        nbrs: Dict[str, Set[str]] = {}
        for sa, mp in (self.state_adjacency or {}).items():
            for sb in mp.keys():
                nbrs.setdefault(sa, set()).add(sb)
                nbrs.setdefault(sb, set()).add(sa)
        try:
            from .state_boundaries import load_state_boundaries
            from .state_config import BOUNDARIES_FILE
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
                            nbrs.setdefault(sa, set()).add(sb)
                            nbrs.setdefault(sb, set()).add(sa)
        except Exception:
            pass
        out = {k: sorted(v) for k, v in nbrs.items()}
        self._cached_geo_neighbors = out
        return out

    def select_required_states(
        self, lat1: float, lon1: float, lat2: float, lon2: float
    ) -> Dict[str, Any]:
        """Select origin, intermediate corridor, and destination state IDs using shortest available state hops."""
        from collections import deque

        st1 = self._identify_point_states(lat1, lon1)
        st2 = self._identify_point_states(lat2, lon2)
        if not st1 and not st2:
            return {"required_states": [], "missing_states": [], "available_corridor": []}

        if st1 and st2 and (set(st1) & set(st2)):
            common = next(s for s in st1 if s in st2)
            miss = [common] if common not in self.available_pack_specs else []
            return {"required_states": [common], "missing_states": miss, "available_corridor": [common] if not miss else []}

        avail = set(self.available_pack_specs.keys())
        geo_nbrs = self._get_indian_state_neighbors()

        # First search BFS strictly across available adjacent states (using compiled adjacency if present)
        def _bfs_path(allowed_nodes: Optional[Set[str]]) -> Optional[List[str]]:
            if not st1 or not st2:
                return None
            dest_set = set(st2)
            q: deque = deque()
            visited: Set[str] = set()
            for s in st1:
                if allowed_nodes is None or s in allowed_nodes:
                    q.append([s])
                    visited.add(s)
            while q:
                path = q.popleft()
                cur = path[-1]
                if cur in dest_set:
                    return path
                adj_cur = list((self.state_adjacency.get(cur) or {}).keys()) or geo_nbrs.get(cur, [])
                for nb in adj_cur:
                    if nb in visited:
                        continue
                    if allowed_nodes is not None and nb not in allowed_nodes:
                        continue
                    visited.add(nb)
                    q.append(path + [nb])
            return None

        avail_path = _bfs_path(avail)
        if avail_path:
            return {
                "required_states": avail_path,
                "missing_states": [],
                "available_corridor": avail_path,
            }

        # Fallback: full 28-state polygon graph BFS to identify exact missing endpoint/intermediate states
        full_path = _bfs_path(None) or list(dict.fromkeys(st1 + st2))
        miss = [s for s in full_path if s not in avail]
        avail_corr = [s for s in full_path if s in avail]
        return {
            "required_states": full_path,
            "missing_states": miss,
            "available_corridor": avail_corr,
        }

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
        if self.lazy_load:
            for sid in self._identify_point_states(lat, lng):
                if sid in self.available_pack_specs:
                    self.ensure_pack_loaded(sid)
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

    def _route_across_states_unified(
        self,
        lat1: float,
        lon1: float,
        lat2: float,
        lon2: float,
        bearing_deg: Optional[float],
        use_dijkstra_reference: bool,
    ) -> Optional[PathfinderResult]:
        """Optimal unified A* / Reference Dijkstra directly across connected state packs via border bridges."""
        if not self.border_bridges:
            return None

        start_packs = [
            p for p in self._select_candidate_packs_for_point(lat1, lon1, prefer_regional=True)
            if p.pack_id != self.backbone_id and p.pack_id not in _LEGACY_COMPOSITE_PACK_IDS
        ]
        dest_packs = [
            p for p in self._select_candidate_packs_for_point(lat2, lon2, prefer_regional=True)
            if p.pack_id != self.backbone_id and p.pack_id not in _LEGACY_COMPOSITE_PACK_IDS
        ]
        if not start_packs or not dest_packs:
            return None

        s_cands_all: List[Tuple[int, CandidateProjection]] = []
        for sp in start_packs:
            sm = self.matcher.match(
                lat1, lon1,
                in_coverage_fn=sp.in_coverage,
                query_candidates_fn=sp.query_candidates,
                get_edge_geom_fn=sp.get_edge_geom,
                accuracy_m=15.0,
                bearing_deg=bearing_deg,
                speed_mps=10.0 if bearing_deg is not None else 0.0,
                max_radius_m=800.0,
                top_k=8,
            )
            if sm.valid and sm.candidates:
                ord_s = self.pack_ord[sp.pack_id]
                for c in sm.candidates:
                    s_cands_all.append((ord_s, c))
                break

        d_cands_all: List[Tuple[int, CandidateProjection]] = []
        for dp in dest_packs:
            dm = self.matcher.match(
                lat2, lon2,
                in_coverage_fn=dp.in_coverage,
                query_candidates_fn=dp.query_candidates,
                get_edge_geom_fn=dp.get_edge_geom,
                accuracy_m=15.0,
                max_radius_m=800.0,
                top_k=8,
            )
            if dm.valid and dm.candidates:
                ord_d = self.pack_ord[dp.pack_id]
                for c in dm.candidates:
                    d_cands_all.append((ord_d, c))
                break

        if not s_cands_all or not d_cands_all:
            return None

        dest_by_state: Dict[Tuple[int, int], List[Tuple[int, CandidateProjection]]] = {}
        max_dest_perp = 0.0
        for di, (d_ord, dc) in enumerate(d_cands_all):
            dest_by_state.setdefault((d_ord, dc.u_node_idx), []).append((di, dc))
            if dc.perp_distance_m > max_dest_perp:
                max_dest_perp = dc.perp_distance_m

        g_dist: Dict[Tuple[int, int], float] = {}
        dur_sec: Dict[Tuple[int, int], float] = {}
        parent_state: Dict[Tuple[int, int], Optional[Tuple[int, int]]] = {}
        parent_edge: Dict[Tuple[int, int], int] = {}
        start_cand_map: Dict[Tuple[int, int], int] = {}
        closed: Set[Tuple[int, int]] = set()
        pq: List[Tuple[float, float, int, int, int]] = []  # (f, g, pack_ord, node_idx, goal_dc_idx)

        for si, (s_ord, sc) in enumerate(s_cands_all):
            st = (s_ord, sc.v_node_idx)
            if sc.proj_to_v_m < g_dist.get(st, float("inf")):
                g_dist[st] = sc.proj_to_v_m
                dur_sec[st] = compute_edge_duration_sec(sc.proj_to_v_m, sc.hw_type, sc.max_speed_kmh)
                parent_state[st] = None
                parent_edge[st] = sc.edge_idx
                start_cand_map[st] = si
                if use_dijkstra_reference:
                    h = 0.0
                else:
                    pk = self.pack_list[s_ord]
                    vlat, vlng = _UNPACK_NODE_LL(pk._roads_mm, pk._nodes_off + sc.v_node_idx * 16 + 8)
                    h = max(0.0, haversine_meters(vlat, vlng, lat2, lon2) - max_dest_perp)
                heapq.heappush(pq, (sc.proj_to_v_m + h, sc.proj_to_v_m, s_ord, sc.v_node_idx, -1))

        settled = 0
        multi_limit = (
            max(MAX_MULTI_STATE_SETTLED_NODES, sum(pk.num_nodes for pk in self.pack_list) * 2)
            if use_dijkstra_reference
            else MAX_MULTI_STATE_SETTLED_NODES
        )
        best_goal_dist = float("inf")
        best_goal_dur = 0.0
        won_end_state: Optional[Tuple[int, int]] = None
        won_dc_idx = -1

        while pq:
            f_cost, g_cost, p_ord, u, dc_idx = heapq.heappop(pq)
            if p_ord == -2:
                if g_cost <= best_goal_dist + 1e-6:
                    best_goal_dist = g_cost
                    won_dc_idx = dc_idx
                    break
                continue

            st = (p_ord, u)
            if st in closed or g_cost > g_dist.get(st, float("inf")) + 1e-6:
                continue
            closed.add(st)
            settled += 1

            if st in dest_by_state:
                for di, dc in dest_by_state[st]:
                    total_d = g_cost + dc.u_to_proj_m
                    if total_d < best_goal_dist:
                        best_goal_dist = total_d
                        best_goal_dur = dur_sec[st] + compute_edge_duration_sec(dc.u_to_proj_m, dc.hw_type, dc.max_speed_kmh)
                        won_end_state = st
                        won_dc_idx = di
                        heapq.heappush(pq, (total_d, total_d, -2, -1, di))

            if settled >= multi_limit:
                return PathfinderResult(
                    valid=False,
                    distance_km=None,
                    duration_min=None,
                    duration_text="Unavailable",
                    error_reason="multi_state_search_limit_exceeded",
                    settled_nodes=settled,
                )

            # Relax zero-cost border bridge hops first
            bridges = self.border_bridges.get(st)
            if bridges:
                u_dur = dur_sec[st]
                sc_st = start_cand_map[st]
                for other_st in bridges:
                    if other_st in closed:
                        continue
                    if g_cost < g_dist.get(other_st, float("inf")):
                        g_dist[other_st] = g_cost
                        dur_sec[other_st] = u_dur
                        parent_state[other_st] = st
                        parent_edge[other_st] = -2  # portal bridge marker
                        start_cand_map[other_st] = sc_st
                        if use_dijkstra_reference:
                            h = 0.0
                        else:
                            o_pk = self.pack_list[other_st[0]]
                            olat, olng = _UNPACK_NODE_LL(o_pk._roads_mm, o_pk._nodes_off + other_st[1] * 16 + 8)
                            h = max(0.0, haversine_meters(olat, olng, lat2, lon2) - max_dest_perp)
                        heapq.heappush(pq, (g_cost + h, g_cost, other_st[0], other_st[1], -1))

            pk = self.pack_list[p_ord]
            roads_mm = pk._roads_mm
            e_start = _UNPACK_U32(roads_mm, pk._offsets_off + u * 4)[0]
            e_end = _UNPACK_U32(roads_mm, pk._offsets_off + (u + 1) * 4)[0]
            u_dur = dur_sec[st]
            sc_u = start_cand_map[st]
            u_prev_e = parent_edge.get(st, -1)
            pk_has_tr = bool(getattr(pk, "restricted_from_edges", None))

            for e_idx in range(e_start, e_end):
                if pk_has_tr and u_prev_e >= 0 and not pk.is_turn_allowed(u_prev_e, e_idx):
                    continue
                _eid, v, elen, hw_type, _ow, max_spd = _UNPACK_EDGE_ROUTE(roads_mm, pk._edges_off + e_idx * 24)
                if elen <= 0.0:
                    continue
                nxt = (p_ord, v)
                if nxt in closed:
                    continue
                next_g = g_cost + elen
                if next_g < g_dist.get(nxt, float("inf")):
                    g_dist[nxt] = next_g
                    dur_sec[nxt] = u_dur + compute_edge_duration_sec(elen, hw_type, max_spd)
                    parent_state[nxt] = st
                    parent_edge[nxt] = e_idx
                    start_cand_map[nxt] = sc_u
                    if use_dijkstra_reference:
                        h = 0.0
                    else:
                        vlat, vlng = _UNPACK_NODE_LL(roads_mm, pk._nodes_off + v * 16 + 8)
                        h = max(0.0, haversine_meters(vlat, vlng, lat2, lon2) - max_dest_perp)
                    heapq.heappush(pq, (next_g + h, next_g, p_ord, v, -1))

        if won_end_state is None or won_dc_idx < 0:
            return None

        # Backtrack across state hops
        traversed: List[Tuple[int, int]] = []  # (pack_ord, edge_idx)
        curr: Optional[Tuple[int, int]] = won_end_state
        sc_idx = 0
        start_ord_edge: Tuple[int, int] = (-1, -1)
        visited_packs_order: List[str] = []

        while curr is not None:
            pid_c = self.pack_list[curr[0]].pack_id
            if not visited_packs_order or visited_packs_order[-1] != pid_c:
                visited_packs_order.append(pid_c)
            p_st = parent_state.get(curr)
            p_edge = parent_edge.get(curr, -1)
            if p_st is None:
                sc_idx = start_cand_map.get(curr, 0)
                start_ord_edge = (curr[0], p_edge)
                break
            if p_edge >= 0:
                traversed.append((curr[0], p_edge))
            curr = p_st

        traversed.reverse()
        visited_packs_order.reverse()
        s_ord, sc = s_cands_all[sc_idx] if 0 <= sc_idx < len(s_cands_all) else s_cands_all[0]
        d_ord, dc = d_cands_all[won_dc_idx]

        geom: List[Tuple[float, float]] = []
        _append_coord(geom, sc.snapped_lat, sc.snapped_lng)
        if start_ord_edge[1] >= 0:
            spk = self.pack_list[start_ord_edge[0]]
            srec = spk.edges[start_ord_edge[1]]
            soff, scnt = int(srec["geom_offset"]), int(srec["geom_length"])
            for p in range(sc.seg_idx + 1, scnt):
                gp = spk.geom[soff + p]
                _append_coord(geom, float(gp["lat"]), float(gp["lng"]))

        edge_ids = [sc.edge_id]
        for p_o, e_i in traversed:
            epk = self.pack_list[p_o]
            erecs = epk.edges[e_i]
            edge_ids.append(int(erecs["edge_id"]))
            goff, gcnt = int(erecs["geom_offset"]), int(erecs["geom_length"])
            for p in range(gcnt):
                gp = epk.geom[goff + p]
                _append_coord(geom, float(gp["lat"]), float(gp["lng"]))

        edge_ids.append(dc.edge_id)
        dpk = self.pack_list[d_ord]
        drec = dpk.edges[dc.edge_idx]
        doff, dcnt = int(drec["geom_offset"]), int(drec["geom_length"])
        for p in range(min(dc.seg_idx + 1, dcnt)):
            gp = dpk.geom[doff + p]
            _append_coord(geom, float(gp["lat"]), float(gp["lng"]))
        _append_coord(geom, dc.snapped_lat, dc.snapped_lng)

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
            pack_id="+".join(visited_packs_order),
            route_source="offline_astar",
            settled_nodes=settled,
        )

    def _find_backbone_portal(
        self, lat: float, lng: float, local_pack: Optional[MappedGraphPack], backbone: MappedGraphPack
    ) -> Optional[Tuple[float, float]]:
        """Find nearest major highway junction present in optional backbone within 25km."""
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

        # Lazily open endpoint & intermediate corridor state packages when lazy_load=True
        if self.lazy_load:
            corridor_info = self.select_required_states(lat1, lon1, lat2, lon2)
            for sid in corridor_info.get("available_corridor", []):
                self.ensure_pack_loaded(sid)
            if corridor_info.get("missing_states") and self.backbone_id is None:
                for pid, spec in self.available_pack_specs.items():
                    if spec.get("is_backbone"):
                        self.ensure_pack_loaded(pid)
            if not self.packs:
                for pid in list(self.available_pack_specs.keys()):
                    self.ensure_pack_loaded(pid)

        # 1. Try single pack covering both points (exact polygon state pack preferred, then regional, then backbone)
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

        # 2. Direct cross-state unified A* across connected state packs (NO backbone required!)
        if self.lazy_load and last_error.endswith(":disconnected_no_path") and candidates:
            base_pid = candidates[0].pack_id
            r_min_lat, r_max_lat = min(lat1, lat2) - 0.25, max(lat1, lat2) + 0.25
            r_min_lng, r_max_lng = min(lon1, lon2) - 0.25, max(lon1, lon2) + 0.25
            nbrs_for_base = set((self.state_adjacency.get(base_pid) or {}).keys()) | set(
                self._get_indian_state_neighbors().get(base_pid, [])
            )
            for sid in sorted(nbrs_for_base):
                if sid in self.packs or sid not in self.available_pack_specs:
                    continue
                bbox = self.available_pack_specs[sid].get("bbox") or {}
                if not bbox or not (
                    float(bbox.get("max_lat", -90.0)) < r_min_lat
                    or float(bbox.get("min_lat", 90.0)) > r_max_lat
                    or float(bbox.get("max_lng", -180.0)) < r_min_lng
                    or float(bbox.get("min_lng", 180.0)) > r_max_lng
                ):
                    self.ensure_pack_loaded(sid)

        if len(self.packs) >= 2 and self.border_bridges:
            unified_pf = self._route_across_states_unified(
                lat1, lon1, lat2, lon2, bearing_deg=bearing_deg, use_dijkstra_reference=use_dijkstra_reference
            )
            if unified_pf is not None and unified_pf.valid:
                return self._to_result(unified_pf, (time.time() - t0) * 1000.0)

        # 3. Optional Backbone stitch fallback ONLY if india_backbone is explicitly installed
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
                elif orig_gap_m > 1500.0 and (p_orig is None or p_orig.pack_id == bb.pack_id):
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
                            _append_coord(merged_geom, pt[0], pt[1])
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

        # Explicit missing-state-pack diagnostic if origin or destination state is unbuilt/uninstalled
        dest_states = self._identify_point_states(lat2, lon2)
        orig_states = self._identify_point_states(lat1, lon1)
        missing_dest = [s for s in dest_states if s not in self.packs]
        missing_orig = [s for s in orig_states if s not in self.packs]
        if missing_dest:
            miss_s = missing_dest[0]
            return AStarRouteResult(
                success=False,
                distance_km=None,
                duration_min=None,
                duration_text="Unavailable",
                route_type="unavailable",
                calculation_time_ms=(time.time() - t0) * 1000.0,
                message=f"Required destination state package '{miss_s}' is not installed",
                route_source="unavailable",
                error_reason=f"missing_state_pack:{miss_s}",
            )
        if missing_orig:
            miss_o = missing_orig[0]
            return AStarRouteResult(
                success=False,
                distance_km=None,
                duration_min=None,
                duration_text="Unavailable",
                route_type="unavailable",
                calculation_time_ms=(time.time() - t0) * 1000.0,
                message=f"Required origin state package '{miss_o}' is not installed",
                route_source="unavailable",
                error_reason=f"missing_state_pack:{miss_o}",
            )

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
        self.pack_list.clear()
        self.pack_ord.clear()
        self.border_bridges.clear()
        self.is_loaded = False
