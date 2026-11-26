package com.Praveen.Arrivo;

import android.content.Context;
import android.content.SharedPreferences;
import android.content.res.AssetFileDescriptor;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.util.Base64;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;

public class AlarmPlayer {
    private static final String TAG = "AlarmPlayer";
    private static final String CUSTOM_AUDIO_FILE = "custom_alarm_sound";
    public static final String PREF_NAME = "arraivo_alarm_prefs";
    public static final String KEY_SAVED_TONE = "saved_alarm_tone";

    private static volatile AlarmPlayer instance;
    private final Context appContext;
    private MediaPlayer mediaPlayer = null;
    private AudioFocusRequest audioFocusRequest = null;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private Runnable previewStopRunnable = null;
    private PowerManager.WakeLock wakeLock = null;
    private String currentlyPlayingTone = null;

    private AlarmPlayer(Context context) {
        this.appContext = context.getApplicationContext();
        try {
            PowerManager pm = (PowerManager) appContext.getSystemService(Context.POWER_SERVICE);
            if (pm != null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Arraivo:AlarmPlayerWakeLock");
                wakeLock.setReferenceCounted(false);
            }
        } catch (Exception e) {
            Log.w(TAG, "Failed to initialize AlarmPlayer WakeLock: " + e.getMessage());
        }
    }

    public static AlarmPlayer getInstance(Context context) {
        if (instance == null) {
            synchronized (AlarmPlayer.class) {
                if (instance == null) {
                    instance = new AlarmPlayer(context);
                }
            }
        }
        return instance;
    }

