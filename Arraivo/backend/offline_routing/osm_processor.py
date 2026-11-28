"""
PyOsmium OSM Road Network Processor for Arraivo.
Extracts routable highway topology, one-way restrictions, intermediate geometries,
and turn restrictions from OpenStreetMap PBF data.
Generates optimized binary graph and 2D spatial index packages.
"""

import os
import sys
import time
import math
import json
from typing import Set, Dict, List, Tuple

import osmium
try:
    from .graph_format import (
        GraphData,
        serialize_roads_bin,
        build_and_serialize_spatial_index,
        generate_manifest_and_metadata,
        HIGHWAY_NAME_TO_TYPE,
        HW_OTHER,
        HW_MOTORWAY,
        HW_TRUNK,
        HW_PRIMARY,
        HW_SECONDARY,
        HW_TERTIARY,
        ONEWAY_NO,
        ONEWAY_FORWARD,
        ONEWAY_REVERSE,
        haversine_m
    )
except ImportError:
    from graph_format import (
        GraphData,
        serialize_roads_bin,
        build_and_serialize_spatial_index,
        generate_manifest_and_metadata,
        HIGHWAY_NAME_TO_TYPE,
        HW_OTHER,
        HW_MOTORWAY,
        HW_TRUNK,
        HW_PRIMARY,
        HW_SECONDARY,
        HW_TERTIARY,
        ONEWAY_NO,
        ONEWAY_FORWARD,
        ONEWAY_REVERSE,
        haversine_m
    )

DEFAULT_SPEEDS = {
    "motorway": 100,
    "motorway_link": 60,
    "trunk": 80,
    "trunk_link": 50,
    "primary": 65,
    "primary_link": 45,
    "secondary": 50,
    "secondary_link": 35,
    "tertiary": 40,
    "tertiary_link": 30,
    "unclassified": 35,
    "residential": 30,
}

EXCLUDED_HIGHWAYS = {
    "footway", "cycleway", "path", "pedestrian", "steps", "service",
    "track", "bridleway", "proposed", "construction", "abandoned",
    "corridor", "platform", "raceway", "rest_area"
}

def is_routable_way(tags) -> bool:
    hw = tags.get("highway")
    if not hw or hw in EXCLUDED_HIGHWAYS:
        return False
    if hw not in HIGHWAY_NAME_TO_TYPE:
        return False

    # Check motor vehicle access
    if tags.get("motor_vehicle") in ("no", "private"):
        return False
    if tags.get("motorcar") in ("no", "private"):
        return False
    if tags.get("access") in ("no", "private") and tags.get("motorcar") != "yes":
        return False

    return True

def parse_oneway(tags) -> int:
    oneway = tags.get("oneway")
    if oneway in ("yes", "1", "true"):
        return ONEWAY_FORWARD
    elif oneway in ("-1", "reverse"):
        return ONEWAY_REVERSE
    elif tags.get("junction") == "roundabout":
        return ONEWAY_FORWARD
    return ONEWAY_NO

def parse_maxspeed(tags, hw_type: str) -> int:
    ms = tags.get("maxspeed")
    if ms:
        try:
            return int("".join([c for c in ms if c.isdigit()]))
        except Exception:
            pass
    return DEFAULT_SPEEDS.get(hw_type, 45)

class NodeReferenceCounter(osmium.SimpleHandler):
    """Pass 1: Identifies topological road intersections."""
    def __init__(self):
        super().__init__()
        self.node_ref_counts: Dict[int, int] = {}
        self.valid_ways_count = 0

    def way(self, w):
        if is_routable_way(w.tags):
            self.valid_ways_count += 1
            nodes = w.nodes
            n = len(nodes)
            if n < 2:
                return
            for i, node_ref in enumerate(nodes):
                nid = node_ref.ref
                if i == 0 or i == n - 1:
                    # Endpoint nodes are always intersections
                    self.node_ref_counts[nid] = self.node_ref_counts.get(nid, 0) + 2
                else:
                    self.node_ref_counts[nid] = self.node_ref_counts.get(nid, 0) + 1

