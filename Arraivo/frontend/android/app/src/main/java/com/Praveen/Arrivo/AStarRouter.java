package com.Praveen.Arrivo;

import android.content.Context;
import android.util.Log;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.Closeable;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Multi-pack zero-copy Android A* Road Router over verified ARVG v2 & ARVS v2 binaries.
 *
 * Uses MappedGraphPack (FileChannel.map), GpsMapMatcher, and RoadPathfinder to support:
 *  - Dynamic regional + India National Backbone loading with LRU bound (low memory footprint)
 *  - Cross-region stitching via shared OSM highway junctions
 *  - Exact header/version validation, safe resource release, and explicit "unavailable" reporting
 */
public class AStarRouter implements Closeable {

    private static final String TAG = "AStarRouter";
    private static final int MAX_OPEN_REGIONAL_PACKS = 2;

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
        public final double[][] shapeCoords;

        public SnapResult(
                int edgeId, int uIdx, int vIdx,
                double projLat, double projLng, double distToProjMeters,
                double uToProjDistMeters, double projToVDistMeters, double edgeLengthMeters,
                int oneway, double[][] shapeCoords) {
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

        // Extended v2 metadata
        public final String routeSource;
        public final String packId;
        public final int[] edgeIds;
        public final double matchedStartLat;
        public final double matchedStartLng;
        public final double matchedDestLat;
        public final double matchedDestLng;
        public final String errorReason;

        public RouteResult(
                boolean success,
                double distanceKm,
                double durationMin,
                String durationText,
                String routeType,
                double[][] coordinates,
                double[] cumulativeRemainingKm,
                int edgeCount,
                double calculationTimeMs,
                String message) {
            this(success, distanceKm, durationMin, durationText, routeType, coordinates,
                    cumulativeRemainingKm, edgeCount, calculationTimeMs, message,
                    success ? TripRouteManager.RouteSource.OFFLINE_ASTAR.sourceKey
                            : TripRouteManager.RouteSource.UNAVAILABLE.sourceKey,
                    "", null, Double.NaN, Double.NaN, Double.NaN, Double.NaN,
                    success ? "" : (message == null ? "unavailable" : message));
        }

        public RouteResult(
                boolean success,
                double distanceKm,
                double durationMin,
                String durationText,
                String routeType,
                double[][] coordinates,
                double[] cumulativeRemainingKm,
                int edgeCount,
                double calculationTimeMs,
                String message,
                String routeSource,
                String packId,
                int[] edgeIds,
                double matchedStartLat,
                double matchedStartLng,
                double matchedDestLat,
                double matchedDestLng,
                String errorReason) {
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
            this.routeSource = routeSource;
            this.packId = packId;
            this.edgeIds = edgeIds;
            this.matchedStartLat = matchedStartLat;
            this.matchedStartLng = matchedStartLng;
            this.matchedDestLat = matchedDestLat;
            this.matchedDestLng = matchedDestLng;
            this.errorReason = errorReason == null ? "" : errorReason;
        }
    }

    private static final class PackDescriptor {
        final String packId;
        final boolean isBackbone;
        final double minLat, minLng, maxLat, maxLng;
        final File roadsFile;
        final File spatialFile;

        PackDescriptor(
                String packId, boolean isBackbone,
                double minLat, double minLng, double maxLat, double maxLng,
                File roadsFile, File spatialFile) {
            this.packId = packId;
            this.isBackbone = isBackbone;
            this.minLat = minLat;
            this.minLng = minLng;
            this.maxLat = maxLat;
            this.maxLng = maxLng;
            this.roadsFile = roadsFile;
            this.spatialFile = spatialFile;
        }

        boolean coversPoint(double lat, double lng) {
            return lat >= (minLat - 0.05) && lat <= (maxLat + 0.05)
                    && lng >= (minLng - 0.05) && lng <= (maxLng + 0.05);
        }

        double bboxArea() {
            return Math.max(0.01, (maxLat - minLat) * (maxLng - minLng));
        }
    }

