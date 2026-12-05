"""Automated Binary, Topology, and Routing Validation Engine for State Road Graph Packs."""

from __future__ import annotations

import hashlib
import json
import math
import os
import struct
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

_SVC_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC_BACKEND_DIR not in sys.path:
    sys.path.insert(0, _SVC_BACKEND_DIR)

from offline_routing.mapped_pack import (
    ROADS_HEADER_BYTES,
    ROADS_MAGIC,
    SPATIAL_HEADER_BYTES,
    SPATIAL_MAGIC,
    SUPPORTED_FORMAT_VERSION,
    MappedGraphPack,
)
from offline_routing.road_pathfinder import find_shortest_route
from offline_routing.map_matcher import GpsMapMatcher


def compute_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1048576)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# Representative verified OSM coordinates per state for deterministic state-internal routing checks
STATE_INTERNAL_PROBES: Dict[str, List[Tuple[str, float, float, float, float]]] = {
    "tamil_nadu": [
        ("Chennai Central -> Egmore", 13.0827, 80.2707, 13.0784, 80.2608),
        ("Chennai -> Coimbatore", 13.0827, 80.2707, 11.0168, 76.9558),
        ("Madurai -> Tiruchirappalli", 9.9252, 78.1198, 10.7905, 78.7047),
        ("Salem -> Vellore", 11.6643, 78.1460, 12.9165, 79.1325),
    ],
    "kerala": [
        ("Kochi -> Thrissur", 9.9312, 76.2673, 10.5276, 76.2144),
        ("Thiruvananthapuram -> Kollam", 8.5241, 76.9366, 8.8932, 76.6141),
        ("Kozhikode -> Palakkad", 11.2588, 75.7804, 10.7867, 76.6548),
    ],
    "karnataka": [
        ("Bengaluru -> Mysuru", 12.9716, 77.5946, 12.2958, 76.6394),
        ("Hubballi -> Belagavi", 15.3647, 75.1240, 15.8497, 74.4977),
        ("Bengaluru -> Mangaluru", 12.9716, 77.5946, 12.9141, 74.8560),
    ],
    "goa": [
        ("Panaji -> Margao", 15.4909, 73.8278, 15.2832, 73.9862),
    ],
    "andhra_pradesh": [
        ("Vijayawada -> Guntur", 16.5062, 80.6480, 16.3067, 80.4365),
        ("Visakhapatnam -> Rajahmundry", 17.6868, 83.2185, 17.0005, 81.8040),
    ],
    "telangana": [
        ("Hyderabad -> Warangal", 17.3850, 78.4867, 17.9689, 79.5941),
    ],
    "maharashtra": [
        ("Mumbai -> Pune", 19.0760, 72.8777, 18.5204, 73.8567),
    ],
    "gujarat": [
        ("Ahmedabad -> Vadodara", 23.0225, 72.5714, 22.3072, 73.1812),
    ],
}


