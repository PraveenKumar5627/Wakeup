package com.Praveen.Arrivo;

import android.content.Context;
import android.util.Log;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Reliable multi-pack manager for downloading, resuming, verifying, upgrading,
 * and persisting Arraivo's OpenStreetMap road graph binaries in internal storage.
 */
public class GraphDownloadManager {

    private static final String TAG = "GraphDownloadManager";
    public static final String GRAPH_DIR_NAME = "offline_graph";
    public static final String STAGING_DIR_NAME = "offline_graph_staging";
    public static final String MANIFEST_FILE_NAME = "manifest.json";
    public static final String METADATA_FILE_NAME = "metadata.json";
    public static final String ROADS_FILE_NAME = "india_roads.bin";
    public static final String SPATIAL_FILE_NAME = "india_spatial_index.bin";
    private static final long MIN_STORAGE_HEADROOM_BYTES = 64L * 1024L * 1024L;
    private static final int MAX_CHUNK_RETRIES = 3;

    public interface DownloadListener {
        void onProgress(int progressPercent, long downloadedBytes, long totalBytes);

        void onComplete(boolean success, String message);
    }

    private static volatile GraphDownloadManager sInstance = null;

    private final Context appContext;
    private final AtomicBoolean isDownloading = new AtomicBoolean(false);
    private volatile boolean isReady = false;
    private volatile int progressPercent = 0;
    private volatile String currentVersion = null;
    private volatile String lastStatusMessage = "Not initialized";
    private final Set<String> installedPackIds = new LinkedHashSet<>();

    public static synchronized GraphDownloadManager getInstance(Context context) {
        if (sInstance == null) {
            sInstance = new GraphDownloadManager(context.getApplicationContext());
        }
        return sInstance;
    }

    private GraphDownloadManager(Context context) {
        this.appContext = context.getApplicationContext();
        checkExistingInstallation();
    }

    public boolean isReady() {
        return isReady;
    }

    public boolean isDownloading() {
        return isDownloading.get();
    }

    public int getProgressPercent() {
        return progressPercent;
    }

    public String getCurrentVersion() {
        return currentVersion;
    }

    public String getLastStatusMessage() {
        return lastStatusMessage;
    }

    public synchronized List<String> getInstalledPackIds() {
        return new ArrayList<>(installedPackIds);
    }

    public synchronized boolean arePacksInstalled(List<String> packIds) {
        if (!isReady) return false;
        if (packIds == null || packIds.isEmpty()) return true;
        for (String pid : packIds) {
            if (pid != null && !pid.isEmpty() && !installedPackIds.contains(pid)) {
                return false;
            }
        }
        return true;
    }

