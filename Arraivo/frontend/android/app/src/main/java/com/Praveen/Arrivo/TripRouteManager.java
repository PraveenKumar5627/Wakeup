package com.Praveen.Arrivo;

import java.util.Locale;

/**
 * Dynamic Route Rerouting & 4-Tier Routing Priority Controller for Android.
 *
 * Priority Order:
 *  1. offline_astar  (installed local OSM road graph)
 *  2. online_osrm    (live OSRM routing service)
 *  3. cached_road    (last verified route trimmed along cached geometry)
 *  4. unavailable    (explicit unavailable; NEVER substitutes straight-line Haversine)
 */
public final class TripRouteManager {

    public enum RouteSource {
        OFFLINE_ASTAR("offline_astar", "road", true),
        ONLINE_OSRM("online_osrm", "road", true),
        CACHED_ROAD("cached_road", "cached_road", true),
        UNAVAILABLE("unavailable", "unavailable", false);

        public final String sourceKey;
        public final String routeType;
        public final boolean verifiedRoad;

        RouteSource(String sourceKey, String routeType, boolean verifiedRoad) {
            this.sourceKey = sourceKey;
            this.routeType = routeType;
            this.verifiedRoad = verifiedRoad;
        }
    }

    public interface RouteProvider {
        ProviderResult computeRoute(double originLat, double originLng, double destLat, double destLng, float bearingDeg);
    }

    public interface CachedRouteSupplier {
        CachedRouteData getCachedRoute();
    }

    public static final class ProviderResult {
        public final boolean valid;
        public final double distanceKm;
        public final double durationMin;
        public final String durationText;
        public final double[] geometryLatLng;
        public final int[] edgeIds;
        public final String errorReason;

        public ProviderResult(
                boolean valid,
                double distanceKm,
                double durationMin,
                String durationText,
                double[] geometryLatLng,
                int[] edgeIds,
                String errorReason) {
            this.valid = valid;
            this.distanceKm = distanceKm;
            this.durationMin = durationMin;
            this.durationText = durationText;
            this.geometryLatLng = geometryLatLng;
            this.edgeIds = edgeIds;
            this.errorReason = errorReason == null ? "" : errorReason;
        }

        public static ProviderResult failure(String reason) {
            return new ProviderResult(false, Double.NaN, Double.NaN, "Unavailable", null, null, reason);
        }
    }

    public static final class CachedRouteData {
        public final double totalDistanceKm;
        public final double durationMin;
        public final double[] geometryLatLng;

        public CachedRouteData(double totalDistanceKm, double durationMin, double[] geometryLatLng) {
            this.totalDistanceKm = totalDistanceKm;
            this.durationMin = durationMin;
            this.geometryLatLng = geometryLatLng;
        }
    }

    public static final class RouteUpdate {
        public final boolean valid;
        public final double distanceKm;
        public final double durationMin;
        public final String durationText;
        public final RouteSource routeSource;
        public final String routeType;
        public final boolean isVerifiedRoad;
        public final double[] geometryLatLng;
        public final boolean rerouted;
        public final double offRouteDistanceM;
        public final String matchStatus;
        public final String errorReason;

        public RouteUpdate(
                boolean valid,
                double distanceKm,
                double durationMin,
                String durationText,
                RouteSource routeSource,
                double[] geometryLatLng,
                boolean rerouted,
                double offRouteDistanceM,
                String matchStatus,
                String errorReason) {
            this.valid = valid;
            this.distanceKm = distanceKm;
            this.durationMin = durationMin;
            this.durationText = durationText;
            this.routeSource = routeSource;
            this.routeType = routeSource.routeType;
            this.isVerifiedRoad = routeSource.verifiedRoad;
            this.geometryLatLng = geometryLatLng;
            this.rerouted = rerouted;
            this.offRouteDistanceM = offRouteDistanceM;
            this.matchStatus = matchStatus == null ? "" : matchStatus;
            this.errorReason = errorReason == null ? "" : errorReason;
        }
    }

    private static final class ActiveState {
        double destLat;
        double destLng;
        double[] geometryLatLng;
        double totalDistanceM;
        double durationSec;
        RouteSource routeSource;
        double lastProgressM;
        long lastRerouteTsMs;
        int consecutiveOffRoute;
        GpsMapMatcher.PrevMatchState prevMatch;
    }

