package com.Praveen.Arrivo;

import java.io.Closeable;
import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.lang.reflect.Method;
import java.nio.ByteOrder;
import java.nio.MappedByteBuffer;
import java.nio.channels.FileChannel;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Zero-copy memory-mapped reader for Arraivo binary road graph (.bin) and 2D spatial index (.bin).
 *
 * Implements GpsMapMatcher.NetworkAccess directly over FileChannel.map(READ_ONLY) buffers so
 * large real-OSM regional graphs consume minimal Java heap memory on Android.
 */
public final class MappedGraphPack implements GpsMapMatcher.NetworkAccess, Closeable {

    public static final int ROADS_MAGIC = 0x47565241;   // "ARVG" little-endian
    public static final int SPATIAL_MAGIC = 0x53565241; // "ARVS" little-endian
    public static final int SUPPORTED_FORMAT_VERSION = 2;

    public static final int ROADS_HEADER_BYTES = 64;
    public static final int NODE_RECORD_BYTES = 16;   // <qff>
    public static final int OFFSET_RECORD_BYTES = 4;  // <I>
    public static final int EDGE_RECORD_BYTES = 24;   // <IIfBBBBIHH>
    public static final int GEOM_RECORD_BYTES = 8;    // <ff>

    public static final int SPATIAL_HEADER_BYTES = 36; // <4sIfffffHHI>

    public final String packId;
    public final File roadsFile;
    public final File spatialFile;

    private RandomAccessFile roadsRaf;
    private FileChannel roadsChannel;
    private MappedByteBuffer roadsBuf;

    private RandomAccessFile spatialRaf;
    private FileChannel spatialChannel;
    private MappedByteBuffer spatialBuf;

    public final int version;
    public final int flags;
    public final int numNodes;
    public final int numEdges;
    public final int numGeomPoints;
    public final float minLat;
    public final float minLng;
    public final float maxLat;
    public final float maxLng;

    private final long nodesSectionOffset;
    private final long offsetsSectionOffset;
    private final long edgesSectionOffset;
    private final long geomSectionOffset;

    public final float spMinLat;
    public final float spMinLng;
    public final float spMaxLat;
    public final float spMaxLng;
    public final float cellSizeDeg;
    public final int gridRows;
    public final int gridCols;
    public final int totalSpatialEntries;
    private final long spatialEntriesOffset;

    private volatile boolean closed = false;

