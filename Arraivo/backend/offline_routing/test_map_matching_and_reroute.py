"""Comprehensive tests for GPS Map Matching and Dynamic Route Rerouting / Priority."""

import sys
import os
from dataclasses import dataclass
from typing import List, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from offline_routing.map_matcher import (
    GpsMapMatcher,
    MatchStatus,
    PrevMatchState,
    project_point_to_polyline,
)
from offline_routing.route_manager import RouteSource, TripRouteManager


@dataclass
class MockEdge:
    edge_id: int
    u_node_idx: int
    v_node_idx: int
    length_m: float
    hw_type: int
    oneway: int
    max_speed_kmh: int
    coords: List[Tuple[float, float]]


def _make_corridor_network():
    # Northbound highway (x=80.2000), oneway=1, going north from lat 13.000 to 13.010 (~1113m)
    nb_coords = [(13.000, 80.2000), (13.005, 80.2000), (13.010, 80.2000)]
    # Southbound separated carriageway (x=80.2003, ~33m east), oneway=1, going south 13.010 -> 13.000
    sb_coords = [(13.010, 80.2003), (13.005, 80.2003), (13.000, 80.2003)]
    # Parallel residential service street slightly further east (x=80.2010, ~110m east), two-way
    res_coords = [(13.000, 80.2010), (13.010, 80.2010)]

    edges = [
        MockEdge(0, 0, 1, 1113.2, 3, 1, 80, nb_coords),
        MockEdge(1, 2, 3, 1113.2, 3, 1, 80, sb_coords),
        MockEdge(2, 4, 5, 1113.2, 12, 0, 30, res_coords),
    ]
    return edges


def test_polyline_projection_exact():
    coords = [(13.000, 80.2000), (13.010, 80.2000)]
    perp_m, slat, slng, seg_idx, u_to_p, p_to_v, brg = project_point_to_polyline(
        13.005, 80.2001, coords, 1113.2
    )
    assert abs(slat - 13.005) < 1e-5
    assert abs(slng - 80.2000) < 1e-5
    assert 5.0 < perp_m < 20.0
    assert seg_idx == 0
    assert abs(u_to_p - 556.6) < 2.0
    assert abs(p_to_v - 556.6) < 2.0
    assert brg < 1.0 or brg > 359.0