    /**
     * Strictly verify installed manifest, SHA-256 digests, format version (v2),
     * and binary ARVG/ARVS headers + offsets before marking offline routing ready.
     */
    public synchronized boolean checkExistingInstallation() {
        File graphDir = new File(appContext.getFilesDir(), GRAPH_DIR_NAME);
        File manifestFile = new File(graphDir, MANIFEST_FILE_NAME);

        if (manifestFile.isFile() && manifestFile.length() > 0) {
            try {
                JSONObject manifest = readJsonFile(manifestFile);
                int fmtVer = manifest.optInt("format_version", 1);
                if (fmtVer != MappedGraphPack.SUPPORTED_FORMAT_VERSION) {
                    isReady = false;
                    currentVersion = null;
                    lastStatusMessage = "Outdated graph format v" + fmtVer + " requires v" + MappedGraphPack.SUPPORTED_FORMAT_VERSION;
                    return false;
                }

                JSONArray packs = manifest.optJSONArray("packs");
                JSONArray defIdsArr = manifest.optJSONArray("default_pack_ids");
                Set<String> requiredPackIds = new LinkedHashSet<>();
                if (defIdsArr != null) {
                    for (int i = 0; i < defIdsArr.length(); i++) {
                        requiredPackIds.add(defIdsArr.optString(i, ""));
                    }
                }

                int verifiedPacks = 0;
                Set<String> verifiedPackIds = new LinkedHashSet<>();
                if (packs != null && packs.length() > 0) {
                    for (int i = 0; i < packs.length(); i++) {
                        JSONObject po = packs.getJSONObject(i);
                        String pid = po.optString("pack_id", "");
                        boolean isReq = requiredPackIds.contains(pid) || po.optBoolean("default_download", false);
                        JSONArray files = po.optJSONArray("files");
                        if (files == null || files.length() < 2) continue;

                        File rf = null, sf = null;
                        String rSha = "", sSha = "";
                        long rSize = 0L, sSize = 0L;
                        for (int j = 0; j < files.length(); j++) {
                            JSONObject fo = files.getJSONObject(j);
                            String role = fo.optString("role", "");
                            if ("roads".equals(role)) {
                                rf = new File(graphDir, fo.optString("name", ""));
                                rSha = fo.optString("sha256", "");
                                rSize = fo.optLong("size_bytes", 0L);
                            } else if ("spatial".equals(role)) {
                                sf = new File(graphDir, fo.optString("name", ""));
                                sSha = fo.optString("sha256", "");
                                sSize = fo.optLong("size_bytes", 0L);
                            }
                        }

                        boolean presentOnDisk = rf != null && rf.isFile() && sf != null && sf.isFile();
                        if (!presentOnDisk) {
                            if (isReq) {
                                isReady = false;
                                installedPackIds.clear();
                                lastStatusMessage = "Missing required graph pack: " + pid;
                                return false;
                            }
                            continue;
                        }

                        GraphIntegrityVerifier.VerificationResult vr = GraphIntegrityVerifier.verifyPackFiles(
                                pid, rf, rSha, rSize, sf, sSha, sSize, true
                        );
                        if (!vr.valid) {
                            Log.w(TAG, "Pack '" + pid + "' failed integrity verification (" + vr.errorCode + "): " + vr.message);
                            if (isReq) {
                                isReady = false;
                                currentVersion = null;
                                installedPackIds.clear();
                                lastStatusMessage = "Corrupt or incomplete pack '" + pid + "': " + vr.errorCode;
                                return false;
                            }
                            // Remove corrupt optional regional pack so it never loads silently
                            deleteQuietly(rf);
                            deleteQuietly(sf);
                        } else {
                            verifiedPacks++;
                            if (!pid.isEmpty()) verifiedPackIds.add(pid);
                        }
                    }
                } else {
                    // Legacy manifest without "packs" array
                    JSONArray files = manifest.optJSONArray("files");
                    if (files != null && files.length() >= 2) {
                        File rf = null, sf = null;
                        String rSha = "", sSha = "";
                        long rSize = 0L, sSize = 0L;
                        for (int j = 0; j < files.length(); j++) {
                            JSONObject fo = files.getJSONObject(j);
                            String name = fo.optString("name", "");
                            if (name.contains("roads")) {
                                rf = new File(graphDir, name);
                                rSha = fo.optString("sha256", "");
                                rSize = fo.optLong("size_bytes", 0L);
                            } else if (name.contains("spatial")) {
                                sf = new File(graphDir, name);
                                sSha = fo.optString("sha256", "");
                                sSize = fo.optLong("size_bytes", 0L);
                            }
                        }
                        GraphIntegrityVerifier.VerificationResult vr = GraphIntegrityVerifier.verifyPackFiles(
                                "default", rf, rSha, rSize, sf, sSha, sSize, true
                        );
                        if (!vr.valid) {
                            isReady = false;
                            installedPackIds.clear();
                            lastStatusMessage = vr.message;
                            return false;
                        }
                        verifiedPacks = 1;
                        verifiedPackIds.add("default");
                    }
                }

                if (verifiedPacks > 0) {
                    installedPackIds.clear();
                    installedPackIds.addAll(verifiedPackIds);
                    currentVersion = manifest.optString("graph_version", "2.0");
                    progressPercent = 100;
                    isReady = true;
                    lastStatusMessage = "Verified " + verifiedPacks + " graph pack(s) (" + currentVersion + ")";
                    return true;
                }
            } catch (Exception e) {
                Log.w(TAG, "Manifest/installation check failed: " + e.getMessage());
                lastStatusMessage = "Verification error: " + e.getMessage();
            }
        }

        // Clean fallback for standalone single binaries without manifest
        File legacyRoads = new File(graphDir, ROADS_FILE_NAME);
        File legacySpatial = new File(graphDir, SPATIAL_FILE_NAME);
        if (legacyRoads.isFile() && legacySpatial.isFile()) {
            GraphIntegrityVerifier.VerificationResult vr = GraphIntegrityVerifier.verifyPackFiles(
                    "default", legacyRoads, "", 0L, legacySpatial, "", 0L, false
            );
            if (vr.valid) {
                installedPackIds.clear();
                installedPackIds.add("default");
                currentVersion = "2.0-local";
                progressPercent = 100;
                isReady = true;
                lastStatusMessage = "Verified local graph binary";
                return true;
            }
        }

        installedPackIds.clear();
        isReady = false;
        currentVersion = null;
        return false;
    }

