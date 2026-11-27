# 🚌 TravelAlarm / Arrivo — Complete Application Documentation

A full-stack, mobile-first destination alarm application designed for bus, train, sleeper coach, and commuter passengers, engineered for offline-first highway & city road routing across India without altering the 10-screen Reference UI.

---

## 🏗️ End-to-End Architecture

```
Existing Arraivo UI (React 18 + Vite + Capacitor)  [Preserved 100% Untouched]
  │
  ▼  4-Tier Priority Client & Native Service
GPS Tracking + Trip Manager (TripTrackingService.java + api.js)
  │  • Continuous FusedLocation updates (5s target interval), wake locks, Boot/Task recovery
  │  • 150m accuracy filter, 72 m/s glitch rejection, cumulative movement deltas
  ▼
Offline Routing Engine (Python & Zero-Copy Java mmap)
  ├── GpsMapMatcher         : Directional/one-way heading scoring & polyline snapping
  ├── MappedGraphPack       : Memory-mapped ARVG v2 + ARVS v2 grid spatial queries
  ├── RoadPathfinder        : Multi-candidate A* & exact Dijkstra reference equivalence
  └── TripRouteManager      : Hysteresis rerouting (>=2 off-route fixes + 10s cooldown / 350m extreme)
  │
  ▼  Strictly Prioritized Routing Fallback Chain
  1. offline_astar   — Local OSM graph packs (regional pack or cross-region backbone stitch)
  2. online_osrm     — FastAPI /calculate-distance or direct public OSRM when offline unavailable
  3. cached_road     — Trimmed polyline projection along last verified corridor (<= 1.5 km cross-track)
  4. unavailable     — Explicit unavailable (`null` / `-1.0`); NEVER masks straight-line Haversine or triggers alarms
  │
  ▼
Existing Arraivo Alarm Service (AlarmPlayer + Notification Channels + 5-min Exact AlarmManager Snooze)
```

---

## 🗺️ OpenStreetMap India Road Graph & Binary Formats (`ARVG v2` / `ARVS v2`)

Graphs are compiled directly from official **Geofabrik India Regional OpenStreetMap PBF extracts** (`data/zones/`) using pyosmium + vectorized NumPy (`backend/offline_routing/osm_graph_compiler.py`) — zero synthetic hubs or placeholder roads.

### Verified Dataset & Compiled Packs (`backend/offline_routing/dist/`)

| Pack ID | Scope | Nodes | Directed Edges | Geometry Points | Size | Default First-Launch |
|---|---|---:|---:|---:|---:|---|
| `india_backbone` | All-India NH/SH (`motorway`, `trunk`, `primary`, `secondary`, links) | 634,046 | 1,106,042 | 9,916,187 | 119.3 MB | Yes |
| `south_tn_kl` | Tamil Nadu, Kerala, Puducherry, Bengaluru, Mysuru (full streets) | 3,249,696 | 7,997,400 | 30,827,123 | 519.7 MB | Yes |
| `north_east` | North-Eastern India zone (Assam, Meghalaya, NE states) | 467,128 | 1,082,780 | 7,887,923 | 103.9 MB | On-demand |

All 6 official Geofabrik India regional PBFs (`north-eastern`, `western`, `northern`, `eastern`, `central`, `southern`, totaling 9,683,115 routable ways) are stored MD5-verified under `data/zones/`. Additional regional packs (`west`, `north`, `south_ka_ap_ts`, `east`, `central`) can be compiled on demand via `build_india_graph.py`.

**ODbL Attribution:** Road data © OpenStreetMap contributors, licensed under the Open Database License (ODbL 1.0) via Geofabrik extracts.

### Binary Format Layout (`FORMAT_VERSION = 2`)

- **`ARVG` (`*_roads.bin`)**: Little-endian memory-mappable CSR graph:
  - **Header (64 B)**: `<4sIIIIIffff24x` (`magic`, `version=2`, `flags`, `num_nodes`, `num_edges`, `num_geom`, `bbox`)
  - **Nodes (`16 B × N`)**: `<qff` (`osm_id` int64, `lat` float32, `lng` float32)
  - **CSR Offsets (`4 B × (N+1)`)**: `<I`
  - **Edges (`24 B × E`)**: `<IIfBBBBIHH` (`edge_id`, `target_idx`, `length_m`, `hw_type`, `oneway`, `max_speed`, `flags`, `geom_offset`, `geom_length`, `reserved`)
  - **Geometry (`8 B × G`)**: `<ff` (`lat`, `lng`)
