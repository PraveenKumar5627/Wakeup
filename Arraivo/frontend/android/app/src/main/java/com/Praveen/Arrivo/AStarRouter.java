package com.Praveen.Arrivo;

import android.content.Context;
import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.channels.FileChannel;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.PriorityQueue;
import java.util.Set;

/**
 * AStarRouter
 *
 * High-performance native Android A* shortest-path routing engine.
 * Reads memory-mapped or buffered binary files:
 * - india_roads.bin (Nodes, CSR Directed Edges, Intermediate Polyline Geometries)
 * - india_spatial_index.bin (2D Uniform Grid Spatial Index)
 *
 * Features:
 * - Admissible Haversine distance heuristic: f(n) = g(n) + h(n)
 * - Sub-millisecond coordinate snapping to nearest road segment
 * - Directed graph traversal respecting one-way directions
 * - Exact sum-of-edges road distance calculation
 * - Fully offline operation with zero external dependencies
 */
public class AStarRouter {
    private static final String TAG = "AStarRouter";

    private static final byte[] ROADS_MAGIC = new byte[]{'A', 'R', 'V', 'G'};
    private static final byte[] SPATIAL_MAGIC = new byte[]{'A', 'R', 'V', 'S'};

    public static class SnapResult {
        public final int edgeId;
        public final int uIdx;
        public final int vIdx;
        public final double projLat;
        public final double projLng;
        public final double distToProjMeters;
        public final double uToProjDistMeters;
        public final double projToVDistMeters;
        public final double edgeLengthMeters;
        public final int oneway;
        public final double[][] shapeCoords; // [[lat, lng], ...]

        public SnapResult(
            int edgeId, int uIdx, int vIdx, double projLat, double projLng,
            double distToProjMeters, double uToProjDistMeters, double projToVDistMeters,
            double edgeLengthMeters, int oneway, double[][] shapeCoords
        ) {
            this.edgeId = edgeId;
            this.uIdx = uIdx;
            this.vIdx = vIdx;
            this.projLat = projLat;
            this.projLng = projLng;
            this.distToProjMeters = distToProjMeters;
            this.uToProjDistMeters = uToProjDistMeters;
            this.projToVDistMeters = projToVDistMeters;
            this.edgeLengthMeters = edgeLengthMeters;
            this.oneway = oneway;
            this.shapeCoords = shapeCoords;
        }
    }

    public static class RouteResult {
        public final boolean success;
        public final double distanceKm;
        public final double durationMin;
        public final String durationText;
        public final String routeType;
        public final double[][] coordinates; // [[lng, lat], ...]
        public final double[] cumulativeRemainingKm;
        public final int edgeCount;
        public final double calculationTimeMs;
        public final String message;

        public RouteResult(
            boolean success, double distanceKm, double durationMin, String durationText,
            String routeType, double[][] coordinates, double[] cumulativeRemainingKm,
            int edgeCount, double calculationTimeMs, String message
        ) {
            this.success = success;
            this.distanceKm = distanceKm;
            this.durationMin = durationMin;
            this.durationText = durationText;
            this.routeType = routeType;
            this.coordinates = coordinates;
            this.cumulativeRemainingKm = cumulativeRemainingKm;
            this.edgeCount = edgeCount;
            this.calculationTimeMs = calculationTimeMs;
            this.message = message;
        }
    }

    private static class PQNode {
        final double f;
        final double g;
        final int u;
        final int inEdge;

        PQNode(double f, double g, int u, int inEdge) {
            this.f = f;
            this.g = g;
            this.u = u;
            this.inEdge = inEdge;
        }
    }

    private int numNodes = 0;
    private int numEdges = 0;
    private int numGeom = 0;

    private long[] nodeOsmIds;
    private float[] nodeLats;
    private float[] nodeLngs;
    private int[] firstEdgeOffsets;

    private int[] edgeUIdx;
    private int[] edgeTargetIdx;
    private float[] edgeLengthMeters;
    private byte[] edgeHwType;
    private byte[] edgeOneway;
    private byte[] edgeMaxSpeed;
    private int[] edgeGeomOffset;
    private short[] edgeGeomLength;

    private float[] geomLats;
    private float[] geomLngs;

    private float spatialMinLat = 0f;
    private float spatialMinLng = 0f;
    private float spatialMaxLat = 0f;
    private float spatialMaxLng = 0f;
    private float spatialCellSize = 0.1f;
    private int spatialRows = 0;
    private int spatialCols = 0;
    private int[] cellOffsets;
    private int[] cellEntries;

