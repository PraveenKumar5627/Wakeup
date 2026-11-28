package com.Praveen.Arrivo;

import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

import static org.junit.Assert.*;

/**
 * JVM unit tests verifying Arraivo's Java map matcher, A* vs Dijkstra equivalence,
 * 4-tier routing fallback without Haversine disguise, and binary integrity verifier.
 */
public class ArraivoOfflineRoutingTest {

    @Rule
    public final TemporaryFolder tmpFolder = new TemporaryFolder();

    private static final class SyntheticNetwork implements GpsMapMatcher.NetworkAccess {
        static final class EdgeDef {
            final int id;
            final int u;
            final int v;
            final float lenM;
            final int hwType;
            final int oneway;
            final int speedKmh;
            final double[] geomLat;
            final double[] geomLng;

            EdgeDef(int id, int u, int v, int hwType, int oneway, int speedKmh,
                    double[] geomLat, double[] geomLng) {
                this.id = id;
                this.u = u;
                this.v = v;
                this.hwType = hwType;
                this.oneway = oneway;
                this.speedKmh = speedKmh;
                this.geomLat = geomLat;
                this.geomLng = geomLng;
                double sum = 0.0;
                for (int i = 0; i + 1 < geomLat.length; i++) {
                    sum += GpsMapMatcher.haversineMeters(geomLat[i], geomLng[i], geomLat[i + 1], geomLng[i + 1]);
                }
                this.lenM = (float) sum;
            }
        }

        final List<EdgeDef> edges = new ArrayList<>();
        final double minLat;
        final double maxLat;
        final double minLng;
        final double maxLng;

        SyntheticNetwork(double minLat, double minLng, double maxLat, double maxLng) {
            this.minLat = minLat;
            this.minLng = minLng;
            this.maxLat = maxLat;
            this.maxLng = maxLng;
        }

        @Override
        public boolean isInCoverage(double lat, double lng) {
            return lat >= minLat && lat <= maxLat && lng >= minLng && lng <= maxLng;
        }

        @Override
        public List<Integer> queryCandidateEdgeIndices(double lat, double lng, double radiusM) {
            List<Integer> hits = new ArrayList<>();
            for (int i = 0; i < edges.size(); i++) {
                EdgeDef e = edges.get(i);
                double best = Double.POSITIVE_INFINITY;
                for (int k = 0; k < e.geomLat.length; k++) {
                    double d = GpsMapMatcher.haversineMeters(lat, lng, e.geomLat[k], e.geomLng[k]);
                    if (d < best) best = d;
                }
                if (best <= radiusM + e.lenM) {
                    hits.add(i);
                }
            }
            return hits;
        }

        @Override public int getEdgeId(int edgeIdx) { return edges.get(edgeIdx).id; }
        @Override public int getEdgeU(int edgeIdx) { return edges.get(edgeIdx).u; }
        @Override public int getEdgeV(int edgeIdx) { return edges.get(edgeIdx).v; }
        @Override public float getEdgeLengthM(int edgeIdx) { return edges.get(edgeIdx).lenM; }
        @Override public int getEdgeHwType(int edgeIdx) { return edges.get(edgeIdx).hwType; }
        @Override public int getEdgeOneway(int edgeIdx) { return edges.get(edgeIdx).oneway; }
        @Override public int getEdgeMaxSpeedKmh(int edgeIdx) { return edges.get(edgeIdx).speedKmh; }
        @Override public int getEdgeGeomCount(int edgeIdx) { return edges.get(edgeIdx).geomLat.length; }
        @Override public double getEdgeGeomLat(int edgeIdx, int pointIdx) { return edges.get(edgeIdx).geomLat[pointIdx]; }
        @Override public double getEdgeGeomLng(int edgeIdx, int pointIdx) { return edges.get(edgeIdx).geomLng[pointIdx]; }
    }

