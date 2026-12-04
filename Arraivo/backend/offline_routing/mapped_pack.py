"""Zero-copy NumPy memory-mapped reader for Arraivo ARVG v2 & ARVS v2 binaries.

Mirrors MappedGraphPack.java byte-for-byte so Python FastAPI backend, A* router,
and cross-language verification tests read real regional & backbone packs in <5 ms
with minimal RAM footprint.
"""

from __future__ import annotations

import json
import math
import mmap
import os
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

import numpy as np


_UNPACK_NODE_LL = struct.Struct("<ff").unpack_from
_UNPACK_U32 = struct.Struct("<I").unpack_from
_UNPACK_EDGE_ROUTE = struct.Struct("<IIfBBB").unpack_from
_UNPACK_EDGE_FULL = struct.Struct("<IIfBBBBIH").unpack_from


ROADS_MAGIC = b"ARVG"
SPATIAL_MAGIC = b"ARVS"
SUPPORTED_FORMAT_VERSION = 2

ROADS_HEADER_BYTES = 64
SPATIAL_HEADER_BYTES = 36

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

METERS_PER_DEG_LAT = 111320.0

DEFAULT_SPEED_KMH = {
    1: 100,
    2: 80,
    3: 65,
    4: 55,
    5: 45,
    6: 30,
    7: 35,
    8: 45,
    9: 20,
    10: 20,
    11: 30,
}


@dataclass
class EdgeView:
    edge_idx: int
    edge_id: int
    u_node_idx: int
    v_node_idx: int
    length_m: float
    hw_type: int
    oneway: int
    max_speed_kmh: int