    public static final double ON_ROUTE_BASE_TOLERANCE_M = 45.0;
    public static final double OFF_ROUTE_BASE_THRESHOLD_M = 75.0;
    public static final double EXTREME_DEVIATION_M = 350.0;
    public static final long REROUTE_COOLDOWN_MS = 10_000L;
    public static final int OFF_ROUTE_HYSTERESIS_COUNT = 2;
    public static final double CACHED_MAX_OFF_CORRIDOR_M = 1_500.0;

    private final GpsMapMatcher matcher;
    private ActiveState activeState;

    public TripRouteManager() {
        this(new GpsMapMatcher());
    }

    public TripRouteManager(GpsMapMatcher matcher) {
        this.matcher = matcher;
    }

    public synchronized void reset() {
        this.activeState = null;
    }

    public synchronized RouteUpdate computeWithPriority(
            double originLat,
            double originLng,
            double destLat,
            double destLng,
            float bearingDeg,
            RouteProvider offlineProvider,
            RouteProvider onlineProvider,
            CachedRouteSupplier cachedSupplier,
            String preconditionError) {
        StringBuilder errs = new StringBuilder();
        if (preconditionError != null && !preconditionError.isEmpty()) {
            errs.append(preconditionError);
        }

        if (offlineProvider != null) {
            try {
                ProviderResult res = offlineProvider.computeRoute(originLat, originLng, destLat, destLng, bearingDeg);
                if (res != null && res.valid && Double.isFinite(res.distanceKm) && res.distanceKm >= 0.0) {
                    double dKm = round2(res.distanceKm);
                    double durM = Double.isFinite(res.durationMin) && res.durationMin >= 0.0 ? round1(res.durationMin) : 0.0;
                    String durTxt = (res.durationText != null && !res.durationText.isEmpty())
                            ? res.durationText : formatDuration(durM);
                    return new RouteUpdate(
                            true, dKm, durM, durTxt, RouteSource.OFFLINE_ASTAR,
                            res.geometryLatLng, true, 0.0, "", ""
                    );
                }
                if (res != null && !res.errorReason.isEmpty()) {
                    appendErr(errs, "offline:" + res.errorReason);
                }
            } catch (Exception e) {
                appendErr(errs, "offline_err:" + e.getMessage());
            }
        }

        if (onlineProvider != null) {
            try {
                ProviderResult res = onlineProvider.computeRoute(originLat, originLng, destLat, destLng, bearingDeg);
                if (res != null && res.valid && Double.isFinite(res.distanceKm) && res.distanceKm >= 0.0) {
                    double dKm = round2(res.distanceKm);
                    double durM = Double.isFinite(res.durationMin) && res.durationMin >= 0.0 ? round1(res.durationMin) : 0.0;
                    String durTxt = (res.durationText != null && !res.durationText.isEmpty())
                            ? res.durationText : formatDuration(durM);
                    return new RouteUpdate(
                            true, dKm, durM, durTxt, RouteSource.ONLINE_OSRM,
                            res.geometryLatLng, true, 0.0, "", ""
                    );
                }
                if (res != null && !res.errorReason.isEmpty()) {
                    appendErr(errs, "online:" + res.errorReason);
                }
            } catch (Exception e) {
                appendErr(errs, "online_err:" + e.getMessage());
            }
        }

        if (cachedSupplier != null) {
            CachedRouteData cached = cachedSupplier.getCachedRoute();
            if (cached != null && cached.geometryLatLng != null && cached.geometryLatLng.length >= 4
                    && cached.totalDistanceKm > 0.0) {
                double totalM = cached.totalDistanceKm * 1000.0;
                GpsMapMatcher.ProjectionOutput proj = new GpsMapMatcher.ProjectionOutput();
                GpsMapMatcher.projectPointToPolylineList(cached.geometryLatLng, totalM, originLat, originLng, proj);
                if (proj.perpDistM <= CACHED_MAX_OFF_CORRIDOR_M) {
                    double remKm = round2(Math.max(0.0, proj.projToVM / 1000.0));
                    double totalMin = cached.durationMin > 0.0 ? cached.durationMin : (cached.totalDistanceKm / 45.0 * 60.0);
                    double remRatio = totalM > 0.0 ? (proj.projToVM / totalM) : 1.0;
                    double durM = round1(Math.max(0.0, totalMin * remRatio));
                    return new RouteUpdate(
                            true, remKm, durM, formatDuration(durM), RouteSource.CACHED_ROAD,
                            cached.geometryLatLng, false, proj.perpDistM, "", errs.toString()
                    );
                }
                appendErr(errs, "cached_too_far:" + Math.round(proj.perpDistM) + "m");
            }
        }

        return new RouteUpdate(
                false, Double.NaN, Double.NaN, "Unavailable", RouteSource.UNAVAILABLE,
                null, false, 0.0, "",
                errs.length() > 0 ? errs.toString() : "No verified offline, online, or cached route available"
        );
    }

