package com.Praveen.Arrivo;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;

/**
 * GPS Map Matching engine for Arraivo's offline road graph.
 *
 * Uses accuracy gating, bounded spatial lookups, segment-level planar projection,
 * heading/one-way directional scoring, corridor continuity, and GPS jump rejection.
 */
public final class GpsMapMatcher {

    public static final double EARTH_RADIUS_M = 6371000.0;
    public static final double METERS_PER_DEG_LAT = 111320.0;
    public static final double DEFAULT_MAX_ACCURACY_M = 150.0;
    public static final double DEFAULT_MAX_SNAP_RADIUS_M = 600.0;
    public static final double BEARING_MIN_SPEED_MPS = 2.0;
    public static final double MAX_PLAUSIBLE_SPEED_MPS = 72.0;

    public enum MatchStatus {
        MATCHED("matched"),
        UNAVAILABLE_NO_COVERAGE("unavailable_no_coverage"),
        UNAVAILABLE_POOR_ACCURACY("unavailable_poor_accuracy"),
        UNAVAILABLE_OFF_NETWORK("unavailable_off_network"),
        UNAVAILABLE_INVALID_GPS("unavailable_invalid_gps"),
        GLITCH_REJECTED("glitch_rejected");

        public final String wireValue;

        MatchStatus(String wireValue) {
            this.wireValue = wireValue;
        }
    }

    public interface NetworkAccess {
        boolean isInCoverage(double lat, double lng);

        List<Integer> queryCandidateEdgeIndices(double lat, double lng, double radiusM);

        int getEdgeId(int edgeIdx);

        int getEdgeU(int edgeIdx);

        int getEdgeV(int edgeIdx);

        float getEdgeLengthM(int edgeIdx);

        int getEdgeHwType(int edgeIdx);

        int getEdgeOneway(int edgeIdx);

        int getEdgeMaxSpeedKmh(int edgeIdx);

        int getEdgeGeomCount(int edgeIdx);

        double getEdgeGeomLat(int edgeIdx, int pointIdx);

        double getEdgeGeomLng(int edgeIdx, int pointIdx);
    }

    public static final class CandidateProjection {
        public final int edgeIdx;
        public final int edgeId;
        public final int uNodeIdx;
        public final int vNodeIdx;
        public final int hwType;
        public final int oneway;
        public final int maxSpeedKmh;
        public final double edgeLengthM;
        public final double snappedLat;
        public final double snappedLng;
        public final double perpDistanceM;
        public final int segIdx;
        public final double segBearingDeg;
        public final double uToProjM;
        public final double projToVM;
        public final double score;
        public final double bearingDiffDeg;

        public CandidateProjection(
                int edgeIdx,
                int edgeId,
                int uNodeIdx,
                int vNodeIdx,
                int hwType,
                int oneway,
                int maxSpeedKmh,
                double edgeLengthM,
                double snappedLat,
                double snappedLng,
                double perpDistanceM,
                int segIdx,
                double segBearingDeg,
                double uToProjM,
                double projToVM,
                double score,
                double bearingDiffDeg) {
            this.edgeIdx = edgeIdx;
            this.edgeId = edgeId;
            this.uNodeIdx = uNodeIdx;
            this.vNodeIdx = vNodeIdx;
            this.hwType = hwType;
            this.oneway = oneway;
            this.maxSpeedKmh = maxSpeedKmh;
            this.edgeLengthM = edgeLengthM;
            this.snappedLat = snappedLat;
            this.snappedLng = snappedLng;
            this.perpDistanceM = perpDistanceM;
            this.segIdx = segIdx;
            this.segBearingDeg = segBearingDeg;
            this.uToProjM = uToProjM;
            this.projToVM = projToVM;
            this.score = score;
            this.bearingDiffDeg = bearingDiffDeg;
        }
    }

    public static final class MatchResult {
        public final boolean valid;
        public final MatchStatus status;
        public final double snappedLat;
        public final double snappedLng;
        public final int edgeIdx;
        public final int edgeId;
        public final int uNodeIdx;
        public final int vNodeIdx;
        public final double uToProjM;
        public final double projToVM;
        public final double perpDistanceM;
        public final double segBearingDeg;
        public final double confidence;
        public final List<CandidateProjection> candidates;
        public final String reason;

