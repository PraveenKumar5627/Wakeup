package com.Praveen.Arrivo;

import android.content.Context;
import android.os.StatFs;
import android.util.Log;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * GraphDownloadManager
 *
 * Manages first-time and updated automatic background downloads of the India Road Graph package.
 * Implements resumable HTTP downloads, SHA-256 integrity verification, atomic installation,
 * and sufficient storage checks.
 */
public class GraphDownloadManager {
    private static final String TAG = "GraphDownloadManager";

    public static final String GRAPH_DIR_NAME = "offline_graph";
    public static final String MANIFEST_FILE_NAME = "manifest.json";
    public static final String METADATA_FILE_NAME = "metadata.json";
    public static final String ROADS_FILE_NAME = "india_roads.bin";
    public static final String SPATIAL_FILE_NAME = "india_spatial_index.bin";

    public interface DownloadListener {
        void onProgress(int progressPercent, long downloadedBytes, long totalBytes);
        void onComplete(boolean success, String message);
    }

    private static volatile GraphDownloadManager sInstance = null;

    private final Context appContext;
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final AtomicBoolean isDownloading = new AtomicBoolean(false);

    private volatile int currentProgressPercent = 0;
    private volatile long totalPackageBytes = 0;
    private volatile long downloadedPackageBytes = 0;
    private volatile String currentVersion = "none";
    private volatile boolean isGraphReady = false;

    public static synchronized GraphDownloadManager getInstance(Context context) {
        if (sInstance == null && context != null) {
            sInstance = new GraphDownloadManager(context.getApplicationContext());
        }
        return sInstance;
    }

    private GraphDownloadManager(Context context) {
        this.appContext = context;
        checkExistingInstallation();
    }

    public boolean isReady() {
        return isGraphReady && checkExistingInstallation();
    }

    public boolean isDownloading() {
        return isDownloading.get();
    }

    public int getProgressPercent() {
        return currentProgressPercent;
    }

    public String getCurrentVersion() {
        return currentVersion;
    }

    public synchronized boolean checkExistingInstallation() {
        File graphDir = new File(appContext.getFilesDir(), GRAPH_DIR_NAME);
        if (!graphDir.exists()) {
            isGraphReady = false;
            return false;
        }

        File manifestFile = new File(graphDir, MANIFEST_FILE_NAME);
        File roadsFile = new File(graphDir, ROADS_FILE_NAME);
        File spatialFile = new File(graphDir, SPATIAL_FILE_NAME);

        if (!manifestFile.exists() || !roadsFile.exists() || !spatialFile.exists()) {
            isGraphReady = false;
            return false;
        }

        try {
            String manifestJson = readFileToString(manifestFile);
            JSONObject manifest = new JSONObject(manifestJson);
            currentVersion = manifest.optString("version", "2026.11.1");

            JSONObject filesObj = manifest.getJSONObject("files");
            for (Iterator<String> it = filesObj.keys(); it.hasNext(); ) {
                String fname = it.next();
                JSONObject fMeta = filesObj.getJSONObject(fname);
                File target = new File(graphDir, fname);
                if (!target.exists()) {
                    Log.w(TAG, "Missing package file: " + fname);
                    isGraphReady = false;
                    return false;
                }
                long expSize = fMeta.getLong("size_bytes");
                if (target.length() != expSize) {
                    Log.w(TAG, "File size mismatch for " + fname + ": expected " + expSize + ", found " + target.length());
                    isGraphReady = false;
                    return false;
                }
            }

            isGraphReady = true;
            Log.i(TAG, "Offline India Road Graph is INSTALLED and READY (Version: " + currentVersion + ")");
            return true;
        } catch (Exception e) {
            Log.w(TAG, "Integrity check failed on installed graph: " + e.getMessage());
            isGraphReady = false;
            return false;
        }
    }

    public void startDownloadIfNeeded(String backendUrl, DownloadListener listener) {
        if (checkExistingInstallation()) {
            if (listener != null) listener.onComplete(true, "Graph already installed and ready");
            return;
        }

        if (isDownloading.compareAndSet(false, true)) {
            executor.execute(() -> executeDownload(backendUrl, listener));
        } else {
            Log.d(TAG, "Download already in progress");
        }
    }