    private static volatile AStarRouter sInstance = null;

    private final List<PackDescriptor> descriptors = new ArrayList<>();
    private final Map<String, MappedGraphPack> openRegional = new LinkedHashMap<>(4, 0.75f, true);
    private MappedGraphPack backbonePack = null;
    private String backbonePackId = null;
    private final GpsMapMatcher matcher = new GpsMapMatcher();
    private volatile boolean closed = false;

    public static synchronized AStarRouter getInstance(Context context) {
        if (sInstance == null && context != null) {
            reloadInstance(context);
        }
        return sInstance;
    }

    public static synchronized void reloadInstance(Context context) {
        if (context == null) return;
        AStarRouter prev = sInstance;
        File dir = new File(context.getFilesDir(), GraphDownloadManager.GRAPH_DIR_NAME);
        try {
            sInstance = new AStarRouter(dir);
            if (prev != null && prev != sInstance) {
                prev.close();
            }
            Log.i(TAG, "AStarRouter reloaded: loaded=" + sInstance.isLoaded()
                    + ", packs=" + sInstance.getLoadedPackIds());
        } catch (Exception e) {
            Log.w(TAG, "AStarRouter reload skipped/failed: " + e.getMessage());
            sInstance = null;
            if (prev != null) prev.close();
        }
    }

    public AStarRouter(File graphDir) throws IOException {
        if (graphDir == null || !graphDir.isDirectory()) {
            throw new IOException("Graph directory missing");
        }
        File manifest = new File(graphDir, GraphDownloadManager.MANIFEST_FILE_NAME);
        if (manifest.isFile()) {
            loadFromManifest(graphDir, manifest);
        }
        if (descriptors.isEmpty()) {
            File legacyRoads = new File(graphDir, GraphDownloadManager.ROADS_FILE_NAME);
            File legacySpatial = new File(graphDir, GraphDownloadManager.SPATIAL_FILE_NAME);
            if (legacyRoads.isFile() && legacySpatial.isFile()) {
                MappedGraphPack pack = MappedGraphPack.open("default", legacyRoads, legacySpatial);
                PackDescriptor desc = new PackDescriptor(
                        "default", (pack.flags & 8) != 0,
                        pack.minLat, pack.minLng, pack.maxLat, pack.maxLng,
                        legacyRoads, legacySpatial
                );
                descriptors.add(desc);
                if (pack.version == MappedGraphPack.SUPPORTED_FORMAT_VERSION) {
                    openRegional.put("default", pack);
                }
            }
        }
        if (descriptors.isEmpty()) {
            throw new IOException("No valid offline graph packs installed in " + graphDir.getAbsolutePath());
        }
    }

    public AStarRouter(String roadsBinPath, String spatialBinPath) throws Exception {
        File rf = new File(roadsBinPath);
        File sf = new File(spatialBinPath);
        MappedGraphPack pack = MappedGraphPack.open("single", rf, sf);
        PackDescriptor desc = new PackDescriptor(
                "single", (pack.flags & 8) != 0,
                pack.minLat, pack.minLng, pack.maxLat, pack.maxLng,
                rf, sf
        );
        descriptors.add(desc);
        if (desc.isBackbone) {
            this.backbonePack = pack;
            this.backbonePackId = "single";
        } else {
            this.openRegional.put("single", pack);
        }
    }

