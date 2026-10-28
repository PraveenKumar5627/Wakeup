package com.Praveen.Arrivo;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;
import androidx.core.app.ActivityCompat;
import androidx.core.app.NotificationCompat;

public class TripTrackingService extends Service {
    private static final String TAG = "TripTrackingService";

    public static final String CHANNEL_ID = "arraivo_trip_channel";
    public static final int NOTIFICATION_ID = 2026;
    public static final String ACTION_START = "ACTION_START";
    public static final String ACTION_STOP = "ACTION_STOP";
    public static final String ACTION_UPDATE = "ACTION_UPDATE";
    public static final String EXTRA_TITLE = "EXTRA_TITLE";
    public static final String EXTRA_TEXT = "EXTRA_TEXT";

    private static final String DEFAULT_TITLE = "Arrivo Trip Active";
    private static final String DEFAULT_TEXT = "Tracking your location to wake you up on time...";

    private static volatile boolean isRunning = false;
    private static volatile TripTrackingService activeInstance = null;

    private PowerManager.WakeLock wakeLock = null;

    public static boolean isRunning() {
        return isRunning;
    }

    public static TripTrackingService getActiveInstance() {
        return activeInstance;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        activeInstance = this;
        Log.d(TAG, "onCreate: creating notification channel and entering foreground immediately");

        createNotificationChannel();

        // Promptly enter foreground mode in onCreate BEFORE performing any asynchronous or slow work.
        // This guarantees the Android OS foreground-service startup timer is immediately satisfied.
        enterForeground(DEFAULT_TITLE, DEFAULT_TEXT);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Log.d(TAG, "onStartCommand invoked with startId: " + startId);

        if (intent == null) {
            // Service was recreated by Android OS with null intent
            Log.d(TAG, "onStartCommand: null intent received");
            if (!isRunning) {
                enterForeground(DEFAULT_TITLE, DEFAULT_TEXT);
            }
            return START_NOT_STICKY;
        }

        String action = intent.getAction();
        Log.d(TAG, "onStartCommand action: " + action);

        if (ACTION_STOP.equals(action)) {
            stopForegroundService();
            return START_NOT_STICKY;
        }

        String title = intent.getStringExtra(EXTRA_TITLE);
        String text = intent.getStringExtra(EXTRA_TEXT);
        if (title == null || title.trim().isEmpty()) title = DEFAULT_TITLE;
        if (text == null || text.trim().isEmpty()) text = DEFAULT_TEXT;

        if (!isRunning) {
            enterForeground(title, text);
        } else {
            // Already in foreground: update the notification in place without re-running startForeground
            updateNotification(title, text);
        }

        acquireWakeLock();
        return START_NOT_STICKY;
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
            Log.e(TAG, "SecurityException starting foreground with location type; falling back: " + secEx.getMessage());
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
            Log.d(TAG, "updateNotification called but service is not running; promoting to foreground");
            enterForeground(title, text);
            return;
        }

        try {
            Notification notification = buildNotification(title, text);
            NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.notify(NOTIFICATION_ID, notification);
                Log.d(TAG, "updateNotification: notification updated successfully");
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
        Log.d(TAG, "stopForegroundService: stopping foreground mode and service");
        isRunning = false;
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

        stopSelf();
        activeInstance = null;
    }

    @Override
    public void onDestroy() {
        Log.d(TAG, "onDestroy invoked");
        isRunning = false;
        activeInstance = null;
        releaseWakeLock();
        try {
            AlarmPlayer.getInstance(this).stopAlarm();
        } catch (Exception ignored) {}
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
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

                NotificationManager manager = getSystemService(NotificationManager.class);
                if (manager != null) {
                    manager.createNotificationChannel(channel);
                }
            } catch (Exception e) {
                Log.e(TAG, "Failed to create notification channel: " + e.getMessage(), e);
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
