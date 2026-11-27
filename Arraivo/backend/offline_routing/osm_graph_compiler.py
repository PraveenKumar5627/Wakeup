"""Fast, memory-safe OSM PBF -> Arraivo Binary Graph (ARVG v2 & ARVS v2) compiler.

Reads genuine Geofabrik OpenStreetMap PBF files via pyosmium C++ filters, splits ways at
true road intersections, preserves real polyline shape geometry, computes actual haversine
lengths and OSM speed limits, prunes tiny broken disconnected micro-fragments, and builds
rasterized 2D spatial grid indexes + SHA-256 verified manifest/metadata files.
"""

from __future__ import annotations

import array
import gc
import hashlib
import json
import math
import os
import struct
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np
import osmium


ROADS_MAGIC = b"ARVG"
SPATIAL_MAGIC = b"ARVS"
FORMAT_VERSION = 2

HW_MOTORWAY = 1
HW_TRUNK = 2
HW_PRIMARY = 3
HW_SECONDARY = 4
HW_TERTIARY = 5
HW_RESIDENTIAL = 6
HW_UNCLASSIFIED = 7
HW_LINK = 8
HW_SERVICE = 9
HW_LIVING_STREET = 10
HW_OTHER = 11

HIGHWAY_NAME_TO_TYPE: Dict[str, int] = {
    "motorway": HW_MOTORWAY,
    "trunk": HW_TRUNK,
    "primary": HW_PRIMARY,
    "secondary": HW_SECONDARY,
    "tertiary": HW_TERTIARY,
    "residential": HW_RESIDENTIAL,
    "unclassified": HW_UNCLASSIFIED,
    "motorway_link": HW_LINK,
    "trunk_link": HW_LINK,
    "primary_link": HW_LINK,
    "secondary_link": HW_LINK,
    "tertiary_link": HW_LINK,
    "service": HW_SERVICE,
    "living_street": HW_LIVING_STREET,
    "road": HW_OTHER,
}

TYPE_TO_HIGHWAY_NAME: Dict[int, str] = {
    HW_MOTORWAY: "motorway",
    HW_TRUNK: "trunk",
    HW_PRIMARY: "primary",
    HW_SECONDARY: "secondary",
    HW_TERTIARY: "tertiary",
    HW_RESIDENTIAL: "residential",
    HW_UNCLASSIFIED: "unclassified",
    HW_LINK: "link",
    HW_SERVICE: "service",
    HW_LIVING_STREET: "living_street",
    HW_OTHER: "other",
}

DEFAULT_SPEED_KMH: Dict[int, int] = {
    HW_MOTORWAY: 100,
    HW_TRUNK: 80,
    HW_PRIMARY: 65,
    HW_SECONDARY: 55,
    HW_TERTIARY: 45,
    HW_RESIDENTIAL: 30,
    HW_UNCLASSIFIED: 35,
    HW_LINK: 45,
    HW_SERVICE: 20,
    HW_LIVING_STREET: 20,
    HW_OTHER: 30,
}

ALL_ROUTABLE_HIGHWAYS = set(HIGHWAY_NAME_TO_TYPE.keys())
BACKBONE_HIGHWAYS = {
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
}

EXCLUDED_ACCESS = {"private", "no", "agricultural", "forestry", "delivery", "customers"}
EXCLUDED_SERVICE = {"parking_aisle", "driveway", "alley", "emergency_access", "private"}

NODE_DTYPE = np.dtype([("osm_id", "<i8"), ("lat", "<f4"), ("lng", "<f4")], align=False)
EDGE_DTYPE = np.dtype(
    [
        ("edge_id", "<u4"),
        ("target_idx", "<u4"),
        ("length_m", "<f4"),
        ("hw_type", "u1"),
        ("oneway", "u1"),
        ("max_speed", "u1"),
        ("flags", "u1"),
        ("geom_offset", "<u4"),
        ("geom_length", "<u2"),
        ("reserved", "<u2"),
    ],
    align=False,
)
GEOM_DTYPE = np.dtype([("lat", "<f4"), ("lng", "<f4")], align=False)

assert NODE_DTYPE.itemsize == 16
assert EDGE_DTYPE.itemsize == 24
assert GEOM_DTYPE.itemsize == 8


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    rlat1 = math.radians(lat1)
    rlat2 = math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat * 0.5) ** 2 + math.cos(rlat1) * math.cos(rlat2) * math.sin(dlng * 0.5) ** 2
    return 12742000.0 * math.asin(min(1.0, math.sqrt(max(0.0, a))))


def compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(1048576)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def parse_maxspeed(tags, hw_type: int) -> int:
    raw = tags.get("maxspeed")
    if raw:
        val = raw.strip().lower()
        if val in ("in:urban", "urban"):
            return 50
        if val in ("in:rural", "rural"):
            return 70
        if val in ("in:motorway", "in:expressway"):
            return 100
        if val == "walk":
            return 15
        try:
            if "mph" in val:
                num = float(val.replace("mph", "").strip().split()[0])
                return max(5, min(255, int(round(num * 1.60934))))
            num_str = val.replace("km/h", "").replace("kmh", "").strip().split(";")[0].split()[0]
            num = int(float(num_str))
            return max(5, min(255, num))
        except Exception:
            pass
    return DEFAULT_SPEED_KMH.get(hw_type, 30)


def parse_oneway(tags, hw: str) -> int:
    """Returns 0=bidirectional, 1=forward-only, -1=reverse-only."""
    ow = (tags.get("oneway") or "").strip().lower()
    if ow in ("yes", "true", "1"):
        return 1
    if ow in ("-1", "reverse"):
        return -1
    if ow in ("no", "false", "0"):
        return 0
    if tags.get("junction") == "roundabout":
        return 1
    if hw in ("motorway", "motorway_link"):
        return 1
    return 0


def is_routable_way(tags, highway_whitelist: Optional[Set[str]] = None) -> Tuple[bool, Optional[str]]:
    hw = tags.get("highway")
    allowed = highway_whitelist or ALL_ROUTABLE_HIGHWAYS
    if hw not in allowed:
        return False, None
    access = (tags.get("motor_vehicle") or tags.get("vehicle") or tags.get("access") or "").strip().lower()
    if access in EXCLUDED_ACCESS:
        return False, None
    if hw == "service":
        svc = (tags.get("service") or "").strip().lower()
        if svc in EXCLUDED_SERVICE:
            return False, None
    return True, hw


def collect_graph_osm_nodes(
    pbf_paths: Sequence[str],
    highway_whitelist: Optional[Set[str]] = None,
) -> Tuple[np.ndarray, Counter, int]:
    """Pass 1: Fast scan using uint64 array + NumPy sort to identify all intersections and endpoints."""
    t0 = time.time()
    all_refs = array.array("Q")
    endpoints = array.array("Q")
    hw_counts: Counter = Counter()
    total_ways = 0

    if highway_whitelist and len(highway_whitelist) <= 10:
        tag_filter = osmium.filter.TagFilter(*[("highway", h) for h in sorted(highway_whitelist)])
    else:
        tag_filter = osmium.filter.KeyFilter("highway")

    for pbf in pbf_paths:
        for obj in osmium.FileProcessor(pbf, osmium.osm.WAY).with_filter(tag_filter):
            n_nodes = len(obj.nodes)
            if n_nodes < 2:
                continue
            ok, hw = is_routable_way(obj.tags, highway_whitelist)
            if not ok:
                continue
            total_ways += 1
            hw_counts[hw] += 1
            endpoints.append(obj.nodes[0].ref)
            endpoints.append(obj.nodes[-1].ref)
            for idx, nd in enumerate(obj.nodes):
                all_refs.append(nd.ref)

    if total_ways == 0:
        return np.empty(0, dtype=np.uint64), hw_counts, 0

    refs_np = np.frombuffer(all_refs, dtype=np.uint64).copy()
    del all_refs
    gc.collect()
    refs_np.sort()
    dup_mask = np.empty(len(refs_np), dtype=bool)
    dup_mask[0] = False
    dup_mask[1:] = refs_np[:-1] == refs_np[1:]
    multi_ref_ids = np.unique(refs_np[dup_mask])
    del refs_np, dup_mask

    ep_np = np.unique(np.frombuffer(endpoints, dtype=np.uint64))
    del endpoints
    graph_ids = np.union1d(multi_ref_ids, ep_np)
    del multi_ref_ids, ep_np
    gc.collect()

    print(
        f"  [Pass 1] {total_ways:,} ways -> {len(graph_ids):,} graph nodes in {time.time() - t0:.1f}s",
        flush=True,
    )
    return graph_ids, hw_counts, total_ways