    private void loadFromManifest(File dir, File manifestFile) {
        try {
            byte[] data;
            try (FileInputStream fis = new FileInputStream(manifestFile)) {
                data = new byte[(int) manifestFile.length()];
                int off = 0;
                while (off < data.length) {
                    int n = fis.read(data, off, data.length - off);
                    if (n < 0) break;
                    off += n;
                }
            }
            JSONObject manifest = new JSONObject(new String(data, StandardCharsets.UTF_8));
            JSONArray packsArr = manifest.optJSONArray("packs");
            if (packsArr == null) return;

            for (int i = 0; i < packsArr.length(); i++) {
                JSONObject po = packsArr.getJSONObject(i);
                String pid = po.optString("pack_id", "");
                boolean isBb = po.optBoolean("is_backbone", false);
                JSONObject bbox = po.optJSONObject("bbox");
                JSONArray files = po.optJSONArray("files");
                if (pid.isEmpty() || bbox == null || files == null) continue;

                String roadsName = null;
                String spatialName = null;
                for (int j = 0; j < files.length(); j++) {
                    JSONObject fo = files.getJSONObject(j);
                    String role = fo.optString("role", "");
                    if ("roads".equals(role)) roadsName = fo.optString("name", "");
                    if ("spatial".equals(role)) spatialName = fo.optString("name", "");
                }
                if (roadsName == null || spatialName == null) continue;

                File rf = new File(dir, roadsName);
                File sf = new File(dir, spatialName);
                if (!rf.isFile() || !sf.isFile()) continue;

                PackDescriptor desc = new PackDescriptor(
                        pid, isBb,
                        bbox.optDouble("min_lat", 90.0),
                        bbox.optDouble("min_lng", 180.0),
                        bbox.optDouble("max_lat", -90.0),
                        bbox.optDouble("max_lng", -180.0),
                        rf, sf
                );
                descriptors.add(desc);

                // Validate eagerly (opening via MappedByteBuffer uses OS file mapping, not heap!)
                if (isBb && backbonePack == null) {
                    backbonePack = MappedGraphPack.open(pid, rf, sf);
                    backbonePackId = pid;
                } else if (!isBb && openRegional.size() < MAX_OPEN_REGIONAL_PACKS) {
                    openRegional.put(pid, MappedGraphPack.open(pid, rf, sf));
                }
            }
        } catch (Exception e) {
            Log.w(TAG, "Failed parsing offline manifest: " + e.getMessage());
        }
    }

    public synchronized boolean isLoaded() {
        return !closed && (backbonePack != null || !openRegional.isEmpty() || !descriptors.isEmpty());
    }

    public synchronized List<String> getLoadedPackIds() {
        List<String> ids = new ArrayList<>();
        for (PackDescriptor d : descriptors) ids.add(d.packId);
        return ids;
    }

    public synchronized boolean hasPackCoverageFor(double lat, double lng) {
        if (closed) return false;
        for (PackDescriptor d : descriptors) {
            if (d.coversPoint(lat, lng)) return true;
        }
        return false;
    }

    private synchronized MappedGraphPack acquirePack(PackDescriptor desc) {
        if (desc == null || closed) return null;
        if (desc.isBackbone && desc.packId.equals(backbonePackId) && backbonePack != null && !backbonePack.isClosed()) {
            return backbonePack;
        }
        MappedGraphPack cached = openRegional.get(desc.packId);
        if (cached != null && !cached.isClosed()) {
            return cached;
        }
        try {
            MappedGraphPack opened = MappedGraphPack.open(desc.packId, desc.roadsFile, desc.spatialFile);
            if (desc.isBackbone) {
                if (backbonePack != null) backbonePack.close();
                backbonePack = opened;
                backbonePackId = desc.packId;
            } else {
                while (openRegional.size() >= MAX_OPEN_REGIONAL_PACKS) {
                    String eldestKey = openRegional.keySet().iterator().next();
                    MappedGraphPack evicted = openRegional.remove(eldestKey);
                    if (evicted != null) evicted.close();
                }
                openRegional.put(desc.packId, opened);
            }
            return opened;
        } catch (IOException e) {
            Log.w(TAG, "Failed opening pack " + desc.packId + ": " + e.getMessage());
            return null;
        }
    }

