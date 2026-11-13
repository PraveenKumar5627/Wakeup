package com.Praveen.Arrivo;

import android.Manifest;
import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.os.Build;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.util.Log;
import androidx.core.app.ActivityCompat;
import androidx.core.app.NotificationCompat;


import com.google.android.gms.location.FusedLocationProviderClient;
import com.google.android.gms.location.LocationCallback;
import com.google.android.gms.location.LocationRequest;
import com.google.android.gms.location.LocationResult;
import com.google.android.gms.location.LocationServices;
import com.google.android.gms.location.Priority;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * TripTrackingService
 *
 * Native Android Foreground Service for continuous, high-accuracy GPS tracking,
 * step-by-step consecutive Haversine travelled distance accumulation, throttled
 * road distance recalculation, and destination alarm triggering.
 *
 * Operates autonomously when:
 * - Application is in the foreground.
 * - Application is running in the background.
 * - Mobile screen is turned OFF (deep sleep / keyguard).
 * - Mobile is on the lock screen.
 * - User switches to another application.
 */
public class TripTrackingService extends Service {
    private static final String TAG = "TripTrackingService";

    public static final String CHANNEL_ID = "arraivo_trip_channel";
    public static final String ALARM_CHANNEL_ID = "arraivo_alarm_channel";
    public static final int NOTIFICATION_ID = 2026;
    public static final int ALARM_NOTIFICATION_ID = 2027;

    public static final String ACTION_START = "ACTION_START";
    public static final String ACTION_STOP = "ACTION_STOP";
    public static final String ACTION_UPDATE = "ACTION_UPDATE";
    public static final String ACTION_STOP_ALARM = "com.Praveen.Arrivo.ACTION_STOP_ALARM";
    public static final String ACTION_SNOOZE_ALARM = "com.Praveen.Arrivo.ACTION_SNOOZE_ALARM";
    public static final String ACTION_EXPIRE_SNOOZE = "com.Praveen.Arrivo.ACTION_EXPIRE_SNOOZE";
    public static final String ACTION_RESTART_AFTER_TASK_REMOVED = "com.Praveen.Arrivo.ACTION_RESTART_AFTER_TASK_REMOVED";
    public static final String EXTRA_SNOOZE_MINUTES = "EXTRA_SNOOZE_MINUTES";
    public static final int SNOOZE_ALARM_REQUEST_CODE = 2028;

    public static final String EXTRA_TITLE = "EXTRA_TITLE";
    public static final String EXTRA_TEXT = "EXTRA_TEXT";
    public static final String EXTRA_DEST_LAT = "EXTRA_DEST_LAT";
    public static final String EXTRA_DEST_LNG = "EXTRA_DEST_LNG";
    public static final String EXTRA_DEST_NAME = "EXTRA_DEST_NAME";
    public static final String EXTRA_ALERT_DISTANCE = "EXTRA_ALERT_DISTANCE";
    public static final String EXTRA_START_LAT = "EXTRA_START_LAT";
    public static final String EXTRA_START_LNG = "EXTRA_START_LNG";
    public static final String EXTRA_BACKEND_URL = "EXTRA_BACKEND_URL";

    private static final String DEFAULT_TITLE = "Arrivo Trip Active";
    private static final String DEFAULT_TEXT = "Tracking your location to wake you up on time...";

    private static volatile boolean isRunning = false;
    private static volatile TripTrackingService activeInstance = null;

    // Listener for real-time synchronization with Capacitor plugin & React UI
    public interface TripStatusListener {
        void onTripStatusUpdate(TripSnapshot snapshot);
    }
    private static volatile TripStatusListener statusListener = null;

    public static void setStatusListener(TripStatusListener listener) {
        statusListener = listener;
    }

    /**
     * Complete thread-safe immutable snapshot of the active trip tracking state.
     */
    public static class TripSnapshot {
        public final boolean isRunning;
        public final double latitude;
        public final double longitude;
        public final float accuracy;
        public final float speed;
        public final long timestamp;
        public final String timestampIso;
        public final double travelledDistanceKm;
        public final double remainingDistanceKm;
        public final double initialDistanceKm;
        public final double alertDistanceKm;
        public final double durationMin;
        public final String durationText;
        public final String etaText;
        public final String routeType;
        public final boolean alarmFired;
        public final boolean isWithinThreshold;
        public final boolean lastUpdateFormattedGps;
        public final String lastUpdateFormatted;
        public final boolean gpsActive;
        public final double destLat;
        public final double destLng;
        public final String destName;
        public final boolean isSnoozed;
        public final long snoozeUntil;
        public final boolean isAlarmPlaying;

        public TripSnapshot(
            boolean isRunning, double latitude, double longitude, float accuracy,
            float speed, long timestamp, String timestampIso, double travelledDistanceKm,
            double remainingDistanceKm, double initialDistanceKm, double alertDistanceKm,
            double durationMin, String durationText, String etaText, String routeType,
            boolean alarmFired, boolean isWithinThreshold, String lastUpdateFormatted,
            boolean gpsActive, double destLat, double destLng, String destName,
            boolean isSnoozed, long snoozeUntil, boolean isAlarmPlaying
        ) {
            this.isRunning = isRunning;
            this.latitude = latitude;
            this.longitude = longitude;
            this.accuracy = accuracy;
            this.speed = speed;
            this.timestamp = timestamp;
            this.timestampIso = timestampIso;
            this.travelledDistanceKm = travelledDistanceKm;
            this.remainingDistanceKm = remainingDistanceKm;
            this.initialDistanceKm = initialDistanceKm;
            this.alertDistanceKm = alertDistanceKm;
            this.durationMin = durationMin;
            this.durationText = durationText;
            this.etaText = etaText;
            this.routeType = routeType;
            this.alarmFired = alarmFired;
            this.isWithinThreshold = isWithinThreshold;
            this.lastUpdateFormattedGps = gpsActive;
            this.lastUpdateFormatted = lastUpdateFormatted;
            this.gpsActive = gpsActive;
            this.destLat = destLat;
            this.destLng = destLng;
            this.destName = destName != null ? destName : "Destination";
            this.isSnoozed = isSnoozed;
            this.snoozeUntil = snoozeUntil;
            this.isAlarmPlaying = isAlarmPlaying;
        }

        public TripSnapshot(
            boolean isRunning, double latitude, double longitude, float accuracy,
            float speed, long timestamp, String timestampIso, double travelledDistanceKm,
            double remainingDistanceKm, double initialDistanceKm, double alertDistanceKm,
            double durationMin, String durationText, String etaText, String routeType,
            boolean alarmFired, boolean isWithinThreshold, String lastUpdateFormatted,
            boolean gpsActive, double destLat, double destLng, String destName,
            boolean isSnoozed, long snoozeUntil
        ) {
            this(isRunning, latitude, longitude, accuracy, speed, timestamp, timestampIso,
                 travelledDistanceKm, remainingDistanceKm, initialDistanceKm, alertDistanceKm,
                 durationMin, durationText, etaText, routeType, alarmFired, isWithinThreshold,
                 lastUpdateFormatted, gpsActive, destLat, destLng, destName, isSnoozed, snoozeUntil, false);
        }

        public TripSnapshot(
            boolean isRunning, double latitude, double longitude, float accuracy,
            float speed, long timestamp, String timestampIso, double travelledDistanceKm,
            double remainingDistanceKm, double initialDistanceKm, double alertDistanceKm,
            double durationMin, String durationText, String etaText, String routeType,
            boolean alarmFired, boolean isWithinThreshold, String lastUpdateFormatted,
            boolean gpsActive, double destLat, double destLng, String destName
        ) {
            this(isRunning, latitude, longitude, accuracy, speed, timestamp, timestampIso,
                 travelledDistanceKm, remainingDistanceKm, initialDistanceKm, alertDistanceKm,
                 durationMin, durationText, etaText, routeType, alarmFired, isWithinThreshold,
                 lastUpdateFormatted, gpsActive, destLat, destLng, destName, false, 0L, false);
        }