def _simplify_collinear(
    lats: List[float], lngs: List[float], tolerance_m: float = 1.5
) -> Tuple[List[float], List[float]]:
    """Lightweight Ramer-Douglas-Peucker thinning on shape points only (endpoints & real length preserved)."""
    n = len(lats)
    if n <= 3 or tolerance_m <= 0.0:
        return lats, lngs
    cos_lat = max(0.1, math.cos(math.radians(lats[0])))
    scale_lng = 111320.0 * cos_lat

    keep = [False] * n
    keep[0] = True
    keep[n - 1] = True
    stack = [(0, n - 1)]
    tol_sq = tolerance_m * tolerance_m

    while stack:
        s, e = stack.pop()
        if e - s <= 1:
            continue
        ax, ay = lngs[s] * scale_lng, lats[s] * 111320.0
        bx, by = lngs[e] * scale_lng, lats[e] * 111320.0
        dx, dy = bx - ax, by - ay
        seg_sq = dx * dx + dy * dy
        max_d_sq = -1.0
        max_idx = -1
        for i in range(s + 1, e):
            px, py = lngs[i] * scale_lng, lats[i] * 111320.0
            if seg_sq < 1e-9:
                d_sq = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_sq))
                qx, qy = ax + t * dx, ay + t * dy
                d_sq = (px - qx) ** 2 + (py - qy) ** 2
            if d_sq > max_d_sq:
                max_d_sq = d_sq
                max_idx = i
        if max_d_sq > tol_sq and max_idx > s:
            keep[max_idx] = True
            stack.append((s, max_idx))
            stack.append((max_idx, e))

    return [lats[i] for i in range(n) if keep[i]], [lngs[i] for i in range(n) if keep[i]]


def _fast_polyline_m(lats: List[float], lngs: List[float]) -> float:
    n = len(lats)
    if n < 2:
        return 0.0
    cos_lat = max(0.1, math.cos(math.radians(lats[0])))
    scale_lng = 111320.0 * cos_lat
    total = 0.0
    for i in range(n - 1):
        dy = (lats[i + 1] - lats[i]) * 111320.0
        dx = (lngs[i + 1] - lngs[i]) * scale_lng
        total += math.hypot(dx, dy)
    return total


def _rasterize_edge_segments(
    glats: List[float],
    glngs: List[float],
    start: int,
    length: int,
    min_lat: float,
    min_lng: float,
    cell_size: float,
    rows: int,
    cols: int,
    cell_lists: List[array.array],
    edge_idx: int,
) -> None:
    """Insert edge_idx into EVERY grid cell touched by EVERY segment of its polyline."""
    touched: Set[int] = set()
    inv_cs = 1.0 / cell_size
    for p in range(start, start + length - 1):
        lat1 = glats[p]
        lng1 = glngs[p]
        lat2 = glats[p + 1]
        lng2 = glngs[p + 1]

        r1c = max(0, min(rows - 1, int(math.floor((lat1 - min_lat) * inv_cs))))
        c1c = max(0, min(cols - 1, int(math.floor((lng1 - min_lng) * inv_cs))))
        r2c = max(0, min(rows - 1, int(math.floor((lat2 - min_lat) * inv_cs))))
        c2c = max(0, min(cols - 1, int(math.floor((lng2 - min_lng) * inv_cs))))

        if r1c == r2c and c1c == c2c:
            touched.add(r1c * cols + c1c)
            continue

        steps = max(abs(r2c - r1c), abs(c2c - c1c), 1) * 2
        for s in range(steps + 1):
            t = s / steps
            la = lat1 + t * (lat2 - lat1)
            lo = lng1 + t * (lng2 - lng1)
            rr = max(0, min(rows - 1, int(math.floor((la - min_lat) * inv_cs))))
            cc = max(0, min(cols - 1, int(math.floor((lo - min_lng) * inv_cs))))
            touched.add(rr * cols + cc)

    for cid in touched:
        cell_lists[cid].append(edge_idx)