    private PackDescriptor selectBestDescriptorForPoint(double lat, double lng, boolean preferRegional) {
        List<PackDescriptor> regional = new ArrayList<>();
        PackDescriptor bb = null;
        for (PackDescriptor d : descriptors) {
            if (!d.coversPoint(lat, lng)) continue;
            if (d.isBackbone) bb = d;
            else regional.add(d);
        }
        if (preferRegional && !regional.isEmpty()) {
            Collections.sort(regional, new Comparator<PackDescriptor>() {
                @Override
                public int compare(PackDescriptor a, PackDescriptor b) {
                    return Double.compare(a.bboxArea(), b.bboxArea());
                }
            });
            return regional.get(0);
        }
        if (bb != null) return bb;
        return regional.isEmpty() ? null : regional.get(0);
    }

    private List<PackDescriptor> selectCoveringBoth(double lat1, double lng1, double lat2, double lng2) {
        List<PackDescriptor> regional = new ArrayList<>();
        PackDescriptor bb = null;
        for (PackDescriptor d : descriptors) {
            if (d.coversPoint(lat1, lng1) && d.coversPoint(lat2, lng2)) {
                if (d.isBackbone) bb = d;
                else regional.add(d);
            }
        }
        Collections.sort(regional, new Comparator<PackDescriptor>() {
            @Override
            public int compare(PackDescriptor a, PackDescriptor b) {
                return Double.compare(a.bboxArea(), b.bboxArea());
            }
        });
        if (bb != null) regional.add(bb);
        return regional;
    }

    public synchronized MappedGraphPack acquireNetworkForPoint(double lat, double lng) {
        PackDescriptor d = selectBestDescriptorForPoint(lat, lng, true);
        return acquirePack(d);
    }

    public synchronized GpsMapMatcher.MatchResult matchPoint(
            double lat,
            double lng,
            float accuracyM,
            float bearingDeg,
            float speedMps,
            long timestampMs,
            GpsMapMatcher.PrevMatchState prevState) {
        MappedGraphPack pack = acquireNetworkForPoint(lat, lng);
        if (pack == null) {
            return GpsMapMatcher.MatchResult.unavailable(
                    GpsMapMatcher.MatchStatus.UNAVAILABLE_NO_COVERAGE,
                    "No installed offline pack covers coordinate"
            );
        }
        return matcher.match(pack, lat, lng, accuracyM, bearingDeg, speedMps, timestampMs, prevState, 0.0, 6);
    }

    public SnapResult snapToNearestEdge(double lat, double lng) {
        return snapToNearestEdge(lat, lng, 2);
    }

    public synchronized SnapResult snapToNearestEdge(double lat, double lng, int searchRadiusCells) {
        MappedGraphPack pack = acquireNetworkForPoint(lat, lng);
        if (pack == null) return null;
        GpsMapMatcher.MatchResult mr = matcher.match(
                pack, lat, lng, 15f, Float.NaN, 0f, 0L, null, Math.max(500.0, searchRadiusCells * 400.0), 1
        );
        if (!mr.valid || mr.candidates.isEmpty()) return null;
        GpsMapMatcher.CandidateProjection cp = mr.candidates.get(0);
        int pts = pack.getEdgeGeomCount(cp.edgeIdx);
        double[][] shape = new double[pts][2];
        for (int i = 0; i < pts; i++) {
            shape[i][0] = pack.getEdgeGeomLat(cp.edgeIdx, i);
            shape[i][1] = pack.getEdgeGeomLng(cp.edgeIdx, i);
        }
        return new SnapResult(
                cp.edgeId, cp.uNodeIdx, cp.vNodeIdx,
                cp.snappedLat, cp.snappedLng, cp.perpDistanceM,
                cp.uToProjM, cp.projToVM, cp.edgeLengthM,
                cp.oneway, shape
        );
    }

    public RouteResult routeAStar(double startLat, double startLng, double destLat, double destLng) {
        return routeAStar(startLat, startLng, destLat, destLng, Float.NaN);
    }