    private boolean isLoaded = false;

    private static volatile AStarRouter sInstance = null;

    public static synchronized AStarRouter getInstance(Context context) {
        if (sInstance == null && context != null) {
            File offlineDir = new File(context.getFilesDir(), "offline_graph");
            File roadsFile = new File(offlineDir, "india_roads.bin");
            File spatialFile = new File(offlineDir, "india_spatial_index.bin");
            if (roadsFile.exists() && spatialFile.exists()) {
                try {
                    sInstance = new AStarRouter(roadsFile.getAbsolutePath(), spatialFile.getAbsolutePath());
                } catch (Exception e) {
                    Log.w(TAG, "Failed to load AStarRouter singleton: " + e.getMessage());
                }
            }
        }
        return sInstance;
    }

    public static synchronized void reloadInstance(Context context) {
        sInstance = null;
        getInstance(context);
    }

    public AStarRouter(String roadsBinPath, String spatialBinPath) throws Exception {
        loadBinaries(roadsBinPath, spatialBinPath);
    }

    public boolean isLoaded() {
        return isLoaded;
    }

    private void loadBinaries(String roadsBinPath, String spatialBinPath) throws Exception {
        long t0 = System.currentTimeMillis();

        // 1. Load india_roads.bin
        File roadsFile = new File(roadsBinPath);
        if (!roadsFile.exists()) {
            throw new Exception("Roads binary not found at: " + roadsBinPath);
        }

        try (FileInputStream fis = new FileInputStream(roadsFile);
             FileChannel channel = fis.getChannel()) {
            ByteBuffer bb = ByteBuffer.allocateDirect((int) roadsFile.length());
            channel.read(bb);
            bb.flip();
            bb.order(ByteOrder.LITTLE_ENDIAN);

            byte[] magic = new byte[4];
            bb.get(magic);
            if (!Arrays.equals(magic, ROADS_MAGIC)) {
                throw new Exception("Invalid ROADS_MAGIC");
            }

            int version = bb.getInt();
            int flags = bb.getInt();
            numNodes = bb.getInt();
            numEdges = bb.getInt();
            numGeom = bb.getInt();

            float minLat = bb.getFloat();
            float minLng = bb.getFloat();
            float maxLat = bb.getFloat();
            float maxLng = bb.getFloat();

            // Skip 24 bytes reserved
            bb.position(bb.position() + 24);

            // Read Nodes (numNodes * 16 bytes: long osmId, float lat, float lng)
            nodeOsmIds = new long[numNodes];
            nodeLats = new float[numNodes];
            nodeLngs = new float[numNodes];
            for (int i = 0; i < numNodes; i++) {
                nodeOsmIds[i] = bb.getLong();
                nodeLats[i] = bb.getFloat();
                nodeLngs[i] = bb.getFloat();
            }

            // Read CSR first_edge_offsets ((numNodes + 1) * 4 bytes)
            firstEdgeOffsets = new int[numNodes + 1];
            for (int i = 0; i <= numNodes; i++) {
                firstEdgeOffsets[i] = bb.getInt();
            }

            // Read Edges (numEdges * 24 bytes: int id, int target, float len, byte hw, byte oneway, byte speed, byte flags, int gOff, short gLen, short res)
            edgeUIdx = new int[numEdges];
            for (int u = 0; u < numNodes; u++) {
                int start = firstEdgeOffsets[u];
                int end = firstEdgeOffsets[u + 1];
                for (int k = start; k < end; k++) {
                    edgeUIdx[k] = u;
                }
            }

            edgeTargetIdx = new int[numEdges];
            edgeLengthMeters = new float[numEdges];
            edgeHwType = new byte[numEdges];
            edgeOneway = new byte[numEdges];
            edgeMaxSpeed = new byte[numEdges];
            edgeGeomOffset = new int[numEdges];
            edgeGeomLength = new short[numEdges];

            for (int j = 0; j < numEdges; j++) {
                int eid = bb.getInt();
                edgeTargetIdx[j] = bb.getInt();
                edgeLengthMeters[j] = bb.getFloat();
                edgeHwType[j] = bb.get();
                edgeOneway[j] = bb.get();
                edgeMaxSpeed[j] = bb.get();
                byte flg = bb.get();
                edgeGeomOffset[j] = bb.getInt();
                edgeGeomLength[j] = bb.getShort();
                short res = bb.getShort();
            }

            // Read Geometries (numGeom * 8 bytes: float lat, float lng)
            if (numGeom > 0) {
                geomLats = new float[numGeom];
                geomLngs = new float[numGeom];
                for (int g = 0; g < numGeom; g++) {
                    geomLats[g] = bb.getFloat();
                    geomLngs[g] = bb.getFloat();
                }
            }
        }

        // 2. Load india_spatial_index.bin
        File spatialFile = new File(spatialBinPath);
        if (!spatialFile.exists()) {
            throw new Exception("Spatial index binary not found at: " + spatialBinPath);
        }

        try (FileInputStream fis = new FileInputStream(spatialFile);
             FileChannel channel = fis.getChannel()) {
            ByteBuffer bb = ByteBuffer.allocateDirect((int) spatialFile.length());
            channel.read(bb);
            bb.flip();
            bb.order(ByteOrder.LITTLE_ENDIAN);

            byte[] sMagic = new byte[4];
            bb.get(sMagic);
            if (!Arrays.equals(sMagic, SPATIAL_MAGIC)) {
                throw new Exception("Invalid SPATIAL_MAGIC");
            }

            int sVer = bb.getInt();
            spatialMinLat = bb.getFloat();
            spatialMinLng = bb.getFloat();
            spatialMaxLat = bb.getFloat();
            spatialMaxLng = bb.getFloat();
            spatialCellSize = bb.getFloat();
            spatialRows = bb.getShort() & 0xFFFF;
            spatialCols = bb.getShort() & 0xFFFF;
            int totalEntries = bb.getInt();

            int totalCells = spatialRows * spatialCols;
            cellOffsets = new int[totalCells + 1];
            for (int i = 0; i <= totalCells; i++) {
                cellOffsets[i] = bb.getInt();
            }

            cellEntries = new int[totalEntries];
            for (int j = 0; j < totalEntries; j++) {
                cellEntries[j] = bb.getInt();
            }
        }

        isLoaded = true;
        Log.i(TAG, String.format("AStarRouter loaded successfully in %d ms: Nodes=%d, Edges=%d, Grid=%dx%d",
            (System.currentTimeMillis() - t0), numNodes, numEdges, spatialRows, spatialCols));
    }

