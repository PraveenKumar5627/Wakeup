package com.Praveen.Arrivo;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

@CapacitorPlugin(name = "AlarmAudio")
public class AlarmAudioPlugin extends Plugin {

    @PluginMethod
    public void startAlarm(PluginCall call) {
        String tone = call.getString("tone", null);
        AlarmPlayer.getInstance(getContext()).startAlarm(tone, false);
        JSObject ret = new JSObject();
        ret.put("started", true);
        ret.put("isPlaying", AlarmPlayer.getInstance(getContext()).isPlaying());
        call.resolve(ret);
    }

    @PluginMethod
    public void stopAlarm(PluginCall call) {
        AlarmPlayer.getInstance(getContext()).stopAlarm();
        JSObject ret = new JSObject();
        ret.put("stopped", true);
        call.resolve(ret);
    }

    @PluginMethod
    public void isPlaying(PluginCall call) {
        boolean playing = AlarmPlayer.getInstance(getContext()).isPlaying();
        JSObject ret = new JSObject();
        ret.put("isPlaying", playing);
        ret.put("currentTone", AlarmPlayer.getInstance(getContext()).getCurrentlyPlayingTone());
        call.resolve(ret);
    }

    @PluginMethod
    public void setTone(PluginCall call) {
        String tone = call.getString("tone", "transit");
        AlarmPlayer.saveTonePreference(getContext(), tone);
        JSObject ret = new JSObject();
        ret.put("saved", true);
        ret.put("tone", tone);
        call.resolve(ret);
    }

    @PluginMethod
    public void previewTone(PluginCall call) {
        String tone = call.getString("tone", "transit");
        AlarmPlayer.getInstance(getContext()).startAlarm(tone, true);
        JSObject ret = new JSObject();
        ret.put("previewing", true);
        call.resolve(ret);
    }

    @PluginMethod
    public void stopPreview(PluginCall call) {
        AlarmPlayer.getInstance(getContext()).stopAlarm();
        JSObject ret = new JSObject();
        ret.put("stopped", true);
        call.resolve(ret);
    }

    @PluginMethod
    public void setCustomAudio(PluginCall call) {
        String base64Data = call.getString("base64Data");
        boolean success = AlarmPlayer.getInstance(getContext()).saveCustomAudio(base64Data);
        JSObject ret = new JSObject();
        ret.put("success", success);
        call.resolve(ret);
    }

    @PluginMethod
    public void clearCustomAudio(PluginCall call) {
        boolean cleared = AlarmPlayer.getInstance(getContext()).clearCustomAudio();
        JSObject ret = new JSObject();
        ret.put("cleared", cleared);
        call.resolve(ret);
    }
}
