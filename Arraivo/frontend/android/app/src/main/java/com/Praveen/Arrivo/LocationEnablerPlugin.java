package com.Praveen.Arrivo;

import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.IntentSender;
import android.location.LocationManager;
import android.net.Uri;
import android.provider.Settings;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import com.google.android.gms.common.api.ResolvableApiException;
import com.google.android.gms.location.LocationRequest;
import com.google.android.gms.location.LocationServices;
import com.google.android.gms.location.LocationSettingsRequest;
import com.google.android.gms.location.LocationSettingsResponse;
import com.google.android.gms.location.Priority;
import com.google.android.gms.location.SettingsClient;
import com.google.android.gms.tasks.Task;

@CapacitorPlugin(name = "LocationEnabler")
public class LocationEnablerPlugin extends Plugin {

    @PluginMethod
    public void isLocationEnabled(PluginCall call) {
        boolean enabled = checkIsLocationEnabled();
        JSObject ret = new JSObject();
        ret.put("enabled", enabled);
        call.resolve(ret);
    }

    @PluginMethod
    public void enableLocation(PluginCall call) {
        try {
            LocationRequest locationRequest = new LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 1000)
                    .setMinUpdateIntervalMillis(500)
                    .build();

            LocationSettingsRequest.Builder builder = new LocationSettingsRequest.Builder()
                    .addLocationRequest(locationRequest)
                    .setAlwaysShow(true);

            SettingsClient client = LocationServices.getSettingsClient(getActivity());
            Task<LocationSettingsResponse> task = client.checkLocationSettings(builder.build());

            task.addOnSuccessListener(getActivity(), locationSettingsResponse -> {
                JSObject ret = new JSObject();
                ret.put("enabled", true);
                call.resolve(ret);
            });

            task.addOnFailureListener(getActivity(), e -> {
                if (e instanceof ResolvableApiException) {
                    try {
                        ResolvableApiException resolvable = (ResolvableApiException) e;
                        MainActivity activity = (MainActivity) getActivity();
                        if (activity != null) {
                            activity.setPendingLocationCall(call);
                            resolvable.startResolutionForResult(activity, MainActivity.REQUEST_CHECK_SETTINGS);
                            return;
                        }
                    } catch (IntentSender.SendIntentException sendEx) {
                        openLocationSettings(call);
                        return;
                    }
                }
                openLocationSettings(call);
            });
        } catch (Exception ex) {
            openLocationSettings(call);
        }
    }

    @PluginMethod
    public void openLocationSettings(PluginCall call) {
        try {
            Intent intent = new Intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(intent);
            JSObject ret = new JSObject();
            ret.put("opened", true);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not open location settings: " + e.getMessage());
        }
    }

    @Override
    public void load() {
        super.load();
        TripTrackingService.setStatusListener(snapshot -> {
            try {
                JSObject ret = snapshotToJSObject(snapshot);
                notifyListeners("onTripLocationUpdate", ret);
            } catch (Exception ignored) {}
        });
    }

    private JSObject snapshotToJSObject(TripTrackingService.TripSnapshot s) {
        JSObject ret = new JSObject();
        if (s == null) return ret;
        ret.put("isRunning", s.isRunning);
        ret.put("latitude", s.latitude);
        ret.put("longitude", s.longitude);
        ret.put("accuracy", s.accuracy);
        ret.put("speed", s.speed);
        ret.put("timestamp", s.timestamp);
        ret.put("timestampIso", s.timestampIso);
        ret.put("travelledDistanceKm", s.travelledDistanceKm);
        ret.put("remainingDistanceKm", s.remainingDistanceKm);
        ret.put("roadDistanceKm", s.remainingDistanceKm);
        ret.put("distanceKm", s.remainingDistanceKm);
        ret.put("isValid", "road".equals(s.routeType) || "cached_road".equals(s.routeType));
        ret.put("initialDistanceKm", s.initialDistanceKm);
        ret.put("alertDistanceKm", s.alertDistanceKm);
        ret.put("durationMin", s.durationMin);
        ret.put("durationText", s.durationText);
        ret.put("etaText", s.etaText);
        ret.put("routeType", s.routeType);
        ret.put("alarmFired", s.alarmFired);
        ret.put("isWithinThreshold", s.isWithinThreshold);
        ret.put("lastUpdateFormatted", s.lastUpdateFormatted);
        ret.put("gpsActive", s.gpsActive);
        ret.put("destLat", s.destLat);
        ret.put("destLng", s.destLng);
        ret.put("destName", s.destName);
        ret.put("isSnoozed", s.isSnoozed);
        ret.put("snoozeUntil", s.snoozeUntil);
        ret.put("isAlarmPlaying", s.isAlarmPlaying);
        return ret;
    }

    @PluginMethod
    public void snoozeAlarm(PluginCall call) {
        try {
            int minutes = call.getInt("minutes", 5);
            int seconds = call.getInt("seconds", 0);
            TripTrackingService.snoozeActiveAlarm(getContext(), minutes, seconds);
            JSObject ret = new JSObject();
            ret.put("snoozed", true);
            ret.put("minutes", minutes);
            ret.put("seconds", seconds);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not snooze alarm: " + e.getMessage());
        }
    }

    @PluginMethod
    public void expireSnooze(PluginCall call) {
        try {
            TripTrackingService instance = TripTrackingService.getActiveInstance();
            if (instance != null) {
                instance.expireSnoozeAndReevaluate();
                JSObject ret = new JSObject();
                ret.put("expired", true);
                call.resolve(ret);
            } else {
                call.reject("TripTrackingService is not running");
            }
        } catch (Exception e) {
            call.reject("Could not expire snooze: " + e.getMessage());
        }
    }

    @PluginMethod
    public void stopAlarm(PluginCall call) {
        try {
            AlarmPlayer.getInstance(getContext()).stopAlarm();
            TripTrackingService instance = TripTrackingService.getActiveInstance();
            if (instance != null) {
                instance.stopAlarmFromPlugin();
            } else {
                Intent intent = new Intent(getContext(), TripTrackingService.class);
                intent.setAction(TripTrackingService.ACTION_STOP_ALARM);
                getContext().startService(intent);
            }
            android.app.NotificationManager manager = (android.app.NotificationManager) getContext().getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.cancel(TripTrackingService.ALARM_NOTIFICATION_ID);
            }
            JSObject ret = new JSObject();
            ret.put("stopped", true);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not stop alarm: " + e.getMessage());
        }
    }

    @PluginMethod
    public void isTrackingActive(PluginCall call) {
        TripTrackingService.TripSnapshot s = TripTrackingService.getLatestSnapshot();
        JSObject ret = snapshotToJSObject(s);
        ret.put("active", TripTrackingService.isRunning());
        ret.put("distanceKm", s != null ? s.remainingDistanceKm : -1.0);
        call.resolve(ret);
    }

    @PluginMethod
    public void getLatestTripStatus(PluginCall call) {
        TripTrackingService.TripSnapshot s = TripTrackingService.getLatestSnapshot();
        JSObject ret = snapshotToJSObject(s);
        call.resolve(ret);
    }

    @PluginMethod
    public void startTrackingService(PluginCall call) {
        try {
            String title = call.getString("title", "Arrivo Trip Active");
            String text = call.getString("text", "Tracking your location to wake you up on time...");

            Double destLat = call.getDouble("destLat");
            Double destLng = call.getDouble("destLng");
            String destName = call.getString("destName", "Destination");
            Double alertDistance = call.getDouble("alertDistance", 3.0);
            Double startLat = call.getDouble("startLat");
            Double startLng = call.getDouble("startLng");
            String backendUrl = call.getString("backendUrl", "http://10.0.2.2:8000");
            String alarmTone = call.getString("alarmTone");
            String cachedRouteJson = call.getString("cachedRouteJson");
            if (alarmTone != null && !alarmTone.trim().isEmpty()) {
                AlarmPlayer.saveTonePreference(getContext(), alarmTone);
            }
            if (cachedRouteJson != null && !cachedRouteJson.trim().isEmpty()) {
                TripTrackingService.saveCachedRouteStatic(getContext(), cachedRouteJson.trim());
            }

            // If service is already active in foreground, update trip configuration directly
            if (TripTrackingService.isRunning()) {
                if (destLat != null && destLng != null) {
                    TripTrackingService.updateTripConfig(
                        destLat, destLng, destName,
                        alertDistance != null ? alertDistance : 3.0,
                        startLat, startLng, backendUrl,
                        cachedRouteJson
                    );
                }
                TripTrackingService.updateActiveNotification(getContext(), title, text);
                JSObject ret = new JSObject();
                ret.put("started", true);
                ret.put("alreadyRunning", true);
                call.resolve(ret);
                return;
            }

            Intent intent = new Intent(getContext(), TripTrackingService.class);
            intent.setAction(TripTrackingService.ACTION_START);
            intent.putExtra(TripTrackingService.EXTRA_TITLE, title);
            intent.putExtra(TripTrackingService.EXTRA_TEXT, text);
            if (destLat != null) intent.putExtra(TripTrackingService.EXTRA_DEST_LAT, destLat);
            if (destLng != null) intent.putExtra(TripTrackingService.EXTRA_DEST_LNG, destLng);
            if (destName != null) intent.putExtra(TripTrackingService.EXTRA_DEST_NAME, destName);
            if (alertDistance != null) intent.putExtra(TripTrackingService.EXTRA_ALERT_DISTANCE, alertDistance);
            if (startLat != null) intent.putExtra(TripTrackingService.EXTRA_START_LAT, startLat);
            if (startLng != null) intent.putExtra(TripTrackingService.EXTRA_START_LNG, startLng);
            if (backendUrl != null) intent.putExtra(TripTrackingService.EXTRA_BACKEND_URL, backendUrl);
            if (alarmTone != null && !alarmTone.trim().isEmpty()) intent.putExtra("EXTRA_ALARM_TONE", alarmTone.trim());
            if (cachedRouteJson != null && !cachedRouteJson.trim().isEmpty()) intent.putExtra("EXTRA_CACHED_ROUTE_JSON", cachedRouteJson.trim());

            if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
                try {
                    getContext().startForegroundService(intent);
                } catch (Exception fgsEx) {
                    getContext().startService(intent);
                }
            } else {
                getContext().startService(intent);
            }

            JSObject ret = new JSObject();
            ret.put("started", true);
            ret.put("alreadyRunning", false);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not start tracking service: " + e.getMessage());
        }
    }

    @PluginMethod
    public void stopTrackingService(PluginCall call) {
        try {
            if (TripTrackingService.isRunning()) {
                Intent intent = new Intent(getContext(), TripTrackingService.class);
                intent.setAction(TripTrackingService.ACTION_STOP);
                getContext().startService(intent);
            }

            JSObject ret = new JSObject();
            ret.put("stopped", true);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not stop tracking service: " + e.getMessage());
        }
    }

    @PluginMethod
    public void updateTrackingNotification(PluginCall call) {
        try {
            String title = call.getString("title", "Arrivo Trip Active");
            String text = call.getString("text", "Traveling to destination...");

            // Update notification in-place using NotificationManager directly.
            // NEVER call startForegroundService() for notification updates, as that violates
            // Android 12+ background start restrictions and triggers ForegroundServiceDidNotStartInTimeException.
            TripTrackingService.updateActiveNotification(getContext(), title, text);

            JSObject ret = new JSObject();
            ret.put("updated", true);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not update tracking notification: " + e.getMessage());
        }
    }

    @PluginMethod
    public void cacheTripRoute(PluginCall call) {
        try {
            String cachedRouteJson = call.getString("cachedRouteJson");
            if (cachedRouteJson != null && !cachedRouteJson.trim().isEmpty()) {
                TripTrackingService.saveCachedRouteStatic(getContext(), cachedRouteJson.trim());
                JSObject ret = new JSObject();
                ret.put("cached", true);
                call.resolve(ret);
            } else {
                call.reject("Missing cachedRouteJson parameter");
            }
        } catch (Exception e) {
            call.reject("Could not cache trip route: " + e.getMessage());
        }
    }

    @PluginMethod
    public void openGoogleMaps(PluginCall call) {
        try {
            String url = call.getString("url");
            if (url == null || url.trim().isEmpty()) {
                call.reject("URL cannot be empty");
                return;
            }

            Uri uri = Uri.parse(url);

            // Prefer opening the native Google Maps app if installed
            Intent mapIntent = new Intent(Intent.ACTION_VIEW, uri);
            mapIntent.setPackage("com.google.android.apps.maps");
            mapIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);

            Context context = getActivity() != null ? getActivity() : getContext();

            try {
                context.startActivity(mapIntent);
                JSObject ret = new JSObject();
                ret.put("opened", true);
                ret.put("target", "app");
                call.resolve(ret);
            } catch (ActivityNotFoundException e) {
                // Google Maps app is not installed on device; fallback to web browser
                Intent browserIntent = new Intent(Intent.ACTION_VIEW, uri);
                browserIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                context.startActivity(browserIntent);
                JSObject ret = new JSObject();
                ret.put("opened", true);
                ret.put("target", "browser");
                call.resolve(ret);
            }
        } catch (Exception ex) {
            call.reject("Could not open Google Maps: " + ex.getMessage());
        }
    }

    @PluginMethod
    public void getGraphStatus(PluginCall call) {
        try {
            GraphDownloadManager manager = GraphDownloadManager.getInstance(getContext());
            JSObject ret = new JSObject();
            ret.put("isReady", manager.isReady());
            ret.put("isDownloading", manager.isDownloading());
            ret.put("progress", manager.getProgressPercent());
            ret.put("version", manager.getCurrentVersion());
            ret.put("statusMessage", manager.getLastStatusMessage());
            JSArray installedArr = new JSArray();
            for (String pid : manager.getInstalledPackIds()) {
                installedArr.put(pid);
            }
            ret.put("installedPacks", installedArr);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not get graph status: " + e.getMessage());
        }
    }

    @PluginMethod
    public void downloadGraph(PluginCall call) {
        try {
            String backendUrl = call.getString("backendUrl", "http://10.0.2.2:8000");
            Double currentLat = call.getDouble("currentLat");
            Double currentLng = call.getDouble("currentLng");
            Double destLat = call.getDouble("destLat");
            Double destLng = call.getDouble("destLng");
            boolean forceReverify = Boolean.TRUE.equals(call.getBoolean("forceReverify", false));

            java.util.List<String> explicitPackIds = null;
            JSArray packIdsJson = call.getArray("packIds");
            if (packIdsJson != null && packIdsJson.length() > 0) {
                explicitPackIds = new java.util.ArrayList<>();
                for (int i = 0; i < packIdsJson.length(); i++) {
                    String pid = packIdsJson.optString(i, "");
                    if (!pid.isEmpty()) {
                        explicitPackIds.add(pid);
                    }
                }
            }

            GraphDownloadManager manager = GraphDownloadManager.getInstance(getContext());
            manager.startDownloadForTrip(
                    backendUrl,
                    currentLat,
                    currentLng,
                    destLat,
                    destLng,
                    explicitPackIds,
                    forceReverify,
                    new GraphDownloadManager.DownloadListener() {
                @Override
                public void onProgress(int progressPercent, long downloadedBytes, long totalBytes) {
                    JSObject event = new JSObject();
                    event.put("progress", progressPercent);
                    event.put("downloadedBytes", downloadedBytes);
                    event.put("totalBytes", totalBytes);
                    notifyListeners("onGraphDownloadProgress", event);
                }

                @Override
                public void onComplete(boolean success, String message) {
                    JSObject event = new JSObject();
                    event.put("success", success);
                    event.put("message", message);
                    event.put("isReady", manager.isReady());
                    JSArray installedArr = new JSArray();
                    for (String pid : manager.getInstalledPackIds()) {
                        installedArr.put(pid);
                    }
                    event.put("installedPacks", installedArr);
                    notifyListeners("onGraphDownloadComplete", event);
                }
            });

            JSObject ret = new JSObject();
            ret.put("started", true);
            ret.put("isReady", manager.isReady());
            ret.put("isDownloading", manager.isDownloading());
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Could not start graph download: " + e.getMessage());
        }
    }

    @PluginMethod
    public void calculateRouteOffline(PluginCall call) {
        try {
            Double sLat = call.getDouble("startLat");
            Double sLng = call.getDouble("startLng");
            Double dLat = call.getDouble("destLat");
            Double dLng = call.getDouble("destLng");

            if (sLat == null || sLng == null || dLat == null || dLng == null) {
                call.reject("Missing required coordinates (startLat, startLng, destLat, destLng)");
                return;
            }

            AStarRouter router = AStarRouter.getInstance(getContext());
            if (router == null || !router.isLoaded()) {
                call.reject("Offline A* Router is not ready. Graph not installed.");
                return;
            }

            Double bearingObj = call.getDouble("bearing");
            float bearingDeg = bearingObj != null ? bearingObj.floatValue() : Float.NaN;
            AStarRouter.RouteResult result = router.routeAStar(sLat, sLng, dLat, dLng, bearingDeg);

            JSObject ret = new JSObject();
            ret.put("success", result.success);
            ret.put("distance_km", Double.isFinite(result.distanceKm) ? result.distanceKm : org.json.JSONObject.NULL);
            ret.put("road_distance_km", (result.success && "road".equals(result.routeType) && Double.isFinite(result.distanceKm))
                    ? result.distanceKm : org.json.JSONObject.NULL);
            ret.put("duration_min", Double.isFinite(result.durationMin) ? result.durationMin : org.json.JSONObject.NULL);
            ret.put("duration_text", result.durationText);
            ret.put("route_type", result.routeType);
            ret.put("route_source", result.routeSource);
            ret.put("pack_id", result.packId);
            ret.put("error_reason", result.errorReason);
            ret.put("edge_count", result.edgeCount);
            ret.put("calculation_time_ms", Double.isFinite(result.calculationTimeMs) ? result.calculationTimeMs : 0.0);
            ret.put("message", result.message);

            if (Double.isFinite(result.matchedStartLat) && Double.isFinite(result.matchedStartLng)) {
                com.getcapacitor.JSArray ms = new com.getcapacitor.JSArray();
                ms.put(result.matchedStartLat);
                ms.put(result.matchedStartLng);
                ret.put("matched_start", ms);
            }
            if (Double.isFinite(result.matchedDestLat) && Double.isFinite(result.matchedDestLng)) {
                com.getcapacitor.JSArray md = new com.getcapacitor.JSArray();
                md.put(result.matchedDestLat);
                md.put(result.matchedDestLng);
                ret.put("matched_dest", md);
            }

            // Convert coordinates to JSONArray
            com.getcapacitor.JSArray coordsArr = new com.getcapacitor.JSArray();
            for (double[] pt : result.coordinates) {
                com.getcapacitor.JSArray ptArr = new com.getcapacitor.JSArray();
                ptArr.put(pt[0]);
                ptArr.put(pt[1]);
                coordsArr.put(ptArr);
            }
            ret.put("coordinates", coordsArr);

            com.getcapacitor.JSArray cumArr = new com.getcapacitor.JSArray();
            for (double c : result.cumulativeRemainingKm) {
                cumArr.put(c);
            }
            ret.put("cumulative_remaining_km", cumArr);

            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Offline route calculation error: " + e.getMessage());
        }
    }

    private boolean checkIsLocationEnabled() {
        try {
            LocationManager lm = (LocationManager) getContext().getSystemService(Context.LOCATION_SERVICE);
            if (lm == null) return false;
            if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.P) {
                return lm.isLocationEnabled();
            } else {
                return lm.isProviderEnabled(LocationManager.GPS_PROVIDER) ||
                       lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER);
            }
        } catch (Exception e) {
            return false;
        }
    }
}