        private MatchResult(
                boolean valid,
                MatchStatus status,
                double snappedLat,
                double snappedLng,
                int edgeIdx,
                int edgeId,
                int uNodeIdx,
                int vNodeIdx,
                double uToProjM,
                double projToVM,
                double perpDistanceM,
                double segBearingDeg,
                double confidence,
                List<CandidateProjection> candidates,
                String reason) {
            this.valid = valid;
            this.status = status;
            this.snappedLat = snappedLat;
            this.snappedLng = snappedLng;
            this.edgeIdx = edgeIdx;
            this.edgeId = edgeId;
            this.uNodeIdx = uNodeIdx;
            this.vNodeIdx = vNodeIdx;
            this.uToProjM = uToProjM;
            this.projToVM = projToVM;
            this.perpDistanceM = perpDistanceM;
            this.segBearingDeg = segBearingDeg;
            this.confidence = confidence;
            this.candidates = candidates;
            this.reason = reason;
        }

        public static MatchResult unavailable(MatchStatus status, String reason) {
            return new MatchResult(
                    false, status, Double.NaN, Double.NaN,
                    -1, -1, -1, -1, 0.0, 0.0, Double.POSITIVE_INFINITY,
                    -1.0, 0.0, Collections.emptyList(), reason
            );
        }

        public static MatchResult matched(CandidateProjection best, double confidence, List<CandidateProjection> topCandidates) {
            return new MatchResult(
                    true, MatchStatus.MATCHED, best.snappedLat, best.snappedLng,
                    best.edgeIdx, best.edgeId, best.uNodeIdx, best.vNodeIdx,
                    best.uToProjM, best.projToVM, best.perpDistanceM, best.segBearingDeg,
                    confidence, topCandidates, "matched"
            );
        }
    }

    public static final class PrevMatchState {
        public final double rawLat;
        public final double rawLng;
        public final double snappedLat;
        public final double snappedLng;
        public final int edgeId;
        public final int uNodeIdx;
        public final int vNodeIdx;
        public final long timestampMs;
        public int consecutiveGlitches;

        public PrevMatchState(
                double rawLat,
                double rawLng,
                double snappedLat,
                double snappedLng,
                int edgeId,
                int uNodeIdx,
                int vNodeIdx,
                long timestampMs,
                int consecutiveGlitches) {
            this.rawLat = rawLat;
            this.rawLng = rawLng;
            this.snappedLat = snappedLat;
            this.snappedLng = snappedLng;
            this.edgeId = edgeId;
            this.uNodeIdx = uNodeIdx;
            this.vNodeIdx = vNodeIdx;
            this.timestampMs = timestampMs;
            this.consecutiveGlitches = consecutiveGlitches;
        }
    }

    public static final class ProjectionOutput {
        public double perpDistM;
        public double snappedLat;
        public double snappedLng;
        public int bestSegIdx;
        public double uToProjM;
        public double projToVM;
        public double segBearingDeg;
    }

    private final double maxAccuracyM;
    private final double maxSnapRadiusM;

    public GpsMapMatcher() {
        this(DEFAULT_MAX_ACCURACY_M, DEFAULT_MAX_SNAP_RADIUS_M);
    }

    public GpsMapMatcher(double maxAccuracyM, double maxSnapRadiusM) {
        this.maxAccuracyM = maxAccuracyM;
        this.maxSnapRadiusM = maxSnapRadiusM;
    }