        public TripSnapshot(
            boolean isRunning, double latitude, double longitude, float accuracy,
            float speed, long timestamp, String timestampIso, double travelledDistanceKm,
            double remainingDistanceKm, double initialDistanceKm, double alertDistanceKm,
            double durationMin, String durationText, String etaText, String routeType,
            boolean alarmFired, boolean isWithinThreshold, String lastUpdateFormatted,
            boolean gpsActive
        ) {
            this(isRunning, latitude, longitude, accuracy, speed, timestamp, timestampIso,
                 travelledDistanceKm, remainingDistanceKm, initialDistanceKm, alertDistanceKm,
                 durationMin, durationText, etaText, routeType, alarmFired, isWithinThreshold,
                 lastUpdateFormatted, gpsActive, 0.0, 0.0, "Destination", false, 0L, false);
        }
    }

    private static volatile TripSnapshot latestSnapshot = new TripSnapshot(
        false, 0.0, 0.0, 0.0f, 0.0f, 0L, "", 0.0, 0.0, 0.0, 3.0, 0.0, "", "", "road", false, false, "Not started", false, 0.0, 0.0, "Destination", false, 0L, false
    );

    public static TripSnapshot getLatestSnapshot() {
        return latestSnapshot;
    }

    public static boolean isRunning() {
        return isRunning;
    }

    public static TripTrackingService getActiveInstance() {
        return activeInstance;
    }

    public static double getLastCalculatedDistanceKm() {
        TripSnapshot s = latestSnapshot;
        return s != null ? s.remainingDistanceKm : -1.0;
    }

    public static boolean hasAlarmFired() {
        TripSnapshot s = latestSnapshot;
        return s != null && s.alarmFired;
    }

    // Android Hardware & Services
    private PowerManager.WakeLock wakeLock = null;
    private FusedLocationProviderClient fusedLocationClient = null;
    private LocationCallback locationCallback = null;
    private ExecutorService backgroundExecutor = null;

    // Trip Configuration
    private volatile double destLat = 0.0;
    private volatile double destLng = 0.0;
    private volatile String destName = "Destination";
    private volatile double alertDistanceKm = 3.0;
    private volatile Double startLat = null;
    private volatile Double startLng = null;
    private volatile String backendUrl = "http://10.0.2.2:8000";

    // Accumulated Travelled Distance State (Consecutive movement summation)
    private volatile double accumulatedTravelledKm = 0.0;
    private volatile Double prevValidLat = null;
    private volatile Double prevValidLng = null;
    private volatile long prevValidLocationTime = 0L;

    // Road Distance & ETA State
    private volatile double currentRemainingRoadKm = -1.0;
    private volatile double initialTotalRoadKm = 0.0;
    private volatile double currentDurationMin = 0.0;
    private volatile String currentDurationText = "";
    private volatile String currentRouteType = "pending";

    // Network Routing Throttling State
    private volatile long lastNetworkQueryTime = 0L;
    private volatile double lastNetworkQueryTravelledKm = 0.0;
    private volatile double lastNetworkQueryRoadKm = -1.0;
    private volatile double lastNetworkQueryLat = 0.0;
    private volatile double lastNetworkQueryLng = 0.0;
    private volatile boolean isQueryingBackend = false;
    private final java.util.concurrent.atomic.AtomicLong routeQuerySeq = new java.util.concurrent.atomic.AtomicLong(0);

    // Alarm & Lifecycle State
    private volatile boolean hasAlarmTriggered = false;
    private volatile boolean isAlarmSilenced = false;
    private volatile boolean isSnoozed = false;
    private volatile long snoozeExpirationTimestamp = 0L;
    private volatile long snoozeStartTimestamp = 0L;
    private volatile long lastFixTimestamp = 0L;
    private volatile double curLatitude = 0.0;
    private volatile double curLongitude = 0.0;
    private volatile float curAccuracy = 0.0f;
    private volatile float curSpeed = 0.0f;

    private final BroadcastReceiver snoozeBroadcastReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if ("com.Praveen.Arrivo.EXPIRE_SNOOZE".equals(intent.getAction())) {
                Log.i(TAG, "snoozeBroadcastReceiver: com.Praveen.Arrivo.EXPIRE_SNOOZE broadcast received!");
                expireSnoozeAndReevaluate();
            }
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        activeInstance = this;
        Log.i(TAG, "onCreate: Initializing native TripTrackingService");

        backgroundExecutor = Executors.newSingleThreadExecutor();
        fusedLocationClient = LocationServices.getFusedLocationProviderClient(this);

        createNotificationChannels();
        enterForeground(DEFAULT_TITLE, DEFAULT_TEXT);