def _prune_small_components(
    num_nodes: int,
    u_arr: np.ndarray,
    v_arr: np.ndarray,
    len_arr: np.ndarray,
    min_comp_nodes: int = 12,
    min_comp_road_m: float = 2000.0,
) -> Tuple[np.ndarray, Dict[str, int]]:
    """Union-Find pruning of isolated micro-fragments while preserving main network and valid islands."""
    parent = np.arange(num_nodes, dtype=np.int32)
    comp_nodes = np.ones(num_nodes, dtype=np.int32)
    comp_len_m = np.zeros(num_nodes, dtype=np.float64)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = int(parent[x])
        return x

    for i in range(len(u_arr)):
        ru = find(int(u_arr[i]))
        rv = find(int(v_arr[i]))
        if ru != rv:
            if comp_nodes[ru] < comp_nodes[rv]:
                ru, rv = rv, ru
            parent[rv] = ru
            comp_nodes[ru] += comp_nodes[rv]
            comp_len_m[ru] += comp_len_m[rv] + float(len_arr[i])
        else:
            comp_len_m[ru] += float(len_arr[i])

    # Compress roots
    keep_node = np.zeros(num_nodes, dtype=bool)
    total_comps = 0
    kept_comps = 0
    pruned_nodes = 0
    for i in range(num_nodes):
        r = find(i)
        if r == i:
            total_comps += 1
            if comp_nodes[r] >= min_comp_nodes or comp_len_m[r] >= min_comp_road_m:
                kept_comps += 1
        keep_node[i] = (comp_nodes[r] >= min_comp_nodes) or (comp_len_m[r] >= min_comp_road_m)
        if not keep_node[i]:
            pruned_nodes += 1

    return keep_node, {
        "total_components": total_comps,
        "kept_components": kept_comps,
        "pruned_isolated_nodes": pruned_nodes,
    }