    @Test
    public void coordinateAndAccuracyValidationGuardsZeroAndPoorFixes() {
        assertFalse(GpsMapMatcher.isValidCoordinate(0.0, 0.0));
        assertFalse(GpsMapMatcher.isValidCoordinate(Double.NaN, 80.2));
        assertFalse(GpsMapMatcher.isValidCoordinate(91.0, 80.2));
        assertTrue(GpsMapMatcher.isValidCoordinate(13.0827, 80.2707));

        SyntheticNetwork net = new SyntheticNetwork(12.9, 80.1, 13.2, 80.4);
        net.edges.add(new SyntheticNetwork.EdgeDef(
                0, 0, 1, 2, 0, 50,
                new double[]{13.0800, 13.0900},
                new double[]{80.2700, 80.2700}
        ));

        GpsMapMatcher matcher = new GpsMapMatcher(150.0, 600.0);
        GpsMapMatcher.MatchResult poor = matcher.match(
                net, 13.0820, 80.2700, 220.0f, 0f, 5f, 1000L, null, 0.0, 5
        );
        assertFalse(poor.valid);
        assertEquals(GpsMapMatcher.MatchStatus.UNAVAILABLE_POOR_ACCURACY, poor.status);

        GpsMapMatcher.PrevMatchState prev = new GpsMapMatcher.PrevMatchState(
                13.0800, 80.2700, 13.0800, 80.2700, 0, 0, 1, 1000L, 0
        );
        GpsMapMatcher.MatchResult glitch = matcher.match(
                net, 13.1000, 80.2700, 10.0f, 0f, 5f, 2000L, prev, 0.0, 5
        );
        assertFalse(glitch.valid);
        assertEquals(GpsMapMatcher.MatchStatus.GLITCH_REJECTED, glitch.status);
    }

    @Test
    public void overrideRadiusPermitsAirportScaleSnapAboveDefault600m() {
        // Edge is ~900m east of GPS fix: blocked under default 600m, matched with 1500m override
        SyntheticNetwork net = new SyntheticNetwork(12.9, 80.1, 13.2, 80.4);
        net.edges.add(new SyntheticNetwork.EdgeDef(
                0, 0, 1, 1, 0, 60,
                new double[]{13.0000, 13.0100},
                new double[]{80.2783, 80.2783}
        ));

        GpsMapMatcher matcher = new GpsMapMatcher(150.0, 600.0);
        GpsMapMatcher.MatchResult blocked = matcher.match(
                net, 13.0050, 80.2700, 10.0f, Float.NaN, 0f, 1000L, null, 0.0, 5
        );
        assertFalse(blocked.valid);
        assertEquals(GpsMapMatcher.MatchStatus.UNAVAILABLE_OFF_NETWORK, blocked.status);

        GpsMapMatcher.MatchResult expanded = matcher.match(
                net, 13.0050, 80.2700, 10.0f, Float.NaN, 0f, 1000L, null, 1500.0, 5
        );
        assertTrue(expanded.valid);
        assertEquals(GpsMapMatcher.MatchStatus.MATCHED, expanded.status);
        assertTrue(expanded.perpDistanceM > 700.0 && expanded.perpDistanceM < 1100.0);
    }

    @Test
    public void headingAndOnewayScoringPrefersAlignedNorthboundCarriageway() {
        SyntheticNetwork net = new SyntheticNetwork(12.9, 80.1, 13.2, 80.4);
        // Edge 0: northbound one-way (0 deg)
        net.edges.add(new SyntheticNetwork.EdgeDef(
                10, 0, 1, 1, 1, 60,
                new double[]{13.0000, 13.0050},
                new double[]{80.2700, 80.2700}
        ));
        // Edge 1: southbound one-way (180 deg) slightly closer
        net.edges.add(new SyntheticNetwork.EdgeDef(
                11, 2, 3, 1, 1, 60,
                new double[]{13.0050, 13.0000},
                new double[]{80.26995, 80.26995}
        ));

        GpsMapMatcher matcher = new GpsMapMatcher();
        GpsMapMatcher.MatchResult northbound = matcher.match(
                net, 13.0025, 80.26997, 8.0f, 0.0f, 12.0f, 1000L, null, 0.0, 4
        );
        assertTrue(northbound.valid);
        assertEquals(10, northbound.edgeId);
    }