    public void startDownloadIfNeeded(String backendUrl, DownloadListener listener) {
        startDownloadPacks(backendUrl, null, false, listener);
    }

    public List<String> selectPackIdsForCoordinates(
            JSONObject manifest,
            Double lat,
            Double lng,
            Double destLat,
            Double destLng) {
        Set<String> selected = new LinkedHashSet<>();
        if (manifest == null) return new ArrayList<>(selected);
        JSONArray defs = manifest.optJSONArray("default_pack_ids");
        if (defs != null) {
            for (int i = 0; i < defs.length(); i++) {
                String pid = defs.optString(i, "");
                if (!pid.isEmpty()) selected.add(pid);
            }
        }
        JSONArray packs = manifest.optJSONArray("packs");
        if (packs == null) return new ArrayList<>(selected);
        final double margin = 0.25;
        for (int i = 0; i < packs.length(); i++) {
            JSONObject po = packs.optJSONObject(i);
            if (po == null) continue;
            String pid = po.optString("pack_id", "");
            if (pid.isEmpty()) continue;
            if (po.optBoolean("is_backbone", false) || po.optBoolean("default_download", false)) {
                selected.add(pid);
                continue;
            }
            JSONObject bbox = po.optJSONObject("bbox");
            if (bbox == null) continue;
            double minLat = bbox.optDouble("min_lat", 90.0) - margin;
            double maxLat = bbox.optDouble("max_lat", -90.0) + margin;
            double minLng = bbox.optDouble("min_lng", 180.0) - margin;
            double maxLng = bbox.optDouble("max_lng", -180.0) + margin;
            boolean matchOrigin = lat != null && lng != null
                    && lat >= minLat && lat <= maxLat && lng >= minLng && lng <= maxLng;
            boolean matchDest = destLat != null && destLng != null
                    && destLat >= minLat && destLat <= maxLat && destLng >= minLng && destLng <= maxLng;
            if (matchOrigin || matchDest) {
                selected.add(pid);
            }
        }
        return new ArrayList<>(selected);
    }

    public void startDownloadForTrip(
            String backendUrl,
            Double currentLat,
            Double currentLng,
            Double destLat,
            Double destLng,
            List<String> explicitPackIds,
            boolean forceReverify,
            DownloadListener listener) {
        List<String> targetIds = explicitPackIds != null ? new ArrayList<>(explicitPackIds) : null;
        if ((targetIds == null || targetIds.isEmpty())
                && (currentLat != null || destLat != null)) {
            File manifestFile = new File(new File(appContext.getFilesDir(), GRAPH_DIR_NAME), MANIFEST_FILE_NAME);
            if (manifestFile.isFile() && manifestFile.length() > 0) {
                try {
                    JSONObject localManifest = readJsonFile(manifestFile);
                    targetIds = selectPackIdsForCoordinates(localManifest, currentLat, currentLng, destLat, destLng);
                } catch (Exception ignored) {}
            }
        }
        if ((targetIds == null || targetIds.isEmpty())
                && (currentLat == null && destLat == null)) {
            startDownloadPacks(backendUrl, null, forceReverify, listener);
            return;
        }
        startDownloadPacksWithCoords(backendUrl, targetIds, currentLat, currentLng, destLat, destLng, forceReverify, listener);
    }