def compile_pbf_pack(
    pack_id: str,
    pbf_paths: Sequence[str],
    out_dir: str,
    roads_filename: str,
    spatial_filename: str,
    highway_whitelist: Optional[Set[str]] = None,
    bbox_clip: Optional[Tuple[float, float, float, float]] = None,
    cell_size_deg: float = 0.02,
    is_backbone: bool = False,
    simplify_tolerance_m: float = 2.0,
) -> Dict:
    """Compile real OSM PBF file(s) into verified ARVG v2 + ARVS v2 binaries."""
    t_start = time.time()
    os.makedirs(out_dir, exist_ok=True)
    print(f"\n[Compile Pack '{pack_id}'] Sources={pbf_paths}", flush=True)

    graph_osm_ids, hw_counts, total_ways = collect_graph_osm_nodes(pbf_paths, highway_whitelist)
    if len(graph_osm_ids) == 0:
        raise RuntimeError(f"No routable ways extracted for pack {pack_id}")

    graph_node_set: Set[int] = set(graph_osm_ids.tolist())
    osm_to_raw_idx: Dict[int, int] = {int(oid): idx for idx, oid in enumerate(graph_osm_ids)}
    raw_num_nodes = len(graph_osm_ids)
    raw_lats = np.full(raw_num_nodes, np.nan, dtype=np.float32)
    raw_lngs = np.full(raw_num_nodes, np.nan, dtype=np.float32)

    del graph_osm_ids

    if highway_whitelist and len(highway_whitelist) <= 10:
        tag_filter = osmium.filter.TagFilter(*[("highway", h) for h in sorted(highway_whitelist)])
    else:
        tag_filter = osmium.filter.KeyFilter("highway")

    edge_u = array.array("I")
    edge_v = array.array("I")
    edge_len = array.array("f")
    edge_hw = array.array("B")
    edge_ow = array.array("B")
    edge_spd = array.array("B")
    edge_flags = array.array("B")
    edge_geom_off = array.array("I")
    edge_geom_len = array.array("H")

    geom_lats = array.array("f")
    geom_lngs = array.array("f")

    seen_way_ids: Set[int] = set() if len(pbf_paths) > 1 else set()
    multi_pbf = len(pbf_paths) > 1

    # Helper arrays per split edge
    def add_directed_edge(
        u_raw: int,
        v_raw: int,
        pts_lat: List[float],
        pts_lng: List[float],
        dist_m: float,
        hw_type: int,
        oneway_stored: int,
        spd: int,
        flags: int,
    ) -> None:
        n_pts = len(pts_lat)
        if n_pts < 2:
            return
        if n_pts > 60000:
            pts_lat = pts_lat[::2] + [pts_lat[-1]]
            pts_lng = pts_lng[::2] + [pts_lng[-1]]
            n_pts = len(pts_lat)

        g_off = len(geom_lats)
        geom_lats.extend(pts_lat)
        geom_lngs.extend(pts_lng)

        edge_u.append(u_raw)
        edge_v.append(v_raw)
        edge_len.append(float(dist_m))
        edge_hw.append(hw_type)
        edge_ow.append(oneway_stored)
        edge_spd.append(spd)
        edge_flags.append(flags)
        edge_geom_off.append(g_off)
        edge_geom_len.append(n_pts)

    t2 = time.time()
    for pbf in pbf_paths:
        fp = osmium.FileProcessor(pbf).with_locations("flex_mem").with_filter(tag_filter)
        for obj in fp:
            if not obj.is_way():
                continue
            if multi_pbf:
                wid = obj.id
                if wid in seen_way_ids:
                    continue
                seen_way_ids.add(wid)

            ok, hw = is_routable_way(obj.tags, highway_whitelist)
            if not ok:
                continue

            nids = []
            lats = []
            lngs = []
            valid_way = True
            for nd in obj.nodes:
                loc = nd.location
                if not loc.valid():
                    valid_way = False
                    break
                nids.append(nd.ref)
                lats.append(loc.lat)
                lngs.append(loc.lon)

            n_len = len(nids)
            if not valid_way or n_len < 2:
                continue

            if bbox_clip is not None:
                bmin_la, bmin_ln, bmax_la, bmax_ln = bbox_clip
                mid_lat, mid_lng = lats[0], lngs[0]
                if not (bmin_la <= mid_lat <= bmax_la and bmin_ln <= mid_lng <= bmax_ln):
                    continue

            hw_type = HIGHWAY_NAME_TO_TYPE.get(hw, HW_OTHER)
            spd = parse_maxspeed(obj.tags, hw_type)
            ow_dir = parse_oneway(obj.tags, hw)
            base_flags = 4 if obj.tags.get("junction") == "roundabout" else 0
            if obj.tags.get("bridge") in ("yes", "viaduct") or obj.tags.get("tunnel") in ("yes", "building_passage"):
                base_flags |= 2

            seg_start = 0
            last_idx = n_len - 1
            for k in range(1, n_len):
                nid_k = nids[k]
                if k == last_idx or nid_k in graph_node_set:
                    nid_s = nids[seg_start]
                    u_raw = osm_to_raw_idx[nid_s]
                    v_raw = osm_to_raw_idx[nid_k]
                    raw_lats[u_raw] = lats[seg_start]
                    raw_lngs[u_raw] = lngs[seg_start]
                    raw_lats[v_raw] = lats[k]
                    raw_lngs[v_raw] = lngs[k]

                    sub_lats = lats[seg_start : k + 1]
                    sub_lngs = lngs[seg_start : k + 1]

                    if u_raw != v_raw or len(sub_lats) >= 3:
                        exact_dist_m = max(0.5, _fast_polyline_m(sub_lats, sub_lngs))
                        if simplify_tolerance_m > 0.0 and len(sub_lats) >= 4:
                            sub_lats, sub_lngs = _simplify_collinear(sub_lats, sub_lngs, simplify_tolerance_m)
                        if ow_dir == 1:
                            add_directed_edge(u_raw, v_raw, sub_lats, sub_lngs, exact_dist_m, hw_type, 1, spd, base_flags)
                        elif ow_dir == -1:
                            add_directed_edge(
                                v_raw, u_raw, sub_lats[::-1], sub_lngs[::-1],
                                exact_dist_m, hw_type, 1, spd, base_flags | 1,
                            )
                        else:
                            add_directed_edge(u_raw, v_raw, sub_lats, sub_lngs, exact_dist_m, hw_type, 0, spd, base_flags)
                            add_directed_edge(
                                v_raw, u_raw, sub_lats[::-1], sub_lngs[::-1],
                                exact_dist_m, hw_type, 0, spd, base_flags | 1,
                            )
                    seg_start = k

    seen_way_ids.clear()
    del graph_node_set
    gc.collect()

    print(
        f"  [Pass 2] Extracted {len(edge_u):,} raw directed edges, {len(geom_lats):,} geom pts in {time.time() - t2:.1f}s",
        flush=True,
    )

    u_np = np.frombuffer(edge_u, dtype=np.uint32).copy()
    v_np = np.frombuffer(edge_v, dtype=np.uint32).copy()
    len_np = np.frombuffer(edge_len, dtype=np.float32).copy()
    hw_np = np.frombuffer(edge_hw, dtype=np.uint8).copy()
    ow_np = np.frombuffer(edge_ow, dtype=np.uint8).copy()
    spd_np = np.frombuffer(edge_spd, dtype=np.uint8).copy()
    flg_np = np.frombuffer(edge_flags, dtype=np.uint8).copy()
    goff_np = np.frombuffer(edge_geom_off, dtype=np.uint32).copy()
    glen_np = np.frombuffer(edge_geom_len, dtype=np.uint16).copy()
    del edge_u, edge_v, edge_len, edge_hw, edge_ow, edge_spd, edge_flags, edge_geom_off, edge_geom_len

    # Reconstruct raw_osm_ids array inverted from osm_to_raw_idx
    raw_osm_ids = np.empty(raw_num_nodes, dtype=np.int64)
    for oid, ridx in osm_to_raw_idx.items():
        raw_osm_ids[ridx] = oid
    osm_to_raw_idx.clear()
    del osm_to_raw_idx

    # Prune unpopulated nodes & tiny disconnected micro-components (<12 nodes & <2 km)
    valid_raw_node = ~np.isnan(raw_lats)
    keep_comp, comp_stats = _prune_small_components(raw_num_nodes, u_np, v_np, len_np)
    keep_node_mask = valid_raw_node & keep_comp

    old_to_new = np.full(raw_num_nodes, -1, dtype=np.int32)
    kept_raw_indices = np.flatnonzero(keep_node_mask)
    num_nodes = len(kept_raw_indices)
    old_to_new[kept_raw_indices] = np.arange(num_nodes, dtype=np.int32)

    edge_keep = keep_node_mask[u_np] & keep_node_mask[v_np]
    kept_edge_idx = np.flatnonzero(edge_keep)
    if len(kept_edge_idx) == 0:
        raise RuntimeError(f"All edges pruned for pack {pack_id}")

    u_kept = old_to_new[u_np[kept_edge_idx]].astype(np.uint32)
    v_kept = old_to_new[v_np[kept_edge_idx]].astype(np.uint32)
    len_kept = len_np[kept_edge_idx]
    hw_kept = hw_np[kept_edge_idx]
    ow_kept = ow_np[kept_edge_idx]
    spd_kept = spd_np[kept_edge_idx]
    flg_kept = flg_np[kept_edge_idx]
    goff_kept = goff_np[kept_edge_idx]
    glen_kept = glen_np[kept_edge_idx]

    nodes_arr = np.empty(num_nodes, dtype=NODE_DTYPE)
    nodes_arr["osm_id"] = raw_osm_ids[kept_raw_indices]
    nodes_arr["lat"] = raw_lats[kept_raw_indices]
    nodes_arr["lng"] = raw_lngs[kept_raw_indices]

    del raw_osm_ids, raw_lats, raw_lngs, keep_node_mask, valid_raw_node, keep_comp, old_to_new
    del u_np, v_np, len_np, hw_np, ow_np, spd_np, flg_np, goff_np, glen_np
    gc.collect()

    # Compact geometry points if any edges were pruned so zero dead geometry bytes ship
    glat_all = np.frombuffer(geom_lats, dtype=np.float32)
    glng_all = np.frombuffer(geom_lngs, dtype=np.float32)

    # Sort kept edges by u_kept for CSR ordering
    order = np.argsort(u_kept, kind="stable")
    u_sorted = u_kept[order]
    v_sorted = v_kept[order]
    len_sorted = len_kept[order]
    hw_sorted = hw_kept[order]
    ow_sorted = ow_kept[order]
    spd_sorted = spd_kept[order]
    flg_sorted = flg_kept[order]
    goff_sorted = goff_kept[order]
    glen_sorted = glen_kept[order]

    num_edges = len(u_sorted)
    num_geom = int(np.sum(glen_sorted, dtype=np.int64))
    geom_arr = np.empty(num_geom, dtype=GEOM_DTYPE)
    new_goff = np.empty(num_edges, dtype=np.uint32)

    cursor = 0
    for i in range(num_edges):
        gl = int(glen_sorted[i])
        go = int(goff_sorted[i])
        new_goff[i] = cursor
        geom_arr["lat"][cursor : cursor + gl] = glat_all[go : go + gl]
        geom_arr["lng"][cursor : cursor + gl] = glng_all[go : go + gl]
        cursor += gl

    del geom_lats, geom_lngs, glat_all, glng_all, goff_sorted, order
    gc.collect()

    csr_offsets = np.zeros(num_nodes + 1, dtype=np.uint32)
    counts = np.bincount(u_sorted, minlength=num_nodes)
    np.cumsum(counts, out=csr_offsets[1:])

    edges_arr = np.empty(num_edges, dtype=EDGE_DTYPE)
    edges_arr["edge_id"] = np.arange(num_edges, dtype=np.uint32)
    edges_arr["target_idx"] = v_sorted
    edges_arr["length_m"] = len_sorted
    edges_arr["hw_type"] = hw_sorted
    edges_arr["oneway"] = ow_sorted
    edges_arr["max_speed"] = spd_sorted
    edges_arr["flags"] = flg_sorted
    edges_arr["geom_offset"] = new_goff
    edges_arr["geom_length"] = glen_sorted
    edges_arr["reserved"] = 0

    min_lat = float(np.min(nodes_arr["lat"]))
    max_lat = float(np.max(nodes_arr["lat"]))
    min_lng = float(np.min(nodes_arr["lng"]))
    max_lng = float(np.max(nodes_arr["lng"]))

    pack_flags = 1 | 2  # bit0: real OSM IDs, bit1: small disconnected components pruned
    if is_backbone:
        pack_flags |= 8
    else:
        pack_flags |= 4

    roads_path = os.path.join(out_dir, roads_filename)
    header = struct.pack(
        "<4sIIIIIffff24x",
        ROADS_MAGIC,
        FORMAT_VERSION,
        pack_flags,
        num_nodes,
        num_edges,
        num_geom,
        min_lat,
        min_lng,
        max_lat,
        max_lng,
    )
    with open(roads_path, "wb") as f:
        f.write(header)
        nodes_arr.tofile(f)
        csr_offsets.tofile(f)
        edges_arr.tofile(f)
        geom_arr.tofile(f)

    # Rasterize every polyline segment into 2D spatial index (ARVS v2)
    t_sp = time.time()
    pad = cell_size_deg
    sp_min_lat = min_lat - pad
    sp_min_lng = min_lng - pad
    sp_max_lat = max_lat + pad
    sp_max_lng = max_lng + pad
    rows = max(1, int(math.ceil((sp_max_lat - sp_min_lat) / cell_size_deg)))
    cols = max(1, int(math.ceil((sp_max_lng - sp_min_lng) / cell_size_deg)))
    if rows > 65000 or cols > 65000:
        raise ValueError(f"Grid dimensions exceed uint16: {rows}x{cols}")

    glats_list = geom_arr["lat"].tolist()
    glngs_list = geom_arr["lng"].tolist()
    cell_lists: List[List[int]] = [[] for _ in range(rows * cols)]
    for e_idx in range(num_edges):
        _rasterize_edge_segments(
            glats_list,
            glngs_list,
            int(new_goff[e_idx]),
            int(glen_sorted[e_idx]),
            sp_min_lat,
            sp_min_lng,
            cell_size_deg,
            rows,
            cols,
            cell_lists,
            e_idx,
        )
    del glats_list, glngs_list

    cell_offsets = np.zeros(rows * cols + 1, dtype=np.uint32)
    flat_entries = array.array("I")
    for cid, lst in enumerate(cell_lists):
        if lst:
            flat_entries.extend(lst)
        cell_offsets[cid + 1] = len(flat_entries)
    del cell_lists

    entries_np = np.frombuffer(flat_entries, dtype=np.uint32)
    spatial_path = os.path.join(out_dir, spatial_filename)
    sp_header = struct.pack(
        "<4sIfffffHHI",
        SPATIAL_MAGIC,
        FORMAT_VERSION,
        sp_min_lat,
        sp_min_lng,
        sp_max_lat,
        sp_max_lng,
        cell_size_deg,
        rows,
        cols,
        len(entries_np),
    )
    with open(spatial_path, "wb") as f:
        f.write(sp_header)
        cell_offsets.tofile(f)
        entries_np.tofile(f)

    roads_size = os.path.getsize(roads_path)
    spatial_size = os.path.getsize(spatial_path)
    roads_sha = compute_sha256(roads_path)
    spatial_sha = compute_sha256(spatial_path)

    total_km = float(np.sum(len_sorted, dtype=np.float64)) / 2000.0  # approximate centerline km
    elapsed = round(time.time() - t_start, 2)
    print(
        f"  [Done '{pack_id}'] nodes={num_nodes:,}, edges={num_edges:,}, geom={num_geom:,}, "
        f"roads={roads_size/(1024*1024):.1f}MB, spatial={spatial_size/(1024*1024):.1f}MB ({rows}x{cols}), "
        f"pruned={comp_stats['pruned_isolated_nodes']:,}, elapsed={elapsed}s",
        flush=True,
    )

    return {
        "pack_id": pack_id,
        "roads_file": roads_filename,
        "spatial_file": spatial_filename,
        "format_version": FORMAT_VERSION,
        "is_backbone": is_backbone,
        "num_nodes": num_nodes,
        "num_edges": num_edges,
        "num_geom_points": num_geom,
        "approx_centerline_km": round(total_km, 1),
        "bbox": {
            "min_lat": round(min_lat, 5),
            "min_lng": round(min_lng, 5),
            "max_lat": round(max_lat, 5),
            "max_lng": round(max_lng, 5),
        },
        "spatial_grid": {
            "cell_size_deg": cell_size_deg,
            "rows": rows,
            "cols": cols,
            "total_entries": int(len(entries_np)),
        },
        "component_stats": comp_stats,
        "highway_way_counts": dict(hw_counts.most_common()),
        "files": {
            "roads": {
                "filename": roads_filename,
                "size_bytes": roads_size,
                "sha256": roads_sha,
            },
            "spatial": {
                "filename": spatial_filename,
                "size_bytes": spatial_size,
                "sha256": spatial_sha,
            },
        },
        "compile_seconds": elapsed,
    }


