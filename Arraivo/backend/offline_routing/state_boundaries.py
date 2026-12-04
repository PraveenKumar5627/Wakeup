"""Official OSM administrative boundary extractor & fast 2D spatial polygon filter.

Extracts all 28 Indian state polygons (`boundary=administrative`, `admin_level=4`)
plus adjacent UT enclave checks directly from the local Geofabrik India PBF, and builds
an exact cell-accelerated point-in-polygon + segment-border-intersection filter.
"""

from __future__ import annotations

import bisect
import gzip
import json
import math
import os
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import osmium

try:
    from .state_config import (
        BOUNDARIES_FILE,
        INDIA_FULL_PBF,
        ISO_TO_STATE_ID,
        ISO_TO_UT_ID,
        REQUIRED_STATE_IDS,
        REQUIRED_UT_IDS,
        STATES_CONFIG,
        UNION_TERRITORIES_CONFIG,
    )
except ImportError:
    from state_config import (
        BOUNDARIES_FILE,
        INDIA_FULL_PBF,
        ISO_TO_STATE_ID,
        ISO_TO_UT_ID,
        REQUIRED_STATE_IDS,
        REQUIRED_UT_IDS,
        STATES_CONFIG,
        UNION_TERRITORIES_CONFIG,
    )


UT_ENCLAVE_ISOS = dict(ISO_TO_UT_ID)


def _stitch_rings(
    way_ids: Sequence[int],
    way_nodes: Dict[int, List[int]],
    node_coords: Dict[int, Tuple[float, float]],
) -> List[List[Tuple[float, float]]]:
    segs = [list(way_nodes[w]) for w in way_ids if w in way_nodes and len(way_nodes[w]) >= 2]
    rings: List[List[Tuple[float, float]]] = []
    unused = set(range(len(segs)))
    by_end: Dict[int, List[Tuple[int, bool]]] = {}
    for i, s in enumerate(segs):
        by_end.setdefault(s[0], []).append((i, False))
        by_end.setdefault(s[-1], []).append((i, True))

    while unused:
        i0 = min(unused)
        unused.remove(i0)
        chain = list(segs[i0])
        while chain[0] != chain[-1]:
            extended = False
            for idx, is_rev in by_end.get(chain[-1], []):
                if idx in unused:
                    unused.remove(idx)
                    s = segs[idx]
                    chain.extend((s[::-1] if is_rev else s)[1:])
                    extended = True
                    break
            if not extended:
                for idx, is_rev in by_end.get(chain[0], []):
                    if idx in unused:
                        unused.remove(idx)
                        s = segs[idx]
                        chain = (s if is_rev else s[::-1])[:-1] + chain
                        extended = True
                        break
            if not extended:
                break
        coords = [node_coords[nid] for nid in chain if nid in node_coords]
        if len(coords) >= 3:
            if coords[0] != coords[-1]:
                coords.append(coords[0])
            rings.append(coords)
    return rings


def _point_in_single_ring(lat: float, lng: float, ring: Sequence[Tuple[float, float]]) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if (yi > lat) != (yj > lat):
            denom = (yj - yi)
            if abs(denom) > 1e-15:
                x_intersect = xi + (lat - yi) * (xj - xi) / denom
                if lng < x_intersect:
                    inside = not inside
        j = i
    return inside


def _point_in_rings(
    lat: float,
    lng: float,
    outer_rings: Sequence[Sequence[Tuple[float, float]]],
    inner_rings: Sequence[Sequence[Tuple[float, float]]],
) -> bool:
    in_outer = any(_point_in_single_ring(lat, lng, r) for r in outer_rings)
    if not in_outer:
        return False
    if inner_rings and any(_point_in_single_ring(lat, lng, r) for r in inner_rings):
        return False
    return True


