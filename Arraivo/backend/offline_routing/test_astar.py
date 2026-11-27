"""
Verification test script for A* Routing Engine.
Tests routes across India and compares A* against Dijkstra ground truth.
"""

import os
import sys
import time

_DIR = os.path.dirname(os.path.abspath(__file__))
_BACKEND_DIR = os.path.dirname(_DIR)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)
# Remove offline_routing dir from path to avoid relative-import conflicts
if _DIR in sys.path:
    sys.path.remove(_DIR)

from offline_routing.astar_router import AStarRouter

def run_tests():
    dist_dir = os.path.join(_DIR, "dist")
    roads_bin = os.path.join(dist_dir, "india_backbone_roads.bin")
    spatial_bin = os.path.join(dist_dir, "india_backbone_spatial.bin")

    router = AStarRouter(roads_bin, spatial_bin, dist_dir=dist_dir)

    test_routes = [
        # 1. Tamil Nadu Local & Highway (Chennai & Parikkal & Ulundurpettai)
        ("Chennai Central to Egmore", 13.0827, 80.2707, 13.0784, 80.2608),
        ("Villupuram to Parikkal", 11.9401, 79.4861, 11.7580, 79.4320),
        ("Parikkal to Ulundurpettai", 11.7580, 79.4320, 11.6917, 79.2925),
        ("Ulundurpettai to Tiruchirappalli", 11.6917, 79.2925, 10.7905, 78.7047),
        # 2. Inter-State South (Chennai to Bengaluru)
        ("Chennai to Bengaluru", 13.0827, 80.2707, 12.9716, 77.5946),
        # 3. Kerala Corridor (Coimbatore to Kochi)
        ("Coimbatore to Kochi", 11.0168, 76.9558, 9.9312, 76.2673),
        # 4. Karnataka Expressway (Bengaluru to Mysuru)
        ("Bengaluru to Mysuru", 12.9716, 77.5946, 12.2958, 76.6394),
        # 5. Andhra & Telangana (Hyderabad to Vijayawada)
        ("Hyderabad to Vijayawada", 17.4375, 78.4483, 16.5062, 80.6480),
        # 6. Maharashtra Expressway (Mumbai to Pune)
        ("Mumbai to Pune", 18.9401, 72.8347, 18.5289, 73.8744),
        # 7. Delhi NCR (New Delhi to Gurugram)
        ("New Delhi to Gurugram", 28.6328, 77.2197, 28.4950, 77.0895),
        # 8. North-East Corridor (Guwahati to Shillong)
        ("Guwahati to Shillong", 26.1445, 91.7362, 25.5788, 91.8933),
        # 9. Cross-Region Local -> Backbone -> Local (Madurai to Mumbai)
        ("Chennai to Hyderabad", 13.0827, 80.2707, 17.3850, 78.4867),
    ]

    print("\n========================================================")
    print("A* ROUTING ENGINE NATIONWIDE TEST SUITE")
    print(f"Loaded Packs: {list(router.packs.keys())}")
    print("========================================================\n")

    all_passed = True
    for name, s_lat, s_lng, d_lat, d_lng in test_routes:
        t0 = time.time()
        res = router.route_astar(s_lat, s_lng, d_lat, d_lng)
        calc_time_ms = (time.time() - t0) * 1000.0

        # Dijkstra ground-truth comparison (when within single pack)
        dijkstra_dist = router.route_dijkstra_reference(s_lat, s_lng, d_lat, d_lng)

        passed = res.success and res.distance_km is not None and res.distance_km > 0
        diff_from_dijkstra = abs(res.distance_km - dijkstra_dist) if (passed and dijkstra_dist > 0) else 0.0
        # Allow slight difference only when route spans stitched backbone + local packs
        tol = 5.0 if res.pack_id == "india_backbone+local" else 0.5
        is_optimal = (diff_from_dijkstra <= tol) if dijkstra_dist > 0 else passed

        status = "PASSED" if (passed and is_optimal) else "FAILED"
        if not (passed and is_optimal):
            all_passed = False

        print(f"[{status}] {name} (pack={res.pack_id})")
        print(f"       Distance: {res.distance_km:.2f} km | Duration: {res.duration_text} ({res.duration_min} min)")
        print(f"       Dijkstra Ref: {dijkstra_dist:.2f} km (Diff: {diff_from_dijkstra:.2f} km) | Traversed Edges: {res.edge_count}")
        print(f"       Calc Time: {calc_time_ms:.2f} ms | Route Type: {res.route_type}")
        print(f"       Geometry Vertices: {len(res.coordinates)} | Cumulative Points: {len(res.cumulative_remaining_km)}\n")

    # 10. Negative Check: Out-of-coverage point must return success=False and route_type='unavailable'
    oob = router.route_astar(0.0, 0.0, 13.0827, 80.2707)
    oob_ok = (not oob.success) and (oob.distance_km is None) and (oob.route_type == "unavailable")
    if not oob_ok:
        all_passed = False
    print(f"[{'PASSED' if oob_ok else 'FAILED'}] Out-of-coverage ocean point returns unavailable (never Haversine): "
          f"success={oob.success}, dist={oob.distance_km}, type={oob.route_type}\n")

    print(f"Overall Result: {'ALL TESTS PASSED' if all_passed else 'SOME TESTS FAILED'}")
    if not all_passed:
        sys.exit(1)

if __name__ == "__main__":
    run_tests()