- **`ARVS` (`*_spatial.bin`)**: 2D uniform segment-rasterized spatial grid (`cell_size_deg`: `0.05°` backbone, `0.008°` regional):
  - **Header (36 B)**: `<4sIfffffHHI` (`magic`, `version=2`, `bbox`, `cell_size`, `rows`, `cols`, `total_entries`)
  - **CSR Cell Offsets (`4 B × (rows*cols+1)`)** + **Edge Entries (`4 B × total_entries`)**

### First-Launch Staged Download, Integrity & Byte-Range Resume

- FastAPI serves `/api/offline/graph/manifest` (supports `GET` & `HEAD`), `/api/offline/graph/metadata`, `/api/offline/graph/status`, and HTTP `206` Range-resumable binary downloads at `/api/offline/graph/{filename}`.
- `GraphDownloadManager.java` verifies available usable storage (`+ 64 MB` headroom), streams `.part` files into `files/offline_graph_staging/`, validates **SHA-256** and **ARVG/ARVS v2** binary headers via `GraphIntegrityVerifier.java` before atomic promotion, and hot-reloads `AStarRouter`.

### Map Matching, A* / Dijkstra Equivalence & Dynamic Rerouting

- **GpsMapMatcher**: Rejects fixes with `accuracy > 150 m`, invalid/oob coordinates, or speeds `> 72 m/s`; scores nearby road candidates using perpendicular distance + velocity-gated heading vs. one-way direction (`> 2.0 m/s`); supports two-stage `150 m -> 600 m` search.
- **RoadPathfinder**: Admissible Haversine A* heuristic with destination snap-radius slack, bidirectional same-edge reverse-direction support without junction detours, speed-limit duration estimation, and cross-region `local -> backbone -> local` stitching.
- **TripRouteManager**: Tracks polyline progress (`O(n)`), triggers dynamic rerouting after `2` consecutive off-route fixes past `10s` cooldown (or immediately at `>= 350 m` deviation), and strictly isolates straight-line Haversine to display reference only.

---

## 📱 10 Screens Implemented From Reference UI (Unchanged)

| # | Screen Name | Key Components & Capabilities |
|---|---|---|
| **1** | **Splash & Onboarding** | Deep navy/black background, stylized Arrivo sunrise emblem, 3-step onboarding carousel with "Smart Destination Alarms", "Interactive Route Tracking", and "Never Miss Your Stop" slides, persistent completion in localStorage. |
| **2** | **Home / Dashboard** | Status bar (9:41, WiFi, battery), "Good Morning, Praveen!" greeting, large vibrant blue "Set Destination" card, active trip progress banner, "Recent Trips" shortcut list with amber bells and "View All" action, and fixed 4-tab bottom navigation bar. |
| **3** | **Select Destination (Search)** | Back navigation, real-time destination search bar with suggestions (Coimbatore, Chennai, Madurai, Salem, Tiruchirappalli, transit stations), quick filter chips, and interactive map marker placement. |
| **4** | **Trip Setup (Alarm Before Arrival)** | Embedded route map from user coordinates to destination, confirmed destination card, radio distance selection (5 km, 3 km, 2 km, Custom distance input), and "Start Trip" action button. |
| **5** | **Location Permission** | Compass radar animation, 3 clear benefit rows (Track Current Position, Calculate Remaining Distance, Trigger Wake-Up Alarm), "Allow Location" (triggers browser geolocation or Capacitor native GPS), and error/disabled guidance. |
| **6** | **Active Trip (Tracking)** | Deep emerald green "Traveling to [City]" header card, dark mode route map with live user puck, red destination pin, remaining distance, ETA clock arrival, animated progress bar, "Alarm set for 3 km" pill, Stop Trip modal, and simulator toggle. |
| **7** | **Alarm Triggered** | Dark navy background, glowing golden-yellow pulsing bell circle with ringing vibration animation, "Almost There! You are X km away", destination address card, "Snooze (5 min)" button, "Stop Alarm" button, Web Audio siren chime, and phone vibration loops. |
| **8** | **Trip Ongoing / Summary** | Emerald checkmark circle, "Trip Ongoing / You'll be notified again", destination card with chevron, stats table (Distance at start, Alarm distance, Total travel time), "End Trip" button, and "Set Another Destination". |
| **9** | **Past Trips** | Filterable list of saved journeys (Coimbatore, Chennai, Madurai, Tiruchirappalli, Salem), timestamps, alarm thresholds, delete trip action with confirmation modal, and persistent local/cloud storage. |
| **10** | **Settings** | User profile card (Praveen), live Location Permission status badge, 4 alarm sound tones with audio preview (Transit Chime, Gentle Wakeup, Digital Siren, Classic Bell), Snooze duration selector (3/5/10 min), Haptic vibration toggle, Distance units (km/mi), Android background location guidelines, and privacy policy. |

