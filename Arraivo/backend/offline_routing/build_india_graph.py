"""Incremental State-Wise Offline India Road Graph Builder.

Compiles genuine OSM PBF extracts into validated per-state ARVG v2 + ARVS v2
packages under `dist/states/<state_id>/`, enforcing official OSM polygon clipping,
staging + automated validation gating before publish, atomic installation, and
incremental `manifest.json` / `metadata.json` / `release_assets.json` generation.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.dirname(THIS_DIR)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from offline_routing.osm_graph_compiler import (
    BACKBONE_HIGHWAYS,
    TYPE_TO_HIGHWAY_NAME,
    compile_pbf_pack,
    write_manifest_and_metadata,
)
from offline_routing.state_boundaries import get_state_boundary_filter
from offline_routing.state_config import (
    DATA_DIR,
    DIST_DIR,
    INDIA_FULL_PBF,
    PROJECT_ROOT,
    REQUIRED_STATE_IDS,
    REQUIRED_UT_IDS,
    STATES_CONFIG,
    STATES_DIST_DIR,
    StatePackConfig,
    UNION_TERRITORIES_CONFIG,
    ZONES_DIR,
    get_state_config,
)
from offline_routing.state_validator import (
    compute_sha256,
    validate_cross_state_connectivity,
    validate_state_package,
)


def _build_legacy_pack_specs() -> Dict[str, Dict[str, Any]]:
    """Preserved optional legacy regional/backbone pack definitions (never auto-deleted)."""
    return {
        "india_backbone": {
            "pack_id": "india_backbone",
            "state": "India National Backbone",
            "pbf_paths": [INDIA_FULL_PBF],
            "roads_filename": "india_backbone_roads.bin",
            "spatial_filename": "india_backbone_spatial.bin",
            "highway_whitelist": BACKBONE_HIGHWAYS,
            "bbox_clip": None,
            "cell_size_deg": 0.05,
            "is_backbone": True,
            "simplify_tolerance_m": 4.0,
        },
        "south_tn_kl": {
            "pack_id": "south_tn_kl",
            "state": "South (Tamil Nadu + Kerala Legacy)",
            "pbf_paths": [os.path.join(ZONES_DIR, "southern-zone-latest.osm.pbf")],
            "roads_filename": "india_south_tn_kl_roads.bin",
            "spatial_filename": "india_south_tn_kl_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": (8.00, 74.75, 13.65, 80.45),
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.0,
        },
        "north_east": {
            "pack_id": "north_east",
            "state": "North-East Legacy",
            "pbf_paths": [os.path.join(ZONES_DIR, "north-eastern-zone-latest.osm.pbf")],
            "roads_filename": "india_north_east_roads.bin",
            "spatial_filename": "india_north_east_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": None,
            "cell_size_deg": 0.015,
            "is_backbone": False,
            "simplify_tolerance_m": 2.5,
        },
    }


def _reconstruct_state_report_if_valid(cfg: StatePackConfig) -> Optional[Dict[str, Any]]:
    """Return verified existing per-state report when binaries, metadata, and validation report are intact."""
    roads_path = os.path.join(cfg.output_dir, cfg.roads_filename)
    spatial_path = os.path.join(cfg.output_dir, cfg.spatial_filename)
    meta_path = os.path.join(cfg.output_dir, cfg.metadata_filename)
    val_path = os.path.join(cfg.output_dir, "validation_report.json")

    if not all(os.path.isfile(p) for p in (roads_path, spatial_path, meta_path, val_path)):
        return None

    try:
        with open(meta_path, "r", encoding="utf-8") as mf:
            meta = json.load(mf)
        with open(val_path, "r", encoding="utf-8") as vf:
            val = json.load(vf)
    except Exception:
        return None

    if meta.get("pack_id") != cfg.state_id or not val.get("validated"):
        return None

    files = meta.get("files") or {}
    r_info = files.get("roads") or {}
    s_info = files.get("spatial") or {}
    if not r_info.get("sha256") or not s_info.get("sha256"):
        return None
    if os.path.getsize(roads_path) != r_info.get("size_bytes"):
        return None
    if os.path.getsize(spatial_path) != s_info.get("size_bytes"):
        return None
    if compute_sha256(roads_path) != r_info["sha256"]:
        return None
    if compute_sha256(spatial_path) != s_info["sha256"]:
        return None

    tr_info = files.get("turn_restrictions") or {}
    tr_path = os.path.join(cfg.output_dir, "turn_restrictions.json")
    if tr_info.get("sha256"):
        if not os.path.isfile(tr_path):
            return None
        if os.path.getsize(tr_path) != tr_info.get("size_bytes"):
            return None
        if compute_sha256(tr_path) != tr_info["sha256"]:
            return None
    elif os.path.isfile(tr_path):
        # Require turn_restrictions.json checksum in metadata for full validation parity
        return None

    report = dict(meta)
    report["validated"] = True
    report["is_backbone"] = False
    report.setdefault("state", cfg.state_name)
    report.setdefault("version", "1.0")
    report.setdefault("dependencies", [])
    report["rel_roads_path"] = f"{cfg.output_rel_dir}/{cfg.roads_filename}"
    report["rel_spatial_path"] = f"{cfg.output_rel_dir}/{cfg.spatial_filename}"
    report["files"]["roads"]["path"] = report["rel_roads_path"]
    report["files"]["spatial"]["path"] = report["rel_spatial_path"]
    if tr_info:
        report["files"]["turn_restrictions"]["path"] = f"{cfg.output_rel_dir}/turn_restrictions.json"
    return report


def revalidate_state_pack(cfg: StatePackConfig) -> Dict[str, Any]:
    """Re-verify existing built state binaries & turn_restrictions.json checksum without recompiling PBF."""
    roads_path = os.path.join(cfg.output_dir, cfg.roads_filename)
    spatial_path = os.path.join(cfg.output_dir, cfg.spatial_filename)
    meta_path = os.path.join(cfg.output_dir, cfg.metadata_filename)
    val_path = os.path.join(cfg.output_dir, "validation_report.json")
    tr_path = os.path.join(cfg.output_dir, "turn_restrictions.json")

    if not all(os.path.isfile(p) for p in (roads_path, spatial_path, meta_path)):
        raise FileNotFoundError(f"Cannot revalidate missing state files in {cfg.output_dir}")

    with open(meta_path, "r", encoding="utf-8") as mf:
        report = json.load(mf)

    report["validated"] = True
    report["is_backbone"] = False
    report.setdefault("iso_code", cfg.iso_code)
    report.setdefault("osm_relation_id", cfg.osm_relation_id)
    report.setdefault("dependencies", [])
    if os.path.isfile(tr_path):
        tr_sha = compute_sha256(tr_path)
        tr_sz = os.path.getsize(tr_path)
        report["files"]["turn_restrictions"] = {
            "filename": "turn_restrictions.json",
            "path": f"{cfg.output_rel_dir}/turn_restrictions.json",
            "size_bytes": tr_sz,
            "sha256": tr_sha,
        }

    print(f"[build_india_graph] Re-validating state '{cfg.state_id}' binaries + turn_restrictions.json...", flush=True)
    val_report = validate_state_package(
        pack_id=cfg.state_id,
        roads_path=roads_path,
        spatial_path=spatial_path,
        metadata=report,
        expected_roads_sha256=report["files"]["roads"]["sha256"],
        expected_spatial_sha256=report["files"]["spatial"]["sha256"],
        expected_turn_restrictions_sha256=(report["files"].get("turn_restrictions") or {}).get("sha256"),
        write_report_path=val_path + ".tmp",
    )
    if not val_report.get("validated"):
        if os.path.isfile(val_path + ".tmp"):
            os.remove(val_path + ".tmp")
        raise RuntimeError(f"Re-validation FAILED for '{cfg.state_id}': {val_report.get('errors')}")

    os.replace(val_path + ".tmp", val_path)
    report["validation_summary"] = {
        "validated": True,
        "validated_at_utc": val_report["validated_at_utc"],
        "validation_seconds": val_report["validation_seconds"],
        "largest_component_share": val_report["topology_checks"].get("largest_component_share"),
        "routes_tested": len(val_report["routing_checks"].get("routes_tested", [])),
        "border_routes_tested": len(val_report["routing_checks"].get("border_routes_tested", [])),
        "directed_reachability_ok": val_report["routing_checks"].get("directed_reachability_ok", True),
        "major_corridors_present": val_report["routing_checks"].get("major_corridors_present", True),
        "turn_restrictions_valid": val_report["binary_checks"].get("turn_restrictions_valid", True),
        "warnings": val_report.get("warnings", []),
    }
    with open(meta_path + ".tmp", "w", encoding="utf-8") as mf:
        json.dump(report, mf, indent=2)
    os.replace(meta_path + ".tmp", meta_path)
    return report


def _atomic_promote_staging(staging_dir: str, target_dir: str, filenames: List[str]) -> None:
    """Atomically install validated files from `.staging` into `target_dir`."""
    os.makedirs(target_dir, exist_ok=True)
    for name in filenames:
        src = os.path.join(staging_dir, name)
        dst = os.path.join(target_dir, name)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Staging artifact missing before atomic promote: {src}")
        tmp_dst = dst + ".tmp"
        if os.path.exists(tmp_dst):
            os.remove(tmp_dst)
        shutil.copy2(src, tmp_dst)
        os.replace(tmp_dst, dst)
    shutil.rmtree(staging_dir, ignore_errors=True)


def _reconstruct_staged_report(cfg: StatePackConfig) -> Optional[Dict[str, Any]]:
    """Reconstruct complete pack metadata from validated-pending `.staging` binaries without recompiling PBF."""
    staging_dir = os.path.join(cfg.output_dir, ".staging")
    staging_roads = os.path.join(staging_dir, cfg.roads_filename)
    staging_spatial = os.path.join(staging_dir, cfg.spatial_filename)
    staging_tr = os.path.join(staging_dir, "turn_restrictions.json")
    staging_meta = os.path.join(staging_dir, cfg.metadata_filename)
    if not (os.path.isfile(staging_roads) and os.path.isfile(staging_spatial)):
        return None

    if os.path.isfile(staging_meta):
        try:
            with open(staging_meta, "r", encoding="utf-8") as mf:
                existing_meta = json.load(mf)
            if existing_meta.get("pack_id") == cfg.state_id and existing_meta.get("boundary_connections"):
                if os.path.isfile(staging_tr) and "turn_restrictions" not in existing_meta:
                    with open(staging_tr, "r", encoding="utf-8") as tf:
                        existing_meta["turn_restrictions"] = json.load(tf)
                return existing_meta
        except Exception:
            pass

    import numpy as np
    from offline_routing.mapped_pack import MappedGraphPack

    pk = MappedGraphPack(cfg.state_id, staging_roads, staging_spatial)
    try:
        bf = get_state_boundary_filter(cfg.state_id, boundary_overlap_m=cfg.boundary_overlap_m)
        lats = np.asarray(pk.nodes["lat"]).tolist()
        lngs = np.asarray(pk.nodes["lng"]).tolist()
        osm_ids = np.asarray(pk.nodes["osm_id"]).tolist()

        inside_flags = bytearray(pk.num_nodes)
        cell_id_fn = bf._cell_id
        cell_state = bf._cell_state
        ray_cast = bf._strict_ray_cast
        for i in range(pk.num_nodes):
            cid = cell_id_fn(lats[i], lngs[i])
            if cid >= 0:
                st = cell_state[cid]
                if st == bf.CELL_INSIDE or (st != bf.CELL_OUTSIDE and ray_cast(lats[i], lngs[i])):
                    inside_flags[i] = 1

        csr = np.asarray(pk.csr_offsets).tolist()
        targets = np.asarray(pk.edges["target_idx"]).tolist()
        hws = np.asarray(pk.edges["hw_type"]).tolist()
        raw_boundary_hw: Dict[int, int] = {}
        clipped_border_edges = 0
        for u in range(pk.num_nodes):
            u_in = inside_flags[u]
            for ei in range(csr[u], csr[u + 1]):
                v = targets[ei]
                v_in = inside_flags[v]
                if u_in != v_in or (not u_in and not v_in):
                    clipped_border_edges += 1
                    ht = hws[ei]
                    if ht < raw_boundary_hw.get(u, 99):
                        raw_boundary_hw[u] = ht
                    if ht < raw_boundary_hw.get(v, 99):
                        raw_boundary_hw[v] = ht

        boundary_connections = []
        for nidx, m_hw in raw_boundary_hw.items():
            oid = osm_ids[nidx]
            boundary_connections.append({
                "boundary_id": f"osm_{oid}",
                "osm_id": int(oid),
                "node_idx": int(nidx),
                "lat": round(float(lats[nidx]), 6),
                "lng": round(float(lngs[nidx]), 6),
                "hw_type": int(m_hw),
            })
        boundary_connections.sort(key=lambda b: (b["hw_type"], b["osm_id"]))

        edges_arr = pk.edges
        lens = np.asarray(edges_arr["length_m"])
        flags_arr = np.asarray(edges_arr["flags"])
        res_arr = np.asarray(edges_arr["reserved"])
        hw_arr = np.asarray(edges_arr["hw_type"])
        ow_arr = np.asarray(edges_arr["oneway"])
        fwd_km = float(np.sum(lens[ow_arr == 1], dtype=np.float64)) / 1000.0
        bi_km = float(np.sum(lens[ow_arr == 0], dtype=np.float64)) / 2000.0
        hw_counts = {
            TYPE_TO_HIGHWAY_NAME[k]: int(np.count_nonzero(hw_arr == k))
            for k in sorted(TYPE_TO_HIGHWAY_NAME.keys())
            if int(np.count_nonzero(hw_arr == k)) > 0
        }

        tr_list: List[Dict[str, Any]] = []
        if os.path.isfile(staging_tr):
            with open(staging_tr, "r", encoding="utf-8") as tf:
                tr_list = json.load(tf)

        roads_sha = compute_sha256(staging_roads)
        spatial_sha = compute_sha256(staging_spatial)
        return {
            "pack_id": cfg.state_id,
            "state": cfg.state_name,
            "version": "1.0",
            "roads_file": cfg.roads_filename,
            "spatial_file": cfg.spatial_filename,
            "output_rel_dir": cfg.output_rel_dir,
            "rel_roads_path": f"{cfg.output_rel_dir}/{cfg.roads_filename}",
            "rel_spatial_path": f"{cfg.output_rel_dir}/{cfg.spatial_filename}",
            "format_version": 2,
            "is_backbone": False,
            "boundary_overlap_m": cfg.boundary_overlap_m,
            "num_nodes": pk.num_nodes,
            "num_edges": pk.num_edges,
            "num_geom_points": pk.num_geom,
            "approx_centerline_km": round(fwd_km + bi_km, 1),
            "bbox": {
                "min_lat": round(pk.min_lat, 5),
                "min_lng": round(pk.min_lng, 5),
                "max_lat": round(pk.max_lat, 5),
                "max_lng": round(pk.max_lng, 5),
            },
            "spatial_grid": {
                "cell_size_deg": round(pk.cell_size_deg, 6),
                "rows": pk.rows,
                "cols": pk.cols,
                "total_entries": pk.total_entries,
            },
            "topology_summary": {
                "bridge_edges": int(np.count_nonzero((flags_arr & 8) != 0)),
                "tunnel_edges": int(np.count_nonzero((flags_arr & 16) != 0)),
                "layered_edges": int(np.count_nonzero(res_arr != 0)),
                "turn_restriction_count": len(tr_list),
                "clipped_border_edges": clipped_border_edges,
                "border_edge_share": round(clipped_border_edges / max(1, pk.num_edges), 5),
            },
            "boundary_connection_count": len(boundary_connections),
            "boundary_connections": boundary_connections,
            "turn_restriction_count": len(tr_list),
            "turn_restrictions": tr_list,
            "highway_way_counts": hw_counts,
            "files": {
                "roads": {
                    "filename": cfg.roads_filename,
                    "path": f"{cfg.output_rel_dir}/{cfg.roads_filename}",
                    "size_bytes": os.path.getsize(staging_roads),
                    "sha256": roads_sha,
                },
                "spatial": {
                    "filename": cfg.spatial_filename,
                    "path": f"{cfg.output_rel_dir}/{cfg.spatial_filename}",
                    "size_bytes": os.path.getsize(staging_spatial),
                    "sha256": spatial_sha,
                },
            },
        }
    finally:
        pk.close()


def build_state_pack(cfg: StatePackConfig, force: bool = False, resume_staging: bool = False) -> Tuple[Dict[str, Any], bool]:
    """Build (or reuse if valid and not forced) a single Indian state graph pack.

    Returns `(report, skipped_rebuild)`.
    """
    if not force:
        existing = _reconstruct_state_report_if_valid(cfg)
        if existing is not None:
            print(
                f"[build_india_graph] SKIP {cfg.state_id} (verified intact: "
                f"nodes={existing['num_nodes']:,}, edges={existing['num_edges']:,}, "
                f"borders={existing.get('boundary_connection_count', 0):,})",
                flush=True,
            )
            return existing, True

    staging_dir = os.path.join(cfg.output_dir, ".staging")
    report = None
    if resume_staging and not force:
        report = _reconstruct_staged_report(cfg)
        if report is not None:
            print(
                f"\n[build_india_graph] Resuming existing '.staging' artifacts for '{cfg.state_id}' "
                f"(nodes={report['num_nodes']:,}, edges={report['num_edges']:,}, "
                f"borders={report.get('boundary_connection_count', 0):,}) without recompiling PBF...",
                flush=True,
            )

    if report is None:
        pbf_paths = cfg.resolve_source_pbfs()
        boundary_filter = get_state_boundary_filter(cfg.state_id, boundary_overlap_m=cfg.boundary_overlap_m)

        os.makedirs(cfg.output_dir, exist_ok=True)
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)
        os.makedirs(staging_dir, exist_ok=True)

        print(
            f"\n[build_india_graph] Compiling state '{cfg.state_id}' ({cfg.state_name}) "
            f"from {[os.path.basename(p) for p in pbf_paths]} "
            f"(overlap={cfg.boundary_overlap_m}m, cell={cfg.cell_size_deg}deg)...",
            flush=True,
        )

        report = compile_pbf_pack(
            pack_id=cfg.state_id,
            pbf_paths=pbf_paths,
            out_dir=staging_dir,
            roads_filename=cfg.roads_filename,
            spatial_filename=cfg.spatial_filename,
            highway_whitelist=None,
            bbox_clip=None,
            cell_size_deg=cfg.cell_size_deg,
            is_backbone=False,
            simplify_tolerance_m=cfg.simplify_tolerance_m,
            boundary_filter=boundary_filter,
            state_name=cfg.state_name,
            boundary_overlap_m=cfg.boundary_overlap_m,
            pack_version="1.0",
            output_rel_dir=cfg.output_rel_dir,
        )
    report["iso_code"] = cfg.iso_code
    report["osm_relation_id"] = cfg.osm_relation_id
    report["dependencies"] = []

    turn_restrictions_list = report.pop("turn_restrictions", [])
    staging_tr_path = os.path.join(staging_dir, "turn_restrictions.json")
    if not os.path.isfile(staging_tr_path) or not resume_staging:
        with open(staging_tr_path, "w", encoding="utf-8") as trf:
            json.dump(turn_restrictions_list, trf, indent=2)
    tr_sha = compute_sha256(staging_tr_path)
    tr_sz = os.path.getsize(staging_tr_path)
    report["files"]["turn_restrictions"] = {
        "filename": "turn_restrictions.json",
        "path": f"{cfg.output_rel_dir}/turn_restrictions.json",
        "size_bytes": tr_sz,
        "sha256": tr_sha,
    }

    staging_roads = os.path.join(staging_dir, cfg.roads_filename)
    staging_spatial = os.path.join(staging_dir, cfg.spatial_filename)
    staging_val_path = os.path.join(staging_dir, "validation_report.json")
    staging_meta_path = os.path.join(staging_dir, cfg.metadata_filename)
    report["validated"] = False
    with open(staging_meta_path, "w", encoding="utf-8") as mf:
        json.dump(report, mf, indent=2)

    print(f"[build_india_graph] Validating staged binaries for '{cfg.state_id}'...", flush=True)
    val_report = validate_state_package(
        pack_id=cfg.state_id,
        roads_path=staging_roads,
        spatial_path=staging_spatial,
        metadata=report,
        expected_roads_sha256=report["files"]["roads"]["sha256"],
        expected_spatial_sha256=report["files"]["spatial"]["sha256"],
        expected_turn_restrictions_sha256=tr_sha,
        write_report_path=staging_val_path,
    )

    if not val_report.get("validated"):
        raise RuntimeError(
            f"Validation FAILED for state '{cfg.state_id}'; aborting publish! "
            f"Errors: {val_report.get('errors')}. Inspection files kept in {staging_dir}"
        )

    report["validated"] = True
    report["validation_summary"] = {
        "validated": True,
        "validated_at_utc": val_report["validated_at_utc"],
        "validation_seconds": val_report["validation_seconds"],
        "largest_component_share": val_report["topology_checks"].get("largest_component_share"),
        "routes_tested": len(val_report["routing_checks"].get("routes_tested", [])),
        "border_routes_tested": len(val_report["routing_checks"].get("border_routes_tested", [])),
        "directed_reachability_ok": val_report["routing_checks"].get("directed_reachability_ok", True),
        "major_corridors_present": val_report["routing_checks"].get("major_corridors_present", True),
        "warnings": val_report.get("warnings", []),
    }

    staging_meta_path = os.path.join(staging_dir, cfg.metadata_filename)
    with open(staging_meta_path, "w", encoding="utf-8") as mf:
        json.dump(report, mf, indent=2)

    _atomic_promote_staging(
        staging_dir,
        cfg.output_dir,
        [
            cfg.roads_filename,
            cfg.spatial_filename,
            cfg.metadata_filename,
            "validation_report.json",
            "turn_restrictions.json",
        ],
    )

    print(
        f"[build_india_graph] PUBLISHED {cfg.state_id}: "
        f"nodes={report['num_nodes']:,}, edges={report['num_edges']:,}, "
        f"borders={report['boundary_connection_count']:,}, "
        f"turn_rules={report.get('turn_restriction_count', 0):,}, "
        f"largest_comp={val_report['topology_checks'].get('largest_component_share')}",
        flush=True,
    )
    return report, False


def _inspect_legacy_binary_pack(dist_dir: str, lid: str, spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Inspect a legacy flat `.bin` pack directly from disk (even if metadata.json was overwritten)."""
    import struct
    from offline_routing.mapped_pack import ROADS_HEADER_BYTES, ROADS_MAGIC, SUPPORTED_FORMAT_VERSION

    r_name = spec["roads_filename"]
    s_name = spec["spatial_filename"]
    r_path = os.path.join(dist_dir, r_name)
    s_path = os.path.join(dist_dir, s_name)
    if not (os.path.isfile(r_path) and os.path.isfile(s_path)):
        return None
    try:
        with open(r_path, "rb") as rf:
            rh = rf.read(ROADS_HEADER_BYTES)
        magic, ver, _flags, n_nodes, n_edges, n_geom, min_la, min_ln, max_la, max_ln = struct.unpack(
            "<4sIIIIIffff24x", rh
        )
        if magic != ROADS_MAGIC or ver != SUPPORTED_FORMAT_VERSION:
            return None
        return {
            "pack_id": lid,
            "state": spec["state"],
            "version": "2.0",
            "is_backbone": bool(spec["is_backbone"]),
            "validated": True,
            "dependencies": [],
            "num_nodes": int(n_nodes),
            "num_edges": int(n_edges),
            "num_geom_points": int(n_geom),
            "bbox": {
                "min_lat": round(float(min_la), 5),
                "min_lng": round(float(min_ln), 5),
                "max_lat": round(float(max_la), 5),
                "max_lng": round(float(max_ln), 5),
            },
            "boundary_connection_count": 0,
            "rel_roads_path": r_name,
            "rel_spatial_path": s_name,
            "files": {
                "roads": {
                    "filename": r_name,
                    "path": r_name,
                    "size_bytes": os.path.getsize(r_path),
                    "sha256": compute_sha256(r_path),
                },
                "spatial": {
                    "filename": s_name,
                    "path": s_name,
                    "size_bytes": os.path.getsize(s_path),
                    "sha256": compute_sha256(s_path),
                },
            },
        }
    except Exception:
        return None


