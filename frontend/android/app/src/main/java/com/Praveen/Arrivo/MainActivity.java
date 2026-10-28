package com.Praveen.Arrivo;

import android.Manifest;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;

import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;

import com.getcapacitor.BridgeActivity;
import com.getcapacitor.JSObject;
import com.getcapacitor.PluginCall;

public class MainActivity extends BridgeActivity {
    public static final int REQUEST_CHECK_SETTINGS = 1001;
    public static final int REQUEST_NOTIFICATION_PERMISSION = 1002;
    private PluginCall pendingLocationCall = null;

    public void setPendingLocationCall(PluginCall call) {
        this.pendingLocationCall = call;
    }

    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(LocationEnablerPlugin.class);
        registerPlugin(AlarmAudioPlugin.class);
        super.onCreate(savedInstanceState);

        // Route hardware volume keys to Android's Alarm volume slider
        setVolumeControlStream(android.media.AudioManager.STREAM_ALARM);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                ActivityCompat.requestPermissions(this, new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQUEST_NOTIFICATION_PERMISSION);
            }
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQUEST_CHECK_SETTINGS) {
            if (pendingLocationCall != null) {
                JSObject ret = new JSObject();
                if (resultCode == RESULT_OK) {
                    ret.put("enabled", true);
                } else {
                    ret.put("enabled", false);
                }
                pendingLocationCall.resolve(ret);
                pendingLocationCall = null;
            }
        }
    }
}
