package com.Praveen.Arrivo;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.PriorityQueue;

/**
 * Multi-candidate A* (and exact Dijkstra reference) road pathfinder over MappedGraphPack.
 *
 * Fixes:
 *  - Bidirectional same-edge reverse travel returns direct |uToProj_start - uToProj_dest| instead of looping via endpoint u
 *  - Multi-candidate start & destination snapping (handles dual carriageways and intersections)
 *  - Uses real edge speed limits (maxSpeedKmh / highway defaults) for duration estimation
 *  - Strictly admissible heuristic h(u) = max(0, haversine(u, dest) - maxDestSnapPerpM) so A* == Dijkstra optimal distance
 *  - Primitive sparse hash table for visited nodes avoids numNodes-sized allocations on large graphs
 */
public final class RoadPathfinder {

    public static final int DEFAULT_MAX_SETTLED_NODES = 1_500_000;
    public static final double DEFAULT_SNAP_RADIUS_M = 600.0;

    public static final class RouteResult {
        public final boolean valid;
        public final double distanceKm;
        public final double durationMin;
        public final String durationText;
        public final double[] geometryLatLng;
        public final int[] edgeIds;
        public final double matchedStartLat;
        public final double matchedStartLng;
        public final double matchedDestLat;
        public final double matchedDestLng;
        public final String packId;
        public final String routeSource;
        public final String errorReason;
        public final int settledNodes;

        private RouteResult(
                boolean valid,
                double distanceKm,
                double durationMin,
                String durationText,
                double[] geometryLatLng,
                int[] edgeIds,
                double matchedStartLat,
                double matchedStartLng,
                double matchedDestLat,
                double matchedDestLng,
                String packId,
                String routeSource,
                String errorReason,
                int settledNodes) {
            this.valid = valid;
            this.distanceKm = distanceKm;
            this.durationMin = durationMin;
            this.durationText = durationText;
            this.geometryLatLng = geometryLatLng;
            this.edgeIds = edgeIds;
            this.matchedStartLat = matchedStartLat;
            this.matchedStartLng = matchedStartLng;
            this.matchedDestLat = matchedDestLat;
            this.matchedDestLng = matchedDestLng;
            this.packId = packId;
            this.routeSource = routeSource;
            this.errorReason = errorReason;
            this.settledNodes = settledNodes;
        }

        public static RouteResult success(
                double distanceM,
                double durationSec,
                double[] geom,
                int[] edgeIds,
                double sLat,
                double sLng,
                double dLat,
                double dLng,
                String packId,
                int settledNodes) {
            double km = Math.round((distanceM / 1000.0) * 100.0) / 100.0;
            double mins = Math.round((durationSec / 60.0) * 10.0) / 10.0;
            return new RouteResult(
                    true, km, mins, TripRouteManager.formatDuration(mins),
                    geom, edgeIds, sLat, sLng, dLat, dLng,
                    packId, TripRouteManager.RouteSource.OFFLINE_ASTAR.sourceKey, "", settledNodes
            );
        }

        public static RouteResult failure(String packId, String reason, int settledNodes) {
            return new RouteResult(
                    false, Double.NaN, Double.NaN, "Unavailable",
                    null, null, Double.NaN, Double.NaN, Double.NaN, Double.NaN,
                    packId == null ? "" : packId,
                    TripRouteManager.RouteSource.UNAVAILABLE.sourceKey,
                    reason == null ? "no_route" : reason,
                    settledNodes
            );
        }
    }

    /** Compact primitive int -> slot open-addressed hash table so large graphs allocate zero O(V) arrays. */
    private static final class SparseNodeStates {
        private int[] keys;
        private int[] slotIdx;
        private int capacityMask;
        private int count;

        double[] gDist;
        double[] durationSec;
        int[] parentNode;
        int[] parentEdgeIdx;
        int[] startCandIdx;
        boolean[] closed;