        try {
            IntentFilter filter = new IntentFilter("com.Praveen.Arrivo.EXPIRE_SNOOZE");
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                registerReceiver(snoozeBroadcastReceiver, filter, Context.RECEIVER_EXPORTED);
            } else {
                registerReceiver(snoozeBroadcastReceiver, filter);
            }
        } catch (Exception ignored) {}
    }

    // SharedPreferences Persistence Keys
    private static final String PREFS_NAME = "arraivo_trip_tracking_prefs";
    private static final String KEY_IS_ACTIVE = "key_is_active";
    private static final String KEY_DEST_LAT = "key_dest_lat";
    private static final String KEY_DEST_LNG = "key_dest_lng";
    private static final String KEY_DEST_NAME = "key_dest_name";
    private static final String KEY_ALERT_DIST = "key_alert_dist";
    private static final String KEY_START_LAT = "key_start_lat";
    private static final String KEY_START_LNG = "key_start_lng";
    private static final String KEY_BACKEND_URL = "key_backend_url";
    private static final String KEY_ACCUMULATED_TRAVELLED_KM = "key_accumulated_travelled_km";
    private static final String KEY_REMAINING_ROAD_KM = "key_remaining_road_km";
    private static final String KEY_INITIAL_ROAD_KM = "key_initial_road_km";
    private static final String KEY_DURATION_MIN = "key_duration_min";
    private static final String KEY_DURATION_TEXT = "key_duration_text";
    private static final String KEY_ALARM_FIRED = "key_alarm_fired";
    private static final String KEY_ALARM_SILENCED = "key_alarm_silenced";
    private static final String KEY_IS_SNOOZED = "key_is_snoozed";
    private static final String KEY_SNOOZE_EXPIRATION = "key_snooze_expiration";
    private static final String KEY_SNOOZE_START = "key_snooze_start";

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Log.d(TAG, "onStartCommand invoked with startId: " + startId + ", intent: " + intent);

        // 1. Notification action to stop alarm sound without reopening app
        if (intent != null && ACTION_STOP_ALARM.equals(intent.getAction())) {
            Log.i(TAG, "onStartCommand: ACTION_STOP_ALARM received from notification");
            stopAlarmInternal();
            return START_STICKY;
        }

        // 2. Notification or Plugin action to snooze alarm for 5 minutes
        if (intent != null && ACTION_SNOOZE_ALARM.equals(intent.getAction())) {
            int minutes = intent.getIntExtra(EXTRA_SNOOZE_MINUTES, 5);
            int seconds = intent.getIntExtra("EXTRA_SNOOZE_SECONDS", 0);
            Log.i(TAG, "onStartCommand: ACTION_SNOOZE_ALARM received with minutes=" + minutes + ", seconds=" + seconds);
            snoozeAlarm(minutes, seconds);
            return START_STICKY;
        }

        // 3. Exact AlarmManager trigger when 5-minute snooze has elapsed
        if (intent != null && ACTION_EXPIRE_SNOOZE.equals(intent.getAction())) {
            Log.i(TAG, "onStartCommand: ACTION_EXPIRE_SNOOZE received from AlarmManager!");
            expireSnoozeAndReevaluate();
            return START_STICKY;
        }

        // 4. Explicit stop request from user
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopForegroundService();
            return START_NOT_STICKY;
        }

        // 5. Service restoration after process recreation or swipe away watchdog trigger
        if (intent == null || ACTION_RESTART_AFTER_TASK_REMOVED.equals(intent.getAction())) {
            Log.i(TAG, "onStartCommand: Service restart triggered (intent=" + (intent != null ? intent.getAction() : "null") + ")");
            boolean restored = restoreTripStateFromPreferences();
            if (restored) {
                Log.i(TAG, "Restored active trip successfully. Resuming continuous GPS tracking.");
                enterForeground("Arraivo: " + (destName != null ? destName : "Trip Active"),
                    String.format(Locale.US, "%.1f km remaining • Running in background", Math.max(0.0, currentRemainingRoadKm)));
                acquireWakeLock();
                startNativeLocationUpdates();
                if (hasAlarmTriggered && !isSnoozed && !isAlarmSilenced) {
                    if (!AlarmPlayer.getInstance(getApplicationContext()).isPlaying()) {
                        String tone = AlarmPlayer.getSavedTone(getApplicationContext());
                        AlarmPlayer.getInstance(getApplicationContext()).startAlarm(tone, false);
                    }
                    double notifDistKm = currentRemainingRoadKm > 0 ? currentRemainingRoadKm : alertDistanceKm;
                    postAlarmNotification(destName, notifDistKm, alertDistanceKm);
                } else if (isSnoozed) {
                    Log.i(TAG, "Trip restored during active snooze window. Alarm suppressed until " + snoozeExpirationTimestamp);
                }
                return START_STICKY;
            } else {
                Log.i(TAG, "No active trip found in preferences. Stopping service.");
                stopForegroundService();
                return START_NOT_STICKY;
            }
        }

        // 6. Standard ACTION_START or trip parameter configuration
        String title = intent.getStringExtra(EXTRA_TITLE);
        String text = intent.getStringExtra(EXTRA_TEXT);
        if (title == null || title.trim().isEmpty()) title = DEFAULT_TITLE;
        if (text == null || text.trim().isEmpty()) text = DEFAULT_TEXT;

        if (intent.hasExtra(EXTRA_DEST_LAT) && intent.hasExtra(EXTRA_DEST_LNG)) {
            double newDestLat = intent.getDoubleExtra(EXTRA_DEST_LAT, 0.0);
            double newDestLng = intent.getDoubleExtra(EXTRA_DEST_LNG, 0.0);
            String name = intent.getStringExtra(EXTRA_DEST_NAME);
            double newAlertDist = intent.getDoubleExtra(EXTRA_ALERT_DISTANCE, 3.0);

            boolean isSameTrip = isRunning &&
                (Math.abs(destLat - newDestLat) < 0.0001) &&
                (Math.abs(destLng - newDestLng) < 0.0001) &&
                (Math.abs(alertDistanceKm - newAlertDist) < 0.05);

            destLat = newDestLat;
            destLng = newDestLng;
            if (name != null && !name.trim().isEmpty()) destName = name.trim();
            alertDistanceKm = newAlertDist;

            if (intent.hasExtra(EXTRA_START_LAT)) {
                startLat = intent.getDoubleExtra(EXTRA_START_LAT, 0.0);
            }
            if (intent.hasExtra(EXTRA_START_LNG)) {
                startLng = intent.getDoubleExtra(EXTRA_START_LNG, 0.0);
            }
            if (intent.hasExtra(EXTRA_BACKEND_URL)) {
                String url = intent.getStringExtra(EXTRA_BACKEND_URL);
                if (url != null && !url.trim().isEmpty()) backendUrl = url;
            }
            if (intent.hasExtra("EXTRA_ALARM_TONE")) {
                String tone = intent.getStringExtra("EXTRA_ALARM_TONE");
                AlarmPlayer.saveTonePreference(this, tone);
            }

            if (!isSameTrip) {
                resetTripMetrics();
                saveTripStateToPreferences();
                Log.i(TAG, String.format(Locale.US,
                    "Configured New Trip: Dest=%s (%.6f, %.6f), AlertThreshold=%.1f km, Backend=%s",
                    destName, destLat, destLng, alertDistanceKm, backendUrl));
            } else {
                Log.i(TAG, "Re-attached to SAME active trip. Preserving snooze, travelled distance, and alarm state.");
            }
        }

        if (!isRunning) {
            enterForeground(title, text);
        } else {
            updateNotification(title, text);
        }

        acquireWakeLock();
        startNativeLocationUpdates();
        saveTripStateToPreferences();

        return START_STICKY;
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        super.onTaskRemoved(rootIntent);
        Log.i(TAG, "onTaskRemoved: Arraivo application removed from Recent Apps (swipe-away). Terminating all background activity, alarm, and GPS tracking.");
        stopForegroundService();
    }

    private void scheduleWatchdogRestart() {
        // No-op: Background activity is completely stopped when app is removed from Recent Apps
    }

    private void cancelWatchdogRestart() {
        try {
            Intent restartIntent = new Intent(getApplicationContext(), TripTrackingService.class);
            restartIntent.setAction(ACTION_RESTART_AFTER_TASK_REMOVED);
            restartIntent.setPackage(getPackageName());
            PendingIntent pendingIntent = PendingIntent.getForegroundService(
                getApplicationContext(),
                101,
                restartIntent,
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                    : PendingIntent.FLAG_UPDATE_CURRENT
            );
            AlarmManager alarmManager = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (alarmManager != null && pendingIntent != null) {
                alarmManager.cancel(pendingIntent);
                pendingIntent.cancel();
                Log.d(TAG, "Watchdog restart cancelled");
            }
        } catch (Exception ignored) {}
    }

    public synchronized void snoozeAlarm(int minutes) {
        snoozeAlarm(minutes, 0);
    }

    public synchronized void snoozeAlarm(int minutes, int seconds) {
        long now = System.currentTimeMillis();
        long durationMs = (seconds > 0) ? (seconds * 1000L) : ((minutes > 0 ? minutes : 5) * 60 * 1000L);
        snoozeStartTimestamp = now;
        snoozeExpirationTimestamp = now + durationMs;
        isSnoozed = true;
        hasAlarmTriggered = false; // Reset so checkAndTriggerAlarm can re-trigger when snooze expires
        isAlarmSilenced = false;

        Log.i(TAG, String.format(Locale.US,
            "Alarm SNOOZED for %d min / %d sec. Expiration scheduled at: %d (in %d ms)",
            minutes, seconds, snoozeExpirationTimestamp, durationMs));

        // 1. Immediately silence alarm sound
        try {
            AlarmPlayer.getInstance(this).stopAlarm();
        } catch (Exception ignored) {}

        // 2. Dismiss high-priority alarm notification
        try {
            NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.cancel(ALARM_NOTIFICATION_ID);
            }
        } catch (Exception ignored) {}

        // 3. Update persistent notification
        String title = "Arraivo: " + (destName != null && !destName.isEmpty() ? destName : "Trip Active");
        String text = String.format(Locale.US, "Alarm snoozed for %d min • %.1f km remaining",
            minutes, Math.max(0.0, currentRemainingRoadKm));
        updateNotification(title, text);

        // 4. Schedule exact wake-up via Android AlarmManager
        scheduleSnoozeExpiration(snoozeExpirationTimestamp);

        // 5. Persist to SharedPreferences
        saveTripStateToPreferences();

        // 6. Push updated snapshot to React/Capacitor listeners
        updateSnapshotAndNotification();
    }

    public synchronized void expireSnoozeAndReevaluate() {
        Log.i(TAG, "expireSnoozeAndReevaluate: resetting snooze and re-evaluating trip proximity");
        isSnoozed = false;
        snoozeExpirationTimestamp = 0L;
        snoozeStartTimestamp = 0L;
        hasAlarmTriggered = false;
        isAlarmSilenced = false;
        saveTripStateToPreferences();
        checkAndTriggerAlarm();
        updateSnapshotAndNotification();
    }

    public synchronized void stopAlarmFromPlugin() {
        Log.i(TAG, "stopAlarmFromPlugin: User tapped Stop Alarm in UI");
        stopAlarmInternal();
    }

    public synchronized void stopAlarmInternal() {
        Log.i(TAG, "stopAlarmInternal: Stopping active destination alarm and updating persistent state");
        cancelSnoozeAlarm();
        isSnoozed = false;
        snoozeExpirationTimestamp = 0L;
        snoozeStartTimestamp = 0L;
        hasAlarmTriggered = false;
        isAlarmSilenced = true;
        saveTripStateToPreferences();

        try {
            AlarmPlayer.getInstance(this).stopAlarm();
        } catch (Exception ignored) {}

        try {
            NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.cancel(ALARM_NOTIFICATION_ID);
            }
        } catch (Exception ignored) {}

        updateNotification("Arraivo: " + (destName != null ? destName : "Trip"), "Alarm stopped • Destination reached");
        updateSnapshotAndNotification();
    }

    private void scheduleSnoozeExpiration(long triggerAtMillis) {
        cancelSnoozeAlarm();
        try {
            AlarmManager alarmManager = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (alarmManager == null) return;

            Intent expireIntent = new Intent(this, TripTrackingService.class);
            expireIntent.setAction(ACTION_EXPIRE_SNOOZE);
            PendingIntent pendingIntent = PendingIntent.getService(
                this,
                SNOOZE_ALARM_REQUEST_CODE,
                expireIntent,
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                    : PendingIntent.FLAG_UPDATE_CURRENT
            );

            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                alarmManager.setExactAndAllowWhileIdle(
                    AlarmManager.RTC_WAKEUP,
                    triggerAtMillis,
                    pendingIntent
                );
            } else {
                alarmManager.setExact(
                    AlarmManager.RTC_WAKEUP,
                    triggerAtMillis,
                    pendingIntent
                );
            }
            Log.i(TAG, "Exact AlarmManager scheduled for snooze expiration at " + triggerAtMillis);
        } catch (Exception e) {
            Log.w(TAG, "Failed to schedule AlarmManager for snooze: " + e.getMessage());
        }
    }

    private void cancelSnoozeAlarm() {
        try {
            AlarmManager alarmManager = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (alarmManager == null) return;

            Intent expireIntent = new Intent(this, TripTrackingService.class);
            expireIntent.setAction(ACTION_EXPIRE_SNOOZE);
            PendingIntent pendingIntent = PendingIntent.getService(
                this,
                SNOOZE_ALARM_REQUEST_CODE,
                expireIntent,
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_NO_CREATE
                    : PendingIntent.FLAG_NO_CREATE
            );
            if (pendingIntent != null) {
                alarmManager.cancel(pendingIntent);
                pendingIntent.cancel();
                Log.d(TAG, "Existing snooze AlarmManager cancelled");
            }
        } catch (Exception ignored) {}
    }

    public static void snoozeActiveAlarm(Context context, int minutes) {
        snoozeActiveAlarm(context, minutes, 0);
    }

    public static void snoozeActiveAlarm(Context context, int minutes, int seconds) {
        TripTrackingService instance = activeInstance;
        if (instance != null) {
            instance.snoozeAlarm(minutes, seconds);
        } else if (context != null) {
            Intent intent = new Intent(context, TripTrackingService.class);
            intent.setAction(ACTION_SNOOZE_ALARM);
            intent.putExtra(EXTRA_SNOOZE_MINUTES, minutes);
            intent.putExtra("EXTRA_SNOOZE_SECONDS", seconds);
            context.startService(intent);
        }
    }

    private void saveTripStateToPreferences() {
        try {
            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            SharedPreferences.Editor editor = prefs.edit();
            editor.putBoolean(KEY_IS_ACTIVE, isRunning);
            editor.putFloat(KEY_DEST_LAT, (float) destLat);
            editor.putFloat(KEY_DEST_LNG, (float) destLng);
            editor.putString(KEY_DEST_NAME, destName);
            editor.putFloat(KEY_ALERT_DIST, (float) alertDistanceKm);
            if (startLat != null) editor.putFloat(KEY_START_LAT, startLat.floatValue());
            if (startLng != null) editor.putFloat(KEY_START_LNG, startLng.floatValue());
            editor.putString(KEY_BACKEND_URL, backendUrl);
            editor.putFloat(KEY_ACCUMULATED_TRAVELLED_KM, (float) accumulatedTravelledKm);
            editor.putFloat(KEY_REMAINING_ROAD_KM, (float) currentRemainingRoadKm);
            editor.putFloat(KEY_INITIAL_ROAD_KM, (float) initialTotalRoadKm);
            editor.putFloat(KEY_DURATION_MIN, (float) currentDurationMin);
            editor.putString(KEY_DURATION_TEXT, currentDurationText != null ? currentDurationText : "");
            editor.putBoolean(KEY_ALARM_FIRED, hasAlarmTriggered);
            editor.putBoolean(KEY_ALARM_SILENCED, isAlarmSilenced);
            editor.putBoolean(KEY_IS_SNOOZED, isSnoozed);
            editor.putLong(KEY_SNOOZE_EXPIRATION, snoozeExpirationTimestamp);
            editor.putLong(KEY_SNOOZE_START, snoozeStartTimestamp);
            editor.apply();
        } catch (Exception e) {
            Log.w(TAG, "Failed to save trip state to SharedPreferences: " + e.getMessage());
        }
    }

    private boolean restoreTripStateFromPreferences() {
        try {
            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            boolean active = prefs.getBoolean(KEY_IS_ACTIVE, false);
            if (!active) {
                return false;
            }

            destLat = prefs.getFloat(KEY_DEST_LAT, 0.0f);
            destLng = prefs.getFloat(KEY_DEST_LNG, 0.0f);
            destName = prefs.getString(KEY_DEST_NAME, "Destination");
            alertDistanceKm = prefs.getFloat(KEY_ALERT_DIST, 3.0f);
            if (prefs.contains(KEY_START_LAT)) {
                startLat = (double) prefs.getFloat(KEY_START_LAT, 0.0f);
            }
            if (prefs.contains(KEY_START_LNG)) {
                startLng = (double) prefs.getFloat(KEY_START_LNG, 0.0f);
            }
            backendUrl = prefs.getString(KEY_BACKEND_URL, "http://10.0.2.2:8000");
            accumulatedTravelledKm = prefs.getFloat(KEY_ACCUMULATED_TRAVELLED_KM, 0.0f);
            currentRemainingRoadKm = prefs.getFloat(KEY_REMAINING_ROAD_KM, -1.0f);
            initialTotalRoadKm = prefs.getFloat(KEY_INITIAL_ROAD_KM, 0.0f);
            currentDurationMin = prefs.getFloat(KEY_DURATION_MIN, 0.0f);
            currentDurationText = prefs.getString(KEY_DURATION_TEXT, "");
            hasAlarmTriggered = prefs.getBoolean(KEY_ALARM_FIRED, false);
            isAlarmSilenced = prefs.getBoolean(KEY_ALARM_SILENCED, false);
            isSnoozed = prefs.getBoolean(KEY_IS_SNOOZED, false);
            snoozeExpirationTimestamp = prefs.getLong(KEY_SNOOZE_EXPIRATION, 0L);
            snoozeStartTimestamp = prefs.getLong(KEY_SNOOZE_START, 0L);

            long now = System.currentTimeMillis();
            if (isSnoozed) {
                if (now >= snoozeExpirationTimestamp) {
                    isSnoozed = false;
                    snoozeExpirationTimestamp = 0L;
                    snoozeStartTimestamp = 0L;
                    hasAlarmTriggered = false;
                } else {
                    scheduleSnoozeExpiration(snoozeExpirationTimestamp);
                }
            }

            Log.i(TAG, String.format(Locale.US,
                "Restored trip from SharedPreferences: Dest=%s (%.6f, %.6f), Alert=%.1f km, Travelled=%.2f km, AlarmFired=%b, IsSnoozed=%b",
                destName, destLat, destLng, alertDistanceKm, accumulatedTravelledKm, hasAlarmTriggered, isSnoozed));

            return (Math.abs(destLat) > 0.0001 || Math.abs(destLng) > 0.0001);
        } catch (Exception e) {
            Log.w(TAG, "Failed to restore trip state from SharedPreferences: " + e.getMessage());
            return false;
        }
    }

    private void clearTripStateFromPreferences() {
        try {
            cancelSnoozeAlarm();
            isSnoozed = false;
            snoozeExpirationTimestamp = 0L;
            snoozeStartTimestamp = 0L;
            hasAlarmTriggered = false;
            isAlarmSilenced = false;
            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            prefs.edit().clear().apply();
            Log.d(TAG, "Trip state cleared from SharedPreferences");
        } catch (Exception e) {
            Log.w(TAG, "Failed to clear trip state: " + e.getMessage());
        }
    }

    private void resetTripMetrics() {
        cancelSnoozeAlarm();
        isSnoozed = false;
        snoozeExpirationTimestamp = 0L;
        snoozeStartTimestamp = 0L;
        accumulatedTravelledKm = 0.0;
        prevValidLat = null;
        prevValidLng = null;
        prevValidLocationTime = 0L;
        currentRemainingRoadKm = -1.0;
        currentRouteType = "pending";
        initialTotalRoadKm = 0.0;
        lastNetworkQueryTime = 0L;
        lastNetworkQueryTravelledKm = 0.0;
        lastNetworkQueryRoadKm = -1.0;
        lastNetworkQueryLat = 0.0;
        lastNetworkQueryLng = 0.0;
        hasAlarmTriggered = false;
        isAlarmSilenced = false;
    }

    public static void updateTripConfig(
        double dLat, double dLng, String dName, double alertDist,
        Double sLat, Double sLng, String bUrl
    ) {
        TripTrackingService instance = activeInstance;
        if (instance != null) {
            boolean isSameTrip = (Math.abs(instance.destLat - dLat) < 0.0001) &&
                (Math.abs(instance.destLng - dLng) < 0.0001) &&
                (Math.abs(instance.alertDistanceKm - alertDist) < 0.05);

            instance.destLat = dLat;
            instance.destLng = dLng;
            if (dName != null && !dName.trim().isEmpty()) instance.destName = dName;
            instance.alertDistanceKm = alertDist;
            if (sLat != null) instance.startLat = sLat;
            if (sLng != null) instance.startLng = sLng;
            if (bUrl != null && !bUrl.trim().isEmpty()) instance.backendUrl = bUrl;

            if (!isSameTrip) {
                instance.resetTripMetrics();
                Log.i(TAG, String.format(Locale.US,
                    "Trip config updated: Dest=%s (%.6f, %.6f), Alert=%.1fkm",
                    instance.destName, dLat, dLng, alertDist));
            } else {
                Log.i(TAG, "Trip config re-attached to SAME destination. Preserving active snooze & trip metrics.");
            }
            instance.startNativeLocationUpdates();
        }
    }

    private void startNativeLocationUpdates() {
        if (fusedLocationClient == null) {
            fusedLocationClient = LocationServices.getFusedLocationProviderClient(this);
        }

        boolean hasFineLoc = ActivityCompat.checkSelfPermission(
            this, Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED;
        boolean hasCoarseLoc = ActivityCompat.checkSelfPermission(
            this, Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED;

        if (!hasFineLoc && !hasCoarseLoc) {
            Log.w(TAG, "Cannot start native location updates: GPS permissions not granted");
            return;
        }

        // Target: 5,000ms interval, 3,000ms min interval, high accuracy priority
        LocationRequest locationRequest = new LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 5000)
            .setMinUpdateIntervalMillis(3000)
            .setMinUpdateDistanceMeters(0)
            .setWaitForAccurateLocation(false)
            .setMaxUpdateDelayMillis(6000)
            .build();

        if (locationCallback == null) {
            locationCallback = new LocationCallback() {
                @Override
                public void onLocationResult(LocationResult locationResult) {
                    if (locationResult == null) return;
                    Location location = locationResult.getLastLocation();
                    if (location == null) return;
                    handleNewLocation(location);
                }
            };
        }

        try {
            fusedLocationClient.removeLocationUpdates(locationCallback);
            fusedLocationClient.requestLocationUpdates(locationRequest, locationCallback, Looper.getMainLooper())
                .addOnSuccessListener(aVoid -> Log.i(TAG, "Native FusedLocation updates active: 5s target interval"))
                .addOnFailureListener(e -> Log.e(TAG, "Failed to start FusedLocation updates: " + e.getMessage()));
        } catch (SecurityException secEx) {
            Log.e(TAG, "SecurityException requesting location updates: " + secEx.getMessage());
        }
    }

    private void stopNativeLocationUpdates() {
        if (fusedLocationClient != null && locationCallback != null) {
            try {
                fusedLocationClient.removeLocationUpdates(locationCallback);
                Log.i(TAG, "Native FusedLocation updates stopped");
            } catch (Exception e) {
                Log.w(TAG, "Notice stopping location updates: " + e.getMessage());
            }
        }
        locationCallback = null;
        resetTripMetrics();
    }

    /**
     * Handles incoming GPS fixes every ~5 seconds.
     * Computes consecutive Haversine travelled distance, filters stationary jitter,
     * throttles network route queries, updates estimated road distance & ETA,
     * checks threshold alarm, and publishes state to Snapshot.
     */
    private void handleNewLocation(Location location) {
        long now = System.currentTimeMillis();

        // 1. Filter out stale fixes (older than 30 seconds)
        if (now - location.getTime() > 30000) {
            Log.d(TAG, "Ignored stale GPS fix: age=" + (now - location.getTime()) + "ms");
            return;
        }

        // 2. Filter out poor accuracy fixes (> 150 meters)
        if (location.hasAccuracy() && location.getAccuracy() > 150.0f) {
            Log.d(TAG, "Ignored low-accuracy GPS fix: accuracy=" + location.getAccuracy() + "m");
            return;
        }

        double curLat = location.getLatitude();
        double curLng = location.getLongitude();
        curLatitude = curLat;
        curLongitude = curLng;
        curAccuracy = location.getAccuracy();
        curSpeed = location.getSpeed();
        lastFixTimestamp = now;

        // Initialize starting position on first valid fix
        if (startLat == null || startLng == null) {
            startLat = curLat;
            startLng = curLng;
        }

        // 3. Step-by-Step Consecutive Haversine Travelled Distance Calculation
        if (prevValidLat != null && prevValidLng != null) {
            double stepDeltaKm = calculateHaversineKm(prevValidLat, prevValidLng, curLat, curLng);
            double stepDeltaMeters = stepDeltaKm * 1000.0;
            long timeDeltaMs = now - prevValidLocationTime;
            double timeDeltaSec = Math.max(0.1, timeDeltaMs / 1000.0);

            // Filter stationary GPS jitter: ignore displacement < 8 meters when user is stationary
            // Filter extreme GPS teleport jumps: speed > 140 m/s (~500 km/h) is unrealistic for surface transit
            boolean isJitter = stepDeltaMeters < 8.0;
            boolean isTeleportJump = (stepDeltaMeters / timeDeltaSec) > 140.0;

            if (!isJitter && !isTeleportJump) {
                accumulatedTravelledKm += stepDeltaKm;
                prevValidLat = curLat;
                prevValidLng = curLng;
                prevValidLocationTime = now;
            } else if (stepDeltaMeters >= 8.0) {
                prevValidLat = curLat;
                prevValidLng = curLng;
                prevValidLocationTime = now;
            }
        } else {
            prevValidLat = curLat;
            prevValidLng = curLng;
            prevValidLocationTime = now;
        }

        Log.i(TAG, String.format(Locale.US,
            "Native GPS Fix: (%.6f, %.6f) | Accuracy: %.1fm | Travelled: %.2f km",
            curLat, curLng, curAccuracy, accumulatedTravelledKm));

        // 4. Update initial baseline distance estimate if not yet set
        if (currentRemainingRoadKm < 0) {
            double straightKm = calculateHaversineKm(curLat, curLng, destLat, destLng);
            currentRemainingRoadKm = Math.round(straightKm * 100.0) / 100.0;
            currentRouteType = "pending";
            if (initialTotalRoadKm <= 0.0) initialTotalRoadKm = currentRemainingRoadKm;
        }

        // Publish live state snapshot to listeners immediately on every 5s fix
        updateSnapshotAndNotification();
        checkAndTriggerAlarm();

        // 5. Dispatch live road distance recalculation on every 5s GPS fix using latest coordinates
        long currentSeq = routeQuerySeq.incrementAndGet();
        if (backgroundExecutor != null && !backgroundExecutor.isShutdown()) {
            backgroundExecutor.execute(() -> queryBackendRouteAndEvaluate(curLat, curLng, currentSeq));
        }
    }

    /**
     * Dispatches an asynchronous HTTP POST to the backend /calculate-distance or direct OSRM fallback.
     * Guaranteed to use the user's latest GPS fix and discards any stale in-flight response.
     */
    private void queryBackendRouteAndEvaluate(double curLat, double curLng, long currentSeq) {
        if (Math.abs(destLat) < 0.0001 && Math.abs(destLng) < 0.0001) return;

        double distKm = -1.0;
        boolean alert = false;
        double durMin = 0.0;
        String durText = "";
        String routeType = "road";
        boolean routeFound = false;

        // Try candidate backend URLs. On Android emulator, 10.0.2.2 points to host PC.
        java.util.List<String> candidateUrls = new java.util.ArrayList<>();
        if (backendUrl != null && !backendUrl.trim().isEmpty() && !backendUrl.contains("localhost") && !backendUrl.contains("127.0.0.1")) {
            candidateUrls.add(backendUrl);
        }
        candidateUrls.add("http://10.0.2.2:8000");
        candidateUrls.add("http://localhost:8000");
        if (backendUrl != null && !candidateUrls.contains(backendUrl)) {
            candidateUrls.add(backendUrl);
        }

        for (String baseUrl : candidateUrls) {
            if (baseUrl == null || baseUrl.trim().isEmpty()) continue;
            String endpoint = baseUrl.replaceAll("/+$", "") + "/calculate-distance";
            try {
                JSONObject jsonRequest = new JSONObject();
                jsonRequest.put("current_latitude", curLat);
                jsonRequest.put("current_longitude", curLng);
                jsonRequest.put("destination_latitude", destLat);
                jsonRequest.put("destination_longitude", destLng);
                jsonRequest.put("alert_distance", alertDistanceKm);
                jsonRequest.put("accumulated_travelled_km", accumulatedTravelledKm);
                if (startLat != null) jsonRequest.put("start_latitude", startLat);
                if (startLng != null) jsonRequest.put("start_longitude", startLng);
                if (prevValidLat != null) jsonRequest.put("previous_latitude", prevValidLat);
                if (prevValidLng != null) jsonRequest.put("previous_longitude", prevValidLng);
                jsonRequest.put("accuracy", curAccuracy);

                byte[] postBytes = jsonRequest.toString().getBytes(StandardCharsets.UTF_8);

                URL url = new URL(endpoint);
                HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                conn.setRequestProperty("Accept", "application/json");
                conn.setConnectTimeout(2500);
                conn.setReadTimeout(2500);
                conn.setDoOutput(true);

                try (OutputStream os = conn.getOutputStream()) {
                    os.write(postBytes);
                    os.flush();
                }

                int code = conn.getResponseCode();
                if (code == 200) {
                    try (BufferedReader reader = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                        StringBuilder sb = new StringBuilder();
                        String line;
                        while ((line = reader.readLine()) != null) sb.append(line);
                        JSONObject jsonResponse = new JSONObject(sb.toString());

                        distKm = jsonResponse.getDouble("distance_km");
                        alert = jsonResponse.getBoolean("alert");
                        if (jsonResponse.has("duration_min") && !jsonResponse.isNull("duration_min")) {
                            durMin = jsonResponse.getDouble("duration_min");
                        }
                        if (jsonResponse.has("duration_text") && !jsonResponse.isNull("duration_text")) {
                            durText = jsonResponse.getString("duration_text");
                        }
                        if (jsonResponse.has("route_type") && !jsonResponse.isNull("route_type")) {
                            routeType = jsonResponse.getString("route_type");
                        }
                        routeFound = true;
                        Log.i(TAG, String.format(Locale.US,
                            "Backend Distance (Seq %d): %.2f km (%s) | Travelled: %.2f km | Duration: %s",
                            currentSeq, distKm, routeType, accumulatedTravelledKm, durText));
                        break;
                    }
                }
            } catch (Exception e) {
                Log.d(TAG, "Backend attempt to " + endpoint + " failed: " + e.getMessage());
            }
        }

        // Direct OSRM fallback if backend is unreachable
        if (!routeFound) {
            String[] osrmMirrors = new String[] {
                String.format(Locale.US, "https://router.project-osrm.org/route/v1/driving/%.6f,%.6f;%.6f,%.6f?overview=false",
                    curLng, curLat, destLng, destLat),
                String.format(Locale.US, "https://routing.openstreetmap.de/routed-car/route/v1/driving/%.6f,%.6f;%.6f,%.6f?overview=false",
                    curLng, curLat, destLng, destLat)
            };

            for (String osrmUrl : osrmMirrors) {
                try {
                    URL url = new URL(osrmUrl);
                    HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                    conn.setRequestMethod("GET");
                    conn.setRequestProperty("User-Agent", "TravelDestinationAlarm/2.0 (Android Client; GPS Navigation)");
                    conn.setRequestProperty("Accept", "application/json");
                    conn.setConnectTimeout(3000);
                    conn.setReadTimeout(3000);

                    int code = conn.getResponseCode();
                    if (code == 200) {
                        try (BufferedReader reader = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                            StringBuilder sb = new StringBuilder();
                            String line;
                            while ((line = reader.readLine()) != null) sb.append(line);
                            JSONObject data = new JSONObject(sb.toString());
                            if ("Ok".equals(data.optString("code")) && data.has("routes") && data.getJSONArray("routes").length() > 0) {
                                JSONObject primary = data.getJSONArray("routes").getJSONObject(0);
                                double meters = primary.getDouble("distance");
                                distKm = Math.round((meters / 1000.0) * 100.0) / 100.0;
                                double sec = primary.optDouble("duration", 0.0);
                                durMin = Math.round((sec / 60.0) * 10.0) / 10.0;
                                int totalMins = (int) Math.round(durMin);
                                durText = totalMins < 60 ? (totalMins + " min") : ((totalMins / 60) + " hr " + (totalMins % 60) + " min");
                                routeType = "road";
                                routeFound = true;
                                Log.i(TAG, String.format(Locale.US,
                                    "Direct OSRM Distance (Seq %d): %.2f km (road) | Duration: %s",
                                    currentSeq, distKm, durText));
                                break;
                            }
                        }
                    }
                } catch (Exception osrmEx) {
                    Log.d(TAG, "Direct OSRM fallback error: " + osrmEx.getMessage());
                }
            }
        }

        // Complete offline fallback: Straight-line Haversine distance
        if (!routeFound) {
            double straightKm = calculateHaversineKm(curLat, curLng, destLat, destLng);
            distKm = Math.round(straightKm * 100.0) / 100.0;
            durMin = Math.round(Math.max(1.0, (distKm / 45.0) * 60.0) * 10.0) / 10.0;
            int totalMins = (int) Math.round(durMin);
            durText = totalMins < 60 ? (totalMins + " min") : ((totalMins / 60) + " hr " + (totalMins % 60) + " min");
            routeType = "straight_line";
            Log.i(TAG, String.format(Locale.US, "Offline Direct Fallback: %.2f km (straight_line)", distKm));
        }

        // STALE RESPONSE PROTECTION: Discard response if a newer GPS fix was dispatched while this was computing
        if (currentSeq < routeQuerySeq.get()) {
            Log.d(TAG, String.format(Locale.US,
                "Discarded stale route query response (Seq %d < Latest %d)", currentSeq, routeQuerySeq.get()));
            return;
        }

        long now = System.currentTimeMillis();
        currentRemainingRoadKm = distKm;
        currentDurationMin = durMin;
        currentDurationText = durText;
        currentRouteType = routeType;
        lastNetworkQueryTime = now;
        lastNetworkQueryTravelledKm = accumulatedTravelledKm;
        lastNetworkQueryRoadKm = distKm;
        lastNetworkQueryLat = curLat;
        lastNetworkQueryLng = curLng;
        if (initialTotalRoadKm <= 0.0) {
            initialTotalRoadKm = distKm + accumulatedTravelledKm;
        }

        updateSnapshotAndNotification();
        checkAndTriggerAlarm();
    }

    private void checkAndTriggerAlarm() {
        long now = System.currentTimeMillis();

        // 1. Snooze Protection Check
        if (isSnoozed) {
            if (now < snoozeExpirationTimestamp) {
                // Snooze is currently ACTIVE - strictly suppress alarm trigger, audio, and notification
                return;
            } else {
                Log.i(TAG, "checkAndTriggerAlarm: Snooze duration has elapsed! Re-enabling proximity alarm check.");
                isSnoozed = false;
                snoozeExpirationTimestamp = 0L;
                snoozeStartTimestamp = 0L;
                hasAlarmTriggered = false;
                saveTripStateToPreferences();
            }
        }

        // Proximity calculation
        double straightLineKm = calculateHaversineKm(curLatitude, curLongitude, destLat, destLng);

        // Additional validation: require reasonable GPS accuracy to prevent false alarm triggers
        boolean isAccuracyAcceptable = (curAccuracy <= 0 || curAccuracy <= 100.0f);

        // Authoritative Road Distance Threshold Check:
        // STRICT REQUIREMENT: Only verified road route distance ("road".equals(currentRouteType))
        // can satisfy the alarm threshold.
        // Unverified straight-line fallback distance must NEVER trigger an alarm!
        boolean isRoadRouteVerified = "road".equals(currentRouteType) && currentRemainingRoadKm > 0;
        boolean isWithinThreshold = isRoadRouteVerified && (currentRemainingRoadKm <= alertDistanceKm);

        if (!isWithinThreshold) {
            // User is currently above/outside the alarm threshold.
            // Reset hasAlarmTriggered so that when user approaches destination, it triggers fresh.
            if (hasAlarmTriggered && !isSnoozed) {
                hasAlarmTriggered = false;
                isAlarmSilenced = false;
            }
            return;
        }

        if (isAccuracyAcceptable && !hasAlarmTriggered && !isAlarmSilenced) {
            hasAlarmTriggered = true;
            Log.i(TAG, String.format(Locale.US,
                "DESTINATION REACHED! Authoritative road distance %.2f km <= Threshold %.1f km (Straight: %.2f km). Triggering AlarmPlayer!",
                currentRemainingRoadKm, alertDistanceKm, straightLineKm));

            String tone = AlarmPlayer.getSavedTone(getApplicationContext());
            AlarmPlayer.getInstance(getApplicationContext()).startAlarm(tone, false);
            postAlarmNotification(destName, currentRemainingRoadKm, alertDistanceKm);
            updateSnapshotAndNotification();
        }
    }

    private void updateSnapshotAndNotification() {
        SimpleDateFormat isoFormat = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US);
        isoFormat.setTimeZone(TimeZone.getTimeZone("UTC"));
        String timestampIso = isoFormat.format(new Date(lastFixTimestamp > 0 ? lastFixTimestamp : System.currentTimeMillis()));

        SimpleDateFormat timeFormat = new SimpleDateFormat("h:mm:ss a", Locale.US);
        String lastUpdateFormatted = timeFormat.format(new Date(lastFixTimestamp > 0 ? lastFixTimestamp : System.currentTimeMillis()));

        // Calculate ETA string
        String etaText = "";
        if (currentDurationMin > 0) {
            long arrivalMillis = System.currentTimeMillis() + (long) (currentDurationMin * 60000L);
            SimpleDateFormat etaFormat = new SimpleDateFormat("h:mm a", Locale.US);
            etaText = etaFormat.format(new Date(arrivalMillis));
        }

        double finalInitialKm = Math.max(initialTotalRoadKm, currentRemainingRoadKm + accumulatedTravelledKm);
        boolean alarmActive = hasAlarmTriggered && !isSnoozed && !isAlarmSilenced;
        boolean alarmPlaying = AlarmPlayer.getInstance(this).isPlaying();

        TripSnapshot snapshot = new TripSnapshot(
            isRunning,
            curLatitude,
            curLongitude,
            curAccuracy,
            curSpeed,
            lastFixTimestamp,
            timestampIso,
            Math.round(accumulatedTravelledKm * 100.0) / 100.0,
            Math.round(currentRemainingRoadKm * 100.0) / 100.0,
            Math.round(finalInitialKm * 100.0) / 100.0,
            alertDistanceKm,
            currentDurationMin,
            currentDurationText,
            etaText,
            currentRouteType,
            alarmActive,
            ("road".equals(currentRouteType) && currentRemainingRoadKm > 0 && currentRemainingRoadKm <= alertDistanceKm),
            lastUpdateFormatted,
            true,
            destLat,
            destLng,
            destName,
            isSnoozed,
            snoozeExpirationTimestamp,
            alarmPlaying
        );

        latestSnapshot = snapshot;
        saveTripStateToPreferences();

        // Notify Capacitor plugin and React frontend
        TripStatusListener listener = statusListener;
        if (listener != null) {
            try {
                listener.onTripStatusUpdate(snapshot);
            } catch (Exception e) {
                Log.w(TAG, "statusListener dispatch warning: " + e.getMessage());
            }
        }

        // Update persistent Notification on lock screen / status bar
        String notifTitle = "Arraivo: " + (destName != null && !destName.isEmpty() ? destName : "Trip Active");
        String notifText = String.format(Locale.US, "%.1f km remaining • %.1f km travelled",
            Math.max(0.0, currentRemainingRoadKm), accumulatedTravelledKm);
        if (currentDurationText != null && !currentDurationText.isEmpty()) {
            notifText += " (" + currentDurationText + ")";
        }
        updateNotification(notifTitle, notifText);
    }

    private double calculateHaversineKm(double lat1, double lon1, double lat2, double lon2) {
        if (Math.abs(lat1 - lat2) < 0.00005 && Math.abs(lon1 - lon2) < 0.00005) {
            return 0.0;
        }
        final double R = 6371.0;
        double dLat = Math.toRadians(lat2 - lat1);
        double dLon = Math.toRadians(lon2 - lon1);
        double a = Math.sin(dLat / 2.0) * Math.sin(dLat / 2.0) +
                   Math.cos(Math.toRadians(lat1)) * Math.cos(Math.toRadians(lat2)) *
                   Math.sin(dLon / 2.0) * Math.sin(dLon / 2.0);
        double c = 2.0 * Math.atan2(Math.sqrt(Math.min(1.0, Math.max(0.0, a))),
                                    Math.sqrt(Math.max(0.0, 1.0 - a)));
        return Math.round(R * c * 100.0) / 100.0;
    }

    private void enterForeground(String title, String text) {
        Notification notification = buildNotification(title, text);

        boolean hasLocationPermission = ActivityCompat.checkSelfPermission(
            this, Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED || ActivityCompat.checkSelfPermission(
            this, Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED;

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && hasLocationPermission) {
                startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION);
            } else {
                startForeground(NOTIFICATION_ID, notification);
            }
            isRunning = true;
            Log.d(TAG, "enterForeground: successfully started foreground service");
        } catch (SecurityException secEx) {
            Log.e(TAG, "SecurityException starting foreground with location type: " + secEx.getMessage());
            try {
                startForeground(NOTIFICATION_ID, notification);
                isRunning = true;
            } catch (Exception e) {
                Log.e(TAG, "Fallback startForeground failed: " + e.getMessage(), e);
                stopSelf();
                return;
            }
        } catch (Exception ex) {
            Log.e(TAG, "Exception during startForeground: " + ex.getMessage(), ex);
            try {
                startForeground(NOTIFICATION_ID, notification);
                isRunning = true;
            } catch (Exception fatal) {
                Log.e(TAG, "Fatal failure entering foreground: " + fatal.getMessage(), fatal);
                stopSelf();
                return;
            }
        }

        acquireWakeLock();
    }

    public void updateNotification(String title, String text) {
        if (!isRunning) {
            enterForeground(title, text);
            return;
        }

        try {
            Notification notification = buildNotification(title, text);
            NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.notify(NOTIFICATION_ID, notification);
            }
        } catch (Exception e) {
            Log.w(TAG, "updateNotification failed: " + e.getMessage());
        }
    }

    public static void updateActiveNotification(Context context, String title, String text) {
        TripTrackingService instance = activeInstance;
        if (instance != null && isRunning) {
            instance.updateNotification(title, text);
        } else if (context != null) {
            try {
                Notification notification = buildNotificationStatic(context, title, text);
                NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
                if (manager != null) {
                    manager.notify(NOTIFICATION_ID, notification);
                }
            } catch (Exception e) {
                Log.w(TAG, "updateActiveNotification static update failed: " + e.getMessage());
            }
        }
    }

    private void postAlarmNotification(String destination, double currentDistKm, double thresholdKm) {
        try {
            NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager == null) return;

            Intent launchIntent = new Intent(this, MainActivity.class);
            launchIntent.setFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            PendingIntent pendingIntent = PendingIntent.getActivity(
                this,
                1,
                launchIntent,
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                    : PendingIntent.FLAG_UPDATE_CURRENT
            );

            Intent stopAlarmIntent = new Intent(this, TripTrackingService.class);
            stopAlarmIntent.setAction(ACTION_STOP_ALARM);
            PendingIntent stopAlarmPendingIntent = PendingIntent.getService(
                this,
                2,
                stopAlarmIntent,
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                    : PendingIntent.FLAG_UPDATE_CURRENT
            );

            Intent snoozeAlarmIntent = new Intent(this, TripTrackingService.class);
            snoozeAlarmIntent.setAction(ACTION_SNOOZE_ALARM);
            snoozeAlarmIntent.putExtra(EXTRA_SNOOZE_MINUTES, 5);
            PendingIntent snoozeAlarmPendingIntent = PendingIntent.getService(
                this,
                3,
                snoozeAlarmIntent,
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                    ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                    : PendingIntent.FLAG_UPDATE_CURRENT
            );

            String title = "DESTINATION REACHED: " + destination;
            String text = String.format(Locale.US, "Wake up! You are %.1f km from %s (Alarm threshold: %.1f km)",
                currentDistKm, destination, thresholdKm);

            NotificationCompat.Builder builder = new NotificationCompat.Builder(this, ALARM_CHANNEL_ID)
                .setContentTitle(title)
                .setContentText(text)
                .setSmallIcon(R.drawable.ic_stat_trip)
                .setContentIntent(pendingIntent)
                .setPriority(NotificationCompat.PRIORITY_MAX)
                .setCategory(NotificationCompat.CATEGORY_ALARM)
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .setAutoCancel(true)
                .setOngoing(false)
                .addAction(android.R.drawable.ic_popup_reminder, "Snooze (5 min)", snoozeAlarmPendingIntent)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Stop Alarm", stopAlarmPendingIntent);

            manager.notify(ALARM_NOTIFICATION_ID, builder.build());
            Log.i(TAG, "High-priority alarm notification posted to lock screen with interactive Snooze & Stop actions");
        } catch (Exception e) {
            Log.w(TAG, "Failed to post alarm notification: " + e.getMessage());
        }
    }

    private void acquireWakeLock() {
        if (wakeLock == null) {
            try {
                PowerManager powerManager = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (powerManager != null) {
                    wakeLock = powerManager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Arrivo::TripTrackingWakeLock");
                    wakeLock.setReferenceCounted(false);
                    wakeLock.acquire(4 * 60 * 60 * 1000L); // 4 hours maximum safety duration
                    Log.d(TAG, "acquireWakeLock: WakeLock acquired");
                }
            } catch (Exception e) {
                Log.w(TAG, "acquireWakeLock warning: " + e.getMessage());
            }
        }
    }

    private void releaseWakeLock() {
        if (wakeLock != null) {
            try {
                if (wakeLock.isHeld()) {
                    wakeLock.release();
                    Log.d(TAG, "releaseWakeLock: WakeLock released");
                }
            } catch (Exception ignored) {}
            wakeLock = null;
        }
    }

    private void stopForegroundService() {
        Log.i(TAG, "stopForegroundService: Completely stopping native trip tracking, alarm audio, notifications, and foreground mode");
        cancelWatchdogRestart();
        cancelSnoozeAlarm();
        clearTripStateFromPreferences();
        resetTripMetrics();
        isRunning = false;
        hasAlarmTriggered = false;
        isAlarmSilenced = true;
        isSnoozed = false;
        snoozeExpirationTimestamp = 0L;
        snoozeStartTimestamp = 0L;

        stopNativeLocationUpdates();
        releaseWakeLock();

        try {
            AlarmPlayer.getInstance(this).stopAlarm();
        } catch (Exception ignored) {}

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                stopForeground(STOP_FOREGROUND_REMOVE);
            } else {
                stopForeground(true);
            }
        } catch (Exception e) {
            Log.w(TAG, "stopForeground error: " + e.getMessage());
        }

        try {
            NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.cancel(NOTIFICATION_ID);
                manager.cancel(ALARM_NOTIFICATION_ID);
                manager.cancelAll();
            }
        } catch (Exception ignored) {}

        stopSelf();
        activeInstance = null;
    }

    @Override
    public void onDestroy() {
        Log.i(TAG, "onDestroy invoked: Completely tearing down TripTrackingService");
        isRunning = false;
        activeInstance = null;
        try {
            unregisterReceiver(snoozeBroadcastReceiver);
        } catch (Exception ignored) {}
        cancelWatchdogRestart();
        cancelSnoozeAlarm();
        stopNativeLocationUpdates();
        releaseWakeLock();
        if (backgroundExecutor != null && !backgroundExecutor.isShutdown()) {
            backgroundExecutor.shutdown();
        }
        try {
            AlarmPlayer.getInstance(this).stopAlarm();
        } catch (Exception ignored) {}
        try {
            NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.cancel(NOTIFICATION_ID);
                manager.cancel(ALARM_NOTIFICATION_ID);
                manager.cancelAll();
            }
        } catch (Exception ignored) {}
        latestSnapshot = new TripSnapshot(
            false, 0.0, 0.0, 0.0f, 0.0f, 0L, "",
            0.0, -1.0, 0.0, alertDistanceKm > 0 ? alertDistanceKm : 3.0,
            0.0, "", "", "road", false, false, "Trip ended", false,
            0.0, 0.0, "Destination", false, 0L, false
        );
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void createNotificationChannels() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationManager manager = getSystemService(NotificationManager.class);
            if (manager == null) return;

            try {
                NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    "Arrivo Travel Tracking",
                    NotificationManager.IMPORTANCE_LOW
                );
                channel.setDescription("Shows active trip navigation and wake-up alarm tracking status");
                channel.setShowBadge(false);
                channel.enableLights(false);
                channel.enableVibration(false);
                manager.createNotificationChannel(channel);
            } catch (Exception e) {
                Log.e(TAG, "Failed to create trip tracking notification channel: " + e.getMessage());
            }

            try {
                NotificationChannel alarmChannel = new NotificationChannel(
                    ALARM_CHANNEL_ID,
                    "Arrivo Destination Alarm",
                    NotificationManager.IMPORTANCE_HIGH
                );
                alarmChannel.setDescription("Alerts you when you reach your destination wake-up threshold");
                alarmChannel.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
                alarmChannel.setShowBadge(true);
                alarmChannel.enableLights(true);
                alarmChannel.enableVibration(true);
                manager.createNotificationChannel(alarmChannel);
            } catch (Exception e) {
                Log.e(TAG, "Failed to create alarm notification channel: " + e.getMessage());
            }
        }
    }

    private Notification buildNotification(String title, String text) {
        return buildNotificationInternal(this, title, text);
    }

    private static Notification buildNotificationStatic(Context context, String title, String text) {
        return buildNotificationInternal(context, title, text);
    }

    private static Notification buildNotificationInternal(Context context, String title, String text) {
        if (title == null || title.trim().isEmpty()) title = DEFAULT_TITLE;
        if (text == null || text.trim().isEmpty()) text = DEFAULT_TEXT;

        Intent launchIntent = new Intent(context, MainActivity.class);
        launchIntent.setFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pendingIntent = PendingIntent.getActivity(
            context,
            0,
            launchIntent,
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                ? PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
                : PendingIntent.FLAG_UPDATE_CURRENT
        );

        int iconRes = R.drawable.ic_stat_trip;

        NotificationCompat.Builder builder = new NotificationCompat.Builder(context, CHANNEL_ID)
            .setContentTitle(title)
            .setContentText(text)
            .setSmallIcon(iconRes)
            .setContentIntent(pendingIntent)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_SERVICE);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            builder.setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE);
        }

        return builder.build();
    }
}