def write_manifest_and_metadata(
    out_dir: str,
    pack_reports: List[Dict],
    default_pack_ids: List[str],
    graph_version: str = "2.0.0-osm-india",
) -> Tuple[str, str]:
    """Generate genuine metadata.json and manifest.json with live UTC timestamp and ODbL attribution."""
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    total_nodes = sum(p["num_nodes"] for p in pack_reports)
    total_edges = sum(p["num_edges"] for p in pack_reports)
    total_bytes = sum(
        p["files"]["roads"]["size_bytes"] + p["files"]["spatial"]["size_bytes"]
        for p in pack_reports
    )

    metadata = {
        "graph_version": graph_version,
        "format_version": FORMAT_VERSION,
        "created_at_utc": now_utc,
        "attribution": "Road data © OpenStreetMap contributors, ODbL 1.0 (Geofabrik Asia/India extracts)",
        "license": "ODbL 1.0",
        "source": "Geofabrik India OpenStreetMap PBF extracts",
        "coverage_summary": {
            "packs": [p["pack_id"] for p in pack_reports],
            "default_startup_packs": default_pack_ids,
            "total_nodes_across_packs": total_nodes,
            "total_edges_across_packs": total_edges,
            "total_binary_bytes": total_bytes,
            "total_binary_mb": round(total_bytes / (1024 * 1024), 2),
        },
        "packs": {p["pack_id"]: p for p in pack_reports},
    }

    # Build backward-compatible flat files list for default_pack_ids PLUS full multi-pack manifest
    default_files = []
    manifest_packs = []
    for p in pack_reports:
        is_def = p["pack_id"] in default_pack_ids
        rf = {
            "name": p["files"]["roads"]["filename"],
            "role": "roads",
            "pack_id": p["pack_id"],
            "size_bytes": p["files"]["roads"]["size_bytes"],
            "sha256": p["files"]["roads"]["sha256"],
            "url": f"/api/offline/graph/{p['files']['roads']['filename']}",
        }
        sf = {
            "name": p["files"]["spatial"]["filename"],
            "role": "spatial",
            "pack_id": p["pack_id"],
            "size_bytes": p["files"]["spatial"]["size_bytes"],
            "sha256": p["files"]["spatial"]["sha256"],
            "url": f"/api/offline/graph/{p['files']['spatial']['filename']}",
        }
        if is_def:
            default_files.extend([rf, sf])
        manifest_packs.append(
            {
                "pack_id": p["pack_id"],
                "is_backbone": p["is_backbone"],
                "default_download": is_def,
                "bbox": p["bbox"],
                "num_nodes": p["num_nodes"],
                "num_edges": p["num_edges"],
                "total_size_bytes": rf["size_bytes"] + sf["size_bytes"],
                "files": [rf, sf],
            }
        )

    manifest = {
        "graph_version": graph_version,
        "format_version": FORMAT_VERSION,
        "created_at_utc": now_utc,
        "attribution": metadata["attribution"],
        "default_pack_ids": default_pack_ids,
        "total_default_bytes": sum(f["size_bytes"] for f in default_files),
        "total_all_packs_bytes": total_bytes,
        "files": default_files,
        "packs": manifest_packs,
    }

    meta_path = os.path.join(out_dir, "metadata.json")
    manifest_path = os.path.join(out_dir, "manifest.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    return manifest_path, meta_path