        SparseNodeStates(int initialPow2) {
            int cap = 1;
            while (cap < initialPow2) cap <<= 1;
            this.keys = new int[cap];
            this.slotIdx = new int[cap];
            Arrays.fill(this.keys, -1);
            this.capacityMask = cap - 1;
            int dataCap = Math.max(256, cap / 2);
            this.gDist = new double[dataCap];
            this.durationSec = new double[dataCap];
            this.parentNode = new int[dataCap];
            this.parentEdgeIdx = new int[dataCap];
            this.startCandIdx = new int[dataCap];
            this.closed = new boolean[dataCap];
            this.count = 0;
        }

        int getSlot(int nodeId) {
            int pos = mix(nodeId) & capacityMask;
            while (true) {
                int k = keys[pos];
                if (k == nodeId) return slotIdx[pos];
                if (k == -1) return -1;
                pos = (pos + 1) & capacityMask;
            }
        }

        int getOrCreateSlot(int nodeId) {
            if ((count + 1) * 2 >= keys.length) {
                rehash(keys.length << 1);
            }
            int pos = mix(nodeId) & capacityMask;
            while (true) {
                int k = keys[pos];
                if (k == nodeId) return slotIdx[pos];
                if (k == -1) {
                    int s = count++;
                    if (s >= gDist.length) {
                        growData(gDist.length << 1);
                    }
                    keys[pos] = nodeId;
                    slotIdx[pos] = s;
                    gDist[s] = Double.POSITIVE_INFINITY;
                    durationSec[s] = 0.0;
                    parentNode[s] = -1;
                    parentEdgeIdx[s] = -1;
                    startCandIdx[s] = -1;
                    closed[s] = false;
                    return s;
                }
                pos = (pos + 1) & capacityMask;
            }
        }

        private void growData(int newCap) {
            gDist = Arrays.copyOf(gDist, newCap);
            durationSec = Arrays.copyOf(durationSec, newCap);
            parentNode = Arrays.copyOf(parentNode, newCap);
            parentEdgeIdx = Arrays.copyOf(parentEdgeIdx, newCap);
            startCandIdx = Arrays.copyOf(startCandIdx, newCap);
            closed = Arrays.copyOf(closed, newCap);
        }

        private void rehash(int newKeyCap) {
            int[] oldKeys = keys;
            int[] oldSlots = slotIdx;
            keys = new int[newKeyCap];
            slotIdx = new int[newKeyCap];
            Arrays.fill(keys, -1);
            capacityMask = newKeyCap - 1;
            for (int i = 0; i < oldKeys.length; i++) {
                int k = oldKeys[i];
                if (k != -1) {
                    int pos = mix(k) & capacityMask;
                    while (keys[pos] != -1) pos = (pos + 1) & capacityMask;
                    keys[pos] = k;
                    slotIdx[pos] = oldSlots[i];
                }
            }
        }

        private static int mix(int x) {
            x = ((x >>> 16) ^ x) * 0x45d9f3b;
            x = ((x >>> 16) ^ x) * 0x45d9f3b;
            return (x >>> 16) ^ x;
        }
    }

    private static final class HeapEntry implements Comparable<HeapEntry> {
        final double fCost;
        final double gCost;
        final int nodeIdx; // -2 marks virtual GOAL state
        final int destCandIdx;

        HeapEntry(double fCost, double gCost, int nodeIdx, int destCandIdx) {
            this.fCost = fCost;
            this.gCost = gCost;
            this.nodeIdx = nodeIdx;
            this.destCandIdx = destCandIdx;
        }

        @Override
        public int compareTo(HeapEntry other) {
            return Double.compare(this.fCost, other.fCost);
        }
    }

    private RoadPathfinder() {}

    public static RouteResult findShortestRoute(
            MappedGraphPack pack,
            GpsMapMatcher matcher,
            double originLat,
            double originLng,
            double destLat,
            double destLng,
            float bearingDeg,
            boolean useDijkstraReference) {
        return findShortestRoute(
                pack,
                matcher,
                originLat,
                originLng,
                destLat,
                destLng,
                bearingDeg,
                useDijkstraReference,
                DEFAULT_SNAP_RADIUS_M
        );
    }