    public synchronized RouteResult routeAStar(
            double startLat, double startLng, double destLat, double destLng, float bearingDeg) {
        long tStartNs = System.nanoTime();
        if (closed || !isLoaded()) {
            return unavailableResult(0.0, "Offline road graph not loaded", "graph_not_loaded");
        }
        if (!GpsMapMatcher.isValidCoordinate(startLat, startLng)
                || !GpsMapMatcher.isValidCoordinate(destLat, destLng)) {
            return unavailableResult(0.0, "Invalid GPS or destination coordinates", "invalid_coordinates");
        }

        String lastErr = "out_of_coverage";
        List<PackDescriptor> candidates = selectCoveringBoth(startLat, startLng, destLat, destLng);
        for (int i = 0; i < candidates.size(); i++) {
            PackDescriptor desc = candidates.get(i);
            MappedGraphPack pack = acquirePack(desc);
            if (pack == null) continue;
            double snapLim = desc.isBackbone ? 1500.0 : 750.0;
            GpsMapMatcher activeMatcher = desc.isBackbone
                    ? new GpsMapMatcher(GpsMapMatcher.DEFAULT_MAX_ACCURACY_M, snapLim)
                    : matcher;
            RoadPathfinder.RouteResult res = RoadPathfinder.findShortestRoute(
                    pack, activeMatcher, startLat, startLng, destLat, destLng, bearingDeg, false, snapLim
            );
            if (res.valid) {
                double elapsedMs = (System.nanoTime() - tStartNs) / 1_000_000.0;
                return convertPathfinderResult(res, elapsedMs);
            }
            lastErr = desc.packId + ":" + res.errorReason;
        }

        // Cross-region doorstep-to-backbone-to-doorstep stitch when backbone covers corridor
        PackDescriptor bbDesc = null;
        for (PackDescriptor d : descriptors) {
            if (d.isBackbone && d.coversPoint(startLat, startLng) && d.coversPoint(destLat, destLng)) {
                bbDesc = d;
                break;
            }
        }
        if (bbDesc != null) {
            MappedGraphPack bb = acquirePack(bbDesc);
            PackDescriptor dOrig = selectBestDescriptorForPoint(startLat, startLng, true);
            PackDescriptor dDest = selectBestDescriptorForPoint(destLat, destLng, true);
            if (bb != null) {
                double[] pStart = findNearestBackbonePortal(bb, startLat, startLng);
                double[] pDest = findNearestBackbonePortal(bb, destLat, destLng);
                if (pStart != null && pDest != null) {
                    RouteResult stitched = tryStitchedRoute(
                            bb, dOrig, dDest, startLat, startLng, pStart, pDest, destLat, destLng, bearingDeg, tStartNs
                    );
                    if (stitched != null && stitched.success) {
                        return stitched;
                    }
                }
            }
        }

        double elapsedMs = (System.nanoTime() - tStartNs) / 1_000_000.0;
        return unavailableResult(elapsedMs, "Offline route unavailable: " + lastErr, lastErr);
    }

    private double[] findNearestBackbonePortal(MappedGraphPack bb, double lat, double lng) {
        double[] radii = {1200.0, 4000.0, 12000.0, 25000.0};
        for (double r : radii) {
            List<Integer> cands = bb.queryCandidateEdgeIndices(lat, lng, r);
            if (cands.isEmpty()) continue;
            double bestD = Double.POSITIVE_INFINITY;
            double[] bestPt = null;
            for (int eIdx : cands) {
                int u = bb.getEdgeU(eIdx);
                if (u < 0) continue;
                double pLat = bb.getNodeLat(u);
                double pLng = bb.getNodeLng(u);
                double d = GpsMapMatcher.haversineMeters(lat, lng, pLat, pLng);
                if (d < bestD) {
                    bestD = d;
                    bestPt = new double[]{pLat, pLng};
                }
            }
            if (bestPt != null) return bestPt;
        }
        return null;
    }