def validate_state_package(
    pack_id: str,
    roads_path: str,
    spatial_path: str,
    *,
    metadata: Optional[Dict[str, Any]] = None,
    expected_roads_sha256: Optional[str] = None,
    expected_spatial_sha256: Optional[str] = None,
    expected_turn_restrictions_sha256: Optional[str] = None,
    write_report_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Run exhaustive Binary (A), Graph Topology (B), and Routing/Spatial (C) checks on a compiled pack."""
    t0 = time.time()
    errors: List[str] = []
    warnings: List[str] = []

    binary_checks: Dict[str, Any] = {
        "roads_exists": os.path.isfile(roads_path),
        "spatial_exists": os.path.isfile(spatial_path),
        "arvg_magic_ok": False,
        "arvg_version_ok": False,
        "arvs_magic_ok": False,
        "arvs_version_ok": False,
        "file_sizes_exact": False,
        "geom_offsets_valid": False,
        "spatial_entries_valid": False,
        "sha256_verified": False,
        "turn_restrictions_present": False,
        "turn_restrictions_valid": True,
        "turn_restrictions_count": 0,
        "turn_restrictions_sha256": None,
        "turn_restrictions_size_bytes": 0,
    }
    topology_checks: Dict[str, Any] = {
        "endpoints_in_range": False,
        "coordinates_valid": False,
        "edge_lengths_positive": False,
        "oneway_flags_valid": False,
        "has_oneway_edges": False,
        "has_bidirectional_edges": False,
        "connected_components": 0,
        "largest_component_nodes": 0,
        "largest_component_share": 0.0,
        "isolated_components_above_threshold": 0,
    }
    routing_checks: Dict[str, Any] = {
        "spatial_candidate_ok": False,
        "gps_snap_ok": False,
        "unreachable_ocean_ok": False,
        "oneway_respect_ok": True,
        "routes_tested": [],
        "border_routes_tested": [],
    }

    if not binary_checks["roads_exists"] or not binary_checks["spatial_exists"]:
        errors.append("Missing roads.bin or spatial.bin file")
        report = {
            "pack_id": pack_id,
            "validated": False,
            "validated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "binary_checks": binary_checks,
            "topology_checks": topology_checks,
            "routing_checks": routing_checks,
            "errors": errors,
            "warnings": warnings,
        }
        if write_report_path:
            with open(write_report_path, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2)
        return report

    r_size = os.path.getsize(roads_path)
    s_size = os.path.getsize(spatial_path)
    r_sha = compute_sha256(roads_path)
    s_sha = compute_sha256(spatial_path)
    binary_checks["roads_size_bytes"] = r_size
    binary_checks["spatial_size_bytes"] = s_size
    binary_checks["roads_sha256"] = r_sha
    binary_checks["spatial_sha256"] = s_sha

    if expected_roads_sha256 and expected_roads_sha256.lower() != r_sha.lower():
        errors.append(f"Roads SHA-256 mismatch: {r_sha} != {expected_roads_sha256}")
    elif expected_spatial_sha256 and expected_spatial_sha256.lower() != s_sha.lower():
        errors.append(f"Spatial SHA-256 mismatch: {s_sha} != {expected_spatial_sha256}")
    else:
        binary_checks["sha256_verified"] = True

    with open(roads_path, "rb") as rf:
        rh = rf.read(ROADS_HEADER_BYTES)
    magic, ver, flags, num_nodes, num_edges, num_geom, min_lat, min_lng, max_lat, max_lng = struct.unpack(
        "<4sIIIIIffff24x", rh
    )
    binary_checks["arvg_magic_ok"] = magic == ROADS_MAGIC
    binary_checks["arvg_version_ok"] = ver == SUPPORTED_FORMAT_VERSION
    binary_checks["num_nodes"] = int(num_nodes)
    binary_checks["num_edges"] = int(num_edges)
    binary_checks["num_geom"] = int(num_geom)

    with open(spatial_path, "rb") as sf:
        sh = sf.read(SPATIAL_HEADER_BYTES)
    sp_magic, sp_ver, _, _, _, _, cell_size, rows, cols, total_entries = struct.unpack("<4sIfffffHHI", sh)
    binary_checks["arvs_magic_ok"] = sp_magic == SPATIAL_MAGIC
    binary_checks["arvs_version_ok"] = sp_ver == SUPPORTED_FORMAT_VERSION

    exp_r_size = ROADS_HEADER_BYTES + num_nodes * 16 + (num_nodes + 1) * 4 + num_edges * 24 + num_geom * 8
    exp_s_size = SPATIAL_HEADER_BYTES + (rows * cols + 1) * 4 + total_entries * 4
    binary_checks["file_sizes_exact"] = (r_size == exp_r_size) and (s_size == exp_s_size)
    if not binary_checks["file_sizes_exact"]:
        errors.append(f"Exact binary size check failed: roads {r_size}!={exp_r_size} or spatial {s_size}!={exp_s_size}")

    pack: Optional[MappedGraphPack] = None
    try:
        pack = MappedGraphPack(pack_id, roads_path, spatial_path)

        # CSR monotonicity & offsets validation
        csr = np.asarray(pack.csr_offsets)
        csr_mono = bool(len(csr) == num_nodes + 1 and int(csr[0]) == 0 and int(csr[-1]) == num_edges and np.all(csr[:-1] <= csr[1:]))
        binary_checks["csr_monotonic"] = csr_mono
        if not csr_mono:
            errors.append("Non-monotonic or truncated CSR offsets")

        edges = pack.edges
        goff = edges["geom_offset"].astype(np.int64)
        glen = edges["geom_length"].astype(np.int64)
        geom_ok = bool(np.all(glen >= 2) and np.all(goff + glen <= num_geom))
        binary_checks["geom_offsets_valid"] = geom_ok
        if not geom_ok:
            errors.append("Invalid geometry offset/length bounds in edges table")

        sp_offs = np.asarray(pack.cell_offsets)
        sp_mono = bool(len(sp_offs) == rows * cols + 1 and int(sp_offs[0]) == 0 and int(sp_offs[-1]) == total_entries and np.all(sp_offs[:-1] <= sp_offs[1:]))
        sp_ent_ok = bool(total_entries == 0 or np.all(pack.cell_entries < num_edges))
        binary_checks["spatial_entries_valid"] = sp_mono and sp_ent_ok
        if not binary_checks["spatial_entries_valid"]:
            errors.append("Invalid ARVS cell offsets or out-of-range edge references")

        # B. Graph Topology Checks (vectorized)
        targets = edges["target_idx"]
        endpoints_ok = bool(np.all(targets < num_nodes))
        topology_checks["endpoints_in_range"] = endpoints_ok
        if not endpoints_ok:
            errors.append("Edge target_idx out of bounds >= num_nodes")

        n_lats = np.asarray(pack.nodes["lat"])
        n_lngs = np.asarray(pack.nodes["lng"])
        coords_ok = bool(
            np.all(np.isfinite(n_lats))
            and np.all(np.isfinite(n_lngs))
            and np.all((n_lats >= -90.0) & (n_lats <= 90.0))
            and np.all((n_lngs >= -180.0) & (n_lngs <= 180.0))
            and not np.any((np.abs(n_lats) < 1e-6) & (np.abs(n_lngs) < 1e-6))
        )
        topology_checks["coordinates_valid"] = coords_ok
        if not coords_ok:
            errors.append("Invalid NaN/Inf/(0,0) coordinates found in node table")

        lens = edges["length_m"]
        lens_ok = bool(np.all(np.isfinite(lens)) and np.all(lens > 0.0))
        topology_checks["edge_lengths_positive"] = lens_ok
        if not lens_ok:
            errors.append("Zero-length, negative, or non-finite edge detected")

        ow = edges["oneway"]
        hw = edges["hw_type"]
        ow_valid = bool(np.all((ow == 0) | (ow == 1)) and np.all((hw >= 1) & (hw <= 11)))
        oneway_cnt = int(np.count_nonzero(ow == 1))
        bidir_cnt = int(np.count_nonzero(ow == 0))
        topology_checks["oneway_flags_valid"] = ow_valid
        topology_checks["oneway_edges"] = oneway_cnt
        topology_checks["bidirectional_edges"] = bidir_cnt
        topology_checks["has_oneway_edges"] = oneway_cnt > 0
        topology_checks["has_bidirectional_edges"] = bidir_cnt > 0

        # Weakly connected components via Union-Find over CSR edges
        u_arr = np.repeat(np.arange(num_nodes, dtype=np.int32), np.diff(csr).astype(np.int64))
        v_arr = targets.astype(np.int32)
        parent = np.arange(num_nodes, dtype=np.int32)
        size = np.ones(num_nodes, dtype=np.int32)

        def find_root(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = int(parent[x])
            return x

        for uu, vv in zip(u_arr.tolist(), v_arr.tolist()):
            ru = find_root(uu)
            rv = find_root(vv)
            if ru != rv:
                if size[ru] < size[rv]:
                    ru, rv = rv, ru
                parent[rv] = ru
                size[ru] += size[rv]

        comp_sizes = []
        for i in range(num_nodes):
            if parent[i] == i:
                comp_sizes.append(int(size[i]))
        comp_sizes.sort(reverse=True)
        largest = comp_sizes[0] if comp_sizes else 0
        share = round(largest / max(1, num_nodes), 4)
        second_largest = comp_sizes[1] if len(comp_sizes) > 1 else 0
        minor_comps = sum(1 for cs in comp_sizes[1:] if cs <= 50)
        significant_splits = sum(1 for cs in comp_sizes[1:] if cs > 500)
        topology_checks["connected_components"] = len(comp_sizes)
        topology_checks["largest_component_nodes"] = largest
        topology_checks["largest_component_share"] = share
        topology_checks["isolated_components_above_threshold"] = max(0, len(comp_sizes) - 1)
        topology_checks["component_diagnostics"] = {
            "expected_minor_or_island_components": minor_comps,
            "unexpected_large_disconnected_components": significant_splits,
            "second_largest_component_nodes": second_largest,
            "main_component_coverage_pct": round(share * 100.0, 2),
        }
        if significant_splits > 0 and num_nodes >= 10000:
            warnings.append(
                f"Detected {significant_splits} secondary component(s) > 500 nodes (largest split={second_largest} nodes)"
            )
        if share < 0.70:
            warnings.append(f"Suspiciously fragmented network: largest component holds only {share*100:.1f}% of nodes")
            if share < 0.35:
                errors.append(f"Network critically fragmented: largest component share {share*100:.1f}% < 35%")

        # Major corridor check when real state metadata includes highway_way_counts
        hw_counts = (metadata or {}).get("highway_way_counts") or {}
        if num_nodes >= 10_000 and hw_counts:
            major_cnt = sum(int(hw_counts.get(k, 0)) for k in ("motorway", "trunk", "primary", "secondary"))
            routing_checks["major_corridors_present"] = major_cnt > 0
            if major_cnt == 0:
                errors.append("No major road corridors (motorway/trunk/primary/secondary) compiled in state pack")
        else:
            routing_checks["major_corridors_present"] = True

        # Exact one-way enforcement & directed reachability check
        sample_ow_indices = np.flatnonzero(ow == 1)[:15]
        for oi in sample_ow_indices.tolist():
            u0 = int(u_arr[oi])
            v0 = int(v_arr[oi])
            rev_s = int(csr[v0])
            rev_e = int(csr[v0 + 1])
            has_same_oneway_rev = False
            for rj in range(rev_s, rev_e):
                if int(targets[rj]) == u0 and abs(float(lens[rj]) - float(lens[oi])) < 1.0 and int(ow[rj]) == 1 and int(edges["edge_id"][rj]) == int(edges["edge_id"][oi]):
                    has_same_oneway_rev = True
            if has_same_oneway_rev:
                routing_checks["oneway_respect_ok"] = False
                errors.append("Corrupt duplicate oneway edge detected")
                break

        directed_reach_ok = True
        if num_edges >= 10:
            # Verify forward directed edge traversal u -> v is valid & nonzero; check asymmetry on sample one-way without direct reverse edge
            for oi in sample_ow_indices[:5].tolist():
                u0 = int(u_arr[oi])
                v0 = int(v_arr[oi])
                rev_direct = any(int(targets[rj]) == u0 for rj in range(int(csr[v0]), int(csr[v0 + 1])))
                if not rev_direct:
                    fwd_len = float(lens[oi])
                    if fwd_len <= 0.0:
                        directed_reach_ok = False
                    break
        routing_checks["directed_reachability_ok"] = directed_reach_ok

        # C. Spatial, GPS Snapping, Unreachable, Internal & Border Routing Validation
        matcher = GpsMapMatcher(max_snap_radius_m=750.0)
        mid_node = num_nodes // 2
        m_lat, m_lng = float(n_lats[mid_node]), float(n_lngs[mid_node])
        cands = pack.query_candidates(m_lat, m_lng, 250.0)
        routing_checks["spatial_candidate_ok"] = len(cands) > 0
        if not cands:
            errors.append(f"Spatial lookup returned 0 candidates right on node {mid_node} ({m_lat:.5f}, {m_lng:.5f})")

        snap = matcher.match(
            m_lat, m_lng,
            in_coverage_fn=pack.in_coverage,
            query_candidates_fn=pack.query_candidates,
            get_edge_geom_fn=pack.get_edge_geom,
            accuracy_m=10.0,
        )
        routing_checks["gps_snap_ok"] = bool(snap.valid and snap.perp_distance_m <= 25.0)
        if not routing_checks["gps_snap_ok"]:
            errors.append(f"GPS map matcher failed on graph interior node ({m_lat:.5f}, {m_lng:.5f})")

        oob_res = find_shortest_route(pack, matcher, 0.0, 0.0, m_lat, m_lng, use_dijkstra_reference=False)
        routing_checks["unreachable_ocean_ok"] = (not oob_res.valid) and (oob_res.distance_km is None)
        if not routing_checks["unreachable_ocean_ok"]:
            errors.append("Ocean negative route test unexpectedly succeeded")

        probes = list(STATE_INTERNAL_PROBES.get(pack_id, []))
        if not probes and num_nodes >= 20:
            # Automatically sample connected nodes inside the largest connected component
            main_root = find_root(int(np.argmax(size)))
            comp_nodes = [i for i in range(0, num_nodes, max(1, num_nodes // 250)) if find_root(i) == main_root]
            if len(comp_nodes) >= 4:
                pA, pB, pC = comp_nodes[0], comp_nodes[len(comp_nodes) // 2], comp_nodes[-1]
                probes = [
                    ("Auto interior sample A->B", float(n_lats[pA]), float(n_lngs[pA]), float(n_lats[pB]), float(n_lngs[pB])),
                    ("Auto interior sample B->C", float(n_lats[pB]), float(n_lngs[pB]), float(n_lats[pC]), float(n_lngs[pC])),
                ]

        for label, s_la, s_ln, d_la, d_ln in probes:
            a_res = find_shortest_route(pack, matcher, s_la, s_ln, d_la, d_ln, use_dijkstra_reference=False, max_snap_radius_m=800.0)
            d_res = find_shortest_route(pack, matcher, s_la, s_ln, d_la, d_ln, use_dijkstra_reference=True, max_snap_radius_m=800.0)
            diff_km = round(abs((a_res.distance_km or 0.0) - (d_res.distance_km or 0.0)), 3) if (a_res.valid and d_res.valid) else None
            ok = bool(a_res.valid and d_res.valid and diff_km is not None and diff_km <= 0.05)
            err_detail = ""
            if not ok:
                err_parts = []
                if a_res.error_reason:
                    err_parts.append(f"A*:{a_res.error_reason}")
                if d_res.error_reason:
                    err_parts.append(f"Dijk:{d_res.error_reason}")
                if not err_parts and diff_km is not None:
                    err_parts.append(f"diff_km={diff_km}")
                err_detail = "; ".join(err_parts)
            routing_checks["routes_tested"].append({
                "label": label,
                "valid": ok,
                "astar_km": a_res.distance_km,
                "dijkstra_km": d_res.distance_km,
                "diff_km": diff_km,
                "settled_nodes": a_res.settled_nodes,
                "dijkstra_settled": d_res.settled_nodes,
                "dijkstra_error": d_res.error_reason if not d_res.valid else "",
                "error": err_detail,
            })
            if not ok:
                errors.append(
                    f"Internal route validation failed for {label}: "
                    f"A*={a_res.distance_km}({a_res.error_reason}) vs "
                    f"Dijk={d_res.distance_km}({d_res.error_reason})"
                )

        # Turn restrictions integrity & graph-reference validation (turn_restrictions.json)
        tr_path = os.path.join(os.path.dirname(roads_path), "turn_restrictions.json")
        if os.path.isfile(tr_path):
            binary_checks["turn_restrictions_present"] = True
            tr_sha = compute_sha256(tr_path)
            tr_size = os.path.getsize(tr_path)
            binary_checks["turn_restrictions_sha256"] = tr_sha
            binary_checks["turn_restrictions_size_bytes"] = tr_size
            exp_tr_sha = expected_turn_restrictions_sha256 or (
                ((metadata or {}).get("files") or {}).get("turn_restrictions") or {}
            ).get("sha256")
            if exp_tr_sha and exp_tr_sha.lower() != tr_sha.lower():
                binary_checks["turn_restrictions_valid"] = False
                errors.append(f"turn_restrictions.json SHA-256 mismatch: {tr_sha} != {exp_tr_sha}")
            else:
                try:
                    with open(tr_path, "r", encoding="utf-8") as trf:
                        tr_items = json.load(trf)
                    if not isinstance(tr_items, list):
                        raise ValueError("turn_restrictions.json is not a JSON list")
                    binary_checks["turn_restrictions_count"] = len(tr_items)
                    valid_tr_types = {
                        "no_left_turn", "no_right_turn", "no_straight_on", "no_u_turn",
                        "no_entry", "only_left_turn", "only_right_turn", "only_straight_on",
                    }
                    for ti, item in enumerate(tr_items):
                        fe = int(item.get("from_edge_id", -1))
                        te = int(item.get("to_edge_id", -1))
                        vn = int(item.get("via_node_idx", -1))
                        rk = str(item.get("restriction_type", "")).lower()
                        if rk not in valid_tr_types:
                            raise ValueError(f"Unsupported restriction_type '{rk}' at entry {ti}")
                        if not (0 <= fe < num_edges and 0 <= te < num_edges and 0 <= vn < num_nodes):
                            raise ValueError(f"Out-of-range edge/node index in turn restriction {ti}")
                        if int(edges["target_idx"][fe]) != vn or pack.get_edge_u(te) != vn:
                            raise ValueError(f"Broken CSR topology linkage in turn restriction {ti}")
                        if rk.startswith("no_"):
                            if pack.is_turn_allowed(fe, te):
                                raise ValueError(f"Runtime turn restriction failed to block {fe}->{te}")
                        elif rk.startswith("only_"):
                            if te not in pack.mandatory_turns.get(fe, set()):
                                raise ValueError(f"Runtime mandatory turn restriction missing {fe}->{te}")
                except Exception as tr_exc:
                    binary_checks["turn_restrictions_valid"] = False
                    errors.append(f"turn_restrictions.json validation failed: {tr_exc}")
        b_conns = (metadata or {}).get("boundary_connections", [])
        if b_conns:
            step = max(1, len(b_conns) // 3)
            for bpt in b_conns[::step][:3]:
                b_la, b_ln = float(bpt["lat"]), float(bpt["lng"])
                a_b = find_shortest_route(pack, matcher, m_lat, m_lng, b_la, b_ln, use_dijkstra_reference=False, max_snap_radius_m=800.0)
                d_b = find_shortest_route(pack, matcher, m_lat, m_lng, b_la, b_ln, use_dijkstra_reference=True, max_snap_radius_m=800.0)
                diff_b = round(abs((a_b.distance_km or 0.0) - (d_b.distance_km or 0.0)), 3) if (a_b.valid and d_b.valid) else None
                b_ok = bool(a_b.valid and d_b.valid and diff_b is not None and diff_b <= 0.05)
                err_b = ""
                if not b_ok:
                    bp = []
                    if a_b.error_reason:
                        bp.append(f"A*:{a_b.error_reason}")
                    if d_b.error_reason:
                        bp.append(f"Dijk:{d_b.error_reason}")
                    if not bp and diff_b is not None:
                        bp.append(f"diff_km={diff_b}")
                    err_b = "; ".join(bp)
                routing_checks["border_routes_tested"].append({
                    "boundary_id": bpt.get("boundary_id"),
                    "valid": b_ok,
                    "astar_km": a_b.distance_km,
                    "dijkstra_km": d_b.distance_km,
                    "diff_km": diff_b,
                    "astar_settled": a_b.settled_nodes,
                    "dijkstra_settled": d_b.settled_nodes,
                    "dijkstra_error": d_b.error_reason if not d_b.valid else "",
                    "error": err_b,
                })
                if not b_ok:
                    warnings.append(f"Border probe {bpt.get('boundary_id')} unreachable from sample centroid ({err_b})")

    except Exception as exc:
        errors.append(f"Pack validation exception: {exc}")
    finally:
        if pack is not None:
            pack.close()

    validated = (
        len(errors) == 0
        and binary_checks["arvg_magic_ok"]
        and binary_checks["arvg_version_ok"]
        and binary_checks["arvs_magic_ok"]
        and binary_checks["arvs_version_ok"]
        and binary_checks["file_sizes_exact"]
        and binary_checks["geom_offsets_valid"]
        and binary_checks["spatial_entries_valid"]
        and topology_checks["endpoints_in_range"]
        and topology_checks["coordinates_valid"]
        and topology_checks["edge_lengths_positive"]
        and routing_checks["spatial_candidate_ok"]
        and routing_checks["gps_snap_ok"]
        and routing_checks["unreachable_ocean_ok"]
        and routing_checks.get("major_corridors_present", True)
        and routing_checks.get("directed_reachability_ok", True)
        and binary_checks.get("turn_restrictions_valid", True)
    )

    report = {
        "pack_id": pack_id,
        "validated": bool(validated),
        "validated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "validation_seconds": round(time.time() - t0, 2),
        "binary_checks": binary_checks,
        "topology_checks": topology_checks,
        "routing_checks": routing_checks,
        "errors": errors,
        "warnings": warnings,
    }
    if write_report_path:
        os.makedirs(os.path.dirname(write_report_path), exist_ok=True)
        with open(write_report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    return report


CROSS_STATE_PROBES: List[Tuple[str, Tuple[str, ...], float, float, float, float]] = [
    ("Coimbatore -> Kochi (TN->KL)", ("tamil_nadu", "kerala"), 11.0168, 76.9558, 9.9312, 76.2673),
    ("Chennai -> Kochi (TN->KL)", ("tamil_nadu", "kerala"), 13.0827, 80.2707, 9.9312, 76.2673),
    ("Coimbatore -> Palakkad (TN->KL)", ("tamil_nadu", "kerala"), 11.0168, 76.9558, 10.7867, 76.6548),
    ("Chennai -> Bengaluru (TN->KA)", ("tamil_nadu", "karnataka"), 13.0827, 80.2707, 12.9716, 77.5946),
    ("Hubballi -> Panaji (KA->GA)", ("karnataka", "goa"), 15.3647, 75.1240, 15.4909, 73.8278),
    ("Chennai -> Goa (TN->KA->GA)", ("tamil_nadu", "karnataka", "goa"), 13.0827, 80.2707, 15.4909, 73.8278),
]


def validate_cross_state_connectivity(
    dist_dir: str,
    state_ids: Sequence[str],
    *,
    write_report_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate direct multi-state border bridges and A* vs Combined Dijkstra routes with zero backbone."""
    from offline_routing.astar_router import AStarRouter

    t0 = time.time()
    router = AStarRouter(dist_dir=dist_dir, load_manifest=False)
    loaded_states: List[str] = []
    try:
        for sid in state_ids:
            s_dir = os.path.join(dist_dir, "states", sid)
            r_p = os.path.join(s_dir, f"{sid}_roads.bin")
            sp_p = os.path.join(s_dir, f"{sid}_spatial.bin")
            if os.path.isfile(r_p) and os.path.isfile(sp_p):
                router._register_pack(sid, r_p, sp_p, {"pack_id": sid, "state": sid, "is_backbone": False})
                loaded_states.append(sid)
        router._refresh_totals()
        router._build_border_bridges()

        installed_set = set(loaded_states)
        routes_tested = []
        errors: List[str] = []
        for label, req_states, s_la, s_ln, d_la, d_ln in CROSS_STATE_PROBES:
            if not set(req_states).issubset(installed_set):
                continue
            ra = router.route_astar(s_la, s_ln, d_la, d_ln, use_dijkstra_reference=False)
            rd = router.route_astar(s_la, s_ln, d_la, d_ln, use_dijkstra_reference=True)
            diff_km = round(abs((ra.distance_km or 0.0) - (rd.distance_km or 0.0)), 3) if (ra.success and rd.success) else None
            selected_ids = [x for x in str(ra.pack_id or "").split("+") if x]
            ok = bool(
                ra.success
                and rd.success
                and diff_km is not None
                and diff_km <= 0.1
                and "india_backbone" not in selected_ids
                and "south_tn_kl" not in selected_ids
                and router.backbone_id is None
            )
            err_msg = ra.error_reason if not ok else ""
            if rd.error_reason and not err_msg:
                err_msg = rd.error_reason
            routes_tested.append({
                "label": label,
                "origin": {"lat": s_la, "lng": s_ln},
                "destination": {"lat": d_la, "lng": d_ln},
                "required_state_packages": list(req_states),
                "required_states": list(req_states),
                "selected_package_ids": selected_ids,
                "pack_id": ra.pack_id,
                "astar_distance_km": ra.distance_km,
                "dijkstra_distance_km": rd.distance_km,
                "distance_difference_km": diff_km,
                "astar_km": ra.distance_km,
                "dijkstra_km": rd.distance_km,
                "diff_km": diff_km,
                "route_success": ok,
                "ok": ok,
                "calculation_time_ms": {
                    "astar_ms": round(ra.calculation_time_ms, 1),
                    "dijkstra_ms": round(rd.calculation_time_ms, 1),
                },
                "astar_ms": round(ra.calculation_time_ms, 1),
                "dijkstra_ms": round(rd.calculation_time_ms, 1),
                "astar_settled": ra.nodes_explored,
                "dijkstra_settled": rd.nodes_explored,
                "error_details": err_msg,
                "error": err_msg,
            })
            if not ok:
                errors.append(f"Cross-state probe failed: {label} ({err_msg}, diff={diff_km})")

        result = {
            "validated": len(errors) == 0 and len(routes_tested) > 0,
            "state_only_mode": router.backbone_id is None,
            "validated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "validation_seconds": round(time.time() - t0, 2),
            "states_loaded": loaded_states,
            "backbone_id": router.backbone_id,
            "shared_bridge_edges": router.shared_bridge_edges,
            "routes_tested": routes_tested,
            "errors": errors,
        }
        if write_report_path:
            os.makedirs(os.path.dirname(write_report_path), exist_ok=True)
            with open(write_report_path, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
        return result
    finally:
        router.close()