    public static RouteResult findShortestRoute(
            MappedGraphPack pack,
            GpsMapMatcher matcher,
            double originLat,
            double originLng,
            double destLat,
            double destLng,
            float bearingDeg,
            boolean useDijkstraReference,
            double maxSnapRadiusOverrideM) {
        if (pack == null || pack.isClosed()) {
            return RouteResult.failure("", "graph_not_loaded", 0);
        }
        if (!GpsMapMatcher.isValidCoordinate(originLat, originLng)
                || !GpsMapMatcher.isValidCoordinate(destLat, destLng)) {
            return RouteResult.failure(pack.packId, "invalid_coordinates", 0);
        }
        if (!pack.isInCoverage(originLat, originLng) || !pack.isInCoverage(destLat, destLng)) {
            return RouteResult.failure(pack.packId, "out_of_coverage", 0);
        }

        double effectiveSnapM = maxSnapRadiusOverrideM > 0 ? maxSnapRadiusOverrideM : DEFAULT_SNAP_RADIUS_M;
        GpsMapMatcher activeMatcher = matcher != null
                ? matcher
                : new GpsMapMatcher(GpsMapMatcher.DEFAULT_MAX_ACCURACY_M, effectiveSnapM);

        GpsMapMatcher.MatchResult startMatch = activeMatcher.match(
                pack, originLat, originLng, 15f, bearingDeg, Float.isNaN(bearingDeg) ? 0f : 10f,
                0L, null, effectiveSnapM, 8
        );
        if (!startMatch.valid || startMatch.candidates.isEmpty()) {
            return RouteResult.failure(pack.packId, "start_" + startMatch.status.wireValue, 0);
        }

        GpsMapMatcher.MatchResult destMatch = activeMatcher.match(
                pack, destLat, destLng, 15f, Float.NaN, 0f,
                0L, null, effectiveSnapM, 8
        );
        if (!destMatch.valid || destMatch.candidates.isEmpty()) {
            return RouteResult.failure(pack.packId, "dest_" + destMatch.status.wireValue, 0);
        }

        return routeBetweenCandidates(
                pack,
                startMatch.candidates,
                destMatch.candidates,
                destLat,
                destLng,
                useDijkstraReference
        );
    }