    public static void saveTonePreference(Context context, String tone) {
        if (context == null || tone == null || tone.trim().isEmpty()) return;
        try {
            SharedPreferences prefs = context.getApplicationContext().getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE);
            prefs.edit().putString(KEY_SAVED_TONE, tone.trim().toLowerCase()).apply();
            Log.d(TAG, "Saved tone preference: " + tone.trim().toLowerCase());
        } catch (Exception ignored) {}
    }

    public static String getSavedTone(Context context) {
        if (context == null) return "transit";
        try {
            SharedPreferences prefs = context.getApplicationContext().getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE);
            String saved = prefs.getString(KEY_SAVED_TONE, null);
            if (saved != null && !saved.trim().isEmpty()) {
                return saved.trim().toLowerCase();
            }
            // Check if custom audio file exists on disk
            File customFile = new File(context.getApplicationContext().getFilesDir(), CUSTOM_AUDIO_FILE);
            if (customFile.exists() && customFile.length() > 0) {
                return "custom";
            }
        } catch (Exception ignored) {}
        return "transit";
    }

    public synchronized boolean isPlaying() {
        try {
            return mediaPlayer != null && mediaPlayer.isPlaying();
        } catch (Exception e) {
            return false;
        }
    }

    public synchronized String getCurrentlyPlayingTone() {
        return isPlaying() ? currentlyPlayingTone : null;
    }

    public synchronized void startAlarm(String tone, boolean isPreview) {
        if (tone == null || tone.trim().isEmpty()) {
            tone = getSavedTone(appContext);
        }
        String normalizedTone = tone.trim().toLowerCase();

        // If alarm is already actively playing and this is not a preview, prevent audio stutter and duplicate playback
        if (!isPreview && isPlaying()) {
            Log.d(TAG, "startAlarm called but alarm audio is already actively playing. Retaining current playback.");
            return;
        }

        stopAlarm();

        if (!isPreview) {
            saveTonePreference(appContext, normalizedTone);
        }

        try {
            // Configure AudioAttributes strictly for Android Alarm audio stream
            AudioAttributes audioAttributes = new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ALARM)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build();

            requestAudioFocus(audioAttributes);

            // Acquire CPU wake lock so audio continues playing through lock screen & task removal
            if (wakeLock != null && !wakeLock.isHeld()) {
                try {
                    wakeLock.acquire(15 * 60 * 1000L); // 15-minute maximum timeout safeguard
                } catch (Exception e) {
                    Log.w(TAG, "Failed to acquire WakeLock: " + e.getMessage());
                }
            }

            mediaPlayer = new MediaPlayer();
            mediaPlayer.setAudioAttributes(audioAttributes);

            try {
                mediaPlayer.setWakeMode(appContext, PowerManager.PARTIAL_WAKE_LOCK);
            } catch (Exception e) {
                Log.w(TAG, "WakeMode set notice: " + e.getMessage());
            }

            boolean dataSourceSet = setToneDataSource(mediaPlayer, normalizedTone);
            if (!dataSourceSet && !"transit".equalsIgnoreCase(normalizedTone)) {
                // Fallback to transit tone if selected tone is unavailable
                dataSourceSet = setToneDataSource(mediaPlayer, "transit");
            }
            if (!dataSourceSet) {
                // Fallback to system default alarm uri if custom/raw tone couldn't load
                Uri defaultAlarmUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM);
                if (defaultAlarmUri == null) {
                    defaultAlarmUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION);
                }
                if (defaultAlarmUri != null) {
                    mediaPlayer.setDataSource(appContext, defaultAlarmUri);
                    dataSourceSet = true;
                }
            }

            if (!dataSourceSet) {
                Log.e(TAG, "Could not set any data source for alarm playback");
                if (wakeLock != null && wakeLock.isHeld()) {
                    wakeLock.release();
                }
                return;
            }

            mediaPlayer.setLooping(!isPreview);
            mediaPlayer.prepare();
            mediaPlayer.start();
            currentlyPlayingTone = normalizedTone;
            Log.d(TAG, "Alarm playback started on USAGE_ALARM stream. Tone: " + normalizedTone + ", isPreview: " + isPreview);

            if (isPreview) {
                previewStopRunnable = () -> stopAlarm();
                mainHandler.postDelayed(previewStopRunnable, 4000);
            }
        } catch (Exception e) {
            Log.e(TAG, "Failed to start alarm playback: " + e.getMessage(), e);
            stopAlarm();
        }
    }

    private boolean setToneDataSource(MediaPlayer mp, String tone) {
        if (tone == null) tone = "transit";
        String normalizedTone = tone.trim().toLowerCase();

        // 1. Custom audio file
        if ("custom".equals(normalizedTone)) {
            File customFile = new File(appContext.getFilesDir(), CUSTOM_AUDIO_FILE);
            if (customFile.exists() && customFile.length() > 0) {
                try {
                    mp.setDataSource(customFile.getAbsolutePath());
                    Log.d(TAG, "Custom alarm audio loaded from disk: " + customFile.getAbsolutePath() + " (" + customFile.length() + " bytes)");
                    return true;
                } catch (Exception e) {
                    Log.w(TAG, "Failed to load custom audio file: " + e.getMessage());
                    return false;
                }
            } else {
                Log.w(TAG, "Custom audio file not found on disk");
                return false;
            }
        }

        // 2. Built-in tones from res/raw
        int resId = 0;
        if ("gentle".equals(normalizedTone)) {
            resId = R.raw.gentle;
        } else if ("siren".equals(normalizedTone)) {
            resId = R.raw.siren;
        } else if ("bell".equals(normalizedTone)) {
            resId = R.raw.bell;
        } else {
            resId = R.raw.transit;
        }

        try {
            AssetFileDescriptor afd = appContext.getResources().openRawResourceFd(resId);
            if (afd != null) {
                mp.setDataSource(afd.getFileDescriptor(), afd.getStartOffset(), afd.getLength());
                afd.close();
                return true;
            }
        } catch (Exception e) {
            Log.w(TAG, "Could not load raw resource for tone: " + normalizedTone + " - " + e.getMessage());
        }

        return false;
    }

    public synchronized void stopAlarm() {
        if (previewStopRunnable != null) {
            mainHandler.removeCallbacks(previewStopRunnable);
            previewStopRunnable = null;
        }

        if (mediaPlayer != null) {
            try {
                if (mediaPlayer.isPlaying()) {
                    mediaPlayer.stop();
                }
            } catch (Exception ignored) {}
            try {
                mediaPlayer.reset();
                mediaPlayer.release();
            } catch (Exception ignored) {}
            mediaPlayer = null;
            currentlyPlayingTone = null;
            Log.d(TAG, "Alarm playback stopped and MediaPlayer released");
        }

        if (wakeLock != null && wakeLock.isHeld()) {
            try {
                wakeLock.release();
            } catch (Exception ignored) {}
        }

        abandonAudioFocus();
    }

    public boolean saveCustomAudio(String base64Data) {
        if (base64Data == null || base64Data.trim().isEmpty()) {
            return false;
        }
        try {
            byte[] bytes = Base64.decode(base64Data, Base64.DEFAULT);
            File customFile = new File(appContext.getFilesDir(), CUSTOM_AUDIO_FILE);
            try (FileOutputStream fos = new FileOutputStream(customFile)) {
                fos.write(bytes);
                fos.flush();
            }
            saveTonePreference(appContext, "custom");
            Log.d(TAG, "Saved custom audio file successfully. Size: " + bytes.length + " bytes");
            return true;
        } catch (Exception e) {
            Log.e(TAG, "Error saving custom audio file: " + e.getMessage(), e);
            return false;
        }
    }

    public boolean clearCustomAudio() {
        try {
            File customFile = new File(appContext.getFilesDir(), CUSTOM_AUDIO_FILE);
            if (customFile.exists()) {
                boolean deleted = customFile.delete();
                Log.d(TAG, "Custom audio file deleted: " + deleted);
                saveTonePreference(appContext, "transit");
                return deleted;
            }
            saveTonePreference(appContext, "transit");
            return true;
        } catch (Exception e) {
            Log.w(TAG, "Error deleting custom audio file: " + e.getMessage());
            return false;
        }
    }

    private void requestAudioFocus(AudioAttributes audioAttributes) {
        try {
            AudioManager am = (AudioManager) appContext.getSystemService(Context.AUDIO_SERVICE);
            if (am != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    audioFocusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                        .setAudioAttributes(audioAttributes)
                        .setAcceptsDelayedFocusGain(false)
                        .build();
                    am.requestAudioFocus(audioFocusRequest);
                } else {
                    am.requestAudioFocus(null, AudioManager.STREAM_ALARM, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT);
                }
            }
        } catch (Exception e) {
            Log.w(TAG, "requestAudioFocus notice: " + e.getMessage());
        }
    }

    private void abandonAudioFocus() {
        try {
            AudioManager am = (AudioManager) appContext.getSystemService(Context.AUDIO_SERVICE);
            if (am != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && audioFocusRequest != null) {
                    am.abandonAudioFocusRequest(audioFocusRequest);
                    audioFocusRequest = null;
                } else {
                    am.abandonAudioFocus(null);
                }
            }
        } catch (Exception ignored) {}
    }
}