    private MappedGraphPack(String packId, File roadsFile, File spatialFile) throws IOException {
        this.packId = packId;
        this.roadsFile = roadsFile;
        this.spatialFile = spatialFile;

        if (roadsFile == null || !roadsFile.isFile() || spatialFile == null || !spatialFile.isFile()) {
            throw new IOException("Graph or spatial index file missing for pack: " + packId);
        }

        long roadsLen = roadsFile.length();
        long spatialLen = spatialFile.length();
        if (roadsLen < ROADS_HEADER_BYTES || roadsLen > Integer.MAX_VALUE) {
            throw new IOException("Invalid roads binary length: " + roadsLen);
        }
        if (spatialLen < SPATIAL_HEADER_BYTES || spatialLen > Integer.MAX_VALUE) {
            throw new IOException("Invalid spatial binary length: " + spatialLen);
        }

        try {
            this.roadsRaf = new RandomAccessFile(roadsFile, "r");
            this.roadsChannel = roadsRaf.getChannel();
            this.roadsBuf = roadsChannel.map(FileChannel.MapMode.READ_ONLY, 0L, roadsLen);
            this.roadsBuf.order(ByteOrder.LITTLE_ENDIAN);

            int magic = roadsBuf.getInt(0);
            if (magic != ROADS_MAGIC) {
                throw new IOException("Bad roads magic 0x" + Integer.toHexString(magic));
            }
            this.version = roadsBuf.getInt(4);
            if (this.version != SUPPORTED_FORMAT_VERSION) {
                throw new IOException("Unsupported roads graph version " + this.version + " (expected " + SUPPORTED_FORMAT_VERSION + ")");
            }
            this.flags = roadsBuf.getInt(8);
            long nNodesL = roadsBuf.getInt(12) & 0xFFFFFFFFL;
            long nEdgesL = roadsBuf.getInt(16) & 0xFFFFFFFFL;
            long nGeomL = roadsBuf.getInt(20) & 0xFFFFFFFFL;
            if (nNodesL <= 0 || nEdgesL <= 0 || nGeomL < 2 || nNodesL > Integer.MAX_VALUE || nEdgesL > Integer.MAX_VALUE) {
                throw new IOException("Invalid node/edge/geom counts: " + nNodesL + "/" + nEdgesL + "/" + nGeomL);
            }
            this.numNodes = (int) nNodesL;
            this.numEdges = (int) nEdgesL;
            this.numGeomPoints = (int) nGeomL;

            this.minLat = roadsBuf.getFloat(24);
            this.minLng = roadsBuf.getFloat(28);
            this.maxLat = roadsBuf.getFloat(32);
            this.maxLng = roadsBuf.getFloat(36);
            validateBBox(minLat, minLng, maxLat, maxLng, "roads");

            this.nodesSectionOffset = ROADS_HEADER_BYTES;
            this.offsetsSectionOffset = nodesSectionOffset + nNodesL * NODE_RECORD_BYTES;
            this.edgesSectionOffset = offsetsSectionOffset + (nNodesL + 1L) * OFFSET_RECORD_BYTES;
            this.geomSectionOffset = edgesSectionOffset + nEdgesL * EDGE_RECORD_BYTES;
            long expectedRoadsLen = geomSectionOffset + nGeomL * GEOM_RECORD_BYTES;
            if (roadsLen != expectedRoadsLen) {
                throw new IOException("Truncated or corrupt roads binary: actual=" + roadsLen + ", expected=" + expectedRoadsLen);
            }

            int offStart = roadsBuf.getInt((int) offsetsSectionOffset);
            int offEnd = roadsBuf.getInt((int) (offsetsSectionOffset + nNodesL * OFFSET_RECORD_BYTES));
            if (offStart != 0 || (offEnd & 0xFFFFFFFFL) != nEdgesL) {
                throw new IOException("Corrupt CSR offsets endpoints: start=" + offStart + ", end=" + (offEnd & 0xFFFFFFFFL));
            }

            this.spatialRaf = new RandomAccessFile(spatialFile, "r");
            this.spatialChannel = spatialRaf.getChannel();
            this.spatialBuf = spatialChannel.map(FileChannel.MapMode.READ_ONLY, 0L, spatialLen);
            this.spatialBuf.order(ByteOrder.LITTLE_ENDIAN);

            int spMagic = spatialBuf.getInt(0);
            if (spMagic != SPATIAL_MAGIC) {
                throw new IOException("Bad spatial index magic 0x" + Integer.toHexString(spMagic));
            }
            int spVer = spatialBuf.getInt(4);
            if (spVer != SUPPORTED_FORMAT_VERSION) {
                throw new IOException("Unsupported spatial version " + spVer + " (expected " + SUPPORTED_FORMAT_VERSION + ")");
            }
            this.spMinLat = spatialBuf.getFloat(8);
            this.spMinLng = spatialBuf.getFloat(12);
            this.spMaxLat = spatialBuf.getFloat(16);
            this.spMaxLng = spatialBuf.getFloat(20);
            validateBBox(spMinLat, spMinLng, spMaxLat, spMaxLng, "spatial");

            this.cellSizeDeg = spatialBuf.getFloat(24);
            this.gridRows = spatialBuf.getShort(28) & 0xFFFF;
            this.gridCols = spatialBuf.getShort(30) & 0xFFFF;
            long totalEntriesL = spatialBuf.getInt(32) & 0xFFFFFFFFL;
            if (!Float.isFinite(cellSizeDeg) || cellSizeDeg <= 0f || gridRows <= 0 || gridCols <= 0
                    || totalEntriesL > Integer.MAX_VALUE) {
                throw new IOException("Invalid spatial grid parameters");
            }
            this.totalSpatialEntries = (int) totalEntriesL;
            long nCells = (long) gridRows * (long) gridCols;
            this.spatialEntriesOffset = SPATIAL_HEADER_BYTES + (nCells + 1L) * 4L;
            long expectedSpatialLen = this.spatialEntriesOffset + totalEntriesL * 4L;
            if (spatialLen != expectedSpatialLen) {
                throw new IOException("Truncated or corrupt spatial binary: actual=" + spatialLen + ", expected=" + expectedSpatialLen);
            }
        } catch (IOException | RuntimeException e) {
            closeQuietly();
            throw (e instanceof IOException) ? (IOException) e : new IOException("Graph validation failed: " + e.getMessage(), e);
        }
    }