    public MatchResult match(
            NetworkAccess net,
            double lat,
            double lng,
            float accuracyM,
            float bearingDeg,
            float speedMps,
            long timestampMs,
            PrevMatchState prevState,
            double maxRadiusOverrideM,
            int topK) {
        if (!isValidCoordinate(lat, lng)) {
            return MatchResult.unavailable(MatchStatus.UNAVAILABLE_INVALID_GPS, "Invalid or zero GPS coordinate");
        }
        if (net == null) {
            return MatchResult.unavailable(MatchStatus.UNAVAILABLE_NO_COVERAGE, "Road network not loaded");
        }
        if (!Float.isNaN(accuracyM) && accuracyM > 0f && accuracyM > maxAccuracyM) {
            return MatchResult.unavailable(
                    MatchStatus.UNAVAILABLE_POOR_ACCURACY,
                    "GPS accuracy " + Math.round(accuracyM) + "m exceeds " + Math.round(maxAccuracyM) + "m"
            );
        }

        if (prevState != null && timestampMs > prevState.timestampMs) {
            double dtSec = (timestampMs - prevState.timestampMs) / 1000.0;
            if (dtSec >= 0.5) {
                double jumpM = haversineMeters(prevState.rawLat, prevState.rawLng, lat, lng);
                double impliedMps = jumpM / dtSec;
                if (impliedMps > MAX_PLAUSIBLE_SPEED_MPS && prevState.consecutiveGlitches < 2) {
                    return MatchResult.unavailable(
                            MatchStatus.GLITCH_REJECTED,
                            "Implausible GPS jump " + Math.round(jumpM) + "m in " + Math.round(dtSec) + "s"
                    );
                }
            }
        }

        if (!net.isInCoverage(lat, lng)) {
            return MatchResult.unavailable(
                    MatchStatus.UNAVAILABLE_NO_COVERAGE,
                    "Coordinate outside loaded offline graph bounds"
            );
        }

        double searchLimit = maxRadiusOverrideM > 0
                ? Math.min(maxSnapRadiusM, maxRadiusOverrideM)
                : maxSnapRadiusM;
        double[] radii = (searchLimit <= 150.0)
                ? new double[]{searchLimit}
                : new double[]{150.0, searchLimit};
        List<Integer> rawEdges = Collections.emptyList();
        ProjectionOutput quickProj = new ProjectionOutput();
        for (int ri = 0; ri < radii.length; ri++) {
            double rad = radii[ri];
            rawEdges = net.queryCandidateEdgeIndices(lat, lng, rad);
            if (rawEdges != null && !rawEdges.isEmpty()) {
                if (rad < searchLimit) {
                    boolean closeHit = false;
                    for (int k = 0; k < rawEdges.size(); k++) {
                        int eIdx = rawEdges.get(k);
                        int pc = net.getEdgeGeomCount(eIdx);
                        if (pc > 0) {
                            projectPointToEdge(net, eIdx, pc, net.getEdgeLengthM(eIdx), lat, lng, quickProj);
                            if (quickProj.perpDistM <= rad) {
                                closeHit = true;
                                break;
                            }
                        }
                    }
                    if (closeHit) break;
                } else {
                    break;
                }
            }
        }
        if (rawEdges == null || rawEdges.isEmpty()) {
            return MatchResult.unavailable(
                    MatchStatus.UNAVAILABLE_OFF_NETWORK,
                    "No road edges within " + Math.round(searchLimit) + "m"
            );
        }

        double effAcc = (!Float.isNaN(accuracyM) && accuracyM > 0f) ? accuracyM : 20.0;
        double sigmaDist = Math.max(15.0, Math.min(effAcc * 1.15, 50.0));
        boolean hasHeading = !Float.isNaN(bearingDeg) && bearingDeg >= 0f && bearingDeg <= 360f
                && (Float.isNaN(speedMps) || speedMps < 0f || speedMps >= BEARING_MIN_SPEED_MPS);

        List<CandidateProjection> scored = new ArrayList<>(Math.min(rawEdges.size(), 64));
        ProjectionOutput proj = new ProjectionOutput();

        for (int i = 0; i < rawEdges.size(); i++) {
            int edgeIdx = rawEdges.get(i);
            int ptCount = net.getEdgeGeomCount(edgeIdx);
            if (ptCount <= 0) {
                continue;
            }
            float edgeLenM = net.getEdgeLengthM(edgeIdx);
            projectPointToEdge(net, edgeIdx, ptCount, edgeLenM, lat, lng, proj);
            if (proj.perpDistM > searchLimit || Double.isNaN(proj.perpDistM)) {
                continue;
            }

            int edgeId = net.getEdgeId(edgeIdx);
            int uNode = net.getEdgeU(edgeIdx);
            int vNode = net.getEdgeV(edgeIdx);
            int hwType = net.getEdgeHwType(edgeIdx);
            int oneway = net.getEdgeOneway(edgeIdx);
            int maxSpeed = net.getEdgeMaxSpeedKmh(edgeIdx);

            double distCost = Math.pow(proj.perpDistM / sigmaDist, 2);
            double dirCost = 0.0;
            double bDiff = -1.0;

            if (hasHeading && proj.segBearingDeg >= 0.0) {
                bDiff = angularDiffDeg(bearingDeg, proj.segBearingDeg);
                if (bDiff > 135.0) {
                    if (oneway == 1 && (Float.isNaN(speedMps) || speedMps < 0f || speedMps >= 3.0f)) {
                        dirCost = 18.0;
                    } else {
                        dirCost = 6.0;
                    }
                } else if (bDiff > 75.0) {
                    dirCost = Math.pow((bDiff - 35.0) / 40.0, 2) * 1.5;
                } else {
                    dirCost = Math.pow(bDiff / 60.0, 2) * 0.4;
                }
            }

            double transCost = 0.0;
            if (prevState != null) {
                if (edgeId == prevState.edgeId) {
                    transCost = -2.5;
                } else if (uNode == prevState.vNodeIdx) {
                    transCost = -1.8;
                } else if (uNode == prevState.uNodeIdx && vNode == prevState.vNodeIdx) {
                    transCost = -1.2;
                } else if (uNode == prevState.vNodeIdx && vNode == prevState.uNodeIdx) {
                    transCost = 0.8;
                } else {
                    double moveM = haversineMeters(prevState.snappedLat, prevState.snappedLng, proj.snappedLat, proj.snappedLng);
                    if (moveM < 45.0) {
                        transCost = 1.5;
                    }
                }
            }

            double hwPrior = (hwType >= 1 && hwType <= 3) ? -0.15 : 0.0;
            double totalScore = distCost + dirCost + transCost + hwPrior;

            scored.add(new CandidateProjection(
                    edgeIdx, edgeId, uNode, vNode, hwType, oneway, maxSpeed, edgeLenM,
                    proj.snappedLat, proj.snappedLng, proj.perpDistM,
                    proj.bestSegIdx, proj.segBearingDeg, proj.uToProjM, proj.projToVM,
                    totalScore, bDiff
            ));
        }

        if (scored.isEmpty()) {
            return MatchResult.unavailable(
                    MatchStatus.UNAVAILABLE_OFF_NETWORK,
                    "No candidate road geometry within " + Math.round(searchLimit) + "m"
            );
        }

        Collections.sort(scored, new Comparator<CandidateProjection>() {
            @Override
            public int compare(CandidateProjection a, CandidateProjection b) {
                return Double.compare(a.score, b.score);
            }
        });

        CandidateProjection best = scored.get(0);
        double confidence = Math.max(0.05, Math.min(1.0, Math.exp(-best.perpDistanceM / Math.max(40.0, sigmaDist * 1.5))));
        int limit = Math.max(1, Math.min(topK, scored.size()));
        List<CandidateProjection> top = new ArrayList<>(scored.subList(0, limit));
        return MatchResult.matched(best, Math.round(confidence * 1000.0) / 1000.0, top);
    }

