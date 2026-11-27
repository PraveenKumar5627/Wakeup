package com.Praveen.Arrivo;

import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.util.Log;
import androidx.core.app.NotificationCompat;

/**
 * Safe reboot and app-update trip recovery receiver.
 *
 * Reads the persisted trip state saved by TripTrackingService ("arraivo_trip_tracking_prefs")
 * after BOOT_COMPLETED or MY_PACKAGE_REPLACED.
 * Because Android 14+ prohibits silent background start of FOREGROUND_SERVICE_TYPE_LOCATION
 * from BOOT_COMPLETED, this posts a high-priority notification prompting one-tap resume
 * and starts location service only where permitted by platform security policy.
 */
public class TripBootReceiver extends BroadcastReceiver {

    private static final String TAG = "TripBootReceiver";
    public static final String PREFS_NAME = "arraivo_trip_tracking_prefs";
    public static final String KEY_IS_ACTIVE = "key_is_active";
    public static final String KEY_DEST_LAT = "key_dest_lat";
    public static final String KEY_DEST_LNG = "key_dest_lng";
    public static final String KEY_DEST_NAME = "key_dest_name";
    public static final String KEY_ALERT_DIST = "key_alert_dist";
    private static final String RECOVERY_CHANNEL_ID = "arraivo_trip_recovery_v1";
    private static final int RECOVERY_NOTIF_ID = 9204;

    @Override
    public void onReceive(Context context, Intent intent) {
        if (context == null || intent == null) {
            return;
        }
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }

        SharedPreferences prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
        boolean isActive = prefs.getBoolean(KEY_IS_ACTIVE, false);
        if (!isActive) {
            return;
        }

        String destName = prefs.getString(KEY_DEST_NAME, "Destination");
        double destLat = prefs.getFloat(KEY_DEST_LAT, 0.0f);
        double destLng = prefs.getFloat(KEY_DEST_LNG, 0.0f);
        double alertDistKm = prefs.getFloat(KEY_ALERT_DIST, 3.0f);

        if (!GpsMapMatcher.isValidCoordinate(destLat, destLng)) {
            prefs.edit().putBoolean(KEY_IS_ACTIVE, false).apply();
            return;
        }

        Log.i(TAG, "Recovering active Arraivo trip to " + destName + " after " + action);

        if (Build.VERSION.SDK_INT < 34 || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            try {
                Intent svcIntent = new Intent(context, TripTrackingService.class);
                svcIntent.setAction(TripTrackingService.ACTION_RESTART_AFTER_TASK_REMOVED);
                svcIntent.putExtra(TripTrackingService.EXTRA_DEST_LAT, destLat);
                svcIntent.putExtra(TripTrackingService.EXTRA_DEST_LNG, destLng);
                svcIntent.putExtra(TripTrackingService.EXTRA_DEST_NAME, destName);
                svcIntent.putExtra(TripTrackingService.EXTRA_ALERT_DISTANCE, alertDistKm);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(svcIntent);
                } else {
                    context.startService(svcIntent);
                }
                return;
            } catch (Exception e) {
                Log.w(TAG, "Platform restricted FGS start on " + action + ", posting resume notification: " + e.getMessage());
            }
        }

        postRecoveryNotification(context, destName);
    }

    private void postRecoveryNotification(Context context, String destName) {
        NotificationManager nm = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) {
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel ch = new NotificationChannel(
                    RECOVERY_CHANNEL_ID,
                    "Trip Recovery",
                    NotificationManager.IMPORTANCE_HIGH
            );
            ch.setDescription("Prompts to resume an active Arraivo destination alarm after reboot");
            nm.createNotificationChannel(ch);
        }

        Intent launchIntent = new Intent(context, MainActivity.class);
        launchIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(
                context,
                RECOVERY_NOTIF_ID,
                launchIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        NotificationCompat.Builder builder = new NotificationCompat.Builder(context, RECOVERY_CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_stat_trip)
                .setContentTitle("Resume Arraivo Trip")
                .setContentText("Tap to resume destination tracking to " + destName)
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .setCategory(NotificationCompat.CATEGORY_ALARM)
                .setAutoCancel(true)
                .setContentIntent(pi);

        try {
            nm.notify(RECOVERY_NOTIF_ID, builder.build());
        } catch (SecurityException se) {
            Log.w(TAG, "POST_NOTIFICATIONS denied during boot recovery: " + se.getMessage());
        }
    }
}
