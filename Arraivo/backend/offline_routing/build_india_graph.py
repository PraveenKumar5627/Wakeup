"""Real OpenStreetMap India Road Graph & Spatial Index Builder for Arraivo.

Builds verified ARVG v2 + ARVS v2 binary road graph packs from official Geofabrik
India OSM PBF datasets into backend/offline_routing/dist/ without any synthetic
nodes, fake interpolated curves, or placeholder city hubs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Dict, List

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

from osm_graph_compiler import (
    BACKBONE_HIGHWAYS,
    compile_pbf_pack,
    write_manifest_and_metadata,
)


PROJECT_ROOT = os.path.dirname(os.path.dirname(THIS_DIR))
ZONES_DIR = os.path.join(PROJECT_ROOT, "data", "zones")
DIST_DIR = os.path.join(THIS_DIR, "dist")


def get_zone_pbf(filename: str) -> str:
    p = os.path.join(ZONES_DIR, filename)
    if not os.path.isfile(p):
        raise FileNotFoundError(
            f"Missing Geofabrik zone PBF: {p}. Run download_pbf.py first."
        )
    return p


def build_all_packs(selected_packs: List[str], merge_existing: bool = True) -> Dict:
    t0 = time.time()
    os.makedirs(DIST_DIR, exist_ok=True)

    zone_files = {
        "north_east": get_zone_pbf("north-eastern-zone-latest.osm.pbf"),
        "west": get_zone_pbf("western-zone-latest.osm.pbf"),
        "north": get_zone_pbf("northern-zone-latest.osm.pbf"),
        "east": get_zone_pbf("eastern-zone-latest.osm.pbf"),
        "central": get_zone_pbf("central-zone-latest.osm.pbf"),
        "south": get_zone_pbf("southern-zone-latest.osm.pbf"),
    }

    pack_specs = {
        "india_backbone": {
            "pbf_paths": [
                zone_files["south"],
                zone_files["west"],
                zone_files["north"],
                zone_files["central"],
                zone_files["east"],
                zone_files["north_east"],
            ],
            "roads_filename": "india_backbone_roads.bin",
            "spatial_filename": "india_backbone_spatial.bin",
            "highway_whitelist": BACKBONE_HIGHWAYS,
            "bbox_clip": None,
            "cell_size_deg": 0.05,
            "is_backbone": True,
            "simplify_tolerance_m": 2.5,
        },
        "south_tn_kl": {
            "pbf_paths": [zone_files["south"]],
            "roads_filename": "india_south_tn_kl_roads.bin",
            "spatial_filename": "india_south_tn_kl_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": (6.5, 72.5, 13.8, 81.5),  # TN, KL, Puducherry, Bengaluru, Mysuru
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.0,
        },
        "south_ka_ap_ts": {
            "pbf_paths": [zone_files["south"]],
            "roads_filename": "india_south_ka_ap_ts_roads.bin",
            "spatial_filename": "india_south_ka_ap_ts_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": (11.8, 72.5, 20.3, 85.2),  # Bengaluru overlap, North KA, Goa, AP, TS
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.0,
        },
        "west": {
            "pbf_paths": [zone_files["west"]],
            "roads_filename": "india_west_roads.bin",
            "spatial_filename": "india_west_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": None,
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.5,
        },
        "north": {
            "pbf_paths": [zone_files["north"]],
            "roads_filename": "india_north_roads.bin",
            "spatial_filename": "india_north_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": None,
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.5,
        },
        "east": {
            "pbf_paths": [zone_files["east"]],
            "roads_filename": "india_east_roads.bin",
            "spatial_filename": "india_east_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": None,
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.5,
        },
        "central": {
            "pbf_paths": [zone_files["central"]],
            "roads_filename": "india_central_roads.bin",
            "spatial_filename": "india_central_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": None,
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.5,
        },
        "north_east": {
            "pbf_paths": [zone_files["north_east"]],
            "roads_filename": "india_north_east_roads.bin",
            "spatial_filename": "india_north_east_spatial.bin",
            "highway_whitelist": None,
            "bbox_clip": None,
            "cell_size_deg": 0.008,
            "is_backbone": False,
            "simplify_tolerance_m": 2.0,
        },
    }

    if "all" in selected_packs:
        targets = list(pack_specs.keys())
    else:
        targets = selected_packs

    merged_reports_by_id: Dict[str, Dict] = {}
    existing_meta_path = os.path.join(DIST_DIR, "metadata.json")
    if merge_existing and os.path.isfile(existing_meta_path):
        try:
            with open(existing_meta_path, "r", encoding="utf-8") as mf:
                existing_meta = json.load(mf)
            for pid_existing, rep_existing in existing_meta.get("packs", {}).items():
                files_info = rep_existing.get("files", {})
                r_fn = files_info.get("roads", {}).get("filename", "")
                s_fn = files_info.get("spatial", {}).get("filename", "")
                if r_fn and s_fn and os.path.isfile(os.path.join(DIST_DIR, r_fn)) and os.path.isfile(os.path.join(DIST_DIR, s_fn)):
                    merged_reports_by_id[pid_existing] = rep_existing
        except Exception:
            pass

    reports = []
    for pid in targets:
        if pid not in pack_specs:
            raise ValueError(f"Unknown pack '{pid}'. Valid: {list(pack_specs.keys())}")
        spec = pack_specs[pid]
        rep = compile_pbf_pack(pack_id=pid, out_dir=DIST_DIR, **spec)
        merged_reports_by_id[pid] = rep
        reports.append(rep)

    ordered_reports = [merged_reports_by_id[pid] for pid in pack_specs if pid in merged_reports_by_id]
    for pid, rep in merged_reports_by_id.items():
        if pid not in pack_specs:
            ordered_reports.append(rep)

    # First-launch defaults: All-India Backbone + TN/KL/BLR detailed regional pack
    default_ids = [pid for pid in ("india_backbone", "south_tn_kl") if pid in merged_reports_by_id]
    if not default_ids and ordered_reports:
        default_ids = [ordered_reports[0]["pack_id"]]

    manifest_path, meta_path = write_manifest_and_metadata(
        DIST_DIR, ordered_reports, default_pack_ids=default_ids, graph_version="2.0.0-osm-india"
    )
    print(f"\n[BUILD COMPLETE] {len(reports)} built ({len(ordered_reports)} total in manifest) in {time.time() - t0:.1f}s")
    print(f"  Manifest: {manifest_path}")
    print(f"  Metadata: {meta_path}")
    return {"manifest_path": manifest_path, "meta_path": meta_path, "packs": ordered_reports}


def main():
    parser = argparse.ArgumentParser(description="Build genuine OSM India road graph packs")
    parser.add_argument(
        "--packs",
        nargs="+",
        default=["all"],
        help="Pack IDs to compile or 'all'",
    )
    parser.add_argument(
        "--clean-manifest",
        action="store_true",
        help="Rebuild manifest from only selected packs instead of merging existing packs",
    )
    args = parser.parse_args()
    build_all_packs(args.packs, merge_existing=not args.clean_manifest)


if __name__ == "__main__":
    main()