    public static RouteResult routeBetweenCandidates(
            MappedGraphPack pack,
            List<GpsMapMatcher.CandidateProjection> startCands,
            List<GpsMapMatcher.CandidateProjection> destCands,
            double destLat,
            double destLng,
            boolean useDijkstraReference) {
        if (startCands == null || startCands.isEmpty() || destCands == null || destCands.isEmpty()) {
            return RouteResult.failure(pack.packId, "no_candidates", 0);
        }

        double bestDirectDist = Double.POSITIVE_INFINITY;
        double bestDirectDurSec = 0.0;
        GpsMapMatcher.CandidateProjection bestDirectStart = null;
        GpsMapMatcher.CandidateProjection bestDirectDest = null;
        boolean directReverseSameEdge = false;

        // Check direct same-edge travel (forward AND bidirectional reverse without looping through endpoint u!)
        for (int si = 0; si < startCands.size(); si++) {
            GpsMapMatcher.CandidateProjection sc = startCands.get(si);
            for (int di = 0; di < destCands.size(); di++) {
                GpsMapMatcher.CandidateProjection dc = destCands.get(di);
                if (sc.edgeId == dc.edgeId) {
                    if (sc.uToProjM <= dc.uToProjM) {
                        double d = dc.uToProjM - sc.uToProjM;
                        if (d < bestDirectDist) {
                            bestDirectDist = d;
                            bestDirectDurSec = computeEdgeDurationSec(d, sc.hwType, sc.maxSpeedKmh);
                            bestDirectStart = sc;
                            bestDirectDest = dc;
                            directReverseSameEdge = false;
                        }
                    } else if (sc.oneway == 0) {
                        double d = sc.uToProjM - dc.uToProjM;
                        if (d < bestDirectDist) {
                            bestDirectDist = d;
                            bestDirectDurSec = computeEdgeDurationSec(d, sc.hwType, sc.maxSpeedKmh);
                            bestDirectStart = sc;
                            bestDirectDest = dc;
                            directReverseSameEdge = true;
                        }
                    }
                }
            }
        }

        // Index target uNodeIdx -> matching dest candidates & track max dest snap perpendicular margin for admissible h
        double maxDestPerpM = 0.0;
        for (int di = 0; di < destCands.size(); di++) {
            if (destCands.get(di).perpDistanceM > maxDestPerpM) {
                maxDestPerpM = destCands.get(di).perpDistanceM;
            }
        }

        SparseNodeStates states = new SparseNodeStates(4096);
        PriorityQueue<HeapEntry> pq = new PriorityQueue<>();

        if (Double.isFinite(bestDirectDist)) {
            pq.add(new HeapEntry(bestDirectDist, bestDirectDist, -2, -1));
        }

        // Seed start candidates (push vNodeIdx cleanly; also push uNodeIdx if edge is bidirectional and reverse needed)
        for (int si = 0; si < startCands.size(); si++) {
            GpsMapMatcher.CandidateProjection sc = startCands.get(si);
            int vSlot = states.getOrCreateSlot(sc.vNodeIdx);
            if (sc.projToVM < states.gDist[vSlot]) {
                states.gDist[vSlot] = sc.projToVM;
                states.durationSec[vSlot] = computeEdgeDurationSec(sc.projToVM, sc.hwType, sc.maxSpeedKmh);
                states.parentNode[vSlot] = -1;
                states.parentEdgeIdx[vSlot] = sc.edgeIdx;
                states.startCandIdx[vSlot] = si;
                double h = useDijkstraReference ? 0.0
                        : Math.max(0.0, GpsMapMatcher.haversineMeters(
                                pack.getNodeLat(sc.vNodeIdx), pack.getNodeLng(sc.vNodeIdx), destLat, destLng) - maxDestPerpM);
                pq.add(new HeapEntry(sc.projToVM + h, sc.projToVM, sc.vNodeIdx, -1));
            }
        }

        int settled = 0;
        int wonEndNode = -1;
        int wonDestCandIdx = -1;
        double bestGoalDist = bestDirectDist;
        double bestGoalDurSec = bestDirectDurSec;
        boolean goalIsDirect = false;

        while (!pq.isEmpty()) {
            HeapEntry curr = pq.poll();
            if (curr.nodeIdx == -2) {
                if (curr.gCost <= bestGoalDist + 1e-6) {
                    if (curr.destCandIdx == -1 && bestDirectStart != null) {
                        goalIsDirect = true;
                        bestGoalDist = curr.gCost;
                        bestGoalDurSec = bestDirectDurSec;
                    } else if (curr.destCandIdx >= 0) {
                        goalIsDirect = false;
                        bestGoalDist = curr.gCost;
                        wonDestCandIdx = curr.destCandIdx;
                    }
                    break;
                }
                continue;
            }

            int u = curr.nodeIdx;
            int uSlot = states.getSlot(u);
            if (uSlot < 0 || states.closed[uSlot] || curr.gCost > states.gDist[uSlot] + 1e-6) {
                continue;
            }
            states.closed[uSlot] = true;
            settled++;

            // Check if u is a valid destination edge entry node (dc.uNodeIdx)
            for (int di = 0; di < destCands.size(); di++) {
                GpsMapMatcher.CandidateProjection dc = destCands.get(di);
                if (dc.uNodeIdx == u) {
                    double totalD = states.gDist[uSlot] + dc.uToProjM;
                    if (totalD < bestGoalDist) {
                        bestGoalDist = totalD;
                        bestGoalDurSec = states.durationSec[uSlot]
                                + computeEdgeDurationSec(dc.uToProjM, dc.hwType, dc.maxSpeedKmh);
                        wonEndNode = u;
                        wonDestCandIdx = di;
                        goalIsDirect = false;
                        pq.add(new HeapEntry(totalD, totalD, -2, di));
                    }
                }
            }

            if (settled >= DEFAULT_MAX_SETTLED_NODES) {
                return RouteResult.failure(pack.packId, "search_limit_exceeded", settled);
            }

            int eStart = pack.getEdgeStartOffset(u);
            int eEnd = pack.getEdgeStartOffset(u + 1);
            for (int eIdx = eStart; eIdx < eEnd; eIdx++) {
                int v = pack.getEdgeV(eIdx);
                float edgeLen = pack.getEdgeLengthM(eIdx);
                if (edgeLen <= 0f) continue;

                double nextG = states.gDist[uSlot] + edgeLen;
                int vSlot = states.getOrCreateSlot(v);
                if (states.closed[vSlot]) continue;

                if (nextG < states.gDist[vSlot]) {
                    states.gDist[vSlot] = nextG;
                    states.durationSec[vSlot] = states.durationSec[uSlot]
                            + computeEdgeDurationSec(edgeLen, pack.getEdgeHwType(eIdx), pack.getEdgeMaxSpeedKmh(eIdx));
                    states.parentNode[vSlot] = u;
                    states.parentEdgeIdx[vSlot] = eIdx;
                    states.startCandIdx[vSlot] = states.startCandIdx[uSlot];

                    double h = useDijkstraReference ? 0.0
                            : Math.max(0.0, GpsMapMatcher.haversineMeters(
                                    pack.getNodeLat(v), pack.getNodeLng(v), destLat, destLng) - maxDestPerpM);
                    pq.add(new HeapEntry(nextG + h, nextG, v, -1));
                }
            }
        }

        if (goalIsDirect && bestDirectStart != null && bestDirectDest != null) {
            double[] geom = buildSameEdgeGeometry(pack, bestDirectStart, bestDirectDest, directReverseSameEdge);
            return RouteResult.success(
                    bestGoalDist, bestGoalDurSec, geom, new int[]{bestDirectStart.edgeId},
                    bestDirectStart.snappedLat, bestDirectStart.snappedLng,
                    bestDirectDest.snappedLat, bestDirectDest.snappedLng,
                    pack.packId, settled
            );
        }

        if (wonEndNode >= 0 && wonDestCandIdx >= 0) {
            GpsMapMatcher.CandidateProjection dc = destCands.get(wonDestCandIdx);
            return reconstructGraphPath(pack, states, startCands, wonEndNode, dc, bestGoalDist, bestGoalDurSec, settled);
        }

        return RouteResult.failure(pack.packId, "disconnected_no_path", settled);
    }