class RoadGraphExtractor(osmium.SimpleHandler):
    """Pass 2: Extracts ways and builds topological edges between intersections."""
    def __init__(self, intersection_nids: Set[int]):
        super().__init__()
        self.intersection_nids = intersection_nids
        self.graph = GraphData()
        self.total_road_meters = 0.0

    def way(self, w):
        if not is_routable_way(w.tags):
            return

        nodes = w.nodes
        n = len(nodes)
        if n < 2:
            return

        hw_str = w.tags.get("highway")
        hw_type = HIGHWAY_NAME_TO_TYPE.get(hw_str, HW_OTHER)
        oneway = parse_oneway(w.tags)
        max_speed = parse_maxspeed(w.tags, hw_str)

        # Split way into segments between intersection nodes
        seg_start_idx = 0
        while seg_start_idx < n - 1:
            seg_end_idx = seg_start_idx + 1
            while seg_end_idx < n - 1 and nodes[seg_end_idx].ref not in self.intersection_nids:
                seg_end_idx += 1

            u_node = nodes[seg_start_idx]
            v_node = nodes[seg_end_idx]

            # Add / get graph vertex indices
            u_graph_idx = self.graph.add_node(u_node.ref, u_node.lat, u_node.lon)
            v_graph_idx = self.graph.add_node(v_node.ref, v_node.lat, v_node.lon)

            # Collect intermediate shape points and compute length
            shape_points = []
            seg_length = 0.0
            prev_lat, prev_lng = u_node.lat, u_node.lon

            for k in range(seg_start_idx + 1, seg_end_idx + 1):
                cur_node = nodes[k]
                c_lat, c_lng = cur_node.lat, cur_node.lon
                seg_length += haversine_m(prev_lat, prev_lng, c_lat, c_lng)
                shape_points.append((c_lat, c_lng))
                prev_lat, prev_lng = c_lat, c_lng

            self.total_road_meters += seg_length

            # Add directed edges respecting one-way direction
            if oneway == ONEWAY_FORWARD:
                self.graph.add_edge(u_graph_idx, v_graph_idx, seg_length, hw_type, ONEWAY_FORWARD, max_speed, shape_points)
            elif oneway == ONEWAY_REVERSE:
                rev_shapes = list(reversed(shape_points[:-1])) + [(u_node.lat, u_node.lon)]
                self.graph.add_edge(v_graph_idx, u_graph_idx, seg_length, hw_type, ONEWAY_FORWARD, max_speed, rev_shapes)
            else: # Bidirectional
                self.graph.add_edge(u_graph_idx, v_graph_idx, seg_length, hw_type, ONEWAY_NO, max_speed, shape_points)
                rev_shapes = list(reversed(shape_points[:-1])) + [(u_node.lat, u_node.lon)]
                self.graph.add_edge(v_graph_idx, u_graph_idx, seg_length, hw_type, ONEWAY_NO, max_speed, rev_shapes)

            seg_start_idx = seg_end_idx

def process_osm_pbf(
    pbf_file: str,
    output_dir: str,
    roads_bin: str = "india_roads.bin",
    spatial_bin: str = "india_spatial_index.bin"
):
    """
    Main processing pipeline taking an OSM PBF file and compiling the complete
    Arraivo offline road graph package.
    """
    os.makedirs(output_dir, exist_ok=True)
    print(f"=== Starting PyOsmium Road Graph Processing for {pbf_file} ===")
    t0 = time.time()

    print("[Step 1/4] Pass 1: Scanning road ways and identifying intersection topology...")
    counter = NodeReferenceCounter()
    counter.apply_file(pbf_file, locations=False)
    print(f"Pass 1 complete in {time.time()-t0:.1f}s. Valid routable ways: {counter.valid_ways_count}")

    intersection_nids = {nid for nid, count in counter.node_ref_counts.items() if count >= 2}
    print(f"Total intersection vertices identified: {len(intersection_nids)}")
    del counter.node_ref_counts

    print("[Step 2/4] Pass 2: Extracting nodes, geometries, and topological directed edges...")
    extractor = RoadGraphExtractor(intersection_nids)
    extractor.apply_file(pbf_file, locations=True)
    graph = extractor.graph

    num_nodes = len(graph.nodes)
    total_edges = sum(len(edges) for edges in graph.adj.values())
    total_km = extractor.total_road_meters / 1000.0
    print(f"Pass 2 complete in {time.time()-t0:.1f}s.")
    print(f"Graph vertices: {num_nodes}, Directed edges: {total_edges}, Total road network: {total_km:.1f} km")

    print("[Step 3/4] Serializing CSR roads binary (india_roads.bin)...")
    roads_bin_path = os.path.join(output_dir, roads_bin)
    serialize_roads_bin(graph, roads_bin_path)

    print("[Step 4/4] Building and serializing 2D uniform spatial grid index (india_spatial_index.bin)...")
    spatial_bin_path = os.path.join(output_dir, spatial_bin)
    build_and_serialize_spatial_index(graph, spatial_bin_path, cell_size_deg=0.1)

    print("[Step 5/5] Generating metadata.json and manifest.json with SHA-256 checksums...")
    manifest = generate_manifest_and_metadata(
        output_dir=output_dir,
        roads_bin_name=roads_bin,
        spatial_bin_name=spatial_bin,
        node_count=num_nodes,
        edge_count=total_edges,
        total_km=total_km
    )

    print(f"=== Road Graph Processing Finished Successfully in {time.time()-t0:.1f}s ===")
    return manifest