    public static double haversineM(double lat1, double lon1, double lat2, double lon2) {
        if (Math.abs(lat1 - lat2) < 0.000005 && Math.abs(lon1 - lon2) < 0.000005) {
            return 0.0;
        }
        final double R = 6371000.0;
        double dLat = Math.toRadians(lat2 - lat1);
        double dLon = Math.toRadians(lon2 - lon1);
        double a = Math.sin(dLat / 2.0) * Math.sin(dLat / 2.0) +
                   Math.cos(Math.toRadians(lat1)) * Math.cos(Math.toRadians(lat2)) *
                   Math.sin(dLon / 2.0) * Math.sin(dLon / 2.0);
        double c = 2.0 * Math.atan2(Math.sqrt(Math.min(1.0, Math.max(0.0, a))),
                                    Math.sqrt(Math.max(0.0, 1.0 - a)));
        return R * c;
    }

    public SnapResult snapToNearestEdge(double lat, double lng) {
        return snapToNearestEdge(lat, lng, 2);
    }

    public SnapResult snapToNearestEdge(double lat, double lng, int searchRadiusCells) {
        if (!isLoaded || numEdges == 0) return null;

        int rCenter = (int) ((lat - spatialMinLat) / spatialCellSize);
        int cCenter = (int) ((lng - spatialMinLng) / spatialCellSize);

        Set<Integer> candidateEdgeIds = new HashSet<>();
        for (int dr = -searchRadiusCells; dr <= searchRadiusCells; dr++) {
            int r = rCenter + dr;
            if (r >= 0 && r < spatialRows) {
                for (int dc = -searchRadiusCells; dc <= searchRadiusCells; dc++) {
                    int c = cCenter + dc;
                    if (c >= 0 && c < spatialCols) {
                        int cellIdx = r * spatialCols + c;
                        int start = cellOffsets[cellIdx];
                        int end = cellOffsets[cellIdx + 1];
                        for (int k = start; k < end; k++) {
                            candidateEdgeIds.add(cellEntries[k]);
                        }
                    }
                }
            }
        }

        if (candidateEdgeIds.isEmpty()) {
            int limit = Math.min(numEdges, 500);
            for (int i = 0; i < limit; i++) candidateEdgeIds.add(i);
        }

        int bestEdgeId = -1;
        double bestDistM = Double.MAX_VALUE;
        double bestProjLat = lat;
        double bestProjLng = lng;
        double bestUToProjM = 0.0;

        for (int eid : candidateEdgeIds) {
            if (eid < 0 || eid >= numEdges) continue;
            int u = edgeUIdx[eid];
            int v = edgeTargetIdx[eid];
            int gOff = edgeGeomOffset[eid];
            int gLen = edgeGeomLength[eid];

            int totalPts = 2 + (gLen > 0 ? gLen : 0);
            double[] ptsLat = new double[totalPts];
            double[] ptsLng = new double[totalPts];

            ptsLat[0] = nodeLats[u];
            ptsLng[0] = nodeLngs[u];
            if (gLen > 0) {
                for (int k = 0; k < gLen; k++) {
                    ptsLat[1 + k] = geomLats[gOff + k];
                    ptsLng[1 + k] = geomLngs[gOff + k];
                }
            }
            ptsLat[totalPts - 1] = nodeLats[v];
            ptsLng[totalPts - 1] = nodeLngs[v];

            double accumEdgeM = 0.0;
            for (int segI = 0; segI < totalPts - 1; segI++) {
                double p1Lat = ptsLat[segI];
                double p1Lng = ptsLng[segI];
                double p2Lat = ptsLat[segI + 1];
                double p2Lng = ptsLng[segI + 1];
                double segLenM = haversineM(p1Lat, p1Lng, p2Lat, p2Lng);

                double midLatRad = Math.toRadians((p1Lat + p2Lat) / 2.0);
                double cosLat = Math.cos(midLatRad);
                double dx = (p2Lng - p1Lng) * cosLat;
                double dy = p2Lat - p1Lat;
                double px = (lng - p1Lng) * cosLat;
                double py = lat - p1Lat;

                double segSq = dx * dx + dy * dy;
                double frac = 0.0;
                if (segSq > 1e-12) {
                    frac = Math.max(0.0, Math.min(1.0, (px * dx + py * dy) / segSq));
                }

                double projLat = p1Lat + frac * (p2Lat - p1Lat);
                double projLng = p1Lng + frac * (p2Lng - p1Lng);
                double distM = haversineM(lat, lng, projLat, projLng);

                if (distM < bestDistM) {
                    bestDistM = distM;
                    bestEdgeId = eid;
                    bestProjLat = projLat;
                    bestProjLng = projLng;
                    bestUToProjM = accumEdgeM + (frac * segLenM);
                }

                accumEdgeM += segLenM;
            }
        }

        if (bestEdgeId == -1) return null;

        double edgeLen = edgeLengthMeters[bestEdgeId];
        double bestProjToVM = Math.max(0.0, edgeLen - bestUToProjM);

        int u = edgeUIdx[bestEdgeId];
        int v = edgeTargetIdx[bestEdgeId];
        int gOff = edgeGeomOffset[bestEdgeId];
        int gLen = edgeGeomLength[bestEdgeId];
        int totalPts = 2 + (gLen > 0 ? gLen : 0);
        double[][] shape = new double[totalPts][2];
        shape[0][0] = nodeLats[u];
        shape[0][1] = nodeLngs[u];
        if (gLen > 0) {
            for (int k = 0; k < gLen; k++) {
                shape[1 + k][0] = geomLats[gOff + k];
                shape[1 + k][1] = geomLngs[gOff + k];
            }
        }
        shape[totalPts - 1][0] = nodeLats[v];
        shape[totalPts - 1][1] = nodeLngs[v];

        return new SnapResult(
            bestEdgeId, u, v, bestProjLat, bestProjLng, bestDistM,
            bestUToProjM, bestProjToVM, edgeLen, edgeOneway[bestEdgeId], shape
        );
    }