    public static void projectPointToEdge(
            NetworkAccess net,
            int edgeIdx,
            int ptCount,
            double edgeLengthM,
            double lat,
            double lng,
            ProjectionOutput out) {
        if (ptCount == 1) {
            double pLat = net.getEdgeGeomLat(edgeIdx, 0);
            double pLng = net.getEdgeGeomLng(edgeIdx, 0);
            out.perpDistM = haversineMeters(lat, lng, pLat, pLng);
            out.snappedLat = pLat;
            out.snappedLng = pLng;
            out.bestSegIdx = 0;
            out.uToProjM = 0.0;
            out.projToVM = edgeLengthM;
            out.segBearingDeg = -1.0;
            return;
        }

        double cosLat = Math.max(0.05, Math.cos(Math.toRadians(lat)));
        double scaleLng = METERS_PER_DEG_LAT * cosLat;

        double bestDistSq = Double.POSITIVE_INFINITY;
        double bestLat = net.getEdgeGeomLat(edgeIdx, 0);
        double bestLng = net.getEdgeGeomLng(edgeIdx, 0);
        int bestSeg = 0;
        double bestCumBefore = 0.0;
        double bestSegProjM = 0.0;
        double bestBearing = -1.0;
        double cumGeomLen = 0.0;

        for (int i = 0; i < ptCount - 1; i++) {
            double lat1 = net.getEdgeGeomLat(edgeIdx, i);
            double lng1 = net.getEdgeGeomLng(edgeIdx, i);
            double lat2 = net.getEdgeGeomLat(edgeIdx, i + 1);
            double lng2 = net.getEdgeGeomLng(edgeIdx, i + 1);

            double dx = (lng2 - lng1) * scaleLng;
            double dy = (lat2 - lat1) * METERS_PER_DEG_LAT;
            double segLenSq = dx * dx + dy * dy;
            double segLenM = Math.sqrt(segLenSq);

            double px = (lng - lng1) * scaleLng;
            double py = (lat - lat1) * METERS_PER_DEG_LAT;

            double t = segLenSq < 1e-6 ? 0.0 : Math.max(0.0, Math.min(1.0, (px * dx + py * dy) / segLenSq));
            double projX = t * dx;
            double projY = t * dy;
            double distSq = (px - projX) * (px - projX) + (py - projY) * (py - projY);

            if (distSq < bestDistSq) {
                bestDistSq = distSq;
                bestLat = lat1 + t * (lat2 - lat1);
                bestLng = lng1 + t * (lng2 - lng1);
                bestSeg = i;
                bestCumBefore = cumGeomLen;
                bestSegProjM = t * segLenM;
                bestBearing = initialBearingDeg(lat1, lng1, lat2, lng2);
            }
            cumGeomLen += segLenM;
        }

        out.perpDistM = Math.sqrt(bestDistSq);
        out.snappedLat = bestLat;
        out.snappedLng = bestLng;
        out.bestSegIdx = bestSeg;
        out.segBearingDeg = bestBearing;

        double rawUtoProj = bestCumBefore + bestSegProjM;
        if (cumGeomLen > 1e-3 && edgeLengthM > 0.0) {
            double ratio = Math.max(0.0, Math.min(1.0, rawUtoProj / cumGeomLen));
            out.uToProjM = ratio * edgeLengthM;
        } else {
            out.uToProjM = Math.max(0.0, Math.min(edgeLengthM, rawUtoProj));
        }
        out.projToVM = Math.max(0.0, edgeLengthM - out.uToProjM);
    }