    public synchronized RouteUpdate updatePosition(
            double lat,
            double lng,
            double destLat,
            double destLng,
            long timestampMs,
            float accuracyM,
            float bearingDeg,
            float speedMps,
            GpsMapMatcher.NetworkAccess network,
            RouteProvider offlineProvider,
            RouteProvider onlineProvider,
            CachedRouteSupplier cachedSupplier) {
        if (activeState != null
                && (Math.abs(activeState.destLat - destLat) > 1e-4 || Math.abs(activeState.destLng - destLng) > 1e-4)) {
            activeState = null;
        }

        GpsMapMatcher.MatchResult matchRes = null;
        if (network != null) {
            matchRes = matcher.match(
                    network, lat, lng, accuracyM, bearingDeg, speedMps, timestampMs,
                    activeState != null ? activeState.prevMatch : null,
                    0.0, 5
            );
            if (matchRes.status == GpsMapMatcher.MatchStatus.GLITCH_REJECTED && activeState != null) {
                if (activeState.prevMatch != null) {
                    activeState.prevMatch.consecutiveGlitches++;
                }
                double remKm = round2(Math.max(0.0, (activeState.totalDistanceM - activeState.lastProgressM) / 1000.0));
                double durM = round1(activeState.durationSec / 60.0);
                return new RouteUpdate(
                        true, remKm, durM, formatDuration(durM), activeState.routeSource,
                        activeState.geometryLatLng, false, 0.0, matchRes.status.wireValue, matchRes.reason
                );
            }
        }

        double queryLat = (matchRes != null && matchRes.valid) ? matchRes.snappedLat : lat;
        double queryLng = (matchRes != null && matchRes.valid) ? matchRes.snappedLng : lng;
        String matchWire = matchRes != null ? matchRes.status.wireValue : "";

        if (activeState != null && activeState.geometryLatLng != null && activeState.geometryLatLng.length >= 4) {
            double effAcc = (!Float.isNaN(accuracyM) && accuracyM > 0f) ? accuracyM : 20.0;
            GpsMapMatcher.ProjectionOutput proj = new GpsMapMatcher.ProjectionOutput();
            GpsMapMatcher.projectPointToPolylineList(
                    activeState.geometryLatLng, activeState.totalDistanceM, queryLat, queryLng, proj
            );

            double onTol = Math.max(ON_ROUTE_BASE_TOLERANCE_M, effAcc * 1.5);
            double offThresh = Math.max(OFF_ROUTE_BASE_THRESHOLD_M, effAcc * 2.0);

            if (proj.perpDistM <= onTol) {
                activeState.consecutiveOffRoute = 0;
                activeState.lastProgressM = proj.uToProjM;
                if (matchRes != null && matchRes.valid) {
                    activeState.prevMatch = new GpsMapMatcher.PrevMatchState(
                            lat, lng, queryLat, queryLng, matchRes.edgeId,
                            matchRes.uNodeIdx, matchRes.vNodeIdx, timestampMs, 0
                    );
                }
                double remKm = round2(Math.max(0.0, proj.projToVM / 1000.0));
                double remRatio = activeState.totalDistanceM > 0.0 ? (proj.projToVM / activeState.totalDistanceM) : 1.0;
                double durM = round1(Math.max(0.0, (activeState.durationSec / 60.0) * remRatio));
                return new RouteUpdate(
                        true, remKm, durM, formatDuration(durM), activeState.routeSource,
                        activeState.geometryLatLng, false, proj.perpDistM, matchWire, ""
                );
            }

            if (proj.perpDistM > offThresh) {
                activeState.consecutiveOffRoute++;
            } else {
                double remKm = round2(Math.max(0.0, proj.projToVM / 1000.0));
                double remRatio = activeState.totalDistanceM > 0.0 ? (proj.projToVM / activeState.totalDistanceM) : 1.0;
                double durM = round1(Math.max(0.0, (activeState.durationSec / 60.0) * remRatio));
                return new RouteUpdate(
                        true, remKm, durM, formatDuration(durM), activeState.routeSource,
                        activeState.geometryLatLng, false, proj.perpDistM, matchWire, ""
                );
            }

            boolean cooldownOk = (timestampMs - activeState.lastRerouteTsMs) >= REROUTE_COOLDOWN_MS;
            boolean extreme = proj.perpDistM >= EXTREME_DEVIATION_M && effAcc <= 60.0;
            boolean shouldReroute = extreme || (activeState.consecutiveOffRoute >= OFF_ROUTE_HYSTERESIS_COUNT && cooldownOk);
            if (!shouldReroute) {
                double remKm = round2(Math.max(0.0, proj.projToVM / 1000.0));
                double remRatio = activeState.totalDistanceM > 0.0 ? (proj.projToVM / activeState.totalDistanceM) : 1.0;
                double durM = round1(Math.max(0.0, (activeState.durationSec / 60.0) * remRatio));
                return new RouteUpdate(
                        true, remKm, durM, formatDuration(durM), activeState.routeSource,
                        activeState.geometryLatLng, false, proj.perpDistM, matchWire, ""
                );
            }
        }

        String preErr = "";
        if (matchRes != null && !matchRes.valid) {
            preErr = "map_match:" + matchRes.status.wireValue + ":" + matchRes.reason;
        }

        RouteUpdate fresh = computeWithPriority(
                queryLat, queryLng, destLat, destLng, bearingDeg,
                offlineProvider, onlineProvider, cachedSupplier, preErr
        );

        RouteUpdate out = new RouteUpdate(
                fresh.valid, fresh.distanceKm, fresh.durationMin, fresh.durationText,
                fresh.routeSource, fresh.geometryLatLng, fresh.rerouted,
                fresh.offRouteDistanceM, matchWire, fresh.errorReason
        );

        if (out.valid && out.isVerifiedRoad && out.geometryLatLng != null && out.geometryLatLng.length >= 4
                && Double.isFinite(out.distanceKm)) {
            ActiveState next = new ActiveState();
            next.destLat = destLat;
            next.destLng = destLng;
            next.geometryLatLng = out.geometryLatLng;
            next.totalDistanceM = out.distanceKm * 1000.0;
            next.durationSec = Double.isFinite(out.durationMin) ? out.durationMin * 60.0 : 0.0;
            next.routeSource = out.routeSource;
            next.lastProgressM = 0.0;
            next.lastRerouteTsMs = timestampMs;
            next.consecutiveOffRoute = 0;
            if (matchRes != null && matchRes.valid) {
                next.prevMatch = new GpsMapMatcher.PrevMatchState(
                        lat, lng, queryLat, queryLng, matchRes.edgeId,
                        matchRes.uNodeIdx, matchRes.vNodeIdx, timestampMs, 0
                );
            }
            this.activeState = next;
        }

        return out;
    }

    public static String formatDuration(double minutes) {
        if (!Double.isFinite(minutes) || minutes < 0.0) {
            return "Unavailable";
        }
        int totalM = (int) Math.max(0L, Math.round(minutes));
        int hrs = totalM / 60;
        int mins = totalM % 60;
        if (hrs > 0) {
            return String.format(Locale.US, "%d hr %d min", hrs, mins);
        }
        return String.format(Locale.US, "%d min", mins);
    }

    private static void appendErr(StringBuilder sb, String part) {
        if (part == null || part.isEmpty()) return;
        if (sb.length() > 0) sb.append("; ");
        sb.append(part);
    }

    private static double round2(double v) {
        return Math.round(v * 100.0) / 100.0;
    }

    private static double round1(double v) {
        return Math.round(v * 10.0) / 10.0;
    }
}
