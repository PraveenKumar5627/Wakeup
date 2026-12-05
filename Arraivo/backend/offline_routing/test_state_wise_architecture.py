"""Controlled unit & integration tests for Arraivo's 28-state offline road graph architecture."""

from __future__ import annotations

import hashlib
import json
import math
import os
import struct
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pytest
from fastapi.testclient import TestClient

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.dirname(THIS_DIR)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import main as backend_main
from offline_routing import build_india_graph
from offline_routing.astar_router import AStarRouter
from offline_routing.map_matcher import haversine_meters
from offline_routing.mapped_pack import (
    EDGE_DTYPE,
    GEOM_DTYPE,
    NODE_DTYPE,
    ROADS_HEADER_BYTES,
    ROADS_MAGIC,
    SPATIAL_HEADER_BYTES,
    SPATIAL_MAGIC,
    SUPPORTED_FORMAT_VERSION,
)
from offline_routing.osm_graph_compiler import write_manifest_and_metadata
from offline_routing.state_boundaries import (
    PolygonBoundaryFilter,
    find_states_containing_point,
    get_state_boundary_filter,
)
from offline_routing.state_config import (
    REQUIRED_STATE_IDS,
    STATES_CONFIG,
    get_state_config,
)
from offline_routing.state_validator import validate_state_package