class MappedGraphPack:
    """Memory-mapped reader and spatial index query engine for a single graph pack."""

    def __init__(self, pack_id: str, roads_path: str, spatial_path: str):
        self.pack_id = pack_id
        self.roads_path = roads_path
        self.spatial_path = spatial_path
        self.closed = False

        if not os.path.isfile(roads_path) or not os.path.isfile(spatial_path):
            raise FileNotFoundError(f"Missing binary pack files for '{pack_id}'")

        roads_size = os.path.getsize(roads_path)
        spatial_size = os.path.getsize(spatial_path)
        if roads_size < ROADS_HEADER_BYTES or spatial_size < SPATIAL_HEADER_BYTES:
            raise ValueError(f"Truncated binary header for '{pack_id}'")

        with open(roads_path, "rb") as f:
            rh = f.read(ROADS_HEADER_BYTES)
        magic, ver, flags, num_nodes, num_edges, num_geom, min_lat, min_lng, max_lat, max_lng = struct.unpack(
            "<4sIIIIIffff24x", rh
        )
        if magic != ROADS_MAGIC:
            raise ValueError(f"Invalid roads magic {magic!r}")
        if ver != SUPPORTED_FORMAT_VERSION:
            raise ValueError(f"Unsupported roads format version {ver} (expected {SUPPORTED_FORMAT_VERSION})")
        if num_nodes == 0 or num_edges == 0 or num_geom < 2:
            raise ValueError(f"Invalid node/edge/geom counts: {num_nodes}/{num_edges}/{num_geom}")
        if not (-90.0 <= min_lat <= max_lat <= 90.0 and -180.0 <= min_lng <= max_lng <= 180.0):
            raise ValueError("Invalid roads bounding box")

        nodes_off = ROADS_HEADER_BYTES
        offsets_off = nodes_off + num_nodes * 16
        edges_off = offsets_off + (num_nodes + 1) * 4
        geom_off = edges_off + num_edges * 24
        expected_roads_size = geom_off + num_geom * 8
        if roads_size != expected_roads_size:
            raise ValueError(f"Corrupt roads file size: actual={roads_size}, expected={expected_roads_size}")

        with open(spatial_path, "rb") as f:
            sh = f.read(SPATIAL_HEADER_BYTES)
        sp_magic, sp_ver, smin_lat, smin_lng, smax_lat, smax_lng, cell_size, rows, cols, total_entries = struct.unpack(
            "<4sIfffffHHI", sh
        )
        if sp_magic != SPATIAL_MAGIC:
            raise ValueError(f"Invalid spatial magic {sp_magic!r}")
        if sp_ver != SUPPORTED_FORMAT_VERSION:
            raise ValueError(f"Unsupported spatial version {sp_ver}")
        if cell_size <= 0 or rows == 0 or cols == 0:
            raise ValueError("Invalid spatial grid parameters")

        sp_offsets_off = SPATIAL_HEADER_BYTES
        sp_entries_off = sp_offsets_off + (rows * cols + 1) * 4
        expected_sp_size = sp_entries_off + total_entries * 4
        if spatial_size != expected_sp_size:
            raise ValueError(f"Corrupt spatial file size: actual={spatial_size}, expected={expected_sp_size}")

        self.version = ver
        self.flags = flags
        self.is_backbone = bool(flags & 8)
        self.num_nodes = int(num_nodes)
        self.num_edges = int(num_edges)
        self.num_geom = int(num_geom)
        self.min_lat = float(min_lat)
        self.min_lng = float(min_lng)
        self.max_lat = float(max_lat)
        self.max_lng = float(max_lng)

        self.sp_min_lat = float(smin_lat)
        self.sp_min_lng = float(smin_lng)
        self.sp_max_lat = float(smax_lat)
        self.sp_max_lng = float(smax_lng)
        self.cell_size_deg = float(cell_size)
        self.rows = int(rows)
        self.cols = int(cols)
        self.total_entries = int(total_entries)

        self.nodes = np.memmap(roads_path, dtype=NODE_DTYPE, mode="r", offset=nodes_off, shape=(num_nodes,))
        self.csr_offsets = np.memmap(roads_path, dtype="<u4", mode="r", offset=offsets_off, shape=(num_nodes + 1,))
        self.edges = np.memmap(roads_path, dtype=EDGE_DTYPE, mode="r", offset=edges_off, shape=(num_edges,))
        self.geom = np.memmap(roads_path, dtype=GEOM_DTYPE, mode="r", offset=geom_off, shape=(num_geom,))

        self._nodes_off = nodes_off
        self._offsets_off = offsets_off
        self._edges_off = edges_off
        self._geom_off = geom_off
        self._roads_fh = open(roads_path, "rb")
        self._roads_mm = mmap.mmap(self._roads_fh.fileno(), 0, access=mmap.ACCESS_READ)

        if int(self.csr_offsets[0]) != 0 or int(self.csr_offsets[num_nodes]) != num_edges:
            self.close()
            raise ValueError("Corrupt CSR endpoint offsets")

        self.cell_offsets = np.memmap(
            spatial_path, dtype="<u4", mode="r", offset=sp_offsets_off, shape=(rows * cols + 1,)
        )
        self.cell_entries = (
            np.memmap(spatial_path, dtype="<u4", mode="r", offset=sp_entries_off, shape=(total_entries,))
            if total_entries > 0
            else np.empty(0, dtype="<u4")
        )

        self.forbidden_turns: Dict[int, Set[int]] = {}
        self.mandatory_turns: Dict[int, Set[int]] = {}
        self.restricted_via_nodes: Set[int] = set()
        self.restricted_from_edges: Set[int] = set()
        tr_path = os.path.join(os.path.dirname(roads_path), "turn_restrictions.json")
        if os.path.isfile(tr_path):
            try:
                with open(tr_path, "r", encoding="utf-8") as trf:
                    tr_items = json.load(trf)
                if isinstance(tr_items, list):
                    for item in tr_items:
                        fe = int(item.get("from_edge_id", -1))
                        te = int(item.get("to_edge_id", -1))
                        vn = int(item.get("via_node_idx", -1))
                        rk = str(item.get("restriction_type", "")).lower()
                        if fe < 0 or te < 0 or vn < 0:
                            continue
                        self.restricted_via_nodes.add(vn)
                        self.restricted_from_edges.add(fe)
                        if rk.startswith("only_"):
                            self.mandatory_turns.setdefault(fe, set()).add(te)
                        elif rk.startswith("no_"):
                            self.forbidden_turns.setdefault(fe, set()).add(te)
            except Exception:
                pass

    def is_turn_allowed(self, prev_edge_id: int, next_edge_id: int) -> bool:
        """Check OSM turn restriction between consecutive edges at a restricted via node."""
        if not self.restricted_from_edges or prev_edge_id not in self.restricted_from_edges:
            return True
        only_set = self.mandatory_turns.get(prev_edge_id)
        if only_set is not None and next_edge_id not in only_set:
            return False
        banned_set = self.forbidden_turns.get(prev_edge_id)
        if banned_set is not None and next_edge_id in banned_set:
            return False
        return True

    def in_coverage(self, lat: float, lng: float) -> bool:
        if self.closed:
            return False
        pad = min(0.05, max(0.005, self.cell_size_deg))
        return (
            (self.min_lat - pad) <= lat <= (self.max_lat + pad)
            and (self.min_lng - pad) <= lng <= (self.max_lng + pad)
        )

    def get_edge_u(self, edge_idx: int) -> int:
        # Upper-bound binary search over csr_offsets matching Java getEdgeU()
        idx = int(np.searchsorted(self.csr_offsets, edge_idx, side="right")) - 1
        return max(0, min(self.num_nodes - 1, idx))

    def get_edge_view(self, edge_idx: int) -> EdgeView:
        eid, target_idx, length_m, hw_type, oneway, max_speed, _flg, _goff, _glen = _UNPACK_EDGE_FULL(
            self._roads_mm, self._edges_off + edge_idx * 24
        )
        u = self.get_edge_u(edge_idx)
        return EdgeView(
            edge_idx=edge_idx,
            edge_id=eid,
            u_node_idx=u,
            v_node_idx=target_idx,
            length_m=length_m,
            hw_type=hw_type,
            oneway=oneway,
            max_speed_kmh=max_speed,
        )

    def get_edge_geom(self, edge: EdgeView) -> List[Tuple[float, float]]:
        _eid, _v, _lm, _hw, _ow, _sp, _flg, goff, glen = _UNPACK_EDGE_FULL(
            self._roads_mm, self._edges_off + edge.edge_idx * 24
        )
        raw = struct.unpack_from(f"<{glen * 2}f", self._roads_mm, self._geom_off + goff * 8)
        return [(raw[i], raw[i + 1]) for i in range(0, glen * 2, 2)]

    def query_candidates(self, lat: float, lng: float, radius_m: float) -> List[EdgeView]:
        if self.closed or not self.in_coverage(lat, lng):
            return []
        d_lat = radius_m / METERS_PER_DEG_LAT
        cos_lat = max(0.1, math.cos(math.radians(lat)))
        scale_lng = METERS_PER_DEG_LAT * cos_lat
        d_lng = radius_m / scale_lng

        r_min = max(0, int(math.floor((lat - d_lat - self.sp_min_lat) / self.cell_size_deg)))
        r_max = min(self.rows - 1, int(math.floor((lat + d_lat - self.sp_min_lat) / self.cell_size_deg)))
        c_min = max(0, int(math.floor((lng - d_lng - self.sp_min_lng) / self.cell_size_deg)))
        c_max = min(self.cols - 1, int(math.floor((lng + d_lng - self.sp_min_lng) / self.cell_size_deg)))

        if r_min > r_max or c_min > c_max:
            return []

        seen = set()
        out: List[EdgeView] = []
        roads_mm = self._roads_mm
        edges_off = self._edges_off
        geom_off = self._geom_off

        for r in range(r_min, r_max + 1):
            base = r * self.cols
            for c in range(c_min, c_max + 1):
                cid = base + c
                start = int(self.cell_offsets[cid])
                end = int(self.cell_offsets[cid + 1])
                if start < 0 or end <= start or end > self.total_entries:
                    continue
                for e_idx in self.cell_entries[start:end].tolist():
                    if e_idx in seen or e_idx < 0 or e_idx >= self.num_edges:
                        continue
                    seen.add(e_idx)
                    eid, target_idx, length_m, hw_type, oneway, max_speed, _flg, goff, glen = _UNPACK_EDGE_FULL(
                        roads_mm, edges_off + e_idx * 24
                    )
                    # Triangle inequality bbox prune against first geometry point before CSR binary search & polyline unpack
                    p0_lat, p0_lng = _UNPACK_NODE_LL(roads_mm, geom_off + goff * 8)
                    max_reach_m = length_m + radius_m + 30.0
                    if abs(p0_lat - lat) * METERS_PER_DEG_LAT > max_reach_m:
                        continue
                    if abs(p0_lng - lng) * scale_lng > max_reach_m:
                        continue
                    u = self.get_edge_u(e_idx)
                    out.append(
                        EdgeView(
                            edge_idx=e_idx,
                            edge_id=eid,
                            u_node_idx=u,
                            v_node_idx=target_idx,
                            length_m=length_m,
                            hw_type=hw_type,
                            oneway=oneway,
                            max_speed_kmh=max_speed,
                        )
                    )
        return out

    def find_node_by_osm_id(self, osm_id: int) -> int:
        if self.closed or osm_id == 0:
            return -1
        hits = np.flatnonzero(self.nodes["osm_id"] == osm_id)
        return int(hits[0]) if len(hits) > 0 else -1

    def close(self) -> None:
        self.closed = True
        mm = getattr(self, "_roads_mm", None)
        if mm is not None:
            try:
                mm.close()
            except Exception:
                pass
            self._roads_mm = None
        fh = getattr(self, "_roads_fh", None)
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
            self._roads_fh = None
        for attr in ("nodes", "csr_offsets", "edges", "geom", "cell_offsets", "cell_entries"):
            arr = getattr(self, attr, None)
            if isinstance(arr, np.memmap):
                try:
                    arr._mmap.close()
                except Exception:
                    pass
            setattr(self, attr, None)
