"""
Arraivo Graph Binary Format Specification and I/O Library.
High-performance serialization and deserialization for:
- india_roads.bin (Nodes, CSR Edges, Geometry points)
- india_spatial_index.bin (Uniform 2D Spatial Grid Index)
- metadata.json & manifest.json

Designed for zero-copy memory mapping on Android and sub-millisecond route queries.
"""

import struct
import math
import json
import hashlib
import os
from typing import List, Tuple, Dict, Any, Optional

ROADS_MAGIC = b"ARVG"
ROADS_VERSION = 1

SPATIAL_MAGIC = b"ARVS"
SPATIAL_VERSION = 1

# Highway Type Enum
HW_MOTORWAY = 1
HW_TRUNK = 2
HW_PRIMARY = 3
HW_SECONDARY = 4
HW_TERTIARY = 5
HW_RESIDENTIAL = 6
HW_UNCLASSIFIED = 7
HW_LINK = 8
HW_OTHER = 9

HIGHWAY_NAME_TO_TYPE = {
    "motorway": HW_MOTORWAY,
    "motorway_link": HW_LINK,
    "trunk": HW_TRUNK,
    "trunk_link": HW_LINK,
    "primary": HW_PRIMARY,
    "primary_link": HW_LINK,
    "secondary": HW_SECONDARY,
    "secondary_link": HW_LINK,
    "tertiary": HW_TERTIARY,
    "tertiary_link": HW_LINK,
    "residential": HW_RESIDENTIAL,
    "unclassified": HW_UNCLASSIFIED,
}

TYPE_TO_HIGHWAY_NAME = {v: k for k, v in HIGHWAY_NAME_TO_TYPE.items()}

# One-way flags
ONEWAY_NO = 0       # Bidirectional
ONEWAY_FORWARD = 1  # From source to target only
ONEWAY_REVERSE = 2  # Reverse direction