    private void executeDownload(String backendUrl, DownloadListener listener) {
        currentProgressPercent = 0;
        downloadedPackageBytes = 0;
        Log.i(TAG, "Starting automatic offline road graph download. Provided backend: " + backendUrl);

        try {
            // 1. Build list of candidate URLs (prefer backendUrl, then emulator host 10.0.2.2, then localhost)
            List<String> candidateUrls = new ArrayList<>();
            if (backendUrl != null && !backendUrl.trim().isEmpty() && !backendUrl.contains("localhost") && !backendUrl.contains("127.0.0.1")) {
                candidateUrls.add(backendUrl.replaceAll("/+$", ""));
            }
            candidateUrls.add("http://10.0.2.2:8000");
            candidateUrls.add("http://localhost:8000");
            if (backendUrl != null && !candidateUrls.contains(backendUrl.replaceAll("/+$", ""))) {
                candidateUrls.add(backendUrl.replaceAll("/+$", ""));
            }

            String activeBaseUrl = null;
            String manifestStr = null;
            JSONObject manifest = null;

            // 2. Discover responsive backend and fetch manifest.json
            for (String candidate : candidateUrls) {
                try {
                    String manifestUrl = candidate + "/api/offline/graph/manifest.json";
                    Log.d(TAG, "Checking candidate backend: " + manifestUrl);
                    String testStr = downloadStringSingle(manifestUrl, 3000);
                    if (testStr != null && testStr.contains("files")) {
                        manifest = new JSONObject(testStr);
                        manifestStr = testStr;
                        activeBaseUrl = candidate;
                        Log.i(TAG, "Connected to offline road graph backend: " + activeBaseUrl);
                        break;
                    }
                } catch (Exception e) {
                    Log.d(TAG, "Candidate " + candidate + " not reachable: " + e.getMessage());
                }
            }

            if (activeBaseUrl == null || manifest == null) {
                throw new Exception("Unable to reach offline road graph server at any candidate endpoint");
            }

            currentVersion = manifest.optString("version", "2026.11.1");
            totalPackageBytes = manifest.optLong("total_package_size_bytes", 1024 * 1024);

            // 3. Storage check: require at least 50 MB free space
            StatFs stat = new StatFs(appContext.getFilesDir().getPath());
            long availableBytes = stat.getAvailableBytes();
            if (availableBytes < totalPackageBytes + (50 * 1024 * 1024)) {
                throw new Exception("Insufficient storage space for offline road graph");
            }

            File targetDir = new File(appContext.getFilesDir(), GRAPH_DIR_NAME);
            if (!targetDir.exists()) targetDir.mkdirs();

            File stagingDir = new File(appContext.getFilesDir(), "offline_graph_staging");
            if (!stagingDir.exists()) stagingDir.mkdirs();

            JSONObject filesObj = manifest.getJSONObject("files");

            // 4. Download and verify each file into staging directory
            for (Iterator<String> it = filesObj.keys(); it.hasNext(); ) {
                String fname = it.next();
                JSONObject fMeta = filesObj.getJSONObject(fname);
                long expSize = fMeta.getLong("size_bytes");
                String expSha = fMeta.getString("sha256");

                String fileUrl = activeBaseUrl + "/api/offline/graph/" + fname;
                File stagedFile = new File(stagingDir, fname);

                downloadFileResumable(fileUrl, stagedFile, expSize, listener);

                // Verify SHA-256 Checksum
                String calcSha = computeSha256(stagedFile);
                if (!expSha.equalsIgnoreCase(calcSha)) {
                    stagedFile.delete();
                    throw new Exception("Checksum mismatch for " + fname + " (expected: " + expSha + ", got: " + calcSha + ")");
                }
                Log.i(TAG, "Verified checksum for " + fname + ": " + calcSha);
            }

            // Also write manifest.json into staging
            File stagedManifest = new File(stagingDir, MANIFEST_FILE_NAME);
            try (FileOutputStream fos = new FileOutputStream(stagedManifest)) {
                fos.write(manifestStr.getBytes(StandardCharsets.UTF_8));
            }

            // 5. Atomic Installation: move from staging into targetDir
            for (Iterator<String> it = filesObj.keys(); it.hasNext(); ) {
                String fname = it.next();
                File staged = new File(stagingDir, fname);
                File dest = new File(targetDir, fname);
                if (dest.exists()) dest.delete();
                if (!staged.renameTo(dest)) {
                    // Fallback to copy if rename across mount fails
                    copyFile(staged, dest);
                    staged.delete();
                }
            }
            File destManifest = new File(targetDir, MANIFEST_FILE_NAME);
            if (destManifest.exists()) destManifest.delete();
            stagedManifest.renameTo(destManifest);

            // Clean staging
            stagingDir.delete();

            // 6. Reload local A* router instance
            AStarRouter.reloadInstance(appContext);
            isGraphReady = true;
            isDownloading.set(false);
            currentProgressPercent = 100;

            Log.i(TAG, "=== Offline India Road Graph Download and Atomic Installation COMPLETE ===");
            if (listener != null) listener.onComplete(true, "Graph installed and ready");

        } catch (Exception e) {
            isDownloading.set(false);
            Log.e(TAG, "Offline graph download failed: " + e.getMessage(), e);
            if (listener != null) listener.onComplete(false, e.getMessage());
        }
    }