def test_map_matcher_rejects_poor_accuracy_and_invalid_and_oob():
    edges = _make_corridor_network()
    matcher = GpsMapMatcher(max_accuracy_m=150.0, max_snap_radius_m=500.0)
    in_cov = lambda lat, lng: 12.9 <= lat <= 13.2 and 80.1 <= lng <= 80.3
    query = lambda lat, lng, r: edges
    get_geom = lambda e: e.coords

    res_bad_acc = matcher.match(
        13.005, 80.2000, accuracy_m=220.0, in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert not res_bad_acc.valid and res_bad_acc.status == MatchStatus.UNAVAILABLE_POOR_ACCURACY

    res_zero = matcher.match(
        0.0, 0.0, accuracy_m=10.0, in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert not res_zero.valid and res_zero.status == MatchStatus.UNAVAILABLE_INVALID_GPS

    res_oob = matcher.match(
        19.076, 72.877, accuracy_m=10.0, in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert not res_oob.valid and res_oob.status == MatchStatus.UNAVAILABLE_NO_COVERAGE

    res_off = matcher.match(
        13.005, 80.2500, accuracy_m=10.0, in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert not res_off.valid and res_off.status == MatchStatus.UNAVAILABLE_OFF_NETWORK


def test_divided_highway_oneway_heading_disambiguation():
    edges = _make_corridor_network()
    matcher = GpsMapMatcher()
    in_cov = lambda lat, lng: True
    query = lambda lat, lng, r: edges
    get_geom = lambda e: e.coords

    # Point midway (~16m east of NB and ~16m west of SB) heading South (180 deg) at 15 m/s
    res_south = matcher.match(
        13.005, 80.20015, accuracy_m=12.0, bearing_deg=180.0, speed_mps=15.0,
        in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert res_south.valid and res_south.edge_id == 1

    # Same spatial point heading North (0 deg) at 15 m/s
    res_north = matcher.match(
        13.005, 80.20015, accuracy_m=12.0, bearing_deg=0.0, speed_mps=15.0,
        in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert res_north.valid and res_north.edge_id == 0


def test_glitch_rejection_and_tunnel_recovery():
    edges = _make_corridor_network()
    matcher = GpsMapMatcher()
    in_cov = lambda lat, lng: True
    query = lambda lat, lng, r: edges
    get_geom = lambda e: e.coords

    prev = PrevMatchState(
        raw_lat=13.001, raw_lng=80.2000, snapped_lat=13.001, snapped_lng=80.2000,
        edge_id=0, u_node_idx=0, v_node_idx=1, timestamp_ms=1000, consecutive_glitches=0
    )
    # 5s later jumped 1.0 deg lat (~111 km -> 22,000 m/s) -> must reject glitch!
    res_glitch = matcher.match(
        14.001, 80.2000, accuracy_m=10.0, timestamp_ms=6000, prev_state=prev,
        in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert not res_glitch.valid and res_glitch.status == MatchStatus.GLITCH_REJECTED

    # After tunnel loss / confirmed shift (consecutive_glitches == 2), accept cleanly
    prev.consecutive_glitches = 2
    res_recover = matcher.match(
        13.009, 80.2000, accuracy_m=12.0, timestamp_ms=15000, prev_state=prev,
        in_coverage_fn=in_cov, query_candidates_fn=query, get_edge_geom_fn=get_geom
    )
    assert res_recover.valid and res_recover.edge_id == 0


def test_reroute_hysteresis_and_priority_fallback():
    calls = {"offline": 0, "online": 0}
    geom_main = [(13.000, 80.200), (13.050, 80.200), (13.100, 80.200)]
    geom_reroute = [(13.020, 80.203), (13.060, 80.203), (13.100, 80.200)]

    def fake_offline(olat, olng, dlat, dlng, brg=None):
        calls["offline"] += 1
        if abs(olat - 99.0) < 1e-3:
            return {"valid": False, "error_reason": "out_of_coverage"}
        if olng > 80.202:
            return {
                "valid": True,
                "distance_km": 9.2,
                "duration_min": 12.0,
                "geometry": geom_reroute,
                "edge_ids": [10, 11],
            }
        return {
            "valid": True,
            "distance_km": 11.1,
            "duration_min": 14.0,
            "geometry": geom_main,
            "edge_ids": [1, 2],
        }

    mgr = TripRouteManager(offline_route_fn=fake_offline)
    # 1. Initial route computation
    r0 = mgr.update_position(13.000, 80.200, 13.100, 80.200, timestamp_ms=1000, accuracy_m=10.0)
    assert r0.valid and r0.route_source == RouteSource.OFFLINE_ASTAR and calls["offline"] == 1

    # 2. Progress along active route (~5.5km north) must NOT call offline router again
    r1 = mgr.update_position(13.050, 80.200, 13.100, 80.200, timestamp_ms=6000, accuracy_m=10.0)
    assert r1.valid and not r1.rerouted and calls["offline"] == 1 and 5.0 < r1.distance_km < 6.2

    # 3. Single drift off-route by ~110m (80.201) -> hysteresis counts 1, holds route
    r2 = mgr.update_position(13.010, 80.201, 13.100, 80.200, timestamp_ms=11000, accuracy_m=10.0)
    assert r2.valid and calls["offline"] == 1

    # 4. Sustained off-route fix (~320m east at 80.203) -> consecutive count = 2 and cooldown elapsed -> reroutes!
    r3 = mgr.update_position(13.020, 80.203, 13.100, 80.200, timestamp_ms=16000, accuracy_m=10.0)
    assert r3.valid and r3.rerouted and calls["offline"] == 2 and r3.distance_km == 9.2

    # 5. Priority cascade: offline fails -> online succeeds -> cached succeeds -> unavailable
    def offline_fail(a, b, c, d, brg=None):
        return {"valid": False, "error_reason": "out_of_coverage"}

    def online_ok(a, b, c, d):
        calls["online"] += 1
        return {"valid": True, "distance_km": 15.4, "duration_min": 22.0, "geometry": geom_main}

    mgr2 = TripRouteManager(
        offline_route_fn=offline_fail,
        online_route_fn=online_ok,
        cached_route_getter=lambda: {"geometry": geom_main, "total_distance_km": 11.1, "duration_min": 14.0},
    )
    ro = mgr2.compute_route_with_priority(13.000, 80.200, 13.100, 80.200)
    assert ro.valid and ro.route_source == RouteSource.ONLINE_OSRM and ro.route_type == "road"

    mgr3 = TripRouteManager(
        offline_route_fn=offline_fail,
        online_route_fn=lambda a, b, c, d: None,
        cached_route_getter=lambda: {"geometry": geom_main, "total_distance_km": 11.1, "duration_min": 14.0},
    )
    rc = mgr3.compute_route_with_priority(13.050, 80.200, 13.100, 80.200)
    assert rc.valid and rc.route_source == RouteSource.CACHED_ROAD and rc.route_type == "cached_road" and 5.0 < rc.distance_km < 6.2

    mgr4 = TripRouteManager(offline_route_fn=offline_fail, online_route_fn=lambda a, b, c, d: None)
    ru = mgr4.compute_route_with_priority(13.000, 80.200, 13.100, 80.200)
    assert not ru.valid and ru.route_source == RouteSource.UNAVAILABLE and ru.route_type == "unavailable" and not ru.is_verified_road


if __name__ == "__main__":
    test_polyline_projection_exact()
    test_map_matcher_rejects_poor_accuracy_and_invalid_and_oob()
    test_divided_highway_oneway_heading_disambiguation()
    test_glitch_rejection_and_tunnel_recovery()
    test_reroute_hysteresis_and_priority_fallback()
    print("ALL MAP MATCHING & REROUTING UNIT TESTS PASSED")