def _orient(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segments_intersect(
    a_lat: float,
    a_lng: float,
    b_lat: float,
    b_lng: float,
    c_lat: float,
    c_lng: float,
    d_lat: float,
    d_lng: float,
) -> bool:
    if (
        max(a_lat, b_lat) < min(c_lat, d_lat)
        or max(c_lat, d_lat) < min(a_lat, b_lat)
        or max(a_lng, b_lng) < min(c_lng, d_lng)
        or max(c_lng, d_lng) < min(a_lng, b_lng)
    ):
        return False
    o1 = _orient(a_lng, a_lat, b_lng, b_lat, c_lng, c_lat)
    o2 = _orient(a_lng, a_lat, b_lng, b_lat, d_lng, d_lat)
    o3 = _orient(c_lng, c_lat, d_lng, d_lat, a_lng, a_lat)
    o4 = _orient(c_lng, c_lat, d_lng, d_lat, b_lng, b_lat)
    if ((o1 > 0.0 and o2 < 0.0) or (o1 < 0.0 and o2 > 0.0)) and (
        (o3 > 0.0 and o4 < 0.0) or (o3 < 0.0 and o4 > 0.0)
    ):
        return True
    eps = 1e-11
    if abs(o1) <= eps and min(a_lng, b_lng) - eps <= c_lng <= max(a_lng, b_lng) + eps and min(a_lat, b_lat) - eps <= c_lat <= max(a_lat, b_lat) + eps:
        return True
    if abs(o2) <= eps and min(a_lng, b_lng) - eps <= d_lng <= max(a_lng, b_lng) + eps and min(a_lat, b_lat) - eps <= d_lat <= max(a_lat, b_lat) + eps:
        return True
    if abs(o3) <= eps and min(c_lng, d_lng) - eps <= a_lng <= max(c_lng, d_lng) + eps and min(c_lat, d_lat) - eps <= a_lat <= max(c_lat, d_lat) + eps:
        return True
    if abs(o4) <= eps and min(c_lng, d_lng) - eps <= b_lng <= max(c_lng, d_lng) + eps and min(c_lat, d_lat) - eps <= b_lat <= max(c_lat, d_lat) + eps:
        return True
    return False


def _point_to_segment_deg_sq(
    p_lat: float, p_lng: float, a_lat: float, a_lng: float, b_lat: float, b_lng: float
) -> float:
    dx = b_lng - a_lng
    dy = b_lat - a_lat
    seg_sq = dx * dx + dy * dy
    if seg_sq < 1e-18:
        return (p_lng - a_lng) ** 2 + (p_lat - a_lat) ** 2
    t = max(0.0, min(1.0, ((p_lng - a_lng) * dx + (p_lat - a_lat) * dy) / seg_sq))
    px = a_lng + t * dx
    py = a_lat + t * dy
    return (p_lng - px) ** 2 + (p_lat - py) ** 2


class PolygonBoundaryFilter:
    """Fast 2D grid-indexed polygon & boundary-overlap geometric filter."""

    CELL_OUTSIDE = 0
    CELL_INSIDE = 1
    CELL_BORDER = 2

    def __init__(
        self,
        state_id: str,
        outer_rings: Sequence[Sequence[Tuple[float, float]]],
        inner_rings: Sequence[Sequence[Tuple[float, float]]] = (),
        boundary_overlap_m: float = 600.0,
        cell_deg: float = 0.025,
    ):
        self.state_id = state_id
        self.outer_rings = [list(map(tuple, r)) for r in outer_rings if len(r) >= 3]
        self.inner_rings = [list(map(tuple, r)) for r in inner_rings if len(r) >= 3]
        self.boundary_overlap_m = max(0.0, float(boundary_overlap_m))
        self.cell_deg = max(0.005, float(cell_deg))

        if not self.outer_rings:
            raise ValueError(f"State '{state_id}' has no valid outer polygon rings")

        # Approx degree buffer (~111 km/deg; slightly generous along longitude for buffer containment)
        self.overlap_deg = self.boundary_overlap_m / 111320.0
        self.overlap_deg_sq = self.overlap_deg * self.overlap_deg

        raw_min_lat = min(p[0] for r in self.outer_rings for p in r)
        raw_max_lat = max(p[0] for r in self.outer_rings for p in r)
        raw_min_lng = min(p[1] for r in self.outer_rings for p in r)
        raw_max_lng = max(p[1] for r in self.outer_rings for p in r)

        self.strict_bbox = (raw_min_lat, raw_min_lng, raw_max_lat, raw_max_lng)
        pad = self.overlap_deg + self.cell_deg
        self.min_lat = raw_min_lat - pad
        self.min_lng = raw_min_lng - pad
        self.max_lat = raw_max_lat + pad
        self.max_lng = raw_max_lng + pad
        self.buffered_bbox = (self.min_lat, self.min_lng, self.max_lat, self.max_lng)

        self.rows = max(1, int(math.ceil((self.max_lat - self.min_lat) / self.cell_deg)))
        self.cols = max(1, int(math.ceil((self.max_lng - self.min_lng) / self.cell_deg)))
        self._inv_c = 1.0 / self.cell_deg

        # Build segment index across bordered spatial grid cells + per-row scanline buckets
        self._segments: List[Tuple[float, float, float, float]] = []
        total_cells = self.rows * self.cols
        self._cell_edges: List[List[int]] = [[] for _ in range(total_cells)]
        inv_c = self._inv_c

        outer_row_segs: List[List[Tuple[float, float, float, float, int]]] = [[] for _ in range(self.rows)]
        inner_row_segs: List[List[Tuple[float, float, float, float, int]]] = [[] for _ in range(self.rows)]

        def _index_rings(rings_seq, row_bucket):
            for r_idx, ring in enumerate(rings_seq):
                for i in range(len(ring) - 1):
                    a_lat, a_lng = ring[i]
                    b_lat, b_lng = ring[i + 1]
                    s_idx = len(self._segments)
                    self._segments.append((a_lat, a_lng, b_lat, b_lng))
                    s_min_lat = min(a_lat, b_lat) - self.overlap_deg
                    s_max_lat = max(a_lat, b_lat) + self.overlap_deg
                    s_min_lng = min(a_lng, b_lng) - self.overlap_deg
                    s_max_lng = max(a_lng, b_lng) + self.overlap_deg
                    r0 = max(0, min(self.rows - 1, int(math.floor((s_min_lat - self.min_lat) * inv_c))))
                    r1 = max(0, min(self.rows - 1, int(math.floor((s_max_lat - self.min_lat) * inv_c))))
                    c0 = max(0, min(self.cols - 1, int(math.floor((s_min_lng - self.min_lng) * inv_c))))
                    c1 = max(0, min(self.cols - 1, int(math.floor((s_max_lng - self.min_lng) * inv_c))))
                    for rr in range(r0, r1 + 1):
                        base = rr * self.cols
                        for cc in range(c0, c1 + 1):
                            self._cell_edges[base + cc].append(s_idx)
                    # Register segment into every row whose Y-interval crosses it for O(edges_in_row) ray-casting
                    if a_lat != b_lat:
                        rl0 = max(0, min(self.rows - 1, int(math.floor((min(a_lat, b_lat) - self.min_lat) * inv_c))))
                        rl1 = max(0, min(self.rows - 1, int(math.floor((max(a_lat, b_lat) - self.min_lat) * inv_c))))
                        row_seg = (a_lat, a_lng, b_lat, b_lng, r_idx)
                        for rr in range(rl0, rl1 + 1):
                            row_bucket[rr].append(row_seg)

        _index_rings(self.outer_rings, outer_row_segs)
        _index_rings(self.inner_rings, inner_row_segs)
        self._outer_row_segs = outer_row_segs
        self._inner_row_segs = inner_row_segs

        self._cell_state = bytearray(total_cells)
        for rr in range(self.rows):
            c_lat = self.min_lat + (rr + 0.5) * self.cell_deg
            xs_out = []
            for y1, x1, y2, x2, _ in outer_row_segs[rr]:
                if (y1 > c_lat) != (y2 > c_lat):
                    xs_out.append(x1 + (c_lat - y1) * (x2 - x1) / (y2 - y1))
            xs_out.sort()
            xs_in = []
            for y1, x1, y2, x2, _ in inner_row_segs[rr]:
                if (y1 > c_lat) != (y2 > c_lat):
                    xs_in.append(x1 + (c_lat - y1) * (x2 - x1) / (y2 - y1))
            xs_in.sort()

            base = rr * self.cols
            for cc in range(self.cols):
                cid = base + cc
                if self._cell_edges[cid]:
                    self._cell_state[cid] = self.CELL_BORDER
                elif xs_out:
                    c_lng = self.min_lng + (cc + 0.5) * self.cell_deg
                    if (bisect.bisect_right(xs_out, c_lng) & 1) == 1:
                        if not xs_in or (bisect.bisect_right(xs_in, c_lng) & 1) == 0:
                            self._cell_state[cid] = self.CELL_INSIDE

    def _cell_id(self, lat: float, lng: float) -> int:
        if not (self.min_lat <= lat <= self.max_lat and self.min_lng <= lng <= self.max_lng):
            return -1
        rr = max(0, min(self.rows - 1, int(math.floor((lat - self.min_lat) * self._inv_c))))
        cc = max(0, min(self.cols - 1, int(math.floor((lng - self.min_lng) * self._inv_c))))
        return rr * self.cols + cc

    def _strict_ray_cast(self, lat: float, lng: float) -> bool:
        if not (self.min_lat <= lat <= self.max_lat and self.min_lng <= lng <= self.max_lng):
            return False
        rr = max(0, min(self.rows - 1, int(math.floor((lat - self.min_lat) * self._inv_c))))
        out_mask = 0
        for y1, x1, y2, x2, r_idx in self._outer_row_segs[rr]:
            if (y1 > lat) != (y2 > lat):
                if lng < (x1 + (lat - y1) * (x2 - x1) / (y2 - y1)):
                    out_mask ^= (1 << r_idx)
        if out_mask == 0:
            return False
        if self.inner_rings:
            in_mask = 0
            for y1, x1, y2, x2, r_idx in self._inner_row_segs[rr]:
                if (y1 > lat) != (y2 > lat):
                    if lng < (x1 + (lat - y1) * (x2 - x1) / (y2 - y1)):
                        in_mask ^= (1 << r_idx)
            if in_mask != 0:
                return False
        return True

    def strictly_inside(self, lat: float, lng: float) -> bool:
        cid = self._cell_id(lat, lng)
        if cid < 0:
            return False
        st = self._cell_state[cid]
        if st == self.CELL_INSIDE:
            return True
        if st == self.CELL_OUTSIDE:
            return False
        return self._strict_ray_cast(lat, lng)

    def near_boundary(self, lat: float, lng: float) -> bool:
        if self.overlap_deg <= 0.0:
            return False
        cid = self._cell_id(lat, lng)
        if cid < 0 or self._cell_state[cid] != self.CELL_BORDER:
            return False
        tol_sq = self.overlap_deg_sq
        for s_idx in self._cell_edges[cid]:
            a_lat, a_lng, b_lat, b_lng = self._segments[s_idx]
            if _point_to_segment_deg_sq(lat, lng, a_lat, a_lng, b_lat, b_lng) <= tol_sq:
                return True
        return False

    def contains_point(self, lat: float, lng: float, use_buffer: bool = True) -> bool:
        cid = self._cell_id(lat, lng)
        if cid < 0:
            return False
        st = self._cell_state[cid]
        if st == self.CELL_INSIDE:
            return True
        if st == self.CELL_OUTSIDE:
            return False
        if self._strict_ray_cast(lat, lng):
            return True
        if use_buffer and self.overlap_deg > 0.0:
            return self.near_boundary(lat, lng)
        return False

    def segment_intersects(self, lat1: float, lng1: float, lat2: float, lng2: float, use_buffer: bool = True) -> bool:
        s_min_lat = min(lat1, lat2)
        s_max_lat = max(lat1, lat2)
        s_min_lng = min(lng1, lng2)
        s_max_lng = max(lng1, lng2)
        if s_max_lat < self.min_lat or s_min_lat > self.max_lat or s_max_lng < self.min_lng or s_min_lng > self.max_lng:
            return False

        # Fast path when both endpoints sit in single cells
        cid1 = self._cell_id(lat1, lng1)
        cid2 = self._cell_id(lat2, lng2)
        if cid1 >= 0 and self._cell_state[cid1] == self.CELL_INSIDE:
            return True
        if cid2 >= 0 and self._cell_state[cid2] == self.CELL_INSIDE:
            return True
        if cid1 >= 0 and cid1 == cid2 and self._cell_state[cid1] == self.CELL_OUTSIDE:
            return False

        if self.contains_point(lat1, lng1, use_buffer=use_buffer) or self.contains_point(lat2, lng2, use_buffer=use_buffer):
            return True

        # Check all border cells overlapped by segment bounding box for direct edge crossing
        r0 = max(0, min(self.rows - 1, int(math.floor((s_min_lat - self.min_lat) / self.cell_deg))))
        r1 = max(0, min(self.rows - 1, int(math.floor((s_max_lat - self.min_lat) / self.cell_deg))))
        c0 = max(0, min(self.cols - 1, int(math.floor((s_min_lng - self.min_lng) / self.cell_deg))))
        c1 = max(0, min(self.cols - 1, int(math.floor((s_max_lng - self.min_lng) / self.cell_deg))))
        seen_segs = set()
        for rr in range(r0, r1 + 1):
            base = rr * self.cols
            for cc in range(c0, c1 + 1):
                cid = base + cc
                st = self._cell_state[cid]
                if st == self.CELL_INSIDE:
                    return True
                if st == self.CELL_BORDER:
                    for s_idx in self._cell_edges[cid]:
                        if s_idx in seen_segs:
                            continue
                        seen_segs.add(s_idx)
                        a_lat, a_lng, b_lat, b_lng = self._segments[s_idx]
                        if _segments_intersect(lat1, lng1, lat2, lng2, a_lat, a_lng, b_lat, b_lng):
                            return True
        return False

    def way_or_polyline_intersects(self, lats: Sequence[float], lngs: Sequence[float], use_buffer: bool = True) -> bool:
        n = len(lats)
        if n < 2:
            return False
        w_min_la, w_max_la = min(lats), max(lats)
        w_min_ln, w_max_ln = min(lngs), max(lngs)
        if w_max_la < self.min_lat or w_min_la > self.max_lat or w_max_ln < self.min_lng or w_min_ln > self.max_lng:
            return False
        for i in range(n - 1):
            if self.segment_intersects(lats[i], lngs[i], lats[i + 1], lngs[i + 1], use_buffer=use_buffer):
                return True
        return False


def extract_all_state_boundaries(
    pbf_path: str = INDIA_FULL_PBF,
    out_path: str = BOUNDARIES_FILE,
    force: bool = False,
) -> Dict:
    """Extract all 28 Indian state admin_level=4 polygons + UT enclave references from local PBF."""
    if os.path.isfile(out_path) and not force:
        return load_state_boundaries(out_path)
    if not os.path.isfile(pbf_path):
        raise FileNotFoundError(f"India PBF not found for boundary extraction: {pbf_path}")

    t0 = time.time()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    target_isos = dict(ISO_TO_STATE_ID)
    ut_isos = dict(UT_ENCLAVE_ISOS)

    tracker = osmium.IdTracker()
    rel_info: Dict[str, Dict] = {}
    ut_rel_info: Dict[str, Dict] = {}

    for r in osmium.FileProcessor(pbf_path, osmium.osm.RELATION).with_filter(osmium.filter.TagFilter(("admin_level", "4"))):
        if r.tags.get("boundary") != "administrative":
            continue
        iso = r.tags.get("ISO3166-2", "")
        if iso in target_isos:
            sid = target_isos[iso]
            members = [(m.ref, m.role or "outer") for m in r.members if m.type == "w"]
            rel_info[sid] = {
                "state_id": sid,
                "iso_code": iso,
                "osm_relation_id": int(r.id),
                "name": r.tags.get("name:en") or r.tags.get("name") or sid,
                "ways": members,
            }
            for wid, _ in members:
                tracker.add_way(wid)
        elif iso in ut_isos:
            uid = ut_isos[iso]
            members = [(m.ref, m.role or "outer") for m in r.members if m.type == "w"]
            ut_rel_info[uid] = {
                "ut_id": uid,
                "iso_code": iso,
                "osm_relation_id": int(r.id),
                "ways": members,
            }
            for wid, _ in members:
                tracker.add_way(wid)

    way_nodes: Dict[int, List[int]] = {}
    for w in osmium.FileProcessor(pbf_path, osmium.osm.WAY).with_filter(tracker.id_filter()):
        refs = [nd.ref for nd in w.nodes]
        way_nodes[w.id] = refs
        for nid in refs:
            tracker.add_node(nid)

    node_coords: Dict[int, Tuple[float, float]] = {}
    for n in osmium.FileProcessor(pbf_path, osmium.osm.NODE).with_filter(tracker.id_filter()):
        if n.location.valid():
            node_coords[n.id] = (round(n.location.lat, 6), round(n.location.lon, 6))

    # Build UT outer rings so holes created purely by UT enclaves (Puducherry, Mahe, Yanam, etc.)
    # can be absorbed into their surrounding state cleanly when building 28 state-only packs.
    ut_outers: List[Tuple[str, List[Tuple[float, float]]]] = []
    for uid, info in ut_rel_info.items():
        wids = [wid for wid, role in info["ways"] if role != "inner"]
        for ring in _stitch_rings(wids, way_nodes, node_coords):
            ut_outers.append((uid, ring))

    states_out: Dict[str, Dict] = {}
    for sid in REQUIRED_STATE_IDS:
        if sid not in rel_info:
            raise RuntimeError(f"Official OSM admin_level=4 relation missing for '{sid}' in {pbf_path}")
        info = rel_info[sid]
        outer_wids = [wid for wid, role in info["ways"] if role != "inner"]
        inner_wids = [wid for wid, role in info["ways"] if role == "inner"]
        outer_rings = _stitch_rings(outer_wids, way_nodes, node_coords)
        raw_inner_rings = _stitch_rings(inner_wids, way_nodes, node_coords)

        kept_inner_rings: List[List[Tuple[float, float]]] = []
        absorbed_ut_enclaves: List[str] = []
        cfg = STATES_CONFIG[sid]
        for ir in raw_inner_rings:
            clat = sum(p[0] for p in ir) / len(ir)
            clng = sum(p[1] for p in ir) / len(ir)
            matched_ut = None
            if cfg.absorb_ut_enclave_holes:
                for uid, ut_ring in ut_outers:
                    if _point_in_single_ring(clat, clng, ut_ring):
                        matched_ut = uid
                        break
            if matched_ut is not None:
                absorbed_ut_enclaves.append(matched_ut)
            else:
                kept_inner_rings.append(ir)

        all_pts = [pt for ring in outer_rings for pt in ring]
        bbox = {
            "min_lat": round(min(p[0] for p in all_pts), 6),
            "min_lng": round(min(p[1] for p in all_pts), 6),
            "max_lat": round(max(p[0] for p in all_pts), 6),
            "max_lng": round(max(p[1] for p in all_pts), 6),
        }
        states_out[sid] = {
            "state_id": sid,
            "state_name": cfg.state_name,
            "iso_code": info["iso_code"],
            "osm_relation_id": info["osm_relation_id"],
            "bbox": bbox,
            "outer_rings": outer_rings,
            "inner_rings": kept_inner_rings,
            "raw_inner_count": len(raw_inner_rings),
            "absorbed_ut_enclaves": sorted(set(absorbed_ut_enclaves)),
        }

    uts_out: Dict[str, Dict] = {}
    for uid in REQUIRED_UT_IDS:
        if uid not in ut_rel_info:
            raise RuntimeError(f"Official OSM admin_level=4 relation missing for UT '{uid}' in {pbf_path}")
        uinfo = ut_rel_info[uid]
        ucfg = UNION_TERRITORIES_CONFIG[uid]
        u_outer_wids = [wid for wid, role in uinfo["ways"] if role != "inner"]
        u_inner_wids = [wid for wid, role in uinfo["ways"] if role == "inner"]
        u_outers = _stitch_rings(u_outer_wids, way_nodes, node_coords)
        u_inners = _stitch_rings(u_inner_wids, way_nodes, node_coords)
        u_pts = [pt for ring in u_outers for pt in ring]
        u_bbox = {
            "min_lat": round(min(p[0] for p in u_pts), 6),
            "min_lng": round(min(p[1] for p in u_pts), 6),
            "max_lat": round(max(p[0] for p in u_pts), 6),
            "max_lng": round(max(p[1] for p in u_pts), 6),
        } if u_pts else {}
        uts_out[uid] = {
            "ut_id": uid,
            "ut_name": ucfg.ut_name,
            "iso_code": uinfo["iso_code"],
            "osm_relation_id": uinfo["osm_relation_id"],
            "integration_strategy": ucfg.integration_strategy,
            "adjacent_states": list(ucfg.adjacent_states),
            "bbox": u_bbox,
            "outer_rings": u_outers,
            "inner_rings": u_inners,
            "notes": ucfg.notes,
        }

    payload = {
        "source": "OpenStreetMap admin_level=4 boundaries via Geofabrik india-latest.osm.pbf",
        "extracted_seconds": round(time.time() - t0, 2),
        "state_count": len(states_out),
        "ut_count": len(uts_out),
        "states": states_out,
        "union_territories": uts_out,
    }
    with gzip.open(out_path, "wt", encoding="utf-8") as gz:
        json.dump(payload, gz)
    return payload


_BOUNDARY_CACHE: Optional[Dict] = None


def validate_state_polygons_data(data: Dict) -> Dict[str, object]:
    """Validate completeness, closure, relation IDs, ISO codes, and coordinate bounds of 28 states + 8 UTs."""
    errors: List[str] = []
    states = data.get("states") or {}
    if len(states) != len(REQUIRED_STATE_IDS):
        errors.append(f"Expected {len(REQUIRED_STATE_IDS)} states, found {len(states)}")

    total_outer_rings = 0
    total_inner_rings = 0
    for sid in REQUIRED_STATE_IDS:
        cfg = STATES_CONFIG[sid]
        st = states.get(sid)
        if not st:
            errors.append(f"Missing polygon entry for state '{sid}'")
            continue
        if st.get("iso_code") != cfg.iso_code:
            errors.append(f"ISO mismatch for '{sid}': {st.get('iso_code')} != {cfg.iso_code}")
        if int(st.get("osm_relation_id") or 0) != cfg.osm_relation_id:
            errors.append(
                f"Relation ID mismatch for '{sid}': {st.get('osm_relation_id')} != {cfg.osm_relation_id}"
            )
        outers = st.get("outer_rings") or []
        inners = st.get("inner_rings") or []
        if not outers:
            errors.append(f"State '{sid}' has zero outer rings")
            continue
        for idx, r in enumerate(outers):
            if len(r) < 4 or r[0] != r[-1]:
                errors.append(f"State '{sid}' outer ring {idx} is open or degenerate (len={len(r)})")
            for pt in r:
                if not (-90.0 <= pt[0] <= 90.0 and -180.0 <= pt[1] <= 180.0):
                    errors.append(f"State '{sid}' has out-of-range coordinate {pt}")
                    break
        for idx, r in enumerate(inners):
            if len(r) < 4 or r[0] != r[-1]:
                errors.append(f"State '{sid}' inner ring {idx} is open or degenerate (len={len(r)})")
        b = st.get("bbox") or {}
        if not (
            b.get("min_lat", 99) < b.get("max_lat", -99)
            and b.get("min_lng", 999) < b.get("max_lng", -999)
        ):
            errors.append(f"State '{sid}' has invalid bbox {b}")
        total_outer_rings += len(outers)
        total_inner_rings += len(inners)

    uts = data.get("union_territories") or {}
    if uts:
        if len(uts) != len(REQUIRED_UT_IDS):
            errors.append(f"Expected {len(REQUIRED_UT_IDS)} union territories, found {len(uts)}")
        for uid in REQUIRED_UT_IDS:
            ucfg = UNION_TERRITORIES_CONFIG[uid]
            ut = uts.get(uid)
            if not ut:
                errors.append(f"Missing polygon entry for UT '{uid}'")
                continue
            if ut.get("iso_code") != ucfg.iso_code:
                errors.append(f"ISO mismatch for UT '{uid}': {ut.get('iso_code')} != {ucfg.iso_code}")
            if int(ut.get("osm_relation_id") or 0) != ucfg.osm_relation_id:
                errors.append(f"Relation ID mismatch for UT '{uid}'")
            u_outers = ut.get("outer_rings") or []
            if not u_outers:
                errors.append(f"UT '{uid}' has zero outer rings")
            for idx, r in enumerate(u_outers):
                if len(r) < 4 or r[0] != r[-1]:
                    errors.append(f"UT '{uid}' outer ring {idx} is open or degenerate")

    return {
        "valid": len(errors) == 0,
        "state_count": len(states),
        "ut_count": len(uts),
        "total_outer_rings": total_outer_rings,
        "total_inner_rings": total_inner_rings,
        "errors": errors,
    }


def load_state_boundaries(path: str = BOUNDARIES_FILE) -> Dict:
    global _BOUNDARY_CACHE
    if _BOUNDARY_CACHE is not None and path == BOUNDARIES_FILE:
        return _BOUNDARY_CACHE
    if not os.path.isfile(path):
        data = extract_all_state_boundaries(out_path=path)
    else:
        with gzip.open(path, "rt", encoding="utf-8") as gz:
            data = json.load(gz)
    val = validate_state_polygons_data(data)
    if not val["valid"]:
        raise ValueError(f"Invalid state polygon dataset ({path}): {val['errors'][:5]}")
    if path == BOUNDARIES_FILE:
        _BOUNDARY_CACHE = data
    return data


def get_state_boundary_filter(
    state_id: str,
    boundary_overlap_m: Optional[float] = None,
    boundaries_path: str = BOUNDARIES_FILE,
) -> PolygonBoundaryFilter:
    cfg = STATES_CONFIG[state_id]
    data = load_state_boundaries(boundaries_path)
    st = data["states"][state_id]
    overlap = cfg.boundary_overlap_m if boundary_overlap_m is None else float(boundary_overlap_m)
    return PolygonBoundaryFilter(
        state_id=state_id,
        outer_rings=[[(p[0], p[1]) for p in r] for r in st["outer_rings"]],
        inner_rings=[[(p[0], p[1]) for p in r] for r in st.get("inner_rings", [])],
        boundary_overlap_m=overlap,
    )


def find_states_containing_point(
    lat: float,
    lng: float,
    boundaries_path: str = BOUNDARIES_FILE,
    use_buffer: bool = False,
) -> List[str]:
    """Identify which of the 28 states strictly contain (or border) a coordinate."""
    data = load_state_boundaries(boundaries_path)
    hits: List[str] = []
    for sid, st in data.get("states", {}).items():
        b = st["bbox"]
        pad = 0.015 if use_buffer else 0.0
        if not (b["min_lat"] - pad <= lat <= b["max_lat"] + pad and b["min_lng"] - pad <= lng <= b["max_lng"] + pad):
            continue
        outers = st["outer_rings"]
        inners = st.get("inner_rings", [])
        if _point_in_rings(lat, lng, outers, inners):
            hits.append(sid)
    return hits


def find_union_territories_containing_point(
    lat: float,
    lng: float,
    boundaries_path: str = BOUNDARIES_FILE,
    use_buffer: bool = False,
) -> List[str]:
    """Identify which of the 8 Indian Union Territories contain a coordinate."""
    data = load_state_boundaries(boundaries_path)
    hits: List[str] = []
    for uid, ut in data.get("union_territories", {}).items():
        b = ut.get("bbox") or {}
        if not b:
            continue
        pad = 0.015 if use_buffer else 0.0
        if not (b["min_lat"] - pad <= lat <= b["max_lat"] + pad and b["min_lng"] - pad <= lng <= b["max_lng"] + pad):
            continue
        if _point_in_rings(lat, lng, ut.get("outer_rings", []), ut.get("inner_rings", [])):
            hits.append(uid)
    return hits


def find_admin_region_containing_point(
    lat: float,
    lng: float,
    boundaries_path: str = BOUNDARIES_FILE,
    use_buffer: bool = False,
) -> Dict[str, List[str]]:
    """Return states, union_territories, and adjacent host states for any Indian coordinate."""
    st_hits = find_states_containing_point(lat, lng, boundaries_path=boundaries_path, use_buffer=use_buffer)
    ut_hits = find_union_territories_containing_point(lat, lng, boundaries_path=boundaries_path, use_buffer=use_buffer)
    adj_host_states: List[str] = []
    for uid in ut_hits:
        ucfg = UNION_TERRITORIES_CONFIG.get(uid)
        if ucfg:
            for s in ucfg.adjacent_states:
                if s not in adj_host_states:
                    adj_host_states.append(s)
    return {
        "states": st_hits,
        "union_territories": ut_hits,
        "adjacent_host_states": adj_host_states,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Extract and verify 28 Indian state polygons from OSM PBF")
    parser.add_argument("--force", action="store_true", help="Re-extract even if cached gzip exists")
    args = parser.parse_args()

    res = extract_all_state_boundaries(force=args.force)
    size_mb = os.path.getsize(BOUNDARIES_FILE) / (1024 * 1024)
    print(f"Extracted {res['state_count']} state polygons in {res['extracted_seconds']}s -> {BOUNDARIES_FILE} ({size_mb:.2f} MB)")
    for sid in ("tamil_nadu", "kerala", "karnataka", "andhra_pradesh", "telangana", "gujarat", "madhya_pradesh"):
        s = res["states"][sid]
        print(f"  {sid:16s} bbox={s['bbox']} inners={len(s['inner_rings'])}/{s['raw_inner_count']} absorbed={s['absorbed_ut_enclaves']}")

    probes = [
        ("Chennai", 13.0827, 80.2707),
        ("Pondicherry", 11.9416, 79.8083),
        ("Karaikal", 10.9254, 79.8380),
        ("Coimbatore", 11.0168, 76.9558),
        ("Kochi", 9.9312, 76.2673),
        ("Mahe", 11.7011, 75.5348),
        ("Palakkad", 10.7867, 76.6548),
        ("Bengaluru", 12.9716, 77.5946),
        ("Hyderabad", 17.3850, 78.4867),
        ("Mumbai", 19.0760, 72.8777),
        ("Panaji", 15.4909, 73.8278),
        ("Ocean", 0.0, 0.0),
    ]
    for label, la, ln in probes:
        print(f"  Probe {label:12s}: {find_states_containing_point(la, ln)}")

    t1 = time.time()
    f_tn = get_state_boundary_filter("tamil_nadu")
    f_kl = get_state_boundary_filter("kerala")
    print(f"Built TN & KL PolygonBoundaryFilters in {time.time() - t1:.2f}s | TN(Kochi)={f_tn.contains_point(9.9312, 76.2673)} | KL(Chennai)={f_kl.contains_point(13.0827, 80.2707)}")