    public static void projectPointToPolylineList(
            double[] latLngPairs,
            double totalLenM,
            double lat,
            double lng,
            ProjectionOutput out) {
        int ptCount = latLngPairs == null ? 0 : (latLngPairs.length / 2);
        if (ptCount <= 0) {
            out.perpDistM = Double.POSITIVE_INFINITY;
            out.snappedLat = lat;
            out.snappedLng = lng;
            out.uToProjM = 0.0;
            out.projToVM = totalLenM;
            out.segBearingDeg = -1.0;
            return;
        }
        if (ptCount == 1) {
            out.perpDistM = haversineMeters(lat, lng, latLngPairs[0], latLngPairs[1]);
            out.snappedLat = latLngPairs[0];
            out.snappedLng = latLngPairs[1];
            out.uToProjM = 0.0;
            out.projToVM = totalLenM;
            out.segBearingDeg = -1.0;
            return;
        }

        double cosLat = Math.max(0.05, Math.cos(Math.toRadians(lat)));
        double scaleLng = METERS_PER_DEG_LAT * cosLat;
        double bestDistSq = Double.POSITIVE_INFINITY;
        double bestLat = latLngPairs[0];
        double bestLng = latLngPairs[1];
        int bestSeg = 0;
        double bestCumBefore = 0.0;
        double bestSegProjM = 0.0;
        double bestBearing = -1.0;
        double cumGeomLen = 0.0;

        for (int i = 0; i < ptCount - 1; i++) {
            double lat1 = latLngPairs[i * 2];
            double lng1 = latLngPairs[i * 2 + 1];
            double lat2 = latLngPairs[(i + 1) * 2];
            double lng2 = latLngPairs[(i + 1) * 2 + 1];

            double dx = (lng2 - lng1) * scaleLng;
            double dy = (lat2 - lat1) * METERS_PER_DEG_LAT;
            double segLenSq = dx * dx + dy * dy;
            double segLenM = Math.sqrt(segLenSq);

            double px = (lng - lng1) * scaleLng;
            double py = (lat - lat1) * METERS_PER_DEG_LAT;
            double t = segLenSq < 1e-6 ? 0.0 : Math.max(0.0, Math.min(1.0, (px * dx + py * dy) / segLenSq));
            double projX = t * dx;
            double projY = t * dy;
            double distSq = (px - projX) * (px - projX) + (py - projY) * (py - projY);

            if (distSq < bestDistSq) {
                bestDistSq = distSq;
                bestLat = lat1 + t * (lat2 - lat1);
                bestLng = lng1 + t * (lng2 - lng1);
                bestSeg = i;
                bestCumBefore = cumGeomLen;
                bestSegProjM = t * segLenM;
                bestBearing = initialBearingDeg(lat1, lng1, lat2, lng2);
            }
            cumGeomLen += segLenM;
        }

        out.perpDistM = Math.sqrt(bestDistSq);
        out.snappedLat = bestLat;
        out.snappedLng = bestLng;
        out.bestSegIdx = bestSeg;
        out.segBearingDeg = bestBearing;

        double rawUtoProj = bestCumBefore + bestSegProjM;
        if (cumGeomLen > 1e-3 && totalLenM > 0.0) {
            double ratio = Math.max(0.0, Math.min(1.0, rawUtoProj / cumGeomLen));
            out.uToProjM = ratio * totalLenM;
        } else {
            out.uToProjM = Math.max(0.0, Math.min(totalLenM, rawUtoProj));
        }
        out.projToVM = Math.max(0.0, totalLenM - out.uToProjM);
    }

