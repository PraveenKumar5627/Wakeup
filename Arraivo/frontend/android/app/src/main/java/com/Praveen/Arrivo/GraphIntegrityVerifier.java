package com.Praveen.Arrivo;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Locale;

/**
 * Cryptographic and structural verification utility for downloaded Arraivo offline road graph packs.
 *
 * Ensures persisted packs are not merely non-zero files by validating:
 *  - Expected exact byte size
 *  - SHA-256 digest matching manifest.json
 *  - Binary header magic ("ARVG"/"ARVS"), format version (v2), CSR endpoints, and spatial grid bounds
 */
public final class GraphIntegrityVerifier {

    public static final class VerificationResult {
        public final boolean valid;
        public final String errorCode;
        public final String message;
        public final int numNodes;
        public final int numEdges;

        private VerificationResult(boolean valid, String errorCode, String message, int numNodes, int numEdges) {
            this.valid = valid;
            this.errorCode = errorCode;
            this.message = message;
            this.numNodes = numNodes;
            this.numEdges = numEdges;
        }

        public static VerificationResult ok(int numNodes, int numEdges) {
            return new VerificationResult(true, "ok", "Verified", numNodes, numEdges);
        }

        public static VerificationResult fail(String code, String msg) {
            return new VerificationResult(false, code, msg, 0, 0);
        }
    }

    private GraphIntegrityVerifier() {}

    public static String computeSha256Hex(File file) throws IOException {
        MessageDigest digest;
        try {
            digest = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IOException("SHA-256 unavailable", e);
        }
        byte[] buf = new byte[65536];
        try (FileInputStream fis = new FileInputStream(file)) {
            int n;
            while ((n = fis.read(buf)) != -1) {
                if (n > 0) {
                    digest.update(buf, 0, n);
                }
            }
        }
        byte[] hash = digest.digest();
        StringBuilder sb = new StringBuilder(hash.length * 2);
        for (byte b : hash) {
            sb.append(String.format(Locale.US, "%02x", b & 0xFF));
        }
        return sb.toString();
    }

    public static VerificationResult verifyPackFiles(
            String packId,
            File roadsFile,
            String expectedRoadsSha256,
            long expectedRoadsBytes,
            File spatialFile,
            String expectedSpatialSha256,
            long expectedSpatialBytes,
            boolean checkSha256) {
        if (roadsFile == null || !roadsFile.isFile()) {
            return VerificationResult.fail("missing_roads", "Missing roads file for pack " + packId);
        }
        if (spatialFile == null || !spatialFile.isFile()) {
            return VerificationResult.fail("missing_spatial", "Missing spatial file for pack " + packId);
        }
        if (expectedRoadsBytes > 0 && roadsFile.length() != expectedRoadsBytes) {
            return VerificationResult.fail(
                    "size_mismatch_roads",
                    "Roads size " + roadsFile.length() + " != expected " + expectedRoadsBytes
            );
        }
        if (expectedSpatialBytes > 0 && spatialFile.length() != expectedSpatialBytes) {
            return VerificationResult.fail(
                    "size_mismatch_spatial",
                    "Spatial size " + spatialFile.length() + " != expected " + expectedSpatialBytes
            );
        }

        if (checkSha256) {
            try {
                if (expectedRoadsSha256 != null && !expectedRoadsSha256.trim().isEmpty()) {
                    String actual = computeSha256Hex(roadsFile);
                    if (!actual.equalsIgnoreCase(expectedRoadsSha256.trim())) {
                        return VerificationResult.fail("sha256_mismatch_roads", "Roads checksum mismatch for " + packId);
                    }
                }
                if (expectedSpatialSha256 != null && !expectedSpatialSha256.trim().isEmpty()) {
                    String actual = computeSha256Hex(spatialFile);
                    if (!actual.equalsIgnoreCase(expectedSpatialSha256.trim())) {
                        return VerificationResult.fail("sha256_mismatch_spatial", "Spatial checksum mismatch for " + packId);
                    }
                }
            } catch (IOException ioe) {
                return VerificationResult.fail("io_error_checksum", "Checksum failed: " + ioe.getMessage());
            }
        }

        try (MappedGraphPack pack = MappedGraphPack.open(packId, roadsFile, spatialFile)) {
            return VerificationResult.ok(pack.numNodes, pack.numEdges);
        } catch (IOException ioe) {
            return VerificationResult.fail("binary_corrupt_or_incompatible", ioe.getMessage());
        }
    }
}