    private RouteResult tryStitchedRoute(
            MappedGraphPack bb,
            PackDescriptor dOrig,
            PackDescriptor dDest,
            double sLat, double sLng,
            double[] pStart, double[] pDest,
            double dLat, double dLng,
            float bearingDeg,
            long tStartNs) {
        List<RoadPathfinder.RouteResult> legs = new ArrayList<>(3);
        GpsMapMatcher legMatcher = new GpsMapMatcher(GpsMapMatcher.DEFAULT_MAX_ACCURACY_M, 1500.0);
        boolean needOrigLeg = false;
        boolean needDestLeg = false;
        double origGapM = GpsMapMatcher.haversineMeters(sLat, sLng, pStart[0], pStart[1]);
        double destGapM = GpsMapMatcher.haversineMeters(pDest[0], pDest[1], dLat, dLng);

        if (dOrig != null && !dOrig.isBackbone && origGapM > 250.0) {
            needOrigLeg = true;
            MappedGraphPack pO = acquirePack(dOrig);
            if (pO == null) return null;
            RoadPathfinder.RouteResult l1 = RoadPathfinder.findShortestRoute(
                    pO, legMatcher, sLat, sLng, pStart[0], pStart[1], bearingDeg, false, 800.0
            );
            if (!l1.valid) return null;
            legs.add(l1);
        } else if (origGapM > 1500.0 && (dOrig == null || dOrig.isBackbone)) {
            return null;
        }

        if (dDest != null && !dDest.isBackbone && destGapM > 250.0) {
            needDestLeg = true;
        } else if (destGapM > 1500.0 && (dDest == null || dDest.isBackbone)) {
            return null;
        }

        double bbStartLat = needOrigLeg ? pStart[0] : sLat;
        double bbStartLng = needOrigLeg ? pStart[1] : sLng;
        double bbEndLat = needDestLeg ? pDest[0] : dLat;
        double bbEndLng = needDestLeg ? pDest[1] : dLng;

        RoadPathfinder.RouteResult l2 = RoadPathfinder.findShortestRoute(
                bb, legMatcher, bbStartLat, bbStartLng, bbEndLat, bbEndLng,
                needOrigLeg ? Float.NaN : bearingDeg, false, 1500.0
        );
        if (!l2.valid) return null;
        legs.add(l2);

        if (needDestLeg && dDest != null) {
            MappedGraphPack pD = acquirePack(dDest);
            if (pD == null) return null;
            RoadPathfinder.RouteResult l3 = RoadPathfinder.findShortestRoute(
                    pD, legMatcher, pDest[0], pDest[1], dLat, dLng, Float.NaN, false, 800.0
            );
            if (!l3.valid) return null;
            legs.add(l3);
        }

        double totalKm = 0.0;
        double totalMin = 0.0;
        List<Double> latLngMerged = new ArrayList<>();
        List<Integer> edgeIdsMerged = new ArrayList<>();
        StringBuilder packCombo = new StringBuilder();
        for (RoadPathfinder.RouteResult lg : legs) {
            totalKm += lg.distanceKm;
            totalMin += lg.durationMin;
            if (packCombo.length() > 0) packCombo.append("+");
            packCombo.append(lg.packId);
            if (lg.edgeIds != null) {
                for (int eid : lg.edgeIds) edgeIdsMerged.add(eid);
            }
            if (lg.geometryLatLng != null) {
                for (int k = 0; k + 1 < lg.geometryLatLng.length; k += 2) {
                    double la = lg.geometryLatLng[k];
                    double lo = lg.geometryLatLng[k + 1];
                    int sz = latLngMerged.size();
                    if (sz >= 2 && Math.abs(latLngMerged.get(sz - 2) - la) < 1e-6
                            && Math.abs(latLngMerged.get(sz - 1) - lo) < 1e-6) {
                        continue;
                    }
                    latLngMerged.add(la);
                    latLngMerged.add(lo);
                }
            }
        }

        totalKm = Math.round(totalKm * 100.0) / 100.0;
        totalMin = Math.round(totalMin * 10.0) / 10.0;
        int nPts = latLngMerged.size() / 2;
        double[][] coordsLonLat = new double[nPts][2];
        for (int i = 0; i < nPts; i++) {
            coordsLonLat[i][0] = latLngMerged.get(i * 2 + 1);
            coordsLonLat[i][1] = latLngMerged.get(i * 2);
        }
        double[] cumRem = computeCumulativeRemainingKm(coordsLonLat);
        int[] edgeIdsArr = new int[edgeIdsMerged.size()];
        for (int i = 0; i < edgeIdsMerged.size(); i++) edgeIdsArr[i] = edgeIdsMerged.get(i);

        double elapsedMs = (System.nanoTime() - tStartNs) / 1_000_000.0;
        RoadPathfinder.RouteResult first = legs.get(0);
        RoadPathfinder.RouteResult last = legs.get(legs.size() - 1);
        return new RouteResult(
                true, totalKm, totalMin, TripRouteManager.formatDuration(totalMin),
                "road", coordsLonLat, cumRem, edgeIdsArr.length, elapsedMs,
                "Offline stitched OSM A* via " + packCombo,
                TripRouteManager.RouteSource.OFFLINE_ASTAR.sourceKey,
                packCombo.toString(),
                edgeIdsArr,
                first.matchedStartLat, first.matchedStartLng,
                last.matchedDestLat, last.matchedDestLng,
                ""
        );
    }

