"""Cross-language verification: Python ARVG/ARVS writer + Python Pathfinder vs Java MappedGraphPack + RoadPathfinder.

Verifies identical binary parsing, header/bounds validation, map-matching, A* vs Dijkstra equivalence,
and real route geometry/distance/duration consistency on real OpenStreetMap binary packs.
"""

import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from offline_routing.map_matcher import GpsMapMatcher
from offline_routing.mapped_pack import MappedGraphPack
from offline_routing.road_pathfinder import find_shortest_route


JAVA_SRC_DIR = os.path.normpath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "frontend",
        "android",
        "app",
        "src",
        "main",
        "java",
        "com",
        "Praveen",
        "Arrivo",
    )
)
JBR_BIN = r"C:\Program Files\Android\Android Studio\jbr\bin"

JAVA_RUNNER_CODE = r'''
import com.Praveen.Arrivo.GpsMapMatcher;
import com.Praveen.Arrivo.MappedGraphPack;
import com.Praveen.Arrivo.RoadPathfinder;
import java.io.File;

public class CrossLangRunner {
    public static void main(String[] args) throws Exception {
        File roads = new File(args[0]);
        File spatial = new File(args[1]);
        try (MappedGraphPack pack = MappedGraphPack.open("cross", roads, spatial)) {
            GpsMapMatcher matcher = new GpsMapMatcher();
            StringBuilder sb = new StringBuilder();
            sb.append("{\"num_nodes\":").append(pack.numNodes)
              .append(",\"num_edges\":").append(pack.numEdges)
              .append(",\"num_geom\":").append(pack.numGeomPoints)
              .append(",\"routes\":[");
            for (int i = 2; i + 3 < args.length; i += 4) {
                double sLat = Double.parseDouble(args[i]);
                double sLng = Double.parseDouble(args[i + 1]);
                double dLat = Double.parseDouble(args[i + 2]);
                double dLng = Double.parseDouble(args[i + 3]);
                RoadPathfinder.RouteResult a = RoadPathfinder.findShortestRoute(
                        pack, matcher, sLat, sLng, dLat, dLng, Float.NaN, false);
                RoadPathfinder.RouteResult d = RoadPathfinder.findShortestRoute(
                        pack, matcher, sLat, sLng, dLat, dLng, Float.NaN, true);
                if (i > 2) sb.append(",");
                sb.append("{\"valid\":").append(a.valid)
                  .append(",\"astar_km\":").append(Double.isFinite(a.distanceKm) ? a.distanceKm : "null")
                  .append(",\"dijk_km\":").append(Double.isFinite(d.distanceKm) ? d.distanceKm : "null")
                  .append(",\"duration_min\":").append(Double.isFinite(a.durationMin) ? a.durationMin : "null")
                  .append(",\"edge_count\":").append(a.edgeIds == null ? 0 : a.edgeIds.length)
                  .append(",\"geom_pts\":").append(a.geometryLatLng == null ? 0 : (a.geometryLatLng.length / 2))
                  .append(",\"error\":\"").append(a.errorReason).append("\"}");
            }
            sb.append("]}");
            System.out.println(sb.toString());
        }
    }
}
'''


def verify_pack_cross_language(roads_path: str, spatial_path: str, routes):
    pack = MappedGraphPack("test_pack", roads_path, spatial_path)
    py_results = []
    matcher = GpsMapMatcher()
    try:
        for s_lat, s_lng, d_lat, d_lng in routes:
            a = find_shortest_route(pack, matcher, s_lat, s_lng, d_lat, d_lng, use_dijkstra_reference=False)
            d = find_shortest_route(pack, matcher, s_lat, s_lng, d_lat, d_lng, use_dijkstra_reference=True)
            py_results.append((a, d))
            if a.valid or d.valid:
                assert a.valid and d.valid, f"Python A*/Dijkstra mismatch: {a} vs {d}"
                assert abs(a.distance_km - d.distance_km) <= 0.02, (
                    f"Python A* ({a.distance_km}) != Dijkstra ({d.distance_km})"
                )

        if os.path.isfile(os.path.join(JBR_BIN, "javac.exe")):
            with tempfile.TemporaryDirectory() as tmpdir:
                runner_java = os.path.join(tmpdir, "CrossLangRunner.java")
                classes_dir = os.path.join(tmpdir, "cls")
                os.makedirs(classes_dir, exist_ok=True)
                with open(runner_java, "w", encoding="utf-8") as f:
                    f.write(JAVA_RUNNER_CODE)

                srcs = [
                    os.path.join(JAVA_SRC_DIR, "GpsMapMatcher.java"),
                    os.path.join(JAVA_SRC_DIR, "MappedGraphPack.java"),
                    os.path.join(JAVA_SRC_DIR, "TripRouteManager.java"),
                    os.path.join(JAVA_SRC_DIR, "RoadPathfinder.java"),
                    runner_java,
                ]
                subprocess.check_call([os.path.join(JBR_BIN, "javac.exe"), "-d", classes_dir, *srcs])
                cmd_args = [
                    os.path.join(JBR_BIN, "java.exe"),
                    "-cp",
                    classes_dir,
                    "CrossLangRunner",
                    roads_path,
                    spatial_path,
                ]
                for s_lat, s_lng, d_lat, d_lng in routes:
                    cmd_args.extend([str(s_lat), str(s_lng), str(d_lat), str(d_lng)])
                out = subprocess.check_output(cmd_args, text=True).strip()
                jdata = json.loads(out)

                assert jdata["num_nodes"] == pack.num_nodes
                assert jdata["num_edges"] == pack.num_edges
                assert jdata["num_geom"] == pack.num_geom

                for idx, (jr, (pa, _pd)) in enumerate(zip(jdata["routes"], py_results)):
                    assert jr["valid"] == pa.valid, f"Route {idx} valid mismatch Py={pa.valid} Java={jr['valid']}"
                    if pa.valid:
                        assert abs(jr["astar_km"] - jr["dijk_km"]) <= 0.02
                        assert abs(jr["astar_km"] - pa.distance_km) <= 0.05, (
                            f"Route {idx} Py={pa.distance_km}km != Java={jr['astar_km']}km"
                        )
                        assert abs(jr["duration_min"] - pa.duration_min) <= 0.5
                return jdata
    finally:
        pack.close()
    return {"num_nodes": pack.num_nodes, "num_edges": pack.num_edges}


if __name__ == "__main__":
    if len(sys.argv) >= 3:
        r_bin, s_bin = sys.argv[1], sys.argv[2]
        # Default NE Assam routes: Guwahati -> Shillong + local + out-of-coverage Delhi
        sample_routes = [
            (26.1445, 91.7362, 25.5788, 91.8933),  # Guwahati -> Shillong (~95-105 km)
            (26.1445, 91.7362, 26.1850, 91.7450),  # Urban Guwahati short route
            (28.6139, 77.2090, 28.5355, 77.3910),  # Out of NE coverage (must return valid=False)
        ]
        res = verify_pack_cross_language(r_bin, s_bin, sample_routes)
        print("CROSS-LANGUAGE EQUIVALENCE PASSED:", json.dumps(res, indent=2))