    /**
     * Download default packs (or specific requested pack IDs for a destination/origin region),
     * supporting resume via HTTP Range, SHA-256 verification, version upgrades, and atomic install.
     */
    public void startDownloadPacks(
            String backendUrl,
            List<String> requestedPackIds,
            boolean forceReverify,
            DownloadListener listener) {
        startDownloadPacksWithCoords(backendUrl, requestedPackIds, null, null, null, null, forceReverify, listener);
    }

    private void startDownloadPacksWithCoords(
            String backendUrl,
            List<String> requestedPackIds,
            Double currentLat,
            Double currentLng,
            Double destLat,
            Double destLng,
            boolean forceReverify,
            DownloadListener listener) {
        final boolean alreadyValid = checkExistingInstallation();
        final boolean allRequestedReady = requestedPackIds != null
                && !requestedPackIds.isEmpty()
                && arePacksInstalled(requestedPackIds);
        if (alreadyValid && !forceReverify && ((requestedPackIds == null || requestedPackIds.isEmpty()) && (currentLat == null && destLat == null) || allRequestedReady)) {
            // Still check in background if remote server offers a newer graph_version,
            // but fall back cleanly if offline.
            if (!isDownloading.compareAndSet(false, true)) {
                return;
            }
            new Thread(() -> {
                try {
                    String resolvedBase = resolveReachableBaseUrl(backendUrl);
                    if (resolvedBase == null) {
                        isDownloading.set(false);
                        notifyComplete(listener, true, "Offline graph ready locally (" + currentVersion + ")");
                        return;
                    }
                    String remoteManifestStr = httpGetText(resolvedBase + "/api/offline/graph/manifest");
                    JSONObject remoteManifest = new JSONObject(remoteManifestStr);
                    String remoteVer = remoteManifest.optString("graph_version", "");
                    int remoteFmt = remoteManifest.optInt("format_version", 1);
                    if (remoteFmt == MappedGraphPack.SUPPORTED_FORMAT_VERSION
                            && !remoteVer.isEmpty()
                            && remoteVer.equals(currentVersion)) {
                        List<String> resolvedIds = requestedPackIds;
                        if ((resolvedIds == null || resolvedIds.isEmpty()) && (currentLat != null || destLat != null)) {
                            resolvedIds = selectPackIdsForCoordinates(remoteManifest, currentLat, currentLng, destLat, destLng);
                        }
                        if (resolvedIds == null || resolvedIds.isEmpty() || arePacksInstalled(resolvedIds)) {
                            isDownloading.set(false);
                            notifyComplete(listener, true, "Offline graph up to date (" + currentVersion + ")");
                            return;
                        }
                        performStagedDownload(resolvedBase, remoteManifest, resolvedIds, listener);
                        return;
                    }
                    List<String> upgradeIds = (requestedPackIds != null && !requestedPackIds.isEmpty())
                            ? requestedPackIds
                            : ((currentLat != null || destLat != null)
                                    ? selectPackIdsForCoordinates(remoteManifest, currentLat, currentLng, destLat, destLng)
                                    : null);
                    performStagedDownload(resolvedBase, remoteManifest, upgradeIds, listener);
                } catch (Exception e) {
                    Log.w(TAG, "Background version check skipped while online check failed: " + e.getMessage());
                    isDownloading.set(false);
                    notifyComplete(listener, true, "Offline graph ready locally (" + currentVersion + ")");
                }
            }, "ArraivoGraphUpdateCheck").start();
            return;
        }

        if (!isDownloading.compareAndSet(false, true)) {
            return;
        }

        progressPercent = 0;
        new Thread(() -> {
            try {
                String resolvedBase = resolveReachableBaseUrl(backendUrl);
                if (resolvedBase == null) {
                    isDownloading.set(false);
                    if (checkExistingInstallation()) {
                        notifyComplete(listener, true, "Offline graph verified locally");
                    } else {
                        lastStatusMessage = "Offline graph server unreachable";
                        notifyComplete(listener, false, "Could not connect to graph server");
                    }
                    return;
                }
                String remoteManifestStr = httpGetText(resolvedBase + "/api/offline/graph/manifest");
                JSONObject remoteManifest = new JSONObject(remoteManifestStr);
                List<String> effectivePackIds = requestedPackIds;
                if ((effectivePackIds == null || effectivePackIds.isEmpty())
                        && (currentLat != null || destLat != null)) {
                    effectivePackIds = selectPackIdsForCoordinates(remoteManifest, currentLat, currentLng, destLat, destLng);
                }
                performStagedDownload(resolvedBase, remoteManifest, effectivePackIds, listener);
            } catch (Exception e) {
                Log.e(TAG, "Graph download failed", e);
                isDownloading.set(false);
                lastStatusMessage = "Download failed: " + e.getMessage();
                notifyComplete(listener, false, lastStatusMessage);
            }
        }, "ArraivoGraphDownloader").start();
    }