def _write_synthetic_arvg_arvs_pack(
    out_dir: Path,
    pack_id: str,
    nodes_spec: List[Tuple[int, float, float]],
    directed_edges_spec: List[Tuple[int, int, int, int, int, int, List[Tuple[float, float]]]],
    cell_size_deg: float = 0.01,
) -> Dict:
    """Write a genuine byte-exact ARVG v2 + ARVS v2 graph pack for controlled tests.

    `directed_edges_spec` items: `(u_idx, v_idx, edge_id, hw_type, oneway, max_speed, geom_pts)`.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    num_nodes = len(nodes_spec)
    lats = [n[1] for n in nodes_spec]
    lngs = [n[2] for n in nodes_spec]
    min_lat, max_lat = min(lats), max(lats)
    min_lng, max_lng = min(lngs), max(lngs)

    # Sort directed edges by u_idx for valid CSR
    sorted_edges = sorted(directed_edges_spec, key=lambda e: (e[0], e[1]))
    csr = [0] * (num_nodes + 1)
    for u_idx, *_ in sorted_edges:
        csr[u_idx + 1] += 1
    for i in range(1, num_nodes + 1):
        csr[i] += csr[i - 1]

    geom_list: List[Tuple[float, float]] = []
    edges_np = np.zeros(len(sorted_edges), dtype=EDGE_DTYPE)
    edge_bboxes: List[Tuple[float, float, float, float]] = []

    for ei, (u_idx, v_idx, edge_id, hw_type, oneway, max_spd, gpts) in enumerate(sorted_edges):
        goff = len(geom_list)
        for pt in gpts:
            geom_list.append(pt)
        glen = len(gpts)
        seg_len_m = 0.0
        for k in range(glen - 1):
            seg_len_m += haversine_meters(gpts[k][0], gpts[k][1], gpts[k + 1][0], gpts[k + 1][1])
        seg_len_m = max(1.0, seg_len_m)

        edges_np[ei]["edge_id"] = edge_id
        edges_np[ei]["target_idx"] = v_idx
        edges_np[ei]["length_m"] = seg_len_m
        edges_np[ei]["hw_type"] = hw_type
        edges_np[ei]["oneway"] = oneway
        edges_np[ei]["max_speed"] = max_spd
        edges_np[ei]["flags"] = 0
        edges_np[ei]["geom_offset"] = goff
        edges_np[ei]["geom_length"] = glen
        edges_np[ei]["reserved"] = 0

        glats = [p[0] for p in gpts]
        glngs = [p[1] for p in gpts]
        edge_bboxes.append((min(glats), min(glngs), max(glats), max(glngs)))

    nodes_np = np.zeros(num_nodes, dtype=NODE_DTYPE)
    for i, (oid, la, ln) in enumerate(nodes_spec):
        nodes_np[i]["osm_id"] = oid
        nodes_np[i]["lat"] = la
        nodes_np[i]["lng"] = ln

    csr_np = np.array(csr, dtype="<u4")
    geom_np = np.zeros(len(geom_list), dtype=GEOM_DTYPE)
    for i, (la, ln) in enumerate(geom_list):
        geom_np[i]["lat"] = la
        geom_np[i]["lng"] = ln

    roads_name = f"{pack_id}_roads.bin"
    spatial_name = f"{pack_id}_spatial.bin"
    roads_path = out_dir / roads_name
    spatial_path = out_dir / spatial_name

    roads_hdr = struct.pack(
        "<4sIIIIIffff24x",
        ROADS_MAGIC,
        SUPPORTED_FORMAT_VERSION,
        0,
        num_nodes,
        len(sorted_edges),
        len(geom_list),
        float(min_lat),
        float(min_lng),
        float(max_lat),
        float(max_lng),
    )
    assert len(roads_hdr) == ROADS_HEADER_BYTES
    with open(roads_path, "wb") as rf:
        rf.write(roads_hdr)
        rf.write(nodes_np.tobytes())
        rf.write(csr_np.tobytes())
        rf.write(edges_np.tobytes())
        rf.write(geom_np.tobytes())

    rows = max(1, int(math.ceil((max_lat - min_lat) / cell_size_deg)) + 1)
    cols = max(1, int(math.ceil((max_lng - min_lng) / cell_size_deg)) + 1)
    buckets: List[List[int]] = [[] for _ in range(rows * cols)]
    for ei, (emn_la, emn_ln, emx_la, emx_ln) in enumerate(edge_bboxes):
        r0 = max(0, min(rows - 1, int((emn_la - min_lat) / cell_size_deg)))
        r1 = max(0, min(rows - 1, int((emx_la - min_lat) / cell_size_deg)))
        c0 = max(0, min(cols - 1, int((emn_ln - min_lng) / cell_size_deg)))
        c1 = max(0, min(cols - 1, int((emx_ln - min_lng) / cell_size_deg)))
        for rr in range(r0, r1 + 1):
            for cc in range(c0, c1 + 1):
                buckets[rr * cols + cc].append(ei)

    cell_offs = np.zeros(rows * cols + 1, dtype="<u4")
    entries_flat: List[int] = []
    for ci, lst in enumerate(buckets):
        cell_offs[ci + 1] = cell_offs[ci] + len(lst)
        entries_flat.extend(lst)
    entries_np = np.array(entries_flat, dtype="<u4")

    sp_hdr = struct.pack(
        "<4sIfffffHHI",
        SPATIAL_MAGIC,
        SUPPORTED_FORMAT_VERSION,
        float(min_lat),
        float(min_lng),
        float(max_lat),
        float(max_lng),
        float(cell_size_deg),
        rows,
        cols,
        len(entries_flat),
    )
    assert len(sp_hdr) == SPATIAL_HEADER_BYTES
    with open(spatial_path, "wb") as sf:
        sf.write(sp_hdr)
        sf.write(cell_offs.tobytes())
        sf.write(entries_np.tobytes())

    r_bytes = roads_path.read_bytes()
    s_bytes = spatial_path.read_bytes()
    return {
        "pack_id": pack_id,
        "state": get_state_config(pack_id).state_name if pack_id in STATES_CONFIG else pack_id,
        "version": "1.0",
        "is_backbone": False,
        "validated": True,
        "dependencies": [],
        "num_nodes": num_nodes,
        "num_edges": len(sorted_edges),
        "boundary_connection_count": 1,
        "rel_roads_path": f"states/{pack_id}/{roads_name}",
        "rel_spatial_path": f"states/{pack_id}/{spatial_name}",
        "bbox": {
            "min_lat": round(min_lat, 5),
            "min_lng": round(min_lng, 5),
            "max_lat": round(max_lat, 5),
            "max_lng": round(max_lng, 5),
        },
        "files": {
            "roads": {
                "filename": roads_name,
                "path": f"states/{pack_id}/{roads_name}",
                "size_bytes": len(r_bytes),
                "sha256": hashlib.sha256(r_bytes).hexdigest(),
            },
            "spatial": {
                "filename": spatial_name,
                "path": f"states/{pack_id}/{spatial_name}",
                "size_bytes": len(s_bytes),
                "sha256": hashlib.sha256(s_bytes).hexdigest(),
            },
        },
    }


def _build_two_touching_state_fixture(
    tmp_path: Path,
    pack_a: str = "tamil_nadu",
    pack_b: str = "kerala",
) -> Tuple[Path, Dict, Dict]:
    """Create a realistic miniature two-state cross-border graph fixture under `tmp_path`."""
    dist_dir = tmp_path / "dist"
    states_dir = dist_dir / "states"

    # Border node near Walayar TN/KL checkpost: OSM ID 90001001 @ (10.855, 76.845)
    # State A subgraph: (10.880, 76.900) <-> (10.865, 76.870) <-> Border(10.855, 76.845) + 1-way loop
    tn_nodes = [
        (90000001, 10.880, 76.900),
        (90000002, 10.865, 76.870),
        (90000003, 10.875, 76.885),
        (90001001, 10.855, 76.845),  # Shared border node inside State B
    ]
    tn_edges = [
        (0, 1, 101, 2, 0, 80, [(10.880, 76.900), (10.865, 76.870)]),
        (1, 0, 101, 2, 0, 80, [(10.865, 76.870), (10.880, 76.900)]),
        (0, 2, 102, 3, 1, 65, [(10.880, 76.900), (10.875, 76.885)]),  # true oneway
        (2, 1, 103, 3, 1, 65, [(10.875, 76.885), (10.865, 76.870)]),  # oneway loop join
        (1, 3, 104, 2, 0, 80, [(10.865, 76.870), (10.855, 76.845)]),
        (3, 1, 104, 2, 0, 80, [(10.855, 76.845), (10.865, 76.870)]),
    ]
    rep_a = _write_synthetic_arvg_arvs_pack(states_dir / pack_a, pack_a, tn_nodes, tn_edges)
    rep_a["boundary_connections"] = [
        {"boundary_id": "osm_90001001", "osm_id": 90001001, "lat": 10.855, "lng": 76.845}
    ]

    # State B subgraph sharing exact OSM border node 90001001 @ (10.855, 76.845)
    kl_nodes = [
        (90001001, 10.855, 76.845),  # Shared border node
        (90002001, 10.840, 76.815),
        (90002002, 10.820, 76.780),
        (90002003, 10.830, 76.800),
    ]
    kl_edges = [
        (0, 1, 201, 2, 0, 80, [(10.855, 76.845), (10.840, 76.815)]),
        (1, 0, 201, 2, 0, 80, [(10.840, 76.815), (10.855, 76.845)]),
        (1, 2, 202, 2, 0, 80, [(10.840, 76.815), (10.820, 76.780)]),
        (2, 1, 202, 2, 0, 80, [(10.820, 76.780), (10.840, 76.815)]),
        (1, 3, 203, 3, 1, 60, [(10.840, 76.815), (10.830, 76.800)]),
        (3, 2, 204, 3, 1, 60, [(10.830, 76.800), (10.820, 76.780)]),
    ]
    rep_b = _write_synthetic_arvg_arvs_pack(states_dir / pack_b, pack_b, kl_nodes, kl_edges)
    rep_b["boundary_connections"] = [
        {"boundary_id": "osm_90001001", "osm_id": 90001001, "lat": 10.855, "lng": 76.845}
    ]

    unbuilt = [s for s in REQUIRED_STATE_IDS if s not in (pack_a, pack_b)]
    write_manifest_and_metadata(
        str(dist_dir),
        [rep_a, rep_b],
        default_pack_ids=[pack_a],
        graph_version="3.0.0",
        unbuilt_state_ids=unbuilt,
    )
    return dist_dir, rep_a, rep_b


def test_all_28_state_configs_and_source_resolution():
    assert len(REQUIRED_STATE_IDS) == 28
    assert len(STATES_CONFIG) == 28
    defaults = [sid for sid, cfg in STATES_CONFIG.items() if cfg.default_download]
    assert defaults == ["tamil_nadu"]

    for sid in REQUIRED_STATE_IDS:
        cfg = get_state_config(sid)
        assert cfg.iso_code.startswith("IN-")
        assert cfg.osm_relation_id > 0
        assert cfg.output_rel_dir == f"states/{sid}"
        pbfs = cfg.resolve_source_pbfs()
        assert len(pbfs) >= 1 and os.path.isfile(pbfs[0])


def test_official_osm_state_polygons_and_enclaves():
    assert find_states_containing_point(13.0827, 80.2707) == ["tamil_nadu"]
    assert find_states_containing_point(11.0168, 76.9558) == ["tamil_nadu"]
    assert find_states_containing_point(9.9312, 76.2673) == ["kerala"]
    assert find_states_containing_point(10.7867, 76.6548) == ["kerala"]
    assert find_states_containing_point(12.9716, 77.5946) == ["karnataka"]
    assert find_states_containing_point(17.3850, 78.4867) == ["telangana"]
    assert find_states_containing_point(19.0760, 72.8777) == ["maharashtra"]
    assert find_states_containing_point(23.0225, 72.5714) == ["gujarat"]
    assert find_states_containing_point(26.9124, 75.7873) == ["rajasthan"]
    assert find_states_containing_point(22.5726, 88.3639) == ["west_bengal"]
    assert find_states_containing_point(26.1445, 91.7362) == ["assam"]
    assert find_states_containing_point(0.0, 0.0) == []

    # Landlocked Puducherry holes inside TN absorbed; coastal Pondicherry excluded cleanly
    f_tn = get_state_boundary_filter("tamil_nadu")
    assert len(f_tn.inner_rings) == 0
    assert f_tn.contains_point(13.0827, 80.2707) is True
    assert f_tn.contains_point(9.9312, 76.2673) is False


def test_polygon_boundary_filter_segment_clipping():
    square = [[(10.0, 77.0), (10.2, 77.0), (10.2, 77.2), (10.0, 77.2), (10.0, 77.0)]]
    pf = PolygonBoundaryFilter("test_sq", outer_rings=square, inner_rings=[], boundary_overlap_m=600.0)

    # Way starting outside the polygon and entering inside MUST be included
    assert pf.way_or_polyline_intersects([10.1, 10.1], [76.90, 77.05]) is True
    # Way starting far outside and passing clean through the polygon MUST be included
    assert pf.way_or_polyline_intersects([10.1, 10.1], [76.50, 77.50]) is True
    # Way completely outside beyond buffer MUST be excluded
    assert pf.way_or_polyline_intersects([11.0, 11.1], [78.0, 78.1]) is False


def test_two_state_cross_border_astar_equals_dijkstra_zero_backbone(tmp_path):
    dist_dir, rep_a, rep_b = _build_two_touching_state_fixture(tmp_path, pack_a="test_state_a", pack_b="test_state_b")

    # Validate both packs with state_validator
    val_a = validate_state_package(
        "test_state_a",
        str(dist_dir / rep_a["rel_roads_path"]),
        str(dist_dir / rep_a["rel_spatial_path"]),
        metadata=rep_a,
        expected_roads_sha256=rep_a["files"]["roads"]["sha256"],
        expected_spatial_sha256=rep_a["files"]["spatial"]["sha256"],
    )
    val_b = validate_state_package(
        "test_state_b",
        str(dist_dir / rep_b["rel_roads_path"]),
        str(dist_dir / rep_b["rel_spatial_path"]),
        metadata=rep_b,
        expected_roads_sha256=rep_b["files"]["roads"]["sha256"],
        expected_spatial_sha256=rep_b["files"]["spatial"]["sha256"],
    )
    assert val_a["validated"] is True, val_a["errors"]
    assert val_b["validated"] is True, val_b["errors"]

    router = AStarRouter(dist_dir=str(dist_dir))
    try:
        assert router.is_loaded is True
        assert router.backbone_id is None
        assert set(router.packs.keys()) == {"test_state_a", "test_state_b"}
        assert router.shared_bridge_edges >= 1

        # Cross-border A* vs Combined Dijkstra without any backbone
        a_res = router.route_astar(10.880, 76.900, 10.820, 76.780)
        d_res = router.route_astar(10.880, 76.900, 10.820, 76.780, use_dijkstra_reference=True)
        assert a_res.success is True
        assert d_res.success is True
        assert a_res.pack_id == "test_state_a+test_state_b"
        assert a_res.distance_km == pytest.approx(d_res.distance_km, abs=0.01)

        # Unbuilt destination state returns explicit missing_state_pack error
        miss = router.route_astar(10.880, 76.900, 12.9716, 77.5946)
        assert miss.success is False
        assert miss.error_reason == "missing_state_pack:karnataka"
    finally:
        router.close()


def test_state_validator_detects_corruption(tmp_path):
    dist_dir, rep_a, _ = _build_two_touching_state_fixture(tmp_path, pack_a="test_state_a", pack_b="test_state_b")
    r_path = dist_dir / rep_a["rel_roads_path"]
    s_path = dist_dir / rep_a["rel_spatial_path"]

    # Wrong expected SHA-256
    bad_sha = validate_state_package(
        "test_state_a", str(r_path), str(s_path), expected_roads_sha256="0" * 64
    )
    assert bad_sha["validated"] is False

    # Bad magic bytes in copy
    corrupt_r = tmp_path / "corrupt_roads.bin"
    raw = bytearray(r_path.read_bytes())
    raw[:4] = b"XXXX"
    corrupt_r.write_bytes(bytes(raw))
    bad_magic = validate_state_package("test_state_a", str(corrupt_r), str(s_path))
    assert bad_magic["validated"] is False


def test_build_validation_gate_aborts_unvalidated_publish(tmp_path, monkeypatch):
    target_dir = tmp_path / "states" / "goa"
    target_dir.mkdir(parents=True)
    sentinel = target_dir / "goa_roads.bin"
    sentinel.write_bytes(b"EXISTING_VALID_GOA")

    cfg = get_state_config("goa")
    monkeypatch.setattr(cfg.__class__, "output_dir", property(lambda self: str(tmp_path / "states" / self.state_id)))
    monkeypatch.setattr(build_india_graph, "compile_pbf_pack", lambda **kw: {
        "pack_id": "goa",
        "files": {"roads": {"sha256": "abc"}, "spatial": {"sha256": "def"}},
    })
    # Create dummy staged bins matching names so validator gets invoked
    def fake_compile(**kw):
        sd = Path(kw["out_dir"])
        (sd / kw["roads_filename"]).write_bytes(b"BAD")
        (sd / kw["spatial_filename"]).write_bytes(b"BAD")
        return {
            "pack_id": "goa",
            "num_nodes": 0,
            "num_edges": 0,
            "boundary_connection_count": 0,
            "files": {"roads": {"sha256": "a"}, "spatial": {"sha256": "b"}},
        }

    monkeypatch.setattr(build_india_graph, "compile_pbf_pack", fake_compile)
    monkeypatch.setattr(build_india_graph, "get_state_boundary_filter", lambda *a, **kw: None)
    monkeypatch.setattr(build_india_graph, "validate_state_package", lambda **kw: {"validated": False, "errors": ["forced_failure"]})

    with pytest.raises(RuntimeError, match="Validation FAILED"):
        build_india_graph.build_state_pack(cfg, force=True)

    # Existing binary must remain completely untouched
    assert sentinel.read_bytes() == b"EXISTING_VALID_GOA"


def test_backend_state_manifest_cache_github_release_and_range_api(tmp_path, monkeypatch):
    dist_dir, rep_tn, _ = _build_two_touching_state_fixture(tmp_path)
    monkeypatch.setattr(backend_main, "OFFLINE_GRAPH_DIR", str(dist_dir))
    monkeypatch.delenv("ARRAIVO_GITHUB_RELEASE_BASE_URL", raising=False)
    monkeypatch.delenv("ARRAIVO_DISABLE_BINARY_PROXY", raising=False)
    monkeypatch.delenv("ARRAIVO_MANIFEST_URL", raising=False)
    backend_main.clear_offline_manifest_cache()

    client = TestClient(backend_main.app)

    # 1. State catalog lists all 28 states, 2 built, 26 unbuilt
    st_res = client.get("/api/offline/graph/states")
    assert st_res.status_code == 200
    st_data = st_res.json()
    assert st_data["total_configured_states"] == 28
    assert st_data["built_state_count"] == 2
    assert st_data["unbuilt_state_count"] == 26

    # 2. Polygon pack selection: TN internal -> ["tamil_nadu"], TN->KL -> ["tamil_nadu", "kerala"], TN->KA -> missing karnataka
    sel_tn = client.get("/api/offline/graph/select-packs?lat=13.0827&lng=80.2707&dest_lat=11.0168&dest_lng=76.9558").json()
    assert sel_tn["recommended_pack_ids"] == ["tamil_nadu"]

    sel_tn_kl = client.get("/api/offline/graph/select-packs?lat=13.0827&lng=80.2707&dest_lat=9.9312&dest_lng=76.2673").json()
    assert sel_tn_kl["recommended_pack_ids"] == ["tamil_nadu", "kerala"]

    sel_tn_ka = client.get("/api/offline/graph/select-packs?lat=13.0827&lng=80.2707&dest_lat=12.9716&dest_lng=77.5946").json()
    assert "karnataka" in sel_tn_ka["missing_state_ids"]

    # 3. 10-minute manifest caching & refresh=1
    backend_main.clear_offline_manifest_cache()
    m1 = client.get("/api/offline/graph/manifest")
    assert m1.status_code == 200
    assert m1.headers["x-manifest-source"] == "local_file"
    m2 = client.get("/api/offline/graph/manifest")
    assert m2.headers["x-manifest-source"] == "cache_local"
    m3 = client.get("/api/offline/graph/manifest?refresh=1")
    assert m3.headers["x-manifest-source"] == "local_file"

    # 4. State-scoped HTTP 206 byte-range download
    rng_res = client.get(
        "/api/offline/graph/states/tamil_nadu/tamil_nadu_roads.bin",
        headers={"Range": "bytes=0-15"},
    )
    assert rng_res.status_code == 206
    assert rng_res.content[:4] == b"ARVG"
    assert len(rng_res.content) == 16

    # 5. GitHub Releases external URL + disabled Render proxy redirect
    gh_base = "https://github.com/arraivo/releases/download/graphs-v3.0.0"
    monkeypatch.setenv("ARRAIVO_GITHUB_RELEASE_BASE_URL", gh_base)
    monkeypatch.setenv("ARRAIVO_DISABLE_BINARY_PROXY", "1")
    m_gh = client.get("/api/offline/graph/manifest").json()
    assert m_gh["packs"][0]["files"][0]["url"] == f"{gh_base}/tamil_nadu_roads.bin"

    redir = client.get(
        "/api/offline/graph/states/tamil_nadu/tamil_nadu_roads.bin",
        follow_redirects=False,
    )
    assert redir.status_code == 302
    assert redir.headers["location"] == f"{gh_base}/tamil_nadu_roads.bin"

    # 6. Cloudflare R2 public URL support
    monkeypatch.delenv("ARRAIVO_GITHUB_RELEASE_BASE_URL", raising=False)
    r2_base = "https://pub-arraivo.r2.dev/graphs/v3"
    monkeypatch.setenv("ARRAIVO_R2_PUBLIC_BASE_URL", r2_base)
    m_r2 = client.get("/api/offline/graph/manifest").json()
    assert m_r2["packs"][0]["files"][0]["url"] == f"{r2_base}/tamil_nadu_roads.bin"

    backend_main.clear_offline_manifest_cache()


def test_polygon_dataset_integrity_and_source_report():
    from offline_routing.state_boundaries import load_state_boundaries, validate_state_polygons_data

    data = load_state_boundaries()
    val = validate_state_polygons_data(data)
    assert val["valid"] is True, val["errors"]
    assert val["state_count"] == 28
    assert val["total_outer_rings"] >= 28

    src_rep = build_india_graph.check_all_state_sources()
    assert src_rep["total_states"] == 28
    assert src_rep["ready_states"] == 28


def test_access_bridge_tunnel_layer_and_turn_restriction_enforcement(tmp_path):
    from offline_routing.mapped_pack import MappedGraphPack
    from offline_routing.osm_graph_compiler import is_routable_way, parse_edge_structure_flags_and_layer
    from offline_routing.road_pathfinder import find_shortest_route

    # Access restriction precedence
    assert is_routable_way({"highway": "primary", "motorcar": "no", "access": "yes"}) == (False, None)
    assert is_routable_way({"highway": "unclassified", "access": "no", "motorcar": "yes"}) == (True, "unclassified")

    # Distinct bridge, tunnel, roundabout, and signed layer encoding
    b_fl, b_res = parse_edge_structure_flags_and_layer({"bridge": "viaduct", "layer": "2"}, "trunk")
    t_fl, t_res = parse_edge_structure_flags_and_layer({"tunnel": "yes", "layer": "-1"}, "primary")
    assert (b_fl & 8) != 0 and (b_fl & 16) == 0 and b_res != 0
    assert (t_fl & 16) != 0 and (t_fl & 8) == 0 and t_res != 0

    # Turn restriction runtime test: diamond 0->1->3 (short, FORBIDDEN turn 0->1 followed by 1->3) vs 0->2->3 (detour, ALLOWED)
    nodes = [
        (1, 11.000, 77.000),  # 0
        (2, 11.010, 77.000),  # 1 (via node)
        (3, 11.010, 77.020),  # 2 (detour node)
        (4, 11.020, 77.000),  # 3
    ]
    edges = [
        (0, 1, 10, 3, 0, 60, [(11.000, 77.000), (11.010, 77.000)]),
        (1, 0, 10, 3, 0, 60, [(11.010, 77.000), (11.000, 77.000)]),
        (1, 3, 11, 3, 0, 60, [(11.010, 77.000), (11.020, 77.000)]),  # short leg directly banned after (0->1)
        (3, 1, 11, 3, 0, 60, [(11.020, 77.000), (11.010, 77.000)]),
        (1, 2, 12, 3, 0, 60, [(11.010, 77.000), (11.010, 77.020)]),  # forced detour right turn
        (2, 1, 12, 3, 0, 60, [(11.010, 77.020), (11.010, 77.000)]),
        (2, 3, 13, 3, 0, 60, [(11.010, 77.020), (11.020, 77.000)]),
        (3, 2, 13, 3, 0, 60, [(11.020, 77.000), (11.010, 77.020)]),
    ]
    tr_dir = tmp_path / "tr_pack"
    _write_synthetic_arvg_arvs_pack(tr_dir, "tr", nodes, edges)

    # Find exact CSR edge IDs for 0->1 (from_e) and 1->3 (banned_to_e)
    pk0 = MappedGraphPack("tr", str(tr_dir / "tr_roads.bin"), str(tr_dir / "tr_spatial.bin"))
    from_e = next(e for e in range(int(pk0.csr_offsets[0]), int(pk0.csr_offsets[1])) if int(pk0.edges["target_idx"][e]) == 1)
    banned_to_e = next(e for e in range(int(pk0.csr_offsets[1]), int(pk0.csr_offsets[2])) if int(pk0.edges["target_idx"][e]) == 3)
    pk0.close()

    (tr_dir / "turn_restrictions.json").write_text(json.dumps([{
        "from_edge_id": from_e,
        "via_node_idx": 1,
        "to_edge_id": banned_to_e,
        "restriction_type": "no_straight_on",
    }]), encoding="utf-8")

    pk = MappedGraphPack("tr", str(tr_dir / "tr_roads.bin"), str(tr_dir / "tr_spatial.bin"))
    try:
        assert pk.is_turn_allowed(from_e, banned_to_e) is False
        ra = find_shortest_route(pk, None, 11.000, 77.000, 11.020, 77.000, use_dijkstra_reference=False)
        rd = find_shortest_route(pk, None, 11.000, 77.000, 11.020, 77.000, use_dijkstra_reference=True)
        assert ra.valid and rd.valid
        assert ra.distance_km == pytest.approx(rd.distance_km, abs=0.01)
        # Straight path 0->1->3 is ~2.22km; mandatory detour through (11.010, 77.020) is ~5.9km
        assert ra.distance_km > 4.5
    finally:
        pk.close()


def test_lazy_load_corridor_and_unrelated_node_guard_and_route_manager(tmp_path):
    from offline_routing.route_manager import TripRouteManager

    dist_dir = tmp_path / "lazy_dist"
    states_dir = dist_dir / "states"

    # Build 3 connected synthetic state packs along TN -> KA -> GA corridor + guard against mismatched coordinates on same OSM ID
    p_a = _write_synthetic_arvg_arvs_pack(
        states_dir / "tamil_nadu",
        "tamil_nadu",
        [(1001, 13.08, 80.27), (1002, 12.90, 78.60), (999999, 13.00, 79.00)],
        [
            (0, 1, 1, 2, 0, 80, [(13.08, 80.27), (12.90, 78.60)]),
            (1, 0, 1, 2, 0, 80, [(12.90, 78.60), (13.08, 80.27)]),
            (0, 2, 2, 5, 0, 40, [(13.08, 80.27), (13.00, 79.00)]),
            (2, 0, 2, 5, 0, 40, [(13.00, 79.00), (13.08, 80.27)]),
        ],
    )
    p_k = _write_synthetic_arvg_arvs_pack(
        states_dir / "karnataka",
        "karnataka",
        [(1002, 12.90, 78.60), (1003, 14.95, 74.30), (999999, 14.50, 75.50)],  # 999999 is far away (>100km), MUST NOT bridge!
        [
            (0, 1, 11, 2, 0, 80, [(12.90, 78.60), (14.95, 74.30)]),
            (1, 0, 11, 2, 0, 80, [(14.95, 74.30), (12.90, 78.60)]),
            (1, 2, 12, 5, 0, 40, [(14.95, 74.30), (14.50, 75.50)]),
            (2, 1, 12, 5, 0, 40, [(14.50, 75.50), (14.95, 74.30)]),
        ],
    )
    p_g = _write_synthetic_arvg_arvs_pack(
        states_dir / "goa",
        "goa",
        [(1003, 14.95, 74.30), (1004, 15.49, 73.83)],
        [
            (0, 1, 21, 2, 0, 80, [(14.95, 74.30), (15.49, 73.83)]),
            (1, 0, 21, 2, 0, 80, [(15.49, 73.83), (14.95, 74.30)]),
        ],
    )

    adj_meta = {
        "states": {
            "tamil_nadu": {"karnataka": {"shared_osm_nodes": 1}},
            "karnataka": {"tamil_nadu": {"shared_osm_nodes": 1}, "goa": {"shared_osm_nodes": 1}},
            "goa": {"karnataka": {"shared_osm_nodes": 1}},
        }
    }
    write_manifest_and_metadata(
        str(dist_dir),
        [p_a, p_k, p_g],
        default_pack_ids=["tamil_nadu"],
        graph_version="3.0.0",
        unbuilt_state_ids=[s for s in REQUIRED_STATE_IDS if s not in ("tamil_nadu", "karnataka", "goa")],
        state_adjacency=adj_meta,
    )

    router = AStarRouter(dist_dir=str(dist_dir), lazy_load=True)
    try:
        # Initially ONLY default tamil_nadu is memory-mapped
        assert list(router.packs.keys()) == ["tamil_nadu"]
        assert set(router.available_pack_ids()) == {"tamil_nadu", "karnataka", "goa"}

        # Corridor discovery includes intermediate karnataka automatically
        corr = router.select_required_states(13.08, 80.27, 15.49, 73.83)
        assert corr["required_states"] == ["tamil_nadu", "karnataka", "goa"]
        assert corr["missing_states"] == []

        # Routing TN -> Goa lazily opens karnataka + goa and skips bogus far-apart node 999999
        res = router.route_astar(13.08, 80.27, 15.49, 73.83)
        assert res.success is True
        assert res.pack_id == "tamil_nadu+karnataka+goa"
        assert set(router.packs.keys()) == {"tamil_nadu", "karnataka", "goa"}
        assert router.shared_bridge_edges == 2  # Only true shared border nodes (1002 & 1003), NOT mismatched 999999

        # RouteManager propagates missing_state_packs cleanly without Haversine fallback
        rm = TripRouteManager(
            offline_route_fn=lambda *a: {"valid": False, "error_reason": "missing_state_pack:karnataka"},
            required_states_fn=lambda *a: {"required_states": ["tamil_nadu", "karnataka"], "missing_states": ["karnataka"]},
        )
        rr = rm.compute_route_with_priority(13.08, 80.27, 12.97, 77.59)
        assert rr.valid is False
        assert rr.distance_km is None
        assert rr.route_type == "unavailable"
        assert rr.missing_state_packs == ["karnataka"]
    finally:
        router.close()


def test_union_territories_boundaries_and_turn_restrictions_checksum(tmp_path):
    from offline_routing.state_boundaries import (
        find_admin_region_containing_point,
        find_union_territories_containing_point,
        load_state_boundaries,
        validate_state_polygons_data,
    )
    from offline_routing.state_config import REQUIRED_UT_IDS, UNION_TERRITORIES_CONFIG

    assert len(REQUIRED_UT_IDS) == 8
    assert len(UNION_TERRITORIES_CONFIG) == 8
    data = load_state_boundaries()
    val = validate_state_polygons_data(data)
    assert val["valid"] is True and val["ut_count"] == 8

    # Official UT polygon lookups (real OSM boundaries)
    assert find_union_territories_containing_point(28.6139, 77.2090) == ["delhi"]
    assert find_union_territories_containing_point(11.9416, 79.8083) == ["puducherry"]
    assert find_union_territories_containing_point(30.7333, 76.7794) == ["chandigarh"]
    assert find_union_territories_containing_point(11.6234, 92.7265) == ["andaman_nicobar"]

    adm_py = find_admin_region_containing_point(11.9416, 79.8083)
    assert "puducherry" in adm_py["union_territories"]
    assert "tamil_nadu" in adm_py["adjacent_host_states"]

    # Synthetic unit test verifying validator detects turn_restrictions.json corruption/SHA mismatch
    dist_dir, rep_a, _ = _build_two_touching_state_fixture(tmp_path, pack_a="test_state_a", pack_b="test_state_b")
    tr_file = dist_dir / "states" / "test_state_a" / "turn_restrictions.json"
    tr_file.write_text("[]", encoding="utf-8")
    bad_tr_sha = validate_state_package(
        "test_state_a",
        str(dist_dir / rep_a["rel_roads_path"]),
        str(dist_dir / rep_a["rel_spatial_path"]),
        expected_turn_restrictions_sha256="f" * 64,
    )
    assert bad_tr_sha["validated"] is False
    assert bad_tr_sha["binary_checks"]["turn_restrictions_valid"] is False

    tr_file.write_text(json.dumps([{"from_edge_id": 999999, "to_edge_id": 0, "via_node_idx": 0, "restriction_type": "no_left_turn"}]), encoding="utf-8")
    bad_tr_ref = validate_state_package(
        "test_state_a",
        str(dist_dir / rep_a["rel_roads_path"]),
        str(dist_dir / rep_a["rel_spatial_path"]),
    )
    assert bad_tr_ref["validated"] is False
    assert bad_tr_ref["binary_checks"]["turn_restrictions_valid"] is False


def test_dijkstra_reference_limit_scaling_and_validator_error_telemetry(tmp_path, monkeypatch):
    from offline_routing import road_pathfinder as rp
    from offline_routing import state_validator as sv
    from offline_routing.mapped_pack import MappedGraphPack

    dist_dir, rep_a, _ = _build_two_touching_state_fixture(tmp_path, pack_a="test_limit_a", pack_b="test_limit_b")
    r_path = str(dist_dir / rep_a["rel_roads_path"])
    s_path = str(dist_dir / rep_a["rel_spatial_path"])

    pk = MappedGraphPack("test_limit_a", r_path, s_path)
    try:
        capped = rp.find_shortest_route(pk, None, 10.880, 76.900, 10.855, 76.845, max_settled_nodes=1)
        assert capped.valid is False
        assert capped.error_reason == "search_limit_exceeded"
        assert capped.settled_nodes == 1

        # Lowering DEFAULT_MAX_SETTLED_NODES simulates large-basin Dijkstra cap when pack exceeds default cap:
        # reference Dijkstra scales above num_nodes * 2 unless explicit cap passed.
        monkeypatch.setattr(rp, "DEFAULT_MAX_SETTLED_NODES", 2)
        a_cap = rp.find_shortest_route(pk, None, 10.880, 76.900, 10.855, 76.845, use_dijkstra_reference=False)
        d_full = rp.find_shortest_route(pk, None, 10.880, 76.900, 10.855, 76.845, use_dijkstra_reference=True)
        assert a_cap.valid is False and a_cap.error_reason == "search_limit_exceeded"
        assert d_full.valid is True and d_full.distance_km is not None
    finally:
        pk.close()

    # Ensure state_validator logs BOTH A* and Dijkstra failure reasons instead of blank ""
    monkeypatch.setitem(sv.STATE_INTERNAL_PROBES, "test_limit_a", [("Test A->B", 10.880, 76.900, 10.855, 76.845)])
    orig_find = rp.find_shortest_route

    def fake_dijk_limit(*args, **kwargs):
        if kwargs.get("use_dijkstra_reference"):
            return rp.PathfinderResult(
                valid=False,
                distance_km=None,
                duration_min=None,
                duration_text="Unavailable",
                pack_id="test_limit_a",
                error_reason="search_limit_exceeded",
                settled_nodes=1500000,
            )
        return orig_find(*args, **kwargs)

    monkeypatch.setattr(sv, "find_shortest_route", fake_dijk_limit)
    rep = sv.validate_state_package("test_limit_a", r_path, s_path, metadata=rep_a)
    assert rep["validated"] is False
    assert any("Dijk=None(search_limit_exceeded)" in err for err in rep["errors"])
    assert any("Dijk:search_limit_exceeded" in r["error"] for r in rep["routing_checks"]["routes_tested"])


def test_uttar_pradesh_validated_pack_routing_and_topology():
    from offline_routing import road_pathfinder as rp
    from offline_routing.mapped_pack import MappedGraphPack
    from offline_routing.map_matcher import GpsMapMatcher
    from offline_routing.state_boundaries import get_state_boundary_filter

    up_dir = Path(BACKEND_DIR) / "offline_routing" / "dist" / "states" / "uttar_pradesh"
    roads_p = up_dir / "uttar_pradesh_roads.bin"
    spatial_p = up_dir / "uttar_pradesh_spatial.bin"
    meta_p = up_dir / "metadata.json"
    tr_p = up_dir / "turn_restrictions.json"
    val_p = up_dir / "validation_report.json"
    assert all(p.is_file() for p in (roads_p, spatial_p, meta_p, tr_p, val_p)), "Published UP state files must exist"

    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    val_rep = json.loads(val_p.read_text(encoding="utf-8"))
    assert val_rep["validated"] is True
    assert val_rep["errors"] == []
    assert val_rep["binary_checks"]["sha256_verified"] is True
    assert val_rep["binary_checks"]["turn_restrictions_valid"] is True
    assert meta["files"]["turn_restrictions"]["sha256"] == val_rep["binary_checks"]["turn_restrictions_sha256"]

    for r in val_rep["routing_checks"]["routes_tested"]:
        assert r["valid"] is True and r["diff_km"] <= 0.05, r
    for b in val_rep["routing_checks"]["border_routes_tested"]:
        assert b["valid"] is True and b["diff_km"] <= 0.05, b

    pk = MappedGraphPack("uttar_pradesh", str(roads_p), str(spatial_p))
    matcher = GpsMapMatcher(max_snap_radius_m=800.0)
    try:
        # Bidirectional interior UP corridors: A* == Dijkstra
        for la1, ln1, la2, ln2 in [
            (26.8467, 80.9462, 26.4499, 80.3319),  # Lucknow -> Kanpur
            (26.4499, 80.3319, 26.8467, 80.9462),  # Kanpur -> Lucknow
            (27.1767, 78.0081, 27.4924, 77.6737),  # Agra -> Mathura
            (27.4924, 77.6737, 27.1767, 78.0081),  # Mathura -> Agra
            (25.3176, 82.9739, 25.4358, 81.8463),  # Varanasi -> Prayagraj
        ]:
            ra = rp.find_shortest_route(pk, matcher, la1, ln1, la2, ln2, use_dijkstra_reference=False, max_snap_radius_m=800.0)
            rd = rp.find_shortest_route(pk, matcher, la1, ln1, la2, ln2, use_dijkstra_reference=True, max_snap_radius_m=800.0)
            assert ra.valid and rd.valid
            assert abs(ra.distance_km - rd.distance_km) <= 0.05

        # Real OSM UP turn restriction enforcement
        tr_items = json.loads(tr_p.read_text(encoding="utf-8"))
        assert len(tr_items) > 0
        sample_tr = tr_items[0]
        assert pk.is_turn_allowed(int(sample_tr["from_edge_id"]), int(sample_tr["to_edge_id"])) is False

        # Genuine disconnected islands return disconnected_no_path cleanly in A* and Dijkstra
        m_la = float(pk.nodes[pk.num_nodes // 2]["lat"])
        m_ln = float(pk.nodes[pk.num_nodes // 2]["lng"])
        for oid in (350603213, 7069368602):
            idx = pk.find_node_by_osm_id(oid)
            assert idx >= 0
            ra_d = rp.find_shortest_route(pk, matcher, float(pk.nodes[idx]["lat"]), float(pk.nodes[idx]["lng"]), m_la, m_ln, use_dijkstra_reference=False, max_snap_radius_m=800.0)
            rd_d = rp.find_shortest_route(pk, matcher, float(pk.nodes[idx]["lat"]), float(pk.nodes[idx]["lng"]), m_la, m_ln, use_dijkstra_reference=True, max_snap_radius_m=800.0)
            assert not ra_d.valid and ra_d.error_reason == "disconnected_no_path"
            assert not rd_d.valid and rd_d.error_reason == "disconnected_no_path"

        # Verify shared border overlap preserved against Rajasthan, Haryana, MP, Uttarakhand
        lats = np.asarray(pk.nodes["lat"])
        lngs = np.asarray(pk.nodes["lng"])
        for nbr in ("uttarakhand", "haryana", "madhya_pradesh", "bihar"):
            bf = get_state_boundary_filter(nbr, 600.0)
            mask = (lats >= bf.min_lat) & (lats <= bf.max_lat) & (lngs >= bf.min_lng) & (lngs <= bf.max_lng)
            assert any(bf.strictly_inside(float(la), float(ln)) for la, ln in zip(lats[mask][::20].tolist(), lngs[mask][::20].tolist()))
    finally:
        pk.close()

    # Real multi-state bridge across built states (UP Comp #1 Niwari salient -> Jhansi via Madhya Pradesh, Agra -> Jaipur, Varanasi -> Patna)
    dist_real = str(Path(BACKEND_DIR) / "offline_routing" / "dist")
    real_router = AStarRouter(dist_dir=dist_real, lazy_load=True)
    try:
        salient_res = real_router.route_astar(25.412533, 78.663483, 25.4484, 78.5685)
        assert salient_res.success is True
        assert "madhya_pradesh" in salient_res.pack_id
        agra_jpr = real_router.route_astar(27.1767, 78.0081, 26.9124, 75.7873)
        assert agra_jpr.success is True
        assert agra_jpr.pack_id == "uttar_pradesh+rajasthan"
        var_pat = real_router.route_astar(25.3176, 82.9739, 25.5941, 85.1376)
        assert var_pat.success is True
        assert var_pat.pack_id == "uttar_pradesh+bihar"
    finally:
        real_router.close()