    private void downloadFileResumable(String urlStr, File destFile, long expectedSize, DownloadListener listener) throws Exception {
        long existingLen = destFile.exists() ? destFile.length() : 0;
        if (existingLen == expectedSize && expectedSize > 0) {
            downloadedPackageBytes += expectedSize;
            return;
        }

        File partFile = new File(destFile.getAbsolutePath() + ".tmp");
        long startByte = partFile.exists() ? partFile.length() : 0;

        URL url = new URL(urlStr);
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setRequestMethod("GET");
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(12000);

        if (startByte > 0) {
            conn.setRequestProperty("Range", "bytes=" + startByte + "-");
        }

        int respCode = conn.getResponseCode();
        boolean isPartial = (respCode == HttpURLConnection.HTTP_PARTIAL);
        if (respCode != HttpURLConnection.HTTP_OK && !isPartial) {
            throw new Exception("HTTP error " + respCode + " downloading " + urlStr);
        }

        boolean append = isPartial && startByte > 0;
        if (!append && partFile.exists()) {
            partFile.delete();
            startByte = 0;
        }

        try (InputStream in = conn.getInputStream();
             FileOutputStream out = new FileOutputStream(partFile, append)) {
            byte[] buf = new byte[8192];
            int read;
            long fileDownloaded = startByte;
            while ((read = in.read(buf)) != -1) {
                out.write(buf, 0, read);
                fileDownloaded += read;
                downloadedPackageBytes += read;

                if (totalPackageBytes > 0) {
                    currentProgressPercent = (int) Math.min(100, (downloadedPackageBytes * 100) / totalPackageBytes);
                    if (listener != null) {
                        listener.onProgress(currentProgressPercent, downloadedPackageBytes, totalPackageBytes);
                    }
                }
            }
        }

        if (partFile.length() != expectedSize && expectedSize > 0) {
            throw new Exception("Downloaded file size mismatch: expected " + expectedSize + ", got " + partFile.length());
        }

        if (destFile.exists()) destFile.delete();
        if (!partFile.renameTo(destFile)) {
            copyFile(partFile, destFile);
            partFile.delete();
        }
    }

    private String downloadStringSingle(String urlStr, int timeoutMs) throws Exception {
        URL url = new URL(urlStr);
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setRequestMethod("GET");
        conn.setConnectTimeout(timeoutMs);
        conn.setReadTimeout(timeoutMs);
        int code = conn.getResponseCode();
        if (code == 200) {
            try (BufferedReader r = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                StringBuilder sb = new StringBuilder();
                String line;
                while ((line = r.readLine()) != null) sb.append(line);
                return sb.toString();
            }
        }
        throw new Exception("HTTP " + code + " from " + urlStr);
    }

    private String downloadStringWithRetry(String urlStr) throws Exception {
        int attempts = 0;
        while (attempts < 3) {
            attempts++;
            try {
                URL url = new URL(urlStr);
                HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("GET");
                conn.setConnectTimeout(5000);
                conn.setReadTimeout(5000);
                if (conn.getResponseCode() == 200) {
                    try (BufferedReader r = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                        StringBuilder sb = new StringBuilder();
                        String line;
                        while ((line = r.readLine()) != null) sb.append(line);
                        return sb.toString();
                    }
                }
            } catch (Exception e) {
                if (attempts >= 3) throw e;
                Thread.sleep(500);
            }
        }
        throw new Exception("Failed to fetch: " + urlStr);
    }

    public static String computeSha256(File file) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        try (FileInputStream fis = new FileInputStream(file)) {
            byte[] buf = new byte[16384];
            int r;
            while ((r = fis.read(buf)) != -1) {
                md.update(buf, 0, r);
            }
        }
        byte[] digest = md.digest();
        StringBuilder sb = new StringBuilder();
        for (byte b : digest) {
            sb.append(String.format("%02x", b));
        }
        return sb.toString();
    }

    private static String readFileToString(File file) throws Exception {
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(new FileInputStream(file), StandardCharsets.UTF_8))) {
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) sb.append(line);
            return sb.toString();
        }
    }

    private static void copyFile(File src, File dst) throws Exception {
        try (FileInputStream in = new FileInputStream(src);
             FileOutputStream out = new FileOutputStream(dst)) {
            byte[] buf = new byte[8192];
            int len;
            while ((len = in.read(buf)) > 0) {
                out.write(buf, 0, len);
            }
        }
    }
}