    private void performStagedDownload(
            String baseUrl,
            JSONObject manifest,
            List<String> requestedPackIds,
            DownloadListener listener) {
        try {
            int remoteFmt = manifest.optInt("format_version", 1);
            if (remoteFmt != MappedGraphPack.SUPPORTED_FORMAT_VERSION) {
                throw new IOException("Incompatible remote graph format v" + remoteFmt);
            }

            File targetDir = new File(appContext.getFilesDir(), GRAPH_DIR_NAME);
            File stagingDir = new File(appContext.getFilesDir(), STAGING_DIR_NAME);
            if (!targetDir.exists()) targetDir.mkdirs();
            if (!stagingDir.exists()) stagingDir.mkdirs();

            List<JSONObject> selectedPacks = selectTargetPacks(manifest, requestedPackIds);
            if (selectedPacks.isEmpty()) {
                throw new IOException("No downloadable graph packs found in manifest");
            }

            // Compute required disk space for files that actually need download
            long totalWorkBytes = 0L;
            List<JSONObject> filesToFetch = new ArrayList<>();
            for (JSONObject po : selectedPacks) {
                JSONArray files = po.optJSONArray("files");
                if (files == null) continue;
                for (int j = 0; j < files.length(); j++) {
                    JSONObject fo = files.getJSONObject(j);
                    String name = fo.optString("name", "");
                    long sz = fo.optLong("size_bytes", 0L);
                    String sha = fo.optString("sha256", "");
                    File installed = new File(targetDir, name);
                    boolean alreadyExact = installed.isFile() && installed.length() == sz
                            && !sha.isEmpty() && sha.equalsIgnoreCase(GraphIntegrityVerifier.computeSha256Hex(installed));
                    if (!alreadyExact) {
                        filesToFetch.add(fo);
                        totalWorkBytes += Math.max(0L, sz);
                    }
                }
            }

            long usableBytes = targetDir.getUsableSpace();
            if (usableBytes > 0 && totalWorkBytes + MIN_STORAGE_HEADROOM_BYTES > usableBytes) {
                throw new IOException(String.format(
                        Locale.US,
                        "Insufficient disk space: need %.1f MB + 64 MB headroom, available %.1f MB",
                        totalWorkBytes / (1024.0 * 1024.0),
                        usableBytes / (1024.0 * 1024.0)
                ));
            }

            long completedSoFar = 0L;
            for (JSONObject fo : filesToFetch) {
                String name = fo.optString("name", "");
                String urlPath = fo.optString("url", "/api/offline/graph/" + name);
                long expectedSize = fo.optLong("size_bytes", 0L);
                String expectedSha = fo.optString("sha256", "");
                String fullUrl = urlPath.startsWith("http") ? urlPath : (baseUrl + urlPath);

                File partFile = new File(stagingDir, name + ".part");
                File stagedFile = new File(stagingDir, name);

                final long baseCompleted = completedSoFar;
                final long grandTotal = Math.max(1L, totalWorkBytes);
                downloadWithResume(fullUrl, partFile, expectedSize, (fileDone, _fTotal) -> {
                    long overall = Math.min(grandTotal, baseCompleted + fileDone);
                    int pct = (int) Math.min(99L, (overall * 100L) / grandTotal);
                    progressPercent = pct;
                    notifyProgress(listener, pct, overall, grandTotal);
                });

                if (expectedSize > 0 && partFile.length() != expectedSize) {
                    throw new IOException("Downloaded size mismatch for " + name + ": " + partFile.length() + " != " + expectedSize);
                }
                if (!expectedSha.isEmpty()) {
                    String actualSha = GraphIntegrityVerifier.computeSha256Hex(partFile);
                    if (!actualSha.equalsIgnoreCase(expectedSha)) {
                        deleteQuietly(partFile);
                        throw new IOException("SHA-256 checksum mismatch for " + name);
                    }
                }
                if (stagedFile.exists()) deleteQuietly(stagedFile);
                if (!partFile.renameTo(stagedFile)) {
                    throw new IOException("Failed promoting staged file " + name);
                }
                completedSoFar += expectedSize;
            }

            // Validate every pack structurally BEFORE atomic move into production offline_graph
            for (JSONObject po : selectedPacks) {
                String pid = po.optString("pack_id", "");
                JSONArray files = po.optJSONArray("files");
                if (files == null || files.length() < 2) continue;
                File rf = null, sf = null;
                String rSha = "", sSha = "";
                long rSz = 0L, sSz = 0L;
                for (int j = 0; j < files.length(); j++) {
                    JSONObject fo = files.getJSONObject(j);
                    String name = fo.optString("name", "");
                    File fCandidate = new File(stagingDir, name);
                    if (!fCandidate.isFile()) fCandidate = new File(targetDir, name);
                    if ("roads".equals(fo.optString("role", ""))) {
                        rf = fCandidate;
                        rSha = fo.optString("sha256", "");
                        rSz = fo.optLong("size_bytes", 0L);
                    } else if ("spatial".equals(fo.optString("role", ""))) {
                        sf = fCandidate;
                        sSha = fo.optString("sha256", "");
                        sSz = fo.optLong("size_bytes", 0L);
                    }
                }
                GraphIntegrityVerifier.VerificationResult vr = GraphIntegrityVerifier.verifyPackFiles(
                        pid, rf, rSha, rSz, sf, sSha, sSz, true
                );
                if (!vr.valid) {
                    throw new IOException("Staged pack '" + pid + "' invalid (" + vr.errorCode + "): " + vr.message);
                }
            }

            // Move staged binaries atomically
            for (JSONObject fo : filesToFetch) {
                String name = fo.optString("name", "");
                File src = new File(stagingDir, name);
                File dst = new File(targetDir, name);
                if (src.isFile()) {
                    if (dst.exists()) deleteQuietly(dst);
                    if (!src.renameTo(dst)) {
                        copyFile(src, dst);
                        deleteQuietly(src);
                    }
                }
            }

            // Also fetch metadata.json (best-effort) and write manifest.json last
            try {
                String metaText = httpGetText(baseUrl + "/api/offline/graph/metadata");
                writeTextFile(new File(targetDir, METADATA_FILE_NAME), metaText);
            } catch (Exception ignored) {}
            writeTextFile(new File(targetDir, MANIFEST_FILE_NAME), manifest.toString(2));

            isDownloading.set(false);
            if (!checkExistingInstallation()) {
                throw new IOException("Post-install verification failed: " + lastStatusMessage);
            }
            AStarRouter.reloadInstance(appContext);
            progressPercent = 100;
            notifyProgress(listener, 100, totalWorkBytes, totalWorkBytes);
            notifyComplete(listener, true, "Offline graph packs installed and verified (" + currentVersion + ")");
        } catch (Exception e) {
            Log.e(TAG, "Staged download failed", e);
            isDownloading.set(false);
            lastStatusMessage = e.getMessage();
            checkExistingInstallation();
            notifyComplete(listener, false, "Graph download failed: " + e.getMessage());
        }
    }