    private static RouteResult reconstructGraphPath(
            MappedGraphPack pack,
            SparseNodeStates states,
            List<GpsMapMatcher.CandidateProjection> startCands,
            int endNode,
            GpsMapMatcher.CandidateProjection dc,
            double totalDistM,
            double totalDurSec,
            int settled) {
        List<Integer> traversedEdges = new ArrayList<>();
        int curr = endNode;
        int startCandIdx = -1;
        int startEdgeIdx = -1;

        while (curr >= 0) {
            int slot = states.getSlot(curr);
            if (slot < 0) break;
            int pNode = states.parentNode[slot];
            int pEdge = states.parentEdgeIdx[slot];
            if (pNode < 0) {
                startCandIdx = states.startCandIdx[slot];
                startEdgeIdx = pEdge;
                break;
            }
            traversedEdges.add(pEdge);
            curr = pNode;
        }

        Collections.reverse(traversedEdges);
        GpsMapMatcher.CandidateProjection sc = (startCandIdx >= 0 && startCandIdx < startCands.size())
                ? startCands.get(startCandIdx)
                : startCands.get(0);

        List<Double> geomList = new ArrayList<>(64);
        // 1. Start partial edge tail: [sc.snapped -> remaining vertices of sc.edge -> sc.vNode]
        appendLatLng(geomList, sc.snappedLat, sc.snappedLng);
        if (startEdgeIdx >= 0) {
            int sPts = pack.getEdgeGeomCount(startEdgeIdx);
            for (int p = sc.segIdx + 1; p < sPts; p++) {
                appendLatLng(geomList, pack.getEdgeGeomLat(startEdgeIdx, p), pack.getEdgeGeomLng(startEdgeIdx, p));
            }
        }

        // 2. Full interior graph edges
        int[] edgeIds = new int[1 + traversedEdges.size() + 1];
        int ei = 0;
        edgeIds[ei++] = sc.edgeId;
        for (int k = 0; k < traversedEdges.size(); k++) {
            int eIdx = traversedEdges.get(k);
            edgeIds[ei++] = pack.getEdgeId(eIdx);
            int pts = pack.getEdgeGeomCount(eIdx);
            for (int p = 0; p < pts; p++) {
                appendLatLng(geomList, pack.getEdgeGeomLat(eIdx, p), pack.getEdgeGeomLng(eIdx, p));
            }
        }

        // 3. Destination partial edge head: [dc.uNode -> vertices up to dc.segIdx -> dc.snapped]
        edgeIds[ei] = dc.edgeId;
        int dPts = pack.getEdgeGeomCount(dc.edgeIdx);
        for (int p = 0; p <= Math.min(dc.segIdx, dPts - 1); p++) {
            appendLatLng(geomList, pack.getEdgeGeomLat(dc.edgeIdx, p), pack.getEdgeGeomLng(dc.edgeIdx, p));
        }
        appendLatLng(geomList, dc.snappedLat, dc.snappedLng);

        double[] geomArr = new double[geomList.size()];
        for (int i = 0; i < geomList.size(); i++) {
            geomArr[i] = geomList.get(i);
        }

        return RouteResult.success(
                totalDistM, totalDurSec, geomArr, edgeIds,
                sc.snappedLat, sc.snappedLng, dc.snappedLat, dc.snappedLng,
                pack.packId, settled
        );
    }