    public static MappedGraphPack open(String packId, File roadsFile, File spatialFile) throws IOException {
        return new MappedGraphPack(packId, roadsFile, spatialFile);
    }

    private static void validateBBox(float minLat, float minLng, float maxLat, float maxLng, String label) throws IOException {
        if (!Float.isFinite(minLat) || !Float.isFinite(minLng) || !Float.isFinite(maxLat) || !Float.isFinite(maxLng)) {
            throw new IOException("Non-finite bounding box in " + label);
        }
        if (minLat < -90f || maxLat > 90f || minLng < -180f || maxLng > 180f || minLat > maxLat || minLng > maxLng) {
            throw new IOException("Invalid bounding box in " + label);
        }
    }

    public long getNodeOsmId(int nodeIdx) {
        return roadsBuf.getLong((int) (nodesSectionOffset + (long) nodeIdx * NODE_RECORD_BYTES));
    }

    public double getNodeLat(int nodeIdx) {
        return roadsBuf.getFloat((int) (nodesSectionOffset + (long) nodeIdx * NODE_RECORD_BYTES + 8L));
    }

    public double getNodeLng(int nodeIdx) {
        return roadsBuf.getFloat((int) (nodesSectionOffset + (long) nodeIdx * NODE_RECORD_BYTES + 12L));
    }

    public int getEdgeStartOffset(int nodeIdx) {
        return roadsBuf.getInt((int) (offsetsSectionOffset + (long) nodeIdx * OFFSET_RECORD_BYTES));
    }

    @Override
    public int getEdgeId(int edgeIdx) {
        return roadsBuf.getInt((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES));
    }

    @Override
    public int getEdgeV(int edgeIdx) {
        return roadsBuf.getInt((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 4L));
    }

    @Override
    public float getEdgeLengthM(int edgeIdx) {
        return roadsBuf.getFloat((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 8L));
    }

    @Override
    public int getEdgeHwType(int edgeIdx) {
        return roadsBuf.get((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 12L)) & 0xFF;
    }

    @Override
    public int getEdgeOneway(int edgeIdx) {
        return roadsBuf.get((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 13L)) & 0xFF;
    }

    @Override
    public int getEdgeMaxSpeedKmh(int edgeIdx) {
        return roadsBuf.get((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 14L)) & 0xFF;
    }

    public int getEdgeFlags(int edgeIdx) {
        return roadsBuf.get((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 15L)) & 0xFF;
    }

    public int getEdgeGeomOffset(int edgeIdx) {
        return roadsBuf.getInt((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 16L));
    }

    @Override
    public int getEdgeGeomCount(int edgeIdx) {
        return roadsBuf.getShort((int) (edgesSectionOffset + (long) edgeIdx * EDGE_RECORD_BYTES + 20L)) & 0xFFFF;
    }

    @Override
    public double getEdgeGeomLat(int edgeIdx, int pointIdx) {
        int geomOffset = getEdgeGeomOffset(edgeIdx);
        return roadsBuf.getFloat((int) (geomSectionOffset + ((long) geomOffset + pointIdx) * GEOM_RECORD_BYTES));
    }

    @Override
    public double getEdgeGeomLng(int edgeIdx, int pointIdx) {
        int geomOffset = getEdgeGeomOffset(edgeIdx);
        return roadsBuf.getFloat((int) (geomSectionOffset + ((long) geomOffset + pointIdx) * GEOM_RECORD_BYTES + 4L));
    }

    /**
     * Recover origin node index u for CSR edgeIdx using upper-bound binary search over csr_offsets.
     * Avoids allocating an extra int[numEdges] heap array.
     */
    @Override
    public int getEdgeU(int edgeIdx) {
        int lo = 0;
        int hi = numNodes - 1;
        while (lo <= hi) {
            int mid = (lo + hi) >>> 1;
            int s = getEdgeStartOffset(mid);
            int e = getEdgeStartOffset(mid + 1);
            if (edgeIdx < s) {
                hi = mid - 1;
            } else if (edgeIdx >= e) {
                lo = mid + 1;
            } else {
                return mid;
            }
        }
        return -1;
    }