    private List<JSONObject> selectTargetPacks(JSONObject manifest, List<String> requestedPackIds) throws Exception {
        List<JSONObject> out = new ArrayList<>();
        JSONArray packs = manifest.optJSONArray("packs");
        if (packs == null) return out;

        Set<String> targetIds = new LinkedHashSet<>();
        if (requestedPackIds != null && !requestedPackIds.isEmpty()) {
            targetIds.addAll(requestedPackIds);
        } else {
            JSONArray defs = manifest.optJSONArray("default_pack_ids");
            if (defs != null) {
                for (int i = 0; i < defs.length(); i++) targetIds.add(defs.optString(i, ""));
            }
        }

        for (int i = 0; i < packs.length(); i++) {
            JSONObject po = packs.getJSONObject(i);
            String pid = po.optString("pack_id", "");
            if (targetIds.isEmpty() ? po.optBoolean("default_download", false) : targetIds.contains(pid)) {
                out.add(po);
            }
        }
        if (out.isEmpty() && packs.length() > 0) {
            out.add(packs.getJSONObject(0));
        }
        return out;
    }

    private interface ChunkProgress {
        void onBytes(long done, long total);
    }

    private void downloadWithResume(String urlStr, File partFile, long expectedTotalBytes, ChunkProgress cb) throws IOException {
        IOException lastErr = null;
        for (int attempt = 1; attempt <= MAX_CHUNK_RETRIES; attempt++) {
            HttpURLConnection conn = null;
            try {
                long existing = partFile.isFile() ? partFile.length() : 0L;
                if (expectedTotalBytes > 0 && existing > expectedTotalBytes) {
                    deleteQuietly(partFile);
                    existing = 0L;
                }
                if (expectedTotalBytes > 0 && existing == expectedTotalBytes) {
                    cb.onBytes(existing, expectedTotalBytes);
                    return;
                }

                URL url = new URL(urlStr);
                conn = (HttpURLConnection) url.openConnection();
                conn.setConnectTimeout(15000);
                conn.setReadTimeout(30000);
                conn.setRequestProperty("User-Agent", "ArraivoAndroid/2.0");
                boolean appending = false;
                if (existing > 0) {
                    conn.setRequestProperty("Range", "bytes=" + existing + "-");
                }
                int code = conn.getResponseCode();
                if (existing > 0 && code == HttpURLConnection.HTTP_PARTIAL) {
                    appending = true;
                } else if (code == HttpURLConnection.HTTP_OK) {
                    existing = 0L;
                    appending = false;
                } else if (code == 416 && expectedTotalBytes > 0 && existing == expectedTotalBytes) {
                    cb.onBytes(existing, expectedTotalBytes);
                    return;
                } else {
                    throw new IOException("HTTP " + code + " fetching " + urlStr);
                }

                long done = existing;
                long total = expectedTotalBytes > 0 ? expectedTotalBytes : Math.max(1L, done + conn.getContentLengthLong());
                byte[] buf = new byte[65536];
                long lastNotify = 0L;
                try (InputStream in = new BufferedInputStream(conn.getInputStream());
                     FileOutputStream fos = new FileOutputStream(partFile, appending)) {
                    int n;
                    while ((n = in.read(buf)) != -1) {
                        fos.write(buf, 0, n);
                        done += n;
                        if (done - lastNotify >= 262144 || done >= total) {
                            lastNotify = done;
                            cb.onBytes(done, total);
                        }
                    }
                    fos.getFD().sync();
                }
                return;
            } catch (IOException e) {
                lastErr = e;
                Log.w(TAG, "Download attempt " + attempt + " failed for " + urlStr + ": " + e.getMessage());
                if (attempt < MAX_CHUNK_RETRIES) {
                    try { Thread.sleep(1000L * attempt); } catch (InterruptedException ie) { Thread.currentThread().interrupt(); throw new IOException("Interrupted"); }
                }
            } finally {
                if (conn != null) conn.disconnect();
            }
        }
        throw lastErr != null ? lastErr : new IOException("Failed downloading " + urlStr);
    }

