"""Fast C++-filtered audit and road-only PBF extraction for Geofabrik India OSM data.

Uses pyosmium FileProcessor + KeyFilter + IdTracker (pure C++ node-reference tracking)
with progress logging so Pass 1 + Pass 2 execute rapidly within tight RAM.
"""

import argparse
import json
import os
import time
from collections import Counter

import osmium


DRIVABLE_HIGHWAYS = {
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
    "unclassified",
    "residential",
    "living_street",
    "service",
    "road",
}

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

INDIA_ZONES = {
    "south": (6.5, 72.5, 20.3, 85.2),
    "west": (15.4, 68.0, 24.9, 81.3),
    "central": (17.5, 73.8, 26.9, 84.6),
    "north": (23.0, 69.5, 37.3, 81.3),
    "east": (17.6, 80.0, 28.6, 89.9),
    "north_east": (21.8, 87.4, 29.6, 97.6),
}


def is_routable_way(tags) -> tuple:
    hw = tags.get("highway")
    if hw not in DRIVABLE_HIGHWAYS:
        return False, None
    access = tags.get("motor_vehicle") or tags.get("vehicle") or tags.get("access")
    if access in EXCLUDED_ACCESS:
        return False, None
    if hw == "service":
        svc = tags.get("service", "")
        if svc in EXCLUDED_SERVICE:
            return False, None
    return True, hw