    private RouteResult convertPathfinderResult(RoadPathfinder.RouteResult res, double elapsedMs) {
        int nPts = res.geometryLatLng == null ? 0 : (res.geometryLatLng.length / 2);
        double[][] coordsLonLat = new double[nPts][2];
        for (int i = 0; i < nPts; i++) {
            coordsLonLat[i][0] = res.geometryLatLng[i * 2 + 1]; // lng
            coordsLonLat[i][1] = res.geometryLatLng[i * 2];     // lat
        }
        double[] cumRem = computeCumulativeRemainingKm(coordsLonLat);
        return new RouteResult(
                true,
                res.distanceKm,
                res.durationMin,
                res.durationText,
                "road",
                coordsLonLat,
                cumRem,
                res.edgeIds == null ? 0 : res.edgeIds.length,
                elapsedMs,
                "Offline OSM A* via pack '" + res.packId + "'",
                TripRouteManager.RouteSource.OFFLINE_ASTAR.sourceKey,
                res.packId,
                res.edgeIds,
                res.matchedStartLat,
                res.matchedStartLng,
                res.matchedDestLat,
                res.matchedDestLng,
                ""
        );
    }

    private static double[] computeCumulativeRemainingKm(double[][] coordsLonLat) {
        int n = coordsLonLat.length;
        double[] cum = new double[n];
        if (n == 0) return cum;
        double running = 0.0;
        for (int i = n - 2; i >= 0; i--) {
            double lon1 = coordsLonLat[i][0];
            double lat1 = coordsLonLat[i][1];
            double lon2 = coordsLonLat[i + 1][0];
            double lat2 = coordsLonLat[i + 1][1];
            running += GpsMapMatcher.haversineMeters(lat1, lon1, lat2, lon2) / 1000.0;
            cum[i] = Math.round(running * 1000.0) / 1000.0;
        }
        cum[n - 1] = 0.0;
        return cum;
    }

    private static RouteResult unavailableResult(double elapsedMs, String message, String reason) {
        return new RouteResult(
                false, Double.NaN, Double.NaN, "Unavailable",
                "unavailable", new double[0][0], new double[0],
                0, elapsedMs, message,
                TripRouteManager.RouteSource.UNAVAILABLE.sourceKey,
                "", null, Double.NaN, Double.NaN, Double.NaN, Double.NaN, reason
        );
    }

    @Override
    public synchronized void close() {
        closed = true;
        if (backbonePack != null) {
            backbonePack.close();
            backbonePack = null;
        }
        for (MappedGraphPack p : openRegional.values()) {
            p.close();
        }
        openRegional.clear();
        descriptors.clear();
    }
}