    public RouteResult routeAStar(double startLat, double startLng, double destLat, double destLng) {
        long t0 = System.currentTimeMillis();

        SnapResult snapStart = snapToNearestEdge(startLat, startLng);
        SnapResult snapDest = snapToNearestEdge(destLat, destLng);

        if (snapStart == null || snapDest == null) {
            double straightKm = Math.round((haversineM(startLat, startLng, destLat, destLng) / 1000.0) * 100.0) / 100.0;
            double durMin = Math.round(Math.max(1.0, (straightKm / 45.0) * 60.0) * 10.0) / 10.0;
            String durText = durMin < 60 ? ((int) durMin + " min") : (((int) durMin / 60) + " hr " + ((int) durMin % 60) + " min");
            return new RouteResult(
                false, straightKm, durMin, durText, "straight_line",
                new double[][]{{startLng, startLat}, {destLng, destLat}},
                new double[]{straightKm, 0.0}, 0, (System.currentTimeMillis() - t0),
                "Could not snap coordinates onto offline road network"
            );
        }

        // Special Case: Same road edge
        if (snapStart.edgeId == snapDest.edgeId && snapStart.uToProjDistMeters <= snapDest.uToProjDistMeters) {
            double segmentM = snapDest.uToProjDistMeters - snapStart.uToProjDistMeters;
            double totalKm = Math.round(((snapStart.distToProjMeters + segmentM + snapDest.distToProjMeters) / 1000.0) * 100.0) / 100.0;
            double durMin = Math.round(Math.max(1.0, (totalKm / 45.0) * 60.0) * 10.0) / 10.0;
            String durText = durMin < 60 ? ((int) durMin + " min") : (((int) durMin / 60) + " hr " + ((int) durMin % 60) + " min");
            double[][] coords = new double[][]{
                {startLng, startLat},
                {snapStart.projLng, snapStart.projLat},
                {snapDest.projLng, snapDest.projLat},
                {destLng, destLat}
            };
            double[] cum = new double[]{totalKm, Math.round((segmentM / 1000.0) * 100.0) / 100.0, 0.0, 0.0};
            return new RouteResult(true, totalKm, durMin, durText, "road", coords, cum, 1, (System.currentTimeMillis() - t0), "Same segment");
        }

        // Priority Queue with Min-Heap
        final int TARGET_NODE = -1;
        PriorityQueue<PQNode> pq = new PriorityQueue<>(Comparator.comparingDouble(a -> a.f));
        Map<Integer, Double> gScores = new HashMap<>();
        Map<Integer, Integer> parentEdge = new HashMap<>();
        Map<Integer, Integer> parentNode = new HashMap<>();

        // Start entry nodes
        double gInitV = snapStart.distToProjMeters + snapStart.projToVDistMeters;
        double hInitV = haversineM(nodeLats[snapStart.vIdx], nodeLngs[snapStart.vIdx], snapDest.projLat, snapDest.projLng);
        pq.add(new PQNode(gInitV + hInitV, gInitV, snapStart.vIdx, snapStart.edgeId));
        gScores.put(snapStart.vIdx, gInitV);

        if (snapStart.oneway == 0) {
            double gInitU = snapStart.distToProjMeters + snapStart.uToProjDistMeters;
            double hInitU = haversineM(nodeLats[snapStart.uIdx], nodeLngs[snapStart.uIdx], snapDest.projLat, snapDest.projLng);
            pq.add(new PQNode(gInitU + hInitU, gInitU, snapStart.uIdx, snapStart.edgeId));
            gScores.put(snapStart.uIdx, gInitU);
        }

        boolean reachedTarget = false;
        int iterations = 0;
        final int MAX_ITER = 250000;

        while (!pq.isEmpty() && iterations < MAX_ITER) {
            iterations++;
            PQNode curr = pq.poll();
            if (curr == null) break;

            if (curr.g > gScores.getOrDefault(curr.u, Double.MAX_VALUE)) {
                continue;
            }

            if (curr.u == TARGET_NODE) {
                reachedTarget = true;
                break;
            }

            // Connection to TARGET
            if (curr.u == snapDest.uIdx) {
                double cost = curr.g + snapDest.uToProjDistMeters;
                if (cost < gScores.getOrDefault(TARGET_NODE, Double.MAX_VALUE)) {
                    gScores.put(TARGET_NODE, cost);
                    parentEdge.put(TARGET_NODE, snapDest.edgeId);
                    parentNode.put(TARGET_NODE, curr.u);
                    pq.add(new PQNode(cost, cost, TARGET_NODE, snapDest.edgeId));
                }
            }
            if (snapDest.oneway == 0 && curr.u == snapDest.vIdx) {
                double cost = curr.g + snapDest.projToVDistMeters;
                if (cost < gScores.getOrDefault(TARGET_NODE, Double.MAX_VALUE)) {
                    gScores.put(TARGET_NODE, cost);
                    parentEdge.put(TARGET_NODE, snapDest.edgeId);
                    parentNode.put(TARGET_NODE, curr.u);
                    pq.add(new PQNode(cost, cost, TARGET_NODE, snapDest.edgeId));
                }
            }

            // Relax outgoing edges from node u
            int startE = firstEdgeOffsets[curr.u];
            int endE = firstEdgeOffsets[curr.u + 1];

            for (int eIdx = startE; eIdx < endE; eIdx++) {
                int nxt = edgeTargetIdx[eIdx];
                double eLen = edgeLengthMeters[eIdx];
                double newG = curr.g + eLen;

                if (newG < gScores.getOrDefault(nxt, Double.MAX_VALUE)) {
                    gScores.put(nxt, newG);
                    parentEdge.put(nxt, eIdx);
                    parentNode.put(nxt, curr.u);
                    double h = haversineM(nodeLats[nxt], nodeLngs[nxt], snapDest.projLat, snapDest.projLng);
                    pq.add(new PQNode(newG + h, newG, nxt, eIdx));
                }
            }
        }

        if (reachedTarget) {
            List<Integer> pathEdges = new ArrayList<>();
            int curr = TARGET_NODE;
            while (parentNode.containsKey(curr)) {
                int eId = parentEdge.get(curr);
                if (curr != TARGET_NODE) {
                    pathEdges.add(eId);
                }
                curr = parentNode.get(curr);
            }
            // Reverse to obtain order from start to finish
            List<Integer> reversedEdges = new ArrayList<>();
            for (int i = pathEdges.size() - 1; i >= 0; i--) {
                reversedEdges.add(pathEdges.get(i));
            }

            List<double[]> coordsList = new ArrayList<>();
            coordsList.add(new double[]{startLng, startLat});
            coordsList.add(new double[]{snapStart.projLng, snapStart.projLat});

            for (int eid : reversedEdges) {
                int gOff = edgeGeomOffset[eid];
                int gLen = edgeGeomLength[eid];
                if (gLen > 0) {
                    for (int k = 0; k < gLen; k++) {
                        coordsList.add(new double[]{geomLngs[gOff + k], geomLats[gOff + k]});
                    }
                }
                int v = edgeTargetIdx[eid];
                coordsList.add(new double[]{nodeLngs[v], nodeLats[v]});
            }

            coordsList.add(new double[]{snapDest.projLng, snapDest.projLat});
            coordsList.add(new double[]{destLng, destLat});

            double totalRoadM = gScores.get(TARGET_NODE) + snapDest.distToProjMeters;
            double totalKm = Math.round((totalRoadM / 1000.0) * 100.0) / 100.0;
            double durMin = Math.round(Math.max(1.0, (totalKm / 50.0) * 60.0) * 10.0) / 10.0;
            String durText = durMin < 60 ? ((int) durMin + " min") : (((int) durMin / 60) + " hr " + ((int) durMin % 60) + " min");

            int nCoords = coordsList.size();
            double[][] coordsArr = new double[nCoords][2];
            for (int i = 0; i < nCoords; i++) coordsArr[i] = coordsList.get(i);

            double[] cumRem = new double[nCoords];
            double running = 0.0;
            for (int i = nCoords - 2; i >= 0; i--) {
                double seg = haversineM(coordsArr[i][1], coordsArr[i][0], coordsArr[i + 1][1], coordsArr[i + 1][0]) / 1000.0;
                running += seg;
                cumRem[i] = Math.round(running * 100.0) / 100.0;
            }

            return new RouteResult(
                true, totalKm, durMin, durText, "road", coordsArr, cumRem,
                reversedEdges.size(), (System.currentTimeMillis() - t0),
                "Offline A* route found"
            );
        }

        // Disconnected fallback
        double straightKm = Math.round((haversineM(startLat, startLng, destLat, destLng) / 1000.0) * 100.0) / 100.0;
        double durMin = Math.round(Math.max(1.0, (straightKm / 45.0) * 60.0) * 10.0) / 10.0;
        String durText = durMin < 60 ? ((int) durMin + " min") : (((int) durMin / 60) + " hr " + ((int) durMin % 60) + " min");
        return new RouteResult(
            false, straightKm, durMin, durText, "straight_line",
            new double[][]{{startLng, startLat}, {destLng, destLat}},
            new double[]{straightKm, 0.0}, 0, (System.currentTimeMillis() - t0),
            "Disconnected road network"
        );
    }
}
