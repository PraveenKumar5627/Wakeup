package com.Praveen.Arrivo;

import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.IntentSender;
import android.location.LocationManager;
import android.net.Uri;
import android.provider.Settings;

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

    @PluginMethod
    public void isTrackingActive(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("active", TripTrackingService.isRunning());
        call.resolve(ret);
    }

    @PluginMethod
    public void startTrackingService(PluginCall call) {
        try {
            String title = call.getString("title", "Arrivo Trip Active");
            String text = call.getString("text", "Tracking your location to wake you up on time...");

            // If service is already active in foreground, just update notification directly
            if (TripTrackingService.isRunning()) {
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

            if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
                getContext().startForegroundService(intent);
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