    private String resolveReachableBaseUrl(String preferredBaseUrl) {
        List<String> candidates = new ArrayList<>();
        if (preferredBaseUrl != null && !preferredBaseUrl.trim().isEmpty()) {
            candidates.add(stripTrailingSlash(preferredBaseUrl.trim()));
        }
        candidates.add("http://10.0.2.2:8000");
        candidates.add("http://127.0.0.1:8000");

        for (String base : candidates) {
            HttpURLConnection conn = null;
            try {
                conn = (HttpURLConnection) new URL(base + "/api/offline/graph/manifest").openConnection();
                conn.setRequestMethod("HEAD");
                conn.setConnectTimeout(4000);
                conn.setReadTimeout(4000);
                int code = conn.getResponseCode();
                if (code >= 200 && code < 400) {
                    return base;
                }
            } catch (Exception ignored) {
            } finally {
                if (conn != null) conn.disconnect();
            }
        }
        return null;
    }

    private static String stripTrailingSlash(String s) {
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return s;
    }

    private static String httpGetText(String urlStr) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(urlStr).openConnection();
        conn.setConnectTimeout(10000);
        conn.setReadTimeout(20000);
        conn.setRequestProperty("User-Agent", "ArraivoAndroid/2.0");
        try {
            int code = conn.getResponseCode();
            if (code < 200 || code >= 300) {
                throw new IOException("HTTP " + code + " from " + urlStr);
            }
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[16384];
            try (InputStream in = conn.getInputStream()) {
                int n;
                while ((n = in.read(buf)) != -1) baos.write(buf, 0, n);
            }
            return new String(baos.toByteArray(), StandardCharsets.UTF_8);
        } finally {
            conn.disconnect();
        }
    }

    private static JSONObject readJsonFile(File file) throws Exception {
        byte[] bytes;
        try (FileInputStream fis = new FileInputStream(file)) {
            bytes = new byte[(int) file.length()];
            int off = 0;
            while (off < bytes.length) {
                int n = fis.read(bytes, off, bytes.length - off);
                if (n < 0) break;
                off += n;
            }
        }
        return new JSONObject(new String(bytes, StandardCharsets.UTF_8));
    }

    private static void writeTextFile(File file, String content) throws IOException {
        File tmp = new File(file.getParentFile(), file.getName() + ".tmp");
        try (FileOutputStream fos = new FileOutputStream(tmp)) {
            fos.write(content.getBytes(StandardCharsets.UTF_8));
            fos.getFD().sync();
        }
        if (file.exists()) deleteQuietly(file);
        if (!tmp.renameTo(file)) throw new IOException("Failed committing " + file.getName());
    }

    private static void copyFile(File src, File dst) throws IOException {
        byte[] buf = new byte[65536];
        try (FileInputStream fis = new FileInputStream(src); FileOutputStream fos = new FileOutputStream(dst)) {
            int n;
            while ((n = fis.read(buf)) != -1) fos.write(buf, 0, n);
            fos.getFD().sync();
        }
    }

    private static void deleteQuietly(File f) {
        if (f != null && f.exists()) f.delete();
    }

    private static void notifyProgress(DownloadListener listener, int pct, long done, long total) {
        if (listener != null) {
            try { listener.onProgress(pct, done, total); } catch (Exception ignored) {}
        }
    }

    private static void notifyComplete(DownloadListener listener, boolean success, String msg) {
        if (listener != null) {
            try { listener.onComplete(success, msg); } catch (Exception ignored) {}
        }
    }

    public static String computeSha256(File file) throws Exception {
        return GraphIntegrityVerifier.computeSha256Hex(file);
    }
}
