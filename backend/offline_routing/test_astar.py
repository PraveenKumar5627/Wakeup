"""
Verification test script for A* Routing Engine.
Tests routes across India and compares A* against Dijkstra ground truth.
"""

import os
import sys
import time

_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIR not in sys.path:
    sys.path.insert(0, _DIR)

from astar_router import AStarRouter

def run_tests():
    roads_bin = os.path.join(_DIR, "dist", "india_roads.bin")
    spatial_bin = os.path.join(_DIR, "dist", "india_spatial_index.bin")

    router = AStarRouter(roads_bin, spatial_bin)

    test_routes = [
        # 1. Tamil Nadu Highway (Parikkal & Ulundurpettai)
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
    ]

    print("\n========================================================")
    print("A* ROUTING ENGINE NATIONWIDE TEST SUITE")
    print("========================================================\n")

    all_passed = True
    for name, s_lat, s_lng, d_lat, d_lng in test_routes:
        t0 = time.time()
        res = router.route_astar(s_lat, s_lng, d_lat, d_lng)
        calc_time_ms = (time.time() - t0) * 1000.0

        # Dijkstra ground-truth comparison
        dijkstra_dist = router.route_dijkstra_reference(s_lat, s_lng, d_lat, d_lng)

        passed = res.success and res.distance_km > 0
        diff_from_dijkstra = abs(res.distance_km - dijkstra_dist) if dijkstra_dist > 0 else 0.0
        # Allow slight difference due to entry/exit projection snapping offsets
        is_optimal = diff_from_dijkstra <= 2.0

        status = "PASSED" if (passed and is_optimal) else "FAILED"
        if not (passed and is_optimal):
            all_passed = False

        print(f"[{status}] {name}")
        print(f"       Distance: {res.distance_km:.2f} km | Duration: {res.duration_text} ({res.duration_min} min)")
        print(f"       Dijkstra Ref: {dijkstra_dist:.2f} km (Diff: {diff_from_dijkstra:.2f} km) | Traversed Edges: {res.edge_count}")
        print(f"       Calc Time: {calc_time_ms:.2f} ms | Route Type: {res.route_type}")
        print(f"       Geometry Vertices: {len(res.coordinates)} | Cumulative Points: {len(res.cumulative_remaining_km)}\n")

    print(f"Overall Result: {'ALL TESTS PASSED' if all_passed else 'SOME TESTS FAILED'}")

if __name__ == "__main__":
    run_tests()