    public static double haversineMeters(double lat1, double lng1, double lat2, double lng2) {
        double rLat1 = Math.toRadians(lat1);
        double rLat2 = Math.toRadians(lat2);
        double dLat = Math.toRadians(lat2 - lat1);
        double dLng = Math.toRadians(lng2 - lng1);
        double a = Math.sin(dLat * 0.5) * Math.sin(dLat * 0.5)
                + Math.cos(rLat1) * Math.cos(rLat2) * Math.sin(dLng * 0.5) * Math.sin(dLng * 0.5);
        return 2.0 * EARTH_RADIUS_M * Math.asin(Math.min(1.0, Math.sqrt(Math.max(0.0, a))));
    }

    public static double initialBearingDeg(double lat1, double lng1, double lat2, double lng2) {
        if (Math.abs(lat2 - lat1) < 1e-11 && Math.abs(lng2 - lng1) < 1e-11) {
            return -1.0;
        }
        double rLat1 = Math.toRadians(lat1);
        double rLat2 = Math.toRadians(lat2);
        double dLng = Math.toRadians(lng2 - lng1);
        double y = Math.sin(dLng) * Math.cos(rLat2);
        double x = Math.cos(rLat1) * Math.sin(rLat2) - Math.sin(rLat1) * Math.cos(rLat2) * Math.cos(dLng);
        double brg = Math.toDegrees(Math.atan2(y, x));
        return (brg + 360.0) % 360.0;
    }

    public static double angularDiffDeg(double a, double b) {
        double diff = Math.abs((a % 360.0) - (b % 360.0));
        return diff > 180.0 ? (360.0 - diff) : diff;
    }

    public static boolean isValidCoordinate(double lat, double lng) {
        if (Double.isNaN(lat) || Double.isNaN(lng) || Double.isInfinite(lat) || Double.isInfinite(lng)) {
            return false;
        }
        if (lat < -90.0 || lat > 90.0 || lng < -180.0 || lng > 180.0) {
            return false;
        }
        return !(Math.abs(lat) < 1e-6 && Math.abs(lng) < 1e-6);
    }
}