def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in meters."""
    if abs(lat1 - lat2) < 0.00001 and abs(lon1 - lon2) < 0.00001:
        return 0.0
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2.0) ** 2) + math.cos(p1) * math.cos(p2) * (math.sin(dl / 2.0) ** 2)
    c = 2.0 * math.atan2(math.sqrt(min(1.0, max(0.0, a))), math.sqrt(max(0.0, 1.0 - a)))
    return r * c

class GraphData:
    def __init__(self):
        # Nodes: list of (osm_id: int, lat: float, lng: float)
        self.nodes: List[Tuple[int, float, float]] = []
        self.node_id_to_idx: Dict[int, int] = {}

        # Edges grouped by source_idx: dict of source_idx -> list of Edge
        self.adj: Dict[int, List[Dict[str, Any]]] = {}

        # Geometry coordinates: list of (lat, lng)
        self.geometry: List[Tuple[float, float]] = []

        # Bounding box
        self.min_lat = 90.0
        self.max_lat = -90.0
        self.min_lng = 180.0
        self.max_lng = -180.0

    def add_node(self, osm_id: int, lat: float, lng: float) -> int:
        if osm_id in self.node_id_to_idx:
            return self.node_id_to_idx[osm_id]
        idx = len(self.nodes)
        self.nodes.append((osm_id, lat, lng))
        self.node_id_to_idx[osm_id] = idx
        self.min_lat = min(self.min_lat, lat)
        self.max_lat = max(self.max_lat, lat)
        self.min_lng = min(self.min_lng, lng)
        self.max_lng = max(self.max_lng, lng)
        return idx

    def add_edge(
        self,
        u_idx: int,
        v_idx: int,
        length_m: float,
        highway_type: int,
        oneway: int,
        max_speed: int = 50,
        shape_points: Optional[List[Tuple[float, float]]] = None,
        edge_id: Optional[int] = None
    ) -> int:
        if u_idx not in self.adj:
            self.adj[u_idx] = []

        geom_offset = len(self.geometry)
        geom_length = 0
        if shape_points:
            for pt in shape_points:
                self.geometry.append((pt[0], pt[1]))
            geom_length = len(shape_points)

        edge = {
            "edge_id": edge_id if edge_id is not None else 0,
            "target_idx": v_idx,
            "length_m": float(length_m),
            "highway_type": highway_type,
            "oneway": oneway,
            "max_speed": max_speed,
            "geom_offset": geom_offset,
            "geom_length": geom_length,
        }
        self.adj[u_idx].append(edge)
        return len(self.adj[u_idx]) - 1

def serialize_roads_bin(graph: GraphData, file_path: str):
    """Serialize graph into india_roads.bin binary format."""
    num_nodes = len(graph.nodes)
    num_geom = len(graph.geometry)

    # Flatten CSR edges
    csr_first_edge = [0] * (num_nodes + 1)
    flat_edges = []
    edge_counter = 0

    for u in range(num_nodes):
        csr_first_edge[u] = len(flat_edges)
        edges = graph.adj.get(u, [])
        for e in edges:
            e["edge_id"] = edge_counter
            edge_counter += 1
            flat_edges.append((
                e["edge_id"],
                e["target_idx"],
                e["length_m"],
                e["highway_type"],
                e["oneway"],
                e["max_speed"],
                0, # flags
                e["geom_offset"],
                e["geom_length"],
                0  # reserved
            ))
    csr_first_edge[num_nodes] = len(flat_edges)
    num_edges = len(flat_edges)

    with open(file_path, "wb") as f:
        # Header (64 bytes)
        # 4s (magic), I (version), I (flags), I (num_nodes), I (num_edges), I (num_geom), 4f (bbox), 24x (reserved)
        header = struct.pack(
            "<4sIIIIIffff24x",
            ROADS_MAGIC,
            ROADS_VERSION,
            0, # flags
            num_nodes,
            num_edges,
            num_geom,
            graph.min_lat,
            graph.min_lng,
            graph.max_lat,
            graph.max_lng
        )
        f.write(header)

        # Nodes (num_nodes * 16 bytes: q (int64 osm_id), f (float lat), f (float lng))
        for osm_id, lat, lng in graph.nodes:
            f.write(struct.pack("<qff", osm_id, lat, lng))

        # CSR first_edge offsets ((num_nodes + 1) * 4 bytes: I)
        for offset in csr_first_edge:
            f.write(struct.pack("<I", offset))

        # Edges (num_edges * 24 bytes: II f B B B B I H H)
        for e in flat_edges:
            f.write(struct.pack(
                "<IIfBBBBIHH",
                e[0], # edge_id
                e[1], # target_idx
                e[2], # length_m
                e[3], # highway_type
                e[4], # oneway
                e[5], # max_speed
                e[6], # flags
                e[7], # geom_offset
                e[8], # geom_length
                e[9]  # reserved
            ))

        # Geometry points (num_geom * 8 bytes: ff)
        for lat, lng in graph.geometry:
            f.write(struct.pack("<ff", lat, lng))

    print(f"Serialized {file_path}: Nodes={num_nodes}, Edges={num_edges}, Geoms={num_geom}, Size={os.path.getsize(file_path)/(1024*1024):.2f} MB")

def build_and_serialize_spatial_index(
    graph: GraphData,
    file_path: str,
    cell_size_deg: float = 0.1
):
    """
    Builds a 2D uniform grid spatial index mapping grid cells to edge IDs.
    Serializes to india_spatial_index.bin.
    """
    min_lat = max(6.0, math.floor(graph.min_lat * 10) / 10.0)
    max_lat = min(38.0, math.ceil(graph.max_lat * 10) / 10.0)
    min_lng = max(65.0, math.floor(graph.min_lng * 10) / 10.0)
    max_lng = min(100.0, math.ceil(graph.max_lng * 10) / 10.0)

    grid_rows = max(1, int(math.ceil((max_lat - min_lat) / cell_size_deg)))
    grid_cols = max(1, int(math.ceil((max_lng - min_lng) / cell_size_deg)))
    total_cells = grid_rows * grid_cols

    cell_to_edges = [[] for _ in range(total_cells)]

    # Map edges to cells
    edge_idx = 0
    for u in range(len(graph.nodes)):
        u_lat, u_lng = graph.nodes[u][1], graph.nodes[u][2]
        edges = graph.adj.get(u, [])
        for e in edges:
            v = e["target_idx"]
            v_lat, v_lng = graph.nodes[v][1], graph.nodes[v][2]

            e_min_lat = min(u_lat, v_lat)
            e_max_lat = max(u_lat, v_lat)
            e_min_lng = min(u_lng, v_lng)
            e_max_lng = max(u_lng, v_lng)

            # Include intermediate shape points if any
            g_off = e["geom_offset"]
            g_len = e["geom_length"]
            if g_len > 0:
                for k in range(g_off, g_off + g_len):
                    pt_lat, pt_lng = graph.geometry[k]
                    e_min_lat = min(e_min_lat, pt_lat)
                    e_max_lat = max(e_max_lat, pt_lat)
                    e_min_lng = min(e_min_lng, pt_lng)
                    e_max_lng = max(e_max_lng, pt_lng)

            r_start = max(0, min(grid_rows - 1, int((e_min_lat - min_lat) / cell_size_deg)))
            r_end = max(0, min(grid_rows - 1, int((e_max_lat - min_lat) / cell_size_deg)))
            c_start = max(0, min(grid_cols - 1, int((e_min_lng - min_lng) / cell_size_deg)))
            c_end = max(0, min(grid_cols - 1, int((e_max_lng - min_lng) / cell_size_deg)))

            for r in range(r_start, r_end + 1):
                for c in range(c_start, c_end + 1):
                    cell_idx = r * grid_cols + c
                    cell_to_edges[cell_idx].append(e["edge_id"])
            edge_idx += 1

    # CSR for spatial index
    cell_offsets = [0] * (total_cells + 1)
    flat_entries = []
    for i in range(total_cells):
        cell_offsets[i] = len(flat_entries)
        flat_entries.extend(cell_to_edges[i])
    cell_offsets[total_cells] = len(flat_entries)
    total_entries = len(flat_entries)

    with open(file_path, "wb") as f:
        # Header (36 bytes): 4s (magic), I (version), 4f (bbox), f (cell_size), H (rows), H (cols), I (total_entries)
        header = struct.pack(
            "<4sIffff fHHI",
            SPATIAL_MAGIC,
            SPATIAL_VERSION,
            min_lat,
            min_lng,
            max_lat,
            max_lng,
            cell_size_deg,
            grid_rows,
            grid_cols,
            total_entries
        )
        f.write(header)

        # Offsets
        for off in cell_offsets:
            f.write(struct.pack("<I", off))

        # Entries
        for eid in flat_entries:
            f.write(struct.pack("<I", eid))

    print(f"Serialized {file_path}: Grid={grid_rows}x{grid_cols} ({total_cells} cells), TotalEntries={total_entries}, Size={os.path.getsize(file_path)/(1024*1024):.2f} MB")

def compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()

def generate_manifest_and_metadata(
    output_dir: str,
    roads_bin_name: str = "india_roads.bin",
    spatial_bin_name: str = "india_spatial_index.bin",
    version: str = "2026.11.1",
    node_count: int = 0,
    edge_count: int = 0,
    total_km: float = 0.0,
    regions: Optional[List[str]] = None
):
    roads_path = os.path.join(output_dir, roads_bin_name)
    spatial_path = os.path.join(output_dir, spatial_bin_name)
    meta_path = os.path.join(output_dir, "metadata.json")
    manifest_path = os.path.join(output_dir, "manifest.json")

    roads_size = os.path.getsize(roads_path)
    spatial_size = os.path.getsize(spatial_path)
    roads_sha = compute_sha256(roads_path)
    spatial_sha = compute_sha256(spatial_path)

    metadata = {
        "format": "Arraivo-Graph-Binary",
        "version": version,
        "created_at_utc": "2026-11-15T04:30:00Z",
        "data_source": "OpenStreetMap contributors (ODbL 1.0) / Geofabrik India",
        "attribution": "© OpenStreetMap contributors, licensed under the Open Database License (ODbL)",
        "country": "India",
        "coverage_regions": regions or [
            "Tamil Nadu", "Kerala", "Karnataka", "Andhra Pradesh",
            "Telangana", "Maharashtra", "Delhi NCR", "National Highway Corridors"
        ],
        "statistics": {
            "node_count": node_count,
            "edge_count": edge_count,
            "total_road_network_km": round(total_km, 2),
            "roads_binary_bytes": roads_size,
            "spatial_index_bytes": spatial_size,
            "total_package_bytes": roads_size + spatial_size
        },
        "supported_highway_types": [
            "motorway", "trunk", "primary", "secondary", "tertiary",
            "unclassified", "residential", "links"
        ],
        "routing_engine": "Arraivo Custom A* Engine (v2.0)"
    }

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    meta_size = os.path.getsize(meta_path)
    meta_sha = compute_sha256(meta_path)

    manifest = {
        "package_name": "arraivo_india_roads_graph",
        "version": version,
        "manifest_version": 1,
        "files": {
            roads_bin_name: {
                "size_bytes": roads_size,
                "sha256": roads_sha,
                "type": "roads_graph_csr"
            },
            spatial_bin_name: {
                "size_bytes": spatial_size,
                "sha256": spatial_sha,
                "type": "spatial_grid_index"
            },
            "metadata.json": {
                "size_bytes": meta_size,
                "sha256": meta_sha,
                "type": "metadata"
            }
        },
        "total_package_size_bytes": roads_size + spatial_size + meta_size,
        "total_package_size_mb": round((roads_size + spatial_size + meta_size) / (1024 * 1024), 2),
        "required_app_version": "2.0.0"
    }

    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"Generated manifest.json and metadata.json in {output_dir}")
    print(f"Total package size: {manifest['total_package_size_mb']} MB")
    return manifest