---

## 📁 Project Architecture

```
Arraivo/
├── data/
│   ├── india-latest.osm.pbf                     # Full Geofabrik India PBF (1,638.63 MB)
│   └── zones/*.osm.pbf                          # 6 official Geofabrik India regional PBF extracts
├── backend/
│   ├── main.py                                  # FastAPI server: /calculate-distance, /api/offline/graph/* (Range/HEAD)
│   ├── requirements.txt                         # FastAPI, Pydantic, NumPy, osmium, pytest
│   ├── trips_data.json                          # JSON persistence store for trips CRUD
│   ├── test_backend.py                          # Backend API, manifest/Range streaming & unavailable suite
│   └── offline_routing/
│       ├── download_pbf.py                      # MD5-verified Geofabrik India & regional PBF downloader
│       ├── osm_graph_compiler.py                # Vectorized NumPy + pyosmium ARVG/ARVS v2 compiler
│       ├── build_india_graph.py                 # Multi-pack OSM binary builder & manifest generator
│       ├── graph_format.py                      # ARVG/ARVS v2 format spec & UTC manifest helper
│       ├── osm_processor.py                     # PyOsmium PBF entrypoint delegating to v2 compiler
│       ├── mapped_pack.py                       # Zero-copy mmap ARVG/ARVS v2 reader & triangle-pruned spatial lookup
│       ├── map_matcher.py                       # GPS accuracy/glitch filter, directional & continuity map matching
│       ├── road_pathfinder.py                   # Admissible multi-candidate A* & exact Dijkstra reference
│       ├── route_manager.py                     # 4-tier routing priority & hysteresis dynamic rerouting controller
│       ├── astar_router.py                      # Multi-pack router + cross-region local->backbone->local stitching
│       ├── test_astar.py                        # Nationwide multi-pack A* vs Dijkstra verification suite
│       ├── test_map_matching_and_reroute.py     # Map-matching, glitch recovery & hysteresis reroute tests
│       ├── test_cross_language.py               # Python vs Java binary & A*/Dijkstra equivalence verifier
│       └── dist/                                # Compiled ARVG/ARVS v2 packs + manifest.json + metadata.json
├── frontend/
│   ├── android/app/src/main/
│   │   ├── AndroidManifest.xml                  # Location, FGS location, exact alarm, BootReceiver, stopWithTask=false
│   │   └── java/com/Praveen/Arrivo/
│   │       ├── MainActivity.java                # Capacitor bridge & runtime plugin registration
│   │       ├── LocationEnablerPlugin.java       # JS bridge for GPS, graph download/status, offline A*
│   │       ├── MappedGraphPack.java             # Zero-copy FileChannel.map ARVG/ARVS v2 reader
│   │       ├── GpsMapMatcher.java               # Mirror GPS map matching & adaptive radius candidate search
│   │       ├── RoadPathfinder.java              # Mirror multi-candidate A* & exact Dijkstra reference
│   │       ├── TripRouteManager.java            # Dynamic rerouting & 4-tier priority engine
│   │       ├── AStarRouter.java                 # Multi-pack LRU cache + cross-region backbone stitching
│   │       ├── GraphIntegrityVerifier.java      # SHA-256 & ARVG/ARVS v2 header/bounds structural validator
│   │       ├── GraphDownloadManager.java        # Usable-space check, HTTP Range resume & staged atomic install
│   │       ├── TripTrackingService.java         # FusedLocation 5s foreground service, AlarmManager snooze, watchdog
│   │       ├── TripBootReceiver.java            # Reboot & app-update recovery for active trips
│   │       ├── AlarmPlayer.java                 # Native MediaPlayer audio playback
│   │       └── AlarmAudioPlugin.java            # Custom tone selection bridge
│   └── src/
│       ├── App.jsx                              # Preserved 10-screen UI & state machine (`null`-safe unavailable)
│       ├── utils/api.js                         # 4-tier routing priority (`offline_astar -> online_osrm -> cached_road -> unavailable`)
│       ├── hooks/useLocationPermission.js       # Geolocation watch & native tracking bridge
│       └── utils/distance.test.mjs              # Unit + 4-tier priority + unavailable compliance tests
└── README.md
```

---

## 🛠️ Prerequisites