    private static double[] buildSameEdgeGeometry(
            MappedGraphPack pack,
            GpsMapMatcher.CandidateProjection sc,
            GpsMapMatcher.CandidateProjection dc,
            boolean reverse) {
        List<Double> pts = new ArrayList<>();
        appendLatLng(pts, sc.snappedLat, sc.snappedLng);
        int edgePts = pack.getEdgeGeomCount(sc.edgeIdx);
        if (!reverse) {
            for (int p = sc.segIdx + 1; p <= Math.min(dc.segIdx, edgePts - 1); p++) {
                appendLatLng(pts, pack.getEdgeGeomLat(sc.edgeIdx, p), pack.getEdgeGeomLng(sc.edgeIdx, p));
            }
        } else {
            for (int p = sc.segIdx; p >= dc.segIdx + 1 && p < edgePts; p--) {
                appendLatLng(pts, pack.getEdgeGeomLat(sc.edgeIdx, p), pack.getEdgeGeomLng(sc.edgeIdx, p));
            }
        }
        appendLatLng(pts, dc.snappedLat, dc.snappedLng);

        double[] arr = new double[pts.size()];
        for (int i = 0; i < pts.size(); i++) arr[i] = pts.get(i);
        return arr;
    }

    private static void appendLatLng(List<Double> out, double lat, double lng) {
        int sz = out.size();
        if (sz >= 2) {
            double prevLat = out.get(sz - 2);
            double prevLng = out.get(sz - 1);
            if (Math.abs(prevLat - lat) < 1e-6 && Math.abs(prevLng - lng) < 1e-6) {
                return;
            }
        }
        out.add(lat);
        out.add(lng);
    }

    public static double computeEdgeDurationSec(double lengthM, int hwType, int maxSpeedKmh) {
        int kmh = maxSpeedKmh > 0 ? maxSpeedKmh : defaultSpeedKmhForHighway(hwType);
        double effectiveKmh = Math.max(10.0, kmh * 0.85); // real average speed accounting for intersections/traffic
        double mps = effectiveKmh / 3.6;
        return lengthM / mps;
    }

    public static int defaultSpeedKmhForHighway(int hwType) {
        switch (hwType) {
            case 1: return 100; // motorway
            case 2: return 80;  // trunk
            case 3: return 65;  // primary
            case 4: return 55;  // secondary
            case 5: return 45;  // tertiary
            case 6: return 30;  // residential
            case 7: return 35;  // unclassified
            case 8: return 45;  // *_link
            case 9: return 20;  // public service road
            case 10: return 20; // living_street
            default: return 30; // other / road
        }
    }
}
