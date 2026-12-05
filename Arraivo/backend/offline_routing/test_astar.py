"""
Verification test script for State-Wise A* Routing Engine.
Tests state-internal and multi-state routes (without legacy india_backbone)
and compares A* distances against Dijkstra ground-truth references.
"""

import os
import sys
import time

_DIR = os.path.dirname(os.path.abspath(__file__))
_BACKEND_DIR = os.path.dirname(_DIR)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)
if _DIR in sys.path:
    sys.path.remove(_DIR)

from offline_routing.astar_router import AStarRouter


def run_tests():
    dist_dir = os.path.join(_DIR, "dist")
    router = AStarRouter(dist_dir=dist_dir)

    test_routes = [
        # 1. Tamil Nadu Local & Highway
        ("Chennai Central to Egmore", 13.0827, 80.2707, 13.0784, 80.2608),
        ("Villupuram to Parikkal", 11.9401, 79.4861, 11.7580, 79.4320),
        ("Ulundurpettai to Tiruchirappalli", 11.6917, 79.2925, 10.7905, 78.7047),
        # 2. Kerala Internal
        ("Kochi to Thrissur", 9.9312, 76.2673, 10.5276, 76.2144),
        # 3. Karnataka Internal
        ("Bengaluru to Mysuru", 12.9716, 77.5946, 12.2958, 76.6394),
        # 4. Goa Internal
        ("Panaji to Margao", 15.4909, 73.8278, 15.2832, 73.9862),
        # 5. Uttar Pradesh Internal & Neighbor Bridges (zero india_backbone!)
        ("Lucknow to Kanpur (UP)", 26.8467, 80.9462, 26.4499, 80.3319),
        ("Barua Sagar UP to Jhansi UP via MP (UP->MP->UP)", 25.412533, 78.663483, 25.4484, 78.5685),
        ("Agra to Jaipur (UP->RJ)", 27.1767, 78.0081, 26.9124, 75.7873),
        ("Varanasi to Patna (UP->BR)", 25.3176, 82.9739, 25.5941, 85.1376),
        # 6. South Cross-State Direct (zero india_backbone!)
        ("Chennai to Bengaluru (TN->KA)", 13.0827, 80.2707, 12.9716, 77.5946),
        ("Coimbatore to Kochi (TN->KL)", 11.0168, 76.9558, 9.9312, 76.2673),
        ("Hubballi to Panaji (KA->GA)", 15.3647, 75.1240, 15.4909, 73.8278),
        ("Chennai to Goa via Karnataka (TN->KA->GA)", 13.0827, 80.2707, 15.4909, 73.8278),
    ]

    print("\n========================================================")
    print("A* ROUTING ENGINE STATE-WISE VERIFICATION SUITE")
    print(f"Loaded Packs: {list(router.packs.keys())} | Backbone: {router.backbone_id} | Bridges: {router.shared_bridge_edges}")
    print("========================================================\n")

    assert router.backbone_id is None, f"Unexpected active backbone loaded in state-only mode: {router.backbone_id}"

    all_passed = True
    for name, s_lat, s_lng, d_lat, d_lng in test_routes:
        t0 = time.time()
        res = router.route_astar(s_lat, s_lng, d_lat, d_lng)
        calc_time_ms = (time.time() - t0) * 1000.0

        dijkstra_dist = router.route_dijkstra_reference(s_lat, s_lng, d_lat, d_lng)

        passed = res.success and res.distance_km is not None and res.distance_km > 0
        diff_from_dijkstra = abs(res.distance_km - dijkstra_dist) if (passed and dijkstra_dist > 0) else 0.0
        is_optimal = (diff_from_dijkstra <= 0.1) if dijkstra_dist > 0 else passed

        status = "PASSED" if (passed and is_optimal) else "FAILED"
        if not (passed and is_optimal):
            all_passed = False

        print(f"[{status}] {name} (pack={res.pack_id})")
        print(f"       Distance: {res.distance_km} km | Duration: {res.duration_text} ({res.duration_min} min)")
        print(f"       Dijkstra Ref: {dijkstra_dist:.2f} km (Diff: {diff_from_dijkstra:.2f} km) | Traversed Edges: {res.edge_count}")
        print(f"       Calc Time: {calc_time_ms:.2f} ms | Route Type: {res.route_type}")
        print(f"       Geometry Vertices: {len(res.coordinates)} | Cumulative Points: {len(res.cumulative_remaining_km)}\n")

        # Verify built West Bengal supports cross-state routing
    wb_route = router.route_astar(
        26.8467, 80.9462, 22.5726, 88.3639
    )

    wb_ok = (
        wb_route.success
        and wb_route.distance_km is not None
        and wb_route.distance_km > 0
    )

    if not wb_ok:
        all_passed = False

    print(
        f"[{'PASSED' if wb_ok else 'FAILED'}] "
        f"Lucknow -> Kolkata: "
        f"success={wb_route.success}, "
        f"distance={wb_route.distance_km}, "
        f"pack={wb_route.pack_id}"
    )    # Out-of-coverage point must return success=False and route_type='unavailable'
    oob = router.route_astar(0.0, 0.0, 13.0827, 80.2707)
    oob_ok = (not oob.success) and (oob.distance_km is None) and (oob.route_type == "unavailable")
    if not oob_ok:
        all_passed = False
    print(f"[{'PASSED' if oob_ok else 'FAILED'}] Out-of-coverage ocean point returns unavailable (never Haversine): "
          f"success={oob.success}, dist={oob.distance_km}, type={oob.route_type}\n")

    router.close()
    print(f"Overall Result: {'ALL TESTS PASSED' if all_passed else 'SOME TESTS FAILED'}")
    if not all_passed:
        sys.exit(1)


if __name__ == "__main__":
    run_tests()