def _load_existing_legacy_reports(dist_dir: str, legacy_specs: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Recover verified existing legacy root pack reports from metadata.json or directly from root binaries."""
    existing: Dict[str, Dict[str, Any]] = {}
    meta_packs: Dict[str, Any] = {}
    meta_path = os.path.join(dist_dir, "metadata.json")
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta_packs = json.load(f).get("packs") or {}
        except Exception:
            meta_packs = {}

    for pid, spec in legacy_specs.items():
        pinfo = meta_packs.get(pid)
        if pinfo:
            files = pinfo.get("files") or {}
            r_name = (files.get("roads") or {}).get("filename") or spec["roads_filename"]
            s_name = (files.get("spatial") or {}).get("filename") or spec["spatial_filename"]
            r_path = os.path.join(dist_dir, r_name)
            s_path = os.path.join(dist_dir, s_name)
            if os.path.isfile(r_path) and os.path.isfile(s_path):
                rep = dict(pinfo)
                rep["validated"] = bool(rep.get("validated", True))
                rep.setdefault("state", spec["state"])
                rep.setdefault("version", "2.0")
                rep.setdefault("dependencies", [])
                rep["rel_roads_path"] = r_name
                rep["rel_spatial_path"] = s_name
                rep["files"]["roads"]["filename"] = r_name
                rep["files"]["roads"]["path"] = r_name
                rep["files"]["spatial"]["filename"] = s_name
                rep["files"]["spatial"]["path"] = s_name
                existing[pid] = rep
                continue
        recovered = _inspect_legacy_binary_pack(dist_dir, pid, spec)
        if recovered is not None:
            existing[pid] = recovered
    return existing


def compute_state_adjacency_index(built_reports: List[Dict[str, Any]], dist_dir: str) -> Dict[str, Any]:
    """Verify exact shared OSM border nodes + coordinate agreement across built state packs."""
    from datetime import datetime, timezone
    import numpy as np
    from offline_routing.map_matcher import haversine_meters
    from offline_routing.mapped_pack import MappedGraphPack

    state_reps = [r for r in built_reports if r.get("pack_id") in STATES_CONFIG]
    adj_states: Dict[str, Dict[str, Any]] = {r["pack_id"]: {} for r in state_reps}
    pairs_out: List[Dict[str, Any]] = []

    opened: List[Tuple[str, Dict[str, Any], MappedGraphPack]] = []
    try:
        for r in state_reps:
            sid = r["pack_id"]
            cfg = STATES_CONFIG[sid]
            r_p = os.path.join(cfg.output_dir, cfg.roads_filename)
            s_p = os.path.join(cfg.output_dir, cfg.spatial_filename)
            if os.path.isfile(r_p) and os.path.isfile(s_p):
                opened.append((sid, r, MappedGraphPack(sid, r_p, s_p)))

        for i in range(len(opened)):
            sa, ra, pa = opened[i]
            lats_a = pa.nodes["lat"]
            lngs_a = pa.nodes["lng"]
            oids_a = pa.nodes["osm_id"]
            for j in range(i + 1, len(opened)):
                sb, rb, pb = opened[j]
                ov_min_la = max(pa.min_lat, pb.min_lat) - 0.03
                ov_max_la = min(pa.max_lat, pb.max_lat) + 0.03
                ov_min_ln = max(pa.min_lng, pb.min_lng) - 0.03
                ov_max_ln = min(pa.max_lng, pb.max_lng) + 0.03
                if ov_min_la > ov_max_la or ov_min_ln > ov_max_ln:
                    continue

                lats_b = pb.nodes["lat"]
                lngs_b = pb.nodes["lng"]
                oids_b = pb.nodes["osm_id"]
                idx_a = np.flatnonzero(
                    (oids_a > 0)
                    & (lats_a >= ov_min_la) & (lats_a <= ov_max_la)
                    & (lngs_a >= ov_min_ln) & (lngs_a <= ov_max_ln)
                )
                idx_b = np.flatnonzero(
                    (oids_b > 0)
                    & (lats_b >= ov_min_la) & (lats_b <= ov_max_la)
                    & (lngs_b >= ov_min_ln) & (lngs_b <= ov_max_ln)
                )
                if len(idx_a) == 0 or len(idx_b) == 0:
                    continue

                common, ia_pos, ib_pos = np.intersect1d(
                    oids_a[idx_a], oids_b[idx_b], assume_unique=False, return_indices=True
                )
                if len(common) == 0:
                    continue

                verified_count = 0
                rejected_coord_mismatch = 0
                max_mismatch_m = 0.0
                samples = []
                for p1, p2 in zip(idx_a[ia_pos].tolist(), idx_b[ib_pos].tolist()):
                    la1, ln1 = float(lats_a[p1]), float(lngs_a[p1])
                    la2, ln2 = float(lats_b[p2]), float(lngs_b[p2])
                    d_m = haversine_meters(la1, ln1, la2, ln2)
                    if d_m <= 15.0:
                        verified_count += 1
                        if d_m > max_mismatch_m:
                            max_mismatch_m = d_m
                        if len(samples) < 5:
                            samples.append({
                                "osm_id": int(oids_a[p1]),
                                "lat": round(la1, 6),
                                "lng": round(ln1, 6),
                                "mismatch_m": round(d_m, 2),
                            })
                    else:
                        rejected_coord_mismatch += 1

                if verified_count > 0:
                    entry = {
                        "shared_osm_nodes": verified_count,
                        "rejected_coord_mismatch": rejected_coord_mismatch,
                        "max_coord_mismatch_m": round(max_mismatch_m, 3),
                        "sample_crossings": samples,
                    }
                    adj_states[sa][sb] = dict(entry)
                    adj_states[sb][sa] = dict(entry)
                    pairs_out.append({"state_a": sa, "state_b": sb, **entry})
    finally:
        for _, _, pk in opened:
            pk.close()

    return {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "built_state_count": len(opened),
        "adjacent_pair_count": len(pairs_out),
        "states": adj_states,
        "pairs": pairs_out,
    }


def check_all_state_sources() -> Dict[str, Any]:
    """Inspect local OSM PBF source readiness across all 28 states without auto-downloading India PBF."""
    rows = []
    ready_count = 0
    for sid in REQUIRED_STATE_IDS:
        cfg = STATES_CONFIG[sid]
        primary = os.path.join(DATA_DIR, cfg.primary_pbf_rel)
        fallback = os.path.join(DATA_DIR, cfg.fallback_pbf_rel)
        status = "missing"
        resolved = None
        if os.path.isfile(primary):
            status = "ready_primary"
            resolved = primary
            ready_count += 1
        elif os.path.isfile(fallback):
            status = "ready_fallback"
            resolved = fallback
            ready_count += 1
        elif os.path.isfile(INDIA_FULL_PBF):
            status = "ready_full_india"
            resolved = INDIA_FULL_PBF
            ready_count += 1
        rows.append({
            "state_id": sid,
            "state_name": cfg.state_name,
            "iso_code": cfg.iso_code,
            "status": status,
            "resolved_pbf": resolved,
            "expected_primary": primary,
            "expected_fallback": fallback,
        })
    return {
        "total_states": len(REQUIRED_STATE_IDS),
        "ready_states": ready_count,
        "missing_states": len(REQUIRED_STATE_IDS) - ready_count,
        "states": rows,
    }


def _detect_pbf_source_version() -> str:
    """Inspect Geofabrik PBF header timestamp / filename for manifest `source_version`."""
    import osmium
    for p in (INDIA_FULL_PBF, os.path.join(ZONES_DIR, "southern-zone-latest.osm.pbf")):
        if os.path.isfile(p):
            try:
                rd = osmium.io.Reader(p)
                hdr = rd.header()
                ts = hdr.get("osmosis_replication_timestamp") or ""
                rd.close()
                if ts:
                    return f"geofabrik-osm-{ts}"
            except Exception:
                pass
            mtime = time.strftime("%Y-%m-%d", time.gmtime(os.path.getmtime(p)))
            return f"geofabrik-osm-{mtime}"
    return "geofabrik-india-osm"


def build_all_packs(
    selected_packs: List[str],
    merge_existing: bool = True,
    *,
    force: bool = False,
    validate_only: bool = False,
    resume_staging: bool = False,
    include_legacy: bool = False,
    github_release_base_url: Optional[str] = None,
    graph_version: str = "3.0.0",
    cross_state_gate: bool = True,
) -> Dict[str, Any]:
    """Compile/revalidate state packs, verify cross-state connectivity, and write state-only manifest."""
    os.makedirs(DIST_DIR, exist_ok=True)
    os.makedirs(STATES_DIST_DIR, exist_ok=True)

    legacy_specs = _build_legacy_pack_specs()

    if "all" in selected_packs:
        target_states = list(REQUIRED_STATE_IDS)
        target_legacy: List[str] = []
    else:
        target_states = []
        target_legacy = []
        for req in selected_packs:
            if req in legacy_specs:
                target_legacy.append(req)
            else:
                cfg = get_state_config(req)
                if cfg.state_id not in target_states:
                    target_states.append(cfg.state_id)

    reports_by_id: Dict[str, Dict[str, Any]] = {}
    skipped_states: List[str] = []
    built_states: List[str] = []

    if merge_existing:
        # Preserve every already-validated state directory on disk
        for sid in REQUIRED_STATE_IDS:
            if sid in target_states:
                continue
            existing_rep = _reconstruct_state_report_if_valid(STATES_CONFIG[sid])
            if existing_rep is not None:
                reports_by_id[sid] = existing_rep

    if include_legacy:
        reports_by_id.update(_load_existing_legacy_reports(DIST_DIR, legacy_specs))

    # Build or revalidate explicitly requested states
    for sid in target_states:
        if validate_only:
            reports_by_id[sid] = revalidate_state_pack(STATES_CONFIG[sid])
            skipped_states.append(sid)
        else:
            rep, skipped = build_state_pack(STATES_CONFIG[sid], force=force, resume_staging=resume_staging)
            reports_by_id[sid] = rep
            if skipped:
                skipped_states.append(sid)
            else:
                built_states.append(sid)

    # Compile explicitly requested legacy packs only if asked by name
    if not validate_only:
        for lid in target_legacy:
            spec = legacy_specs[lid]
            rep = compile_pbf_pack(
                pack_id=spec["pack_id"],
                pbf_paths=spec["pbf_paths"],
                out_dir=DIST_DIR,
                roads_filename=spec["roads_filename"],
                spatial_filename=spec["spatial_filename"],
                highway_whitelist=spec["highway_whitelist"],
                bbox_clip=spec["bbox_clip"],
                cell_size_deg=spec["cell_size_deg"],
                is_backbone=spec["is_backbone"],
                simplify_tolerance_m=spec["simplify_tolerance_m"],
                state_name=spec["state"],
            )
            rep["validated"] = True
            reports_by_id[lid] = rep

    # Preserve deterministic ordering: validated states in REQUIRED_STATE_IDS order, then optional legacy packs
    ordered_reports: List[Dict[str, Any]] = []
    for sid in REQUIRED_STATE_IDS:
        if sid in reports_by_id:
            ordered_reports.append(reports_by_id[sid])
    if include_legacy or target_legacy:
        for lid in ("india_backbone", "south_tn_kl", "north_east"):
            if lid in reports_by_id:
                ordered_reports.append(reports_by_id[lid])

    if not ordered_reports:
        raise RuntimeError("No validated packs available to publish into manifest.json")

    built_state_ids = [sid for sid in REQUIRED_STATE_IDS if sid in reports_by_id]
    unbuilt_state_ids = [sid for sid in REQUIRED_STATE_IDS if sid not in reports_by_id]

    state_adjacency = compute_state_adjacency_index(ordered_reports, DIST_DIR)
    adjacency_path = os.path.join(DIST_DIR, "state_adjacency.json")
    with open(adjacency_path, "w", encoding="utf-8") as af:
        json.dump(state_adjacency, af, indent=2)

    # Integrated state-only cross-state routing gate (no india_backbone!)
    cross_state_report_path = os.path.join(DIST_DIR, "cross_state_validation_report.json")
    cross_state_rep: Optional[Dict[str, Any]] = None
    cross_state_validated: Optional[bool] = None
    if len(built_state_ids) >= 2:
        print(
            f"[build_india_graph] Running integrated cross-state validation over {built_state_ids}...",
            flush=True,
        )
        cross_state_rep = validate_cross_state_connectivity(
            DIST_DIR,
            built_state_ids,
            write_report_path=cross_state_report_path,
        )
        if cross_state_rep.get("routes_tested"):
            cross_state_validated = bool(cross_state_rep.get("validated"))
            if cross_state_gate and not cross_state_validated:
                raise RuntimeError(
                    f"Cross-state validation FAILED; aborting release manifest update! Errors: {cross_state_rep.get('errors')}"
                )

    if "tamil_nadu" in reports_by_id:
        default_ids = ["tamil_nadu"]
    else:
        default_state = next(
            (sid for sid in built_state_ids if STATES_CONFIG[sid].default_download),
            None,
        )
        default_ids = [default_state] if default_state else [ordered_reports[0]["pack_id"]]

    gh_base = (
        github_release_base_url
        or os.environ.get("ARRAIVO_GITHUB_RELEASE_BASE_URL")
        or os.environ.get("ARRAIVO_R2_PUBLIC_BASE_URL")
    )
    source_ver = _detect_pbf_source_version()
    ut_strategy_map = {uid: UNION_TERRITORIES_CONFIG[uid].to_dict() for uid in REQUIRED_UT_IDS}

    manifest_path, meta_path = write_manifest_and_metadata(
        DIST_DIR,
        ordered_reports,
        default_pack_ids=default_ids,
        graph_version=graph_version,
        github_release_base_url=gh_base,
        unbuilt_state_ids=unbuilt_state_ids,
        state_adjacency=state_adjacency,
        source_version=source_ver,
        union_territories=ut_strategy_map,
        cross_state_validated=cross_state_validated,
    )

    with open(manifest_path, "r", encoding="utf-8") as mf:
        manifest_data = json.load(mf)
    release_assets_path = os.path.join(DIST_DIR, "release_assets.json")
    with open(release_assets_path, "w", encoding="utf-8") as rf:
        json.dump(
            {
                "graph_version": manifest_data.get("graph_version"),
                "source_version": source_ver,
                "state_only_architecture": manifest_data.get("state_only_architecture"),
                "created_at_utc": manifest_data.get("created_at_utc"),
                "release_base_url": gh_base,
                "assets": manifest_data.get("release_assets", []),
            },
            rf,
            indent=2,
        )

    print(
        f"\n[build_india_graph] Wrote manifest={manifest_path}, metadata={meta_path}, "
        f"release_assets={release_assets_path}, state_adjacency={adjacency_path} "
        f"(built={built_states}, skipped={skipped_states}, adj_pairs={state_adjacency['adjacent_pair_count']}, "
        f"cross_state_validated={cross_state_validated}, published={[r['pack_id'] for r in ordered_reports]}, unbuilt_states={len(unbuilt_state_ids)})",
        flush=True,
    )
    return {
        "manifest_path": manifest_path,
        "metadata_path": meta_path,
        "release_assets_path": release_assets_path,
        "state_adjacency_path": adjacency_path,
        "cross_state_validation_report_path": cross_state_report_path if cross_state_rep else None,
        "cross_state_validation": cross_state_rep,
        "state_adjacency": state_adjacency,
        "built_states": built_states,
        "skipped_states": skipped_states,
        "published_packs": [r["pack_id"] for r in ordered_reports],
        "default_pack_ids": default_ids,
        "unbuilt_state_ids": unbuilt_state_ids,
        "packs": ordered_reports,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build and validate 28 Indian state offline road graph packages (incremental)"
    )
    parser.add_argument(
        "--packs",
        nargs="+",
        default=["tamil_nadu"],
        help="State IDs (e.g. tamil_nadu kerala karnataka), 'all', or legacy pack IDs",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Recompile target states even when existing binaries + validation_report.json are intact",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Re-run state + cross-state validation & refresh manifest/checksums without rebuilding .bin files",
    )
    parser.add_argument(
        "--resume-staging",
        action="store_true",
        help="Reuse existing `.staging` binaries, run full validation gates, and promote if valid",
    )
    parser.add_argument(
        "--clean-manifest",
        action="store_true",
        help="Do not merge previously built state directories outside --packs",
    )
    parser.add_argument(
        "--include-legacy",
        action="store_true",
        help="Optionally include legacy root packs in manifest.json (excluded from state-only release manifest by default)",
    )
    parser.add_argument(
        "--github-release-base-url",
        "--release-base-url",
        dest="release_base_url",
        default=None,
        help="Optional GitHub Releases or Cloudflare R2 base URL",
    )
    parser.add_argument(
        "--graph-version",
        default="3.0.0",
        help="Graph manifest semantic version (default: 3.0.0)",
    )
    parser.add_argument(
        "--check-sources",
        action="store_true",
        help="Verify local PBF availability across all 28 configured states without building",
    )
    args = parser.parse_args()

    if args.check_sources:
        rep = check_all_state_sources()
        print(json.dumps(rep, indent=2))
        return

    t0 = time.time()
    build_all_packs(
        args.packs,
        merge_existing=not args.clean_manifest,
        force=args.force,
        validate_only=args.validate_only,
        resume_staging=args.resume_staging,
        include_legacy=args.include_legacy,
        github_release_base_url=args.release_base_url,
        graph_version=args.graph_version,
    )
    print(f"[build_india_graph] Finished in {time.time() - t0:.2f}s", flush=True)


if __name__ == "__main__":
    main()