def main():
    parser = argparse.ArgumentParser(description="Audit OSM PBF & extract routable India road PBF")
    default_data_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "data",
    )
    parser.add_argument("--pbf", default=os.path.join(default_data_dir, "india-latest.osm.pbf"))
    parser.add_argument("--roads-pbf", default=os.path.join(default_data_dir, "india-roads-only.osm.pbf"))
    parser.add_argument("--skip-extract", action="store_true")
    parser.add_argument("--with-zones", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    if not os.path.exists(args.pbf):
        raise FileNotFoundError(f"PBF not found: {args.pbf}")

    print(f"[Pass 1] Scanning {args.pbf}...", flush=True)
    t0 = time.time()
    hw_counts = Counter()
    hw_ref_counts = Counter()
    excluded_service_counts = Counter()
    total_ways = 0
    total_refs = 0
    backbone_ways = 0
    backbone_refs = 0
    estimated_directed_edges = 0
    scanned = 0

    routable_tracker = osmium.IdTracker()

    kf = osmium.filter.KeyFilter("highway")
    for w in osmium.FileProcessor(args.pbf, osmium.osm.WAY).with_filter(kf):
        scanned += 1
        if scanned % 2000000 == 0:
            print(f"[Pass 1] Scanned {scanned:,} highway ways ({total_ways:,} routable) in {time.time()-t0:.1f}s", flush=True)

        n_refs = len(w.nodes)
        if n_refs < 2:
            continue
        hw_tag = w.tags.get("highway")
        if hw_tag == "service":
            svc = w.tags.get("service", "")
            if svc in EXCLUDED_SERVICE:
                excluded_service_counts[svc or "untagged"] += 1
                continue

        ok, hw = is_routable_way(w.tags)
        if not ok:
            continue

        total_ways += 1
        total_refs += n_refs
        hw_counts[hw] += 1
        hw_ref_counts[hw] += n_refs

        oneway_val = w.tags.get("oneway", "")
        is_oneway = (
            oneway_val in ("yes", "1", "true", "-1")
            or hw in ("motorway", "motorway_link")
            or w.tags.get("junction") == "roundabout"
        )
        estimated_directed_edges += 1 if is_oneway else 2

        if hw in BACKBONE_HIGHWAYS:
            backbone_ways += 1
            backbone_refs += n_refs

        routable_tracker.add_way(w.id)
        routable_tracker.add_references(w)

    pass1_sec = time.time() - t0
    unique_road_nodes = len(routable_tracker.node_ids())
    print(f"[Pass 1] Done in {pass1_sec:.1f}s: {total_ways:,} routable ways, {unique_road_nodes:,} unique road nodes", flush=True)

    est_graph_nodes = max(total_ways, int(unique_road_nodes * 0.25))
    est_graph_edges = int(estimated_directed_edges * 1.45)
    est_geom_pts = total_refs + total_ways
    full_india_bin_bytes = est_graph_nodes * 20 + est_graph_edges * 24 + est_geom_pts * 8

    report = {
        "pbf_path": args.pbf,
        "pbf_size_mb": round(os.path.getsize(args.pbf) / (1024 * 1024), 2),
        "pass1_sec": round(pass1_sec, 2),
        "total_highway_ways_scanned": scanned,
        "total_routable_ways": total_ways,
        "total_way_node_refs": total_refs,
        "unique_routable_osm_nodes": unique_road_nodes,
        "backbone_ways": backbone_ways,
        "backbone_node_refs": backbone_refs,
        "highway_counts": dict(hw_counts.most_common()),
        "highway_ref_counts": dict(hw_ref_counts.most_common()),
        "excluded_service_counts": dict(excluded_service_counts),
        "est_full_india_roads_bin_mb": round(full_india_bin_bytes / (1024 * 1024), 1),
        "est_backbone_bin_mb": round((backbone_ways * 2 * 24 + backbone_refs * 8 + backbone_ways * 20) / (1024 * 1024), 1),
    }

    if not args.skip_extract:
        print(f"[Pass 2] Extracting routable road PBF to {args.roads_pbf}...", flush=True)
        t1 = time.time()
        written = 0
        with osmium.SimpleWriter(args.roads_pbf, overwrite=True) as writer:
            fp = osmium.FileProcessor(args.pbf, osmium.osm.NODE | osmium.osm.WAY).with_filter(
                routable_tracker.id_filter()
            )
            for obj in fp:
                writer.add(obj)
                written += 1
                if written % 10000000 == 0:
                    print(f"[Pass 2] Written {written:,} OSM objects in {time.time()-t1:.1f}s", flush=True)
        report["extract_roads_pbf_sec"] = round(time.time() - t1, 2)
        report["roads_only_pbf"] = args.roads_pbf
        report["roads_only_pbf_mb"] = round(os.path.getsize(args.roads_pbf) / (1024 * 1024), 2)
        print(f"[Pass 2] Done in {report['extract_roads_pbf_sec']}s: {report['roads_only_pbf_mb']} MB", flush=True)

    if args.with_zones and os.path.exists(args.roads_pbf):
        print(f"[Pass 3] Computing zone stats from {args.roads_pbf}...", flush=True)
        t2 = time.time()
        zone_ways = Counter()
        zone_refs = Counter()
        zone_backbone_ways = Counter()
        outside_ways = 0

        for w in osmium.FileProcessor(args.roads_pbf, osmium.osm.WAY).with_locations("sparse_mem_array"):
            hw = w.tags.get("highway")
            lat = None
            lng = None
            for nd in w.nodes:
                if nd.location.valid():
                    lat = nd.location.lat
                    lng = nd.location.lon
                    break
            if lat is None:
                continue
            matched = False
            n_refs = len(w.nodes)
            for z, (min_lat, min_lng, max_lat, max_lng) in INDIA_ZONES.items():
                if min_lat <= lat <= max_lat and min_lng <= lng <= max_lng:
                    zone_ways[z] += 1
                    zone_refs[z] += n_refs
                    if hw in BACKBONE_HIGHWAYS:
                        zone_backbone_ways[z] += 1
                    matched = True
            if not matched:
                outside_ways += 1

        report["pass3_zones_sec"] = round(time.time() - t2, 2)
        report["zone_ways"] = dict(zone_ways)
        report["zone_refs"] = dict(zone_refs)
        report["zone_backbone_ways"] = dict(zone_backbone_ways)
        report["outside_zones_ways"] = outside_ways
        report["est_zone_roads_bin_mb"] = {
            z: round((zone_ways[z] * 1.4 * 24 + zone_refs[z] * 1.2 * 8 + zone_ways[z] * 0.9 * 20) / (1024 * 1024), 1)
            for z in INDIA_ZONES
        }

    out_text = json.dumps(report, indent=2)
    print(out_text, flush=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out_text)


if __name__ == "__main__":
    main()