- **Node.js (v18+) & npm**
- **Python 3.9+** (`fastapi`, `uvicorn`, `numpy`, `osmium`, `pytest`)
- **Android Studio JBR / JDK 17+** & Android SDK (for APK builds & emulator verification)

---

## 🚀 Build, Run & Test Commands

### 1. Build Genuine OSM India Road Graph Packs

```powershell
cd P:\practices\Wakeup\Arraivo\backend

# Compile regional/backbone packs cleanly (merges manifest.json & metadata.json)
python -u offline_routing/build_india_graph.py --packs india_backbone south_tn_kl north_east

# Optional: compile additional zones (west, north, east, central, south_ka_ap_ts)
python -u offline_routing/build_india_graph.py --packs west north
```

### 2. Run Backend, Routing & Cross-Language Verification Suites

```powershell
cd P:\practices\Wakeup\Arraivo\backend

# Backend API + map-matching + rerouting + manifest/Range/unavailable tests (33 tests)
python -u -m pytest offline_routing/test_map_matching_and_reroute.py test_backend.py -v

# Nationwide multi-pack A* vs exact Dijkstra & out-of-coverage tests (13 tests)
python -u offline_routing/test_astar.py

# Cross-language Python vs Java binary & A*/Dijkstra equivalence on real packs
python -u offline_routing/test_cross_language.py offline_routing/dist/india_north_east_roads.bin offline_routing/dist/india_north_east_spatial.bin

# Start FastAPI server (required for first-launch graph download on emulator/device)
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

### 3. Run Frontend Tests, Production Build, Capacitor Sync & Android APK

```powershell
cd P:\practices\Wakeup\Arraivo\frontend

# Frontend distance, threshold, Google Maps URL & 4-tier priority tests
npm test

# Vite production build & Capacitor sync (zero UI modifications)
npm run build
npx cap sync android

# Android Gradle Debug APK + Unit tests
$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"
cd P:\practices\Wakeup\Arraivo\frontend\android
.\gradlew.bat assembleDebug testDebugUnitTest --no-daemon
```

---

## 🔋 Android Background Location & Permissions

Arraivo uses a `FOREGROUND_SERVICE_LOCATION` service (`TripTrackingService`) with `android:stopWithTask="false"`, exact `AlarmManager` snooze expiration, `TripBootReceiver` recovery (`RECEIVE_BOOT_COMPLETED`), and wake locks:

1. **Location Permission**: Grant `ACCESS_FINE_LOCATION` and `ACCESS_BACKGROUND_LOCATION` (**Allow all the time**).
2. **Battery Optimization**: Set **Settings > Apps > Arrivo > Battery > Unrestricted** so background GPS tracking is not throttled.
3. **Exact Alarms & Notifications**: Grant notification (`POST_NOTIFICATIONS`) and exact alarm scheduling (`SCHEDULE_EXACT_ALARM`) on Android 13+.

---

## 🧪 Verified Test Summary

- **Python Backend + Map-Matching Suite (`pytest`)**: **33/33 passed in 30.80s** (`offline_routing/test_map_matching_and_reroute.py` + `test_backend.py`)
- **Nationwide Multi-Pack A* vs Dijkstra (`offline_routing/test_astar.py`)**: **13/13 passed** across `south_tn_kl`, `india_backbone`, `north_east` (`0.00 km` diff vs Dijkstra reference) + ocean out-of-coverage `unavailable` check
- **Cross-Language Python vs Java Equivalence (`offline_routing/test_cross_language.py`)**: Identical binary parsing, distances, and `unavailable` behavior across `india_north_east`, `india_backbone`, and `india_south_tn_kl`
- **JVM Self-Tests**: `GraphIntegrityVerifierSelfTest`, `MapMatchRouteSelfTest`, `MappedGraphPackTest`, and `RoadPathfinderSelfTest` all passed
- **Frontend Unit & Priority Tests (`npm test`)**: Passed (54 assertions including `offline_astar` priority, `cached_road` fallback, and `unavailable` non-triggering checks)
- **Android Build & Emulator Verification (`Medium_Phone_API_37.0`)**: `app-debug.apk` built (`12,410,210` bytes), verified first-launch manifest/SHA-256 download (`india_backbone` + `south_tn_kl`), restart persistence, Airplane-mode offline A* trip (`25.29 km`), dynamic off-route rerouting, background/locked-screen alarm notification + `AlarmAlertScreen`, 5-minute snooze suppression, Recent Apps `onTaskRemoved` watchdog recovery, and clean `Stop Trip` shutdown.