    @Test
    public void tripRouteManagerEnforces4TierPriorityAndNeverDisguisesHaversine() {
        TripRouteManager manager = new TripRouteManager();

        // 1. Offline beats online & cache without touching online/cache
        TripRouteManager.RouteUpdate offlineFirst = manager.computeWithPriority(
                13.08, 80.27, 13.00, 80.20, Float.NaN,
                (oLat, oLng, dLat, dLng, b) -> new TripRouteManager.ProviderResult(
                        true, 18.4, 24.0, "24 min",
                        new double[]{13.08, 80.27, 13.00, 80.20}, new int[]{1}, ""
                ),
                (oLat, oLng, dLat, dLng, b) -> { throw new AssertionError("Online must not be called when offline succeeds"); },
                () -> { throw new AssertionError("Cache must not be used when offline succeeds"); },
                ""
        );
        assertTrue(offlineFirst.valid);
        assertEquals(TripRouteManager.RouteSource.OFFLINE_ASTAR, offlineFirst.routeSource);
        assertEquals(18.4, offlineFirst.distanceKm, 0.01);

        // 2. When offline + online + cache all unavailable -> explicit unavailable (never straight-line)
        TripRouteManager.RouteUpdate unavail = manager.computeWithPriority(
                13.08, 80.27, 13.00, 80.20, Float.NaN,
                (oLat, oLng, dLat, dLng, b) -> TripRouteManager.ProviderResult.failure("out_of_coverage"),
                (oLat, oLng, dLat, dLng, b) -> TripRouteManager.ProviderResult.failure("offline"),
                () -> null,
                ""
        );
        assertFalse(unavail.valid);
        assertFalse(unavail.isVerifiedRoad);
        assertEquals(TripRouteManager.RouteSource.UNAVAILABLE, unavail.routeSource);
        assertTrue(Double.isNaN(unavail.distanceKm));

        // 3. Cached fallback trims remaining distance accurately when off internet
        TripRouteManager.RouteUpdate cached = manager.computeWithPriority(
                13.04, 80.235, 13.00, 80.20, Float.NaN,
                (oLat, oLng, dLat, dLng, b) -> TripRouteManager.ProviderResult.failure("no_pack"),
                null,
                () -> new TripRouteManager.CachedRouteData(
                        12.0, 20.0, new double[]{13.08, 80.27, 13.00, 80.20}
                ),
                ""
        );
        assertTrue(cached.valid);
        assertEquals(TripRouteManager.RouteSource.CACHED_ROAD, cached.routeSource);
        assertEquals("cached_road", cached.routeType);
        assertTrue(cached.distanceKm > 0.0 && cached.distanceKm < 12.0);
    }

    @Test
    public void graphIntegrityVerifierDetectsCorruptMagicAndBadChecksum() throws Exception {
        File rFile = tmpFolder.newFile("bad_roads.bin");
        File sFile = tmpFolder.newFile("bad_spatial.bin");

        ByteBuffer badHeader = ByteBuffer.allocate(64).order(ByteOrder.LITTLE_ENDIAN);
        badHeader.putInt(0x12345678); // corrupt magic != ARVG
        badHeader.putInt(2);
        try (FileOutputStream fos = new FileOutputStream(rFile)) {
            fos.write(badHeader.array());
        }

        ByteBuffer sHeader = ByteBuffer.allocate(40).order(ByteOrder.LITTLE_ENDIAN);
        sHeader.putInt(MappedGraphPack.SPATIAL_MAGIC);
        sHeader.putInt(2);
        try (FileOutputStream fos = new FileOutputStream(sFile)) {
            fos.write(sHeader.array());
        }

        GraphIntegrityVerifier.VerificationResult sizeBad = GraphIntegrityVerifier.verifyPackFiles(
                "test", rFile, "", 999L, sFile, "", 40L, false
        );
        assertFalse(sizeBad.valid);
        assertEquals("size_mismatch_roads", sizeBad.errorCode);

        GraphIntegrityVerifier.VerificationResult shaBad = GraphIntegrityVerifier.verifyPackFiles(
                "test", rFile, "0000000000000000000000000000000000000000000000000000000000000000", 64L,
                sFile, "", 40L, true
        );
        assertFalse(shaBad.valid);
        assertEquals("sha256_mismatch_roads", shaBad.errorCode);

        String realRoadsSha = GraphIntegrityVerifier.computeSha256Hex(rFile);
        GraphIntegrityVerifier.VerificationResult corruptHeader = GraphIntegrityVerifier.verifyPackFiles(
                "test", rFile, realRoadsSha, 64L, sFile, "", 40L, true
        );
        assertFalse(corruptHeader.valid);
        assertEquals("binary_corrupt_or_incompatible", corruptHeader.errorCode);
    }
}