    @Override
    public boolean isInCoverage(double lat, double lng) {
        if (closed) return false;
        double pad = Math.min(0.05, Math.max(0.005, cellSizeDeg));
        return lat >= (minLat - pad) && lat <= (maxLat + pad)
                && lng >= (minLng - pad) && lng <= (maxLng + pad);
    }

    @Override
    public List<Integer> queryCandidateEdgeIndices(double lat, double lng, double radiusM) {
        List<Integer> out = new ArrayList<>();
        if (closed || !isInCoverage(lat, lng)) {
            return out;
        }
        double dLat = radiusM / GpsMapMatcher.METERS_PER_DEG_LAT;
        double cosLat = Math.max(0.1, Math.cos(Math.toRadians(lat)));
        double dLng = radiusM / (GpsMapMatcher.METERS_PER_DEG_LAT * cosLat);

        int rMin = Math.max(0, (int) Math.floor((lat - dLat - spMinLat) / cellSizeDeg));
        int rMax = Math.min(gridRows - 1, (int) Math.floor((lat + dLat - spMinLat) / cellSizeDeg));
        int cMin = Math.max(0, (int) Math.floor((lng - dLng - spMinLng) / cellSizeDeg));
        int cMax = Math.min(gridCols - 1, (int) Math.floor((lng + dLng - spMinLng) / cellSizeDeg));

        if (rMin > rMax || cMin > cMax) {
            return out;
        }

        Set<Integer> seen = new HashSet<>();
        for (int r = rMin; r <= rMax; r++) {
            for (int c = cMin; c <= cMax; c++) {
                int cellId = r * gridCols + c;
                int start = spatialBuf.getInt((int) (SPATIAL_HEADER_BYTES + (long) cellId * 4L));
                int end = spatialBuf.getInt((int) (SPATIAL_HEADER_BYTES + ((long) cellId + 1L) * 4L));
                if (start < 0 || end < start || end > totalSpatialEntries) {
                    continue;
                }
                for (int k = start; k < end; k++) {
                    int edgeIdx = spatialBuf.getInt((int) (spatialEntriesOffset + (long) k * 4L));
                    if (edgeIdx >= 0 && edgeIdx < numEdges && seen.add(edgeIdx)) {
                        out.add(edgeIdx);
                    }
                }
            }
        }
        return out;
    }

    /** Binary search node by exact OSM ID? Scans nodes lazily only when stitching cross-region portals. */
    public int findNodeIndexByOsmId(long osmId) {
        if (closed || osmId == 0L) return -1;
        for (int i = 0; i < numNodes; i++) {
            if (getNodeOsmId(i) == osmId) {
                return i;
            }
        }
        return -1;
    }

    public boolean isClosed() {
        return closed;
    }

    @Override
    public void close() {
        closed = true;
        closeQuietly();
    }

    private void closeQuietly() {
        MappedByteBuffer rb = roadsBuf;
        roadsBuf = null;
        MappedByteBuffer sb = spatialBuf;
        spatialBuf = null;

        try { if (roadsChannel != null) roadsChannel.close(); } catch (IOException ignored) {}
        try { if (roadsRaf != null) roadsRaf.close(); } catch (IOException ignored) {}
        try { if (spatialChannel != null) spatialChannel.close(); } catch (IOException ignored) {}
        try { if (spatialRaf != null) spatialRaf.close(); } catch (IOException ignored) {}
        roadsChannel = null;
        roadsRaf = null;
        spatialChannel = null;
        spatialRaf = null;

        unmapQuietly(rb);
        unmapQuietly(sb);
    }

    private static void unmapQuietly(MappedByteBuffer buf) {
        if (buf == null) return;
        try {
            Method cleanerMethod = buf.getClass().getMethod("cleaner");
            cleanerMethod.setAccessible(true);
            Object cleaner = cleanerMethod.invoke(buf);
            if (cleaner != null) {
                cleaner.getClass().getMethod("clean").invoke(cleaner);
            }
        } catch (Exception ignored) {
            // Best-effort only; Android ART finalizes DirectByteBuffer/MappedByteBuffer on GC cleanly
        }
    }
}
